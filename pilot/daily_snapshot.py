"""Read the latest scoped operations snapshot and compare complete source periods."""
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, Response

from asin_matrix import category_code, ratio
from asin_matrix_routes import available_window, matrix_response, scoped_matrix
from assemble_reconciliation import PACIFIC
from daily_export import daily_csv
from overview_metrics import load_evidence, total_if_complete
from overview_routes import SearchCategory
from pilot_scope import MODE
from reconcile_30d import ASIN, parse_day

PAGE = Path(__file__).resolve().parent / "static" / "daily.html"
METRIC_INPUTS = {
    "sales": ("total_sales",), "orders": ("total_orders",), "units": ("total_units",), "spend": ("spend",),
    "natural_order_share": ("natural_orders", "total_orders"), "cpc": ("spend", "ad_clicks"),
    "cvr": ("ad_orders", "ad_clicks"),
    "ad_clicks": ("ad_clicks",), "ad_orders": ("ad_orders",), "ad_units": ("ad_units",),
    "acos": ("spend", "ad_sales"), "roas": ("ad_sales", "spend"), "tacos": ("spend", "total_sales"),
    "settlement_profit": ("gross_profit",),
}
SNAPSHOT_METRICS = ("sales", "orders", "spend", "natural_order_share", "cpc", "cvr")
FIELDS = tuple(dict.fromkeys(field for fields in METRIC_INPUTS.values() for field in fields))
PERCENT = {"natural_order_share", "cvr", "acos", "tacos"}
router = APIRouter()


@router.get("/daily")
def page():
    return FileResponse(PAGE)


def previous_business_day():
    return datetime.now(PACIFIC).date() - timedelta(days=1)


def closed_business_day(value):
    cutoff = previous_business_day()
    day = cutoff if value is None else parse_day(value, "报表业务日")
    if day > cutoff:
        raise ValueError("日报只查询已结束的美西业务日")
    return day


def latest_observed(report, end):
    return max((day for day, rows in report.facts.items() if day <= end and any(
        any(value is not None for value in (row.total_sales, row.total_orders, row.total_units, row.spend))
        for row in rows.values()
    )), default=None)


def totals(report, day, children):
    facts = report.facts.get(day, {})
    rows = [facts.get(child) for child in children]
    result = {}
    for field in FIELDS:
        values = [getattr(row, field) if row is not None else None for row in rows]
        result[field] = total_if_complete(Decimal(value) if value is not None else None for value in values)
    if result["natural_orders"] is not None and any(
        row.total_orders is None or row.natural_orders > row.total_orders for row in rows
    ):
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
    if field in ("orders", "units", "ad_clicks", "ad_orders", "ad_units") and not average:
        return int(value)
    precision = Decimal(".0001") if field in ("sales", "spend", "settlement_profit") else Decimal(".01")
    return format(value.quantize(precision, rounding=ROUND_HALF_UP), "f")


def snapshot_metrics(current, baselines, mode="orders", *, period_days=1, paired=False):
    comparison = {field: total_if_complete(day[field] for day in baselines) for field in FIELDS}
    out = []
    for metric in (("sales", "orders", "units", *SNAPSHOT_METRICS[2:]) if paired else SNAPSHOT_METRICS):
        field = mode if metric == "orders" else metric
        inputs = METRIC_INPUTS[field]
        value = raw_metric(field, current)
        base = raw_metric(field, comparison, len(baselines))
        if base is not None and len(inputs) == 1:
            base *= period_days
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


def daily_scope(store_id, parent_asin, category):
    parent_asin = parent_asin.strip().upper()
    if parent_asin != "ALL" and not ASIN.fullmatch(parent_asin):
        raise ValueError("请填写有效父 ASIN")
    status, matrix = scoped_matrix(store_id, None, None)
    if status != "ready":
        return status, matrix, [], available_window(matrix)
    options = [{"parent_asin": parent.parent_asin, "category": category_code(parent.category)}
               for parent in matrix.parents]
    context = {"store_id": matrix.store_id, "currency": matrix.currency, "timezone": PACIFIC.key,
               "parent_asin": parent_asin, "category": category, "parents": options}
    children = [(parent, child) for parent in matrix.parents
                if parent_asin in ("ALL", parent.parent_asin) and (category == "ALL" or category_code(parent.category) == category)
                for child in parent.children]
    return ("ready" if children else "scope_empty"), matrix, children, context


def scoped_report(store_id, parent_asin, category):
    status, matrix, children, context = daily_scope(store_id, parent_asin, category)
    if status != "ready":
        return status, matrix, children, context, None
    status, report = load_evidence(matrix)
    return status, matrix, children, context, report


@router.get("/api/v1/daily/snapshot")
def daily_snapshot(store_id: str | None = None, parent_asin: str = "ALL", category: SearchCategory = "ALL",
                   compare_base: Literal["t2", "avg7"] = "t2", metric_mode: MODE = "orders", paired: bool = False):
    status, matrix, scoped, context, report = scoped_report(store_id, parent_asin, category)
    if "store_id" in context:
        context["compare_base"] = compare_base
    if report is None:
        return matrix_response(status, **context)
    children = [child.child_asin for _, child in scoped]
    expected_day = previous_business_day()
    day = latest_observed(report, min(expected_day, report.available_end_date))
    if day is None:
        return matrix_response("awaiting_daily_evidence", **context)
    length = 1 if compare_base == "t2" else 7
    if day.toordinal() <= length:
        raise ValueError("日报日期无法构成完整的对比区间")
    first = day - timedelta(days=length)
    dates = [first + timedelta(days=offset) for offset in range(length)]
    current = totals(report, day, children)
    baselines = [totals(report, baseline, children) for baseline in dates]
    data = snapshot_metrics(current, baselines, metric_mode, paired=paired)
    if paired and getattr(matrix, "lingxing_sid", None):
        import parent_sales
        ids = {p.parent_asin for p, _ in scoped}
        basis = parent_sales.sales_by_parent(matrix, ids, first, day)
        parent_fields = {"sales": "total_sales", "orders": "total_orders", "units": "total_units"}
        def sales_parts(d, parts):
            values = parent_sales.day_totals(basis, d) if basis else {}
            return {**parts, **{k: values.get(k) for k in parent_fields.values()}}
        actual = snapshot_metrics(sales_parts(day, current), [sales_parts(d, part) for d, part in zip(dates, baselines)], paired=True)
        data = [full if row["metric"] in parent_fields else row for row, full in zip(data, actual)]
    exported = daily_csv(report, day, scoped, context)
    return matrix_response(
        "ready", **context, report_date=str(day), expected_date=str(expected_day), lag_days=(expected_day-day).days,
        baseline_start_date=str(first), baseline_end_date=str(dates[-1]), baseline_days=length,
        provisional=expected_day - timedelta(days=2) <= day and current["spend"] is not None,
        brand_allocation_pending=day in report.brand_pending_days,
        child_count=len(children), metric_mode=metric_mode, metrics=data,
        export_revision=sha256(exported).hexdigest() if exported is not None else None,
    )


@router.get("/api/v1/daily/export")
def export_daily(store_id: str | None = None, parent_asin: str = "ALL", category: SearchCategory = "ALL",
                 report_date: str | None = None, revision: Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")] = None):
    status, _, scoped, context, report = scoped_report(store_id, parent_asin, category)
    if report is None:
        unavailable = status in {"pending_configuration", "data_unavailable", "evidence_scope_mismatch"}
        return matrix_response(status, status_code=503 if unavailable else 404, **context)
    cutoff = min(previous_business_day(), report.available_end_date)
    day = latest_observed(report, cutoff) if report_date is None else parse_day(report_date, "导出业务日")
    if day is not None and day > cutoff:
        return matrix_response("date_unavailable", status_code=404, **context)
    exported = daily_csv(report, day, scoped, context) if day is not None else None
    digest = sha256(exported).hexdigest() if exported is not None else None
    if revision is not None and revision != digest:
        return matrix_response("export_changed", status_code=409, **context)
    if exported is None:
        return matrix_response("awaiting_daily_evidence", status_code=404, **context)
    parts = [context["store_id"], str(day), *(context[key] for key in ("category", "parent_asin") if context[key] != "ALL")]
    filename = "operations-" + "-".join(parts) + ".csv"
    return Response(exported, media_type="text/csv", headers={
        "Cache-Control":"no-store", "Content-Disposition":f'attachment; filename="{filename}"', "ETag":f'"{digest}"',
    })
