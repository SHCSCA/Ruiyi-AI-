"""Build V5 FBA Days of Supply evidence from private LingXing inventory and unit captures."""
import argparse
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import sys

from assemble_reconciliation import (PACIFIC, capture_with_digest, captured_metric, check_listing, confirmed_zero_days,
                                     read_json, records, scoped_stock_rows, selected_values, stock_interval)
from lingxing_capture_batch import evidence_path
from private_output import private_text
from reconcile_30d import DAYS, Scope, ScopeError

STOCK_FIELDS = {
    "fba_available": "afn_fulfillable_quantity",
    "fba_reserved": "afn_reserved_quantity",
    "inbound_working": "afn_inbound_working_quantity",
    "inbound_shipped": "afn_inbound_shipped_quantity",
    "inbound_receiving": "afn_inbound_receiving_quantity",
}


def read_sales_units(scope, sid, directory, zeros):
    days = {child: {} for child in scope.parent_by_child}
    missing_sources, digests, final = [], {}, None
    for day in scope.days:
        path = evidence_path(directory, day)
        if not path.is_file():
            missing_sources.append(str(day))
            continue
        sources, digest = capture_with_digest(path, sid, day)
        digests[str(day)] = digest
        if day == scope.end:
            final = sources, digest
        item = sources.get("sales_units")
        if item is None or (isinstance(item, dict) and item.get("status") == "failed"):
            missing_sources.append(str(day))
            continue
        rows = records(sources, "sales_units", "日销量")
        if item["source_rows"] != len(rows):
            raise ScopeError(f"{day} 的销量明细数与来源行数不符")
        for line, row in enumerate(rows, 1):
            child = selected_values(scope, row, "销量")
            if not child:
                continue
            if day in days[child]:
                raise ScopeError(f"{day} 的销量重复返回同一试点子 ASIN")
            days[child][day] = int(captured_metric(row, "value", "sales_units", "日销量", line))
        for child, units in days.items():
            if (day, child) in zeros:
                if units.get(day, 0):
                    raise ScopeError(f"{day} {child} 的已确认零销量与领星销量不一致")
                units.setdefault(day, 0)
    return days, missing_sources, digests, final


def sums_when_known(values):
    values = list(values)
    return sum(values) if values and all(value is not None for value in values) else None


def inventory_at_snapshot(scope, sources):
    grouped = defaultdict(lambda: {"selected_store": [], "shared_pool_pending": []})
    stamp = sources.get("fba_inventory")
    interval = None
    if stamp is not None and not (isinstance(stamp, dict) and stamp.get("status") == "failed"):
        for line, child, row in scoped_stock_rows(scope, sources):
            values = {key: None if row.get(field) is None else int(captured_metric(row, field, key, "FBA", line))
                      for key, field in STOCK_FIELDS.items()}
            grouped[child][row["scope"]].append(values)
        start, end = stock_interval(scope, stamp)
        interval = {"collected_from": start.isoformat(), "collected_to": end.isoformat()}
    inventory = {}
    for child in scope.parent_by_child:
        owned, shared = (grouped[child][kind] for kind in ("selected_store", "shared_pool_pending"))
        fields, blockers = {}, {}
        for key in STOCK_FIELDS:
            if any(row[key] != 0 for row in shared):
                fields[key] = None
                blockers[key] = "unresolved_shared_inventory"
            else:
                fields[key] = sums_when_known(row[key] for row in owned)
                if fields[key] is None:
                    blockers[key] = "missing_inventory_value" if owned else "missing_store_inventory"
        fields["fba_inbound"] = sums_when_known((fields["inbound_shipped"], fields["inbound_receiving"]))
        inventory[child] = {**fields, "inventory_blockers": blockers}
    return inventory, interval


def inventory_report(scope, units_by_child, inventory):
    children, by_parent = {}, defaultdict(list)
    for child, parent in scope.parent_by_child.items():
        observed = units_by_child[child]
        missing = sorted(str(day) for day in scope.days if day not in observed)
        total = None if missing else sum(observed.values())
        available = inventory[child]["fba_available"]
        dos_state = "pending_coverage" if available is None or total is None else "no_sales" if total == 0 else "calculated"
        dos = None if dos_state == "pending_coverage" else 999 if dos_state == "no_sales" else available * DAYS // total
        average = None if total is None else format(
            (Decimal(total) / DAYS).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP), "f")
        item = {**inventory[child], "parent_asin": parent, "sold_units_30d": total,
                "avg_daily_units_30d": average, "verified_sales_days": len(observed), "missing_sales_dates": missing,
                "dos_days": dos, "dos_state": dos_state}
        children[child] = item
        by_parent[parent].append(item)
    parents = {}
    for parent, variants in sorted(by_parent.items()):
        dos_values = [variant["dos_days"] for variant in variants]
        result = {key: sums_when_known(item[key] for item in variants)
                  for key in (*STOCK_FIELDS, "fba_inbound", "sold_units_30d")}
        parents[parent] = {**result, "child_count": len(variants), "missing_child_dos": dos_values.count(None),
                           "dos_days": None if None in dos_values else min(dos_values)}
    return children, parents


def build(spec, directory, listing_path=None, stock_path=None):
    scope = Scope.from_json(spec)
    sid = spec.get("lingxing_sid")
    if type(sid) is not int or not 1 <= sid <= 2 ** 63 - 1:
        raise ScopeError("试点范围缺少有效的领星店铺 lingxing_sid")
    if scope.end >= datetime.now(PACIFIC).date():
        raise ScopeError("DOS 的销量范围须由已结束的美西业务日组成")
    zeros = confirmed_zero_days(spec, scope, key="confirmed_zero_units", label="销量")
    units, missing, digests, final = read_sales_units(scope, sid, directory, zeros)
    if listing_path is None and final is None:
        raise ScopeError("须提供同店铺的 Listing 证据或完整的期末日包")
    listings, listing_hash = capture_with_digest(listing_path, sid) if listing_path else final
    check_listing(scope, listings)
    stock, stock_hash = capture_with_digest(stock_path, sid) if stock_path else (final or ({}, None))
    inventory, interval = inventory_at_snapshot(scope, stock)
    children, parents = inventory_report(scope, units, inventory)
    complete = all(row["dos_days"] is not None and not row["inventory_blockers"] for row in children.values())
    return {"status": "complete" if complete else "pending_coverage", "purpose": "v5_fba_inventory_dos",
            "store_id": scope.store, "sid": sid, "timezone": PACIFIC.key, "sales_start_date": str(scope.start),
            "sales_end_date": str(scope.end), "inventory_date": str(scope.inventory_date), "stock_capture": interval,
            "missing_sales_source_dates": missing, "children": children, "parents": parents,
            "source_sha256": {"daily": digests, "listing": listing_hash, "stock": stock_hash}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True, type=Path)
    parser.add_argument("--captures", required=True, type=Path)
    parser.add_argument("--listing-capture", type=Path)
    parser.add_argument("--stock-capture", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if not args.captures.is_dir():
            raise ScopeError("领星日包目录须已存在")
        report = build(read_json(args.scope), args.captures, args.listing_capture, args.stock_capture)
        with private_text(args.output) as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (ValueError, OSError) as exc:
        reason = str(exc) if isinstance(exc, ScopeError) else "无法读取证据或新建 DOS 私有结果"
        print(json.dumps({"status": "failed", "reason": reason}, ensure_ascii=False), file=sys.stderr)
        return 2
    rows = report["children"].values()
    print(json.dumps({"status": report["status"], "children": len(rows), "parents": len(report["parents"]),
                      "dos_ready_children": sum(row["dos_days"] is not None for row in rows)}))
    return 0 if report["status"] == "complete" else 1


if __name__ == "__main__":
    sys.exit(main())
