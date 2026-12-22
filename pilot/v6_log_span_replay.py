"""Offline, one-transaction recovery for a failed complete SP #1 range.

Only the local test-host PostgreSQL connection is used. Never construct a
transport, restart a cursor, clear a gate or dispatch an upstream request.
A failed restore rolls back the transition, claim, ODS, DWD and cleanup.
"""
from dataclasses import dataclass
from datetime import date,datetime,timezone
import gzip
import hashlib
import hmac
from io import BytesIO
import json
import re
import sys
import time
import zlib

import lx_collect as collect
import lx_contract
import v6_ad_backfill as fill
import v6_ad_facts as facts
import v6_focus_log_gaps as gaps
from v6_focus_release import LOCK as PUBLISH_LOCK
import v6_log_span as span
from v6_metrics import InvalidEvidence,bounds,instant
import v6_queue as queue
from v6_release import require
import v6_schedule as live
from v6_store import Page,canonical,digest,inspect_batch


_CHECKPOINT="""
    SELECT q.run_id::text,q.attempt,q.page_no,q.next_offset,q.expected_rows,q.updated_at
    FROM v6.sys_capture_checkpoint q
    JOIN v6.sys_capture_fence f USING(store_id,endpoint,scope_id,report_date,task_key,slot)
    WHERE q.store_id=%s AND q.task_key=%s AND q.endpoint=%s AND q.scope_id=%s
      AND q.report_date=%s AND q.slot=%s AND q.phase='manual' AND q.status='failed'
      AND q.last_error='validation' AND q.completed_at IS NULL AND q.last_batch IS NULL
      AND q.lease_id IS NULL AND q.lease_until IS NULL AND q.not_before<=statement_timestamp()
      AND NOT EXISTS(SELECT FROM v6.sys_capture_page p WHERE p.store_id=q.store_id
                     AND p.task_key=q.task_key AND p.run_id<>q.run_id)
      AND NOT EXISTS(SELECT FROM v6.sys_product_inflight i WHERE i.store_id=q.store_id
                     AND i.task_key=q.task_key AND i.run_id<>q.run_id)
      AND NOT EXISTS(SELECT FROM v6.sys_capture_gate g WHERE g.store_id=q.store_id AND g.endpoint=q.endpoint
                     AND (g.paused OR g.not_before>statement_timestamp()))
"""
_PAGES="""
    SELECT p.page_no,p.next_offset,p.expected_rows,p.page_sha256,p.committed_at,
           i.meta,i.body_gzip,i.compressed_sha256
    FROM v6.sys_capture_page p LEFT JOIN v6.sys_product_inflight i
      USING(store_id,task_key,run_id,page_no)
    WHERE p.store_id=%s AND p.task_key=%s AND p.run_id=%s ORDER BY p.page_no
"""
_REOPEN="""
    UPDATE v6.sys_capture_checkpoint SET status='retry',updated_at=clock_timestamp()
    WHERE store_id=%s AND task_key=%s AND run_id=%s AND attempt=%s AND page_no=%s
      AND next_offset=%s AND expected_rows=%s AND updated_at=%s AND last_batch IS NULL
      AND phase='manual' AND status='failed' AND last_error='validation'
      AND lease_id IS NULL AND lease_until IS NULL
"""
_SAFE={
    "invalid_replay_request","unavailable_replay_task","incomplete_replay_task","replay_scope_changed",
    "invalid_page_chain","invalid_request_history","invalid_page_digest","invalid_compressed_digest",
    "invalid_page_metadata","invalid_span_receipt","invalid_span_clock","invalid_span_identity",
    "outside_sp_log_span","invalid_span_response","invalid_span_projection","invalid_span_original",
    "invalid_span_selection","wrong_backfill_batch","invalid_manual_checkpoint","ad_batch_limit",
    "ad_page_limit","ad_profile_not_authorized","unapproved_lease","sp_log_span_already_observed",
    "invalid_history_binding","outside_focus_history","replay_lease_changed","replan_required",
    "replay_busy","replay_deadline","upcoming_collection","storage_guard","invalid_history_pin",
    "invalid_raw_response","invalid_projection_source","invalid_contract","replay_readback_mismatch",
    "row_readback_mismatch","page_readback_mismatch","inflight_digest_mismatch","invalid_operation_evidence",
    "ad_contract_mismatch","unapproved_sp_log_scope","missing_sp_log_proof","invalid_log_projection",
    "invalid_identifier","invalid_text","invalid_operation_time","nonexistent_pacific_time",
    "ambiguous_pacific_time","operation_scope_mismatch","not_sp","unmapped_operation_level",
    "repeated_page","total_drift","missing_or_extra_rows","invalid_total","duplicate_record",
    "pagination_gap","partial_rows","unstable_total","unfinished_collection","response_total_mismatch"
}


@dataclass(frozen=True)
class Receipt:
    task: queue.Task
    run: str
    attempt: int
    count: int
    total: int
    updated: datetime
    pages: tuple
    pin: str
    notes: int


def _room(now):
    # Leave room to re-read every original after the projection, including
    # batches with thousands of campaign changes. Respect UTC timer starts,
    # including the short one-shot ranges. A read-only plan takes no lock.
    stamp=now.astimezone(timezone.utc)
    t=60*stamp.minute+stamp.second
    starts={6*60,13*60+30,22*60,27*60,37*60+30,43*60,53*60+30,
            *(26*60+10+215*i for i in range(9))}
    require(all(not -10<=start-t<=105 for start in starts),"upcoming_collection")


def _reason(exc):
    code=str(exc)
    if isinstance(exc,(InvalidEvidence,queue.PageDrift,collect.CaptureError)):
        if code in _SAFE:
            return code
        kind,_,field=code.partition(":")
        if kind in {"required_null","type_drift","invalid_value","missing_required"}:
            if field in {v["path"] for v in lx_contract.endpoint_contract(1,lx_contract.V3_VERSION)["fields"]}:
                return code
    if isinstance(exc,queue.LeaseLost):
        return "replay_lease_changed"
    if isinstance(exc,live.StorageGuard):
        return "storage_guard"
    if getattr(exc,"sqlstate",None) in ("55P03","57014","40001"):
        return "replay_busy"
    return "unavailable"


def _job(ctx,profile,first,last,role):
    require(type(first) is date and type(last) is date and 1<=(last-first).days<=6 and role in span.ROLES,
            "invalid_replay_request")
    return next(j for j in span.jobs(ctx["sid"],profile,first,last) if j.operate_type==role)


def _checkpoint(db,task,*,lock):
    rows=db.execute(_CHECKPOINT+(" FOR UPDATE OF q,f NOWAIT" if lock else ""),
                    (task.store_id,task.task_key,task.endpoint,task.scope_id,task.report_date,task.slot)).fetchall()
    require(len(rows)==1,"unavailable_replay_task")
    run,attempt,n,offset,total,updated=rows[0]
    require(run and attempt>=1 and 1<=n<=64 and total==offset and 0<=offset<=n*1000
            and updated>=task.slot,"incomplete_replay_task")
    return run,attempt,n,total,updated


def _wire(db,task,job,run,n,total,updated,policy):
    """Validate the whole chain independently, including every intermediate offset."""
    key=(task.store_id,task.task_key,run)
    calls=[at for at, in db.execute("""SELECT used_at FROM v6.sys_capture_request
             WHERE store_id=%s AND task_key=%s AND endpoint=%s ORDER BY used_at""",
             (task.store_id,task.task_key,task.endpoint))]
    require(len(calls)>=n and task.slot<=calls[0]<=calls[-1]<=updated,"invalid_request_history")
    progress=span._Progress()
    pages=[]
    trace=[]
    remaining=policy.max_batch_mib*live.MIB
    prior=task.slot
    for i,entry in enumerate(db.execute(_PAGES,key),1):
        page,offset,declared,sha,committed,meta,blob,zipped=entry
        require(i==page<=n and declared==total and isinstance(meta,dict) and progress.status=="partial",
                "invalid_page_chain")
        require(isinstance(blob,bytes) and hashlib.sha256(blob).digest()==zipped,"invalid_compressed_digest")
        try:
            with gzip.GzipFile(fileobj=BytesIO(blob)) as source:
                raw=source.read(remaining+1)
        except (EOFError,OSError,zlib.error):
            raise InvalidEvidence("invalid_compressed_digest") from None
        remaining-=len(raw)
        require(remaining>=0,"ad_batch_limit")
        require(digest(raw)==sha==meta.get("sha256"),"invalid_page_digest")
        stamp=collect._validate_observed(meta.get("observed"))
        at=instant(stamp)
        require(prior<=at<=committed<=updated and any(prior<=t<=at for t in calls),"invalid_request_history")
        query=job.request(1000,i,progress.count,None)
        payload=collect._safe_body(raw)
        notice=collect._receipt(job,query,stamp,progress,payload,raw,1000)
        require(canonical(notice)==canonical(meta) and offset==progress.count
                and progress.expected==total,"invalid_page_metadata")
        pages.append(Page.parse(notice,raw))
        trace.append([page,offset,total,sha,zipped.hex(),committed.isoformat(),digest(canonical(meta))])
        prior=committed
    require(len(pages)==n and progress.status in ("complete","empty") and progress.count==total,
            "invalid_page_chain")
    for page in pages:
        page.meta["capture_state"]=progress.status
    return tuple(pages),digest(canonical([trace,[t.isoformat() for t in calls]]))


def _inspect(job,pages):
    *_,state,issues=inspect_batch(pages,job.sid,version=lx_contract.V3_VERSION)
    if issues["blocking"]:
        raise InvalidEvidence(_reason(InvalidEvidence(issues["blocking"][0])))
    require(state in span.ads.OK,"invalid_contract")
    span._pages(job,pages)
    # Validate the real DWD parser before changing ownership of a failed task.
    for no,page in enumerate(pages,1):
        for ordinal,row in enumerate(page.data,1):
            try:
                events=list(facts._events(row,job.filters,"0"*64,no,ordinal))
            except (KeyError,TypeError,ArithmeticError,AttributeError):
                raise InvalidEvidence("invalid_projection_source") from None
            require(events and all(job.first<=d<=job.last for d,_ in events),"invalid_projection_source")
    return issues.get("sp_history_no_action",0)


def _proof(db,ctx,job,req,*,lock=False):
    task=span.task(ctx,job)
    run,attempt,n,total,updated=_checkpoint(db,task,lock=lock)
    require(n<=req.policy.max_pages,"ad_page_limit")
    # No HTTP reader, API session or grant object exists in this module.
    # The original scope check also rejects every prior overlapping batch.
    span._allowed(db,ctx,task,job)
    pages,wire=_wire(db,task,job,run,n,total,updated,req.policy)
    notes=_inspect(job,pages)
    pin=digest(canonical(["sp-log-offline/1",ctx["scope_id"],ctx["release_id"],task.task_key,
                          run,attempt,n,total,updated.isoformat(),wire,lx_contract.V3_SHA256,notes]))
    return Receipt(task,run,attempt,n,total,updated,pages,pin,notes)


def _restore(db,ctx,job,req,pin):
    # A refused lock, stale pin, expired receipt or failed DWD check rolls
    # the complete operation back, including the old validation disposition.
    started=time.monotonic()
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='1s'")
        db.execute("SET LOCAL statement_timeout='25s'")
        db.execute("""SELECT set_config('transaction_timeout','100s',true)
                   WHERE current_setting('transaction_timeout',true) IS NOT NULL""")
        _room(live._now(db))
        for key in ("v6:preview-daemon:"+ctx["store_id"],PUBLISH_LOCK):
            require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                               (key,)).fetchone()==(True,),"replay_busy")
        require(fill.v6_context.current(db)["release_id"]==ctx["release_id"],"replay_scope_changed")
        req.policy.guard(db)
        proof=_proof(db,ctx,job,req,lock=True)
        require(hmac.compare_digest(pin,proof.pin),"replan_required")
        task=proof.task
        require(db.execute(_REOPEN,(task.store_id,task.task_key,proof.run,proof.attempt,proof.count,
                   proof.total,proof.total,proof.updated)).rowcount==1,"replay_lease_changed")
        lease=queue.claim(db,"sp-history-offline",store_id=task.store_id,endpoint=task.endpoint,
                          scope_id=task.scope_id,phase=task.phase,task_key=task.task_key,
                          lease_seconds=live.LEASE_SECONDS)
        require(lease and lease.run_id==proof.run and lease.attempt==proof.attempt+1 and
                (lease.page,lease.offset,lease.total)==(proof.count,proof.total,proof.total),
                "replay_lease_changed")
        result=span.complete(db,ctx,lease,job,proof.pages)
        status=queue.status(db,task.store_id,task.task_key)
        require(status and status["status"]=="captured" and status["batch_id"] and not status["reason"]
                and result["status"] in span.ads.OK and result["rows"]==proof.total
                and db.execute("""SELECT count(*) FROM v6.sys_product_inflight
                   WHERE store_id=%s AND task_key=%s AND run_id=%s""",
                   (task.store_id,task.task_key,proof.run)).fetchone()==(0,),"replay_readback_mismatch")
        req.policy.guard(db)
        live._authorize(db,ctx,job.profile_id)
        require(time.monotonic()-started<100,"replay_deadline")
    return proof,result


def execute(first,last,role,*,pin=None):
    require(pin is None or type(pin) is str and queue.HASH.fullmatch(pin),"invalid_history_pin")
    with gaps.connection() as (db,scope):
        ctx,profile=gaps._session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        job=_job(ctx,profile,first,last,role)
        req=gaps.request(ctx,profile,live._now(db),first,last)
        # Retain the full seven-role authorization, version and queue proof.
        current,items,report=fill.plan(db,req)
        approved=[i for i in items if i.job.operate_type==role]
        require(current["release_id"]==ctx["release_id"] and report["storage"]=="ready"
                and not report["unavailable_ids"] and not report["unapproved_variants"]
                and len(approved)==(last-first).days+1 and all(i.state=="missing" for i in approved),
                "replay_scope_changed")
        if pin is None:
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                db.execute("SET LOCAL statement_timeout='25s'")
                proof=_proof(db,ctx,job,req)
            detail=dict(status="planned",plan_sha256=proof.pin)
        else:
            proof,result=_restore(db,ctx,job,req,pin)
            detail=dict(status="restored",result=result)
        return dict(detail,first=str(first),last=str(last),role=role,pages=proof.count,
                    rows=proof.total,history_notes=proof.notes,requests=0,publication=False)


def main(args):
    if len(args) not in (4,5) or args[0]!=("--plan" if len(args)==4 else "--restore"):
        return 2
    try:
        first,last=map(date.fromisoformat,args[1:3])
        if [str(first),str(last)]!=args[1:3] or args[3] not in span.ROLES:
            return 2
        result=execute(first,last,args[3],pin=args[4] if len(args)==5 else None)
    except Exception as exc:
        result=dict(status="withheld",reason=_reason(exc),requests=0)
    print(json.dumps(result,sort_keys=True))
    return 0 if result["status"] in ("planned","restored") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
