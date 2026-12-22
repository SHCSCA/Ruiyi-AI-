"""Group closed Pacific business dates into ledger periods for the pilot."""
import csv
import io
from calendar import monthrange
from datetime import date, timedelta
from hashlib import sha256
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import Response

from asin_matrix import settlement_display_enabled
from asin_matrix_routes import matrix_response
from assemble_reconciliation import PACIFIC
from daily_export import daily_csv
from daily_snapshot import (FIELDS, METRIC_INPUTS, daily_scope, human_value, previous_business_day,
                            raw_metric, snapshot_metrics, totals)
from overview_metrics import load_evidence, total_if_complete
from overview_routes import SearchCategory
from pilot_scope import MODE
from reconcile_30d import parse_day
import parent_sales


def with_parent_metrics(parts, day, basis):
    if basis is None:
        return parts
    return {**parts, **parent_sales.day_totals(basis, day)}

Granularity = Literal["day", "week", "month"]
DEFAULT_LIMITS = {"day": 14, "week": 6, "month": 6}
MAX_LIMITS = {"day": 366, "week": 54, "month": 13}
router = APIRouter()


def period_bounds(anchor, granularity):
    if granularity == "week":
        first = anchor - timedelta(days=anchor.weekday())
        return first, first + timedelta(days=6)
    if granularity == "month":
        return anchor.replace(day=1), anchor.replace(day=monthrange(anchor.year, anchor.month)[1])
    return anchor, anchor


def period_record(report, children, start, end, cutoff, settlement, mode, *, paired=False, basis=None):
    last = min(cutoff, end)
    day_count = (last - start).days + 1
    days = [start + timedelta(days=offset) for offset in range(day_count)]
    records = [totals(report, day, children) for day in days]
    for day, parts in zip(days, records):
        if settlement is None or not settlement.start_date <= day <= settlement.end_date:
            parts["gross_profit"] = None
    combined = {name: total_if_complete(record[name] for record in records) for name in FIELDS}
    metrics = [name for name in METRIC_INPUTS if paired or name not in ("units", "ad_units") or name == "units" and mode == "units"]
    covered = {name: sum(all(day[field] is not None for field in METRIC_INPUTS[name]) for day in records)
               for name in metrics}
    values = {name: human_value(name, raw_metric(name, combined)) for name in metrics}
    # Keep the actual operands before replacing the sales card with the full Listing.
    # A partial period, a zero denominator and missing ad sales are distinct cases.
    if paired:
        for key, field in (("pilot_sales", "total_sales"), ("ad_sales", "ad_sales")):
            values[key] = human_value("sales", combined[field])
            covered[key] = sum(row[field] is not None for row in records)
    if basis is not None:
        parent_days = [parent_sales.day_totals(basis, day) for day in days]
        for key, field in (("sales", "total_sales"), ("orders", "total_orders"), ("units", "total_units")):
            values[key] = human_value(key, total_if_complete(row[field] for row in parent_days))
            covered[key] = sum(row[field] is not None for row in parent_days)
    return {"start_date": str(start), "end_date": str(last), "calendar_end_date": str(end),
            "days": day_count, "period_to_date": last < end,
            "observed_days": sum(any(value is not None for value in record.values()) for record in records),
            "provisional": any(day >= cutoff - timedelta(days=2) and record["spend"] is not None
                               for day, record in zip(days, records)),
            "covered_days": covered, **values}


def period_cards(report, dates, scoped, context, compare_base, mode, *, paired=False, basis=None):
    first, last = (date.fromisoformat(dates[key]) for key in ("start_date", "end_date"))
    children = [child.child_asin for _, child in scoped]
    days = dates["days"]
    baseline_days = 7 if compare_base == "avg7" else days
    if first.toordinal() <= baseline_days:
        raise ValueError("日报日期无法构成完整的对比区间")
    current = [totals(report, first + timedelta(days=offset), children) for offset in range(days)]
    baseline = [totals(report, first - timedelta(days=offset + 1), children) for offset in range(baseline_days)]
    combined = {field: total_if_complete(row[field] for row in current) for field in FIELDS}
    output = {"start_date": str(first), "end_date": str(last), "days": days,
              "baseline_days": baseline_days, "metrics": snapshot_metrics(combined, baseline, mode, period_days=days, paired=paired)}
    if basis is not None:
        parent_current = [with_parent_metrics(row, first + timedelta(days=i), basis) for i, row in enumerate(current)]
        parent_prior = [with_parent_metrics(row, first - timedelta(days=i+1), basis) for i, row in enumerate(baseline)]
        amounts = {field: total_if_complete(row[field] for row in parent_current) for field in FIELDS}
        parent_cards = {card["metric"]: card for card in snapshot_metrics(amounts, parent_prior, paired=True, period_days=days)}
        output["metrics"] = [parent_cards[c["metric"]] if c["metric"] in ("sales", "orders", "units") else c
                             for c in output["metrics"]]
    if days == 1:
        exported = daily_csv(report, last, scoped, context)
        if exported is not None:
            output["export_revision"] = sha256(exported).hexdigest()
    return output


@router.get("/api/v1/daily/period-logs")
def period_logs(store_id: str | None = None, granularity: Granularity = "day", parent_asin: str = "ALL",
                category: SearchCategory = "ALL", limit: Annotated[int | None, Query(ge=1, le=366)] = None,
                metric_mode: MODE = "orders", start_date: str | None = None, end_date: str | None = None,
                compare_base: Literal["t2", "avg7"] | None = None, paired: bool = False, export: Literal["csv"] | None = None):
    count = DEFAULT_LIMITS[granularity] if limit is None else limit
    if count > MAX_LIMITS[granularity]:
        raise ValueError(f"该时间粒度最多可查询 {MAX_LIMITS[granularity]} 期")
    status, matrix, scoped, context = daily_scope(store_id, parent_asin, category)
    if status != "ready":
        return matrix_response(status, items=[], **context)
    context.update(granularity=granularity, limit=count, child_count=len(scoped))
    status, report = load_evidence(matrix)
    if report is None:
        return matrix_response(status, items=[], **context)

    cutoff = previous_business_day()
    if (start_date is None) != (end_date is None):
        raise ValueError("经营流水须同时选择开始和结束日期")
    lower_bound = None
    if start_date is not None:
        lower_bound = parse_day(start_date, "经营流水开始日期")
        upper_bound = parse_day(end_date, "经营流水结束日期")
        if lower_bound > upper_bound:
            raise ValueError("经营流水开始日期须早于或等于结束日期")
        cutoff = min(cutoff, upper_bound)
    anchor = cutoff
    basis = None
    if paired:
        metric_mode = "orders"
        parent_ids = {parent.parent_asin for parent, _ in scoped}
        context.update(sales_scope="published_pilot", parent_count=len(parent_ids),
                       last_sync_pst=report.last_sync.astimezone(PACIFIC).isoformat() if report.last_sync else None)
        if getattr(matrix, "lingxing_sid", None):
            first_possible = lower_bound or (cutoff - timedelta(days=min(cutoff.toordinal()-1, count * {"day":1,"week":7,"month":31}[granularity])))
            first_possible -= timedelta(days=min(first_possible.toordinal()-1, 31))
            basis = parent_sales.sales_by_parent(matrix, parent_ids, first_possible, cutoff)
            if basis is None:
                basis = {"parents": dict.fromkeys(parent_ids, set()), "days": {}, "listing_as_of": None}
            context.update(sales_scope="lingxing_parents", listing_as_of=basis["listing_as_of"])
    children = [child.child_asin for _, child in scoped]
    settlement = matrix.settlement
    if settlement is not None and settlement.order_status != report.settlement_status:
        settlement = None
    profit_basis = {"source": "lingxing", "field": "grossProfit", "date_basis": "settlement_date",
                    "display_enabled": settlement_display_enabled(),
                    "order_status": settlement.order_status if settlement else None,
                    "window_start_date": str(settlement.start_date) if settlement else None,
                    "window_end_date": str(settlement.end_date) if settlement else None}
    items = []
    for _ in range(count):
        if lower_bound is not None and anchor < lower_bound:
            break
        first, last = period_bounds(anchor, granularity)
        selected_first = first if lower_bound is None else max(first, lower_bound)
        items.append(period_record(report, children, selected_first, last, cutoff, settlement, metric_mode, paired=paired, basis=basis))
        anchor = first - timedelta(days=1)
    status = "ready" if any(row["observed_days"] for row in items) else "awaiting_daily_evidence"
    if export == "csv":
        columns = {"start_date":"起始美西日", "end_date":"截止美西日", "sales":"销售额", "orders":"订单",
                   "units":"件数", "spend":"广告花费", "ad_clicks":"广告点击", "ad_orders":"广告订单",
                   "ad_units":"广告件数", "acos":"ACOS%", "roas":"ROAS", "tacos":"试点TACOS%",
                   "cpc":"CPC", "cvr":"CVR%", "natural_order_share":"试点自然单占比%"}
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(columns.values())
        for row in items:
            writer.writerow(row.get(field) for field in columns)
        return Response(stream.getvalue().encode("utf-8-sig"), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="operations-summary.csv"', "Cache-Control":"no-store"})
    if compare_base is not None and items:
        context["selected_period"] = period_cards(report, items[0], scoped, context, compare_base, metric_mode, paired=paired, basis=basis)
        if basis:
            dates = [date.fromisoformat(items[0]["start_date"]) + timedelta(days=i) for i in range(items[0]["days"])]
            context["parent_comparison"] = parent_sales.compare_parents(basis, matrix, report, dates)
    return matrix_response(status, **context, cutoff_date=str(cutoff), profit_basis=profit_basis,
                           metric_mode=metric_mode, items=items)
