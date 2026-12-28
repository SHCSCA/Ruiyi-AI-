"""Persistent single-store queue for idempotent LingXing backfill."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from uuid import uuid4

DB_ENV = "RUIYI_LINGXING_BACKFILL_DB"
RUNS_ENV = "RUIYI_LINGXING_BACKFILL_RUNS_DIR"
OPERATOR_ENV = "RUIYI_LINGXING_BACKFILL_OPERATOR_FILE"
SCHEDULE_ENV = "RUIYI_LINGXING_SCHEDULED_BACKFILL"
MAX_DAYS = 14
ACTIVE = "status IN ('queued','running')"
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued','running','complete','failed')),
    planned_days INTEGER NOT NULL CHECK(planned_days BETWEEN 1 AND 14),
    completed_days INTEGER NOT NULL DEFAULT 0, reused_days INTEGER NOT NULL DEFAULT 0,
    pending_dates TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    failure_stage TEXT, failure_date TEXT, failure_kind TEXT, failed_sources TEXT NOT NULL DEFAULT '[]'
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_backfill ON jobs ((1)) WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
    start_date TEXT NOT NULL, end_date TEXT NOT NULL, retry_job_id TEXT
);
CREATE TABLE IF NOT EXISTS worker (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), status TEXT NOT NULL, observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scheduled_day (
    business_date TEXT PRIMARY KEY,
    job_id TEXT NOT NULL UNIQUE REFERENCES jobs(id)
);
CREATE TABLE IF NOT EXISTS scheduler (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), status TEXT NOT NULL,
    business_date TEXT NOT NULL, next_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_failure_event (
    job_id TEXT NOT NULL REFERENCES jobs(id), attempt INTEGER NOT NULL CHECK(attempt>0),
    failed_at TEXT NOT NULL, stage TEXT, kind TEXT,
    PRIMARY KEY (job_id,attempt)
);
CREATE TABLE IF NOT EXISTS job_failure_alert (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id), opened_at TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL, stage TEXT, kind TEXT
);
"""


class BackfillConflict(ValueError):
    pass


def stamp():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def write_db(path):
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            yield db


def visible(row):
    result = dict(row)
    for key in ("pending_dates", "failed_sources"):
        result[key] = json.loads(result[key])
    return result


def add_job(db, first, last):
    job_id, when = uuid4().hex, stamp()
    count = (last - first).days + 1
    pending = json.dumps([str(first + timedelta(days=offset)) for offset in range(count)])
    db.execute("""INSERT INTO jobs(id,start_date,end_date,status,planned_days,pending_dates,created_at,updated_at)
                  VALUES (?,?,?,'queued',?,?,?,?)""", (job_id, str(first), str(last), count, pending, when, when))
    return job_id


def worker_state(row, *, last_progress=None):
    if row is None:
        return {"status": "worker_unavailable", "observed_at": None}
    result = dict(row)
    observed = datetime.fromisoformat(result["observed_at"])
    if last_progress:
        observed = max(observed, datetime.fromisoformat(last_progress))
    freshness = timedelta(minutes=15 if last_progress else 2)
    if datetime.now(timezone.utc) - observed > freshness:
        result["status"] = "worker_unavailable"
    return result


def state(path):
    if not path.exists():
        return {"worker": worker_state(None), "jobs": []}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='jobs'").fetchone() is None:
            return {"worker": worker_state(None), "jobs": []}
        has_scheduler = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='scheduler'").fetchone()
        selected = "SELECT j.*, s.business_date AS scheduled_for FROM jobs j LEFT JOIN scheduled_day s ON s.job_id=j.id" if has_scheduler else "SELECT *, NULL AS scheduled_for FROM jobs"
        rows = db.execute(f"{selected} ORDER BY ({ACTIVE}) DESC, updated_at DESC, id DESC LIMIT 8").fetchall()
        worker = db.execute("SELECT status, observed_at FROM worker WHERE singleton=1").fetchone()
        observed = db.execute("SELECT status,business_date,next_at,updated_at FROM scheduler WHERE singleton=1").fetchone() if has_scheduler else None
        last = db.execute("""SELECT j.*,s.business_date AS scheduled_for FROM scheduled_day s JOIN jobs j ON j.id=s.job_id
                             ORDER BY s.business_date DESC LIMIT 1""").fetchone() if has_scheduler else None
        has_alerts = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='job_failure_alert'").fetchone()
        alerts = db.execute("""SELECT a.*, j.start_date,j.end_date FROM job_failure_alert a JOIN jobs j ON j.id=a.job_id
                                ORDER BY a.opened_at DESC LIMIT 8""").fetchall() if has_alerts else []
    last_progress = next((row["updated_at"] for row in rows if row["status"] == "running"), None)
    jobs = [visible(row) for row in rows]
    for job in jobs:
        if job["scheduled_for"] is None:
            job.pop("scheduled_for")
    service = worker_state(worker, last_progress=last_progress)
    scheduled = {**dict(observed), "last_job": visible(last) if last is not None else None} if observed is not None else None
    if scheduled is not None and service["status"] == "worker_unavailable" and scheduled["status"] != "disabled":
        scheduled["status"] = "worker_unavailable"
    return {"worker": service, "jobs": jobs, "scheduled": scheduled,"failure_alerts":[dict(row) for row in alerts]}


def scheduled_jobs(path, first, last):
    if not path.exists():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='scheduled_day'").fetchone() is None:
            return {}
        return {row["business_date"]:dict(row) for row in db.execute("""
            SELECT s.business_date,j.id,j.status,j.start_date,j.end_date,j.completed_days
            FROM scheduled_day s JOIN jobs j ON j.id=s.job_id
            WHERE s.business_date BETWEEN ? AND ? ORDER BY s.business_date""", (str(first),str(last)))}


def lookup_job(path, job_id):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("""SELECT j.*,s.business_date AS scheduled_for FROM jobs j
                            LEFT JOIN scheduled_day s ON s.job_id=j.id WHERE j.id=?""", (job_id,)).fetchone()
    return visible(row) if row is not None else None


def submit(path, first, last, request_id, retry_job_id, *, as_of=None):
    start, end = str(first), str(last)
    with write_db(path) as db:
        previous = db.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
        if previous is not None:
            if (previous["start_date"], previous["end_date"], previous["retry_job_id"]) != (start, end, retry_job_id):
                raise BackfillConflict("该提交编号已用于另一项回刷")
            row = db.execute("SELECT * FROM jobs WHERE id=?", (previous["job_id"],)).fetchone()
            return visible(row), True

        if retry_job_id and as_of is not None and db.execute(
            "SELECT 1 FROM scheduled_day WHERE job_id=? AND business_date<?", (retry_job_id,str(as_of))
        ).fetchone() is not None:
            raise BackfillConflict("原定时窗口已结束，请按相同日期范围创建手动回刷")

        active = db.execute(f"SELECT * FROM jobs WHERE {ACTIVE}").fetchone()
        if active is not None:
            if (active["start_date"], active["end_date"]) != (start, end) or retry_job_id not in (None, active["id"]):
                raise BackfillConflict("已有回刷任务在进行，请等待完成")
            job_id = active["id"]
        else:
            worker = db.execute("SELECT status, observed_at FROM worker WHERE singleton=1").fetchone()
            status = worker_state(worker)["status"]
            if status != "ready":
                return None, status
            if retry_job_id is None:
                job_id = add_job(db, first, last)
            else:
                job_id = retry_job_id
                updated = db.execute("""UPDATE jobs SET status='queued',updated_at=?,failure_stage=NULL,failure_date=NULL,
                                        failure_kind=NULL,failed_sources='[]'
                                        WHERE id=? AND start_date=? AND end_date=? AND status='failed'""",
                                     (stamp(), job_id, start, end)).rowcount
                if updated != 1:
                    raise BackfillConflict("未找到该范围内可继续的失败任务")
        db.execute("INSERT INTO requests VALUES (?,?,?,?,?)", (request_id, job_id, start, end, retry_job_id))
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return visible(row), active is not None


def heartbeat(path, service_status):
    with write_db(path) as db:
        db.execute("""INSERT INTO worker VALUES (1,?,?)
                      ON CONFLICT(singleton) DO UPDATE SET status=excluded.status, observed_at=excluded.observed_at""",
                   (service_status, stamp()))


def claim(path, *, schedule_day=None, scheduled_allowed=True, expected_job_id=None):
    with write_db(path) as db:
        row = db.execute(f"""SELECT j.id,s.business_date AS scheduled_for FROM jobs j
                             LEFT JOIN scheduled_day s ON s.job_id=j.id WHERE {ACTIVE}""").fetchone()
        if row is None or (expected_job_id is not None and row["id"] != expected_job_id):
            return None
        if row["scheduled_for"] is not None:
            if schedule_day is not None and row["scheduled_for"] < str(schedule_day):
                db.execute("""UPDATE jobs SET status='failed',updated_at=?,failure_stage='warehouse',failure_date=NULL,
                              failure_kind='snapshot_window_elapsed',failed_sources='[]' WHERE id=?""", (stamp(),row["id"]))
                return None
            if not scheduled_allowed:
                return None
        db.execute("UPDATE jobs SET status='running',attempts=attempts+1,updated_at=? WHERE id=?", (stamp(), row["id"]))
        return visible(db.execute("""SELECT j.*,s.business_date AS scheduled_for FROM jobs j
                                      LEFT JOIN scheduled_day s ON s.job_id=j.id WHERE j.id=?""", (row["id"],)).fetchone())


def record_failure(db, job_id, attempt, when, stage, kind):
    if attempt < 1:
        return
    db.execute("INSERT OR IGNORE INTO job_failure_event VALUES (?,?,?,?,?)", (job_id,attempt,when,stage,kind))
    count, = db.execute("SELECT count(*) FROM job_failure_event WHERE job_id=?",(job_id,)).fetchone()
    if count >= 3:
        db.execute("INSERT OR IGNORE INTO job_failure_alert VALUES (?,?,?,?,?)",(job_id,when,count,stage,kind))


def report_progress(path, job_id, completed, reused, pending, *, result="running", failure=None):
    stage, day, kind, sources = failure or (None, None, None, [])
    with write_db(path) as db:
        when = stamp()
        changed = db.execute("""UPDATE jobs SET status=?, completed_days=?, reused_days=?, pending_dates=?, updated_at=?,
                      failure_stage=?,failure_date=?,failure_kind=?,failed_sources=? WHERE id=? AND status='running'""",
                   (result, completed, reused, json.dumps(pending), when, stage, day, kind, json.dumps(sources), job_id)).rowcount
        if changed and result == "failed":
            attempt, = db.execute("SELECT attempts FROM jobs WHERE id=?",(job_id,)).fetchone()
            record_failure(db,job_id,attempt,when,stage,kind)
