"""Query scoped summary cards and daily comparisons without calling providers."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
import json
import os
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import Response

from asin_matrix import Matrix, category_code, ratio, settlement_display_enabled
from asin_matrix_routes import available_window, matrix_response, scoped_matrix
from asin_profiles import load_profiles, profile_path
from assemble_reconciliation import PACIFIC
from business_rules import current_rules
from core import total_if_complete
from operating_report_store import PublishedMatrix
from overview_evidence import DATA_ENV, OverviewEvidence
from overview_routes import SearchCategory
from pilot_scope import DATE_PRESET, MODE, preset_dates
import parent_sales
from reconcile_30d import parse_day

MAX_BYTES = 16 * 1024 * 1024
METRICS = ("volume", "sales", "spend", "ad_sales", "acos", "roas", "reserve", "profit", "tacos")
ADDITIVE = ("volume", "units", "sales", "spend", "ad_sales", "reserve", "profit")
RATIOS = {"acos", "tacos"}
METRIC_INPUTS = {**{key: (key,) for key in ADDITIVE}, "acos": ("spend", "ad_sales"),
                 "roas": ("spend", "ad_sales"), "tacos": ("spend", "pilot_sales")}
CATEGORIES = ("shower", "faucet", "tub")
router = APIRouter()


@dataclass(frozen=True)
class SelectedWindow:
    context: dict
    matrix: Matrix
    report: OverviewEvidence
    dates: list[date]
    today: date


def query_period(matrix, preset, start, end, today):
    if preset == "custom" or (preset is None and (start is not None or end is not None)):
        first, last = parse_day(start, "总览开始日期"), parse_day(end, "总览结束日期")
    elif start is not None or end is not None:
        raise ValueError("自定义日期须使用 custom")
    elif preset is None:
        first, last = (matrix.published_overview.available_window if isinstance(matrix, PublishedMatrix)
                       else (matrix.sales_start_date,matrix.sales_end_date))
    else:
        first, last = preset_dates(preset, today)
    days = (last - first).days + 1
    limit = 365 if start is not None else 366
    if not 1 <= days <= limit or first.toordinal() <= days or last > today:
        raise ValueError(f"日期须顺序正确，最多 {limit} 天，且不晚于当前美西业务日")
    return first, last


def load_file_evidence():
    path = os.environ.get(DATA_ENV)
    if not path:
        return "awaiting_evidence", None
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("总览文件超出限制")
        report = OverviewEvidence.model_validate_json(raw)
    except FileNotFoundError:
        return "awaiting_evidence", None
    except (OSError, ValueError):
        return "data_unavailable", None
    return "ready", report


def load_evidence(matrix):
    if isinstance(matrix, PublishedMatrix):
        report = matrix.published_overview
    else:
        status, report = load_file_evidence()
        if report is None:
            return status, None
    scope = {child.child_asin: parent.parent_asin for parent in matrix.parents for child in parent.children}
    limit = report.available_end_date if isinstance(matrix, PublishedMatrix) else matrix.sales_end_date
    if (report.store_id != matrix.store_id or report.parent_by_child != scope
            or (report.sales_start_date, report.sales_end_date) != (matrix.sales_start_date, matrix.sales_end_date)
            or any(day > limit or rows.keys() - scope.keys() for day, rows in report.facts.items())):
        return "evidence_scope_mismatch", None
    return "ready", report


def reserve_rates(matrix, category):
    rules = current_rules(matrix.store_id, matrix.category_return_rates).values.category_return_rates.model_dump()
    saved = load_profiles(profile_path(), matrix.store_id)
    result = {}
    for parent in matrix.parents:
        code = category_code(parent.category)
        if category != "ALL" and code != category:
            continue
        for child in parent.children:
            profile = saved.get(child.child_asin)
            override = profile.return_reserve_rate if profile else None
            result[child.child_asin] = override if override is not None else rules.get(code)
    return result


def day_facts(report, day, rates, mode):
    return row_facts(report.facts.get(day, {}), rates, mode)


def row_facts(rows, rates, mode):
    if not rows or not rates:
        return dict.fromkeys((*ADDITIVE, "pilot_sales", "profit_income"))
    fields = {"volume": "total_orders" if mode == "orders" else "total_units", "sales": "total_sales",
              "units": "total_units",
              "spend": "spend", "ad_sales": "ad_sales", "profit": "gross_profit", "profit_income": "gross_profit_income"}
    amounts, reserves = [], []
    for child, rate in rates.items():
        row = rows.get(child)
        values = {key: getattr(row, field) if row else None for key, field in fields.items()}
        amounts.append({key: Decimal(amount) if amount is not None else None for key, amount in values.items()})
        sales = values["sales"]
        reserves.append(None if sales is None or rate is None else
                        (Decimal(sales) * rate / 100).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP))
    result = {key: total_if_complete(item[key] for item in amounts) for key in fields}
    result["reserve"] = total_if_complete(reserves)
    result["pilot_sales"] = result["sales"]
    return result


@lru_cache(maxsize=8192)
def archived_day(version, day, rate_items, mode):
    from annual_workbench import closed_facts
    return row_facts(closed_facts(version)[day], dict(rate_items), mode)


def metric_days(window, dates, rates, mode):
    from annual_workbench import closed_facts, source
    version = source(window.matrix.store_id, getattr(window.matrix, "lingxing_sid", None))
    verified = closed_facts(version) if version else {}
    items = tuple(sorted(rates.items()))
    # Callers overlay full-Listing sales on these rows. Keep cached pilot totals immutable.
    return [archived_day(version, day, items, mode).copy()
            if day in verified and window.report.facts.get(day) is verified[day]
            else day_facts(window.report, day, rates, mode) for day in dates]


def metric_set(amounts):
    def weighted(denominator):
        return ratio(amounts["spend"], amounts[denominator]) if amounts["spend"] is not None else None

    ad_sales = amounts["ad_sales"]
    roas = ratio(ad_sales, amounts["spend"], percentage=False) if ad_sales is not None else None
    return {key: (None if amounts[key] is None else int(amounts[key]) if key in ("volume", "units") else format(amounts[key], ".4f"))
            for key in ADDITIVE} | {"acos": weighted("ad_sales"), "roas": roas, "tacos": weighted("pilot_sales")}


def selected_window(store_id, preset, start, end, category, mode):
    status, matrix = scoped_matrix(store_id, None, None)
    if status != "ready":
        return None, matrix_response(status, **available_window(matrix))
    today = datetime.now(PACIFIC).date()
    first, requested_end = query_period(matrix, preset, start, end, today)
    pending_today = requested_end == today
    last = requested_end - timedelta(days=pending_today and first < today)
    count = (last - first).days + 1
    context = {
        "store_id": matrix.store_id, "currency": matrix.currency, "timezone": PACIFIC.key,
        "start_date": str(first), "end_date": str(last), "category": category, "metric_mode": mode,
        "previous_start_date": str(first - timedelta(days=count)), "previous_end_date": str(first - timedelta(days=1)),
        "is_realtime": False, "realtime_pending": pending_today, "requested_end_date": str(requested_end),
        "last_sync_pst": None, **available_window(matrix),
    }
    if pending_today:
        from annual_workbench import intraday
        parents = {p.parent_asin for p in matrix.parents if category == "ALL" or category_code(p.category) == category}
        observation = intraday(matrix, parents, today)
        context["today_observation"] = observation
        if first == today:
            if observation:
                values = observation["sales"]
                keys = {"orders": "total_orders", "units": "total_units", "sales": "total_sales"}
                cards = [{"metric": k, "value": values[f], "observed_days": int(values[f] is not None)} for k,f in keys.items()]
                return None, matrix_response("intraday_provisional", **context, window_days=1, cards=cards,
                    labels=[str(today)], series={k: {"current": [values[f]], "previous": [None]} for k,f in keys.items()})
            return None, matrix_response("awaiting_realtime", **context)
    status, report = load_evidence(matrix)
    if report is None:
        return None, matrix_response(status, **context)
    if report.last_sync:
        context["last_sync_pst"] = report.last_sync.astimezone(PACIFIC).isoformat()
    context.update(settlement_status=report.settlement_status,
                   settlement_available=settlement_display_enabled() and report.settlement_status is not None, window_days=count,
                   brand_allocation_pending_days=sum(first <= day <= last for day in report.brand_pending_days))
    dates = [first + timedelta(days=offset) for offset in range(count)]
    return SelectedWindow(context, matrix, report, dates, today), None


def provisional_days(dates, records, today):
    return [str(day) for day, record in zip(dates, records)
            if today - timedelta(days=3) <= day < today and record["spend"] is not None]


_response_lock = Lock()


def cached_overview(window, endpoint, rates, paired, build):
    """Reuse only verified annual reads for one published warehouse revision."""
    from annual_workbench import source, metadata
    matrix = window.matrix
    version = source(matrix.store_id, getattr(matrix, "lingxing_sid", None))
    if not version or not isinstance(matrix, PublishedMatrix):
        return build()
    scope = metadata(version)["scope"]
    if not (scope["range_start"] <= str(window.dates[-1]) <= scope["closed_through"]):
        return build()
    # The containing matrix changes when a publication, rolling day, FBA cut or annual file
    # changes. Context includes today's separate sales observation and settlement visibility.
    key = (endpoint, version, window.today, paired, tuple(sorted(rates.items())),
           tuple((p.parent_asin, p.category) for p in matrix.parents), json.dumps(window.context, sort_keys=True))
    cached = matrix._overview_responses
    with _response_lock:
        if key in cached:
            cached.move_to_end(key)
            return Response(cached[key], media_type="application/json", headers={"Cache-Control":"no-store"})
    result = build()
    with _response_lock:
        cached[key] = result.body
        if len(cached) > 16:
            cached.popitem(last=False)
    return result


def calculated(query, store_id, preset, start, end, category, mode, *, paired=False):
    window, pending = selected_window(store_id, preset, start, end, category, mode)
    if pending is not None:
        return pending
    rates = reserve_rates(window.matrix, category)
    def build():
        return calculate_window(query, window, rates, category, mode, paired)
    return cached_overview(window, "summary", rates, paired, build) if query is summary else build()


def calculate_window(query, window, rates, category, mode, paired):
    dates = window.dates
    prior = [day - timedelta(days=len(dates)) for day in dates]
    current = metric_days(window, dates, rates, mode)
    previous = metric_days(window, prior, rates, mode)
    context = {**window.context, "child_count": len(rates), "provisional_dates": provisional_days(dates, current, window.today)}
    if paired:
        parents = [p.parent_asin for p in window.matrix.parents if category == "ALL" or category_code(p.category) == category]
        basis = parent_sales.sales_by_parent(window.matrix, parents, prior[0], dates[-1])
        context["paired"] = True
        context["sales_scope"] = "published_pilot"
        if getattr(window.matrix, "lingxing_sid", None):
            context["sales_scope"] = "lingxing_parents"
            context["listing_as_of"] = basis["listing_as_of"] if basis else None
            context["parent_count"] = len(parents)
            context["parent_comparison"] = parent_sales.compare_parents(basis, window.matrix, window.report, dates)
            trial = period_metrics(current)
            context["pilot_sales_totals"] = {key: trial[key] for key in ("sales", "volume", "units")}
            for day, record in zip(dates + prior, current + previous):
                day_sales = parent_sales.day_totals(basis, day) if basis else {}
                record.update(sales=day_sales.get("total_sales"), volume=day_sales.get("total_orders"),
                              units=day_sales.get("total_units"))
    return query(context, dates, prior, current, previous)


def period_metrics(days):
    return metric_set({key: total_if_complete(record[key] for record in days) for key in (*ADDITIVE, "pilot_sales")})


def observed_metric(days, key):
    inputs = METRIC_INPUTS[key]
    covered = [row for row in days if all(row[field] is not None for field in inputs)]
    return (period_metrics(covered)[key], len(covered)) if covered else (None, 0)


def change(current, previous, key):
    if current is None or previous is None:
        return None, None
    difference = Decimal(current) - Decimal(previous)
    percent = ratio(difference, abs(Decimal(previous)))
    points = format(difference, ".2f") if key in RATIOS else None
    return percent, points


def summary(context, dates, prior, current, previous):
    active, comparison = period_metrics(current), period_metrics(previous)
    daily, prior_daily = [metric_set(day) for day in current], [metric_set(day) for day in previous]
    cards = []
    keys = ("volume", "units", *METRICS[1:]) if context.get("paired") else METRICS
    for key in keys:
        percent, points = change(active[key], comparison[key], key)
        observed_value, observed_days = observed_metric(current, key)
        cards.append({"metric": key, "value": active[key], "previous": comparison[key], "change_pct": percent,
                      "change_points": points, "observed_value": observed_value, "observed_days": observed_days,
                      "covered_days": sum(day[key] is not None for day in daily),
                      "previous_covered_days": sum(day[key] is not None for day in prior_daily)})
    if context.get("paired"):
        provisional = context["provisional_dates"]
        labels = list(map(str, dates))
        for card in cards:
            if card["metric"] == "volume":
                card["metric"] = "orders"
        context.update(labels=labels, previous_labels=list(map(str, prior)), has_provisional_tail=bool(provisional),
                       provisional_start_index=labels.index(provisional[0]) if provisional else None,
                       series={("orders" if key == "volume" else key): {"current": [day[key] for day in daily],
                                     "previous": [day[key] for day in prior_daily]} for key in keys})
    return matrix_response("ready", **context, cards=cards)


@router.get("/api/v1/overview/summary-cards")
def summary_cards(store_id: str | None = None, date_preset: DATE_PRESET | None = None,
                  start_date: str | None = None, end_date: str | None = None,
                  category: SearchCategory = "ALL", metric_mode: MODE = "orders", paired: bool = False):
    return calculated(summary, store_id, date_preset, start_date, end_date, category,
                      "orders" if paired else metric_mode, paired=paired)


@router.get("/api/v1/overview/trend")
def trend(store_id: str | None = None, date_preset: DATE_PRESET | None = None,
          start_date: str | None = None, end_date: str | None = None, category: SearchCategory = "ALL",
          metric_mode: MODE = "orders", compare_mode: Literal["metric", "time"] = "metric", metrics: str = "sales,spend,acos", paired: bool = False):
    names = list(dict.fromkeys(name.strip() for name in metrics.split(",")))
    if not names or any(name not in METRICS for name in names) or (compare_mode == "metric" and len(names) > 4):
        raise ValueError("请选择有效的趋势指标，指标对比最多四项")
    keys = names[:1] if compare_mode == "time" else names

    def series(context, dates, prior, current, previous):
        daily, comparison = [metric_set(day) for day in current], [metric_set(day) for day in previous]
        labels = list(map(str, dates))
        provisional = context["provisional_dates"]
        return matrix_response("ready", **context, granularity="day", labels=labels, previous_labels=list(map(str, prior)),
                               compare_mode=compare_mode, has_provisional_tail=bool(provisional),
                               provisional_start_index=labels.index(provisional[0]) if provisional else None,
                               series={key: {"current": [day[key] for day in daily],
                                             "previous": [day[key] for day in comparison]} for key in keys})

    return calculated(series, store_id, date_preset, start_date, end_date, category, metric_mode, paired=paired)


def category_period(window, rates, basis=None):
    records = metric_days(window, window.dates, rates, "orders")
    if basis is not None:
        for day, record in zip(window.dates, records):
            record["sales"] = parent_sales.day_totals(basis, day)["total_sales"]
    metrics = period_metrics(records)
    days = {"sales": sum(day["sales"] is not None for day in records),
            "spend": sum(day["spend"] is not None for day in records),
            "profit": sum(day["profit"] is not None for day in records)}
    observed = {key: observed_metric(records, key) for key in ("sales", "spend", "tacos")}
    income = total_if_complete(day["profit_income"] for day in records) if metrics["profit"] is not None else None
    margin = ratio(Decimal(metrics["profit"]), income, positive_only=False) if income is not None else None
    return {"child_count": len(rates), "sales": metrics["sales"], "spend": metrics["spend"], "tacos": metrics["tacos"],
            "reserve": metrics["reserve"], "settlement_gross_profit": metrics["profit"], "settlement_margin_pct": margin,
            "observed": {key: value for key, (value, _) in observed.items()},
            "observed_days": {key: count for key, (_, count) in observed.items()},
            "covered_days": days, "provisional_dates": provisional_days(window.dates, records, window.today)}


@router.get("/api/v1/overview/category-contribution")
def category_contribution(store_id: str | None = None, date_preset: DATE_PRESET | None = None,
                          start_date: str | None = None, end_date: str | None = None, paired: bool = False):
    window, pending = selected_window(store_id, date_preset, start_date, end_date, "ALL", "orders")
    if pending is not None:
        return pending
    rates = reserve_rates(window.matrix, "ALL")
    return cached_overview(window, "categories", rates, paired, lambda: category_rows(window, rates, paired))


def category_rows(window, rates, paired):
    groups = {category: {} for category in (*CATEGORIES, "unclassified")}
    for parent in window.matrix.parents:
        code = category_code(parent.category)
        groups[code if code in CATEGORIES else "unclassified"].update(
            {child.child_asin: rates[child.child_asin] for child in parent.children})
    parents = {p.parent_asin: category_code(p.category) for p in window.matrix.parents}
    basis = parent_sales.sales_by_parent(window.matrix, parents, window.dates[0], window.dates[-1]) if paired else None
    windows = {}
    for key, value in groups.items():
        subset = None
        if paired and getattr(window.matrix, "lingxing_sid", None):
            ids = [asin for asin, code in parents.items() if (code if code in CATEGORIES else "unclassified") == key]
            subset = {"parents": dict.fromkeys(ids), "days": {
                day: {asin: rows[asin] for asin in ids if asin in rows} for day, rows in (basis or {}).get("days", {}).items()}}
        windows[key] = category_period(window, value, subset)
    total_sales = total_if_complete(Decimal(row["sales"]) if row["sales"] is not None else None
                                   for row in windows.values() if row["child_count"])
    for code, row in windows.items():
        row.update(category=code, sales_share_pct=ratio(Decimal(row["sales"]), total_sales) if row["sales"] is not None else None)
    unclassified = windows["unclassified"]
    return matrix_response("ready", **window.context, total_sales=None if total_sales is None else format(total_sales, ".4f"),
                           child_count=len(rates), unclassified=unclassified if unclassified["child_count"] else None,
                           categories=[windows[key] for key in CATEGORIES])
