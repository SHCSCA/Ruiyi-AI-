"""Publish one reconciled LingXing report version for the matrix, overview and daily pages."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import sys

from asin_matrix import build as build_matrix, evidence, stock_hash
from assemble_reconciliation import decode_json, prepare_observed
from lingxing_inventory_audit import build as build_inventory
from operating_report_store import publish
from overview_evidence import build_from_sources
from reconcile_30d import METRICS, SHA256, Scope, ScopeError, make_report
from warehouse import DSN_ENV, WarehouseUnavailable


def accepted_reconciliation(document, spec, scope_sha256):
    if not isinstance(document, dict):
        raise ScopeError("首周核验报告格式无效")
    scope = Scope.from_json(spec)
    key = (document.get("purpose"), document.get("status"), document.get("store_id"),
           document.get("sid"), document.get("scope_sha256"))
    first, rolling, month = (document.get(name) for name in ("first_day", "rolling_14d", "reconciliation_30d"))
    if key != ("lingxing_first_week_evidence", "evidence_passed", scope.store, spec.get("lingxing_sid"), scope_sha256):
        raise ScopeError("首周核验尚未通过或与本次发布范围不同")
    if (not all(isinstance(item, dict) for item in (first, rolling, month))
            or first.get("status") != "verified" or rolling.get("status") != "verified"
            or rolling.get("checked_days") != 14 or rolling.get("end_date") != str(scope.end)
            or month.get("status") != "passed" or month.get("check_count") != 3*len(METRICS)):
        raise ScopeError("首周报告缺少单日、14 天回刷或 30 天对账通过证据")
    proof, bounds = month.get("evidence"), month.get("scope")
    if not isinstance(proof, dict) or not isinstance(bounds, dict):
        raise ScopeError("30 天对账缺少范围或凭据")
    exports = proof.get("baseline_exports")
    if (proof.get("inventory_alignment") != "within_observed_collection_interval"
            or not isinstance(exports, list) or not exports
            or any(not isinstance(item, dict) or not isinstance(item.get("sha256"), str)
                   or not SHA256.fullmatch(item["sha256"]) for item in exports)):
        raise ScopeError("30 天对账缺少领星导出或库存共同快照时点")
    return month


def rebuild(scope_raw, first_week, captures, baseline, *, listing_capture=None, stock_capture=None,
            brand_allocation=None, profit_path=None):
    spec = decode_json(scope_raw)
    scope_digest = hashlib.sha256(scope_raw).hexdigest()
    accepted = accepted_reconciliation(decode_json(first_week), spec, scope_digest)
    content, observed = prepare_observed(scope_raw, captures, listing_capture=listing_capture,
                                         stock_capture=stock_capture, brand_allocation=brand_allocation,
                                         include_receipt=True)
    ads = content.encode("utf-8-sig"), json.dumps(observed).encode("utf-8")
    replay = make_report(scope_raw, baseline, ads[0], baseline_grain=accepted["scope"].get("baseline_grain"),
                         observed_receipt=ads[1], baseline_inventory_at=accepted["evidence"].get("baseline_inventory_at"))
    replay["evidence"]["baseline_exports"] = accepted["evidence"]["baseline_exports"]
    if replay != accepted:
        raise ScopeError("当前 30 天日包、领星基准或库存结果与首周核验报告不同")

    inventory = build_inventory(spec, captures, listing_capture, stock_capture)
    inventory_sources = inventory["source_sha256"]
    observed_sources = observed["receipt"]["source_sha256"]
    if (inventory_sources["daily"] != observed_sources["days"]
            or any(inventory_sources[key] != observed_sources[key] for key in ("listing", "stock"))):
        raise ScopeError("库存、Listing 或日包在本次发布期间发生变化")
    profit, profit_digest = evidence(profit_path)
    if profit is not None and stock_hash(profit) != inventory_sources["stock"]:
        raise ScopeError("领星利润核验与本次发布使用的库存证据不同")
    matrix = build_matrix(spec, inventory, profit, ad_evidence=ads)
    overview = build_from_sources(spec, [ads], captures, profit, verified_only=True)
    digests = {"first_week":hashlib.sha256(first_week).hexdigest(), "scope":scope_digest,
               "baseline":replay["input_sha256"]["baseline"], "observed":replay["input_sha256"]["observed"],
               "listing":observed_sources["listing"], "stock":observed_sources["stock"], "profit":profit_digest}
    return spec, matrix, overview, digests


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("scope", "first-week-report", "captures", "baseline"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    for name in ("listing-capture", "stock-capture", "brand-allocation", "profit"):
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--check", action="store_true", help="在本地重建并复验报表")
    args = parser.parse_args(argv)
    try:
        publication = rebuild(args.scope.read_bytes(), args.first_week_report.read_bytes(), args.captures,
                              args.baseline.read_bytes(), listing_capture=args.listing_capture,
                              stock_capture=args.stock_capture, brand_allocation=args.brand_allocation,
                              profit_path=args.profit)
        if args.check:
            result = {"status":"verified"}
        else:
            dsn = os.environ.get(DSN_ENV)
            if not dsn:
                raise ScopeError("发布需要已配置的试点数仓")
            result = publish(dsn, *publication)
    except (ScopeError, WarehouseUnavailable) as exc:
        print(json.dumps({"status":"failed", "reason":str(exc)},ensure_ascii=False),file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, csv.Error):
        print(json.dumps({"status":"failed", "reason":"运营报表凭据无法读取或校验"},ensure_ascii=False),file=sys.stderr)
        return 2
    _, matrix, overview, _ = publication
    print(json.dumps({**result, "end_date":str(matrix.sales_end_date), "parents":len(matrix.parents),
                      "business_days":len(overview.facts),
                      "profit_ready_children":sum(child.profit_ready for parent in matrix.parents for child in parent.children)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
