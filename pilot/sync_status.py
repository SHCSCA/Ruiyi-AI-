"""Read local pilot synchronization and cache status without provider calls."""
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from backfill_routes import backfill_status
from lingxing_sync_log import DIR_ENV, latest_status
from mcp_check import CheckError, visible_header
from sync_continuity import continuity_status
from warehouse import warehouse_status
from warehouse_audit import audit_status

PACIFIC = ZoneInfo("America/Los_Angeles")
PAGE = Path(__file__).resolve().parent / "static" / "sync.html"
router = APIRouter()


def lingxing_status():
    directory = os.environ.get(DIR_ENV)
    connection = {"status":"not_checked","checked_at":None,"http_status":None}
    result = {"status": "not_scheduled", "tasks": [], "snapshot_days": None, "connection":connection}
    if directory:
        try:
            result["tasks"], result["connection"] = latest_status(directory)
        except OSError:
            result["status"] = "journal_unavailable"
            connection["status"] = "record_unavailable"
        else:
            result["status"] = "capture_history" if result["tasks"] else "awaiting_capture"
    return result


def xiyou_status():
    if not os.environ.get("RUIYI_XIYOU_CACHE_DSN"):
        return {"status": "pending_configuration"}
    try:
        import psycopg
        from xiyou_cache import cache_from_env
    except ImportError:
        return {"status": "missing_dependencies"}
    try:
        cache = cache_from_env()
    except CheckError as exc:
        status = "pending_configuration" if str(exc) == "pending_xiyou_cache_configuration" else "invalid_configuration"
        return {"status": status}
    try:
        metrics = cache.telemetry()
    except (CheckError, psycopg.Error):
        return {"status": "cache_backend_unavailable"}
    return {"status": "ready", "live_configured": visible_header(os.environ.get("XYDC_MCP_TOKEN")), **metrics}


@router.get("/sync")
def page():
    return FileResponse(PAGE)


@router.get("/api/v1/sync/status")
def status():
    xiyou = xiyou_status()
    day = xiyou.get("business_date") or datetime.now(PACIFIC).date().isoformat()
    warehouse = warehouse_status(os.environ)
    lingxing = {**lingxing_status(), "snapshot_days": warehouse["snapshot_days"]}
    return JSONResponse({"timezone": PACIFIC.key, "business_date": day,
                         "lingxing": lingxing, "warehouse": warehouse, "audit": audit_status(os.environ),
                         "continuity": continuity_status(os.environ), "backfill": backfill_status(),
                         "xiyou": xiyou}, headers={"Cache-Control": "no-store"})
