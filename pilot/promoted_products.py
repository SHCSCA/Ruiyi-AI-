"""Same-day promoted product evidence, including products outside the pilot."""
from collections import defaultdict
from datetime import date
import json
import os
from pathlib import Path

from assemble_reconciliation import read_json, source_scope
from campaign_evidence import complete_rows
from reconcile_30d import ASIN, ScopeError
import parent_sales


def collect_groups(sources, day):
    result = {}
    for kind in ("SP", "SD"):
        products = complete_rows(sources, kind.lower() + "_products", str(day))
        campaigns = complete_rows(sources, kind.lower() + "_campaigns", str(day))
        if products is None:
            continue
        profiles = defaultdict(set)
        for row in campaigns or ():
            if row.get("profile_id"):
                profiles[str(row["campaign_id"])].add(str(row["profile_id"]))
        children = defaultdict(set)
        for row in products:
            asin = row.get("child_asin")
            if row.get("report_date") != str(day) or row.get("ad_type") != kind or not ASIN.fullmatch(asin or ""):
                raise ScopeError("推广商品日期、类型或 ASIN 不符")
            campaign, group = str(row["campaign_id"]), str(row["ad_group_id"])
            children[campaign, group].add(asin)
        for (campaign, group), variants in children.items():
            accounts = profiles[campaign]
            result[f"{kind}:{campaign}:{group}"] = [next(iter(accounts)) if len(accounts) == 1 else None, sorted(variants)]
    return result


def save_group_days(db, store, observations):
    with db.cursor() as cursor:
        cursor.executemany("""INSERT INTO public.dwd_promoted_groups AS g
            (store_id,report_date,source_sha256,groups) VALUES(%s,%s,%s,%s::jsonb)
            ON CONFLICT(store_id,report_date) DO UPDATE SET source_sha256=excluded.source_sha256, groups=excluded.groups
            WHERE (g.source_sha256,g.groups) IS DISTINCT FROM (excluded.source_sha256,excluded.groups)""",
            [(store, day, digest, json.dumps(groups)) for day, (digest, groups) in observations.items()])


def group_days(db, store, start, end):
    return {str(day): groups for day, groups in db.execute("""SELECT g.report_date,g.groups
        FROM public.dwd_promoted_groups g JOIN public.dwd_load_day d USING(store_id,report_date,source_sha256)
        WHERE g.store_id=%s AND g.report_date BETWEEN %s AND %s""", (store, start, end))}


def sku_directory(matrix, env):
    from warehouse import LISTING_ENV

    listing = env.get(LISTING_ENV)
    if not listing or not getattr(matrix, "lingxing_sid", None):
        return {}
    rows = complete_rows(source_scope(read_json(Path(listing)), matrix.lingxing_sid), "listing", "Listing") or []
    by_sku = defaultdict(set)
    for row in rows:
        if row.get("seller_sku") and row.get("child_asin"):
            by_sku[row["seller_sku"]].add(row["child_asin"])
    allowed = {c.child_asin for p in matrix.parents for c in p.children}
    result = defaultdict(list)
    for sku, children in by_sku.items():
        if len(children) == 1 and (child := next(iter(children))) in allowed:
            result[child].append(sku)
    return result


def restore_receipts(archive, start, end, *, with_sales=False):
    """Add membership to existing days only if their accepted daily source hash matches."""
    from lingxing_capture_batch import RECONCILIATION_SOURCES, ROLLING_SOURCES, day_summary
    from warehouse import DSN_ENV, configured_store, connect, initialize, lock_store, warehouse_inputs

    store, sid, _ = configured_store(warehouse_inputs(os.environ))
    with connect(os.environ[DSN_ENV]) as db:
        initialize(db)
        expected = dict(db.execute("""SELECT report_date,source_sha256 FROM public.dwd_load_day
            WHERE store_id=%s AND report_date BETWEEN %s AND %s""", (store, start, end)))
        matched, sales = {}, {}
        newest_listing = None
        for path in sorted(archive.glob("*/lingxing-sources-????-??-??.json")):
            day = date.fromisoformat(path.stem[-10:])
            if day not in expected or day in matched and not with_sales:
                continue
            payload = read_json(path)
            if payload.get("sid") != sid:
                continue
            sources = source_scope(payload, sid, day)
            if with_sales:
                newest_listing = parent_sales.latest(newest_listing, parent_sales.listing_observation(sources))
            for fields in (ROLLING_SOURCES, RECONCILIATION_SOURCES):
                if not set(fields) <= sources.keys():
                    continue
                try:
                    digest = day_summary(payload, sid, day, fields)["data_sha256"]
                except ScopeError:
                    continue
                if digest == expected[day]:
                    if day not in matched:
                        matched[day] = expected[day], collect_groups(sources, day)
                    if with_sales:
                        sales[day] = parent_sales.latest(sales.get(day), parent_sales.sale_observation(sources, day))
                    break
        if set(expected) != set(matched) or not matched:
            raise ScopeError("缺少与已发布日包一致的推广证据 " + str(sorted(set(expected) - set(matched))))
        lock_store(db, store)
        current = dict(db.execute("""SELECT report_date,source_sha256 FROM public.dwd_load_day
            WHERE store_id=%s AND report_date BETWEEN %s AND %s""", (store, start, end)))
        if current != expected:
            raise ScopeError("恢复期间日包版本已变化")
        save_group_days(db, store, matched)
        if with_sales:
            if newest_listing is None or any(not sales.get(day) for day in expected):
                raise ScopeError("缺少完整的 Listing 或订单、件数、销售额日包")
            parent_sales.save(db, store, {day: (expected[day], sales[day]) for day in expected}, newest_listing)
        return {"days": len(matched), "groups": sum(len(groups) for _, groups in matched.values())}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="从已归档的领星日包恢复推广商品关系")
    parser.add_argument("archive", type=Path)
    parser.add_argument("start", type=date.fromisoformat)
    parser.add_argument("end", type=date.fromisoformat)
    parser.add_argument("--with-sales", action="store_true", help="同时恢复完整父体销售证据")
    args = parser.parse_args()
    print(json.dumps(restore_receipts(args.archive, args.start, args.end, with_sales=args.with_sales)))
