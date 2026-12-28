"""Verify repeatable pilot SP/SD refreshes from two closed Pacific 14-day captures."""

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from assemble_reconciliation import check_listing, decode_json, read_json, records, source_scope
from core import KEY_FIELDS, METRIC_FIELDS, StorageError, _metric, daily_report, replace_product_window
from lingxing_capture_batch import day_summary, evidence_path, plan, write_report
from lingxing_openapi_probe import PACIFIC, ProbeError, integer, money
from reconcile_30d import ASIN, Scope, ScopeError

PRODUCTS = {"sp_products": "SP", "sd_products": "SD"}


def capture_times(value, day, source):
    try:
        start = datetime.fromisoformat(value["collected_from"])
        end = datetime.fromisoformat(value["collected_to"])
    except (KeyError, TypeError, ValueError):
        raise ScopeError(f"{day} 的 {source} 缺少有效采集时间") from None
    if start.utcoffset() is None or end.utcoffset() is None or start > end or start.astimezone(PACIFIC).date() <= day:
        raise ScopeError(f"{day} 的 {source} 采集时间与已结束美西业务日不符")
    return start, end


def product_rows(sources, scope, day, output):
    coverage = {}
    for source, ad_type in PRODUCTS.items():
        source_item = sources[source]
        window = "7d" if ad_type == "SP" else "14d"
        fields = {f"{metric}_{window}" for metric in ("orders", "units", "sales")}
        window_coverage = source_item.get("attribution_window_coverage")
        if (not isinstance(window_coverage, dict) or fields != window_coverage.keys()
                or any(type(count) is not int or not 0 <= count <= source_item["source_rows"]
                       for count in window_coverage.values())):
            raise ScopeError(f"{day} 的 {source} 缺少有效归因字段覆盖记录")
        selected = missing_orders = multiple_units = 0
        seen = set()
        for row in records(sources, source, str(day)):
            child = row.get("child_asin")
            if (row.get("report_date"), row.get("ad_type")) != (str(day), ad_type) or (
                not isinstance(child, str) or not ASIN.fullmatch(child)
            ):
                raise ScopeError(f"{day} 的 {source} 明细日期、类型或子体不符")
            campaign = str(integer(row.get("campaign_id"), "campaign_id", minimum=1))
            group = str(integer(row.get("ad_group_id"), "ad_group_id", minimum=1))
            key = str(day), ad_type, campaign, group, child
            if key in seen:
                raise ScopeError(f"{day} 的 {source} 含重复业务键")
            seen.add(key)
            if child not in scope.parent_by_child:
                continue
            values = {}
            for field in METRIC_FIELDS:
                if field in ("spend", "ad_sales"):
                    raw = format(money(row.get(field), field), ".4f")
                elif field == "ad_orders" and row.get(field) is None:
                    raw = ""
                else:
                    raw = str(integer(row.get(field), field))
                values[field] = _metric(field, raw)
            selected += 1
            missing_orders += values["ad_orders"] is None
            multiple_units += values["ad_orders"] == 1 and values["ad_units"] > 1
            output[key] = tuple(values.values())
        coverage[ad_type] = {"scope_rows": selected, "out_of_scope_rows": len(seen) - selected,
                             "missing_orders_rows": missing_orders, "one_order_multiple_units_rows": multiple_units,
                             "attribution_window_fields_present": window_coverage}
    return coverage


def read_capture(directory, scope, sid):
    entries, days, times = {}, {}, []
    for day, required in plan(scope.end, 14).items():
        path = evidence_path(directory, day)
        if not path.is_file():
            raise ScopeError(f"14 天回刷缺少 {day} 的领星日包")
        payload = read_json(path)
        sources = source_scope(payload, sid, day)
        summary = day_summary(payload, sid, day, required)
        times.extend(capture_times(sources[source], day, source) for source in required)
        days[str(day)] = {**summary, "products": product_rows(sources, scope, day, entries)}
    return entries, days, (min(start for start, _ in times), max(end for _, end in times))


def read_back(database, store, days):
    actual = {}
    for day in days:
        for row in daily_report(database, store, day)["rows"]:
            key = day, *(row[field] for field in KEY_FIELDS[1:])
            values = tuple(_metric(field, row[f"{field}_raw"]) if field in ("spend", "ad_sales")
                           else row[field] for field in METRIC_FIELDS)
            actual[key] = values
    return actual


def replay(database, scope, days, entries):
    args = (database, scope.store, next(iter(days)), str(scope.end), entries)
    applied = replace_product_window(*args)
    if read_back(database, scope.store, days) != entries:
        raise ScopeError("回刷后日报读回的广告明细与日包不一致")
    repeated = replace_product_window(*args)
    if repeated != {"inserted": 0, "updated": 0, "unchanged": len(entries), "removed": 0} or (
        read_back(database, scope.store, days) != entries
    ):
        raise ScopeError("重复回刷改变了日报内容或行数")
    return {"applied": applied, "repeated": repeated, "readback_rows": len(entries)}


def verify(spec, listing, first_directory, second_directory, scratch_parent):
    scope = Scope.from_json(spec)
    sid = spec.get("lingxing_sid")
    if type(sid) is not int or not 1 <= sid <= 2**63 - 1:
        raise ScopeError("试点范围缺少有效的领星 OpenAPI 店铺 lingxing_sid")
    now = datetime.now(PACIFIC)
    if scope.end >= now.date():
        raise ScopeError("仅核验已结束的美西业务日")
    if first_directory.resolve() == second_directory.resolve():
        raise ScopeError("两轮回刷须来自不同目录")
    check_listing(scope, source_scope(listing, sid))
    first, first_days, first_times = read_capture(first_directory, scope, sid)
    second, second_days, second_times = read_capture(second_directory, scope, sid)
    if second_times[1] > now:
        raise ScopeError("第二轮日包的采集结束时间晚于当前时间")
    if first_times[1] >= second_times[0]:
        raise ScopeError("两轮采集时间重叠或来源未重新拉取")
    with TemporaryDirectory(prefix="ruiyi-rolling-", dir=scratch_parent) as temp:
        database = Path(temp) / "ads.sqlite3"
        initial = replay(database, scope, first_days, first)
        refreshed = replay(database, scope, second_days, second)
    return {
        "status": "verified" if first or second else "insufficient_product_rows",
        "purpose": "sp_sd_product_refresh_replay", "timezone": "America/Los_Angeles", "sid": sid,
        "store_id": scope.store, "verified_listing_children": len(scope.parent_by_child),
        "start_date": next(iter(first_days)), "end_date": str(scope.end), "checked_days": len(first_days),
        "changed_capture_days": [day for day in first_days if first_days[day]["data_sha256"] != second_days[day]["data_sha256"]],
        "first": {**initial, "captured_from": first_times[0].isoformat(), "captured_to": first_times[1].isoformat(),
                  "days": first_days},
        "second": {**refreshed, "captured_from": second_times[0].isoformat(), "captured_to": second_times[1].isoformat(),
                   "days": second_days},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("scope", "listing-capture", "first", "second", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        scope_bytes, listing_bytes = args.scope.read_bytes(), args.listing_capture.read_bytes()
        report = verify(decode_json(scope_bytes), decode_json(listing_bytes), args.first, args.second, args.output.parent)
        report["input_sha256"] = {"scope": hashlib.sha256(scope_bytes).hexdigest(),
                                  "listing": hashlib.sha256(listing_bytes).hexdigest()}
        write_report(args.output, report)
    except (ProbeError, ValueError, OSError, StorageError, sqlite3.Error) as exc:
        print(json.dumps({"status": "failed", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"status": report["status"], "checked_days": report["checked_days"],
                      "changed_capture_days": len(report["changed_capture_days"]),
                      "first": report["first"]["applied"], "second": report["second"]["applied"]}))
    return 0 if report["status"] == "verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
