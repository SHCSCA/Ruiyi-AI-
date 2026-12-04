"""Store verified ASIN and operating reports and read subsequent published days."""
from datetime import date, datetime
import hashlib
import json

from pydantic import PrivateAttr

from asin_matrix import Matrix
from fba_snapshot import apply_inventory, latest_snapshot
from overview_evidence import OverviewEvidence
from reconcile_30d import ScopeError
from warehouse import DSN_ENV, WarehouseUnavailable, configured_store, connect, lock_store, store_identity, warehouse_inputs


class PublishedMatrix(Matrix):
    _overview: OverviewEvidence = PrivateAttr()
    _publication_sha256: str = PrivateAttr()
    _lingxing_sid: int = PrivateAttr()

    @property
    def published_overview(self):
        return self._overview

    @property
    def publication_sha256(self):
        return self._publication_sha256

    @property
    def lingxing_sid(self):
        return self._lingxing_sid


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


def published_matrix(env):
    dsn = env.get(DSN_ENV)
    inputs = warehouse_inputs(env)
    if not dsn or not inputs:
        return None
    try:
        import psycopg
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 运营报表驱动未就绪") from exc
    try:
        identity = configured_store(inputs)
        with connect(dsn) as db:
            row = db.execute("""WITH latest AS (
                SELECT p.*,s.sid FROM public.dwd_operating_report_publication p
                JOIN public.dwd_store_scope s USING (store_id)
                WHERE s.store_id=%s AND s.sid=%s AND s.scope_sha256=%s
                ORDER BY p.end_date DESC,p.id DESC LIMIT 1
              ) SELECT p.matrix,p.overview,p.sha256,p.sid,r.facts,r.synced,r.brand_pending_days
              FROM latest p LEFT JOIN LATERAL (
                SELECT jsonb_object_agg(d.report_date::text,d.facts) AS facts,
                  max(greatest(d.ad_captured_to,d.sales_captured_to,d.performance_captured_to)) AS synced,
                  array_agg(d.report_date) FILTER (WHERE d.brand_pending) AS brand_pending_days
                FROM public.dwd_operating_day d WHERE d.store_id=p.store_id AND d.report_date > p.end_date
              ) r ON true""", identity).fetchone()
            inventory = latest_snapshot(db, identity) if row is not None else None
        if row is None:
            return None
        matrix = PublishedMatrix.model_validate(row[0])
        overview = row[1]
        if any(date.fromisoformat(day) > matrix.sales_end_date for day in overview["facts"]):
            raise ScopeError("首批运营日事实晚于已核验区间")
        rolling_facts, rolling_sync, brand_pending_days = row[4:]
        if rolling_facts:
            baseline_sync = overview.get("last_sync")
            synced = max(datetime.fromisoformat(baseline_sync),rolling_sync) if baseline_sync else rolling_sync
            overview = {**overview,"facts":{**overview["facts"],**rolling_facts},"last_sync":synced,
                        "brand_pending_days":brand_pending_days or []}
        matrix._overview = OverviewEvidence.model_validate(overview)
        matrix._publication_sha256 = row[2]
        matrix._lingxing_sid = row[3]
        return apply_inventory(matrix, inventory, matrix.published_overview.facts) if inventory else matrix
    except (psycopg.Error, KeyError, OSError, TypeError, ValueError) as exc:
        raise WarehouseUnavailable("已发布的运营报表暂不可读") from exc
