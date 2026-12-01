"""Compare the first-week 30-day reconciliation for the three pilot parents."""
import argparse
import csv
import hashlib
import io
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from private_output import private_text

DAYS = 30
THRESHOLD = Decimal("0.01")
MONEY = ("total_sales", "spend", "ad_sales")
DAILY = (*MONEY, "ad_orders", "ad_units")
INVENTORY = "fba_available"
METRICS = (*DAILY, INVENTORY)
ASIN = re.compile(r"[A-Z0-9]{10}\Z")
STORE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
CSV_FIELDS = {"store_id", "report_date", "parent_asin", "child_asin", "currency", *METRICS}


class ScopeError(ValueError):
    """An invalid pilot scope or standardized input report."""


def parse_day(value, label):
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    raise ScopeError(f"{label} 须使用 YYYY-MM-DD")


@dataclass(frozen=True)
class Scope:
    store: str
    start: date
    end: date
    inventory_date: date
    parent_by_child: dict
    explanations: dict

    @classmethod
    def from_json(cls, data):
        if not isinstance(data, dict):
            raise ScopeError("试点范围须是 JSON 对象")
        store = data.get("store_id")
        if not isinstance(store, str) or not STORE.fullmatch(store) or store.upper() == "DEMO":
            raise ScopeError("请填写试点店铺标识")
        end = parse_day(data.get("end_date"), "30 天期末日期")
        if end.toordinal() < DAYS:
            raise ScopeError("期末日期无法构成 30 天区间")
        stock_date = parse_day(data.get("inventory_date", end.isoformat()), "库存快照日期")
        parents = data.get("parents")
        if not isinstance(parents, dict) or len(parents) != 3:
            raise ScopeError("范围文件须指定 3 个试点父 ASIN")
        by_child = {}
        for parent, children in parents.items():
            if not isinstance(parent, str) or not ASIN.fullmatch(parent) or not isinstance(children, list) or len(children) < 2:
                raise ScopeError("每个父 ASIN 须列出至少两个试点子 ASIN")
            for child in children:
                if (not isinstance(child, str) or not ASIN.fullmatch(child)
                        or child in parents or child in by_child):
                    raise ScopeError("子 ASIN 格式错误、重复归属或与父 ASIN 混用")
                by_child[child] = parent
        reasons = data.get("explanations", {})
        if not isinstance(reasons, dict):
            raise ScopeError("差异说明须按父 ASIN 和指标填写")
        for parent, metrics in reasons.items():
            if parent not in parents or not isinstance(metrics, dict):
                raise ScopeError("差异说明包含试点范围外的父 ASIN")
            for field, reason in metrics.items():
                if field not in METRICS or not isinstance(reason, str) or not reason.strip():
                    raise ScopeError("差异说明所用指标未知或原因为空")
        return cls(store, end - timedelta(days=DAYS - 1), end, stock_date, by_child, reasons)

    @property
    def days(self):
        return [self.start + timedelta(days=offset) for offset in range(DAYS)]


def read_metric(raw, field, source, line):
    if raw is None or not raw.strip():
        raise ScopeError(f"{source} 第 {line} 行缺少 {field}")
    value = raw.strip()
    pattern = r"-?[0-9]{1,10}(?:\.[0-9]{1,4})?" if field in MONEY else r"[0-9]{1,19}"
    if not re.fullmatch(pattern, value):
        raise ScopeError(f"{source} 第 {line} 行的 {field} 格式不符合指标口径")
    return Decimal(value)


def read_report(stream, scope, label):
    reader = csv.DictReader(stream, strict=True)
    header = reader.fieldnames
    if header is None or len(set(header)) != len(header) or not CSV_FIELDS.issubset(header):
        raise ScopeError(f"{label} CSV 缺少列或有重复列名")
    details, snapshots = {}, {}
    for row in reader:
        line = reader.line_num
        if None in row:
            raise ScopeError(f"{label} 第 {line} 行的列数超出表头")
        day = parse_day(row["report_date"], f"{label} 第 {line} 行的业务日期")
        child = row["child_asin"]
        parent = scope.parent_by_child.get(child)
        if row["store_id"] != scope.store or row["currency"] != "USD":
            raise ScopeError(f"{label} 第 {line} 行与试点店铺或美元口径不一致")
        if parent is None or row["parent_asin"] != parent:
            raise ScopeError(f"{label} 第 {line} 行的父子体映射与试点范围不符")
        if scope.start <= day <= scope.end:
            key = (day, child)
            if key in details:
                raise ScopeError(f"{label} 第 {line} 行重复提供了同日同一子 ASIN 的明细")
            details[key] = {f: read_metric(row[f], f, label, line) for f in DAILY}
        elif day != scope.inventory_date:
            raise ScopeError(f"{label} 第 {line} 行超出了业务日期和库存快照范围")
        if day == scope.inventory_date:
            if child in snapshots:
                raise ScopeError(f"{label} 第 {line} 行重复提供了同一子 ASIN 的库存快照")
            snapshots[child] = read_metric(row[INVENTORY], INVENTORY, label, line)
    daily_required = {(day, child) for day in scope.days for child in scope.parent_by_child}
    missing_daily = sorted(daily_required - details.keys())
    missing_inventory = sorted(scope.parent_by_child.keys() - snapshots.keys())
    if missing_daily:
        first_day, first_child = missing_daily[0]
        raise ScopeError(f"{label} 缺少 {len(missing_daily)} 条日明细，例如 {first_day} {first_child}")
    if missing_inventory:
        raise ScopeError(f"{label} 缺少 {len(missing_inventory)} 条库存快照，例如 {missing_inventory[0]}")
    return details, snapshots


def compare(scope, baseline, observed):
    base_days, base_stock = baseline
    observed_days, observed_stock = observed
    pools = {
        parent: {metric: {"baseline": Decimal(0), "observed": Decimal(0), "differences": []}
                 for metric in METRICS}
        for parent in sorted(set(scope.parent_by_child.values()))
    }
    for day, child in sorted(base_days):
        parent = scope.parent_by_child[child]
        for field, value in base_days[day, child].items():
            actual = observed_days[day, child][field]
            accumulate(pools[parent][field], day, child, value, actual)
    for child, value in sorted(base_stock.items()):
        parent = scope.parent_by_child[child]
        accumulate(pools[parent][INVENTORY], scope.inventory_date, child, value, observed_stock[child])

    checks = []
    for parent, metrics in pools.items():
        for metric, values in metrics.items():
            base, actual = values["baseline"], values["observed"]
            delta = actual - base
            within_limit = abs(delta) <= abs(base) * THRESHOLD
            pct = format(abs(delta) * 100 / abs(base), "f") if base else None
            reason = scope.explanations.get(parent, {}).get(metric, "").strip()
            details = values["differences"]
            checks.append({"parent_asin": parent, "metric": metric, "baseline": str(base),
                "observed": str(actual), "signed_delta": str(delta),
                "absolute_relative_error_pct": pct if pct is not None else ("0" if not delta else None),
                "within_1pct": within_limit, "unexplained": bool(details and not reason),
                "explanation": reason or None, "difference_rows": details})
    failed = sum(not check["within_1pct"] for check in checks)
    unexplained = sum(check["unexplained"] for check in checks)
    status = "failed_threshold" if failed else "pending_explanations" if unexplained else "passed"
    return {
        "status": status, "check_count": len(checks), "failed_threshold_count": failed,
        "unexplained_check_count": unexplained,
        "scope": {"store_id": scope.store, "currency": "USD", "timezone": "America/Los_Angeles",
                  "start_date": scope.start.isoformat(), "end_date": scope.end.isoformat(),
                  "inventory_date": scope.inventory_date.isoformat(),
                  "parent_count": len(pools), "child_count": len(scope.parent_by_child),
                  "daily_rows_per_input": len(base_days), "inventory_rows_per_input": len(base_stock)},
        "checks": checks,
    }


def accumulate(bucket, day, child, base, actual):
    bucket["baseline"] += base
    bucket["observed"] += actual
    if base != actual:
        bucket["differences"].append({"report_date": day.isoformat(), "child_asin": child,
            "baseline": str(base), "observed": str(actual), "signed_delta": str(actual - base)})


def unique_json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ScopeError("范围 JSON 含有重复键")
    return result


def make_report(scope_bytes, baseline_bytes, observed_bytes):
    try:
        scope = Scope.from_json(json.loads(scope_bytes.decode("utf-8-sig"), object_pairs_hook=unique_json_object))
        reports = [
            read_report(io.StringIO(data.decode("utf-8-sig"), newline=""), scope, label)
            for data, label in ((baseline_bytes, "领星基准"), (observed_bytes, "试点结果"))
        ]
    except (UnicodeError, json.JSONDecodeError, csv.Error) as exc:
        raise ScopeError("范围 JSON 或报表 CSV 无法解析，请检查 UTF-8 编码和文件格式") from exc
    result = compare(scope, *reports)
    result["input_sha256"] = {name: hashlib.sha256(data).hexdigest() for name, data in
        (("scope", scope_bytes), ("baseline", baseline_bytes), ("observed", observed_bytes))}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True, type=Path, help="父子体与日期范围 JSON")
    parser.add_argument("--baseline", required=True, type=Path, help="领星同口径基准 CSV")
    parser.add_argument("--observed", required=True, type=Path, help="试点实际结果 CSV")
    parser.add_argument("--output", type=Path, help="现有私有目录中新建的报告 JSON")
    args = parser.parse_args(argv)
    try:
        if args.baseline.samefile(args.observed):
            raise ScopeError("请分别提供领星基准与试点结果文件")
        report = make_report(args.scope.read_bytes(), args.baseline.read_bytes(), args.observed.read_bytes())
        if args.output is not None:
            with private_text(args.output) as out:
                json.dump(report, out, ensure_ascii=False, indent=2)
                out.write("\n")
    except ScopeError as exc:
        print(json.dumps({"status": "incomplete_input", "reason": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except OSError:
        print(json.dumps({"status": "file_error", "reason": "输入无法读取或报告文件无法新建"},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({field: report[field] for field in
        ("status", "check_count", "failed_threshold_count", "unexplained_check_count")}))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
