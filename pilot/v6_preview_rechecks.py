"""Optional rolling checks in the restored preview. No provider or credential handling."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

import v6_queue as queue
from v6_context import current
from v6_metrics import PERFORMANCE, PT, bounds
from v6_reconcile import daily_result_fields_valid
from v6_release import require
from v6_store import canonical

DAY = timedelta(days=1)


@dataclass(frozen=True)
class Schedule:
    task: queue.Task | None = None
    checked: int = 0
    remaining: int = 0


def _completed(db, ctx, tasks):
    """A matching queue key alone cannot prove a publication (it even omits phase)."""
    if not tasks:
        return {}
    indexed = {t.task_key:t for t in tasks}
    rows = db.execute("""
        SELECT q.task_key,q.phase,q.report_date,q.slot,q.status,q.last_batch,
               p.release_id,p.previous_id,r.published_at,prior.batch_id,c.results
        FROM v6.sys_capture_checkpoint q
        LEFT JOIN v6.sys_release_proof p ON p.task_key=q.task_key AND p.stage='preview'
             AND p.reason=q.phase AND p.changed_on=ARRAY[q.report_date]
        LEFT JOIN v6.sys_release r ON r.release_id=p.release_id
             AND r.store_id=q.store_id AND r.scope_id=q.scope_id
        LEFT JOIN v6.sys_release_day chosen ON chosen.release_id=p.release_id
             AND chosen.store_id=q.store_id AND chosen.scope_id=q.scope_id
             AND chosen.report_date=q.report_date AND chosen.batch_id=q.last_batch
        LEFT JOIN v6.sys_release_day prior ON prior.release_id=p.previous_id
             AND prior.store_id=chosen.store_id AND prior.scope_id=chosen.scope_id
             AND prior.report_date=chosen.report_date
        LEFT JOIN v6.sys_reconciliation c ON c.check_id=ANY(p.check_ids)
             AND c.store_id=q.store_id AND c.scope_id=q.scope_id AND c.kind='daily_recheck_v1'
             AND c.first_day=q.report_date AND c.last_day=q.report_date
             AND c.inputs->>'left'=q.last_batch AND c.inputs->>'right'<>q.last_batch
             AND c.outcome='matched' AND c.checked_at BETWEEN q.slot AND r.published_at
             AND (SELECT count(*)=2 FROM v6.sys_batch b
                  WHERE b.batch_id IN (q.last_batch,c.inputs->>'right')
                    AND b.store_id=q.store_id AND b.scope_id=q.scope_id AND b.sid=%s AND b.endpoint=q.endpoint
                    AND b.first_day=q.report_date AND b.last_day=q.report_date
                    AND b.source_kind='response' AND b.state='checked' AND b.currency='USD'
                    AND b.received_at BETWEEN q.slot AND b.verified_at AND b.verified_at<=c.checked_at)
        WHERE q.store_id=%s AND q.scope_id=%s AND q.endpoint=%s AND q.task_key=ANY(%s)""",
        (ctx["sid"],ctx["store_id"],ctx["scope_id"],PERFORMANCE,list(indexed))).fetchall()
    completed = {}
    for key,phase,day,slot,status,batch,release,prior,published,old,result in rows:
        t = indexed.get(key)
        require(t and key not in completed and (phase,day,slot)==(t.phase,t.report_date,t.slot)
                and status=="checked" and batch==ctx["batches"][day] and old and old!=batch
                and prior and release and prior<release<=ctx["release_id"]
                and published and slot<=published<=ctx["published"]
                and published.astimezone(PT).date()==slot.astimezone(PT).date()
                and daily_result_fields_valid(result,require_original=True)
                and result.get("rows",0)>0 and result.get("difference_count")==0
                and result.get("differences")==[], "unproven_rolling_checkpoint")
        completed[key] = (prior,release,old)
    return completed


def schedule(db, ctx, now, days):
    """Use this PT day's canonical slots only. Offline gaps and first closes stay with the observer."""
    require(days in (14,60) and ctx["stage"]=="preview", "invalid_recheck_window")
    today = now.astimezone(PT).date()
    require(ctx["closed_through"]==today-DAY and ctx["published"]<=now,
            "close_previous_day_first")
    tasks = [task for task in queue.plan(ctx["store_id"],PERFORMANCE,ctx["scope_id"],now,
             history_days=days,include_today=False,first_unclosed=today)
             if task.phase in ("rolling14","rolling60") and task.report_date in ctx["batches"]]
    due = [t for t in tasks if t.slot<=now]
    checked = _completed(db,ctx,due)
    return Schedule(next((t for t in due if t.task_key not in checked),None),
                    len(checked),len(tasks)-len(checked))


@contextmanager
def pinned(db, ctx):
    """Use the publisher's lock keys on this same autocommit connection across one capture.

    Session locks allow the existing worker to commit receipts, failure and lease progress
    separately. Never keep an SQL transaction open during a relay request.
    """
    require(ctx["stage"]=="preview" and db.autocommit, "isolated_previews_required")
    acquired = []
    try:
        for stage in ("preview","verified"):
            key = canonical(["v6-release",ctx["store_id"],ctx["scope_id"],stage])
            require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                               (key,)).fetchone()==(True,), "publication_busy")
            acquired.append(key)
        yield
    finally:
        for key in reversed(acquired):
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                               (key,)).fetchone()==(True,), "publication_lock_lost")


def enqueue(db, ctx, task, days, check_queue):
    """Inside pinned() and a short transaction. No pre-enqueueing of the rest of the day."""
    queue.guard_writes(db)
    check_queue(db,ctx)
    now = db.execute("SELECT clock_timestamp()").fetchone()[0]
    require(current(db)==ctx and ctx["intraday"] and ctx["last"]==now.astimezone(PT).date()
            and schedule(db,ctx,now,days).task==task, "rolling_plan_changed")
    require(not db.execute("""SELECT EXISTS(SELECT FROM v6.sys_release_proof WHERE stage='verified')
          OR EXISTS(SELECT FROM v6.sys_capture_fence WHERE store_id=%s AND endpoint=%s
              AND scope_id=%s AND report_date=%s AND slot>=%s)""",
          (task.store_id,task.endpoint,task.scope_id,task.report_date,task.slot)).fetchone()[0],
          "rolling_publication_conflict")
    require(queue.enqueue(db,task)==task.task_key, "wrong_queue_key")
    row=db.execute("""SELECT phase,status,slot,not_before,attempt,lease_id,last_batch,task_key
        FROM v6.sys_capture_checkpoint WHERE store_id=%s AND endpoint=%s AND scope_id=%s
              AND report_date=%s AND slot=%s""",
        (task.store_id,task.endpoint,task.scope_id,task.report_date,task.slot)).fetchone()
    require(row==(task.phase,"pending",task.slot,task.slot,0,None,None,task.task_key),
            "queue_readback_failed")
    return dict(task=task.task_key,report_date=str(task.report_date))


def verify(db, before, after, task, outcome):
    day = task.report_date
    batch = outcome.get("new_batch")
    require(all(before[k]==after[k] for k in ("store_id","scope_id","sid","stage","first","last",
                                             "closed_through","intraday"))
            and day in before["batches"] and day<=before["closed_through"]
            and before["release_id"]<after["release_id"]==outcome.get("release")
            and outcome.get("phase")==task.phase and outcome.get("stage")=="preview"
            and batch and batch!=before["batches"][day]
            and after["batches"]=={**before["batches"],day:batch}, "rolling_manifest_mismatch")
    proof = _completed(db,after,[task]).get(task.task_key)
    require(proof==(before["release_id"],after["release_id"],before["batches"][day]),
            "rolling_publication_mismatch")
