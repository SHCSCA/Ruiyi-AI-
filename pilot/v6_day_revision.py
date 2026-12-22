"""Queue one fresh pair for yesterday after an independent control disagrees.

Only the bound test preview is eligible. This module never contacts Lingxing,
publishes a release, copies the control as a fact, or repairs an old task.
"""
from datetime import timedelta
import os

import v6_queue as queue
from v6_context import current
from v6_deployment import DATABASE, DEPLOYMENT, ENV, STORE
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds
from v6_periods import task as control_task
from v6_reconcile import (DAILY_COMPARISON, DAILY_FIELDS, _daily_sources, _placeholder_count,
                          daily_result_fields_valid, daily_rows, differences)
from v6_release import require
from v6_store import canonical, digest


def _ready(db, control, task):
    # The late observation uses a separate control scope. The new capture
    # uses the product scope. Never reset an earlier manual, retry or failure.
    return db.execute("""SELECT c.last_batch,c.completed_at FROM v6.sys_capture_checkpoint c
        WHERE c.store_id=%s AND c.endpoint=%s AND c.report_date=%s
          AND c.scope_id=%s AND c.task_key=%s AND c.slot=%s
          AND c.phase='manual' AND c.status='captured' AND c.last_error IS NULL
          AND c.completed_at BETWEEN c.slot AND statement_timestamp()
          AND NOT EXISTS (SELECT FROM v6.sys_capture_gate g WHERE g.store_id=c.store_id
            AND g.endpoint=c.endpoint AND (g.paused OR g.not_before>statement_timestamp()))
          AND NOT EXISTS (SELECT FROM v6.sys_capture_checkpoint q WHERE q.store_id=c.store_id
            AND q.endpoint=c.endpoint AND q.scope_id=%s AND
               (q.status='running' OR (q.report_date=c.report_date AND
                  (q.phase='manual' OR q.status IN ('pending','retry','failed') OR q.slot>=c.slot))))
          AND NOT EXISTS (SELECT FROM v6.sys_capture_fence f WHERE f.store_id=c.store_id
            AND f.endpoint=c.endpoint AND f.scope_id=%s AND f.report_date=c.report_date
            AND f.slot>=c.slot)""",
        (control.store_id,PERFORMANCE,control.report_date,control.scope_id,control.task_key,
         control.slot,task.scope_id,task.scope_id)).fetchone()


def _confirmed(db, ctx, control, right, completed):
    day,store,scope = control.report_date,ctx['store_id'],ctx['scope_id']
    left = ctx['batches'][day]
    if left == right or not isinstance(right,str) or not queue.HASH.fullmatch(right):
        return False
    # A later unrelated intraday release must not invalidate a fresh control.
    # Anchor its first page to the first closed publication of this exact batch.
    row = db.execute("""WITH latest AS (
          SELECT c.* FROM v6.sys_reconciliation c
          WHERE c.store_id=%s AND c.scope_id=%s AND c.kind='daily_recheck_v1'
            AND c.first_day=%s AND c.last_day=c.first_day
            AND %s::text IN (c.inputs->>'left',c.inputs->>'right')
            AND (c.inputs->>'stage' IS NULL OR c.inputs->>'stage'='preview')
          ORDER BY c.checked_at DESC,c.check_id DESC LIMIT 1)
        SELECT c.check_id,c.inputs,c.results,a.scope,b.scope FROM latest c
        JOIN v6.sys_batch a ON a.batch_id=c.inputs->>'left'
        JOIN v6.sys_batch b ON b.batch_id=c.inputs->>'right'
        WHERE c.outcome='different' AND a.batch_id=%s AND b.batch_id=%s
          AND a.sid=%s AND b.sid=a.sid AND a.scope_id=c.scope_id AND b.scope_id=c.scope_id
          AND a.verified_at<=b.received_at AND b.verified_at<=c.checked_at AND c.checked_at<=%s
          AND (SELECT min(o.observed_at) FROM v6.ods_response o WHERE o.batch_id=b.batch_id) >
              (SELECT min(r.published_at) FROM v6.sys_release_day d
               JOIN v6.sys_release r USING(release_id,store_id,scope_id)
               JOIN v6.sys_release_proof p USING(release_id)
               WHERE d.store_id=c.store_id AND d.scope_id=c.scope_id AND d.report_date=c.first_day
                 AND d.batch_id=a.batch_id AND p.stage='preview' AND p.last_closed>=d.report_date
                 AND r.published_at>=a.verified_at AND r.release_id<=%s)
          AND NOT EXISTS (SELECT FROM v6.ods_response o WHERE o.batch_id=b.batch_id
                          AND o.observed_at<%s)""",
        (store,scope,day,left,left,right,ctx['sid'],completed,ctx['release_id'],control.slot)).fetchone()
    if not row:
        return False
    check,inputs,result,lscope,rscope = row
    identity = [store,scope,'daily_recheck_v1',str(day),str(day),inputs,DAILY_COMPARISON]
    if (inputs!={'left':left,'right':right} or check!=digest(canonical(identity))
            or lscope!=rscope or digest(canonical(lscope))!=scope
            or not daily_result_fields_valid(result,require_original=True)
            or type(result.get('difference_count')) is not int or result['difference_count']<=0):
        return False
    sid_scope,report,originals,sources = _daily_sources(db,store,left,right)
    if (sid_scope,report,originals)!=(scope,day,True):
        return False
    a,b = (daily_rows(db,store,scope,day,bid) for bid in (left,right))
    placeholders = dict(left=_placeholder_count(*sources[left],len(a)),
                        right=_placeholder_count(*sources[right],len(b)))
    diff = list(differences(a,b))
    if placeholders['left']!=placeholders['right']:
        diff.insert(0,dict(asin='-',field='presence',left=bool(placeholders['left']),
                           right=bool(placeholders['right'])))
    return (result.get('rows')==len(a) and result['placeholder_rows']==placeholders
            and len(diff)==result['difference_count'] and diff==result.get('differences')
            and any(d['field'] in DAILY_FIELDS for d in diff))


def enqueue_if_due(db, ctx):
    """Return a receipt only for a new queue insertion. Caller supplies an idle PG session."""
    if (os.environ.get(ENV)!=DEPLOYMENT or db.info.dbname!=DATABASE
            or ctx.get('stage')!='preview' or ctx.get('store_id','').lower()!=STORE):
        return None
    today = db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT).date()
    day = today - timedelta(days=1)
    control = control_task(ctx,day,1)
    task = queue.Task(ctx['store_id'],PERFORMANCE,ctx['scope_id'],day,'manual',control.slot)
    if not _ready(db,control,task):
        return None
    with db.transaction():
        if db.execute("SHOW transaction_isolation").fetchone()!=('read committed',):
            return None
        lock = canonical(['v6-release',task.store_id,task.scope_id,'preview'])
        if db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(lock,)).fetchone()!=(True,):
            return None
        try:
            queue.guard_writes(db)
            live = current(db)
            if (any(live[k]!=ctx[k] for k in ('store_id','scope_id','sid','stage'))
                    or live['closed_through']!=day):
                return None
            late = _ready(db,control,task)
            if not late or not _confirmed(db,live,control,*late):
                return None
        except InvalidEvidence:
            return None
        require(queue.enqueue(db,task)==task.task_key,'wrong_queue_key')
        saved = db.execute("""SELECT phase,status,slot,not_before,attempt,last_batch,lease_id
            FROM v6.sys_capture_checkpoint WHERE store_id=%s AND task_key=%s""",
            (task.store_id,task.task_key)).fetchone()
        require(saved==('manual','pending',task.slot,task.slot,0,None,None),'queue_readback_failed')
        require(db.execute("SELECT clock_timestamp()").fetchone()[0]<bounds(today)[1],
                'business_day_changed')
    return dict(status='enqueued',phase='manual',task=task.task_key,day=str(day),
                release=live['release_id'],published=False)
