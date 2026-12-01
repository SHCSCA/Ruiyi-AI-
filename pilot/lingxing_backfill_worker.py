"""Run one queued manual backfill in the private server worker."""
from datetime import date, datetime
import os
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

import httpx

from lingxing_backfill_queue import DB_ENV, RUNS_ENV, claim, heartbeat, report_progress
from lingxing_capture_batch import plan, run_batch, write_report
from lingxing_openapi_probe import OPENAPI_ENV_KEYS, PACIFIC, OpenApi, ProbeError, integer
from warehouse import DSN_ENV, WarehouseUnavailable, publish_captures, warehouse_inputs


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
        if result == "complete" and warehouse_env and warehouse_env.get(DSN_ENV) and (inputs := warehouse_inputs(warehouse_env)):
            try:
                publication = publish_captures(warehouse_env[DSN_ENV], inputs, output, min(schedule), end, expected_sid=sid)
            except (OSError, ValueError, ProbeError, WarehouseUnavailable):
                result, failure = "failed", ("warehouse", None, "warehouse_publish", [])
            else:
                try:
                    write_report(output / f"warehouse-attempt-{uuid4().hex}.json", publication)
                except OSError:
                    print("Warehouse committed; local attempt summary could not be saved.", file=sys.stderr)
    report_progress(path, job["id"], completed, reused, pending, result=result, failure=failure)


def work(path, runs, env):
    status, settings = openapi_settings(env)
    heartbeat(path, status)
    job = claim(path)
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
