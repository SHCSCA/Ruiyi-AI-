"""Revalidate a single failed adjacent-day collection. Never change its verdict or run ID."""
from dataclasses import dataclass
from datetime import timedelta
import gzip
import hashlib

from v6_metrics import PERFORMANCE, VERSION
from v6_queue import Task
from v6_product_history import _task
from v6_release import require
from v6_store import Page, canonical, contract, digest, inspect_batch, verify_pages


@dataclass(frozen=True)
class Pending:
    task: Task
    batch: str
    attempt: int
    rows: int


def _restore(staged, *, pages, total, ctx, task):
    require(pages>0 and total>0 and len(staged)==pages,"missing_staged_page")
    offset=0
    originals=[]
    for no,(n,meta,zipped,zsha,offset_after,expected,sha) in enumerate(staged,1):
        require(no==n and isinstance(meta,dict) and no==meta.get("page") and meta.get("sha256")==sha and
                hashlib.sha256(zipped).digest()==zsha and expected==total==meta.get("total")
                and meta.get("endpoint")==PERFORMANCE,"resume_page_mismatch")
        page=Page.parse(meta,gzip.decompress(zipped))
        offset+=len(page.data)
        require(offset_after==offset and not page.extracted and page.observed>=task.slot,
                "resume_offset_mismatch")
        originals.append(page)
    scope,first,last,count,state,_=inspect_batch(originals,ctx["sid"])
    require(first==last==task.report_date and digest(canonical(scope))==ctx["scope_id"]
            and count==offset==total and state=="captured","invalid_resume_receipts")
    bid=digest(canonical([ctx["store_id"],PERFORMANCE,ctx["scope_id"],VERSION+"+"+contract.VERSION,
        [[p.meta["request"],p.observed.isoformat(),p.meta["sha256"],p.meta["total"],
          p.meta.get("capture_state")] for p in originals]]))
    return bid,originals


def inspect(db,ctx,plan):
    day=ctx["first"]-timedelta(days=1)
    require(ctx["stage"]=="preview" and ctx["intraday"] and ctx["closed_through"]==ctx["last"]-timedelta(days=1)
            and plan["release_id"]==ctx["release_id"] and plan["candidate_day"]==str(day)
            and set(plan["blockers"])=={"existing_task","day_fenced"} and not plan["can_enqueue"]
            and plan["missing_days"]>0,"invalid_resume_plan")
    task=_task(ctx,day)
    rows=db.execute("""SELECT q.task_key,q.report_date,q.scope_id,q.phase,q.slot,q.attempt,
           q.status,q.last_error,q.not_before<=statement_timestamp(),q.lease_id IS NULL AND q.lease_until IS NULL,
           q.last_batch IS NULL AND q.completed_at IS NULL,q.page_no,q.next_offset,q.expected_rows,q.run_id,
           f.task_key=q.task_key AND f.slot=q.slot,
           NOT EXISTS (SELECT FROM v6.sys_capture_gate g WHERE g.store_id=q.store_id AND g.endpoint=q.endpoint
                        AND (g.paused OR g.not_before>statement_timestamp()))
        FROM v6.sys_capture_checkpoint q LEFT JOIN v6.sys_capture_fence f
          USING(store_id,endpoint,scope_id,report_date)
        WHERE q.store_id=%s AND q.endpoint=%s AND
          (q.status NOT IN ('checked','captured') OR q.report_date=%s AND q.scope_id=%s)""",
        (ctx["store_id"],PERFORMANCE,day,ctx["scope_id"])).fetchall()
    require(len(rows)==1,"conflicting_task_or_gate")
    key,report,scope,phase,slot,attempt,status,reason,due,idle,open_task,pages,offset,total,run,owner,clear=rows[0]
    require((key,report,scope,phase,slot)==(task.task_key,day,task.scope_id,"manual",task.slot)
            and status=="retry" and reason in ("upstream","network") and 0<attempt<8
            and due and idle and open_task and owner and clear and run and offset==total and total,
            "unproven_retry")
    staged=db.execute("""SELECT s.page_no,s.meta,s.body_gzip,s.compressed_sha256,p.next_offset,p.expected_rows,p.page_sha256
        FROM v6.sys_product_inflight s FULL JOIN v6.sys_capture_page p USING(store_id,task_key,run_id,page_no)
        WHERE store_id=%s AND task_key=%s AND run_id=%s ORDER BY page_no""",
        (ctx["store_id"],key,run)).fetchall()
    bid,originals=_restore(staged,pages=pages,total=total,ctx=ctx,task=task)
    match=db.execute("""SELECT count(*)=1 FROM v6.sys_batch WHERE batch_id=%s AND store_id=%s AND sid=%s
         AND scope_id=%s AND first_day=%s AND last_day=%s AND endpoint=%s AND currency='USD'
         AND state='checked' AND source_kind='response' AND page_count=%s
         AND expected_rows=received_rows AND received_rows=%s AND issues->'blocking'='[]'::jsonb
         AND received_at<=verified_at AND verified_at<=statement_timestamp()""",
         (bid,ctx["store_id"],ctx["sid"],ctx["scope_id"],day,day,PERFORMANCE,pages,total)).fetchone()
    require(match==(True,),"missing_first_receipt")
    verify_pages(db,bid,originals)
    return Pending(task,bid,attempt,total)


def verify(db,pending,before,after,outcome):
    t=pending.task
    require(outcome.get("task")==t.task_key and outcome.get("attempt")==pending.attempt+1
            and outcome.get("phase")==t.phase and outcome.get("new_batch")==pending.batch
            and outcome.get("release")==after["release_id"] and outcome.get("status")=="checked"
            and after["batches"].get(t.report_date)==pending.batch and after["stage"]==before["stage"]=="preview",
            "invalid_resume_result")
    complete=db.execute("""SELECT count(*)=1 FROM v6.sys_release_proof p
          JOIN v6.sys_capture_checkpoint q ON p.task_key=q.task_key
          WHERE q.store_id=%s AND q.task_key=%s AND q.status='checked' AND q.last_batch=%s
          AND p.previous_id=%s AND p.release_id=%s AND p.reason='manual' AND p.stage='preview'
          AND p.changed_on=ARRAY[%s::date] AND NOT EXISTS (SELECT FROM v6.sys_product_inflight i
              WHERE i.store_id=q.store_id AND i.task_key=q.task_key AND i.run_id=q.run_id)""",
          (t.store_id,t.task_key,pending.batch,before["release_id"],after["release_id"],t.report_date)).fetchone()
    require(complete==(True,),"incomplete_resume_publication")
