"""Reconcile selected parents using complete LingXing Listing and ASIN sales receipts."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import json
import os

from assemble_reconciliation import PACIFIC, captured_metric
from campaign_evidence import complete_rows
from reconcile_30d import ASIN, ScopeError
from verify_lingxing_rolling import capture_times

SALES = {"sales_amount": "total_sales", "sales_orders": "total_orders", "sales_units": "total_units"}


def sale_observation(sources, day):
    if any(source not in sources for source in SALES):
        return None
    by_child = {}
    times = []
    for source, field in SALES.items():
        rows = complete_rows(sources, source, str(day))
        if rows is None:
            return None
        node = sources[source]
        if node.get("currency") != "USD":
            raise ScopeError(f"{day} {source} 的币种不符")
        stamp = capture_times(node, day, source)[1]
        if stamp > datetime.now(PACIFIC):
            raise ScopeError(f"{day} {source} 采集时间无效")
        times.append(stamp)
        seen = set()
        for index, row in enumerate(rows, 1):
            child = row.get("child_asin")
            if not isinstance(child, str) or not ASIN.fullmatch(child) or child in seen:
                raise ScopeError(f"{day} {source} 子 ASIN 无效或重复")
            seen.add(child)
            value = captured_metric(row, "value", field, str(day), index)
            by_child.setdefault(child, {})[field] = str(value) if field == "total_sales" else int(value)
    return max(times), by_child


def listing_observation(sources):
    node = sources.get("listing") or {}
    if not node.get("collected_to") or node.get("source_rows") != len(node.get("records") or ()):
        return None
    rows = complete_rows(sources, "listing", "Listing")
    if rows is None:
        return None
    stamp = datetime.fromisoformat(node["collected_to"])
    if stamp.utcoffset() is None or stamp > datetime.now(PACIFIC):
        raise ScopeError("Listing 缺少有效采集时间")
    parents = defaultdict(set)
    for row in rows:
        child, parent = row.get("child_asin"), row.get("parent_asin")
        if ASIN.fullmatch(child or "") and ASIN.fullmatch(parent or ""):
            parents[child].add(parent)
    # Keep conflicts visible. A multi-SKU child with one parent counts only once.
    return stamp, {child: sorted(values) for child, values in parents.items()}


def latest(old, new):
    if old is None:
        return new
    if new and new[0] == old[0] and new[1] != old[1]:
        raise ScopeError("相同采集时间的领星证据内容冲突")
    return new if new and new[0] > old[0] else old


def save(db, store, days, listing):
    with db.cursor() as cursor:
        cursor.executemany("""INSERT INTO public.dwd_child_sales_receipt AS s
            (store_id,report_date,source_sha256,observed_at,children) VALUES(%s,%s,%s,%s,%s::jsonb)
            ON CONFLICT(store_id,report_date) DO UPDATE SET source_sha256=excluded.source_sha256,
            observed_at=excluded.observed_at,children=excluded.children
            WHERE excluded.source_sha256<>s.source_sha256 OR excluded.observed_at>s.observed_at""",
            [(store, day, digest, item[0], json.dumps(item[1])) for day, (digest, item) in days.items() if item])
        if listing:
            cursor.execute("""INSERT INTO public.dwd_sales_listing AS s VALUES (%s,%s,%s::jsonb)
                ON CONFLICT(store_id) DO UPDATE SET observed_at=excluded.observed_at, parents=excluded.parents
                WHERE excluded.observed_at>s.observed_at""", (store, listing[0], json.dumps(listing[1])))


def sales_by_parent(matrix, parent_ids, start, end):
    """Use only days with the current published source revision. Missing days stay unknown."""
    from warehouse import DSN_ENV, connect

    from annual_workbench import parent_basis
    annual = parent_basis(matrix, parent_ids, start, end)
    if annual and (end <= max(annual["days"], default=start) or not os.environ.get(DSN_ENV)):
        return annual
    if not getattr(matrix, "lingxing_sid", None) or not os.environ.get(DSN_ENV):
        return annual
    with connect(os.environ[DSN_ENV]) as db:
        membership = db.execute("SELECT observed_at,parents FROM public.dwd_sales_listing WHERE store_id=%s",
                                (matrix.store_id,)).fetchone()
        if not membership:
            return annual
        stamp, owners = membership
        selected = set(parent_ids)
        children = {parent: set() for parent in selected}
        ambiguous = set()
        for child, parents in owners.items():
            for parent in selected.intersection(parents):
                if len(parents) != 1:
                    ambiguous.add(parent)
                children[parent].add(child)
        result = {}
        for day, facts in db.execute("""SELECT s.report_date,s.children FROM public.dwd_child_sales_receipt s
            JOIN public.dwd_load_day d USING(store_id,report_date,source_sha256)
            WHERE s.store_id=%s AND s.report_date BETWEEN %s AND %s""", (matrix.store_id, start, end)):
            result[day] = {
                parent: {field: sum((Decimal(facts.get(child, {}).get(field, 0)) for child in members), Decimal(0))
                         for field in SALES.values()}
                for parent, members in children.items() if members and parent not in ambiguous}
    if annual:
        # A different membership version must be reconciled before mixing date ranges.
        if annual["parents"] != children or ambiguous:
            return annual
        result.update(annual["days"])
    return {"listing_as_of": stamp.astimezone(PACIFIC).isoformat(), "parents": children, "days": result}


def day_totals(basis, day):
    rows = basis["days"].get(day, {})
    if not basis["parents"] or rows.keys() != basis["parents"].keys():
        return {field: None for field in SALES.values()}
    return {field: sum(row[field] for row in rows.values()) for field in SALES.values()}


def compare_parents(basis, matrix, report, dates):
    """Include the pilot's frozen membership for audit beside each Listing total."""
    if not basis:
        return []
    rows = []
    for parent in matrix.parents:
        asin = parent.parent_asin
        if asin not in basis["parents"]:
            continue
        confirmed = {c.child_asin for c in parent.children}
        full, pilot = {}, {}
        for field in SALES.values():
            values = [basis["days"].get(day, {}).get(asin, {}).get(field) for day in dates]
            frozen = [getattr(report.facts.get(day, {}).get(child), field, None) for day in dates for child in confirmed]
            for bucket, items in ((full, values), (pilot, frozen)):
                amount = sum(map(Decimal, items), Decimal(0)) if items and None not in items else None
                bucket[field] = (None if amount is None else str(amount) if field == "total_sales" else int(amount))
        rows.append({"parent_asin": asin, "listing": full, "pilot": pilot,
                     "listing_only": sorted(basis["parents"][asin] - confirmed),
                     "pilot_only": sorted(confirmed - basis["parents"][asin])})
    return rows
