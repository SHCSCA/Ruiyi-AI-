"""Verify the first-week LingXing evidence together, without provider calls or publication."""
import argparse
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from assemble_reconciliation import check_listing, decode_json, prepare_observed, source_scope
from core import StorageError
from lingxing_capture_batch import day_summary, evidence_path, write_report
from lingxing_openapi_probe import PACIFIC, ProbeError
from lingxing_sources_probe import SOURCE_NAMES
from reconcile_30d import Scope, ScopeError, baseline_export_digests, make_report, parse_day
from verify_lingxing_rolling import capture_times, product_rows, verify


def verify_first_day(raw, scope, sid):
    payload = decode_json(raw)
    sources = source_scope(payload, sid)
    day = parse_day(payload.get("report_date"), "单日取数业务日期")
    now = datetime.now(PACIFIC)
    if day >= now.date():
        raise ScopeError("单日核验只接受已结束的美西业务日")
    summary = day_summary(payload, sid, day, SOURCE_NAMES)
    moments = [capture_times(sources[name], day, name) for name in SOURCE_NAMES]
    if any(end > now for _, end in moments):
        raise ScopeError("单日证据采集结束时间晚于当前时间")
    check_listing(scope, sources)
    return {
        "status": "verified", "report_date": str(day), **summary,
        "capture_sha256": hashlib.sha256(raw).hexdigest(),
        "products": product_rows(sources, scope, day, {}),
        "captured_from": min(start for start, _ in moments).isoformat(),
        "captured_to": max(end for _, end in moments).isoformat(),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("scope", "first-day-capture", "rolling-first", "rolling-second", "captures", "baseline", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    for name in ("listing-capture", "stock-capture", "brand-allocation"):
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--baseline-grain", choices=("daily", "period"), default="daily")
    parser.add_argument("--baseline-export", type=Path, action="append", required=True)
    parser.add_argument("--baseline-inventory-at", required=True)
    args = parser.parse_args(argv)

    stage = "scope"
    try:
        scope_raw = args.scope.read_bytes()
        spec = decode_json(scope_raw)
        scope = Scope.from_json(spec)
        sid = spec.get("lingxing_sid")
        if type(sid) is not int or not 1 <= sid <= 2**63 - 1:
            raise ScopeError("试点范围缺少有效的领星 OpenAPI 店铺 lingxing_sid")
        if scope.end >= datetime.now(PACIFIC).date():
            raise ScopeError("验收期末须为已结束的美西业务日")

        stage = "first_day"
        first_day = verify_first_day(args.first_day_capture.read_bytes(), scope, sid)

        stage = "rolling_14d"
        listing = args.listing_capture or evidence_path(args.captures, scope.end)
        listing_raw = listing.read_bytes()
        rolling = verify(spec, decode_json(listing_raw), args.rolling_first, args.rolling_second, args.output.parent)

        stage = "reconciliation_30d"
        content, observed = prepare_observed(scope_raw, args.captures, listing_capture=args.listing_capture,
                                             stock_capture=args.stock_capture, brand_allocation=args.brand_allocation,
                                             include_receipt=True)
        source_hashes = observed["receipt"]["source_sha256"]
        if hashlib.sha256(listing_raw).hexdigest() != source_hashes["listing"]:
            raise ScopeError("14 天回刷与 30 天对账使用的 Listing 证据不一致")
        reconciliation = make_report(scope_raw, args.baseline.read_bytes(), content.encode("utf-8-sig"),
                                     baseline_grain=args.baseline_grain,
                                     observed_receipt=json.dumps(observed).encode("utf-8"),
                                     baseline_inventory_at=args.baseline_inventory_at)
        exports = baseline_export_digests(
            args.baseline_export, args.baseline, args.first_day_capture, listing)
        capture_hashes = {first_day["capture_sha256"], source_hashes["listing"], source_hashes["stock"],
                          source_hashes["brand_allocation"], *source_hashes["days"].values()}
        if any(item["sha256"] in capture_hashes for item in exports):
            raise ScopeError("领星基准原件不能使用本次试点取数证据")
        reconciliation["evidence"]["baseline_exports"] = exports
        passed = rolling["status"] == "verified" and reconciliation["status"] == "passed"
        result = {
            "purpose": "lingxing_first_week_evidence", "status": "evidence_passed" if passed else "needs_review",
            "store_id": scope.store, "sid": sid, "scope_sha256": hashlib.sha256(scope_raw).hexdigest(),
            "timezone": PACIFIC.key, "first_day": first_day, "rolling_14d": rolling,
            "reconciliation_30d": reconciliation,
        }

        stage = "output"
        write_report(args.output, result)
    except (ScopeError, ProbeError, StorageError) as exc:
        print(json.dumps({"status": "invalid_evidence", "stage": stage, "reason": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except (OSError, UnicodeError, json.JSONDecodeError, csv.Error, sqlite3.Error):
        print(json.dumps({"status": "evidence_file_error", "stage": stage}), file=sys.stderr)
        return 2

    print(json.dumps({"status": result["status"], "first_day": first_day["status"], "rolling_14d": rolling["status"],
                      "reconciliation_30d": reconciliation["status"], "checks": reconciliation["check_count"]}))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
