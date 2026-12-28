"""Shared Pacific date presets and the published single-store scope."""
from datetime import datetime, timedelta
import os
from pathlib import Path
from typing import Literal, get_args
from uuid import uuid4

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from asin_matrix import active_categories
from asin_matrix_routes import scoped_matrix
from assemble_reconciliation import PACIFIC
from operating_report_store import PublishedMatrix
from warehouse import WarehouseUnavailable, campaign_workbench


DATE_PRESET = Literal["today", "yesterday", "7d", "30d", "this_month", "last_month", "this_year", "custom"]
MODE = Literal["orders", "units"]
SCRIPT = Path(__file__).resolve().parent / "static" / "pilot-scope.js"
router = APIRouter()


def preset_dates(preset, today):
    yesterday = today - timedelta(days=1)
    if preset == "today":
        return today, today
    if preset == "yesterday":
        return yesterday, yesterday
    if preset in ("7d", "30d"):
        return today - timedelta(days=int(preset[:-1])), yesterday
    if preset == "this_month":
        return today.replace(day=1), today
    if preset == "last_month":
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    if preset == "this_year":
        return today.replace(month=1, day=1), today
    raise ValueError("无效日期预设")


def dates(start, end):
    return {"start_date": str(start), "end_date": str(end)}


@router.get("/pilot-scope.js")
def script():
    return FileResponse(SCRIPT, media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/pilot-workspace.js", include_in_schema=False)
def workspace_script():
    return FileResponse(SCRIPT.with_name("pilot-workspace.js"),media_type="text/javascript",
                        headers={"Cache-Control":"no-cache"})


@router.get("/pilot-workspace.css", include_in_schema=False)
def workspace_styles():
    return FileResponse(SCRIPT.with_name("pilot-workspace.css"),media_type="text/css",
                        headers={"Cache-Control":"no-cache"})


@router.get("/api/v1/stores")
def stores():
    status, matrix = scoped_matrix(None, None, None)
    today = datetime.now(PACIFIC).date()
    items = [{"store_id": matrix.store_id, "marketplace": "US", "categories": active_categories(matrix),
              **dates(matrix.sales_start_date, matrix.sales_end_date)}] if matrix else []
    if isinstance(matrix, PublishedMatrix):
        items[0]["operating_window"] = dates(*matrix.published_overview.available_window)
    try:
        rolling = campaign_workbench(os.environ)
    except WarehouseUnavailable:
        rolling = None
    if rolling:
        if not items:
            items = [{**rolling, "marketplace":"US"}]
            status = "ready"
        if items[0]["store_id"].upper() == rolling["store_id"].upper():
            items[0]["workbench_window"] = {key:rolling[key] for key in ("start_date","end_date")}
    data = {"status": status, "stores": items, "multi_store_enabled": False, "timezone": PACIFIC.key,
            "today": str(today), "yesterday": str(today - timedelta(days=1)),
            "periods": {preset: dates(*preset_dates(preset, today)) for preset in get_args(DATE_PRESET) if preset != "custom"}}
    return JSONResponse({"code": 0, "message": "ok", "data": data, "request_id": uuid4().hex},
                        headers={"Cache-Control": "no-store"})
