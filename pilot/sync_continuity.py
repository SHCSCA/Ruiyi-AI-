"""Check the recent Pacific schedule against verified backfills and frozen snapshots."""
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3

from assemble_reconciliation import PACIFIC
from lingxing_backfill_queue import DB_ENV, MAX_DAYS, scheduled_jobs
from lingxing_schedule import latest_due_day
from reconcile_30d import SHA256
from warehouse import DSN_ENV, WarehouseUnavailable, configured_store, connect, warehouse_inputs

REQUIRED_DAYS = 7


def summarize_days(first, today, jobs, snapshots):
    days = []
    for offset in range(REQUIRED_DAYS):
        day = first + timedelta(days=offset)
        job = jobs.get(str(day), {})
        backfill = job.get("status", "missing")
        start, end = day-timedelta(days=MAX_DAYS), day-timedelta(days=1)
        saved = snapshots.get(day)
        snapshot = "missing"
        if saved:
            job_id, sources = saved
            expected = {str(start+timedelta(days=index)) for index in range(MAX_DAYS)}
            if not isinstance(sources, dict) or sources.keys() != expected or any(
                not isinstance(value, str) or not SHA256.fullmatch(value) for value in sources.values()
            ):
                snapshot = "invalid_manifest"
            else:
                snapshot = "saved" if job_id and job_id == job.get("id") else "unlinked"
        verified = (backfill == "complete" and snapshot == "saved" and job["completed_days"] == MAX_DAYS
                    and (job["start_date"], job["end_date"]) == (str(start), str(end)))
        days.append({"schedule_date":str(day), "backfill_status":backfill, "snapshot_status":snapshot, "verified":verified})
    count = sum(item["verified"] for item in days)
    if count == REQUIRED_DAYS:
        status = "verified"
    elif count == REQUIRED_DAYS-1 and days[-1]["schedule_date"] == str(today) and days[-1]["backfill_status"] in {
        "missing", "queued", "running",
    }:
        status = "awaiting_today"
    else:
        status = "gaps"
    return status, count, days


def continuity_status(env, *, now=None):
    now = datetime.now(PACIFIC) if now is None else now.astimezone(PACIFIC)
    last = latest_due_day(now)
    first = last-timedelta(days=REQUIRED_DAYS-1)
    empty = {"start_date":str(first), "end_date":str(last), "required_days":REQUIRED_DAYS,
             "verified_days":None, "days":[]}
    dsn, queue = env.get(DSN_ENV), env.get(DB_ENV)
    if not dsn or not queue:
        return {"status":"pending_configuration",**empty}
    inputs = warehouse_inputs(env)
    if not inputs:
        return {"status":"awaiting_scope",**empty}
    try:
        import psycopg
    except ImportError:
        return {"status":"unavailable",**empty}
    try:
        identity = configured_store(inputs)
        # The worker links the frozen snapshot before marking the queue job complete.
        jobs = scheduled_jobs(Path(queue), first, last)
        with connect(dsn) as db:
            snapshots = {day:(job,sources) for day,job,sources in db.execute("""
                SELECT m.snapshot_date,m.scheduled_job_id,m.day_sources
                FROM public.dwd_ads_snapshot_manifest m JOIN public.dwd_store_scope s USING (store_id)
                WHERE s.store_id=%s AND s.sid=%s AND s.scope_sha256=%s AND m.snapshot_date BETWEEN %s AND %s
                """, (*identity, first, last)).fetchall()}
    except (OSError, ValueError, WarehouseUnavailable, psycopg.Error, sqlite3.Error):
        return {"status":"unavailable",**empty}
    status, count, days = summarize_days(first, now.date(), jobs, snapshots)
    return {**empty, "status":status, "store_id":identity[0], "verified_days":count, "days":days}
