"""Collect settlement-based LingXing cost, refund, and return evidence for the pilot."""
import argparse
import json
import os
import sys
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import httpx

from assemble_reconciliation import capture_with_digest, check_listing, collect_stock, read_json, records
from lingxing_openapi_probe import OPENAPI_ENV_KEYS, PACIFIC, PROFIT_MSKU_PATH, OpenApi, ProbeError, integer, money
from lingxing_sources_probe import decimal_json, optional_count, optional_text
from private_output import private_text
from reconcile_30d import Scope, ScopeError, parse_day

SETTLEMENT_STATUSES = ("Disbursed", "DisbursedAndPreSettled")
QUANTITIES = ("fbaSalesQuantity", "fbmSalesQuantity", "mcFbaFulfillmentFeesQuantity",
              "fbaReturnsSaleableQuantity", "fbaReturnsUnsaleableQuantity", "refundsQuantity")
SETTLEMENT_COMPONENTS = {
    "sales": "totalSalesAmount", "platform_income": "platformIncome", "platform_expense": "platformExpense",
    "total_cost": "totalCost", "tax": "grossProfitTax", "purchase_cost": "cgPriceTotal",
    "first_mile_cost": "cgTransportCostsTotal", "other_cost": "cgOtherCostsTotal",
    "platform_fee": "platformFee", "fba_delivery_fee": "fbaDeliveryFee",
    "multichannel_delivery_fee": "mcFbaDeliveryFee", "settlement_ads_cost": "totalAdsCost",
    "sales_refunds": "totalSalesRefunds", "fee_refunds": "totalFeeRefunds",
    "gross_profit_income": "grossProfitIncome",
}
SIGNED_AMOUNTS = ("cgPriceTotal", "cgTransportCostsTotal", "platformFee", "fbaDeliveryFee", "mcFbaDeliveryFee",
                  "totalSalesRefunds", "fbaSalesRefunds", "fbmSalesRefunds", "totalFeeRefunds",
                  "grossProfit", "grossProfitIncome", "grossRate", "fbaReturnsQuantityRate")
SETTLEMENT_AMOUNTS = tuple(dict.fromkeys((*SIGNED_AMOUNTS, *SETTLEMENT_COMPONENTS.values())))
UNIT_COSTS = {"cgUnitPrice": "hasCgPriceDetail", "cgTransportUnitCosts": "hasCgTransportCostsDetail"}


def settlement_windows(end, days):
    start = end - timedelta(days=days - 1)
    while start <= end:
        stop = min(start + timedelta(days=29), end)
        yield start, stop
        start = stop + timedelta(days=1)


def pilot_mskus(scope, listing):
    check_listing(scope, listing)
    result = {}
    for record in records(listing, "listing", "Listing"):
        child, msku = record.get("child_asin"), record.get("seller_sku")
        if child not in scope.parent_by_child or not msku:
            continue
        if not isinstance(msku, str) or result.get(msku, child) != child:
            raise ScopeError("Listing 的试点 MSKU 对应多个子 ASIN 或格式无效")
        result[msku] = child
    if set(result.values()) != set(scope.parent_by_child):
        raise ScopeError("Listing 缺少试点子 ASIN 的 MSKU 映射")
    return result


def inventory_evidence(scope, stock):
    if stock is None:
        return {}, dict.fromkeys(scope.parent_by_child, "缺少同店铺 FBA 快照")
    grouped = defaultdict(list)
    try:
        snapshot_rows = records(stock, "fba_inventory", "FBA")
    except ScopeError as exc:
        return {}, dict.fromkeys(scope.parent_by_child, str(exc))
    for row in snapshot_rows:
        child = row.get("child_asin")
        if not isinstance(child, str):
            return {}, dict.fromkeys(scope.parent_by_child, "FBA 快照缺少有效子 ASIN")
        grouped[child].append(row)
    quantities, unavailable = {}, {}
    for child, parent in scope.parent_by_child.items():
        selected = grouped[child]
        evidence = {"fba_inventory": {**stock["fba_inventory"], "records": selected,
                                     "source_rows": len(selected),
                                     "status": "records_returned" if selected else "empty_source"}}
        try:
            child_scope = replace(scope, parent_by_child={child: parent})
            quantities.update(collect_stock(child_scope, evidence))
        except ScopeError as exc:
            unavailable[child] = str(exc)
    return quantities, unavailable


def observed_amount(row, field):
    value = row.get(field)
    return None if value is None or value == "" else money(value, field, nonnegative=False)


def settlement_rows(api, sid, mskus, end, days, order_status):
    result, windows, keys = [], [], set()
    token = api.authenticate()
    for start, stop in settlement_windows(end, days):
        filters = {"sids": [sid], "monthlyQuery": False, "startDate": start.isoformat(), "endDate": stop.isoformat(),
                   "searchField": "seller_sku", "searchValue": sorted(mskus), "currencyCode": "USD",
                   "summaryEnabled": False, "orderStatus": order_status}
        fetched = api.offset_rows(token, PROFIT_MSKU_PATH, filters)
        for row in fetched:
            msku, child = optional_text(row, "msku"), optional_text(row, "asin")
            day = parse_day(row.get("postedDateLocale"), "利润报表结算日期")
            if (integer(row.get("sid"), "sid", minimum=1) != sid or row.get("countryCode") != "US"
                    or row.get("currencyCode") != "USD" or msku not in mskus or mskus[msku] != child
                    or not start <= day <= stop):
                raise ProbeError("利润报表明细超出试点店铺、MSKU、子体、结算日或美元范围")
            deferred = optional_text(row, "deferredSubStatusCode")
            key = (day, msku, child, deferred)
            if key in keys:
                raise ProbeError("利润报表出现重复的结算日、MSKU、ASIN 与延时状态")
            keys.add(key)
            fields = {field: optional_count(row, field) for field in QUANTITIES}
            fields.update({field: observed_amount(row, field) for field in (*UNIT_COSTS, *SETTLEMENT_AMOUNTS)})
            fields.update({field: optional_count(row, field) for field in UNIT_COSTS.values()})
            result.append({"settlement_date": day.isoformat(), "msku": msku, "child_asin": child,
                           "deferred_status": deferred, **fields})
        windows.append({"start_date": start.isoformat(), "end_date": stop.isoformat(), "report_rows": len(fetched)})
    return result, windows


def all_units(row, fields):
    values = [row[field] for field in fields]
    return None if None in values else sum(values)


def settlement_components(rows, missing_mskus):
    if missing_mskus or not rows:
        return dict.fromkeys(SETTLEMENT_COMPONENTS)
    components = {}
    for component, field in SETTLEMENT_COMPONENTS.items():
        values = [row.get(field) for row in rows]
        components[component] = None if None in values else sum(values)
    return components


def return_summary(rows, missing_mskus):
    sales = [all_units(row, QUANTITIES[:3]) for row in rows]
    returns = [all_units(row, QUANTITIES[3:5]) for row in rows]
    incomplete = bool(missing_mskus) or not rows
    result = {"sold_units": None if incomplete or None in sales else sum(sales),
              "returned_units": None if incomplete or None in returns else sum(returns)}
    sold, returned = result["sold_units"], result["returned_units"]
    result["return_rate_percent"] = (Decimal(returned * 100) / sold).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP) if sold and returned is not None else None
    for field in ("totalSalesRefunds", "grossProfit"):
        values = [row[field] for row in rows]
        result[field] = None if incomplete or None in values else sum(values)
    return result


def group_results(scope, mskus, rows, quantities, unavailable, parent_categories):
    by_child = defaultdict(list)
    for row in rows:
        by_child[row["child_asin"]].append(row)
    children, category_rows, category_missing = {}, defaultdict(list), defaultdict(set)
    for child, parent in scope.parent_by_child.items():
        entries = by_child[child]
        expected = {sku for sku, asin in mskus.items() if asin == child}
        missing = sorted(expected - {row["msku"] for row in entries})
        issues = {"missing_settlement_rows"} if missing else set()
        if child in unavailable:
            issues.add("unverified_fba_inventory")
        if any(all_units(row, QUANTITIES[:3]) is None for row in entries):
            issues.add("missing_sold_units")
        sales_rows = [row for row in entries if (all_units(row, QUANTITIES[:3]) or 0) > 0]
        if not sales_rows:
            issues.add("no_verified_sold_units")
        for field, detail in UNIT_COSTS.items():
            if any(row[field] is None or row[detail] == 0 for row in sales_rows):
                issues.add(f"missing_{field}")
            if any(row[field] is not None and row[field] <= 0 for row in sales_rows):
                issues.add(f"nonpositive_{field}")
        if any(row["grossProfit"] is None for row in entries):
            issues.add("missing_gross_profit")
        if any(row["platformFee"] is None for row in sales_rows):
            issues.add("missing_platform_fee")
        if any(row["fbaSalesQuantity"] and row["fbaDeliveryFee"] is None for row in sales_rows):
            issues.add("missing_fba_delivery_fee")
        if any(row["mcFbaFulfillmentFeesQuantity"] and row["mcFbaDeliveryFee"] is None for row in sales_rows):
            issues.add("missing_multichannel_delivery_fee")
        children[child] = {"parent_asin": parent, "missing_mskus": missing,
                           "fba_available": quantities.get(child), "inventory_reason": unavailable.get(child),
                           "profit_ready": not issues, "profit_blockers": sorted(issues),
                           "settlement_components": settlement_components(entries, missing),
                           **return_summary(entries, missing)}
        if (category := parent_categories.get(parent)) is not None:
            category_rows[category].extend(entries)
            category_missing[category].update(missing)
    categories = {name: {"missing_mskus": sorted(category_missing[name]),
                         **return_summary(entries, category_missing[name])}
                  for name, entries in category_rows.items()}
    return children, categories


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True, type=Path, help="已核定的父子 ASIN 与领星店铺范围")
    parser.add_argument("--listing-capture", required=True, type=Path, help="同店铺的私有 Listing 证据")
    parser.add_argument("--stock-capture", type=Path, help="同店铺的 FBA 快照，默认尝试 Listing 日包")
    parser.add_argument("--days", type=int, choices=(1, 30, 90), default=90, help="包含期末日，默认 90 天")
    parser.add_argument("--order-status", choices=SETTLEMENT_STATUSES, default="Disbursed")
    parser.add_argument("--output", required=True, type=Path, help="服务端私有目录内的新 JSON 文件")
    args = parser.parse_args(argv)
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("证据输出目录须已存在，文件名须可用")

    env = {key: os.environ.get(key) for key in OPENAPI_ENV_KEYS}
    if missing := [key for key, value in env.items() if not value]:
        print(json.dumps({"status": "pending_configuration", "missing": missing}))
        return 2
    app_id, app_secret, raw_sid = (env[key] for key in OPENAPI_ENV_KEYS)
    try:
        if len(app_id.encode("utf-8")) not in (16, 24, 32):
            raise ProbeError("领星 OpenAPI 的 AppID 无法用作平台要求的签名密钥")
        sid = integer(raw_sid, "sid", minimum=1)
        spec = read_json(args.scope)
        scope = Scope.from_json(spec)
        if type(spec.get("lingxing_sid")) is not int or spec["lingxing_sid"] != sid:
            raise ScopeError("利润取证范围与配置中的领星店铺 sid 不同")
        if scope.end >= datetime.now(PACIFIC).date() or scope.end.toordinal() < args.days:
            raise ScopeError("利润取证只使用已结束的美西结算日")
        categories = spec.get("parent_categories")
        if categories is not None and (not isinstance(categories, dict) or categories.keys() != spec["parents"].keys()
                or any(not isinstance(name, str) or not name.strip() for name in categories.values())):
            raise ScopeError("退货子类目配置须给每个试点父体填写有效类目")
        listing, listing_hash = capture_with_digest(args.listing_capture, sid)
        mskus = pilot_mskus(scope, listing)
        stock, stock_hash = capture_with_digest(args.stock_capture, sid) if args.stock_capture else (
            (listing, listing_hash) if "fba_inventory" in listing else (None, None)
        )
        quantities, unavailable = inventory_evidence(scope, stock)
        with httpx.Client(follow_redirects=False, timeout=20) as transport:
            api = OpenApi(transport, app_id, app_secret)
            rows, windows = settlement_rows(api, sid, mskus, scope.end, args.days, args.order_status)
        children, by_category = group_results(scope, mskus, rows, quantities, unavailable, categories or {})
        report = {"purpose": "lingxing_settlement_profit_audit", "date_basis": "settlement_date", "store_id": scope.store,
                  "timezone": "America/Los_Angeles", "currency": "USD", "sid": sid,
                  "order_status": args.order_status, "windows": windows, "inventory_date": scope.inventory_date.isoformat(),
                  "source_sha256": {"listing": listing_hash, "stock": stock_hash},
                  "children": children, "category_results": by_category, "source_rows": rows}
        with private_text(args.output) as out:
            json.dump(report, out, ensure_ascii=False, indent=2, default=decimal_json)
            out.write("\n")
    except (ProbeError, ScopeError) as exc:
        print(json.dumps({"status": "failed", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, httpx.HTTPError, ValueError):
        print(json.dumps({"status": "failed", "reason": "结算报表请求或私有证据读写失败"},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"status": "captured" if rows else "empty_source", "windows": len(windows),
                      "report_rows": len(rows), "pilot_children": len(children), "categories": len(by_category),
                      "profit_ready_children": sum(item["profit_ready"] for item in children.values())}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
