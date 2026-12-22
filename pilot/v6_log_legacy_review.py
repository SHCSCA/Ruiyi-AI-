"""Single-use repair of the unproven SP #1 sample week, 2026-11-30 to 12-06.

Ordinary workers must never relax their gap guards. This lane recognizes
exactly the twelve old samples, checks each row against the bound profile,
stages seven new originals, then appends the entire edition in one transaction.
No publisher, DDL, stored credential, profile lookup or old-row modification.
"""
from collections import Counter,defaultdict
from dataclasses import dataclass
from datetime import date,timedelta
import gzip
import hashlib
import hmac
import json
import re
import sys

import lx_collect as collect
import lx_contract
import v6_ad_backfill as fill
import v6_ad_facts as facts
import v6_ad_routes as ads
import v6_focus_log_gaps as gaps
from v6_focus_release import LOCK as PUBLISH_LOCK
from v6_lingxing_pg import bound
import v6_log_span as span
from v6_metrics import InvalidEvidence,PT,VERSION,bounds
from v6_operation_fragments import _PAGES
import v6_queue as queue
from v6_release import days,require
import v6_schedule as live
from v6_store import Page,canonical,digest,ingest,scope_of,verify_page_rows


FIRST,LAST=date(2026,11,30),date(2026,12,6)
DATES=days(FIRST,LAST)
V1=VERSION+"+"+lx_contract.VERSION
ROLES=("campaigns","adGroups","productAds","keywords","negativeKeywords")
# Day, end, origin, state, variant -> observed count, declared count, pages.
EXPECTED={(FIRST,LAST-timedelta(days=1),"extracted","captured",role):(n,n,p)
          for role,n,p in zip(ROLES,(2845,18,26,73,2731),(3,1,1,1,3),strict=True)}
EXPECTED.update({(LAST,LAST,"response","captured",role):(n,n,1)
                 for role,n in zip(ROLES,(482,11,19,21,598),strict=True)})
EXPECTED.update({(LAST,LAST,"response","partial",role):(100,n,1)
                 for role,n in (("campaigns",482),("negativeKeywords",598))})
_INVENTORY="""
    SELECT b.batch_id,b.scope_id,b.scope,b.first_day,b.last_day,b.source_kind,b.state,
           b.received_rows,b.expected_rows,b.page_count,b.contract_version,b.currency,
           b.received_at,b.verified_at,b.issues->'blocking'
    FROM v6.sys_batch b
    WHERE b.store_id=%s AND b.sid=%s AND b.endpoint=%s AND b.first_day<=%s AND b.last_day>=%s
      AND lower(coalesce(b.scope#>>'{filters,sponsored_type}','sp'))='sp'
      AND coalesce(b.scope#>>'{filters,operate_type}','')<>'portfolios'
    ORDER BY b.batch_id
"""


@dataclass
class Evidence:
    witness: str
    events: dict
    counts: dict
    labels: dict|None=None


def _key(job,row,stamp):
    day=span._operation(job,row,stamp)
    # Retain multiplicity and every wire field. Do not merge same-second
    # actions. Identity values and personnel never leave this private check.
    return (day,job.operate_type),digest(canonical(row))


def _inventory(db,ctx,profile,now):
    require(bound(db)==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
    records=db.execute(_INVENTORY,(ctx["store_id"],ctx["sid"],ads.LOG,LAST,FIRST)).fetchall()
    require(len(records)==len(EXPECTED),"unexpected_log_inventory")
    expected=dict(EXPECTED)
    trace=[]
    counters={False:defaultdict(Counter),True:defaultdict(Counter)}
    names={}
    jobs={j.operate_type:j for j in span.jobs(ctx["sid"],profile,FIRST,LAST)}
    for entry in records:
        bid,key,doc,lo,hi,origin,state,n,total,pages,version,currency,received,verified,blocked=entry
        role=doc["filters"]["operate_type"]
        identity=lo,hi,origin,state,role
        require(expected.pop(identity,None)==(n,total,pages) and version==V1
                and queue.HASH.fullmatch(bid) and currency=="USD" and received<=verified<=now
                and blocked==(["partial_rows"] if state=="partial" else []),"unexpected_log_inventory")
        job=jobs[role]
        require(doc==scope_of(ads.LOG,job.filters) and digest(canonical(doc))==key,
                "unexpected_log_scope")
        saved=db.execute(_PAGES,(ctx["store_id"],ctx["sid"],ads.LOG,bid,key,received,now)).fetchall()
        require(len(saved)==pages,"invalid_legacy_page")
        seen=0
        stamps=[]
        receipts=[]
        for i,record in enumerate(saved,1):
            first,last,count,scope,kind,no,query,qhash,at,size,reported,sha,blob,zipped=record
            require((first,last,count,scope,kind,no)==(lo,hi,pages,doc,origin,i)
                    and 0<size<=1000 and reported==total and bounds(hi)[1]<=at<=received
                    and digest(canonical(query))==qhash and scope_of(ads.LOG,query)==doc
                    and (query.get("start_date"),query.get("end_date"))==(str(lo),str(hi))
                    and query.get("offset",0)==seen and hashlib.sha256(blob).digest()==zipped,
                    "invalid_legacy_page")
            page=Page.parse(dict(request=query,observed=at,sha256=sha,records=size,endpoint_id=1),
                            gzip.decompress(blob))
            require(page.extracted==(origin=="extracted") and str(page.envelope.get("total",total))==str(total),
                    "invalid_legacy_page")
            span._identity(job,page.envelope)
            verify_page_rows(db,bid,no,page,size)
            for ordinal,raw in enumerate(page.data,1):
                (day,variant),signature=_key(job,raw,at)
                require(lo<=day<=hi,"invalid_legacy_day")
                # Even an unprojected partial sample must be replayable with
                # the real operation parser, including each changed field.
                changes=list(facts._events(raw,doc["filters"],bid,no,ordinal))
                require(changes and all(d==day for d,_ in changes),"invalid_legacy_event")
                counters[state=="partial"][day,variant][signature]+=1
                if role in ("campaigns","negativeKeywords"):
                    names[signature]=raw
            receipts.append((no,qhash,sha,zipped.hex(),at.isoformat(),size,reported))
            seen+=size
            stamps.append(at)
        require(seen==n and max(stamps)==received,"invalid_legacy_page")
        trace.append([bid,key,str(lo),str(hi),origin,state,n,total,version,received.isoformat(),
                      verified.isoformat(),receipts])
    require(not expected,"unexpected_log_inventory")
    full,partial=counters[False],counters[True]
    require(sum(v.total() for v in full.values())==6824 and sum(v.total() for v in partial.values())==200,
            "unexpected_log_inventory")
    # These are overlapping observations of the same source, not 200 more
    # operations. Preserve even an older occurrence absent from a later page.
    events={k:full[k]|partial[k] for k in full.keys()|partial.keys()}
    counts={str(day):{role:full.get((day,role),Counter()).total() for role in ROLES} for day in DATES}
    return Evidence(digest(canonical(trace)),events,counts,names)


def _match(proof,saved):
    require(set(saved)==set(span.ROLES),"incomplete_log_set")
    observed=defaultdict(Counter)
    for role,(job,lease,pages) in saved.items():
        require(job.operate_type==role and (job.first,job.last)==(FIRST,LAST),"invalid_log_job")
        for page in pages:
            for raw in page.data:
                key,signature=_key(job,raw,page.observed)
                observed[key][signature]+=1
    require(all(v<=observed[k] for k,v in proof.events.items()),"legacy_events_missing")


def task(ctx,job):
    require((job.first,job.last)==(FIRST,LAST),"invalid_log_job")
    ordinary=span.task(ctx,job)
    domain=digest(canonical(["sp-log-legacy/1",ordinary.scope_id]))
    return queue.Task(ctx["store_id"],ads.LOG,domain,FIRST,"manual",bounds(LAST)[1])


def _queue(db,ctx,req,now):
    jobs=span.jobs(ctx["sid"],req.policy.profile,FIRST,LAST)
    tasks={j:task(ctx,j) for j in jobs}
    ids={t.task_key for t in tasks.values()}
    overlapping=db.execute("""SELECT task_key FROM v6.sys_capture_checkpoint WHERE store_id=%s
            AND endpoint=%s AND phase='manual' AND report_date BETWEEN %s AND %s AND slot>%s
            AND status IN ('running','retry','pending')""",
            (ctx["store_id"],ads.LOG,FIRST-6*timedelta(days=1),LAST,bounds(FIRST)[0]))
    require(all(key in ids for key, in overlapping),"overlapping_log_window")
    trace=[]
    items=[]
    for job,t in tasks.items():
        prior=queue.status(db,t.store_id,t.task_key)
        if prior:
            require(prior["status"] in ("pending","retry","running") and not prior["batch_id"]
                    and prior["not_before"]<=now and not prior["paused"]
                    and (not prior["lease_until"] or prior["lease_until"]<=now)
                    and (not prior["gate_until"] or prior["gate_until"]<=now)
                    and (not prior["page"] or prior["total"]==prior["offset"]),"legacy_task_held")
        trace.append([t.task_key,None if not prior else [prior[k] for k in
                      ("status","attempt","page","offset","total","reason")]])
        items.append(fill.Item(job,t,"resume" if prior else "missing"))
    return items,trace


def _plan(db,ctx,req):
    active,items,report=fill.plan(db,req)
    require(active["release_id"]==ctx["release_id"] and active["scope_id"]==ctx["scope_id"]
            and report["storage"]=="ready" and not report["unavailable_ids"]
            and not report["unapproved_variants"] and report["eligible"]==0
            and report["total_scopes"]==len(items)==49
            and all(i.state in ("review_day","review_version","review_receipt") for i in items),
            "legacy_window_not_eligible")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout='20s'")
        now=live._now(db)
        proof=_inventory(db,ctx,req.policy.profile,now)
        todo,checkpoints=_queue(db,ctx,req,now)
    pin=digest(canonical(["sp-log-legacy-review/1",report["plan_sha256"],proof.witness,checkpoints]))
    return proof,todo,dict(status="planned",first=str(FIRST),last=str(LAST),plan_sha256=pin,
                           old_rows=6824,partial_rows=200,old_daily_rows=proof.counts,
                           tasks=len(todo),seconds=req.max_seconds,cutoff=req.cutoff_minute,publication=False)


class ReviewLane(fill.Lane):
    task=staticmethod(task)

    def __init__(self,db,ctx,req):
        super().__init__(db,ctx,req.policy,dict(gaps.connection_options(),grant=live.SharedGrant()),fill.Budget(req))
        self.saved={}

    def receive(self,db,ctx,lease,job,policy,api=None,token=None):
        # This is the sole exception to the ordinary missing-only guard.
        # No old task key or receipt is reused for the new response.
        require(task(ctx,job).task_key==lease.task_key and lease.phase=="manual"
                and bound(db)==(ctx["store_id"],job.sid,job.profile_id)
                and job.profile_id==policy.profile and policy.ads==(1,),"invalid_log_job")
        replay=live._restore(db,lease,policy) if lease.page else None
        pages=[]
        size=0
        progress=span._Progress()
        while progress.status=="partial":
            self.authorize()
            policy.guard(db)
            require(progress.page<policy.max_pages,"ad_page_limit")
            query=job.request(1000,progress.page+1,progress.count,None)
            if replay is None:
                raw,stamp=collect._fetch(api,token,job,query,1.1)
            else:
                entry=next(replay,None)
                if not entry:
                    raise queue.PageDrift("truncated_legacy_response")
                meta,raw=entry
                stamp=collect._validate_observed(meta["observed"])
            size+=len(raw)
            require(size<=policy.max_batch_mib*live.MIB,"ad_batch_limit")
            notice=collect._receipt(job,query,stamp,progress,collect._safe_body(raw),raw,1000)
            if replay is not None and canonical(meta)!=canonical(notice):
                raise queue.PageDrift("changed_legacy_response")
            page=Page.parse(notice,raw)
            require(page.observed>=lease.slot,"invalid_span_clock")
            for row in page.data:
                span._operation(job,row,page.observed)
            if replay is None:
                policy.guard(db)
                live._stage(db,lease,notice,raw)
            pages.append(page)
        if replay is not None and (next(replay,None) is not None or progress.count!=lease.total):
            raise queue.PageDrift("extra_legacy_response")
        for p in pages:
            p.meta["capture_state"]=progress.status
        span._pages(job,pages)
        return pages

    def complete(self,db,ctx,lease,job,pages):
        current=queue.assert_owner(db,lease)
        require(current.page==len(pages) and current.offset==current.total==sum(len(p.data) for p in pages)
                and job.operate_type not in self.saved,"invalid_manual_checkpoint")
        self.saved[job.operate_type]=(job,current,pages)
        return dict(status="staged")

    def verify_saved(self,proof):
        _match(proof,self.saved)

    def finalize(self,proof):
        """Append all seven batches together. Old releases keep their cutoff."""
        db,ctx=self.db,self.ctx
        self.authorize()
        self.verify_saved(proof)
        with db.transaction():
            db.execute("SET LOCAL statement_timeout='25s'")
            require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                               (PUBLISH_LOCK,)).fetchone()==(True,),"focus_publisher_busy")
            require(fill.v6_context.current(db)["release_id"]==ctx["release_id"],"changed_window_version")
            before=live._now(db)
            require(ctx["published"]<before and
                    _inventory(db,ctx,self.policy.profile,before).witness==proof.witness,"changed_legacy_evidence")
            results={}
            for role in span.ROLES:
                self.authorize()
                self.policy.guard(db)
                job,lease,pages=self.saved[role]
                current=queue.assert_owner(db,lease)
                require(current.page==len(pages) and current.total==current.offset
                        and current.task_key==task(ctx,job).task_key,"invalid_manual_checkpoint")
                state,daily=span._pages(job,pages)
                info=ingest(db,ctx["store_id"],job.sid,pages,version=lx_contract.V3_VERSION)
                require(not info.get("replayed") and info["scope"]==live._scope(job) and info["endpoint"]==ads.LOG
                        and info["state"]==state and (info["first"],info["last"])==(str(FIRST),str(LAST))
                        and info["rows"]==current.total,"wrong_backfill_batch")
                batch=info["batch"]
                if state=="captured":
                    projected=facts.project(db,batch)
                    require(projected["status"]=="projected" and projected["source_rows"]==current.total
                            and projected["projected_rows"]>=current.total,"invalid_span_projection")
                results[role]=span._readback(db,ctx,job,pages,batch,state,daily)
                live._cleanup(db,lease,batch,len(pages))
                queue._update(db,lease,"""status='captured',last_batch=%s,last_error=NULL,
                              completed_at=clock_timestamp(),lease_id=NULL,lease_until=NULL""",(batch,))
            # Re-select once all roles exist. Only the next product release
            # may expose the new originals.
            at=live._now(db)
            refs=ads.select_batches(db,dict(ctx,published=at),FIRST,LAST,self.policy.profile,[ads.LOG])
            require(len(refs)==49 and len({r.batch_id for r in refs.values()})==7
                    and all(r.state in ads.OK and r.source=="response" and r.contract_version==gaps.V3
                            and r.first_received_at>=bounds(LAST)[1] for r in refs.values()),
                    "incomplete_log_set")
            require(at>before and bound(db)==(ctx["store_id"],ctx["sid"],self.policy.profile),
                    "invalid_history_binding")
            self.policy.guard(db)
            self.authorize()
        return results

    def release_staged(self):
        # Keep the completed page checkpoints for a subsequent, re-pinned
        # offline replay. Never reset the run_id or clear a provider gate.
        for _,lease,_ in self.saved.values():
            try:
                queue.fail(self.db,lease,"incomplete",max_attempts=8)
            except queue.LeaseLost:
                continue


def execute(seconds,cutoff,*,pin=None):
    require(type(seconds) is int and 5<=seconds<=280 and cutoff in (5,20,59),"invalid_history_budget")
    require(pin is None or type(pin) is str and queue.HASH.fullmatch(pin),"invalid_history_pin")
    with gaps.connection() as (db,scope):
        ctx,profile=gaps._session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        now=live._now(db)
        req=gaps.request(ctx,profile,now,FIRST,LAST,seconds=seconds,cutoff_minute=cutoff)
        if pin is not None:
            gaps.check_slot(req,now,0)
            live._lock(db,ctx)
        proof,todo,result=_plan(db,ctx,req)
        if pin is None:
            return result
        require(hmac.compare_digest(result["plan_sha256"],pin),"replan_required")
        gaps.check_slot(req,live._now(db),13)
        lane=ReviewLane(db,ctx,req)
        committed=False
        try:
            for item in todo:
                observation=lane.capture(item)
                if observation["status"]!="staged":
                    return dict(result,status="withheld",reason=observation.get("reason",observation["status"]),
                                requests=lane.stop.used)
            results=lane.finalize(proof)
            committed=True
            return dict(result,status="finished",completed=results,requests=lane.stop.used)
        finally:
            lane.close()
            if not committed:
                lane.release_staged()


def main(args):
    if len(args) not in (3,4) or args[0]!=("--fill" if len(args)==4 else "--plan") or not all(
            re.fullmatch("[1-9][0-9]{0,2}",s) for s in args[1:3]):
        return 2
    try:
        result=execute(int(args[1]),int(args[2]),pin=args[3] if len(args)==4 else None)
    except Exception as exc:
        safe={"invalid_history_pin","invalid_history_budget","outside_history_slot","another_scheduler_active",
              "legacy_window_not_eligible","unexpected_log_inventory","unexpected_log_scope","invalid_legacy_page",
              "invalid_legacy_day","invalid_legacy_event","changed_legacy_evidence","overlapping_log_window",
              "legacy_task_held","legacy_events_missing","incomplete_log_set","focus_publisher_busy",
              "changed_window_version","replan_required","invalid_history_binding","invalid_span_projection",
              "invalid_span_selection","row_readback_mismatch","page_readback_mismatch"}
        reason=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in safe else type(exc).__name__
        result=dict(status="withheld",reason=reason)
    print(json.dumps(result,sort_keys=True))
    return 0 if result["status"] in ("planned","finished") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
