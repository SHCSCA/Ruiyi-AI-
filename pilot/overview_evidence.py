"""Publish scoped daily facts for the overview from private LingXing evidence."""
import argparse
import csv
import hashlib
import io
import json
import os
import sys
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from asin_matrix import ASIN, Amount, Quantity, StoreID, report_children, settlement_window
from assemble_reconciliation import PACIFIC, capture_with_digest, captured_metric, decode_json, read_json, records, selected_values
from private_output import private_text
from reconcile_30d import AD_CLICKS, DAYS, Scope, ScopeError, checked_receipt, parse_day, read_report

DATA_ENV = "RUIYI_OVERVIEW_FILE"
AD_FIELDS = ("total_sales", "spend", "ad_sales")
SOURCES = ("sales_amount", "product_performance")


class DailyFact(BaseModel):
    total_sales: Amount | None = None
    spend: Amount | None = None
    ad_sales: Amount | None = None
    direct_ad_sales: Amount | None = None
    total_orders: Quantity | None = None
    total_units: Quantity | None = None
    natural_orders: Quantity | None = None
    ad_orders: Quantity | None = None
    ad_units: Quantity | None = None
    ad_clicks: Quantity | None = None
    gross_profit: Amount | None = None
    gross_profit_income: Amount | None = None


class OverviewEvidence(BaseModel):
    purpose: Literal["lingxing_overview_daily"]
    store_id: StoreID
    sales_start_date: date
    sales_end_date: date
    parent_by_child: dict[ASIN, ASIN]
    last_sync: AwareDatetime | None = None
    settlement_status: Literal["Disbursed", "DisbursedAndPreSettled"] | None = None
    brand_pending_days: set[date] = Field(default_factory=set, exclude=True)
    facts: dict[date, dict[ASIN, DailyFact]]

    @property
    def available_end_date(self):
        return max(self.sales_end_date, max(self.facts, default=self.sales_end_date))

    @property
    def available_window(self):
        if self.available_end_date == self.sales_end_date:
            return self.sales_start_date, self.sales_end_date
        return self.available_end_date - timedelta(days=DAYS-1), self.available_end_date


def load_ads(scope, sid, pairs, facts):
    hashes = {}
    for exported, proof in pairs:
        document = decode_json(proof)
        header = document.get("receipt") if isinstance(document, dict) else None
        if not isinstance(header, dict):
            raise ScopeError("总览广告明细缺少取数凭据")
        end = parse_day(header.get("end_date"), "广告明细期末日期")
        if end > scope.end or end.toordinal() < DAYS:
            raise ScopeError("总览广告明细期末超出已发布区间")
        stock_day = parse_day(header.get("inventory_date"), "广告明细的库存快照日")
        window = replace(scope, start=end - timedelta(days=DAYS - 1), end=end, inventory_date=stock_day)
        checked, _, _ = checked_receipt(proof, window, sid, hashlib.sha256(exported).hexdigest())
        digest_days = {date.fromisoformat(day): value for day, value in checked["source_sha256"]["days"].items()}
        if hashes.keys() & digest_days.keys():
            raise ScopeError("总览广告取数区间重叠")
        hashes.update(digest_days)
        details, _ = read_report(io.StringIO(exported.decode("utf-8-sig"), newline=""), window, "总览广告明细", include_clicks=True)
        for key, amounts in details.items():
            facts[key].update({field: format(amounts[field], ".4f") for field in AD_FIELDS})
            facts[key]["ad_orders"] = int(amounts["ad_orders"])
            facts[key]["ad_units"] = int(amounts["ad_units"])
            if amounts[AD_CLICKS] is not None:
                facts[key]["ad_clicks"] = int(amounts[AD_CLICKS])
    return hashes


def read_time(raw, latest):
    if raw is None:
        return latest
    try:
        time = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        raise ScopeError("总览来源的采集时间格式无效") from None
    if time.utcoffset() is None:
        raise ScopeError("总览采集时间缺少时区")
    return time if latest is None else max(time, latest)


def load_business_source(scope, day, sources, name, facts):
    rows = records(sources, name, day.isoformat())
    if len(rows) != sources[name]["source_rows"]:
        raise ScopeError(f"{day} {name} 来源条数不完整")
    seen = set()
    for row in rows:
        child = selected_values(scope, row, name)
        if child is None:
            continue
        if child in seen:
            raise ScopeError(f"{day} {name} 包含重复子 ASIN")
        seen.add(child)
        target = facts[(day, child)]
        if name == "sales_amount" and "total_sales" not in target and row.get("value") is not None:
            target["total_sales"] = format(captured_metric(row, "value", "total_sales", day.isoformat(), len(seen)), ".4f")
        if name == "product_performance":
            for field in ("total_orders", "total_units"):
                target[field] = row.get(field)
            total, advertised = row.get("total_orders"), row.get("ad_orders")
            if type(total) is int and type(advertised) is int and 0 <= advertised <= total:
                target["natural_orders"] = total - advertised


def load_business(scope, sid, directory, hashes, facts, *, verified_only=False):
    latest = None
    if directory is None:
        return latest
    if not directory.is_dir():
        raise ScopeError("总览日包目录不存在")
    paths = [directory / f"lingxing-sources-{day}.json" for day in sorted(hashes)] if verified_only else (
        sorted(directory.glob("lingxing-sources-*.json"))
    )
    for path in paths:
        day = parse_day(path.stem.removeprefix("lingxing-sources-"), "日包名称")
        if day > scope.end:
            continue
        sources, digest = capture_with_digest(path, sid, day)
        if day in hashes and digest != hashes[day]:
            raise ScopeError(f"{day} 业务日包与总览广告的取数指纹不同")
        for name in SOURCES:
            node = sources.get(name)
            if not isinstance(node, dict) or node.get("status") not in {"records_returned", "empty_source"}:
                continue
            latest = read_time(node.get("collected_to"), latest)
            load_business_source(scope,day,sources,name,facts)
    return latest


def load_profit(scope, sid, report, facts):
    if report is None:
        return None
    children = report_children(report, scope, sid, "lingxing_settlement_profit_audit")
    window = settlement_window(report, scope)
    rows = report.get("source_rows")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ScopeError("总览缺少领星结算日明细")
    day_rows, gross_by_day, income_by_day = defaultdict(int), defaultdict(Decimal), defaultdict(Decimal)
    seen, seen_children, incomplete_income = set(), set(), set()
    for row in rows:
        day = parse_day(row.get("settlement_date"), "结算日")
        child, sku = row.get("child_asin"), row.get("msku")
        key = (day, child, sku, row.get("deferred_status"))
        if child not in children or not isinstance(sku, str) or not sku or not window.start_date <= day <= window.end_date or key in seen:
            raise ScopeError("总览结算明细存在重复或超出试点范围")
        seen.add(key)
        day_rows[day] += 1
        if children[child].get("profit_ready") is True:
            settlement = DailyFact(gross_profit=row.get("grossProfit"), gross_profit_income=row.get("grossProfitIncome"))
            if settlement.gross_profit is None:
                raise ScopeError("总览已核验子体缺少领星毛利润")
            gross_by_day[(day, child)] += Decimal(settlement.gross_profit)
            if settlement.gross_profit_income is None:
                incomplete_income.add((day, child))
            else:
                income_by_day[(day, child)] += Decimal(settlement.gross_profit_income)
            seen_children.add(child)
    for segment in report["windows"]:
        start, end = date.fromisoformat(segment["start_date"]), date.fromisoformat(segment["end_date"])
        count = segment.get("report_rows")
        if type(count) is not int or count != sum(total for day, total in day_rows.items() if start <= day <= end):
            raise ScopeError("总览结算窗口与来源报告条数不一致")
    for child, item in children.items():
        if item.get("profit_ready") is not True:
            continue
        days = [window.start_date + timedelta(days=offset)
                for offset in range((window.end_date - window.start_date).days + 1)]
        expected = DailyFact(gross_profit=item.get("grossProfit")).gross_profit
        if child not in seen_children or expected is None or sum(gross_by_day[(day, child)] for day in days) != Decimal(expected):
            raise ScopeError("总览逐日毛利润与领星子体核验合计不一致")
        components = item.get("settlement_components")
        expected_income = components.get("gross_profit_income") if isinstance(components, dict) else None
        if expected_income is not None:
            confirmed = DailyFact(gross_profit_income=expected_income).gross_profit_income
            if (any((day, child) in incomplete_income for day in days)
                    or sum(income_by_day[(day, child)] for day in days) != Decimal(confirmed)):
                raise ScopeError("总览逐日毛利润收入与领星子体核验合计不一致")
        for day in days:
            key = (day, child)
            facts[key]["gross_profit"] = format(gross_by_day[key], ".4f")
            if key not in incomplete_income:
                facts[key]["gross_profit_income"] = format(income_by_day[key], ".4f")
    return window.order_status


def build_from_sources(scope_spec, ads, captures, profit, *, verified_only=False):
    scope = Scope.from_json(scope_spec)
    sid = scope_spec.get("lingxing_sid")
    if type(sid) is not int or not 1 <= sid <= 2 ** 63 - 1 or scope.end >= datetime.now(PACIFIC).date():
        raise ScopeError("运营总览需要有效领星 sid 及已结束的美西日期")
    raw = defaultdict(dict)
    hashes = load_ads(scope, sid, ads, raw)
    synced = load_business(scope, sid, captures, hashes, raw, verified_only=verified_only)
    state = load_profit(scope, sid, profit, raw)
    days = defaultdict(dict)
    for (day, child), values in sorted(raw.items()):
        if any(value is not None for value in values.values()):
            days[day][child] = DailyFact.model_validate(values)
    return OverviewEvidence(purpose="lingxing_overview_daily", store_id=scope.store, sales_start_date=scope.start,
                            sales_end_date=scope.end, parent_by_child=scope.parent_by_child, last_sync=synced,
                            settlement_status=state, facts=dict(days))


def build(scope_spec, ads=(), captures=None, profit=None):
    pairs = ((csv_path.read_bytes(), receipt_path.read_bytes()) for csv_path, receipt_path in ads)
    return build_from_sources(scope_spec, pairs, captures, profit)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--ads", type=Path, nargs=2, action="append", metavar=("CSV", "RECEIPT"), default=[])
    parser.add_argument("--captures", type=Path)
    parser.add_argument("--profit", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--group-readable", action="store_true")
    args = parser.parse_args(argv)
    try:
        profit = read_json(args.profit) if args.profit else None
        result = build(read_json(args.scope), args.ads, args.captures, profit)
        with private_text(args.output) as stream:
            if args.group_readable and hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), 0o640)
            stream.write(result.model_dump_json(exclude_none=True) + "\n")
    except (OSError, ValueError, TypeError, csv.Error) as exc:
        reason = str(exc) if isinstance(exc, ScopeError) else "总览证据无法读取、校验或保存"
        print(json.dumps({"status": "failed", "reason": reason}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"status": "prepared", "days": len(result.facts)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
