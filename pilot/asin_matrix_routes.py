"""Read only the compact, published inventory and profit evidence bundle."""
from decimal import Decimal
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, JSONResponse

from asin_matrix import Matrix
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
                  sort_by: Literal["dos_asc", "profit_desc"] = "dos_asc"):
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
    if sort_by == "profit_desc":
        parents.sort(key=lambda row: (row.settlement_gross_profit is None, -Decimal(row.settlement_gross_profit or "0"), row.parent_asin))
    else:
        parents.sort(key=lambda row: (row.dos_days is None, row.dos_days or 0, row.parent_asin))
    data = matrix.model_copy(update={"parents": parents}).model_dump(mode="json", exclude={"purpose"})
    return matrix_response("ready", **data)
