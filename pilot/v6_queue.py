"""PostgreSQL queue for read-only Lingxing captures. All business dates are Pacific."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from uuid import uuid4

from v6_metrics import PERFORMANCE, PT, bounds, instant

SCHEMA = Path(__file__).with_suffix(".sql")
HASH = re.compile(r"[a-f0-9]{64}")
PERIOD_PHASES = {f"period{length}_{stage}" for length in (7, 30) for stage in ("preview", "verified")}
PHASES = {"intraday", "close", "rolling14", "rolling60", "manual"} | PERIOD_PHASES
PAUSE = {"auth", "permission"}
REASONS = PAUSE | {"timeout", "network", "rate_limit", "pagination_drift", "missing_page", "validation",
                   "incomplete", "upstream", "storage", "unknown", "superseded", "day_closed"}
UTC = timezone.utc


class LeaseLost(RuntimeError):
    """The caller must discard all unpublished effects and stop this attempt."""


class PageDrift(ValueError):
    """A durable page receipt conflicts with the checkpoint."""


class GatePaused(RuntimeError):
    """Authentication or permission recovery is required for this endpoint."""


def require(condition, code):
    if not condition:
        raise ValueError(code)


def seconds(value, maximum=86400):
    require(type(value) is int and 1 <= value <= maximum, "invalid_seconds")
    return value


@dataclass(frozen=True)
class Task:
    store_id: str
    endpoint: str
    scope_id: str
    report_date: date
    phase: str
    slot: datetime

    def __post_init__(self):
        require(isinstance(self.store_id, str) and re.fullmatch(r"[\w.-]{1,128}", self.store_id), "invalid_store")
        require(isinstance(self.endpoint, str) and re.fullmatch(r"/[\w./-]{1,300}", self.endpoint), "invalid_endpoint")
        require(isinstance(self.scope_id, str) and HASH.fullmatch(self.scope_id), "invalid_scope")
        require(type(self.report_date) is date and self.phase in PHASES, "invalid_task")
        slot = instant(self.slot).astimezone(UTC)
        require(not slot.microsecond, "slot_requires_seconds")
        age = (slot.astimezone(PT).date() - self.report_date).days
        valid = {"intraday": age == 0, "close": age == 1 and slot == bounds(self.report_date)[1],
                 "rolling14": 2 <= age <= 14, "rolling60": 15 <= age <= 60, "manual": age > 0}
        if self.phase in PERIOD_PHASES:
            require(self.endpoint == PERFORMANCE and age == 1, "invalid_product_control")
        else:
            require(valid[self.phase], "invalid_business_day")
        object.__setattr__(self, "slot", slot)

    @property
    def task_key(self):
        # Labels and worker names do not affect the provider request identity.
        parts = (self.store_id, self.endpoint, self.scope_id, str(self.report_date), self.slot.isoformat())
        return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Lease(Task):
    lease_id: str
    lease_until: datetime
    attempt: int
    run_id: str
    page: int
    offset: int
    total: int | None


def plan(store_id, endpoint, scope_id, now, *, interval_seconds=30, history_days=60, include_today=True,
         first_unclosed=None):
    """Return a deterministic schedule, including future slots. Claim uses the PG clock."""
    now = instant(now).astimezone(UTC)
    today = now.astimezone(PT).date()
    midnight = bounds(today)[0]
    seconds(interval_seconds, 3600)
    require(type(history_days) is int and 0 <= history_days <= 60, "invalid_history_days")
    tasks = []

    def add(day, phase, slot):
        tasks.append(Task(store_id, endpoint, scope_id, day, phase, slot))

    if include_today:
        elapsed = int((now - midnight).total_seconds())
        add(today, "intraday", midnight + timedelta(seconds=elapsed // interval_seconds * interval_seconds))
    # A known gap takes precedence over revision tasks. Re-enqueue the original
    # day-close key so a restart cannot manufacture a second first edition.
    first = first_unclosed if first_unclosed is not None else today
    require(type(first) is date and first <= today, "invalid_first_unclosed")
    for age in range(1, max(history_days, (today - first).days) + 1):
        day = today - timedelta(days=age)
        if age == 1 or day >= first:
            add(day, "close", bounds(day)[1])
        elif age <= 14:
            add(day, "rolling14", midnight + timedelta(minutes=2 * (age - 1)))
        else:
            # Spread all 46 rechecks across the Pacific day, including 23-hour days.
            add(day, "rolling60", midnight + timedelta(hours=1, minutes=28 * (age - 15)))
    return tasks


def install(db):
    """Run the additive migration separately from the hashed M1 scripts."""
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:v6:queue-schema',0))")
        db.execute(SCHEMA.read_text("utf-8"))


def guard_writes(db):
    """Fence concurrent inserts and store changes without table-wide UPDATE privileges."""
    from v6_metrics import InvalidEvidence
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('ruiyi:v6:product-queue-write',0))").fetchone()[0]:
        raise InvalidEvidence("queue_changed")
    body = SCHEMA.read_text("utf-8").split("CREATE OR REPLACE FUNCTION v6.guard_product_queue_write()")[1].split("$$")[1]
    # Missing/disabled guards must stop a preview enqueue, even after a partial restore.
    present = db.execute("""
        SELECT count(DISTINCT c.relname)=4 AND current_setting('session_replication_role')='origin'
        FROM pg_catalog.pg_trigger t
        JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
        JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
        WHERE p.oid=to_regprocedure('v6.guard_product_queue_write()')
          AND c.relnamespace='v6'::regnamespace
          AND c.relname IN ('sys_capture_checkpoint','sys_capture_fence','sys_capture_gate','dim_stores')
          AND t.tgname=c.relname||'_queue_guard' AND t.tgtype=62 AND t.tgenabled='O' AND t.tgqual IS NULL
          AND t.tgnargs=0 AND t.tgattr::text='' AND NOT t.tgisinternal
          AND NOT p.prosecdef AND p.proconfig=ARRAY['search_path=pg_catalog']
          AND p.prolang=(SELECT oid FROM pg_language WHERE lanname='plpgsql')
          AND replace(p.prosrc,chr(13)||chr(10),chr(10))=%s""",(body,)).fetchone()
    if present != (True,):
        raise InvalidEvidence("missing_product_queue_guard")


def enqueue(db, task):
    return enqueue_many(db, [task])[0]


def enqueue_many(db, tasks):
    """Join unfinished intraday requests, even if a long call crossed a slot boundary."""
    tasks = list(tasks)
    keys, rows, live = [], [], {}
    with db.transaction():
        for task in tasks:
            if task.phase == "intraday":
                domain = (task.store_id, task.endpoint, task.scope_id, str(task.report_date))
                if domain in live:
                    keys.append(live[domain])
                    continue
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                           ("v6:live:" + json.dumps(domain),))
                active = db.execute("""SELECT task_key FROM v6.sys_capture_checkpoint
                    WHERE store_id=%s AND endpoint=%s AND scope_id=%s AND report_date=%s
                      AND phase='intraday' AND status IN ('pending','running','retry')
                    ORDER BY slot DESC LIMIT 1 FOR UPDATE""", domain).fetchone()
                live[domain] = active[0] if active else task.task_key
                if active:
                    keys.append(active[0])
                    continue
            key = task.task_key
            keys.append(key)
            rows.append(dict(store_id=task.store_id, endpoint=task.endpoint, scope_id=task.scope_id,
                             report_date=str(task.report_date), phase=task.phase, slot=task.slot.isoformat(),
                             task_key=key))
        if rows:
            db.execute("""INSERT INTO v6.sys_capture_checkpoint
                    (store_id,task_key,endpoint,scope_id,report_date,phase,slot,not_before,run_id,status)
                SELECT store_id,task_key,endpoint,scope_id,report_date,phase,slot,slot,gen_random_uuid(),'pending'
                FROM jsonb_to_recordset(%s::jsonb) AS q(store_id text,task_key text,endpoint text,scope_id text,
                                                         report_date date,phase text,slot timestamptz)
                ON CONFLICT(store_id,task_key) DO NOTHING""", (json.dumps(rows),))
    return keys


def claim(db, worker, *, store_id=None, endpoint=None, scope_id=None, phase=None, task_key=None, lease_seconds=180):
    """Atomically claim a due task, locking only the candidate row and its publication fence."""
    seconds(lease_seconds)
    require(isinstance(worker, str) and worker.strip(), "invalid_worker")
    require(phase is None or phase in PHASES, "invalid_phase")
    filters = {"store_id": store_id, "endpoint": endpoint, "scope_id": scope_id, "phase": phase, "task_key": task_key}
    where = "".join(" AND q." + key + "=%s" for key, value in filters.items() if value is not None)
    params = tuple(value for value in filters.values() if value is not None)
    with db.transaction():
        row = db.execute("""SELECT q.store_id,q.endpoint,q.scope_id,q.report_date,q.phase,q.slot,q.task_key
            FROM v6.sys_capture_checkpoint q
            WHERE q.scope_id IS NOT NULL AND q.not_before<=statement_timestamp()
              AND (q.status IN ('pending','retry') OR (q.status='running' AND q.lease_until<=statement_timestamp()))
              AND (q.phase<>'intraday' OR q.report_date=(statement_timestamp() AT TIME ZONE 'America/Los_Angeles')::date)
              AND NOT EXISTS (SELECT FROM v6.sys_capture_gate g WHERE g.store_id=q.store_id AND g.endpoint=q.endpoint
                  AND (g.paused OR g.not_before>statement_timestamp()))
              AND NOT EXISTS (SELECT FROM v6.sys_capture_fence f WHERE f.store_id=q.store_id AND f.endpoint=q.endpoint
                  AND f.scope_id=q.scope_id AND f.report_date=q.report_date AND f.slot>q.slot)""" + where + """
            ORDER BY CASE q.phase WHEN 'intraday' THEN 0 WHEN 'close' THEN 1 WHEN 'manual' THEN 2
                          WHEN 'rolling14' THEN 3 ELSE 4 END, q.not_before, q.task_key
            LIMIT 1 FOR UPDATE OF q SKIP LOCKED""", params).fetchone()
        if row is None:
            return None
        store, endpoint, scope, day, phase, slot, key = row
        winner = db.execute("""INSERT INTO v6.sys_capture_fence AS f
            (store_id,endpoint,scope_id,report_date,slot,task_key) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT(store_id,endpoint,scope_id,report_date)
            DO UPDATE SET slot=excluded.slot,task_key=excluded.task_key WHERE f.slot<=excluded.slot
            RETURNING task_key""", (store, endpoint, scope, day, slot, key)).fetchone()
        if winner is None:
            return None
        values = db.execute("""UPDATE v6.sys_capture_checkpoint
            SET status='running',attempt=attempt+1,worker_sha256=%s,lease_id=gen_random_uuid(),
                lease_until=clock_timestamp()+make_interval(secs=>%s),updated_at=clock_timestamp()
            WHERE store_id=%s AND task_key=%s
            RETURNING lease_id::text,lease_until,attempt,run_id::text,page_no,next_offset,expected_rows""",
            (hashlib.sha256(worker.encode()).hexdigest(), lease_seconds, store, key)).fetchone()
        lease = Lease(store, endpoint, scope, day, phase, slot, *values)
        require(lease.task_key == key, "invalid_task_identity")
        return lease


def _owner(db, lease):
    # Keep lock ordering identical to claim(). Test wall time after any lock waits.
    row = db.execute("""SELECT page_no,next_offset,expected_rows,lease_until FROM v6.sys_capture_checkpoint
        WHERE store_id=%s AND task_key=%s AND status='running' AND lease_id=%s AND run_id=%s
          AND phase=%s AND attempt=%s FOR UPDATE""",
        (lease.store_id, lease.task_key, lease.lease_id, lease.run_id, lease.phase, lease.attempt)).fetchone()
    if row is None:
        raise LeaseLost("lease_lost")
    fence = db.execute("""SELECT task_key FROM v6.sys_capture_fence
        WHERE store_id=%s AND endpoint=%s AND scope_id=%s AND report_date=%s FOR UPDATE""",
        (lease.store_id, lease.endpoint, lease.scope_id, lease.report_date)).fetchone()
    if fence != (lease.task_key,):
        raise LeaseLost("superseded")
    now = db.execute("SELECT clock_timestamp()").fetchone()[0]
    if row[3] <= now:
        raise LeaseLost("lease_expired")
    if lease.phase == "intraday" and lease.report_date != now.astimezone(PT).date():
        raise LeaseLost("day_closed")
    return replace(lease, page=row[0], offset=row[1], total=row[2], lease_until=row[3])


def assert_owner(db, lease):
    """Call inside the SAME explicit transaction that writes the publication."""
    from psycopg.pq import TransactionStatus
    require(db.info.transaction_status == TransactionStatus.INTRANS, "owner_requires_transaction")
    return _owner(db, lease)


def _update(db, lease, assignments, params):
    # All assignments are module-owned SQL literals. Keep the final clock check
    # in the write, so expensive page verification cannot extend an expired lease.
    row = db.execute("""UPDATE v6.sys_capture_checkpoint SET updated_at=clock_timestamp(), """ + assignments + """
        WHERE store_id=%s AND task_key=%s AND status='running' AND lease_id=%s AND lease_until>clock_timestamp()
          AND (phase<>'intraday' OR report_date=(clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date)
        RETURNING lease_until,page_no,next_offset,expected_rows""",
        (*params, lease.store_id, lease.task_key, lease.lease_id)).fetchone()
    if row is None:
        raise LeaseLost("lease_lost")
    return row


def renew(db, lease, *, lease_seconds=180):
    with db.transaction():
        current = _owner(db, lease)
        row = _update(db, lease, "lease_until=clock_timestamp()+make_interval(secs=>%s)", (seconds(lease_seconds),))
        return replace(current, lease_until=row[0])


def checkpoint(db, lease, *, page, offset, page_sha256, total=None):
    """Call only after the raw page is durable. offset is the NEXT row offset."""
    require(type(page) is int and page > 0 and type(offset) is int and offset >= 0, "invalid_page")
    require(total is None or type(total) is int and total >= 0, "invalid_total")
    require(isinstance(page_sha256, str) and HASH.fullmatch(page_sha256), "invalid_page_digest")
    with db.transaction():
        current = _owner(db, lease)
        identity = (lease.store_id, lease.task_key, lease.run_id, page)
        if page <= current.page:
            existing = db.execute("""SELECT next_offset,expected_rows,page_sha256 FROM v6.sys_capture_page
                WHERE store_id=%s AND task_key=%s AND run_id=%s AND page_no=%s""", identity).fetchone()
            if existing != (offset, total, page_sha256):
                raise PageDrift("page_changed")
            return current
        if (page != current.page + 1 or (offset <= current.offset and not (page == 1 and offset == total == 0))
                or (current.total is not None and current.total != total)
                or (total is not None and offset > total)):
            raise PageDrift("pagination_drift")
        db.execute("""INSERT INTO v6.sys_capture_page
            (store_id,task_key,run_id,page_no,next_offset,expected_rows,page_sha256)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""", (*identity, offset, total, page_sha256))
        _update(db, lease, "page_no=%s,next_offset=%s,expected_rows=%s", (page, offset, total))
        return replace(current, page=page, offset=offset, total=total)


def finish(db, lease, batch_id):
    """Commit only a verified, same-store/scope/day batch. Safe inside a wider publication transaction."""
    require(isinstance(batch_id, str) and HASH.fullmatch(batch_id), "invalid_batch_id")
    with db.transaction():
        current = _owner(db, lease)
        batch = db.execute("""SELECT state,page_count,received_rows,expected_rows FROM v6.sys_batch
            WHERE batch_id=%s AND store_id=%s AND endpoint=%s AND scope_id=%s
              AND first_day=%s AND last_day=%s AND verified_at IS NOT NULL
              AND state IN ('checked','captured','empty') FOR SHARE""",
            (batch_id, lease.store_id, lease.endpoint, lease.scope_id, lease.report_date, lease.report_date)).fetchone()
        require(batch, "batch_not_verified_for_task")
        state, pages, rows, expected = batch
        require(expected is None or expected == rows, "incomplete_batch")
        if current.page:
            require(pages == current.page and rows == current.offset
                    and (current.total is None or rows == current.total), "incomplete_checkpoint")
            matching = db.execute("""SELECT count(*) FROM v6.sys_capture_page p JOIN v6.ods_response o
                ON o.page_no=p.page_no AND o.body_sha256=p.page_sha256 AND o.batch_id=%s
                WHERE p.store_id=%s AND p.task_key=%s AND p.run_id=%s""",
                (batch_id, lease.store_id, lease.task_key, lease.run_id)).fetchone()[0]
            require(matching == pages, "page_receipt_mismatch")
        status = "checked" if state == "checked" else "captured"
        _update(db, lease, """status=%s,last_batch=%s,last_error=NULL,completed_at=clock_timestamp(),
                   lease_id=NULL,lease_until=NULL""", (status, batch_id))
        return status


def retry_delay(attempt, retry_after=0):
    require(type(attempt) is int and attempt > 0 and type(retry_after) in (int, float)
            and math.isfinite(retry_after) and 0 <= retry_after <= 604800, "invalid_retry")
    return max(math.ceil(retry_after), min(1800, 5 * 2 ** min(attempt - 1, 9)))


def fail(db, lease, reason, *, retry_after=0, max_attempts=8, restart_pages=False):
    """Never persist exception text. Authentication failures pause this endpoint only."""
    code = reason if isinstance(reason, str) and reason in REASONS else "unknown"
    require(type(restart_pages) is bool and (not restart_pages or
            (code=="incomplete" and lease.endpoint==PERFORMANCE and lease.phase in ("intraday","manual"))),
            "invalid_page_restart")
    require(type(max_attempts) is int and max_attempts > 0, "invalid_attempt_limit")
    delay = 0 if code in PAUSE else retry_delay(lease.attempt, retry_after)
    status = "failed" if lease.attempt >= max_attempts and code not in PAUSE else "retry"
    with db.transaction():
        _owner(db, lease)
        if code in PAUSE or code == "rate_limit":
            db.execute("""INSERT INTO v6.sys_capture_gate AS g(store_id,endpoint,paused,not_before,reason)
                VALUES (%s,%s,%s,clock_timestamp()+make_interval(secs=>%s),%s)
                ON CONFLICT(store_id,endpoint) DO UPDATE SET paused=g.paused OR excluded.paused,
                    not_before=greatest(g.not_before,excluded.not_before),
                    reason=CASE WHEN g.paused THEN g.reason ELSE excluded.reason END""",
                (lease.store_id, lease.endpoint, code in PAUSE, delay, code))
        # Keep the original pages under their immutable run_id. Only the retry
        # cursor changes so an unusable zero-row observation cannot be replayed.
        reset = ",run_id=gen_random_uuid(),page_no=0,next_offset=0,expected_rows=NULL" if (
            code == "pagination_drift" or restart_pages) else ""
        _update(db, lease, """status=%s,last_error=%s,lease_id=NULL,lease_until=NULL,
                not_before=clock_timestamp()+make_interval(secs=>%s)""" + reset, (status, code, delay))
    return status


def resume(db, store_id, endpoint):
    """Operator-only hook after resolving a permission issue. Never clear a rate cooldown."""
    with db.transaction():
        return db.execute("""UPDATE v6.sys_capture_gate SET paused=false,reason=NULL
            WHERE store_id=%s AND endpoint=%s AND paused""", (store_id, endpoint)).rowcount


def reserve(db, lease, *, store_limit, endpoint_limit, window_seconds=60):
    """Consume one permit across BOTH sliding limits, or return wait seconds without spending."""
    seconds(window_seconds)
    require(all(type(n) is int and n > 0 for n in (store_limit, endpoint_limit)), "invalid_request_budget")
    with db.transaction():
        _owner(db, lease)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("v6:budget:" + lease.store_id,))
        gate = db.execute("""SELECT paused,not_before FROM v6.sys_capture_gate
            WHERE store_id=%s AND endpoint=%s FOR SHARE""", (lease.store_id, lease.endpoint)).fetchone()
        if gate and gate[0]:
            raise GatePaused("endpoint_paused")
        now = db.execute("SELECT clock_timestamp()").fetchone()[0]
        window = timedelta(seconds=window_seconds)
        cutoff = now - window
        # Nth most recent request expires when a new call fits under a limit of N.
        last = db.execute("""SELECT max(used_at) FROM (
            (SELECT used_at FROM v6.sys_capture_request WHERE store_id=%s AND used_at>%s
             ORDER BY used_at DESC LIMIT 1 OFFSET %s)
            UNION ALL
            (SELECT used_at FROM v6.sys_capture_request WHERE store_id=%s AND endpoint=%s AND used_at>%s
             ORDER BY used_at DESC LIMIT 1 OFFSET %s)
            ) AS recent""",
            (lease.store_id, cutoff, store_limit-1, lease.store_id, lease.endpoint, cutoff, endpoint_limit-1)).fetchone()[0]
        allow_at = max(gate[1] if gate else now, last + window if last else now)
        _owner(db, lease)
        if allow_at > now:
            return math.ceil((allow_at - now).total_seconds())
        db.execute("""INSERT INTO v6.sys_capture_request(store_id,endpoint,task_key,used_at)
                      VALUES (%s,%s,%s,clock_timestamp())""", (lease.store_id, lease.endpoint, lease.task_key))
        return 0


def busy_endpoints(db,store_id,limit):
    """Advisory only, never grants a permit or changes the shared sliding window."""
    require(type(limit) is int and 0<limit<=6,"invalid_request_budget")
    rows=db.execute("""SELECT endpoint FROM v6.sys_capture_request
          WHERE store_id=%s AND used_at>statement_timestamp()-interval '60 seconds'
          GROUP BY endpoint HAVING count(*)>=%s
          UNION SELECT endpoint FROM v6.sys_capture_gate
          WHERE store_id=%s AND (paused OR not_before>statement_timestamp())""",
          (store_id,limit,store_id))
    return {ep for ep, in rows}


def retire(db, store_id, *, limit=500):
    """Close obsolete queue records for monitoring. Fences already block every stale write."""
    require(type(limit) is int and 1 <= limit <= 10000, "invalid_limit")
    with db.transaction():
        return db.execute("""WITH stale AS (
            SELECT q.store_id,q.task_key,CASE WHEN q.phase='intraday' AND
                q.report_date<(statement_timestamp() AT TIME ZONE 'America/Los_Angeles')::date
                THEN 'day_closed' ELSE 'superseded' END AS reason
            FROM v6.sys_capture_checkpoint q LEFT JOIN v6.sys_capture_fence f
              USING(store_id,endpoint,scope_id,report_date)
            WHERE q.store_id=%s AND q.scope_id IS NOT NULL AND q.status IN ('pending','running','retry')
              AND (f.slot>q.slot OR q.phase='intraday' AND
                   q.report_date<(statement_timestamp() AT TIME ZONE 'America/Los_Angeles')::date)
            LIMIT %s FOR UPDATE OF q SKIP LOCKED
        ) UPDATE v6.sys_capture_checkpoint c SET status='failed',last_error=s.reason,
            lease_id=NULL,lease_until=NULL,updated_at=clock_timestamp()
            FROM stale s WHERE c.store_id=s.store_id AND c.task_key=s.task_key""", (store_id, limit)).rowcount


def status(db, store_id, task_key):
    """No raw provider text, credentials, worker tokens or signed cursors leave this interface."""
    row = db.execute("""SELECT q.status,q.report_date,q.phase,q.slot,q.attempt,q.last_error,q.last_batch,
            q.page_no,q.next_offset,q.expected_rows,q.not_before,q.lease_until,q.completed_at,
            coalesce(g.paused,false),g.not_before,
            f.slot>q.slot,q.phase='intraday' AND q.report_date<(clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date
        FROM v6.sys_capture_checkpoint q LEFT JOIN v6.sys_capture_gate g USING(store_id,endpoint)
        LEFT JOIN v6.sys_capture_fence f USING(store_id,endpoint,scope_id,report_date)
        WHERE q.store_id=%s AND q.task_key=%s AND q.scope_id IS NOT NULL""", (store_id, task_key)).fetchone()
    if not row:
        return None
    fields = ("status", "report_date", "phase", "slot", "attempt", "reason", "batch_id", "page",
              "offset", "total", "not_before", "lease_until", "completed_at", "paused", "gate_until")
    result = dict(zip(fields, row))
    if result["reason"] not in REASONS:
        result["reason"] = None
    if row[0] in ("running", "pending", "retry") and (row[-2] or row[-1]):
        result.update(status="failed", reason="day_closed" if row[-1] else "superseded")
    return result
