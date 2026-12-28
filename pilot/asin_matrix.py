"""Assemble the private ASIN inventory and LingXing settlement evidence view."""
import argparse
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import io
import csv
import json
import os
from pathlib import Path
import sys
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from asin_profiles import RankKeywords, ReturnRate
from assemble_reconciliation import PACIFIC, decode_json, read_json
from private_output import private_text
from reconcile_30d import (AD_CLICKS, DAILY, DIRECT_AD_SALES, Scope, ScopeError, checked_receipt, parse_day,
                          period_totals, read_report)

PURPOSE = "v5_pilot_asin_matrix"
ASIN = Annotated[str, Field(pattern=r"^[A-Z0-9]{10}$")]
StoreID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
Quantity = Annotated[int, Field(strict=True, ge=0)]
Amount = Annotated[str, Field(pattern=r"^-?[0-9]+(?:\.[0-9]{1,4})?$")]
Issue = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,95}$")]
CATEGORY_CODES = {"花洒": "shower", "水龙头": "faucet", "浴缸龙头": "tub"}
Category = Literal["shower", "faucet", "tub"]
Lifecycle = Literal["NEW", "GROWTH", "MATURE", "CLEARANCE"]


class Advertising(BaseModel):
    total_sales: Amount | None
    spend: Amount | None
    ad_sales: Amount | None
    ad_orders: Quantity | None
    ad_units: Quantity | None
    acos_pct: Amount | None
    tacos_pct: Amount | None
    ad_order_value: Amount | None
    direct_ad_sales: Amount | None = None
    direct_acos_pct: Amount | None = None
    ad_clicks: Quantity | None = None
    cpc: Amount | None = None
    cvr_pct: Amount | None = None


class SettlementBreakdown(BaseModel):
    sales: Amount | None = None
    platform_income: Amount | None = None
    platform_expense: Amount | None = None
    total_cost: Amount | None = None
    tax: Amount | None = None
    purchase_cost: Amount | None = None
    first_mile_cost: Amount | None = None
    other_cost: Amount | None = None
    platform_fee: Amount | None = None
    fba_delivery_fee: Amount | None = None
    multichannel_delivery_fee: Amount | None = None
    settlement_ads_cost: Amount | None = None
    sales_refunds: Amount | None = None
    fee_refunds: Amount | None = None
    gross_profit_income: Amount | None = None
    gross_margin_pct: Amount | None = None
    unclassified_adjustment: Amount | None = None


class Metrics(BaseModel):
    fba_available: Quantity | None
    fba_inbound: Quantity | None
    dos_days: Quantity | None
    settlement_gross_profit: Amount | None
    profit_ready: bool
    advertising: Advertising | None = None

    @model_validator(mode="after")
    def check_readiness(self):
        if self.profit_ready != (self.settlement_gross_profit is not None):
            raise ValueError("利润数值与可用状态不一致")
        return self


class InventoryDetail(BaseModel):
    listing_active: bool | None
    available_blocker: Issue | None
    inbound_blocker: Issue | None
    avg_daily_units_30d: Amount | None
    missing_sales_dates: list[date]


class Child(Metrics):
    child_asin: ASIN
    lifecycle_stage: Lifecycle = "MATURE"
    dos_state: Literal["pending_coverage", "no_sales", "calculated"]
    profit_blockers: list[Issue]
    rank_keywords: RankKeywords = Field(default_factory=list)
    settlement_breakdown: SettlementBreakdown | None = None
    inventory_detail: InventoryDetail | None = None

class Parent(Metrics):
    parent_asin: ASIN
    category: str | None
    missing_child_dos: Quantity
    children: list[Child]


class SettlementWindow(BaseModel):
    start_date: date
    end_date: date
    order_status: Literal["Disbursed", "DisbursedAndPreSettled"]


class Matrix(BaseModel):
    purpose: Literal["v5_pilot_asin_matrix"]
    store_id: StoreID
    currency: Literal["USD"]
    sales_start_date: date
    sales_end_date: date
    inventory_date: date
    inventory_captured_to: AwareDatetime | None = None
    inventory_snapshot_missing: bool = False
    settlement: SettlementWindow | None
    advertising_basis: Literal["lingxing_30d_observed", "lingxing_published_daily"] | None = None
    category_return_rates: dict[Category, ReturnRate] = Field(default_factory=dict)
    parents: list[Parent]


def settlement_display_enabled():
    return os.environ.get("RUIYI_ENABLE_SETTLEMENT_PROFIT") == "1"


def category_code(category):
    label = category.strip() if category else ""
    code = CATEGORY_CODES.get(label, label.lower())
    return code if code in CATEGORY_CODES.values() else "unclassified"


def active_categories(matrix):
    return sorted({category_code(parent.category) for parent in matrix.parents})


def evidence(path):
    if path is None:
        return None, None
    data = path.read_bytes()
    return decode_json(data), hashlib.sha256(data).hexdigest()


def report_children(report, scope, sid, purpose):
    if report is None:
        return {}
    if (not isinstance(report, dict) or report.get("purpose") != purpose or type(report.get("sid")) is not int
            or report["sid"] != sid or report.get("timezone") != PACIFIC.key
            or report.get("store_id", scope.store) != scope.store or report.get("inventory_date") != str(scope.inventory_date)):
        raise ScopeError("核验报告与试点店铺、时区或库存快照日不同")
    children = report.get("children")
    if (not isinstance(children, dict) or children.keys() != scope.parent_by_child.keys()
            or any(not isinstance(item, dict) or item.get("parent_asin") != scope.parent_by_child[child]
                   for child, item in children.items())):
        raise ScopeError("核验报告的父子 ASIN 映射与试点范围不一致")
    return children


def settlement_window(report, scope):
    if report is None:
        return None
    from lingxing_profit_audit import SETTLEMENT_STATUSES

    if (report.get("date_basis"), report.get("currency")) != ("settlement_date", "USD") or (
        report.get("order_status") not in SETTLEMENT_STATUSES
    ):
        raise ScopeError("利润核验须使用领星美元结算口径及已识别的交易状态")
    windows = report.get("windows")
    if not isinstance(windows, list) or not windows or any(not isinstance(item, dict) for item in windows):
        raise ScopeError("利润核验缺少结算日期范围")
    days = [(parse_day(row.get("start_date"), "结算开始日"), parse_day(row.get("end_date"), "结算期末日"))
            for row in windows]
    if (days[-1][1] != scope.end or any(start > end or (end - start).days >= 30 for start, end in days)
            or any((right[0] - left[1]) != timedelta(days=1) for left, right in zip(days, days[1:]))):
        raise ScopeError("利润结算区间不连续或与试点期末日不一致")
    return SettlementWindow(start_date=days[0][0], end_date=days[-1][1], order_status=report["order_status"])


def optional_units(row, name):
    from lingxing_openapi_probe import integer

    value = row.get(name)
    return None if value is None else integer(value, name)


def stock_hash(report):
    source_hashes = report.get("source_sha256", {}) if report else {}
    return source_hashes.get("stock") if isinstance(source_hashes, dict) else None


def settlement_breakdown(profit, gross):
    components = profit.get("settlement_components")
    if components is None:
        return None
    from lingxing_profit_audit import SETTLEMENT_COMPONENTS

    if not isinstance(components, dict) or components.keys() != SETTLEMENT_COMPONENTS.keys():
        raise ScopeError("领星结算构成字段不完整")
    data = SettlementBreakdown.model_validate(components)
    if gross is None:
        return data
    gross_amount = Decimal(gross)
    income = Decimal(data.gross_profit_income) if data.gross_profit_income is not None else None
    groups = (data.platform_income, data.platform_expense, data.total_cost, data.tax)
    adjustment = None if None in groups else format(gross_amount - sum(map(Decimal, groups)), ".4f")
    return data.model_copy(update={"gross_margin_pct": ratio(gross_amount, income, positive_only=False),
                                   "unclassified_adjustment": adjustment})


def child_metrics(asin, inventory, profit, hashes_disagree, advertising=None, *, rank_keywords, lifecycle_stage):
    available = optional_units(inventory, "fba_available")
    inbound = optional_units(inventory, "fba_inbound")
    dos = optional_units(inventory, "dos_days")
    dos_state = inventory.get("dos_state", "pending_coverage")
    if dos_state not in ("pending_coverage", "calculated", "no_sales") or (
        (dos_state == "pending_coverage") != (dos is None) or (dos is not None and available is None)
        or (dos_state == "no_sales" and dos != 999)
    ):
        raise ScopeError("DOS 核验记录的数值和覆盖状态不一致")
    blockers = []
    gross = None
    if not profit:
        blockers.append("profit_evidence_unavailable")
    else:
        if type(profit.get("profit_ready")) is not bool or not isinstance(profit.get("profit_blockers"), list):
            raise ScopeError("利润核验缺少子体可用状态")
        blockers.extend(profit["profit_blockers"])
        profit_stock = optional_units(profit, "fba_available")
        if profit_stock is None or (inventory and available is None):
            blockers.append("unverified_fba_inventory")
        elif inventory and (hashes_disagree or available != profit_stock):
            blockers.append("inventory_snapshot_mismatch")
        if not inventory:
            available = profit_stock
        if not profit["profit_ready"] and not blockers:
            blockers.append("settlement_not_ready")
        if profit.get("grossProfit") is None:
            blockers.append("missing_gross_profit")
        elif not blockers:
            from lingxing_openapi_probe import money

            gross = format(money(profit["grossProfit"], "grossProfit", nonnegative=False), ".4f")
    return Child(child_asin=asin, fba_available=available, fba_inbound=inbound, dos_days=dos, dos_state=dos_state,
                 settlement_gross_profit=gross, profit_ready=gross is not None, profit_blockers=sorted(set(blockers)),
                 advertising=advertising, rank_keywords=rank_keywords, lifecycle_stage=lifecycle_stage,
                 settlement_breakdown=settlement_breakdown(profit, gross))


def with_all(children, field, combine):
    values = [getattr(row, field) for row in children]
    return None if None in values else combine(values)


def read_advertising(evidence, scope, sid):
    if evidence is None:
        return {}
    csv_bytes, receipt = evidence
    checked_receipt(receipt, scope, sid, hashlib.sha256(csv_bytes).hexdigest())
    details, _ = read_report(io.StringIO(csv_bytes.decode("utf-8-sig"), newline=""), scope, "矩阵广告日明细",
                             include_direct=True, include_clicks=True)
    return {child: values for (_, child), values in period_totals(details).items()}


def ratio(numerator, denominator, *, percentage=True, positive_only=True):
    if numerator is None or not denominator or (positive_only and denominator < 0):
        return None
    value = numerator * (100 if percentage else 1) / denominator
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def advertising_metrics(totals):
    amounts = {field: format(totals[field], ".4f") if totals[field] is not None else None
               for field in ("total_sales", "spend", "ad_sales")}
    quantities = {field: int(totals[field]) if totals[field] is not None else None for field in ("ad_orders", "ad_units")}
    direct = totals.get(DIRECT_AD_SALES)
    clicks = totals.get(AD_CLICKS)
    return Advertising(**amounts, **quantities, acos_pct=ratio(totals["spend"], totals["ad_sales"]),
                       tacos_pct=ratio(totals["spend"], totals["total_sales"]),
                       ad_order_value=ratio(totals["ad_sales"], totals["ad_orders"], percentage=False),
                       direct_ad_sales=format(direct, ".4f") if direct is not None else None,
                       direct_acos_pct=ratio(totals["spend"], direct),
                       ad_clicks=int(clicks) if clicks is not None else None,
                       cpc=ratio(totals["spend"], clicks, percentage=False),
                       cvr_pct=ratio(totals["ad_orders"], clicks))


def build(spec, inventory=None, profit=None, *, ad_evidence=None):
    scope = Scope.from_json(spec)
    sid = spec.get("lingxing_sid")
    if type(sid) is not int or not 1 <= sid <= 2 ** 63 - 1 or scope.end >= datetime.now(PACIFIC).date():
        raise ScopeError("父子体核验需要正式的试点 sid 和已经结束的美西业务区间")
    categories = spec.get("parent_categories", {})
    if not isinstance(categories, dict) or any(parent not in spec["parents"] or not isinstance(name, str) or not name.strip()
                                              for parent, name in categories.items()):
        raise ScopeError("品类必须对应范围内的父体")
    rank_keywords = spec.get("rank_keywords", {})
    if not isinstance(rank_keywords, dict) or rank_keywords.keys() - scope.parent_by_child.keys():
        raise ScopeError("核心词必须绑定到试点范围内的子 ASIN")
    stages = spec.get("lifecycle_stages", {})
    if not isinstance(stages, dict) or stages.keys() - scope.parent_by_child.keys():
        raise ScopeError("生命周期必须对应试点范围内的子 ASIN")
    stock = report_children(inventory, scope, sid, "v5_fba_inventory_dos")
    settlements = report_children(profit, scope, sid, "lingxing_settlement_profit_audit")
    window = settlement_window(profit, scope)
    if inventory and (inventory.get("sales_start_date"), inventory.get("sales_end_date")) != (str(scope.start), str(scope.end)):
        raise ScopeError("库存 DOS 销量区间与试点范围不一致")
    inventory_hash, profit_hash = stock_hash(inventory), stock_hash(profit)
    hashes_disagree = bool(inventory_hash and profit_hash and inventory_hash != profit_hash)
    ad_totals = read_advertising(ad_evidence, scope, sid)
    parents = []
    for parent, ids in sorted(spec["parents"].items()):
        children = [child_metrics(asin, stock.get(asin, {}), settlements.get(asin, {}), hashes_disagree,
                                  advertising_metrics(ad_totals[asin]) if ad_totals else None,
                                  rank_keywords=rank_keywords.get(asin, []), lifecycle_stage=stages.get(asin, "MATURE"))
                    for asin in sorted(ids)]
        parent_ads = None
        if ad_totals:
            combined = {field: sum(ad_totals[asin][field] for asin in ids) for field in DAILY}
            clicks = [ad_totals[asin][AD_CLICKS] for asin in ids]
            combined[AD_CLICKS] = sum(clicks) if None not in clicks else None
            parent_ads = advertising_metrics(combined)
        gross = with_all(children, "settlement_gross_profit", lambda amounts: format(sum(map(Decimal, amounts)), ".4f"))
        parents.append(Parent(parent_asin=parent, category=categories.get(parent), children=children,
                              profit_ready=gross is not None, settlement_gross_profit=gross, advertising=parent_ads,
                              fba_available=with_all(children, "fba_available", sum), fba_inbound=with_all(children, "fba_inbound", sum),
                              dos_days=with_all(children, "dos_days", min), missing_child_dos=sum(row.dos_days is None for row in children)))
    return Matrix(purpose=PURPOSE, store_id=scope.store, currency="USD", sales_start_date=scope.start, sales_end_date=scope.end,
                  inventory_date=scope.inventory_date, settlement=window,
                  advertising_basis="lingxing_30d_observed" if ad_totals else None,
                  category_return_rates=spec.get("category_return_rates", {}), parents=parents)


def main(argv=None):
    from lingxing_openapi_probe import ProbeError

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--profit", type=Path)
    parser.add_argument("--ads", type=Path, help="由 30 天日包整理得到的实际对账 CSV")
    parser.add_argument("--ads-receipt", type=Path, help="实际对账 CSV 对应的取数凭据")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--group-readable", action="store_true", help="供专用试点组读取私有摘要")
    args = parser.parse_args(argv)
    if bool(args.ads) != bool(args.ads_receipt):
        parser.error("广告 CSV 与取数凭据须同时提供")
    try:
        inventory, inventory_hash = evidence(args.inventory)
        profit, profit_hash = evidence(args.profit)
        ads = (args.ads.read_bytes(), args.ads_receipt.read_bytes()) if args.ads else None
        result = build(read_json(args.scope), inventory, profit, ad_evidence=ads)
        with private_text(args.output) as stream:
            if args.group_readable and hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), 0o640)
            report = {**result.model_dump(mode="json"), "source_sha256": {"inventory": inventory_hash, "profit": profit_hash}}
            if ads:
                report["source_sha256"].update(ads=hashlib.sha256(ads[0]).hexdigest(),
                                               ads_receipt=hashlib.sha256(ads[1]).hexdigest())
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (OSError, ValueError, TypeError, ProbeError, csv.Error) as exc:
        reason = str(exc) if isinstance(exc, (ScopeError, ProbeError)) else "试点矩阵证据无法读取或汇总文件无法新建"
        print(json.dumps({"status": "failed", "reason": reason}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"status": "prepared", "parents": len(result.parents),
                      "ads_ready": result.advertising_basis is not None,
                      "profit_ready_children": sum(row.profit_ready for parent in result.parents for row in parent.children)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
