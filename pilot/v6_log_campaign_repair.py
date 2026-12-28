"""Atomic, single-use repair for the two missing SP roles in the reviewed week.

The isolated diagnostic page is a comparison only. The new two-page query
starts at offset zero, and neither the diagnostic nor the five original
roles is ever edited. Both new roles must validate before becoming visible.
"""
from collections import Counter
from dataclasses import dataclass,replace
from datetime import date,datetime,timedelta,timezone
import gzip
import hashlib
import hmac
from io import BytesIO
import json
import sys
import zlib

import lx_collect as collect
import v6_ad_backfill as fill
import v6_ad_facts as facts
import v6_focus_log_gaps as gaps
from v6_focus_release import LOCK as PUBLISH_LOCK
import v6_log_diagnostic as diagnostic
import v6_log_identity_review as review
import v6_log_span as span
import v6_log_span_worker as worker
from v6_metrics import InvalidEvidence,bounds,instant
import v6_queue as queue
from v6_release import require
import v6_schedule as live
from v6_store import canonical,digest


FIRST,LAST=date(2026,11,2),date(2026,11,8)
DAYS=tuple(fill.days(FIRST,LAST))
START=datetime(2026,12,21,9,48,35,tzinfo=timezone.utc)
END=datetime(2026,12,21,9,50,55,tzinfo=timezone.utc)
KEYWORDS,TARGETS="negativeKeywords","negativeTargets"
CAMPAIGN="campaignNegativeKeywords"
PAIR=(KEYWORDS,TARGETS)
_SIBLINGS=set(span.ROLES)-set(PAIR)
_SAFE={"changed_campaign_window","unverified_campaign_sibling","unapproved_campaign_repair",
       "invalid_campaign_prefix","campaign_prefix_changed","invalid_campaign_negative",
       "invalid_group_negative","invalid_campaign_pages","occupied_target_role",
       "incomplete_campaign_repair","campaign_repair_expired","focus_publisher_busy",
       "identity_task_unavailable","identity_page_corrupt","identity_review_exhausted"}
_REOPEN="""
    UPDATE v6.sys_capture_checkpoint SET status='retry',updated_at=clock_timestamp()
    WHERE store_id=%s AND task_key=%s AND run_id=%s AND phase='manual'
      AND status='failed' AND last_error='validation' AND attempt=2 AND last_batch IS NULL
      AND lease_id IS NULL AND lease_until IS NULL AND page_no=0
      AND next_offset=0 AND expected_rows IS NULL AND completed_at IS NULL
"""


@dataclass(frozen=True)
class Prefix:
    witness: str
    occurrences: Counter
    at: datetime


@dataclass(frozen=True)
class Plan:
    original: review.Review
    prefix: Prefix
    siblings: dict
    items: tuple
    pin: str


def _time(now):
    require(now.utcoffset() is not None and START<=now<END,"campaign_repair_expired")
    room=min(95,int((END-now).total_seconds())-35)
    require(room>=5,"campaign_repair_expired")
    return room


def _positive(value):
    return type(value) is int and 0<value<10**31


def _tier(job,row,at):
    from v6_sp_log_kinds import matches
    require(matches(row,job.operate_type),"invalid_campaign_negative")
    span._operation(job,row,at)
    role=row.get("operate_type")
    if role==CAMPAIGN:
        after=row.get("operate_after")
        require(job.operate_type==KEYWORDS and "ad_group_id" in row and row["ad_group_id"] is None
                and "ad_group_name" in row and row["ad_group_name"] is None
                and row.get("change_type")=="create"
                and _positive(row.get("object_id")) and _positive(row.get("campaign_id"))
                and row["object_id"]!=row["campaign_id"] and isinstance(row.get("object_name"),str)
                and row["object_name"].strip() and isinstance(after,list) and len(after)==2
                and all(isinstance(v,dict) for v in after) and {v.get("code") for v in after}=={"NAME","STATUS"},
                "invalid_campaign_negative")
        return "campaign"
    require(role==job.operate_type and _positive(row.get("campaign_id")) and _positive(row.get("ad_group_id"))
            and _positive(row.get("object_id")),"invalid_group_negative")
    return "group"


def _rows(job,rows,at):
    levels=Counter()
    events=Counter()
    for row in rows:
        levels[_tier(job,row,at)]+=1
        events[digest(canonical(row))]+=1
    return levels,events


def _prefix(db,original,policy):
    # Reuse all original diagnostic checks. The row validator can now
    # recognize the campaign enum; its former error count is not an identity.
    summary=review._saved(db,original,policy)
    require(summary and summary["rows"]==1000 and summary["declared"]==1465
            and not summary["different_account_rows"] and not summary["unconfirmed_account_rows"]
            and not summary["outside_range_rows"],"invalid_campaign_prefix")
    task=original.target
    checkpoints=db.execute(review._SEEN,(task.store_id,task.endpoint,original.scope)).fetchall()
    require(len(checkpoints)==1,"invalid_campaign_prefix")
    key,day,slot,run=checkpoints[0][:4]
    pages=db.execute(review._PAGE,(task.store_id,key)).fetchall()
    require(len(pages)==1,"invalid_campaign_prefix")
    no,n,total,sha,committed,meta,blob,zipped,owner=pages[0]
    require((no,n,total,owner)==(1,1000,1465,run) and key==review._task(original,day).task_key
            and hashlib.sha256(blob).digest()==zipped,"invalid_campaign_prefix")
    try:
        with gzip.GzipFile(fileobj=BytesIO(blob)) as stream:
            raw=stream.read(policy.max_batch_mib*live.MIB+1)
    except (OSError,EOFError,zlib.error):
        raise InvalidEvidence("invalid_campaign_prefix") from None
    at=instant(meta["observed"])
    require(digest(raw)==sha==meta["sha256"] and slot<=at<=committed
            and canonical(review._evaluate(original,raw,meta["observed"],policy)[0])==canonical(meta),
            "invalid_campaign_prefix")
    payload=collect._safe_body(raw)
    require(payload["total"]==1465,"invalid_campaign_prefix")
    levels,occurrences=_rows(original.job,collect.business_rows(1,payload),at)
    require(levels=={"campaign":12,"group":988},"invalid_campaign_prefix")
    witness=digest(canonical([original.scope,key,run,sha,zipped.hex(),meta,committed.isoformat()]))
    return Prefix(witness,occurrences,at)


def _fresh(job,pages,prefix):
    state,daily=span._pages(job,pages)
    require(job.operate_type in PAIR and (job.first,job.last)==(FIRST,LAST)
            and pages[0].observed>prefix.at,"invalid_campaign_pages")
    if job.operate_type==KEYWORDS:
        require(state=="captured" and [len(p.data) for p in pages]==[1000,465]
                and [p.meta["request"]["offset"] for p in pages]==[0,1000]
                and all(p.meta["total"]==1465 for p in pages),"invalid_campaign_pages")
    counts=Counter()
    for i,p in enumerate(pages,1):
        levels,observed=_rows(job,p.data,p.observed)
        if i==1 and job.operate_type==KEYWORDS:
            require(observed==prefix.occurrences and levels=={"campaign":12,"group":988},
                    "campaign_prefix_changed")
        counts.update(levels)
    require(counts.total()==sum(daily.values()),"invalid_campaign_pages")
    return dict(campaign=counts["campaign"],group=counts["group"])


def _verify_roles(db,ctx,profile,jobs,known):
    refs=span.ads.select_batches(db,dict(ctx,published=live._now(db)),FIRST,LAST,profile,[span.ads.LOG])
    require(len(refs)==7*len(DAYS) and len(set(known.values()))==len(known),"unverified_campaign_sibling")
    for name,job in jobs.items():
        for day in DAYS:
            ref=refs.get((day,job.path,name))
            require(ref and (ref.day,ref.endpoint,ref.variant)==(day,job.path,name),
                    "unverified_campaign_sibling")
            if name not in known:
                require(ref==span.ads.Batch(day,job.path,name),"occupied_target_role")
            else:
                require(ref.state in span.ads.OK and ref.batch_id==known[name] and ref.source=="response"
                        and ref.contract_version==gaps.V3 and ref.scope_id==live._scope(job)
                        and ref.first_received_at>=bounds(LAST)[1] and ref.reason is None,
                        "unverified_campaign_sibling")


def _plan(db,ctx,req):
    current,daily,report=fill.plan(db,req)
    require(current["release_id"]==ctx["release_id"] and current["scope_id"]==ctx["scope_id"]
            and report["storage"]=="ready" and not report["unavailable_ids"] and not report["unapproved_variants"]
            and report["total_scopes"]==len(daily)==49 and report["eligible"]==14
            and all(i.state=="missing" if i.job.operate_type in PAIR else i.state in fill.DONE for i in daily),
            "unapproved_campaign_repair")
    profile=req.policy.profile
    jobs={j.operate_type:j for j in span.jobs(ctx["sid"],profile,FIRST,LAST)}
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        original=review._original(db,ctx,jobs[KEYWORDS],req,report)
        prefix=_prefix(db,original,req.policy)
        siblings={}
        for name in sorted(_SIBLINGS):
            t=span.task(ctx,jobs[name])
            state=queue.status(db,t.store_id,t.task_key)
            require(state and state["status"]=="captured" and state["batch_id"] and not state["reason"],
                    "unverified_campaign_sibling")
            siblings[name]=state["batch_id"]
        target=span.task(ctx,jobs[TARGETS])
        require(queue.status(db,target.store_id,target.task_key) is None,"occupied_target_role")
        span._allowed(db,ctx,target,jobs[TARGETS])
        _verify_roles(db,ctx,profile,jobs,siblings)
        require(db.execute("""SELECT NOT EXISTS(SELECT FROM v6.sys_capture_checkpoint
                    WHERE store_id=%s AND endpoint=%s AND phase='manual' AND status IN ('pending','running','retry')
                      AND report_date BETWEEN %s AND %s AND slot>%s)""",
                    (target.store_id,target.endpoint,FIRST-timedelta(days=6),LAST,bounds(FIRST)[0])).fetchone()==(True,),
                "overlapping_log_window")
    pin=digest(canonical(["sp-campaign-negative-repair/1",original.pin,prefix.witness,siblings,
                          target.task_key,ctx["release_id"],START.isoformat(),END.isoformat()]))
    items=(fill.Item(jobs[KEYWORDS],original.target,"resume"),fill.Item(jobs[TARGETS],target,"missing"))
    return Plan(original,prefix,siblings,items,pin),report


class RepairLane(worker.WindowLane):
    def __init__(self,db,ctx,req,plan,report):
        self.req,self.plan,self.report=req,plan,report
        self.saved={}
        self.armed=False
        seconds=_time(live._now(db))
        budget=replace(req,max_jobs=2,max_requests=6,max_seconds=seconds)
        gaps.check_slot(budget,live._now(db),len(PAIR))
        super().__init__(db,ctx,req.policy,dict(gaps.connection_options(),grant=live.SharedGrant()),fill.Budget(budget))

    def authorize(self):
        super().authorize()
        _time(live._now(self.db))
        require(review.bound_scope(self.db,self.ctx,self.plan.original),"invalid_history_binding")
        if self.lease:
            old=self.plan.original
            require(self.lease.page==0 and self.lease.offset==0 and self.lease.total is None and
                    ((self.lease.task_key==old.target.task_key and self.lease.attempt==3 and self.lease.run_id==old.run)
                     or (self.lease.task_key==self.plan.items[1].key.task_key and self.lease.attempt==1
                         and self.lease.run_id!=old.run)),"retry_lease_changed")

    def task(self,ctx,job):
        # The hook runs inside the original enqueue+claim transaction.
        task=span.task(ctx,job)
        original=self.plan.original
        if job==original.job:
            require(not self.armed and not self.saved and
                    review._original(self.db,ctx,job,self.req,self.report,lock=True)==original
                    and _prefix(self.db,original,self.policy)==self.plan.prefix,"replan_required")
            require(self.db.execute(_REOPEN,(task.store_id,task.task_key,original.run)).rowcount==1,
                    "retry_lease_changed")
            self.armed=True
        else:
            require(self.armed and set(self.saved)=={KEYWORDS} and job==self.plan.items[1].job
                    and queue.status(self.db,ctx["store_id"],task.task_key) is None,"occupied_target_role")
            span._allowed(self.db,ctx,task,job)
        return task

    def complete_impl(self,db,ctx,lease,job,pages):
        current=queue.assert_owner(db,lease)
        require(current.page==len(pages) and current.total==current.offset==sum(len(p.data) for p in pages)
                and job.operate_type not in self.saved,"invalid_manual_checkpoint")
        tiers=_fresh(job,pages,self.plan.prefix)
        self.saved[job.operate_type]=(job,current,pages,tiers)
        return dict(status="staged")

    def finalize(self):
        db,ctx,proof=self.db,self.ctx,self.plan
        require(set(self.saved)==set(PAIR),"incomplete_campaign_repair")
        jobs={j.operate_type:j for j in span.jobs(ctx["sid"],self.policy.profile,FIRST,LAST)}
        with db.transaction():
            db.execute("SET LOCAL statement_timeout='15s'")
            require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                              (PUBLISH_LOCK,)).fetchone()==(True,),"focus_publisher_busy")
            self.authorize()
            require(fill.v6_context.current(db)["release_id"]==ctx["release_id"]
                    and _prefix(db,proof.original,self.policy)==proof.prefix,"changed_campaign_window")
            _verify_roles(db,ctx,self.policy.profile,jobs,proof.siblings)
            known=dict(proof.siblings)
            result={}
            for name in PAIR:
                job,lease,pages,levels=self.saved[name]
                self.policy.guard(db)
                self.authorize()
                require(_fresh(job,pages,proof.prefix)==levels,"invalid_campaign_pages")
                receipt=span.complete(db,ctx,lease,job,pages)
                status=queue.status(db,ctx["store_id"],lease.task_key)
                require(status and status["status"]=="captured" and status["batch_id"]
                        and receipt["status"] in fill.DONE,"incomplete_campaign_repair")
                known[name]=status["batch_id"]
                result[name]=dict(receipt,levels=levels)
            _verify_roles(db,ctx,self.policy.profile,jobs,known)
            require(_prefix(db,proof.original,self.policy)==proof.prefix,"campaign_prefix_changed")
            self.policy.guard(db)
            self.authorize()
        return result

    def hold(self):
        for _,lease,_,_ in self.saved.values():
            try:
                queue.fail(self.db,lease,"incomplete",max_attempts=1)
            except queue.LeaseLost:
                continue


def execute(*,pin=None):
    require(pin is None or type(pin) is str and queue.HASH.fullmatch(pin),"invalid_history_pin")
    with gaps.connection() as (db,scope):
        ctx,profile=gaps._session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        if pin is not None:
            _time(live._now(db))
            live._lock(db,ctx)
        req=gaps.request(ctx,profile,live._now(db),FIRST,LAST,seconds=95,cutoff_minute=51)
        plan,report=_plan(db,ctx,req)
        summary=dict(first=str(FIRST),last=str(LAST),retained_roles=len(plan.siblings),
                     prefix_rows=1000,expected_keyword_rows=1465,publication=False)
        if pin is None:
            return dict(summary,status="planned",plan_sha256=plan.pin)
        require(hmac.compare_digest(plan.pin,pin),"replan_required")
        lane=RepairLane(db,ctx,req,plan,report)
        success=False
        try:
            for item in plan.items:
                observation=lane.capture(item)
                if observation.get("status")!="staged":
                    return dict(summary,status="withheld",diagnostic=observation.get("diagnostic"),
                                requests=lane.stop.used)
            result=lane.finalize()
            success=True
            return dict(summary,status="finished",completed=result,requests=lane.stop.used)
        finally:
            lane.close()
            if not success:
                lane.hold()


def main(args):
    if not args or args[0] not in ("--plan","--repair") or len(args)!=(2 if args[0]=="--repair" else 1):
        return 2
    try:
        result=execute(pin=args[1] if len(args)==2 else None)
    except Exception as exc:
        code=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in _SAFE else diagnostic.reason(exc)
        result=dict(status="withheld",reason=code)
    print(json.dumps(result,sort_keys=True))
    return 0 if result["status"] in ("planned","finished") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
