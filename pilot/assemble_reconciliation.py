"""Prepare the observed 30-day reconciliation CSV from private LingXing captures."""
import argparse
import csv
import hashlib
import io
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from private_output import private_text
from reconcile_30d import AD_CLICKS, DIRECT_AD_SALES, METRICS, MONEY_FIELDS, Scope, ScopeError, parse_day, read_metric, unique_json_object

TZ = "America/Los_Angeles"
PACIFIC = ZoneInfo(TZ)
AD_FIELDS = ("spend", "ad_sales", "ad_orders", "ad_units")
OUTPUT_FIELDS = ("store_id", "report_date", "parent_asin", "child_asin", "currency", *METRICS, DIRECT_AD_SALES, AD_CLICKS)
BRAND_FIELDS = {"sid", "report_date", "child_asin", "currency", *AD_FIELDS}


def decode_json(content):
    return json.loads(content.decode("utf-8-sig"), parse_float=Decimal,
                      object_pairs_hook=unique_json_object)


def read_json(path):
    return decode_json(path.read_bytes())


def source_scope(payload, sid, day=None):
    if not isinstance(payload, dict) or (
        payload.get("purpose"), payload.get("marketplace"), payload.get("currency"), payload.get("timezone")
    ) != ("source_probe", "US", "USD", TZ):
        raise ScopeError("取数证据与美国站、美元、美西业务日口径不一致")
    if type(payload.get("sid")) is not int or payload["sid"] != sid:
        raise ScopeError("取数证据与试点店铺 sid 不一致")
    if day is not None and payload.get("report_date") != day.isoformat():
        raise ScopeError(f"取数证据日期与 {day} 不一致")
    sources = payload.get("sources")
    if not isinstance(sources, dict):
        raise ScopeError("取数证据缺少各来源的报告")
    return sources


def records(sources, name, label):
    item = sources.get(name)
    if not isinstance(item, dict) or item.get("status") not in {"records_returned", "empty_source"}:
        raise ScopeError(f"{label} 缺少成功采集的 {name} 来源")
    rows, count = item.get("records"), item.get("source_rows")
    if (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
            or type(count) is not int or len(rows) > count
            or (item["status"] == "empty_source" and (count or rows))
            or (item["status"] == "records_returned" and not rows)):
        raise ScopeError(f"{label} 的 {name} 明细与来源状态不一致")
    return rows


def selected_values(scope, row, label):
    child = row.get("child_asin")
    if not isinstance(child, str):
        raise ScopeError(f"{label} 缺少有效子 ASIN")
    return child if child in scope.parent_by_child else None


def captured_metric(row, source_field, metric, label, line):
    value = row.get(source_field)
    raw = None if value is None else str(value)
    if raw is not None and metric in MONEY_FIELDS:
        whole, dot, fractional = raw.partition(".")
        if len(fractional) > 4 and set(fractional[4:]) == {"0"}:
            raw = whole + dot + fractional[:4]
    return read_metric(raw, metric, label, line)


def check_listing(scope, sources):
    covered = set()
    for row in records(sources, "listing", "Listing"):
        child = selected_values(scope, row, "Listing")
        if child and row.get("parent_asin") is not None:
            if row["parent_asin"] != scope.parent_by_child[child]:
                raise ScopeError(f"Listing 中 {child} 的父体与试点范围不同")
            covered.add(child)
    if missing := sorted(scope.parent_by_child.keys() - covered):
        raise ScopeError(f"Listing 缺少 {missing[0]} 的有效父体映射")


def stock_interval(scope, stamp):
    if stamp.get("stock_time_basis") != "current_query_interval":
        raise ScopeError("FBA 证据缺少当前库存采集时间口径")
    moments = []
    for field in ("collected_from", "collected_to"):
        try:
            value = datetime.fromisoformat(stamp[field])
        except (KeyError, TypeError, ValueError) as exc:
            raise ScopeError("FBA 证据缺少有效的库存采集时间") from exc
        if value.utcoffset() is None or value.astimezone(PACIFIC).date() != scope.inventory_date:
            raise ScopeError("FBA 采集时间与范围文件中的库存快照日不同")
        moments.append(value)
    if moments[0] > moments[1] or moments[1] > datetime.now(PACIFIC):
        raise ScopeError("FBA 库存采集时间范围无效")
    return tuple(moments)


def scoped_stock_rows(scope, sources):
    rows = records(sources, "fba_inventory", "FBA")
    stock_interval(scope, sources["fba_inventory"])
    seen = set()
    for line, row in enumerate(rows, 1):
        child = selected_values(scope, row, "FBA")
        if not child:
            continue
        stock_scope = row.get("scope")
        if stock_scope not in ("selected_store", "shared_pool_pending"):
            raise ScopeError("FBA 库存归属与试点店铺不一致")
        key = tuple(row.get(field) for field in ("seller_sku", "fnsku", "warehouse", "warehouse_type"))
        if any(value is not None and not isinstance(value, str) for value in key) or (child, stock_scope, key) in seen:
            raise ScopeError("FBA 证据包含重复或无效的仓库 SKU 明细")
        seen.add((child, stock_scope, key))
        yield line, child, row


def collect_stock(scope, sources):
    inventory = {}
    for line, child, row in scoped_stock_rows(scope, sources):
        count = captured_metric(row, "afn_fulfillable_quantity", "fba_available", "FBA", line)
        if row.get("scope") == "shared_pool_pending":
            if count:
                raise ScopeError(f"FBA 共享库存 {child} 的店铺归属尚待核验")
            continue
        inventory[child] = inventory.get(child, Decimal(0)) + count
    if missing := sorted(scope.parent_by_child.keys() - inventory.keys()):
        raise ScopeError(f"FBA 证据缺少 {missing[0]} 的店铺可售库存")
    return inventory


def confirmed_zero_days(spec, scope, *, key="confirmed_zero_sales", label="销售额"):
    evidence = spec.get(key, {})
    if not isinstance(evidence, dict):
        raise ScopeError(f"已核实为零的日{label}说明须按日期和子 ASIN 填写")
    result = set()
    for day, children in evidence.items():
        parsed = parse_day(day, f"{label}零值日期")
        if not scope.start <= parsed <= scope.end or not isinstance(children, dict):
            raise ScopeError(f"{label}零值说明超出试点日期范围")
        for child, reason in children.items():
            if child not in scope.parent_by_child or not isinstance(reason, str) or not reason.strip():
                raise ScopeError(f"{label}零值说明需要试点子 ASIN 和来源凭据")
            result.add((parsed, child))
    return result


def read_brand(stream, scope, sid):
    if stream is None:
        return {}
    reader = csv.DictReader(stream, strict=True)
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames) or (
        not BRAND_FIELDS.issubset(reader.fieldnames)
    ):
        raise ScopeError("SB/SBV 分摊 CSV 缺少列或有重复列名")
    result = {}
    for row in reader:
        date = parse_day(row["report_date"], "SB/SBV 分摊业务日期")
        child = row["child_asin"]
        key = (date, child)
        if (None in row or row["sid"] != str(sid) or row["currency"] != "USD" or
                child not in scope.parent_by_child or not scope.start <= date <= scope.end or key in result):
            raise ScopeError("SB/SBV 分摊记录重复或超出试点店铺、子体、日期和币种范围")
        result[key] = {field: read_metric(row[field], field, "SB/SBV 分摊", reader.line_num)
                       for field in AD_FIELDS}
        raw_direct = row.get(DIRECT_AD_SALES)
        if raw_direct and raw_direct.strip():
            result[key][DIRECT_AD_SALES] = read_metric(raw_direct, DIRECT_AD_SALES, "SB/SBV 分摊", reader.line_num)
        raw_clicks = row.get(AD_CLICKS)
        if raw_clicks and raw_clicks.strip():
            result[key][AD_CLICKS] = read_metric(raw_clicks, AD_CLICKS, "SB/SBV 分摊", reader.line_num)
    return result


def requires_brand(sources, day):
    activity = False
    for name, fields in (
        ("sb_campaigns", AD_FIELDS),
        ("sb_purchases", ("ad_sales_14d", "ad_orders_14d", "ad_units_14d")),
    ):
        for line, row in enumerate(records(sources, name, day.isoformat()), 1):
            if row.get("report_date") != day.isoformat():
                raise ScopeError(f"{day} 的 {name} 明细日期与取数证据不同")
            for field in fields:
                if row.get(field) is None or captured_metric(row, field, field.removesuffix("_14d"), name, line):
                    activity = True
    return activity


def brand_click_count(sources, day):
    rows = records(sources, "sb_campaigns", day.isoformat())
    if len(rows) != sources["sb_campaigns"]["source_rows"] or any(row.get("clicks") is None for row in rows):
        return None
    return sum(captured_metric(row, "clicks", AD_CLICKS, "SB 活动日报", line)
               for line, row in enumerate(rows, 1))


def daily_values(scope, sources, day, zeros, brand):
    sales = {}
    for line, row in enumerate(records(sources, "sales_amount", day.isoformat()), 1):
        child = selected_values(scope, row, "销售额")
        if child:
            if child in sales:
                raise ScopeError(f"{day} 的销售额证据包含重复子 ASIN")
            sales[child] = captured_metric(row, "value", "total_sales", "销售额", line)
    values = {child: dict.fromkeys(AD_FIELDS, Decimal(0)) for child in scope.parent_by_child}
    brand_required = requires_brand(sources, day)
    brand_clicks = brand_click_count(sources, day)
    allocated = sum(brand.get((day, child), {}).get(AD_CLICKS, 0) for child in values)
    if brand_clicks is not None and allocated > brand_clicks:
        raise ScopeError(f"{day} 的 SB/SBV 子体分摊点击超过领星活动点击")
    confirmed_zeros = 0
    for child, current in values.items():
        key = (day, child)
        if child not in sales and key in zeros:
            sales[child] = Decimal(0)
            confirmed_zeros += 1
        if child not in sales:
            raise ScopeError(f"{day} {child} 的总销售额尚未返回或确认为零")
        if key in zeros and sales[child]:
            raise ScopeError(f"{day} {child} 的已确认零值与领星销售额不同")
        current["total_sales"] = sales[child]
        current[DIRECT_AD_SALES] = None if brand_required else Decimal(0)
        current[AD_CLICKS] = Decimal(0) if brand_clicks == 0 else None
        if brand_required and key not in brand:
            raise ScopeError(f"{day} {child} 缺少领星确认的 SB/SBV 子 ASIN 分摊")
        if key in brand:
            if not brand_required and any(amount for field, amount in brand[key].items() if field != AD_CLICKS):
                raise ScopeError(f"{day} 的非零 SB/SBV 分摊与已采集的零活动来源不一致")
            current.update({field: amount for field, amount in brand[key].items() if field != AD_CLICKS or brand_clicks is not None})

    for option, ad_type in (("sp_products", "SP"), ("sd_products", "SD")):
        seen = set()
        products = records(sources, option, day.isoformat())
        if len(products) != sources[option]["source_rows"]:
            for current in values.values():
                current[AD_CLICKS] = None
        for line, row in enumerate(products, 1):
            child = selected_values(scope, row, option)
            if not child:
                continue
            campaign, group = row.get("campaign_id"), row.get("ad_group_id")
            if (row.get("report_date") != day.isoformat() or row.get("ad_type") != ad_type
                    or not isinstance(campaign, str) or not campaign or not isinstance(group, str) or not group
                    or (child, campaign, group) in seen):
                raise ScopeError(f"{day} 的 {option} 含有重复或范围不一致的广告明细")
            seen.add((child, campaign, group))
            for field in AD_FIELDS:
                values[child][field] += captured_metric(row, field, field, option, line)
            observed = row.get(DIRECT_AD_SALES)
            direct = captured_metric(row, DIRECT_AD_SALES, DIRECT_AD_SALES, option, line) if observed is not None else None
            prior_direct = values[child][DIRECT_AD_SALES]
            values[child][DIRECT_AD_SALES] = None if direct is None or prior_direct is None else prior_direct + direct
            prior_clicks = values[child][AD_CLICKS]
            clicks = captured_metric(row, "clicks", AD_CLICKS, option, line) if row.get("clicks") is not None else None
            values[child][AD_CLICKS] = None if prior_clicks is None or clicks is None else prior_clicks + clicks
    return values, confirmed_zeros, brand_required


def assemble(scope, inputs, stock, listings, zeros, brand):
    check_listing(scope, listings)
    inventory = collect_stock(scope, stock)
    confirmed_zeros, brand_days = 0, 0
    rows = []
    for day in scope.days:
        values, used_zeros, used_brand = daily_values(scope, inputs[day], day, zeros, brand)
        confirmed_zeros += used_zeros
        brand_days += int(used_brand)
        for child, metrics in sorted(values.items()):
            stock_value = inventory[child] if day == scope.inventory_date else ""
            rows.append(row_for(scope, day, child, metrics, stock_value))
    if scope.inventory_date not in inputs:
        for child, stock_value in sorted(inventory.items()):
            rows.append(row_for(scope, scope.inventory_date, child, {}, stock_value))
    for line, row in enumerate(rows, 1):
        for metric in (*METRICS, DIRECT_AD_SALES, AD_CLICKS):
            if row.get(metric) not in (None, ""):
                raw = str(row[metric])
                read_metric(raw, metric, "整理结果", line)
    return rows, confirmed_zeros, brand_days


def row_for(scope, day, child, metrics, stock):
    return {"store_id": scope.store, "report_date": day.isoformat(), "parent_asin": scope.parent_by_child[child],
            "child_asin": child, "currency": "USD", "fba_available": stock, **metrics}


def capture_with_digest(path, sid, day=None):
    data = path.read_bytes()
    return source_scope(decode_json(data), sid, day), hashlib.sha256(data).hexdigest()


def prepare_observed(scope_raw, captures, *, stock_capture=None, listing_capture=None, brand_allocation=None,
                     include_receipt=False):
    spec = decode_json(scope_raw)
    scope = Scope.from_json(spec)
    if scope.end >= datetime.now(PACIFIC).date():
        raise ScopeError("30 天对账仅接受已结束的美西业务日")
    sid = spec.get("lingxing_sid")
    if type(sid) is not int or not 1 <= sid <= 2 ** 63 - 1:
        raise ScopeError("试点范围缺少有效的领星 OpenAPI 店铺 lingxing_sid")
    inputs, days = {}, {}
    for day in scope.days:
        path = captures / f"lingxing-sources-{day}.json"
        if not path.is_file():
            raise ScopeError(f"缺少 {day} 的领星取数证据文件")
        inputs[day], days[day.isoformat()] = capture_with_digest(path, sid, day)
    final = inputs[scope.end], days[scope.end.isoformat()]
    stock, stock_hash = capture_with_digest(stock_capture, sid) if stock_capture else final
    listings, listing_hash = capture_with_digest(listing_capture, sid) if listing_capture else final
    brand, brand_hash = {}, None
    if brand_allocation:
        data = brand_allocation.read_bytes()
        brand = read_brand(io.StringIO(data.decode("utf-8-sig"), newline=""), scope, sid)
        brand_hash = hashlib.sha256(data).hexdigest()
    output, zeros, days_with_brand = assemble(scope, inputs, stock, listings, confirmed_zero_days(spec, scope), brand)
    csv_text = io.StringIO(newline="")
    writer = csv.DictWriter(csv_text, fieldnames=OUTPUT_FIELDS)
    writer.writeheader()
    writer.writerows(output)
    content = csv_text.getvalue()
    report = {"status": "prepared_observed_csv", "day_count": len(inputs), "row_count": len(output),
              "verified_zero_sales_rows": zeros, "days_with_sb_sbv_allocation": days_with_brand}
    if include_receipt:
        start, end = stock_interval(scope, stock["fba_inventory"])
        report["receipt"] = {
            "purpose": "lingxing_30d_observed", "store_id": scope.store, "sid": sid, "timezone": TZ, "currency": "USD",
            "start_date": str(scope.start), "end_date": str(scope.end), "inventory_date": str(scope.inventory_date),
            "parent_by_child": scope.parent_by_child,
            "inventory_collected_from": start.isoformat(), "inventory_collected_to": end.isoformat(),
            "observed_sha256": hashlib.sha256(content.encode("utf-8-sig")).hexdigest(),
            "source_sha256": {"scope": hashlib.sha256(scope_raw).hexdigest(), "days": days,
                              "listing": listing_hash, "stock": stock_hash, "brand_allocation": brand_hash},
        }
    return content, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True, type=Path, help="试点范围 JSON，含官方 lingxing_sid")
    parser.add_argument("--captures", required=True, type=Path, help="按业务日保存取数证据的私有目录")
    parser.add_argument("--stock-capture", type=Path, help="FBA 证据，默认取区间最后一个日包")
    parser.add_argument("--listing-capture", type=Path, help="Listing 证据，默认取区间最后一个日包")
    parser.add_argument("--brand-allocation", type=Path, help="来自领星已确认口径的 SB/SBV 子 ASIN CSV")
    parser.add_argument("--output", required=True, type=Path, help="私有目录内新建的实际结果 CSV")
    parser.add_argument("--include-receipt", action="store_true", help="向私有日志输出可追溯的来源指纹与库存采集时段")
    args = parser.parse_args(argv)
    try:
        content, report = prepare_observed(args.scope.read_bytes(), args.captures, stock_capture=args.stock_capture,
                                           listing_capture=args.listing_capture, brand_allocation=args.brand_allocation,
                                           include_receipt=args.include_receipt)
        with private_text(args.output, encoding="utf-8-sig", newline="") as stream:
            stream.write(content)
    except ScopeError as exc:
        print(json.dumps({"status": "incomplete_input", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, UnicodeError, json.JSONDecodeError, csv.Error):
        print(json.dumps({"status": "file_error", "reason": "取数证据无法读取或结果 CSV 无法新建"},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
