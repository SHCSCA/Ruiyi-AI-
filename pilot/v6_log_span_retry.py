"""One explicitly pinned retry of a first-attempt SP #1 validation failure.

The existing WindowLane owns enqueue, claim, grant, rate limit, page staging,
publication fences and receipt verification. A partial run must start from
offset zero with a new run_id and prove every old occurrence before commit.
"""
from dataclasses import dataclass
from datetime import date,timedelta
import hmac
import json
import re
import sys

from psycopg.pq import TransactionStatus

import lx_collect as collect
import v6_ad_backfill as fill
import v6_focus_log_gaps as gaps
import v6_log_span as span
import v6_log_span_worker as worker
import v6_log_partial_review as partial
from v6_log_diagnostic import reason as _reason
from v6_metrics import InvalidEvidence,bounds
import v6_queue as queue
from v6_release import require
import v6_schedule as live
from v6_store import canonical,digest


_ZERO="""
    SELECT q.run_id::text,q.updated_at,q.not_before,
           (SELECT count(*) FROM v6.sys_capture_request r
             WHERE r.store_id=q.store_id AND r.endpoint=q.endpoint AND r.task_key=q.task_key
               AND r.used_at BETWEEN q.slot AND q.updated_at)
    FROM v6.sys_capture_checkpoint q JOIN v6.sys_capture_fence f
      USING(store_id,endpoint,scope_id,report_date,slot,task_key)
    WHERE q.store_id=%s AND q.task_key=%s AND q.endpoint=%s AND q.scope_id=%s
      AND q.report_date=%s AND q.slot=%s AND q.phase='manual'
      AND q.status='failed' AND q.last_error='validation' AND q.attempt=1
      AND q.run_id IS NOT NULL AND q.page_no=0 AND q.next_offset=0 AND q.expected_rows IS NULL
      AND q.last_batch IS NULL AND q.completed_at IS NULL AND q.not_before<=statement_timestamp()
      AND q.lease_id IS NULL AND q.lease_until IS NULL
      AND NOT EXISTS (SELECT FROM v6.sys_capture_page p WHERE p.store_id=q.store_id AND p.task_key=q.task_key)
      AND NOT EXISTS (SELECT FROM v6.sys_product_inflight i WHERE i.store_id=q.store_id AND i.task_key=q.task_key)
      AND NOT EXISTS (SELECT FROM v6.sys_capture_gate g WHERE g.store_id=q.store_id AND g.endpoint=q.endpoint
                       AND (g.paused OR g.not_before>statement_timestamp()))
"""
_REOPEN="""
    UPDATE v6.sys_capture_checkpoint SET status='retry',updated_at=clock_timestamp()
    WHERE store_id=%s AND task_key=%s AND run_id=%s AND updated_at=%s AND phase='manual'
      AND status='failed' AND last_error='validation' AND attempt=1 AND lease_id IS NULL
      AND page_no=0 AND next_offset=0 AND expected_rows IS NULL AND last_batch IS NULL
"""


@dataclass(frozen=True)
class Plan:
    item: fill.Item
    run: str
    updated: object
    pin: str
    siblings: int
    prefix: partial.Prefix | None=None


def _proof(db,ctx,req,items,report,role,*,lock=False):
    require(req.sp_logs_only and role in span.ROLES and 1<=(req.last-req.first).days<=6,
            "invalid_retry_scope")
    require(report["storage"]=="ready","storage_guard")
    require(not report["unavailable_ids"] and not report["unapproved_variants"],"unavailable_window")
    now=live._now(db)
    dates=req.dates(now)
    expected={(day,k) for day in dates for k in span.ROLES}
    grades={k:set() for k in span.ROLES}
    for item in items:
        job=item.job
        pair=(item.key.report_date,job.operate_type)
        require(pair in expected and job.endpoint_id==1 and job.sid==ctx["sid"] and job.sponsored_type=="sp"
                and job.profile_id==req.policy.profile and job.report_date==str(pair[0])
                and fill.task(ctx,job)==item.key,"invalid_window_role")
        expected.remove(pair)
        grades[job.operate_type].add(item.state)
    require(not expected and report["total_scopes"]==len(items),"unavailable_window")
    jobs=span.jobs(ctx["sid"],req.policy.profile,req.first,req.last)
    job=next(j for j in jobs if j.operate_type==role)
    target=span.task(ctx,job)
    require(grades[role]=={"missing"},"window_has_originals")
    worker.guard_history(db,ctx,req,retry_key=target.task_key)
    # Check even unverified or conflicting prior receipts, including ranges
    # only partly intersecting the target and legacy queries without profile.
    span._allowed(db,ctx,target,job)
    conflict=db.execute("""SELECT EXISTS(SELECT FROM v6.sys_capture_checkpoint WHERE
        store_id=%s AND endpoint=%s AND phase='manual' AND report_date BETWEEN %s AND %s
        AND slot>%s AND status IN ('running','retry','pending'))""",
        (ctx["store_id"],job.path,req.first-timedelta(days=6),req.last,bounds(req.first)[0])).fetchone()
    require(conflict==(False,),"overlapping_log_window")
    siblings=[]
    for sibling in jobs:
        if sibling==job:
            continue
        task=span.task(ctx,sibling)
        old=queue.status(db,task.store_id,task.task_key)
        states=grades[sibling.operate_type]
        if old:
            require(old["status"]=="captured" and old["batch_id"] and len(states)==1 and states<=fill.DONE,
                    "unverified_window_batch")
            siblings.append([task.task_key,old["batch_id"]])
        else:
            require(states=={"missing"},"window_has_originals")
    status=queue.status(db,target.store_id,target.task_key)
    if status and status.get("page"):
        old=partial.inspect(db,target,job,req,lock=lock)
        key=digest(canonical(["sp-log-partial-retry/1",report["plan_sha256"],ctx["scope_id"],
                              ctx["release_id"],target.task_key,old.signature,siblings]))
        return Plan(fill.Item(job,target,"resume"),old.run,old.updated,key,len(siblings),old)
    args=(target.store_id,target.task_key,target.endpoint,target.scope_id,target.report_date,target.slot)
    rows=db.execute(_ZERO+(" FOR UPDATE OF q,f NOWAIT" if lock else ""),args).fetchall()
    require(len(rows)==1,"unavailable_retry_task")
    run,updated,after,count=rows[0]
    require(run and count>0 and target.slot<=updated<=after<=live._now(db),"unavailable_retry_task")
    key=digest(canonical(["sp-log-empty-retry/1",report["plan_sha256"],ctx["scope_id"],ctx["release_id"],
                          target.task_key,run,updated.isoformat(),after.isoformat(),count,siblings]))
    return Plan(fill.Item(job,target,"resume"),run,updated,key,len(siblings))


class RetryLane(worker.WindowLane):
    """Arm only inside the scheduler's existing exact-key enqueue/claim transaction."""
    def __init__(self,db,ctx,req,items,report,approval):
        self.req,self.items,self.report,self.approval=req,items,report,approval
        self.armed=False
        self.active_run=None
        self.fold_evidence=None
        super().__init__(db,ctx,req.policy,dict(gaps.connection_options(),grant=live.SharedGrant()),fill.Budget(req))

    def task(self,ctx,job):
        # Lane.capture() calls this hook just before enqueue, while holding its
        # transaction. A refused gate or failed claim rolls back this change.
        require(not self.armed and job==self.approval.item.job and
                self.db.info.transaction_status==TransactionStatus.INTRANS,"invalid_retry_scope")
        approved=_proof(self.db,ctx,self.req,self.items,self.report,job.operate_type,lock=True)
        require(hmac.compare_digest(approved.pin,self.approval.pin),"replan_required")
        task=approved.item.key
        if approved.prefix:
            self.active_run=partial.restart(self.db,task,approved.prefix)
        else:
            require(self.db.execute(_REOPEN,(task.store_id,task.task_key,approved.run,approved.updated)).rowcount==1,
                    "retry_lease_changed")
            self.active_run=approved.run
        self.armed=True
        return task

    def authorize(self):
        expected=self.approval
        lease=self.lease
        require(self.armed and lease and lease.task_key==expected.item.key.task_key and lease.phase=="manual"
                and lease.run_id==self.active_run and lease.attempt==2 and not lease.page
                and not lease.offset and lease.total is None,"retry_lease_changed")
        super().authorize()

    def receive_impl(self,db,ctx,lease,job,policy,*args):
        if self.approval.prefix:
            from v6_log_fold_prefix import eligible
            if eligible(job,self.approval.prefix):
                return span.receive(db,ctx,lease,job,policy,*args,fold_prefix=self.approval.prefix)
        return super().receive_impl(db,ctx,lease,job,policy,*args)

    def complete_impl(self,db,ctx,lease,job,pages):
        if isinstance(pages,span.FoldObservation):
            from v6_log_fold_prefix import verify
            self.fold_evidence=verify(db,job,lease,self.policy,pages.pages,self.approval.prefix)
            self.authorize()
            raise InvalidEvidence("ambiguous_pacific_time")
        if self.approval.prefix:
            partial.verify(db,job,lease,self.policy,pages,self.approval.prefix)
            self.authorize()
        return super().complete_impl(db,ctx,lease,job,pages)


def execute(first,last,role,seconds,cutoff,*,pin=None):
    require(type(first) is date and type(last) is date and 1<=(last-first).days<=6 and role in span.ROLES,
            "invalid_retry_scope")
    require(pin is None or type(pin) is str and queue.HASH.fullmatch(pin),"invalid_history_pin")
    with gaps.connection() as (db,scope):
        ctx,profile=gaps._session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        req=gaps.request(ctx,profile,live._now(db),first,last,seconds=seconds,cutoff_minute=cutoff)
        if pin is not None:
            gaps.check_slot(req,live._now(db),1)
            live._lock(db,ctx)
        current,items,report=fill.plan(db,req)
        require(current["release_id"]==ctx["release_id"],"replan_required")
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            proof=_proof(db,ctx,req,items,report,role)
        result=dict(first=str(first),last=str(last),role=role,seconds=seconds,cutoff=cutoff,
                    tasks=1,other_roles_retained=proof.siblings,publication=False)
        if proof.prefix:
            result.update(restart_from_first_page=True,prior_pages=proof.prefix.pages,
                          prior_rows=proof.prefix.rows,expected_rows=proof.prefix.total)
        if pin is None:
            return dict(result,status="planned",plan_sha256=proof.pin)
        require(hmac.compare_digest(proof.pin,pin),"replan_required")
        gaps.check_slot(req,live._now(db),1)
        lane=RetryLane(db,ctx,req,items,report,proof)
        try:
            receipt=lane.capture(proof.item)
            if receipt["status"] in fill.DONE:
                saved=queue.status(db,ctx["store_id"],proof.item.key.task_key)
                require(saved and saved["attempt"]==2 and saved["status"]=="captured"
                        and saved["batch_id"] and not saved["reason"],"retry_readback_mismatch")
                return dict(result,status="finished",requests=lane.stop.used,
                            rows=receipt["rows"],scope=receipt["scope"],event_days=receipt["event_days"])
            diagnostic=receipt["diagnostic"]
            if lane.fold_evidence and diagnostic["code"]=="ambiguous_pacific_time":
                return dict(result,status="withheld",requests=lane.stop.used,
                            phase=diagnostic["phase"],reason=diagnostic["code"],
                            day_evidence=lane.fold_evidence,diagnostic=diagnostic)
            return dict(result,status="withheld",requests=lane.stop.used,phase=diagnostic["phase"],
                        reason=diagnostic["code"],diagnostic=diagnostic)
        finally:
            lane.close()


def main(args):
    if len(args) not in (6,7) or args[0]!=("--plan" if len(args)==6 else "--retry"):
        return 2
    try:
        first,last=map(date.fromisoformat,args[1:3])
        if args[1:3]!=[str(first),str(last)] or args[3] not in span.ROLES or not all(
                re.fullmatch("[1-9][0-9]{0,2}",v) for v in args[4:6]):
            return 2
        result=execute(first,last,args[3],int(args[4]),int(args[5]),pin=args[6] if len(args)==7 else None)
    except Exception as exc:
        result=dict(status="withheld",reason=_reason(exc))
    print(json.dumps(result,sort_keys=True))
    return 0 if result["status"] in ("planned","finished") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
