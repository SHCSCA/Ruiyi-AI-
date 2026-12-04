"""Read the latest provisional Pacific-day observations from the private cache."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import os

from fastapi import APIRouter

from asin_matrix import category_code
from asin_matrix_routes import matrix_response, scoped_matrix
from core import total_if_complete
from lingxing_today_cache import COMPLETE, REDIS_ENV, TTL_SECONDS, TodayCacheUnavailable, read_observation, redis_client
from lingxing_today_probe import PACIFIC
from operating_report_store import PublishedMatrix
from overview_routes import SearchCategory

router = APIRouter()
SALES = ("total_sales", "total_orders", "total_units")
SP = ("spend", "ad_sales", "ad_orders", "ad_units", "clicks")
MONEY = {"total_sales", "spend", "ad_sales"}


def totals(rows, fields):
    def amount(row, field):
        value = row.get(field)
        return Decimal(value) if value is not None and field in MONEY else value

    result = {field:total_if_complete(amount(row,field) for row in rows) for field in fields}
    return {field:format(value,".4f") if value is not None and field in MONEY else value
            for field,value in result.items()}


def observation_view(snapshot, children, now):
    collected = datetime.fromisoformat(snapshot["collected_to"]).astimezone(PACIFIC)
    sources = snapshot["sources"]
    sales = [sources["sales"][child] for child in children]
    hours = [{row["hour"]:row for row in item.get("records",[]) if row["hour"] <= collected.hour}
             for item in sales]
    day_totals = totals([item.get("provider_total") or {} for item in sales],SALES)
    sp = sources["sp"]
    ad_hours = defaultdict(list)
    observed_ads = sp is not None and sp["status"] in COMPLETE
    if observed_ads:
        for row in sp["records"]:
            if row["child_asin"] in children and row["hour"] <= collected.hour:
                ad_hours[row["hour"]].append(row)
    observed_hours = set().union(*hours,ad_hours)
    rows = [{"hour":hour,"sales":totals([child.get(hour,{}) for child in hours],SALES),
             "sp":totals(ad_hours.get(hour,[]),SP)} for hour in sorted(observed_hours)]
    ready = sum(item["status"] in COMPLETE for item in sales)
    return {
        "collected_at":collected.isoformat(),
        "expires_in_seconds":max(0,int(TTL_SECONDS-(now.timestamp()-collected.timestamp()))),
        "sales":day_totals, "ready_children":ready, "child_count":len(children),
        "sp":{"status":"observed" if observed_ads else "unavailable" if sp else "not_configured",
              "campaigns":len(snapshot["campaign_profiles"]),
              "has_scope_rows":bool(ad_hours),
              "totals":totals([row for hour in ad_hours.values() for row in hour],SP)},
        "is_partial_ad_scope":True,
        "hours":rows,
    }


@router.get("/api/v1/overview/today")
def overview_today(store_id: str | None = None, category: SearchCategory = "ALL"):
    status, matrix = scoped_matrix(store_id,None,None)
    if status != "ready":
        return matrix_response(status)
    now = datetime.now(PACIFIC)
    context = {"store_id":matrix.store_id,"currency":matrix.currency,"category":category,"timezone":PACIFIC.key,
               "report_date":str(now.date()),"is_realtime":True,"provisional":True}
    if not isinstance(matrix, PublishedMatrix) or not os.environ.get(REDIS_ENV):
        return matrix_response("awaiting_realtime",**context)
    children = {child.child_asin for parent in matrix.parents for child in parent.children
                if category == "ALL" or category_code(parent.category) == category}
    if not children:
        return matrix_response("scope_empty",**context)
    try:
        with redis_client(os.environ) as cache:
            snapshot = read_observation(cache,matrix,now)
        if snapshot is None:
            return matrix_response("refreshing",**context)
        current = observation_view(snapshot,children,now)
    except (TodayCacheUnavailable, ValueError, ImportError, KeyError, TypeError, ArithmeticError):
        return matrix_response("awaiting_realtime",**context)
    return matrix_response("ready",**context,**current)
