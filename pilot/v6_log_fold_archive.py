"""Read back the two quarantined SP campaign runs of 26 Oct – 1 Nov 2026.

This verifies the archived occurrence counts, not a published timestamped
timeline. No request, claim, cursor reset, projection or publication is made.
The returned Page objects are private evidence. Expose only summary and pin.
"""
from dataclasses import dataclass, field
from datetime import datetime

from psycopg.pq import TransactionStatus

import lx_collect as collect
from lx_contract import V3_SHA256, V3_VERSION
import v6_context
import v6_focus as focus
import v6_focus_log_gaps as gaps
import v6_log_fold_prefix as fold
import v6_log_partial_review as partial
import v6_log_span as span
import v6_log_span_replay as replay
from v6_metrics import InvalidEvidence, PT, instant
from v6_queue import Task
from v6_release import days, require
import v6_schedule as live
from v6_store import Page, canonical, digest, inspect_batch


FIRST, LAST = fold.FIRST, fold.LAST
_DAILY = dict(zip(days(FIRST, LAST), (1105, 1100, 1068, 1060, 1039, 1064, 1283), strict=True))
_TOTAL = sum(_DAILY.values())
_CHECKPOINT = """
    SELECT q.run_id::text,q.updated_at,q.attempt,q.page_no,q.next_offset,q.expected_rows
    FROM v6.sys_capture_checkpoint q JOIN v6.sys_capture_fence f
      USING(store_id,endpoint,scope_id,report_date,slot,task_key)
    WHERE q.store_id=%s AND q.task_key=%s AND q.endpoint=%s AND q.scope_id=%s
      AND q.report_date=%s AND q.slot=%s AND q.phase='manual' AND q.status='failed'
      AND q.last_error='validation' AND q.last_batch IS NULL AND q.completed_at IS NULL
      AND q.lease_id IS NULL AND q.lease_until IS NULL AND q.run_id IS NOT NULL
      AND q.updated_at<=statement_timestamp()
"""
_CALLS = """
    SELECT used_at,endpoint FROM v6.sys_capture_request
    WHERE store_id=%s AND task_key=%s ORDER BY used_at
"""
_LAYOUT = """
    SELECT p.run_id::text,p.page_no,p.next_offset,p.expected_rows,p.committed_at,i.meta->>'observed'
    FROM v6.sys_capture_page p LEFT JOIN v6.sys_product_inflight i
      USING(store_id,task_key,run_id,page_no)
    WHERE p.store_id=%s AND p.task_key=%s ORDER BY p.committed_at,p.page_no
"""


@dataclass(frozen=True)
class Archive:
    pin: str
    summary: dict
    pages: tuple[Page, ...] = field(repr=False)
    task: Task
    run: str
    updated: datetime


def _chain(db, task, lock):
    args = task.store_id, task.task_key, task.endpoint, task.scope_id, task.report_date, task.slot
    records = db.execute(_CHECKPOINT + (" FOR UPDATE OF q,f NOWAIT" if lock else ""), args).fetchall()
    require(len(records) == 1, "fold_checkpoint_unavailable")
    run, updated, attempt, count, offset, total = records[0]
    require(run and (attempt, count, offset, total) == (2, 8, _TOTAL, _TOTAL),
            "invalid_manual_checkpoint")
    permits = db.execute(_CALLS, args[:2]).fetchall()
    calls = [at for at, endpoint in permits if endpoint == task.endpoint]
    require(len(calls) == len(permits) == 15 and task.slot <= calls[0] < calls[-1] <= updated
            and all(a < b for a, b in zip(calls, calls[1:])), "invalid_request_history")
    rows = db.execute(_LAYOUT, args[:2]).fetchall()
    require(len(rows) == 14 and rows[0][0] and rows[0][0] != run, "invalid_partial_chain")
    previous = rows[0][0]
    # The failed seventh fetch has a permit but no committed page. It is
    # the upper bound for validating the prefix, not an invented finish time.
    for i, (owner, no, through, declared, committed, observed) in enumerate(rows):
        first = i < 6
        index = i if first else i + 1
        end = calls[index + 1] if index + 1 < len(calls) else updated
        require(owner == (previous if first else run) and no == (i + 1 if first else i - 5)
                and declared == _TOTAL and through == min(no * span._SIZE, _TOTAL),
                "invalid_partial_chain")
        require(calls[index] <= instant(observed) <= committed <= end, "invalid_request_history")
    return run, updated, previous, calls[6]


def _summary(job, prefix, pages):
    require(len(pages) == 8 and all(p.path == ("data",) and not p.extracted
            and p.observed > prefix.updated and p.observed.astimezone(PT).date() ==
            pages[0].observed.astimezone(PT).date() and len(p.data) == (1000 if no < 8 else 719)
            for no, p in enumerate(pages, 1)), "invalid_span_receipt")
    scope, start, end, count, state, issues = inspect_batch(pages, job.sid, version=V3_VERSION)
    require((start, end, count, state) == (FIRST, LAST, _TOTAL, "captured")
            and not issues["blocking"] and digest(canonical(scope)) == live._scope(job),
            "invalid_span_receipt")
    observed, daily, ambiguous = fold._observations(job, pages)
    require(observed.total() == _TOTAL and prefix.events <= observed, "partial_events_missing")
    require(dict(daily) == _DAILY and dict(ambiguous) == {LAST: 6}, "changed_fold_evidence")
    return dict(rows=daily.total(), prefix_rows=prefix.rows, ambiguous=ambiguous.total(),
                days={str(d): daily[d] for d in _DAILY},
                ambiguous_days={str(LAST): ambiguous[LAST]}, publication=False)


def _verify(db, ctx, profile, policy, lock):
    require(focus.independent() and ctx.get("release_kind") == "focus" and ctx["stage"] == "preview"
            and ctx["scope_id"] == focus.data_scope(ctx["sid"])
            and ctx == v6_context.current(db) and policy.profile == profile
            and policy.ads == (1,) and not policy.hourly and policy.max_pages >= 8,
            "invalid_history_binding")
    job = replay._job(ctx, profile, FIRST, LAST, "campaigns")
    task = span.task(ctx, job)
    span._allowed(db, ctx, task, job)
    gaps._dictionary(db)
    run, updated, previous, boundary = _chain(db, task, lock)
    prefix = partial._read(db, task, job, policy, previous, boundary, 6, 6000, _TOTAL)
    require(fold.eligible(job, prefix), "invalid_partial_chain")
    pages, wire = replay._wire(db, task, job, run, 8, _TOTAL, updated, policy)
    summary = _summary(job, prefix, pages)
    # Separate an immutable archive identity from the caller's release-specific
    # approval. Recompute both page-chain digests on every read.
    pin = digest(canonical(["sp-campaign-fold/1", V3_SHA256, ctx["scope_id"], task.task_key,
                            previous, prefix.signature, run, updated.isoformat(), wire, summary]))
    return Archive(pin, summary, pages, task, run, updated)


def verify_archive(db, ctx, profile, policy, *, lock=False):
    """Verify only the bound failed campaign task. No credentials or HTTP required.

    An idle connection gets a repeatable read-only snapshot. A caller asking
    for row locks must own the surrounding transaction, including its lifetime.
    """
    try:
        state = db.info.transaction_status
        require(type(lock) is bool and state in (TransactionStatus.IDLE, TransactionStatus.INTRANS)
                and (not lock or state == TransactionStatus.INTRANS), "invalid_fold_transaction")
        if state == TransactionStatus.IDLE:
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                return _verify(db, ctx, profile, policy, False)
        if not lock:
            require(db.execute("SELECT current_setting('transaction_isolation')").fetchone()[0]
                    in ("repeatable read", "serializable"), "invalid_fold_transaction")
        return _verify(db, ctx, profile, policy, lock)
    except InvalidEvidence:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, ArithmeticError,
            RecursionError, OSError, collect.CaptureError):
        raise InvalidEvidence("invalid_fold_archive") from None
