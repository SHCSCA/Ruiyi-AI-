"""Read published evidence for the private ASIN matrix and child detail."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import os
from pathlib import Path
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Path as PathParam, Query
from fastapi.responses import FileResponse, JSONResponse

from asin_matrix import Matrix
from assemble_reconciliation import PACIFIC
from reconcile_30d import parse_day
from search_terms_routes import fresh_evidence
from xiyou_rank_history import RANK_DB_ENV, reports

ENV_FILE = "RUIYI_ASIN_MATRIX_FILE"
MAX_BYTES = 1024 * 1024
PAGE = Path(__file__).resolve().parent / "static" / "asin-matrix.html"
router = APIRouter()


def matrix_response(status, **values):
    return JSONResponse({"status": status, **values}, headers={"Cache-Control": "no-store"})


@router.get("/asin-matrix")
def page():
    return FileResponse(PAGE)


def scoped_matrix(store_id, start_date, end_date):
    if (start_date is None) != (end_date is None):
        raise ValueError("开始和结束日期需同时提供")
    requested = None if start_date is None else (parse_day(start_date, "开始日期"), parse_day(end_date, "结束日期"))
    if requested and requested[0] > requested[1]:
        raise ValueError("开始日期须早于或等于结束日期")
    path = os.environ.get(ENV_FILE)
    if not path:
        return "pending_configuration", None
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("矩阵摘要超出限制")
        matrix = Matrix.model_validate_json(raw)
    except FileNotFoundError:
        return "awaiting_data", None
    except (OSError, ValueError):
        return "data_unavailable", None
    if store_id is not None and store_id.strip().upper() != matrix.store_id.upper():
        return "store_unavailable", None
    window = matrix.sales_start_date, matrix.sales_end_date
    if requested is not None and requested != window:
        return "range_unavailable", matrix
    return "ready", matrix


def available_window(matrix):
    return {"sales_start_date": str(matrix.sales_start_date), "sales_end_date": str(matrix.sales_end_date)} if matrix else {}


@router.get("/api/v1/ads/parent-matrix")
def parent_matrix(store_id: str | None = None, start_date: str | None = None, end_date: str | None = None,
                  category: str | None = Query(default=None, max_length=80), search: str = Query(default="", max_length=80),
                  sort_by: Literal["dos_asc", "profit_desc", "spend_desc", "acos_desc"] = "dos_asc"):
    status, matrix = scoped_matrix(store_id, start_date, end_date)
    if status != "ready":
        return matrix_response(status, parents=[], **available_window(matrix))
    window = matrix.sales_start_date, matrix.sales_end_date
    term = search.strip().upper()
    parents = [row for row in matrix.parents if (not category or row.category == category) and (
        not term or term in row.parent_asin or any(term in child.child_asin for child in row.children))]
    def sort_key(row):
        ads = row.advertising
        attributed_sales = Decimal(ads.ad_sales) if ads else 0
        acos = Decimal(ads.spend) / attributed_sales if attributed_sales > 0 else None
        value = {"dos_asc": row.dos_days, "profit_desc": row.settlement_gross_profit,
                 "spend_desc": ads.spend if ads else None, "acos_desc": acos}[sort_by]
        factor = 1 if sort_by == "dos_asc" else -1
        return value is None, factor * Decimal(value or 0), row.parent_asin

    parents.sort(key=sort_key)
    data = matrix.model_copy(update={"parents": parents}).model_dump(mode="json", exclude={
        "purpose": True, "parents": {"__all__": {"children": {"__all__": {"rank_keywords", "settlement_breakdown"}}}}
    })
    today = datetime.now(PACIFIC).date()
    days = (today - timedelta(days=offset) for offset in (3, 2, 1))
    provisional = [str(day) for day in days if window[0] <= day <= window[1]] if matrix.advertising_basis else []
    return matrix_response("ready", **data, advertising_provisional_dates=provisional)


def cached_aba(entry, end_date):
    if not entry or not entry["returned"] or not entry["aba_week_start"] or not entry["aba_week_end"]:
        return None
    try:
        if not date.fromisoformat(entry["aba_week_start"]) <= date.fromisoformat(entry["aba_week_end"]) <= end_date:
            return None
    except ValueError:
        return None
    return {key: entry[key] for key in ("aba_rank", "aba_week_start", "aba_week_end", "weekly_search_volume")}


def top_ranks(store_id, asin, words, end_date):
    if not words:
        return {"status": "keywords_pending", "items": []}
    location = os.environ.get(RANK_DB_ENV)
    path = Path(location) if location else None
    try:
        trends = reports(path, asin, words, end_date)
        recorded = any(series["rank"] is not None or series["baseline_rank"] is not None
                       for by_kind in trends.values() for series in by_kind.values())
        status = "ready" if recorded else "awaiting_snapshots"
    except (OSError, sqlite3.Error):
        status = "history_unavailable"
        trends = reports(None, asin, words, end_date)
    cached_terms = fresh_evidence(store_id, [{"keyword": word} for word in words])
    items = [{"keyword": word, **trends[word], "aba": cached_aba(cached_terms.get(word), end_date)} for word in words]
    return {"status": status, "items": items}


@router.get("/api/v1/asins/{child_asin}/detail")
def child_detail(child_asin: Annotated[str, PathParam(pattern=r"^[A-Za-z0-9]{10}$")],
                 store_id: str | None = None, start_date: str | None = None, end_date: str | None = None):
    status, matrix = scoped_matrix(store_id, start_date, end_date)
    if status != "ready":
        return matrix_response(status, **available_window(matrix))
    asin = child_asin.upper()
    for parent in matrix.parents:
        for child in parent.children:
            if child.child_asin == asin:
                profile = child.model_dump(mode="json", exclude={"rank_keywords", "advertising", "settlement_breakdown"})
                profile.update(parent_asin=parent.parent_asin, category=parent.category)
                context = matrix.model_dump(mode="json", exclude={"purpose", "parents"})
                advertising = child.advertising.model_dump(mode="json") if child.advertising else None
                breakdown = child.settlement_breakdown.model_dump(mode="json") if child.settlement_breakdown else None
                return matrix_response("ready", **context, profile=profile, advertising=advertising,
                                       profit_waterfall=breakdown,
                                       xiyou_top5_ranks=top_ranks(matrix.store_id, asin, child.rank_keywords,
                                                                 matrix.sales_end_date))
    return matrix_response("asin_unavailable")
