"""Read only the compact, published inventory and profit evidence bundle."""
from datetime import datetime, timedelta
from decimal import Decimal
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, JSONResponse

from asin_matrix import Matrix
from assemble_reconciliation import PACIFIC
from reconcile_30d import parse_day

ENV_FILE = "RUIYI_ASIN_MATRIX_FILE"
MAX_BYTES = 1024 * 1024
PAGE = Path(__file__).resolve().parent / "static" / "asin-matrix.html"
router = APIRouter()


def matrix_response(status, **values):
    return JSONResponse({"status": status, **values}, headers={"Cache-Control": "no-store"})


@router.get("/asin-matrix")
def page():
    return FileResponse(PAGE)


@router.get("/api/v1/ads/parent-matrix")
def parent_matrix(store_id: str | None = None, start_date: str | None = None, end_date: str | None = None,
                  category: str | None = Query(default=None, max_length=80), search: str = Query(default="", max_length=80),
                  sort_by: Literal["dos_asc", "profit_desc", "spend_desc", "acos_desc"] = "dos_asc"):
    if (start_date is None) != (end_date is None):
        raise ValueError("开始和结束日期需同时提供")
    requested = None if start_date is None else (parse_day(start_date, "开始日期"), parse_day(end_date, "结束日期"))
    if requested and requested[0] > requested[1]:
        raise ValueError("开始日期须早于或等于结束日期")
    path = os.environ.get(ENV_FILE)
    if not path:
        return matrix_response("pending_configuration", parents=[])
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("矩阵摘要超出限制")
        matrix = Matrix.model_validate_json(raw)
    except FileNotFoundError:
        return matrix_response("awaiting_data", parents=[])
    except (OSError, ValueError):
        return matrix_response("data_unavailable", parents=[])
    if store_id is not None and store_id.strip().upper() != matrix.store_id.upper():
        return matrix_response("store_unavailable", parents=[])
    window = matrix.sales_start_date, matrix.sales_end_date
    if requested is not None and requested != window:
        return matrix_response("range_unavailable", sales_start_date=str(window[0]), sales_end_date=str(window[1]), parents=[])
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
    data = matrix.model_copy(update={"parents": parents}).model_dump(mode="json", exclude={"purpose"})
    today = datetime.now(PACIFIC).date()
    days = (today - timedelta(days=offset) for offset in (3, 2, 1))
    provisional = [str(day) for day in days if window[0] <= day <= window[1]] if matrix.advertising_basis else []
    return matrix_response("ready", **data, advertising_provisional_dates=provisional)
