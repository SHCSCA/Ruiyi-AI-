"""Compare the first-week 30-day reconciliation for the three pilot parents."""
import argparse
import csv
import hashlib
import io
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from private_output import private_text

DAYS = 30
THRESHOLD = Decimal("0.01")
MONEY = ("total_sales", "spend", "ad_sales")
DIRECT_AD_SALES = "direct_ad_sales"
AD_CLICKS = "ad_clicks"
MONEY_FIELDS = (*MONEY, DIRECT_AD_SALES)
DAILY = (*MONEY, "ad_orders", "ad_units")
INVENTORY = "fba_available"
METRICS = (*DAILY, INVENTORY)
ASIN = re.compile(r"[A-Z0-9]{10}\Z")
STORE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
COMMON_FIELDS = {"store_id", "parent_asin", "child_asin", "currency", *METRICS}
CSV_FIELDS = {*COMMON_FIELDS, "report_date"}
PERIOD_FIELDS = {*COMMON_FIELDS, "sid", "start_date", "end_date", "inventory_date"}
TIMEZONE = "America/Los_Angeles"
PACIFIC = ZoneInfo(TIMEZONE)
SHA256 = re.compile(r"[a-f0-9]{64}\Z")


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
    pattern = r"-?[0-9]{1,10}(?:\.[0-9]{1,4})?" if field in MONEY_FIELDS else r"[0-9]{1,19}"
    if not re.fullmatch(pattern, value):
        raise ScopeError(f"{source} 第 {line} 行的 {field} 格式不符合指标口径")
    return Decimal(value)


def report_rows(stream, fields, scope, label):
    reader = csv.DictReader(stream, strict=True)
    header = reader.fieldnames
    if header is None or len(set(header)) != len(header) or not fields.issubset(header):
        raise ScopeError(f"{label} CSV 缺少列或有重复列名")
    for row in reader:
        line = reader.line_num
        if None in row or any(row[field] is None for field in fields):
            raise ScopeError(f"{label} 第 {line} 行的列数与表头不符")
        child = row["child_asin"]
        parent = scope.parent_by_child.get(child)
        if row["store_id"] != scope.store or row["currency"] != "USD":
            raise ScopeError(f"{label} 第 {line} 行与试点店铺或美元口径不一致")
        if parent is None or row["parent_asin"] != parent:
            raise ScopeError(f"{label} 第 {line} 行的父子体映射与试点范围不符")
        yield line, child, row


def read_report(stream, scope, label, *, include_direct=False, include_clicks=False):
    details, snapshots = {}, {}
    for line, child, row in report_rows(stream, CSV_FIELDS, scope, label):
        day = parse_day(row["report_date"], f"{label} 第 {line} 行的业务日期")
        if scope.start <= day <= scope.end:
            key = (day, child)
            if key in details:
                raise ScopeError(f"{label} 第 {line} 行重复提供了同日同一子 ASIN 的明细")
            details[key] = {f: read_metric(row[f], f, label, line) for f in DAILY}
            if include_direct:
                raw = row.get(DIRECT_AD_SALES)
                details[key][DIRECT_AD_SALES] = read_metric(raw, DIRECT_AD_SALES, label, line) if raw and raw.strip() else None
            if include_clicks:
                raw = row.get(AD_CLICKS)
                details[key][AD_CLICKS] = read_metric(raw, AD_CLICKS, label, line) if raw and raw.strip() else None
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


def read_period_baseline(stream, scope, sid):
    if type(sid) is not int or not 1 <= sid <= 2 ** 63 - 1:
        raise ScopeError("30 天汇总基准需要范围文件中的领星店铺 lingxing_sid")
    details, snapshots = {}, {}
    expected = tuple(str(day) for day in (scope.start, scope.end, scope.inventory_date))
    label = "领星 30 天汇总基准"
    for line, child, row in report_rows(stream, PERIOD_FIELDS, scope, label):
        if row["sid"] != str(sid):
            raise ScopeError(f"{label} 第 {line} 行的 sid 与试点店铺不一致")
        if tuple(row[field] for field in ("start_date", "end_date", "inventory_date")) != expected:
            raise ScopeError(f"{label} 第 {line} 行的 30 天区间或库存日期与试点范围不一致")
        if child in snapshots:
            raise ScopeError(f"{label} 第 {line} 行重复提供了同一子 ASIN 的汇总")
        details[(None, child)] = {field: read_metric(row[field], field, label, line) for field in DAILY}
        snapshots[child] = read_metric(row[INVENTORY], INVENTORY, label, line)
    if missing := sorted(scope.parent_by_child.keys() - snapshots.keys()):
        raise ScopeError(f"{label} 缺少 {len(missing)} 条子体汇总，例如 {missing[0]}")
    return details, snapshots


def period_totals(details):
    totals = {}
    for (_, child), values in details.items():
        current = totals.setdefault((None, child), dict.fromkeys(values, Decimal(0)))
        for field, value in values.items():
            current[field] = None if value is None or current[field] is None else current[field] + value
    return totals


def compare(scope, baseline, observed, *, baseline_grain="daily"):
    base_days, base_stock = baseline
    observed_days, observed_stock = observed
    period = baseline_grain == "period"
    observed_values = period_totals(observed_days) if period else observed_days
    pools = {
        parent: {metric: {"baseline": Decimal(0), "observed": Decimal(0), "differences": []}
                 for metric in METRICS}
        for parent in sorted(set(scope.parent_by_child.values()))
    }
    for day, child in sorted(base_days):
        parent = scope.parent_by_child[child]
        difference_scope = ({"start_date": scope.start.isoformat(), "end_date": scope.end.isoformat()}
                            if period else {"report_date": day.isoformat()})
        for field, value in base_days[day, child].items():
            actual = observed_values[day, child][field]
            accumulate(pools[parent][field], difference_scope, child, value, actual)
    for child, value in sorted(base_stock.items()):
        parent = scope.parent_by_child[child]
        accumulate(pools[parent][INVENTORY], {"report_date": scope.inventory_date.isoformat()},
                   child, value, observed_stock[child])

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
        "scope": {"store_id": scope.store, "currency": "USD", "timezone": TIMEZONE,
                  "start_date": scope.start.isoformat(), "end_date": scope.end.isoformat(),
                  "inventory_date": scope.inventory_date.isoformat(),
                  "parent_count": len(pools), "child_count": len(scope.parent_by_child),
                  "baseline_grain": baseline_grain, "baseline_metric_rows": len(base_days),
                  "observed_daily_rows": len(observed_days), "inventory_rows_per_input": len(base_stock),
                  **({} if period else {"daily_rows_per_input": len(base_days)})},
        "checks": checks,
    }


def accumulate(bucket, difference_scope, child, base, actual):
    bucket["baseline"] += base
    bucket["observed"] += actual
    if base != actual:
        bucket["differences"].append({**difference_scope, "child_asin": child,
            "baseline": str(base), "observed": str(actual), "signed_delta": str(actual - base)})


def unique_json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ScopeError("范围 JSON 含有重复键")
    return result


def snapshot_time(value, inventory_date, label):
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ScopeError(f"{label}须使用带时区偏移的 ISO 8601 时间") from None
    if moment.utcoffset() is None or moment.astimezone(PACIFIC).date() != inventory_date:
        raise ScopeError(f"{label}与美西库存快照日期不一致")
    return moment


def checked_receipt(content, scope, sid, observed_hash):
    prepared = json.loads(content.decode("utf-8-sig"), object_pairs_hook=unique_json_object)
    receipt = prepared.get("receipt") if isinstance(prepared, dict) else None
    expected = {"purpose": "lingxing_30d_observed", "store_id": scope.store, "sid": sid,
                "start_date": str(scope.start), "end_date": str(scope.end), "inventory_date": str(scope.inventory_date),
                "timezone": TIMEZONE, "currency": "USD", "parent_by_child": scope.parent_by_child,
                "observed_sha256": observed_hash}
    if (not isinstance(receipt, dict) or type(sid) is not int or not 1 <= sid <= 2 ** 63 - 1
            or type(receipt.get("sid")) is not int or
            any(receipt.get(field) != value for field, value in expected.items())):
        raise ScopeError("取数凭据与试点范围、店铺或实际 CSV 的指纹不一致")
    source_hashes = receipt.get("source_sha256")
    days = source_hashes.get("days") if isinstance(source_hashes, dict) else None
    if not isinstance(days, dict) or days.keys() != {str(day) for day in scope.days}:
        raise ScopeError("取数凭据缺少完整的 30 天来源指纹")
    hashes = [*days.values(), *(source_hashes.get(field) for field in ("scope", "listing", "stock"))]
    if source_hashes.get("brand_allocation") is not None:
        hashes.append(source_hashes["brand_allocation"])
    if any(not isinstance(value, str) or not SHA256.fullmatch(value) for value in hashes):
        raise ScopeError("取数凭据包含无效的来源指纹")
    low, high = (snapshot_time(receipt.get(field), scope.inventory_date, "实际库存采集时间")
                 for field in ("inventory_collected_from", "inventory_collected_to"))
    if low > high:
        raise ScopeError("实际库存采集起止时间无效")
    return receipt, low, high


def make_report(scope_bytes, baseline_bytes, observed_bytes, *, baseline_grain="daily",
                observed_receipt=None, baseline_inventory_at=None):
    try:
        spec = json.loads(scope_bytes.decode("utf-8-sig"), object_pairs_hook=unique_json_object)
        scope = Scope.from_json(spec)
        if scope.end >= datetime.now(PACIFIC).date():
            raise ScopeError("30 天对账仅接受已结束的美西业务日")
        base_stream = io.StringIO(baseline_bytes.decode("utf-8-sig"), newline="")
        if baseline_grain == "period":
            baseline = read_period_baseline(base_stream, scope, spec.get("lingxing_sid"))
        elif baseline_grain == "daily":
            baseline = read_report(base_stream, scope, "领星基准")
        else:
            raise ScopeError("基准粒度须为 daily 或 period")
        observed = read_report(io.StringIO(observed_bytes.decode("utf-8-sig"), newline=""), scope, "试点结果")
        hashes = {name: hashlib.sha256(data).hexdigest() for name, data in (
            ("scope", scope_bytes), ("baseline", baseline_bytes), ("observed", observed_bytes))}
        evidence = {"inventory_alignment": "date_only"}
        if observed_receipt is not None:
            receipt, low, high = checked_receipt(observed_receipt, scope, spec.get("lingxing_sid"), hashes["observed"])
            hashes["observed_receipt"] = hashlib.sha256(observed_receipt).hexdigest()
            evidence["observed_receipt"] = receipt
        if baseline_inventory_at is not None:
            if observed_receipt is None:
                raise ScopeError("校验领星基准库存时点须提供实际结果的取数凭据")
            instant = snapshot_time(baseline_inventory_at, scope.inventory_date, "领星基准库存时点")
            if not low <= instant <= high:
                raise ScopeError("领星基准库存时点超出实际 FBA 采集区间")
            evidence.update(inventory_alignment="within_observed_collection_interval",
                            baseline_inventory_at=instant.isoformat())
    except (UnicodeError, json.JSONDecodeError, csv.Error) as exc:
        raise ScopeError("范围 JSON 或报表 CSV 无法解析，请检查 UTF-8 编码和文件格式") from exc
    result = compare(scope, baseline, observed, baseline_grain=baseline_grain)
    result["input_sha256"] = hashes
    result["evidence"] = evidence
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True, type=Path, help="父子体与日期范围 JSON")
    parser.add_argument("--baseline", required=True, type=Path, help="领星同口径基准 CSV")
    parser.add_argument("--baseline-export", action="append", type=Path, default=[],
                        help="原始领星导出文件，可重复指定，记录文件指纹供追溯")
    parser.add_argument("--baseline-grain", choices=("daily", "period"), default="daily",
                        help="按子体逐日，或按子体提供 30 天汇总")
    parser.add_argument("--observed", required=True, type=Path, help="试点实际结果 CSV")
    parser.add_argument("--observed-receipt", type=Path, help="实际结果整理程序以 --include-receipt 输出的私有 JSON")
    parser.add_argument("--baseline-inventory-at", help="领星基准记录的库存时点，带时区的 ISO 8601")
    parser.add_argument("--output", type=Path, help="现有私有目录中新建的报告 JSON")
    args = parser.parse_args(argv)
    try:
        if args.baseline.samefile(args.observed):
            raise ScopeError("请分别提供领星基准与试点结果文件")
        report = make_report(args.scope.read_bytes(), args.baseline.read_bytes(), args.observed.read_bytes(),
                             baseline_grain=args.baseline_grain, baseline_inventory_at=args.baseline_inventory_at,
                             observed_receipt=args.observed_receipt.read_bytes() if args.observed_receipt else None)
        if args.baseline_export:
            exports = []
            for path in args.baseline_export:
                if path.samefile(args.observed) or path.samefile(args.baseline):
                    raise ScopeError("请单独保留领星原始导出供追溯")
                with path.open("rb") as stream:
                    digest = hashlib.sha256()
                    while chunk := stream.read(128 * 1024):
                        digest.update(chunk)
                exports.append({"file": path.name, "sha256": digest.hexdigest()})
            report["evidence"]["baseline_exports"] = exports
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
    summary = {field: report[field] for field in
               ("status", "check_count", "failed_threshold_count", "unexplained_check_count")}
    print(json.dumps({**summary, "baseline_grain": args.baseline_grain,
                      "inventory_alignment": report["evidence"]["inventory_alignment"]}))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
