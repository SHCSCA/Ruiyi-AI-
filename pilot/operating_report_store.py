"""Store verified ASIN and operating reports and read subsequent published days."""
from collections import OrderedDict
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import json
from threading import Lock

from pydantic import PrivateAttr

from asin_matrix import Matrix, advertising_metrics
from assemble_reconciliation import read_json
from core import total_if_complete
from fba_snapshot import apply_inventory, latest_snapshot
import gotonovo_demo
from overview_evidence import OverviewEvidence
from reconcile_30d import AD_CLICKS, DAILY, DIRECT_AD_SALES, ScopeError
from warehouse import DSN_ENV, WarehouseUnavailable, connect, lock_store, store_identity, warehouse_inputs


class PublishedMatrix(Matrix):
    _overview: OverviewEvidence = PrivateAttr()
    _publication_sha256: str = PrivateAttr()
    _lingxing_sid: int = PrivateAttr()
    _inventory_history: list = PrivateAttr(default_factory=list)
    _overview_responses: OrderedDict = PrivateAttr(default_factory=OrderedDict)

    @property
    def published_overview(self):
        return self._overview

    @property
    def publication_sha256(self):
        return self._publication_sha256

    @property
    def lingxing_sid(self):
        return self._lingxing_sid


def period_advertising(facts, dates, children):
    rows = [facts[day].get(asin) for day in dates for asin in children]
    amounts = {}
    for field in (*DAILY, AD_CLICKS, DIRECT_AD_SALES):
        values = (getattr(row, field, None) for row in rows)
        amounts[field] = total_if_complete(Decimal(value) if value is not None else None for value in values)
    return advertising_metrics(amounts) if any(value is not None for value in amounts.values()) else None


def matrix_for_window(matrix, first, last, *, current_risk=False):
    facts = matrix.published_overview.facts
    has_history = bool(matrix._inventory_history)
    # Current closed-period reporting and operational alerts use the same verified stock cut.
    # Historical matrices can only use inventory observed by the selected date.
    current_stock = current_risk or last >= max(facts, default=last + timedelta(days=1))
    candidates = [snap for snap in matrix._inventory_history if current_stock or snap.inventory_date <= last]
    if candidates:
        snapshot = max(reversed(candidates), key=lambda item: item.inventory_date)
        categories = {p.parent_asin:p.category for p in matrix.parents}
        matrix = snapshot.model_copy(update={"parents":[p.model_copy(update={"category":categories[p.parent_asin]})
                                                        for p in snapshot.parents]})
    days = [day for day in facts if first <= day <= last]
    if len(days) != (last - first).days + 1:
        return None
    parents = []
    unavailable_stock = ({"fba_available": None, "fba_inbound": None, "dos_days": None}
                         if not current_stock and (has_history and matrix.inventory_date > last or
                            not has_history and (matrix.inventory_date - last) > timedelta(days=1)) else {})
    profit = {"settlement_gross_profit": None, "profit_ready": False}
    for parent in matrix.parents:
        children = [child.model_copy(update={**profit, **unavailable_stock, "settlement_breakdown": None,
                    "advertising": period_advertising(facts, days, [child.child_asin]),
                    **({"dos_state": "pending_coverage"} if unavailable_stock else {})}) for child in parent.children]
        parents.append(parent.model_copy(update={**profit, **unavailable_stock, "children": children,
            "missing_child_dos": sum(child.dos_days is None for child in children),
            "advertising": period_advertising(facts, days, [child.child_asin for child in children])}))
    return matrix.model_copy(update={"sales_start_date": first, "sales_end_date": last, "parents": parents,
                                     "inventory_snapshot_missing": bool(unavailable_stock),
                                  "settlement": None, "advertising_basis": "lingxing_published_daily"})


def publish(dsn, spec, matrix, overview, source_sha256):
    try:
        import psycopg
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 运营报表驱动未就绪") from exc

    identity = store_identity(spec)
    matrix_data = matrix.model_dump(mode="json", exclude={
        "inventory_captured_to": True, "parents": {"__all__": {"children": {"__all__": {"inventory_detail"}}}},
    })
    overview_data = overview.model_dump(mode="json", exclude_none=True)
    sources = json.dumps(source_sha256, sort_keys=True)
    encoded = json.dumps([matrix_data, overview_data, source_sha256], sort_keys=True, separators=(",", ":"))
    sha = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    try:
        with connect(dsn) as db, db.transaction():
            lock_store(db,identity[0])
            row = db.execute("""SELECT store_id FROM public.dwd_store_scope
                WHERE store_id=%s AND sid=%s AND scope_sha256=%s FOR UPDATE""", identity).fetchone()
            if row is None:
                raise ScopeError("请先在试点数仓入库同一 SID 和父子体范围")
            key, = row
            inserted = db.execute("""INSERT INTO public.dwd_operating_report_publication
                (store_id,end_date,sha256,matrix,overview,source_sha256)
                VALUES (%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb)
                ON CONFLICT (store_id,sha256) DO NOTHING RETURNING id""",
                (key, matrix.sales_end_date, sha, json.dumps(matrix_data), json.dumps(overview_data), sources)).fetchone()
            current, = db.execute("""SELECT sha256 FROM public.dwd_operating_report_publication
                WHERE store_id=%s ORDER BY end_date DESC,id DESC LIMIT 1""", (key,)).fetchone()
    except psycopg.Error as exc:
        raise WarehouseUnavailable("运营报表发布事务失败") from exc
    return {"status":"published" if inserted else "already_published", "active":sha == current, "sha256":sha}


def read_publication(db, publication_id, identity, spec):
    row = db.execute("""SELECT p.matrix,p.overview,p.sha256,r.facts,r.synced,r.brand_pending_days
        FROM public.dwd_operating_report_publication p LEFT JOIN LATERAL (
          SELECT jsonb_object_agg(d.report_date::text,d.facts) AS facts,
            max(greatest(d.ad_captured_to,d.sales_captured_to,d.performance_captured_to)) AS synced,
            array_agg(d.report_date) FILTER (WHERE d.brand_pending) AS brand_pending_days
          FROM public.dwd_operating_day d WHERE d.store_id=p.store_id AND d.report_date > p.end_date
        ) r ON true WHERE p.id=%s""", (publication_id,)).fetchone()
    inventory = latest_snapshot(db, identity)
    matrix = PublishedMatrix.model_validate(row[0])
    categories = dict(spec.get("parent_categories", {}))
    if identity[:2] == (gotonovo_demo.STORE_ID, gotonovo_demo.SID):
        categories = {**gotonovo_demo.PARENT_CATEGORIES, **categories}
    matrix.parents = [parent.model_copy(update={"category": categories.get(parent.parent_asin, parent.category)})
                      for parent in matrix.parents]
    overview = row[1]
    if any(date.fromisoformat(day) > matrix.sales_end_date for day in overview["facts"]):
        raise ScopeError("首批运营日事实晚于已核验区间")
    rolling_facts, rolling_sync, brand_pending_days = row[3:]
    if rolling_facts:
        baseline_sync = overview.get("last_sync")
        synced = max(datetime.fromisoformat(baseline_sync),rolling_sync) if baseline_sync else rolling_sync
        overview = {**overview,"facts":{**overview["facts"],**rolling_facts},"last_sync":synced,
                    "brand_pending_days":brand_pending_days or []}
    matrix._overview = OverviewEvidence.model_validate(overview)
    matrix._publication_sha256 = row[2]
    matrix._lingxing_sid = identity[1]
    from annual_workbench import attach, latest_inventory
    matrix._overview = attach(matrix, matrix._overview)
    if inventory:
        matrix = apply_inventory(matrix, inventory, matrix._overview.facts)
    annual_stock = latest_inventory(matrix)
    if annual_stock:
        older = matrix
        matrix = apply_inventory(matrix, annual_stock, matrix._overview.facts)
        if matrix is not older:
            matrix._inventory_history = [older, matrix.model_copy()]
    return matrix


_publication_lock = Lock()
_cached_publication = None


def published_matrix(env):
    global _cached_publication
    from annual_workbench import index_version

    dsn = env.get(DSN_ENV)
    inputs = warehouse_inputs(env)
    if not dsn or not inputs:
        return None
    try:
        import psycopg
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 运营报表驱动未就绪") from exc
    try:
        spec = read_json(inputs[0])
        identity = store_identity(spec)
        with connect(dsn) as db:
            # Identify all source rows in one consistent snapshot. Replacements of older
            # rolling days also change the revision, even when max(report_date) does not.
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            row = db.execute("""SELECT p.id, p.xmin::text,
                    ARRAY(SELECT d.report_date::text || '/' || d.xmin::text FROM public.dwd_operating_day d
                          WHERE d.store_id=p.store_id AND d.report_date>p.end_date ORDER BY d.report_date),
                    (SELECT f.captured_to::text || '/' || f.xmin::text FROM public.dwd_fba_inventory_snapshot f
                     WHERE f.store_id=s.store_id AND f.scope_sha256=s.scope_sha256 ORDER BY f.captured_to DESC LIMIT 1)
                FROM public.dwd_operating_report_publication p JOIN public.dwd_store_scope s USING(store_id)
                WHERE s.store_id=%s AND s.sid=%s AND s.scope_sha256=%s ORDER BY p.end_date DESC,p.id DESC LIMIT 1""",
                identity).fetchone()
            if row is None:
                return None
            version = index_version()
            key = (dsn, identity, row, spec.get("parent_categories"), version)
            with _publication_lock:
                if _cached_publication is not None and _cached_publication[0] == key:
                    return _cached_publication[1]
                matrix = read_publication(db, row[0], identity, spec)
                if version == index_version():
                    _cached_publication = key, matrix
                return matrix
    except (psycopg.Error, KeyError, OSError, TypeError, ValueError) as exc:
        raise WarehouseUnavailable("已发布的运营报表暂不可读") from exc
