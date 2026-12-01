"""Read the latest scoped operations snapshot and compare complete source periods."""
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import FileResponse

from asin_matrix import category_code, ratio
from asin_matrix_routes import available_window, matrix_response, scoped_matrix
from assemble_reconciliation import PACIFIC
from overview_metrics import load_evidence, total_if_complete
from overview_routes import SearchCategory
from reconcile_30d import ASIN

PAGE = Path(__file__).resolve().parent / "static" / "daily.html"
METRIC_INPUTS = {
    "sales": ("total_sales",), "orders": ("total_orders",), "spend": ("spend",),
    "natural_order_share": ("natural_orders", "total_orders"), "cpc": ("spend", "ad_clicks"),
    "cvr": ("ad_orders", "ad_clicks"),
}
FIELDS = tuple(dict.fromkeys(field for fields in METRIC_INPUTS.values() for field in fields))
PERCENT = {"natural_order_share", "cvr"}
router = APIRouter()


@router.get("/daily")
def page():
    return FileResponse(PAGE)


def latest_observed(report, end):
    return max((day for day, rows in report.facts.items() if day <= end and any(
        row.total_sales is not None or row.total_orders is not None or row.spend is not None for row in rows.values()
    )), default=None)


def totals(report, day, children):
    rows = report.facts.get(day, {})
    result = {}
    for field in FIELDS:
        values = [getattr(rows[child], field) if child in rows else None for child in children]
        result[field] = total_if_complete(Decimal(value) if value is not None else None for value in values)
    natural, total = result["natural_orders"], result["total_orders"]
    if natural is not None and total is not None and natural > total:
        result["natural_orders"] = None
    return result


def raw_metric(field, parts, days=1):
    values = [parts[key] for key in METRIC_INPUTS[field]]
    if None in values:
        return None
    first = values[0]
    if len(values) == 1:
        return first / days
    denominator = values[1]
    return (first * (100 if field in PERCENT else 1) / denominator) if denominator > 0 else None


def human_value(field, value, *, average=False):
    if value is None:
        return None
    if field == "orders" and not average:
        return int(value)
    precision = Decimal(".0001") if field in ("sales", "spend") else Decimal(".01")
    return format(value.quantize(precision, rounding=ROUND_HALF_UP), "f")


def snapshot_metrics(current, baselines):
    comparison = {field: total_if_complete(day[field] for day in baselines) for field in FIELDS}
    out = []
    for field, inputs in METRIC_INPUTS.items():
        value = raw_metric(field, current)
        base = raw_metric(field, comparison, len(baselines))
        delta = None if value is None or base is None else value - base
        out.append({
            "metric": field, "value": human_value(field, value),
            "baseline": human_value(field, base, average=len(baselines) > 1),
            "change_pct": ratio(delta, abs(base)) if delta is not None else None,
            "change_points": human_value(field, delta) if field in PERCENT else None,
            "input_covered": all(current[key] is not None for key in inputs),
            "baseline_covered_days": sum(all(day[key] is not None for key in inputs) for day in baselines),
        })
    return out


@router.get("/api/v1/daily/snapshot")
def daily_snapshot(store_id: str | None = None, parent_asin: str = "ALL", category: SearchCategory = "ALL",
                   compare_base: Literal["t2", "avg7"] = "t2"):
    parent_asin = parent_asin.strip().upper()
    if parent_asin != "ALL" and not ASIN.fullmatch(parent_asin):
        raise ValueError("请填写有效父 ASIN")
    status, matrix = scoped_matrix(store_id, None, None)
    if status != "ready":
        return matrix_response(status, **available_window(matrix))
    options = [{"parent_asin": parent.parent_asin, "category": category_code(parent.category)}
               for parent in matrix.parents]
    context = {"store_id": matrix.store_id, "currency": matrix.currency, "timezone": PACIFIC.key,
               "parent_asin": parent_asin, "category": category, "compare_base": compare_base, "parents": options}
    children = [child.child_asin for parent in matrix.parents
                if parent_asin in ("ALL", parent.parent_asin) and (category == "ALL" or category_code(parent.category) == category)
                for child in parent.children]
    if not children:
        return matrix_response("scope_empty", **context)
    status, report = load_evidence(matrix)
    if report is None:
        return matrix_response(status, **context)
    expected_day = datetime.now(PACIFIC).date() - timedelta(days=1)
    day = latest_observed(report, min(expected_day, matrix.sales_end_date))
    if day is None:
        return matrix_response("awaiting_daily_evidence", **context)
    length = 1 if compare_base == "t2" else 7
    if day.toordinal() <= length:
        raise ValueError("日报日期无法构成完整的对比区间")
    first = day - timedelta(days=length)
    dates = [first + timedelta(days=offset) for offset in range(length)]
    current = totals(report, day, children)
    data = snapshot_metrics(current, [totals(report, baseline, children) for baseline in dates])
    return matrix_response(
        "ready", **context, report_date=str(day), expected_date=str(expected_day), lag_days=(expected_day-day).days,
        baseline_start_date=str(first), baseline_end_date=str(dates[-1]), baseline_days=length,
        provisional=expected_day - timedelta(days=2) <= day and current["spend"] is not None,
        child_count=len(children), metrics=data,
    )
