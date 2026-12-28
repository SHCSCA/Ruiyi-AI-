"""Read the documented report sources needed for the first-week LingXing audit."""
import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import httpx

from lingxing_openapi_probe import (
    FBA_PATH, LISTING_PATH, OPENAPI_ENV_KEYS, PACIFIC, PRODUCT_PERFORMANCE_PATH, REPORT_PATH, SALES_PATH, SB_CAMPAIGN_PATH,
    SB_CAMPAIGN_SETTINGS_PATH, SB_CREATIVE_REPORT_PATH, SB_CREATIVE_SETTINGS_PATH, SB_PURCHASED_PATH,
    SD_CAMPAIGN_PATH, SD_CAMPAIGN_SETTINGS_PATH, SD_PRODUCT_PATH,
    SP_CAMPAIGN_PATH, SP_CAMPAIGN_SETTINGS_PATH, SP_SEARCH_PATH,
    OpenApi, ProbeError, RateLimitError, TransientRequestError, integer, money, report_groups, require_ad_host,
)
from lingxing_sync_log import DIR_ENV, journal_state
from private_output import private_text

AD_SOURCE_PATHS = {
    "sp_products": REPORT_PATH,
    "sd_products": SD_PRODUCT_PATH,
    "sp_campaigns": SP_CAMPAIGN_PATH,
    "sd_campaigns": SD_CAMPAIGN_PATH,
    "sb_campaigns": SB_CAMPAIGN_PATH,
    "sb_purchases": SB_PURCHASED_PATH,
}
CAMPAIGN_TYPES = {"sp_campaigns": "SP", "sd_campaigns": "SD"}
CAMPAIGN_SETTINGS = {
    "sp_campaign_settings": ("SP", SP_CAMPAIGN_SETTINGS_PATH),
    "sd_campaign_settings": ("SD", SD_CAMPAIGN_SETTINGS_PATH),
    "sb_campaign_settings": ("SB/SBV", SB_CAMPAIGN_SETTINGS_PATH),
}
CREATIVE_DAILY = "sb_creative_daily"
CREATIVE_SETTINGS = "sb_creative_settings"
AD_SNAPSHOTS = (*CAMPAIGN_SETTINGS, CREATIVE_SETTINGS)
SALES_TYPES = {"sales_amount": 1, "sales_units": 2, "sales_orders": 3}
SEARCH_TYPES = {"sp_search_keywords": "keyword", "sp_search_targets": "target"}
PRODUCT_PERFORMANCE = "product_performance"
PERFORMANCE_AD_AMOUNTS = {
    "spend": ("ads_sp_cost", "ads_sd_cost", "shared_ads_sb_cost", "shared_ads_sbv_cost"),
    "ad_sales": ("ads_sp_sales", "ads_sd_sales", "shared_ads_sb_sales", "shared_ads_sbv_sales"),
}
SOURCE_NAMES = ("listing", *SALES_TYPES, PRODUCT_PERFORMANCE, "fba_inventory", *AD_SOURCE_PATHS, CREATIVE_DAILY,
                *SEARCH_TYPES, *AD_SNAPSHOTS)
CREATIVE_TYPES = {"VIDEO": "SBV", "PRODUCT_COLLECTION": "SB", "MANUAL_COLLECTION": "SB"}
CREATIVE_KEY = ("profile_id", "campaign_id", "ad_group_id", "ad_creative_id")
FBA_FIELDS = (
    "afn_fulfillable_quantity", "afn_reserved_quantity", "afn_inbound_working_quantity",
    "afn_inbound_shipped_quantity", "afn_inbound_receiving_quantity",
)


def asin(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9]{10}", value):
        raise ProbeError("领星报表缺少有效子 ASIN")
    return value


def optional_count(row, field):
    value = row.get(field)
    return None if value is None or value == "" else integer(value, field)


def optional_text(row, field):
    value = row.get(field)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ProbeError(f"领星字段 {field} 的类型与报表契约不符")
    return value


def optional_money(row, field):
    value = row.get(field)
    return None if value is None or value == "" else money(value, field)


def listing_rows(rows, sid):
    listings = []
    mapping = {}
    for row in rows:
        if integer(row.get("sid"), "sid", minimum=1) != sid:
            raise ProbeError("Listing 返回了其他店铺的明细")
        child = asin(row.get("asin"))
        parent = row.get("parent_asin")
        if isinstance(parent, str) and re.fullmatch(r"[A-Z0-9]{10}", parent) and parent != child:
            if child in mapping and mapping[child] != parent:
                raise ProbeError("同一子 ASIN 的 Listing 返回了多个父 ASIN")
            mapping[child] = parent
        else:
            parent = None
        listings.append({"child_asin": child, "parent_asin": parent,
                         "seller_sku": optional_text(row, "seller_sku"), "status": optional_count(row, "status")})
    keys = [(r["child_asin"], r["seller_sku"]) for r in listings if r["seller_sku"]]
    if len(set(keys)) < len(keys):
        raise ProbeError("Listing 分页包含重复的 ASIN 与卖家 SKU")
    return listings, {"parent_mapped_child_count": len(mapping),
                      "unmapped_listing_rows": sum(r["parent_asin"] is None for r in listings),
                      "missing_seller_sku_rows": sum(not r["seller_sku"] for r in listings)}


def sales_rows(rows, sid, day, kind):
    values = {}
    for row in rows:
        if row.get("r_date") != day or integer(row.get("sid"), "sid", minimum=1) != sid:
            raise ProbeError("销售统计返回了其他店铺或日期的明细")
        if row.get("currency_code") != "USD":
            raise ProbeError("销售统计不是美国站美元口径")
        child = asin(row.get("asin"))
        if child in values:
            raise ProbeError("ASIN 维度销售统计出现重复 ASIN")
        value = row.get("map_value")
        values[child] = money(value, "map_value", nonnegative=False) if kind == "sales_amount" else (
            integer(value, "map_value")
        )
    return [{"child_asin": k, "value": v} for k, v in sorted(values.items())], {"currency": "USD"}


def report_percentage(numerator, denominator):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return (Decimal(100 * numerator) / denominator).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def product_performance_rows(rows, sid):
    result = {}
    for row in rows:
        entries = row.get("asins")
        ids = row.get("sids")
        if (not isinstance(ids, list) or not ids or any(integer(v, "sid", minimum=1) != sid for v in ids)
                or not isinstance(entries, list) or not entries or row.get("currency_code") != "USD"):
            raise ProbeError("产品表现缺少美国站单店铺、子 ASIN 或美元范围")
        children = set()
        for item in entries:
            if not isinstance(item, dict) or integer(item.get("sid"), "sid", minimum=1) != sid:
                raise ProbeError("产品表现包含其他店铺的子 ASIN")
            children.add(asin(item.get("asin")))
        if len(children) != 1:
            raise ProbeError("产品表现返回了混合子 ASIN")
        child, = children
        if child in result:
            raise ProbeError("产品表现重复返回同一子 ASIN")
        values = {key: optional_count(row, field) for key, field in (
            ("total_units", "volume"), ("total_orders", "order_items"),
            ("sessions", "sessions_total"), ("page_views", "page_views_total"),
            ("b2b_units", "b2b_volume"), ("b2b_orders", "b2b_order_items"),
            ("promotion_units", "promotion_volume"), ("promotion_orders", "promotion_order_items"),
            ("ad_orders", "ad_order_quantity"),
            ("ad_units", "ads_sales_volume_quantity"),
            ("ad_clicks", "clicks"),
            *((field, field) for field in ("sessions_mobile", "page_views_mobile")),
        )}
        amounts = {key: None if row.get(field) in (None, "") else money(row[field], field, nonnegative=False)
                   for key, field in (("total_sales", "amount"), ("b2b_sales", "b2b_amount"),
                                      ("promotion_sales", "promotion_amount"), ("volume_cvr_provider", "volume_cvr"),
                                      ("tacos_provider", "tacos"), ("spend", "spend"), ("ad_sales", "ad_sales_amount"),
                                      *((field, field) for fields in PERFORMANCE_AD_AMOUNTS.values() for field in fields))}
        units, sessions = values["total_units"], values["sessions"]
        total_orders, ad_orders = values["total_orders"], values["ad_orders"]
        natural = total_orders - ad_orders if (
            total_orders is not None and ad_orders is not None and ad_orders <= total_orders
        ) else None
        values["unit_session_percentage"] = report_percentage(units, sessions)
        values["natural_orders_derived"] = natural
        values["natural_order_percentage"] = report_percentage(natural, total_orders)
        values["tacos_percentage"] = report_percentage(amounts["spend"], amounts["total_sales"])
        result[child] = {"child_asin": child, **values, **amounts}
    return [result[child] for child in sorted(result)], {
        "currency": "USD", "missing_sessions_rows": sum(row["sessions"] is None for row in result.values()),
        "missing_page_views_rows": sum(row["page_views"] is None for row in result.values()),
        "zero_sessions_rows": sum(row["sessions"] == 0 for row in result.values()),
    }


def fba_rows(rows, sid):
    stock = []
    seen = set()
    for row in rows:
        owner = integer(row.get("sid"), "sid")
        if owner not in {sid, 0}:
            raise ProbeError("FBA 库存返回了其他已分配店铺的明细")
        child = asin(row.get("asin"))
        sku, fnsku, name, kind = (optional_text(row, field) for field in
                                  ("seller_sku", "fnsku", "name", "storage_type_name"))
        key = (owner, child, sku, fnsku, name, kind)
        if key in seen:
            raise ProbeError("FBA 库存出现重复仓库与 SKU 组合")
        seen.add(key)
        stock.append({"child_asin": child, "seller_sku": sku,
                      "fnsku": fnsku, "warehouse": name,
                      "warehouse_type": kind,
                      "scope": "shared_pool_pending" if owner == 0 else "selected_store",
                      **{f: optional_count(row, f) for f in FBA_FIELDS}})
    return stock, {"shared_pool_rows": sum(r["scope"] == "shared_pool_pending" for r in stock),
                   "missing_sellable_rows": sum(r["afn_fulfillable_quantity"] is None for r in stock),
                   "stock_time_basis": "current_query_interval"}


def sb_rows(rows, day, kind):
    result = []
    for row in rows:
        if row.get("report_date") != day:
            raise ProbeError("SB 报表明细的日期与请求业务日不一致")
        campaign = optional_count(row, "campaign_id")
        base = {"campaign_id": campaign or None, "report_date": day}
        if kind == "sb_campaigns":
            if (profile := optional_count(row, "profile_id")) is not None:
                base["profile_id"] = profile or None
            result.append({**base, "impressions": optional_count(row, "impressions"),
                           "clicks": optional_count(row, "clicks"), "spend": money(row.get("cost"), "cost"),
                           "ad_sales": money(row.get("sales"), "sales"),
                           "ad_orders": optional_count(row, "orders"), "ad_units": optional_count(row, "units")})
        else:
            result.append({**base, "ad_group_id": optional_count(row, "ad_group_id") or None,
                           "purchased_asin": asin(row.get("asin")),
                           "attribution_type": optional_text(row, "attribution_type"),
                           "ad_sales_14d": money(row.get("sales14d"), "sales14d"),
                           "ad_orders_14d": optional_count(row, "orders14d"),
                           "ad_units_14d": optional_count(row, "units_sold14d")})
    return result, {
        "spend_grain": "campaign_only" if kind == "sb_campaigns" else None,
        "child_spend_mapping": "pending_provider_reconciliation",
        "missing_campaign_rows": sum(row["campaign_id"] is None for row in result),
        "missing_order_rows": sum(row["ad_orders" if kind == "sb_campaigns" else "ad_orders_14d"] is None
                                  for row in result),
    }


def creative_identity(row):
    group = tuple(integer(row.get(field), field, minimum=1) for field in CREATIVE_KEY[:-1])
    creative_id = integer(row.get("ad_creative_id"), "ad_creative_id")
    return (*group, creative_id or None)


def daily_ad_rows(rows, day, ad_type):
    records = []
    seen = set()
    is_creative = ad_type == "SB/SBV"
    keys = CREATIVE_KEY if is_creative else CREATIVE_KEY[:2]
    window = {"SP": "7d", "SD": "14d"}.get(ad_type)
    coverage = dict.fromkeys((f"orders_{window}", f"units_{window}", f"sales_{window}"), 0) if window else {}
    for row in rows:
        if row.get("report_date") != day:
            raise ProbeError("广告活动或创意明细日期与请求业务日不一致")
        identity = creative_identity(row) if is_creative else tuple(integer(row.get(field), field, minimum=1) for field in keys)
        if identity[-1] is not None:
            if identity in seen:
                raise ProbeError("广告活动或创意报表出现重复明细")
            seen.add(identity)
        record = {
            **dict(zip(keys, identity)), "report_date": day,
            "impressions": integer(row.get("impressions"), "impressions"), "clicks": integer(row.get("clicks"), "clicks"),
            "spend": money(row.get("cost"), "cost"), "ad_sales": money(row.get("sales"), "sales"),
            "ad_orders": optional_count(row, "orders"), "ad_units": optional_count(row, "units"),
        }
        if not is_creative:
            record["ad_type"] = ad_type
        for field in coverage:
            value = optional_money(row, field) if field.startswith("sales_") else optional_count(row, field)
            record[field] = value
            coverage[field] += value is not None
        records.append(record)
    details = {"grain": "creative" if is_creative else "campaign", "attribution_window_coverage": coverage,
               "missing_order_rows": sum(r["ad_orders"] is None for r in records),
               "missing_unit_rows": sum(r["ad_units"] is None for r in records)}
    if is_creative:
        details["missing_creative_id_rows"] = sum(r["ad_creative_id"] is None for r in records)
    return records, details


def campaign_settings_rows(rows, ad_type):
    records = []
    seen = set()
    for row in rows:
        identity = tuple(integer(row.get(field), field, minimum=1) for field in CREATIVE_KEY[:2])
        if identity in seen:
            raise ProbeError("广告活动配置出现重复活动 ID")
        seen.add(identity)
        if ad_type == "SP":
            budget_type, amount = "daily", optional_money(row, "daily_budget")
        else:
            budget_type, amount = optional_text(row, "budget_type"), optional_money(row, "budget")
        budget_type = budget_type.lower() if budget_type else None
        records.append({
            **dict(zip(CREATIVE_KEY[:2], identity)), "ad_type": ad_type, "name": optional_text(row, "name"),
            "state": optional_text(row, "state"), "budget_type": budget_type, "budget": amount,
            "daily_budget": amount if budget_type == "daily" else None,
            **({"portfolio_id": str(row["portfolio_id"])} if row.get("portfolio_id") else {}),
            **({"targeting_type": row["targeting_type"]} if isinstance(row.get("targeting_type"), str) else {}),
        })
    return records, {"budget_time_basis": "current_query_interval",
                     "missing_budget_rows": sum(r["budget"] is None for r in records),
                     "daily_budget_rows": sum(r["daily_budget"] is not None for r in records)}


def creative_settings_rows(rows):
    records = []
    seen = set()
    for row in rows:
        identity = creative_identity(row)
        if identity[-1] is not None:
            if identity in seen:
                raise ProbeError("SB 广告创意清单出现重复创意 ID")
            seen.add(identity)
        creative = row.get("creative")
        if isinstance(creative, str):
            try:
                creative = json.loads(creative)
            except (ValueError, RecursionError):
                creative = None
        raw_type = optional_text(creative, "type") if isinstance(creative, dict) else None
        normalized = raw_type.upper() if raw_type else None
        records.append({**dict(zip(CREATIVE_KEY, identity)), "creative_type": normalized,
                        "ad_type": CREATIVE_TYPES.get(normalized)})
    return records, {"creative_time_basis": "current_query_interval",
                     "missing_creative_id_rows": sum(r["ad_creative_id"] is None for r in records),
                     "unclassified_creative_rows": sum(r["ad_type"] is None for r in records)}


def creative_coverage(daily_rows, settings_rows):
    by_id = {tuple(row[key] for key in CREATIVE_KEY): row["ad_type"] for row in settings_rows
             if row["ad_creative_id"] is not None}
    counts = dict.fromkeys(("SB", "SBV", "unknown_type", "unmatched"), 0)
    for row in daily_rows:
        identity = tuple(row[key] for key in CREATIVE_KEY)
        match = by_id.get(identity, "unmatched")
        counts[match or "unknown_type"] += 1
    return counts


def search_rows(rows, day, target_type):
    evidence = []
    for row in rows:
        if row.get("report_date") != day:
            raise ProbeError("SP 搜索词明细的日期与请求业务日不一致")
        query = optional_text(row, "query")
        if query is None:
            raise ProbeError("SP 搜索词报表缺少用户搜索词")
        evidence.append({"query": query, "target_type": target_type,
                         "match_type": optional_text(row, "match_type"),
                         "target_id": optional_count(row, "target_id"),
                         "campaign_id": integer(row.get("campaign_id"), "campaign_id", minimum=1),
                         "ad_group_id": integer(row.get("ad_group_id"), "ad_group_id", minimum=1),
                         "clicks": integer(row.get("clicks"), "clicks"),
                         "spend": money(row.get("cost"), "cost"), "ad_sales": money(row.get("sales"), "sales"),
                         "ad_orders": optional_count(row, "orders"), "ad_units": optional_count(row, "units")})
    return evidence, {"child_asin_mapping": "pending_provider_reconciliation",
                      "missing_order_rows": sum(row["ad_orders"] is None for row in evidence),
                      "missing_unit_rows": sum(row["ad_units"] is None for row in evidence)}


def capture(api, token, sid, day, option, *, product_asins=None):
    if option == "listing":
        rows = api.offset_rows(token, LISTING_PATH, {"sid": str(sid)})
        records, details = listing_rows(rows, sid)
    elif option in SALES_TYPES:
        params = {"sid": sid, "event_date": day, "asin_type": 1, "type": SALES_TYPES[option]}
        rows = api.offset_rows(token, SALES_PATH, params)
        records, details = sales_rows(rows, sid, day, option)
    elif option == PRODUCT_PERFORMANCE:
        params = {"sid": str(sid), "start_date": day, "end_date": day, "summary_field": "asin",
                  "sort_field": "volume", "sort_type": "desc", "currency_code": "USD", "is_recently_enum": False}
        if product_asins is None:
            rows = api.offset_rows(token, PRODUCT_PERFORMANCE_PATH, params)
        else:
            selected = sorted({asin(value) for value in product_asins})
            rows = []
            for start in range(0, len(selected), 50):
                query = {**params, "search_field": "asin", "search_value": selected[start:start + 50], "stat_scope": "ALL"}
                rows.extend(api.offset_rows(token, PRODUCT_PERFORMANCE_PATH, query))
        records, details = product_performance_rows(rows, sid)
        if product_asins is not None and {row["child_asin"] for row in records} - set(selected):
            raise ProbeError("领星产品表现返回试点范围外的子 ASIN")
    elif option == "fba_inventory":
        params = {"sid": str(sid), "is_cost_page": 0, "fulfillment_channel_type": "FBA",
                  "is_hide_zero_stock": "0", "is_parant_asin_merge": "0"}
        rows = api.offset_rows(token, FBA_PATH, params)
        records, details = fba_rows(rows, sid)
    elif option in CAMPAIGN_SETTINGS:
        ad_type, path = CAMPAIGN_SETTINGS[option]
        rows = api.ad_settings_rows(token, path, sid)
        records, details = campaign_settings_rows(rows, ad_type)
    elif option == CREATIVE_SETTINGS:
        rows = api.ad_settings_rows(token, SB_CREATIVE_SETTINGS_PATH, sid)
        records, details = creative_settings_rows(rows)
    elif option == CREATIVE_DAILY:
        rows = api.offset_rows(token, SB_CREATIVE_REPORT_PATH, {"sid": sid, "report_date": day})
        records, details = daily_ad_rows(rows, day, "SB/SBV")
    elif option in SEARCH_TYPES:
        target_type = SEARCH_TYPES[option]
        rows = api.ad_rows(token, SP_SEARCH_PATH, sid, day, target_type=target_type)
        records, details = search_rows(rows, day, target_type)
    else:
        rows = api.ad_rows(token, AD_SOURCE_PATHS[option], sid, day)
        if option in {"sp_products", "sd_products"}:
            ad_type = "SP" if option == "sp_products" else "SD"
            groups, coverage = report_groups(rows, day, ad_type, include_direct=True)
            records = [
                {"report_date": key[0], "ad_type": key[1], "campaign_id": key[2],
                 "ad_group_id": key[3], "child_asin": key[4], "impressions": values[0],
                 "clicks": values[1], "spend": values[2], "ad_orders": values[3],
                 "ad_units": values[4], "ad_sales": values[5], "direct_ad_sales": values[6]}
                for key, values in sorted(groups.items())
            ]
            details = {"attribution_window_coverage": coverage,
                       "missing_order_groups": sum(r["ad_orders"] is None for r in records),
                       "missing_direct_sales_groups": sum(r["direct_ad_sales"] is None for r in records)}
        elif option in CAMPAIGN_TYPES:
            records, details = daily_ad_rows(rows, day, CAMPAIGN_TYPES[option])
        else:
            records, details = sb_rows(rows, day, option)
    return {"status": "records_returned" if rows else "empty_source",
            "source_rows": len(rows), "records": records, **details}


def collect(api, sid, day, sources, *, token=None, clock=lambda: datetime.now(PACIFIC), product_asins=None):
    if token is None:
        token = api.authenticate()
    result = {}
    for source in sources:
        begin = clock()
        try:
            evidence = capture(api, token, sid, day, source, product_asins=product_asins)
        except (RateLimitError, TransientRequestError) as exc:
            evidence = {"status": "failed", "reason": str(exc), "failure_kind": exc.failure_kind}
        except ProbeError as exc:
            evidence = {"status": "failed", "reason": str(exc)}
        except httpx.HTTPError:
            evidence = {"status": "failed", "reason": "领星网络请求失败"}
        evidence["collected_from"] = begin.isoformat(timespec="seconds")
        evidence["collected_to"] = clock().isoformat(timespec="seconds")
        result[source] = evidence
        if "failure_kind" in evidence:
            break
    if (daily := result.get(CREATIVE_DAILY, {}).get("records")) is not None and (
        settings := result.get(CREATIVE_SETTINGS, {}).get("records")
    ) is not None:
        result[CREATIVE_DAILY]["current_creative_match_counts"] = creative_coverage(daily, settings)
    return {
        "status": "partially_collected" if any(v["status"] == "failed" for v in result.values()) else "collected",
        "purpose": "source_probe", "marketplace": "US", "currency": "USD",
        "timezone": "America/Los_Angeles", "report_date": day, "sid": sid, "sources": result,
    }


def decimal_json(value):
    if not isinstance(value, Decimal):
        raise TypeError("Unsupported report value")
    return format(value, "f")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="已结束的美西业务日")
    parser.add_argument("--source", action="append", choices=SOURCE_NAMES, help="选择来源，可重复")
    parser.add_argument("--output", type=Path, help="可选，私有目录中尚未存在的证据 JSON")
    parser.add_argument("--status-dir", type=Path, default=os.environ.get(DIR_ENV), help="可选，记录到同步监控的私有目录")
    args = parser.parse_args(argv)
    if args.date >= datetime.now(PACIFIC).date():
        parser.error("请选择一个已结束的美西业务日")
    if args.output is not None and (args.output.exists() or not args.output.parent.is_dir()):
        parser.error("证据输出目录须已存在，文件名须可用")

    sources = tuple(dict.fromkeys(args.source)) if args.source else SOURCE_NAMES
    env = {key: os.environ.get(key) for key in OPENAPI_ENV_KEYS}
    if missing := [name for name, value in env.items() if not value]:
        journal_state(args.status_dir, args.date, 1, "pending_configuration", stage="configuration",
                      sources_requested=len(sources))
        print(json.dumps({"status": "pending_configuration", "missing": missing}))
        return 2
    app_id, app_secret, raw_sid = (env[key] for key in OPENAPI_ENV_KEYS)
    stage = "configuration"
    try:
        if any(source in (*AD_SOURCE_PATHS, CREATIVE_DAILY, *SEARCH_TYPES, *AD_SNAPSHOTS) for source in sources):
            require_ad_host()
        if len(app_id.encode("utf-8")) not in (16, 24, 32):
            raise ProbeError("领星 OpenAPI 的 AppID 无法用作平台要求的签名密钥")
        sid = integer(raw_sid, "sid", minimum=1)
        with httpx.Client(follow_redirects=False, timeout=20) as transport:
            api = OpenApi(transport, app_id, app_secret)
            stage = "authentication"
            token = api.authenticate()
            stage = "capture"
            report = collect(api, sid, args.date.isoformat(), sources, token=token)
        stage = "evidence"
        if args.output is not None:
            with private_text(args.output) as out:
                json.dump(report, out, ensure_ascii=False, indent=2, default=decimal_json)
                out.write("\n")
        summary = {**report, "sources": {key: {f: item for f, item in value.items() if f != "records"}
                                       for key, value in report["sources"].items()}}
        del summary["sid"]
        complete = report["status"] == "collected"
        journal_state(args.status_dir, args.date, 1, "complete" if complete else "incomplete", completed=int(complete),
                      pending=() if complete else (args.date,), stage=None if complete else "capture",
                      failure_day=None if complete else args.date,
                      sources_requested=len(sources),
                      sources_completed=sum(value["status"] != "failed" for value in report["sources"].values()))
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if complete else 1
    except (ProbeError, OSError, httpx.HTTPError) as exc:
        journal_state(args.status_dir, args.date, 1, "failed", stage=stage, sources_requested=len(sources))
        reason = str(exc) if isinstance(exc, ProbeError) else (
            "领星网络请求失败" if isinstance(exc, httpx.HTTPError) else "私有证据文件写入失败"
        )
        print(json.dumps({"status": "failed", "reason": reason}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
