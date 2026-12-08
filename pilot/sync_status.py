"""Read local pilot synchronization and cache status without provider calls."""
import os
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

import annual_workbench as annual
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


def annual_status(version):
    bundle = annual.metadata(version)
    scope, audit = bundle["scope"], bundle["audit"]
    observation = annual.latest_observation(version)
    checks = []
    for prefix, label in (("child_day", "逐日子体"), ("parent_month", "月度父体"), ("parent_reference", "截图区间")):
        counts = audit["counts"]
        total, matched = counts[prefix + "_comparisons"], counts.get(prefix + "_matched", 0)
        checks.append({"name": label, "compared": total, "matched": matched,
                       "accuracy_pct": round(100 * matched / total, 2) if total else None})
    inventory = datetime.fromisoformat(bundle["inventory"]["queried_at"]).astimezone(PACIFIC)
    observed = datetime.fromisoformat(observation["queried_at"])
    captured = max(inventory, observed, datetime.fromisoformat(scope["observed_at"]))
    with closing(annual.connect(version)) as db:
        days = db.execute("SELECT COUNT(*) FROM daily").fetchone()[0]
    return {"start_date": scope["range_start"], "end_date": scope["closed_through"], "store_id": scope["store_id"],
            "loaded_days": days, "last_snapshot_date": inventory.date().isoformat(), "snapshot_days": 1,
            "observation_at": observed.isoformat(), "latest_sync": captured.astimezone(PACIFIC).isoformat(),
            "published_at": datetime.fromtimestamp(version[1] / 1e9, PACIFIC).isoformat(),
            "checks": checks, "discrepancies": audit["discrepancies"]}


@router.get("/sync")
def page():
    return FileResponse(PAGE)


@router.get("/api/v1/sync/status")
def status():
    xiyou = xiyou_status()
    day = xiyou.get("business_date") or datetime.now(PACIFIC).date().isoformat()
    version = annual.source()
    if version:
        result = annual_status(version)
        task = {"kind": "annual_index", "status": "complete", "start_date": result["start_date"],
                "end_date": result["end_date"], "finished_at": result["latest_sync"],
                "completed_days": result["loaded_days"], "planned_days": result["loaded_days"]}
        return JSONResponse({"timezone": PACIFIC.key, "business_date": day, "annual": result,
                             "lingxing": {"status": "capture_history", "tasks": [task], "snapshot_days": 1,
                                          "connection": {"status": "archived_receipt", "checked_at": result["latest_sync"]}},
                             "warehouse": result, "audit": {"latest": result},
                             "continuity": {"store_id": result["store_id"], "verified_days": result["loaded_days"],
                                            "days": [], "status": "annual_index"}, "xiyou": xiyou,
                             "backfill": backfill_status()}, headers={"Cache-Control": "no-store"})
    warehouse = warehouse_status(os.environ)
    lingxing = {**lingxing_status(), "snapshot_days": warehouse["snapshot_days"]}
    return JSONResponse({"timezone": PACIFIC.key, "business_date": day,
                         "lingxing": lingxing, "warehouse": warehouse, "audit": audit_status(os.environ),
                         "continuity": continuity_status(os.environ), "backfill": backfill_status(),
                         "xiyou": xiyou}, headers={"Cache-Control": "no-store"})
