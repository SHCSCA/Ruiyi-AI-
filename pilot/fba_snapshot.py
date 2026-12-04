"""Publish current FBA stock without rewriting the reconciled operating report."""
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json

from asin_matrix import InventoryDetail, with_all
from assemble_reconciliation import PACIFIC, capture_with_digest, check_listing, records
from lingxing_inventory_audit import inventory_at_snapshot
from reconcile_30d import DAYS, Scope, ScopeError
from warehouse import WarehouseUnavailable, connect, lock_store, store_identity


def prepare_snapshot(spec, source, report_day, now):
    scope = Scope.from_json(spec)
    sources, digest = capture_with_digest(source, spec["lingxing_sid"], report_day)
    check_listing(scope, sources)
    stamp = sources.get("fba_inventory")
    if not isinstance(stamp, dict):
        raise ScopeError("FBA 采集包缺少库存来源")
    try:
        captured_to = datetime.fromisoformat(stamp["collected_to"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ScopeError("FBA 库存采集时间无效") from exc
    if captured_to.utcoffset() is None or captured_to > now or captured_to.astimezone(PACIFIC).date() <= report_day:
        raise ScopeError("FBA 库存采集须晚于对应的已结束业务日")
    inventory, interval = inventory_at_snapshot(replace(scope, inventory_date=captured_to.astimezone(PACIFIC).date()), sources)
    if interval is None:
        raise ScopeError("FBA 库存来源未完成采集")
    statuses = defaultdict(set)
    for row in records(sources, "listing", report_day):
        if row["child_asin"] in inventory:
            statuses[row["child_asin"]].add(row.get("status"))
    for asin, item in inventory.items():
        codes = statuses[asin]
        item["listing_active"] = True if 1 in codes else False if codes == {0} else None
    return captured_to, digest, inventory


def publish_snapshot(dsn, spec, source, report_day, *, now=None):
    import psycopg

    identity = store_identity(spec)
    store, _, scope_sha = identity
    captured_to, digest, children = prepare_snapshot(spec, source, report_day, now or datetime.now(PACIFIC))
    try:
        with connect(dsn) as db, db.transaction():
            lock_store(db, store)
            if db.execute("""SELECT 1 FROM public.dwd_store_scope
                WHERE store_id=%s AND sid=%s AND scope_sha256=%s""", identity).fetchone() is None:
                raise ScopeError("FBA 库存与数仓试点范围不一致")
            inserted = db.execute("""INSERT INTO public.dwd_fba_inventory_snapshot
                (store_id,captured_to,scope_sha256,source_sha256,children)
                VALUES (%s,%s,%s,%s,%s::jsonb) ON CONFLICT DO NOTHING RETURNING captured_to""",
                (store, captured_to, scope_sha, digest, json.dumps(children))).fetchone()
            if inserted:
                return "published"
            prior = db.execute("""SELECT scope_sha256,source_sha256,children FROM public.dwd_fba_inventory_snapshot
                WHERE store_id=%s AND captured_to=%s""", (store, captured_to)).fetchone()
            if prior != (scope_sha, digest, children):
                raise ScopeError("同一时点的 FBA 库存存在冲突")
    except psycopg.Error as exc:
        raise WarehouseUnavailable("FBA 库存快照发布失败") from exc
    return "unchanged"


def latest_snapshot(db, identity):
    store, _, scope_sha = identity
    return db.execute("""SELECT captured_to,children FROM public.dwd_fba_inventory_snapshot
        WHERE store_id=%s AND scope_sha256=%s ORDER BY captured_to DESC LIMIT 1""", (store, scope_sha)).fetchone()


def child_stock(child, stock, days, facts):
    available, inbound = stock["fba_available"], stock["fba_inbound"]
    sales = {day: facts.get(day, {}).get(child.child_asin) for day in days}
    missing = [day for day, fact in sales.items() if fact is None or fact.total_units is None]
    total = None if missing else sum(fact.total_units for fact in sales.values())
    dos = None if available is None or total is None else available * DAYS // total if total else 999
    state = "pending_coverage" if dos is None else "calculated" if total else "no_sales"
    blockers = stock["inventory_blockers"]
    detail = InventoryDetail(listing_active=stock["listing_active"], available_blocker=blockers.get("fba_available"),
                             inbound_blocker=blockers.get("inbound_shipped") or blockers.get("inbound_receiving"),
                             avg_daily_units_30d=None if total is None else format(
                                 (Decimal(total) / DAYS).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP), "f"),
                             missing_sales_dates=missing)
    return child.model_copy(update={"fba_available": available, "fba_inbound": inbound, "dos_days": dos,
                                    "dos_state": state, "inventory_detail": detail})


def apply_inventory(matrix, snapshot, facts):
    captured_to, by_asin = snapshot
    inventory_date = captured_to.astimezone(PACIFIC).date()
    expected = {child.child_asin for parent in matrix.parents for child in parent.children}
    if inventory_date < matrix.inventory_date or by_asin.keys() != expected:
        return matrix
    days = [inventory_date - timedelta(days=offset) for offset in range(DAYS, 0, -1)]
    parents = []
    for parent in matrix.parents:
        children = [child_stock(child, by_asin[child.child_asin], days, facts) for child in parent.children]
        active = [child for child in children if child.inventory_detail.listing_active is not False]
        parents.append(parent.model_copy(update={"children": children,
            "fba_available": with_all(children, "fba_available", sum), "fba_inbound": with_all(children, "fba_inbound", sum),
            "dos_days": with_all(active, "dos_days", min) if active else None,
            "missing_child_dos": sum(child.dos_days is None for child in active)}))
    return matrix.model_copy(update={"parents": parents, "inventory_date": inventory_date,
                                    "inventory_captured_to": captured_to.astimezone(PACIFIC)})
