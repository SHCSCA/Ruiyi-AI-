"""Observe today's provisional LingXing sales and optional SP hourly advertising."""
import argparse
import json
import os
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import httpx

from assemble_reconciliation import check_listing, read_json, records, source_scope
from lingxing_openapi_probe import ASIN_HOUR_PATH, OPENAPI_ENV_KEYS, PACIFIC, SP_TARGET_HOUR_PATH
from lingxing_openapi_probe import OpenApi, ProbeError, RateLimitError, TransientRequestError, integer, money, require_ad_host
from lingxing_sources_probe import asin, decimal_json, optional_count
from private_output import private_text
from reconcile_30d import Scope, ScopeError

PURPOSE = "lingxing_today_observation"
TZ = "America/Los_Angeles"
AMOUNT_SCALE = Decimal("0.0001")


def hour_value(value):
    hour = integer(value, "hour")
    if hour > 23:
        raise ProbeError("领星小时报表包含无效小时")
    return hour


def sales_values(row):
    return {"total_units": optional_count(row, "volume"), "total_orders": optional_count(row, "order_items"),
            "total_sales": None if row.get("amount") in (None, "") else (
                money(row["amount"], "amount", nonnegative=False).quantize(AMOUNT_SCALE))}


def sales_hours(response):
    data = response.get("data")
    if (not isinstance(data, dict) or not isinstance(data.get("list"), list)
            or data.get("currency_icon") not in {"$", "US$", "USD"}):
        raise ProbeError("领星小时销售报表缺少小时列表或美国站币种标记")
    by_hour = {}
    for row in data["list"]:
        if not isinstance(row, dict):
            raise ProbeError("领星小时销售值不是对象")
        hour = hour_value(row.get("r_date"))
        if hour in by_hour:
            raise ProbeError("领星小时销售报表重复返回同一小时")
        by_hour[hour] = {"hour": hour, **sales_values(row)}
    total = data.get("total")
    if total is not None and (not isinstance(total, dict) or total.get("r_date") not in (-1, "-1")):
        raise ProbeError("领星小时销售报表的汇总标记无效")
    return [by_hour[key] for key in sorted(by_hour)], None if total is None else sales_values(total)


def sp_hours(response, campaigns, day):
    rows = response.get("data")
    if (not isinstance(rows, list) or type(response.get("total")) is not int
            or response["total"] != len(rows) or response.get("next_token") is not None):
        raise ProbeError("领星 SP 小时报表行数与无分页契约不一致")
    results = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("report_date") != day:
            raise ProbeError("领星 SP 小时明细的业务日无效")
        campaign = integer(row.get("campaign_id"), "campaign_id", minimum=1)
        profile = integer(row.get("profile_id"), "profile_id", minimum=1)
        if campaigns.get(campaign) != profile:
            raise ProbeError("领星 SP 小时明细超出已核实的活动与广告账号")
        hour = hour_value(row.get("hour"))
        group = integer(row.get("group_id"), "group_id", minimum=1)
        ad = integer(row.get("ad_id"), "ad_id", minimum=1)
        target = optional_count(row, "targeting_id")
        key = (hour, campaign, group, ad, target if target is not None else -1)
        if key in results:
            raise ProbeError("领星 SP 小时明细存在重复的广告投放键")
        child = row.get("asin")
        results[key] = {"hour": hour, "campaign_id": campaign, "profile_id": profile, "ad_group_id": group,
                        "ad_id": ad, "targeting_id": target, "child_asin": asin(child) if child else None,
                        "impressions": optional_count(row, "impressions"), "clicks": optional_count(row, "clicks"),
                        "spend": money(row.get("cost"), "cost").quantize(AMOUNT_SCALE),
                        "ad_sales": money(row.get("sales"), "sales").quantize(AMOUNT_SCALE),
                        "ad_orders": optional_count(row, "orders"), "ad_units": optional_count(row, "units")}
    return [results[key] for key in sorted(results)]


def authorized_campaigns(listing, selected):
    if not selected:
        return {}
    requested = set(selected)
    result = {}
    for row in records(listing, "sp_campaign_settings", "SP 活动配置"):
        campaign = row.get("campaign_id")
        if type(campaign) is not int or campaign not in requested:
            continue
        profile = integer(row.get("profile_id"), "profile_id", minimum=1)
        if campaign in result and result[campaign] != profile:
            raise ScopeError("私有证据中同一 SP 活动有多个广告账号")
        result[campaign] = profile
    if requested - result.keys():
        raise ScopeError("指定的 SP 活动缺少同一试点店铺的活动配置证据")
    return result


def sample(call, clock, active_fields):
    start = clock()
    try:
        rows, total = call()
        result = {"status": "observed" if rows else "empty_source", "records": rows, "provider_total": total,
                  "latest_active_hour": max((row["hour"] for row in rows
                                             if any(row[field] not in (None, 0) for field in active_fields)), default=None)}
    except (RateLimitError, TransientRequestError) as exc:
        result = {"status": "failed", "reason": str(exc), "failure_kind": exc.failure_kind}
    except ProbeError as exc:
        result = {"status": "failed", "reason": str(exc)}
    except httpx.HTTPError:
        result = {"status": "failed", "reason": "领星小时接口网络请求失败"}
    finish = clock()
    return {**result, "collected_from": start.isoformat(), "collected_to": finish.isoformat(),
            "request_elapsed_seconds": round(finish.timestamp() - start.timestamp(), 3)}


def observe(api, sid, children, campaigns, day, clock):
    token = api.authenticate()
    sales, skipped = {}, None
    for child in children:
        sales[child] = skipped if skipped is not None else sample(lambda: sales_hours(api.report_page(token, ASIN_HOUR_PATH, {
            "sids": str(sid), "date_start": day, "date_end": day,
            "summary_field": "asin", "summary_field_value": child,
        })), clock, ("total_orders", "total_units", "total_sales"))
        if "failure_kind" in sales[child]:
            skipped = {"status": "skipped", "reason": sales[child]["reason"]}
    ads = None
    if campaigns:
        ads = skipped if skipped is not None else sample(lambda: (sp_hours(api.report_page(token, SP_TARGET_HOUR_PATH, {
            "report_date": day, "campaign_ids": sorted(campaigns), "agg_dimension": "both_ad_target",
        }), campaigns, day), None), clock, ("impressions", "clicks", "spend", "ad_orders", "ad_units", "ad_sales"))
    return {"sales": sales, "sp": ads}


def checked_previous(previous, sid, day, children, campaigns, started):
    if (not isinstance(previous, dict) or previous.get("purpose") != PURPOSE or previous.get("is_realtime") is not True
            or previous.get("sid") != sid or previous.get("report_date") != day or previous.get("timezone") != TZ
            or previous.get("children") != children or previous.get("campaign_profiles") !=
            {str(campaign): profile for campaign, profile in campaigns.items()}):
        raise ScopeError("上次观察与本次美西日期、店铺、子体或活动范围不一致")
    try:
        earlier = datetime.fromisoformat(previous["collected_to"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ScopeError("上次观察缺少有效采集时间") from exc
    if (earlier.utcoffset() is None or earlier.astimezone(PACIFIC).date().isoformat() != day
            or earlier.timestamp() > started.timestamp()):
        raise ScopeError("上次观察时间不在本次美西采集之前")
    if not isinstance(previous.get("sources"), dict) or not isinstance(previous["sources"].get("sales"), dict):
        raise ScopeError("上次观察文件缺少来源记录")
    return earlier


def sample_comparison(new, old):
    if (not isinstance(old, dict) or not isinstance(new, dict)
            or not isinstance(old.get("records"), list) or not isinstance(new.get("records"), list)):
        return "unavailable"
    fields = ("records", "provider_total")
    before, after = ({field: sample[field] for field in fields if field in sample} for sample in (old, new))
    if json.dumps(before, default=decimal_json, sort_keys=True) == json.dumps(after, default=decimal_json, sort_keys=True):
        return "same"
    return "changed"


def run(api, sid, children, campaigns, previous, clock):
    start = clock()
    day = start.astimezone(PACIFIC).date().isoformat()
    previous_end = checked_previous(previous, sid, day, children, campaigns, start) if previous is not None else None
    sources = observe(api, sid, children, campaigns, day, clock)
    finish = clock()
    complete = {"observed", "empty_source"}
    partial = any(item["status"] not in complete for item in sources["sales"].values()) or (
        sources["sp"] is not None and sources["sp"]["status"] not in complete)
    same_day = finish.astimezone(PACIFIC).date().isoformat() == day
    report = {"purpose": PURPOSE, "is_realtime": True, "history_eligible": False, "timezone": TZ,
              "currency": "USD", "status": ("partially_observed" if partial else "observed") if same_day else "day_changed",
              "sid": sid, "report_date": day, "children": children,
              "campaign_profiles": {str(campaign): profile for campaign, profile in campaigns.items()},
              "collected_from": start.isoformat(), "collected_to": finish.isoformat(),
              "requests": dict(api.request_stats), "sources": sources}
    if previous_end is not None and same_day:
        prior = previous["sources"]
        report["comparison"] = {"observation_interval_seconds": round(finish.timestamp() - previous_end.timestamp(), 3),
                                "sales": {child: sample_comparison(current, prior["sales"].get(child))
                                          for child, current in sources["sales"].items()},
                                "sp": sample_comparison(sources["sp"], prior.get("sp"))}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True, type=Path)
    parser.add_argument("--listing-capture", required=True, type=Path)
    parser.add_argument("--asin", action="append", help="可重复指定试点子 ASIN，默认全部")
    parser.add_argument("--sp-campaign", action="append", type=int, default=[],
                        help="可重复指定同一日包中已核实的 SP 活动，最多 50 个")
    parser.add_argument("--previous", type=Path, help="同一美西业务日、同范围的上次观察")
    parser.add_argument("--output", required=True, type=Path, help="私有目录内尚未存在的观察文件")
    args = parser.parse_args(argv)
    if args.output.exists() or not args.output.parent.is_dir() or len(set(args.sp_campaign)) > 50 or (
        args.sp_campaign and min(args.sp_campaign) < 1
    ):
        parser.error("须使用新的私有文件名，并选择至多 50 个有效 SP 活动")
    env = {key: os.environ.get(key) for key in OPENAPI_ENV_KEYS}
    if missing := [name for name, value in env.items() if not value]:
        print(json.dumps({"status": "pending_configuration", "missing": missing}))
        return 2
    app_id, app_secret, raw_sid = (env[key] for key in OPENAPI_ENV_KEYS)
    try:
        if args.sp_campaign:
            require_ad_host()
        if len(app_id.encode("utf-8")) not in (16, 24, 32):
            raise ProbeError("领星 OpenAPI 的 AppID 无法用作平台要求的签名密钥")
        sid = integer(raw_sid, "sid", minimum=1)
        spec = read_json(args.scope)
        scope = Scope.from_json(spec)
        if type(spec.get("lingxing_sid")) is not int or spec["lingxing_sid"] != sid:
            raise ScopeError("实时取证范围与领星店铺 sid 不一致")
        children = sorted(set(args.asin or scope.parent_by_child))
        if set(children) - scope.parent_by_child.keys():
            raise ScopeError("实时取证只能查询试点子 ASIN")
        listing = source_scope(read_json(args.listing_capture), sid)
        check_listing(scope, listing)
        campaigns = authorized_campaigns(listing, args.sp_campaign)
        previous = read_json(args.previous) if args.previous else None
        with httpx.Client(follow_redirects=False, timeout=20) as transport:
            report = run(OpenApi(transport, app_id, app_secret), sid, children, campaigns, previous,
                         lambda: datetime.now(PACIFIC))
        with private_text(args.output) as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, default=decimal_json)
            stream.write("\n")
    except (ProbeError, ScopeError) as exc:
        print(json.dumps({"status": "failed", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, httpx.HTTPError, ValueError):
        print(json.dumps({"status": "failed", "reason": "实时来源请求或私有证据读写失败"}, ensure_ascii=False),
              file=sys.stderr)
        return 1
    print(json.dumps({"status": report["status"], "is_realtime": True, "report_date": report["report_date"],
                      "children_count": len(children), "sp_campaign_count": len(campaigns),
                      "comparison_available": "comparison" in report, "requests": report["requests"]}))
    return 0 if report["status"] == "observed" else 1


if __name__ == "__main__":
    sys.exit(main())
