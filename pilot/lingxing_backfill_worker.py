"""Run one queued manual backfill in the private server worker."""
from datetime import date, datetime
import os
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

import httpx

from assemble_reconciliation import read_json
from lingxing_backfill_queue import DB_ENV, RUNS_ENV, claim, heartbeat, report_progress
from lingxing_capture_batch import plan, run_batch, write_report
from lingxing_openapi_probe import OPENAPI_ENV_KEYS, PACIFIC, OpenApi, ProbeError, integer
from lingxing_schedule import readiness, schedule_tick
from lingxing_sources_probe import PRODUCT_PERFORMANCE
from operating_day import publish_operating_days
from operating_report_store import published_matrix
from warehouse import (DSN_ENV, SEARCH_DB_ENV, WarehouseUnavailable, WorkbenchUnavailable, project_search_terms,
                       publish_captures, warehouse_inputs)
from warehouse_audit import audit_job


def openapi_settings(env):
    app_id, app_secret, raw_sid = (env.get(key) for key in OPENAPI_ENV_KEYS)
    if not all((app_id, app_secret, raw_sid)):
        return "pending_configuration", None
    try:
        if len(app_id.encode("utf-8")) not in (16, 24, 32):
            raise ProbeError("invalid signing key")
        sid = integer(raw_sid, "sid", minimum=1)
    except ProbeError:
        return "invalid_configuration", None
    return "ready", (app_id, app_secret, sid)


def execute_job(path, runs, job, api, sid, *, warehouse_env=None):
    end = date.fromisoformat(job["end_date"])
    schedule = plan(end, job["planned_days"])
    if end >= datetime.now(PACIFIC).date() or str(min(schedule)) != job["start_date"]:
        report_progress(path, job["id"], job["completed_days"], job["reused_days"], job["pending_dates"],
                        result="failed", failure=("configuration", None, "date_range", []))
        return

    output = runs / job["id"]
    completed, reused, pending = job["completed_days"], job["reused_days"], job["pending_dates"]

    def on_progress(entries):
        nonlocal completed, reused, pending
        completed = len(entries)
        reused = sum(item["status"] == "reused" for item in entries.values())
        pending = [str(day) for day in schedule if day not in entries]
        report_progress(path, job["id"], completed, reused, pending)

    try:
        output.mkdir(mode=0o700, exist_ok=True)
        report = run_batch(api, sid, schedule, output, progress=on_progress)
        write_report(output / f"backfill-attempt-{uuid4().hex}.json", report)
    except (OSError, ValueError, TypeError):
        result = "failed"
        failure = ("evidence", pending[0] if pending else None, "storage_or_evidence", [])
    else:
        result = "complete" if report["status"] == "complete" else "failed"
        failed = next(((key, item) for key, item in report["days"].items() if item["status"] == "failed"), None)
        failure = None if failed is None else (failed[1]["stage"], failed[0], failed[1].get("failure_kind", "request"),
                                              sorted(failed[1].get("failed_sources", {})))
        if result == "complete":
            scheduled_for = job.get("scheduled_for")
            business = capture_business(api,sid,schedule,output) if scheduled_for else None
            failure = publish_job(output, min(schedule), end, sid, warehouse_env, scheduled_for, business)
            if not failure and scheduled_for:
                failure = refresh_operating(api,sid,schedule,output,business,warehouse_env)
                try:
                    audit_job(warehouse_env[DSN_ENV],sid,end,api,scheduled_job_id=job["id"])
                except WarehouseUnavailable:
                    failure = failure or ("audit", None, "audit_publish", [])
            if failure:
                result = "failed"
    report_progress(path, job["id"], completed, reused, pending, result=result, failure=failure)


def capture_business(api, sid, schedule, output):
    directory = output / "store-sales"
    try:
        directory.mkdir(mode=0o700,exist_ok=True)
        plan_sales = {day: ("sales_amount", "sales_orders") for day in schedule}
        report = run_batch(api,sid,plan_sales,directory)
        write_report(directory / f"business-attempt-{uuid4().hex}.json", report)
    except (OSError, ValueError, ProbeError):
        print("Store sales evidence could not be captured completely.",file=sys.stderr)
    return directory


def refresh_operating(api, sid, schedule, output, sales_dir, env):
    try:
        matrix = published_matrix(env)
        if matrix is None:
            return None
        selected = {day:(PRODUCT_PERFORMANCE,) for day in schedule if day > matrix.sales_end_date}
        if not selected:
            return None
        inputs = warehouse_inputs(env)
        if inputs is None:
            return "operating", None, "operating_publish", []
        directory = output / "operating-performance"
        directory.mkdir(mode=0o700, exist_ok=True)
        capture = run_batch(api,sid,selected,directory)
        write_report(directory / f"performance-attempt-{uuid4().hex}.json", capture)
        result = publish_operating_days(env[DSN_ENV],read_json(inputs[0]),schedule,output,sales_dir,directory)
        write_report(output / f"operating-attempt-{uuid4().hex}.json", result)
        if result["pending"]:
            return "operating", result["pending"][0], "operating_publish", []
    except (OSError, ValueError, ProbeError, WarehouseUnavailable):
        return "operating", None, "operating_publish", []
    return None


def publish_job(output, first, end, sid, env, scheduled_for, business_dir=None):
    if not env or not env.get(DSN_ENV) or not (inputs := warehouse_inputs(env)):
        return ("warehouse", None, "warehouse_publish", []) if scheduled_for else None
    try:
        extra = {"business_dir":business_dir} if business_dir else {}
        publication = publish_captures(env[DSN_ENV], inputs, output, first, end, expected_sid=sid, **extra)
    except (OSError, ValueError, ProbeError, WarehouseUnavailable):
        return "warehouse", None, "warehouse_publish", []
    failure = None
    if search_db := env.get(SEARCH_DB_ENV):
        try:
            days = project_search_terms(env[DSN_ENV], search_db, publication["store_id"], sid, first, end)
        except WorkbenchUnavailable:
            publication["search_workbench"] = {"status":"unavailable"}
            failure = ("workbench", None, "search_term_publish", [])
        else:
            publication["search_workbench"] = {"status":"published", "days":days}
    try:
        write_report(output / f"warehouse-attempt-{uuid4().hex}.json", publication)
    except OSError:
        print("Warehouse committed; local attempt summary could not be saved.", file=sys.stderr)
    if scheduled_for and publication["snapshot"].get("snapshot_date") != scheduled_for:
        return "warehouse", None, "snapshot_window_elapsed", []
    return failure


def work(path, runs, env):
    status, settings = openapi_settings(env)
    heartbeat(path, status)
    now = datetime.now(PACIFIC)
    available = readiness(env, status, settings[-1] if settings else None)
    schedule_tick(path, available, now)
    job = claim(path, schedule_day=now.date(), scheduled_allowed=available == "ready")
    if job is None:
        return
    if settings is None:
        report_progress(path, job["id"], job["completed_days"], job["reused_days"], job["pending_dates"],
                        result="failed", failure=("configuration", None, status, []))
        return
    app_id, app_secret, sid = settings
    with httpx.Client(follow_redirects=False, timeout=20) as transport:
        execute_job(path, runs, job, OpenApi(transport, app_id, app_secret), sid, warehouse_env=env)


def main():
    import fcntl

    target, destination = (os.environ.get(name) for name in (DB_ENV, RUNS_ENV))
    if not target or not destination:
        print("Backfill storage configuration is missing.", file=sys.stderr)
        return 2
    path, runs = Path(target), Path(destination)
    try:
        with (runs / ".worker.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            work(path, runs, os.environ)
    except (OSError, sqlite3.Error, ValueError):
        print("Backfill worker could not read or update local state.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
