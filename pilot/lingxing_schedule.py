"""Evaluate the daily Pacific reconciliation window and enqueue it once."""
from datetime import datetime, time, timedelta, timezone

from assemble_reconciliation import PACIFIC, check_listing, read_json, source_scope
from lingxing_backfill_queue import ACTIVE, MAX_DAYS, SCHEDULE_ENV, add_job, stamp, write_db
from reconcile_30d import Scope
from warehouse import warehouse_inputs, warehouse_status

RUN_AT = time(2, 30)
RETRY_AFTER = (timedelta(minutes=5), timedelta(minutes=15))
RETRYABLE = {"rate_limit", "request", "storage_or_evidence", "warehouse_publish", "search_term_publish",
             "operating_publish", "audit_publish"}


def scheduled_at(day):
    wall = datetime.combine(day, RUN_AT)
    while True:
        resolved = wall.replace(tzinfo=PACIFIC)
        if resolved.astimezone(timezone.utc).astimezone(PACIFIC).replace(tzinfo=None) == wall:
            return resolved
        wall += timedelta(minutes=1)


def latest_due_day(now):
    now = now.astimezone(PACIFIC)
    today = now.date()
    return today if now.astimezone(timezone.utc) >= scheduled_at(today).astimezone(timezone.utc) else today-timedelta(days=1)


def readiness(env, openapi_status, sid):
    if env.get(SCHEDULE_ENV) != "1":
        return "disabled"
    if openapi_status != "ready":
        return openapi_status
    files = warehouse_inputs(env)
    if files is None:
        return "awaiting_scope"
    scope_file, listing, _ = files
    try:
        spec = read_json(scope_file)
        scope = Scope.from_json(spec)
        if type(spec.get("lingxing_sid")) is not int or spec["lingxing_sid"] != sid:
            return "invalid_scope"
        check_listing(scope, source_scope(read_json(listing), sid))
    except (OSError, ValueError, TypeError):
        return "invalid_scope"
    return "ready" if warehouse_status(env)["status"] == "ready" else "warehouse_unavailable"


def requeue_scheduled(db, row, now):
    attempt = row["attempts"]
    if row["failure_kind"] not in RETRYABLE or not 1 <= attempt <= len(RETRY_AFTER):
        return "failed"
    if db.execute(f"SELECT 1 FROM jobs WHERE {ACTIVE}").fetchone() is not None:
        return "waiting_queue"
    if now < datetime.fromisoformat(row["updated_at"]) + RETRY_AFTER[attempt-1]:
        return "waiting_retry"
    db.execute("""UPDATE jobs SET status='queued',updated_at=?,failure_stage=NULL,failure_date=NULL,
                  failure_kind=NULL,failed_sources='[]' WHERE id=?""", (stamp(), row["id"]))
    return "queued"


def due_job(db, day, now):
    linked = db.execute("SELECT j.* FROM scheduled_day s JOIN jobs j ON j.id=s.job_id WHERE s.business_date=?", (str(day),)).fetchone()
    if linked is not None:
        return requeue_scheduled(db, linked, now) if linked["status"] == "failed" else linked["status"]
    first, last = day - timedelta(days=MAX_DAYS), day - timedelta(days=1)
    active = db.execute(f"SELECT * FROM jobs WHERE {ACTIVE}").fetchone()
    if active is not None and (active["start_date"],active["end_date"]) != (str(first),str(last)):
        return "waiting_queue"
    job_id = active["id"] if active is not None else add_job(db, first, last)
    db.execute("INSERT INTO scheduled_day VALUES (?, ?)", (str(day),job_id))
    return active["status"] if active is not None else "queued"


def schedule_tick(path, availability, now):
    now = now.astimezone(PACIFIC)
    today = now.date()
    due = scheduled_at(today)
    started = latest_due_day(now) == today
    next_at = scheduled_at(today + timedelta(days=1)) if started else due
    with write_db(path) as db:
        status = availability
        if availability == "ready":
            status = due_job(db, today, now) if started else "waiting_time"
        db.execute("""INSERT INTO scheduler VALUES (1,?,?,?,?) ON CONFLICT(singleton) DO UPDATE SET
                        status=excluded.status,business_date=excluded.business_date,next_at=excluded.next_at,updated_at=excluded.updated_at""",
                   (status, str(today), next_at.isoformat(), stamp()))
    return status
