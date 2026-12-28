"""Read campaign intervals and date-matched budget observations for the pilot."""
import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse

from asin_matrix import ratio
from asin_matrix_routes import load_matrix, matrix_response
from assemble_reconciliation import PACIFIC
from campaign_evidence import DATA_ENV, CampaignEvidence
from daily_snapshot import closed_business_day, previous_business_day
from pilot_scope import MODE
from reconcile_30d import parse_day
from warehouse import DSN_ENV, WarehouseUnavailable, campaign_workbench, connect
from promoted_products import group_days, sku_directory
from product_campaigns import product_tree

MAX_BYTES = 16 * 1024 * 1024
PAGE = Path(__file__).resolve().parent / "static" / "campaigns.html"
router = APIRouter()


@router.get("/campaigns")
def page():
    return FileResponse(PAGE)


def published_campaigns(store_id):
    try:
        report = campaign_workbench(os.environ,evidence=True)
    except WarehouseUnavailable:
        return "data_unavailable", None
    if report is not None:
        if store_id is not None and store_id.strip().upper() != report.store_id.upper():
            return "store_unavailable", None
        return "ready", report
    file = os.environ.get(DATA_ENV)
    if not file:
        return "pending_configuration", None
    try:
        with Path(file).open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("活动证据超出大小限制")
        report = CampaignEvidence.model_validate_json(raw)
    except FileNotFoundError:
        return "awaiting_data", None
    except (OSError, ValueError):
        return "data_unavailable", None
    if store_id is not None and store_id.strip().upper() != report.store_id:
        return "store_unavailable", None
    return "ready", report


def budget_view(campaign, yesterday):
    settings = campaign.snapshot
    data = settings.model_dump(mode="json") if settings else None
    observation = campaign.budget_days.get(yesterday)
    daily = campaign.days.get(yesterday)
    if campaign.ad_type == "SBV":
        spend, basis = campaign.brand_spend_days.get(yesterday), "whole_brand_campaign"
    else:
        spend = daily.spend if daily else None
        basis = "whole_brand_campaign" if campaign.ad_type == "SB" else f"{campaign.ad_type.lower()}_campaign"
    budget = observation.amount if observation else None
    utilization = ratio(Decimal(spend), Decimal(budget)) if spend is not None and budget is not None else None
    return {"settings": data, "yesterday_spend": spend, "yesterday_budget": budget,
            "yesterday_budget_observed_at": observation.observed_at.isoformat() if observation else None,
            "yesterday_budget_utilization_pct": utilization, "budget_spend_basis": basis}


def campaign_view(campaign, first, last, yesterday):
    entries = {day: row for day, row in campaign.days.items() if first <= day <= last}
    days = (last - first).days + 1
    sums, observed, coverage = {}, {}, {}
    for name in ("spend", "ad_sales", "ad_orders", "ad_units"):
        values = [Decimal(value) for row in entries.values() if (value := getattr(row, name)) is not None]
        aggregate = sum(values, Decimal(0))
        observed[name] = (int(aggregate) if name in ("ad_orders", "ad_units") else format(aggregate, ".4f")) if values else None
        coverage[name] = len(values)
        sums[name] = observed[name] if len(values) == days else None
    spend, sales = (Decimal(sums[key]) if sums[key] is not None else None for key in ("spend", "ad_sales"))
    acos = ratio(spend, sales) if spend is not None else None
    roas = ratio(sales, spend, percentage=False) if sales is not None else None
    return {"ad_type": campaign.ad_type, "profile_id": str(campaign.profile_id), "campaign_id": str(campaign.campaign_id),
            **budget_view(campaign, yesterday), **sums, "acos_pct": acos, "roas": roas, "observed": observed,
            "covered_days": coverage,
            "provisional": any(yesterday - timedelta(days=2) <= day <= yesterday for day in entries)}


@router.get("/api/v1/ads/campaigns")
def campaigns(store_id: str | None = None, start_date: str | None = None, end_date: str | None = None,
              ad_type: Literal["ALL", "SP", "SB", "SBV"] = "ALL", search: Annotated[str, Query(max_length=100)] = "",
              page: Annotated[int, Query(ge=1)] = 1, page_size: Annotated[int, Query(ge=1, le=100)] = 25,
              metric_mode: MODE = "orders", reference_date: str | None = None, state: str = "ALL",
              portfolio: str = "", targeting: str = ""):
    if (start_date is None) != (end_date is None):
        raise ValueError("开始和结束日期需同时提供")
    window = (parse_day(start_date, "活动开始日期"), parse_day(end_date, "活动结束日期")) if start_date is not None else None
    if window and window[0] > window[1]:
        raise ValueError("开始日期须早于或等于结束日期")
    status, report = published_campaigns(store_id)
    if report is None:
        return matrix_response(status, items=[])
    availability = {"store_id": report.store_id, "currency": report.currency, "timezone": PACIFIC.key,
                    "available_start_date": str(report.start_date), "available_end_date": str(report.end_date)}
    first, last = window or (report.start_date, report.end_date)
    yesterday = previous_business_day() if reference_date is None else closed_business_day(reference_date)
    if not report.start_date <= first <= last <= min(report.end_date, yesterday):
        return matrix_response("range_unavailable", items=[], **availability)
    term = search.strip().casefold()
    rows = []
    portfolios, targetings = set(), set()
    record_days = 0
    display_types = {"SP", "SBV"} if ad_type == "ALL" else {ad_type}
    for campaign in report.campaigns:
        if campaign.ad_type not in display_types:
            continue
        name = campaign.snapshot.name if campaign.snapshot else None
        settings = campaign.snapshot
        if settings and settings.portfolio_id:
            portfolios.add(settings.portfolio_id)
        if settings and settings.targeting_type:
            targetings.add(settings.targeting_type)
        if state != "ALL" and state != ((settings.state if settings else None) or "UNKNOWN").upper():
            continue
        if (portfolio and (not settings or settings.portfolio_id != portfolio)) or (targeting and (not settings or settings.targeting_type != targeting)):
            continue
        if term and term not in str(campaign.campaign_id) and term not in (name or "").casefold():
            continue
        rows.append(campaign_view(campaign, first, last, yesterday))
        record_days += sum(first <= day <= last for day in campaign.days)
    rows.sort(key=lambda row: (row["spend"] is None, row["observed"]["spend"] is None,
                              -Decimal(row["observed"]["spend"] or 0), row["ad_type"], row["profile_id"], row["campaign_id"]))
    start = (page - 1) * page_size
    return matrix_response("ready", **availability, start_date=str(first), end_date=str(last), yesterday=str(yesterday),
                           days=(last-first).days + 1, ad_type=ad_type, metric_mode=metric_mode,
                           page=page, page_size=page_size, total=len(rows),
                           source_covered_days={kind: sum(first <= day <= last for day in set(dates))
                                                for kind, dates in report.source_days.items()},
                           unclassified_creative_rows=sum(count for day, count in report.creative_gaps.items() if first <= day <= last),
                           end_date_unclassified_creative_rows=report.creative_gaps.get(last, 0),
                           items=rows[start:start+page_size], observed_campaign_days=record_days,
                           portfolios=sorted(portfolios), targetings=sorted(targetings))


@router.get("/api/v1/ads/product-campaigns")
def product_campaigns(store_id: str, start_date: date, end_date: date, category: str = "ALL",
                      parent_asin: str | None = None, child_asin: str | None = None,
                      product: Annotated[str, Query(max_length=100)] = "",
                      ad_type: Literal["ALL","SP","SD","SB","SBV"] = "ALL", state: str = "ALL",
                      search: Annotated[str, Query(max_length=100)] = "", portfolio: str = "", targeting: str = ""):
    status, report = published_campaigns(store_id)
    if report is None:
        return matrix_response(status, items=[])
    window = {"available_start_date":str(report.start_date), "available_end_date":str(report.end_date)}
    if not report.start_date <= start_date <= end_date <= report.end_date:
        return matrix_response("range_unavailable", items=[], **window)
    status, matrix = load_matrix()
    if matrix is None or matrix.store_id != report.store_id or not os.environ.get(DSN_ENV):
        return matrix_response(status if matrix is None else "awaiting_data", items=[], **window)
    with connect(os.environ[DSN_ENV]) as db:
        groups = group_days(db, matrix.store_id, start_date, end_date)
        facts = db.execute("""SELECT report_date,ad_type,campaign_id,ad_group_id,child_asin,parent_asin,
                spend,ad_sales,ad_orders,ad_units FROM public.dwd_ads_daily
                WHERE store_id=%s AND report_date BETWEEN %s AND %s""", (matrix.store_id,start_date,end_date)).fetchall()
    tree = product_tree(facts, groups, matrix, report, sku_directory(matrix,os.environ), parent_asin=parent_asin,
                        child_asin=child_asin, category=category, product=product, ad_type=ad_type,
                        status=state, search=search, portfolio=portfolio, targeting=targeting,end=end_date)
    return matrix_response("ready", **window, **tree, start_date=str(start_date), end_date=str(end_date),
                           evidence_days=len(groups), days=(end_date-start_date).days+1)
