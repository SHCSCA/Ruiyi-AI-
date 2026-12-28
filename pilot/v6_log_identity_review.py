"""One authorized SP #1 first-page inspection, isolated from all business receipts.

A twice-failed, zero-page range checkpoint is never mutated. A separate
acquisition-day task permanently binds the inspection to that original run.
The single safe response, if eligible, lives only in the restricted inflight
tables. All emitted categories come from fixed allowlists.
"""
from collections import Counter
from dataclasses import dataclass,replace
from datetime import date
from decimal import Decimal
import gzip
import hashlib
import hmac
from io import BytesIO
import json
import re
import sys
from types import SimpleNamespace
import zlib

import lx_collect as collect
from lx_collect_routes import OPERATIONS
from lingxing_openapi_probe import RATE_LIMIT
import v6_ad_backfill as fill
import v6_ad_facts as facts
import v6_focus_log_gaps as gaps
import v6_log_diagnostic as diagnostic
import v6_log_span as span
import v6_log_span_worker as worker
from v6_metrics import InvalidEvidence,PT,bounds,instant
import v6_queue as queue
from v6_release import require
import v6_schedule as live
from v6_store import canonical,digest


_MARK="sp-log-identity-inspection/1"
_ROLES=frozenset(OPERATIONS)|{"negativeKeyword","negativeTarget","campaignNegativeKeywords",
    "campaignNegativeTargets","adGroupNegativeKeywords","adGroupNegativeTargets",
    "negative_keywords","negative_targets","negativeProductTargets","negativeKeyWords",
    "negativekeywords","negativeKeywordsCampaign","campaignNegativeKeyword","adGroupNegativeKeyword"}
_CHANNELS={"sp","SP","sb","SB","sd","SD","sbv","SBV","hsa","HSA"}
_CURRENCIES={"USD","CAD","MXN","EUR","GBP","JPY","CNY","AUD","INR","BRL"}
_FLAGS={"invalid_identity_request","identity_task_unavailable","identity_review_exhausted",
        "identity_page_invalid","identity_scope_changed","identity_task_busy","identity_page_corrupt",
        "identity_permission_missing","identity_page_too_large","identity_response_unverified"}
_ORIGINAL="""
    SELECT q.run_id::text,q.updated_at,q.not_before,
           (SELECT count(*) FROM v6.sys_capture_request r
            WHERE r.store_id=q.store_id AND r.endpoint=q.endpoint AND r.task_key=q.task_key
              AND r.used_at BETWEEN q.slot AND q.updated_at)
    FROM v6.sys_capture_checkpoint q JOIN v6.sys_capture_fence f
      USING(store_id,endpoint,scope_id,report_date,slot,task_key)
    WHERE q.store_id=%s AND q.endpoint=%s AND q.scope_id=%s AND q.report_date=%s
      AND q.slot=%s AND q.task_key=%s AND q.phase='manual'
      AND q.status='failed' AND q.last_error='validation' AND q.attempt=2
      AND q.run_id IS NOT NULL AND q.page_no=0 AND q.next_offset=0 AND q.expected_rows IS NULL
      AND q.last_batch IS NULL AND q.completed_at IS NULL AND q.not_before<=statement_timestamp()
      AND q.lease_id IS NULL AND q.lease_until IS NULL
      AND NOT EXISTS (SELECT FROM v6.sys_capture_page p WHERE p.store_id=q.store_id AND p.task_key=q.task_key)
      AND NOT EXISTS (SELECT FROM v6.sys_product_inflight i WHERE i.store_id=q.store_id AND i.task_key=q.task_key)
"""
_SEEN="""
    SELECT q.task_key,q.report_date,q.slot,q.run_id::text,q.status,q.last_error,q.attempt,
           q.page_no,q.next_offset,q.expected_rows,q.last_batch,q.phase,q.updated_at,
           f.task_key=q.task_key AND f.slot=q.slot,
           (SELECT count(*) FROM v6.sys_capture_request r WHERE r.store_id=q.store_id
                AND r.task_key=q.task_key AND r.endpoint=q.endpoint)
    FROM v6.sys_capture_checkpoint q LEFT JOIN v6.sys_capture_fence f
      USING(store_id,endpoint,scope_id,report_date)
    WHERE q.store_id=%s AND q.endpoint=%s AND q.scope_id=%s
"""
_PAGE="""
    SELECT p.page_no,p.next_offset,p.expected_rows,p.page_sha256,p.committed_at,
           i.meta,i.body_gzip,i.compressed_sha256,p.run_id::text
    FROM v6.sys_capture_page p LEFT JOIN v6.sys_product_inflight i USING(store_id,task_key,run_id,page_no)
    WHERE p.store_id=%s AND p.task_key=%s
"""


@dataclass(frozen=True)
class Review:
    target: queue.Task
    run: str
    scope: str
    job: span.SpanJob
    pin: str


def _type(value):
    return {type(None):"null",bool:"boolean",int:"integer",Decimal:"decimal",float:"decimal",
            list:"array",dict:"object",str:"string"}.get(type(value),"other")


def _field(row,key,expected,known=()):
    if key not in row:
        return "missing"
    value=row[key]
    if isinstance(value,str):
        if value in expected:
            return "match"
        if not value.strip():
            return "blank"
        if value in known:
            return "enum_"+value
        alias=next((s for s in expected if value.lower()==s.lower()),None)
        if alias:
            return "case_variant"
        return "other_string"
    return _type(value)


def _account(row,key,wanted):
    if key not in row:
        return "missing"
    value=row[key]
    if type(value) in (str,int) and value in (0,"0"):
        return "zero"
    if type(value) in (str,int) and re.fullmatch("[1-9][0-9]{0,30}",str(value)):
        return "match" if str(value)==str(wanted) else "different"
    if isinstance(value,str):
        return "blank" if not value.strip() else "other_string"
    return _type(value)


def _identity(job,row):
    return {"profile_id":_account(row,"profile_id",job.profile_id),
            "profileId":_account(row,"profileId",job.profile_id),
            "sid":_account(row,"sid",job.sid),
            "operate_type":_field(row,"operate_type",{job.operate_type},_ROLES),
            "sponsored_type":_field(row,"sponsored_type",{"SP","sp"},_CHANNELS),
            "currency_code":_field(row,"currency_code",{"USD"},_CURRENCIES)}


def _untrusted(fields,*,header=False):
    if any(fields[k] not in ("match","missing") for k in ("profile_id","profileId","sid")):
        return True
    if header:
        return fields["sponsored_type"] not in ("match","missing")
    return fields["profile_id"]!="match" or fields["sponsored_type"]!="match"


def _clock(job,row,when):
    if "operate_time" not in row:
        return "missing","unchecked"
    stamp=row["operate_time"]
    if not isinstance(stamp,str):
        return _type(stamp),"unchecked"
    try:
        event=facts._pacific(stamp)
    except InvalidEvidence as exc:
        return diagnostic.reason(exc),"unchecked"
    report=_field(row,"report_date",{str(event.date())})
    if not job.first<=event.date()<=job.last:
        return "outside_range",report
    if event>when:
        return "after_receipt",report
    return "within_range",report


def analyze(job,payload,when):
    """Only counts of fixed enums and data types can reach the journal."""
    rows=collect.business_rows(1,payload)
    total=payload.get("total")
    require(type(total) is int and len(rows)<=total and len(rows)<=1000 and (bool(rows) or not total)
            and payload.get("success",True) is True and not payload.get("error_details"),
            "identity_response_unverified")
    header=_identity(job,payload)
    header.update(start_date=_field(payload,"start_date",{job.report_date}),
                  end_date=_field(payload,"end_date",{job.end_date}),
                  log_source=_field(payload,"log_source",{"all"}))
    allowed=not _untrusted(header,header=True)
    fields={k:Counter() for k in (*_identity(job,{}),"operate_time","report_date")}
    verdicts=Counter()
    different=unconfirmed=0
    for row in rows:
        info=_identity(job,row)
        info["operate_time"],info["report_date"]=_clock(job,row,when)
        for name,category in info.items():
            fields[name][category]+=1
        if "different" in (info["profile_id"],info["profileId"],info["sid"]):
            different+=1
        elif info["profile_id"]!="match" or any(info[k] not in ("missing","match") for k in ("profileId","sid")):
            unconfirmed+=1
        allowed &= not _untrusted(info)
        try:
            span._operation(job,row,when)
        except InvalidEvidence as exc:
            verdicts[diagnostic.reason(exc)]+=1
        except (TypeError,ValueError,OverflowError):
            verdicts["invalid_field_type"]+=1
        else:
            verdicts["accepted_by_identity_check"]+=1
    return dict(rows=len(rows),declared=total,header=header,fields={k:dict(v) for k,v in fields.items()},
                outcomes=dict(verdicts),different_account_rows=different,unconfirmed_account_rows=unconfirmed,
                outside_range_rows=fields["operate_time"]["outside_range"]),bool(allowed)


def _original(db,ctx,job,req,report,*,lock=False):
    t=span.task(ctx,job)
    worker.guard_history(db,ctx,req,retry_key=t.task_key)
    span._allowed(db,ctx,t,job)
    records=db.execute(_ORIGINAL+(" FOR UPDATE OF q,f NOWAIT" if lock else ""),
                 (t.store_id,t.endpoint,t.scope_id,t.report_date,t.slot,t.task_key)).fetchall()
    require(len(records)==1,"identity_task_unavailable")
    run,updated,after,calls=records[0]
    require(run and calls==2 and t.slot<=updated<=after<=live._now(db),"identity_task_unavailable")
    domain=digest(canonical([_MARK,t.task_key,run]))
    proof=digest(canonical([_MARK,report["plan_sha256"],ctx["scope_id"],domain,
                            updated.isoformat(),after.isoformat(),calls]))
    return Review(t,run,domain,job,proof)


def _task(review,day):
    # Intraday refers only to the day this diagnostic observation is acquired.
    # A deterministic private scope excludes all manual and business lanes.
    return queue.Task(review.target.store_id,review.target.endpoint,review.scope,day,"intraday",bounds(day)[0])


def _evaluate(review,raw,stamp,policy):
    require(type(raw) is bytes and 0<len(raw)<=policy.max_batch_mib*live.MIB,"identity_page_too_large")
    envelope=collect._safe_body(raw)
    summary,retain=analyze(review.job,envelope,instant(stamp))
    query=review.job.request(1000,1,0,None)
    meta=dict(purpose=_MARK,scope_sha256=review.scope,endpoint_id=1,endpoint=review.job.path,
              request=query,request_sha256=digest(canonical(query)),page=1,sha256=digest(raw),
              sid=review.job.sid,profile_id=review.job.profile_id,observed=stamp,
              records_through_page=summary["rows"],total=summary["declared"])
    return meta,summary,retain


def _saved(db,review,policy):
    """Find a previous observation by source run, even across a PT date change."""
    t=review.target
    prior=db.execute(_SEEN,(t.store_id,t.endpoint,review.scope)).fetchall()
    if not prior:
        return None
    require(len(prior)==1,"identity_page_corrupt")
    key,day,slot,run,state,reason,attempt,n,offset,total,batch,phase,updated,fenced,calls=prior[0]
    expected=_task(review,day)
    require((key,slot,phase)==(expected.task_key,expected.slot,expected.phase) and fenced is True
            and attempt==1 and state=="failed" and reason=="incomplete" and n==1
            and batch is None and calls==1,"identity_review_exhausted")
    pages=db.execute(_PAGE,(t.store_id,key)).fetchall()
    require(len(pages)==1,"identity_page_corrupt")
    no,size,declared,sha,committed,meta,blob,compressed,owner=pages[0]
    require((no,size,declared,owner)==(1,offset,total,run) and isinstance(blob,bytes)
            and hashlib.sha256(blob).digest()==compressed and isinstance(meta,dict),"identity_page_corrupt")
    try:
        with gzip.GzipFile(fileobj=BytesIO(blob)) as data:
            raw=data.read(policy.max_batch_mib*live.MIB+1)
    except (OSError,EOFError,zlib.error):
        raise InvalidEvidence("identity_page_corrupt") from None
    stamp=meta.get("observed")
    require(isinstance(stamp,str) and slot<=instant(stamp)<=committed<=updated
            and instant(stamp).astimezone(PT).date()==day and digest(raw)==sha,"identity_page_corrupt")
    verified,summary,allowed=_evaluate(review,raw,stamp,policy)
    require(allowed and canonical(meta)==canonical(verified) and (size,declared)==(summary["rows"],summary["declared"]),
            "identity_page_corrupt")
    return summary


def _claim(db,ctx,req,report,review):
    with db.transaction():
        current=_original(db,ctx,review.job,req,report,lock=True)
        require(current==review,"replan_required")
        require(_saved(db,current,req.policy) is None,"identity_review_exhausted")
        now=live._now(db)
        gaps.check_slot(req,now,1)
        task=_task(current,now.astimezone(PT).date())
        require(queue.enqueue(db,task)==task.task_key,"identity_task_busy")
        lease=queue.claim(db,"sp-log-inspection",store_id=task.store_id,endpoint=task.endpoint,
                          scope_id=task.scope_id,phase=task.phase,task_key=task.task_key,
                          lease_seconds=live.LEASE_SECONDS)
        require(lease and lease.task_key==task.task_key and lease.attempt==1 and lease.page==0
                and lease.offset==0 and lease.total is None and lease.run_id!=review.run,
                "identity_task_busy")
    return lease


def _first(db,ctx,req,review,lease):
    """Use the same guarded transport and one SDK dispatch, including on 429."""
    policy=req.policy
    budget=fill.Budget(replace(req,max_jobs=1,max_requests=1))
    grant=live.SharedGrant()
    lane=fill.Lane(db,ctx,policy,dict(grant=grant),budget)
    lane.lease=lease
    def permit():
        lane.permit()
        require(bound_scope(db,ctx,review),"invalid_history_binding")
        t=review.target
        original=db.execute(_ORIGINAL,(t.store_id,t.endpoint,t.scope_id,t.report_date,t.slot,t.task_key)).fetchall()
        require(len(original)==1 and original[0][0]==review.run and original[0][3]==2,
                "identity_scope_changed")
    with live.api_session(**gaps.connection_options(),sid=ctx["sid"],permit=permit) as api:
        with grant(api,authorize=lane.authorize) as token:
            def once(send,*,success_code,declined):
                return api._request_once(send,success_code,declined,(RATE_LIMIT,))
            single=SimpleNamespace(transport=api.transport,signed_query=api.signed_query,
                                   sleep=api.sleep,clock=api.clock,request=once)
            raw,stamp=collect._fetch(single,token,review.job,review.job.request(1000,1,0,None),1.1)
            require(budget.used==1,"identity_permission_missing")
            lane.authorize()
    return raw,stamp,budget.used


def bound_scope(db,ctx,review):
    return gaps.bound(db)==(ctx["store_id"],ctx["sid"],review.job.profile_id)


def _terminal(db,lease,reason):
    code=reason if reason in ("auth","permission","rate_limit","network","storage") else "incomplete"
    with db.transaction():
        state=queue.fail(db,lease,code,max_attempts=1,retry_after=60 if code=="rate_limit" else 0)
        if state=="retry":
            # An auth failure pauses the shared endpoint. Preserve that gate,
            # but this isolated one-shot must never become dispatchable again.
            require(code in queue.PAUSE and db.execute("""UPDATE v6.sys_capture_checkpoint SET status='failed'
                WHERE store_id=%s AND task_key=%s AND run_id=%s AND phase='intraday'
                  AND status='retry' AND last_error=%s AND lease_id IS NULL""",
                (lease.store_id,lease.task_key,lease.run_id,code)).rowcount==1,"identity_task_busy")
        else:
            require(state=="failed","identity_task_busy")


def execute(first,last,role,seconds,cutoff,*,pin=None):
    require(type(first) is date and type(last) is date and 1<=(last-first).days<=6 and role in span.ROLES,
            "invalid_identity_request")
    require(pin is None or type(pin) is str and queue.HASH.fullmatch(pin),"invalid_history_pin")
    with gaps.connection() as (db,scope):
        ctx,profile=gaps._session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        req=gaps.request(ctx,profile,live._now(db),first,last,seconds=seconds,cutoff_minute=cutoff)
        if pin is not None:
            live._lock(db,ctx)
        current,items,report=fill.plan(db,req)
        selected=[i for i in items if i.job.operate_type==role]
        require(current["release_id"]==ctx["release_id"] and report["storage"]=="ready"
                and not report["unavailable_ids"] and not report["unapproved_variants"]
                and len(selected)==(last-first).days+1 and all(i.state=="missing" for i in selected),
                "identity_task_unavailable")
        job=next(j for j in span.jobs(ctx["sid"],profile,first,last) if j.operate_type==role)
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            review=_original(db,ctx,job,req,report)
            saved=_saved(db,review,req.policy)
        result=dict(first=str(first),last=str(last),role=role,publication=False,requests=0)
        if pin is None:
            return dict(result,status="planned",cached=saved is not None,plan_sha256=review.pin)
        require(hmac.compare_digest(pin,review.pin),"replan_required")
        if saved is not None:
            return dict(result,status="inspected",cached=True,retained=True,summary=saved)
        req.policy.guard(db)
        lease=_claim(db,ctx,req,report,review)
        try:
            raw,stamp,calls=_first(db,ctx,req,review,lease)
            meta,summary,retain=_evaluate(review,raw,stamp,req.policy)
            with db.transaction():
                require(_original(db,ctx,job,req,report,lock=True)==review,"replan_required")
                req.policy.guard(db)
                if retain:
                    live._stage(db,lease,meta,raw)
                _terminal(db,lease,"incomplete")
                if retain:
                    require(_saved(db,review,req.policy)==summary,"identity_page_corrupt")
            return dict(result,status="inspected",cached=False,retained=retain,summary=summary,requests=calls)
        except Exception as exc:
            _terminal(db,lease,live._failure(exc,"capture"))
            raise


def main(args):
    if len(args) not in (6,7) or args[0]!=("--plan" if len(args)==6 else "--inspect"):
        return 2
    try:
        first,last=map(date.fromisoformat,args[1:3])
        if args[1:3]!=[str(first),str(last)] or args[3] not in span.ROLES or not all(
                re.fullmatch("[1-9][0-9]{0,2}",x) for x in args[4:6]):
            return 2
        result=execute(first,last,args[3],int(args[4]),int(args[5]),pin=args[6] if len(args)>6 else None)
    except Exception as exc:
        code=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in _FLAGS else diagnostic.reason(exc)
        result=dict(status="withheld",reason=code)
    print(json.dumps(result,sort_keys=True))
    return 0 if result["status"] in ("planned","inspected") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
