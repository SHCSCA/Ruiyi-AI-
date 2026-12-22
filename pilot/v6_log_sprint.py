"""Finite, single-store SP #1 intake for the approved 49-window manifest.

Read the exact reviewed queue_log_spans JSON from stdin. The scheduler's
original per-window preflight and write path remain intact. No service,
timer, publication, historical repair, gate changes or broad job claims.
"""
from collections import Counter
from dataclasses import asdict,dataclass,replace
from datetime import date,datetime,timedelta,timezone
import hmac
import json
import re
import sys
import time

from lx_contract import strict_loads
import v6_ad_backfill as fill
import v6_focus_log_gaps as gaps
import v6_log_span as span
import v6_log_span_worker as worker
import v6_queue as queue
import v6_schedule as live
from v6_metrics import InvalidEvidence
from v6_release import require
from v6_store import canonical,digest


MANIFEST="2a1a5b50f1610d35f49388f14f55c871b711e8ef2ec81538a6dbe5363977e6e4"
RUN_DAY=date(2026,12,21)
FIRST,LAST=date(2025,12,27),date(2026,11,29)
HOUR=datetime(2026,12,21,9,tzinfo=timezone.utc)
_DAY=timedelta(days=1)
_RESERVE=35
_HELD={"window_has_originals","prior_span_requires_review","overlapping_log_window",
       "unverified_window_batch","unavailable_window_task","sp_log_span_already_observed"}
_SAFE=_HELD|{"invalid_sprint_input","invalid_sprint_budget","invalid_history_binding",
            "invalid_history_pin","replan_required","another_scheduler_active","outside_history_slot",
            "outside_focus_history","changed_window_version","storage_guard","ad_profile_not_authorized",
            "ad_contract_mismatch","invalid_window_role","unapproved_sp_log_scope","unavailable_window",
            "request_gate","window_pin_changed","missing_explicit_connector","unverified_window_result"}
_STOP={"rate_limit","permission","auth","storage","budget","network","timeout","lost_lease","upstream",
       "ad_profile_not_authorized","unknown","pagination_drift"}


@dataclass(frozen=True)
class Limits:
    start: int
    cutoff: int
    seconds: int
    ad_budget: int=12
    endpoint_budget: int=6

    def __post_init__(self):
        require(all(type(v) is int for v in asdict(self).values())
                and 17<=self.start<self.cutoff<=49 and 5<=self.seconds<=1800
                and self.seconds+_RESERVE<=(self.cutoff-self.start)*60
                and 1<=self.endpoint_budget<=min(10,self.ad_budget) and self.ad_budget<=18,
                "invalid_sprint_budget")

    def room(self,stamp):
        end=HOUR+timedelta(minutes=self.cutoff)
        require(stamp.utcoffset() is not None and HOUR+timedelta(minutes=self.start)<=stamp
                and stamp<end-timedelta(seconds=_RESERVE),"outside_history_slot")
        return min(self.seconds,(end-stamp).total_seconds()-_RESERVE)


@dataclass(frozen=True)
class Window:
    first: date
    last: date
    seconds: int
    cutoff: int
    pin: str


def load(raw):
    require(type(raw) is bytes and 0<len(raw)<=65536,"invalid_sprint_input")
    doc=strict_loads(raw.decode("utf-8-sig"))
    require(isinstance(doc,dict) and hmac.compare_digest(digest(canonical(doc)),MANIFEST)
            and doc["status"]=="plan" and doc["publication"] is False and doc["run_day"]==str(RUN_DAY)
            and doc["first"]==str(FIRST) and doc["last"]==str(LAST) and len(doc["windows"])==49,
            "invalid_sprint_input")
    windows=[]
    last=LAST
    for item in doc["windows"]:
        first=date.fromisoformat(item["first"])
        require(item["last"]==str(last) and item["status"]=="planned" and item["publication"] is False
                and 2<=item["date_count"]==(last-first).days+1<=7
                and item["tasks"]==item["roles"]==7 and queue.HASH.fullmatch(item["plan_sha256"]),
                "invalid_sprint_input")
        windows.append(Window(first,last,item["seconds"],item["cutoff"],item["plan_sha256"]))
        last=first-_DAY
    require(last==FIRST-_DAY,"invalid_sprint_input")
    return tuple(windows)


def _request(ctx,profile,now,window):
    # Reconstruct the ORIGINAL policy for the original hash. The new,
    # explicitly approved transport ceilings are pinned separately below.
    return gaps.request(ctx,profile,now,window.first,window.last,
                        seconds=window.seconds,cutoff_minute=window.cutoff)


def _policy(req,limits):
    return replace(req.policy,ad_budget=limits.ad_budget,endpoint_budget=limits.endpoint_budget)


def _gate(db,ctx):
    gate=db.execute("""SELECT EXISTS(SELECT FROM v6.sys_capture_gate
                  WHERE store_id=%s AND endpoint=%s AND (paused OR not_before>statement_timestamp()))""",
                  (ctx["store_id"],span.ads.LOG)).fetchone()
    require(gate==(False,),"request_gate")


def _state(db,ctx,requests):
    """Cheap negative filter only. Queue state can exclude work, never authorize it."""
    identities={}
    for req in requests:
        jobs=span.jobs(ctx["sid"],req.policy.profile,req.first,req.last)
        for job in jobs:
            key=span.task(ctx,job).task_key
            require(key not in identities,"invalid_sprint_input")
            identities[key]=req.first
    found={}
    for key,status,batch in db.execute("""SELECT task_key,status,last_batch FROM v6.sys_capture_checkpoint
              WHERE store_id=%s AND endpoint=%s AND phase='manual' AND task_key=ANY(%s::text[])""",
              (ctx["store_id"],span.ads.LOG,list(identities))):
        require(key in identities,"invalid_window_role")
        found.setdefault(identities[key],[]).append(status=="captured" and bool(batch))
    return {day:("held" if not all(records) else "stored" if len(records)==7 else "candidate")
            for day,records in found.items()}


@dataclass(frozen=True)
class Candidate:
    req: fill.Request
    window: Window
    items: tuple
    stamp: str


def _review(db,ctx,req,w):
    current,items,report=fill.plan(db,req)
    require(current["release_id"]==ctx["release_id"] and current["scope_id"]==ctx["scope_id"],
            "changed_window_version")
    require(report["storage"]=="ready","storage_guard")
    todo,selection=worker.eligibility(db,ctx,req,items,report)
    require(all(i.state=="missing" and i.job.sponsored_type=="sp" and i.job.endpoint_id==1
                and i.key==span.task(ctx,i.job) for i in todo),"unavailable_window_task")
    if len(todo)==7:
        require(hmac.compare_digest(selection["plan_sha256"],w.pin),"window_pin_changed")
    else:
        # A partially completed original window may only retain its OWN
        # original batch for every day of a finished role. Never borrow a
        # role from a different span, a daily job or an unsuccessful attempt.
        finished=set(span.ROLES)-{i.job.operate_type for i in todo}
        refs=span.ads.select_batches(db,dict(ctx,published=live._now(db)),w.first,w.last,
                                      req.policy.profile,[span.ads.LOG])
        for job in span.jobs(ctx["sid"],req.policy.profile,w.first,w.last):
            if job.operate_type not in finished:
                continue
            saved=queue.status(db,ctx["store_id"],span.task(ctx,job).task_key)
            require(saved and saved["status"]=="captured" and saved["batch_id"] and all(
                (r:=refs.get((d,span.ads.LOG,job.operate_type))) and r.state in fill.DONE
                and r.batch_id==saved["batch_id"] and r.scope_id==live._scope(job)
                and r.source=="response" and r.contract_version==gaps.V3
                for d in req.dates(live._now(db))),"unverified_window_batch")
    return Candidate(req,w,tuple(todo),selection["plan_sha256"])


def _plan(db,ctx,profile,windows,limits,deadline=None):
    now=live._now(db)
    require(now.astimezone(timezone.utc).date()==RUN_DAY,"outside_history_slot")
    live._authorize(db,ctx,profile)
    _gate(db,ctx)
    requests=[_request(ctx,profile,now,w) for w in windows]
    _policy(requests[0],limits).guard(db)
    queue_state=_state(db,ctx,requests)
    approved=[]
    excluded=[]
    for req,w in zip(requests,windows,strict=True):
        if deadline is not None and time.monotonic()>=deadline:
            raise fill.LimitReached()
        state=queue_state.get(req.first)
        if state in ("held","stored"):
            excluded.append([str(w.first),state])
            continue
        try:
            current=_review(db,ctx,req,w)
        except InvalidEvidence as exc:
            if str(exc) not in _HELD:
                raise
            excluded.append([str(w.first),"held"])
            continue
        if current.items:
            approved.append(current)
        else:
            excluded.append([str(w.first),"stored"])
    actual=[[str(c.window.first),c.stamp,[i.key.task_key for i in c.items]] for c in approved]
    pin=digest(canonical(["sp-history-sprint/1",MANIFEST,ctx["store_id"],ctx["sid"],ctx["scope_id"],
                          ctx["release_id"],profile,asdict(limits),actual,excluded]))
    counts=Counter(status for _,status in excluded)
    report=dict(status="planned",plan_sha256=pin,publication=False,windows=len(windows),
                stored=counts["stored"],held=counts["held"],eligible=len(approved),
                tasks=sum(len(c.items) for c in approved),**asdict(limits))
    return approved,report


class Budget(fill.Budget):
    """One global ceiling plus the existing per-window request and time limits."""
    def __init__(self,req,limits,deadline):
        self.maximum=min(300,((limits.seconds+59)//60)*limits.endpoint_budget)
        super().__init__(replace(req,max_seconds=limits.seconds,max_requests=self.maximum))
        self.end=deadline
        self.deadline=min(self.deadline,deadline)

    def enter(self,req):
        self.limit=min(self.maximum,self.used+req.max_requests)
        self.deadline=min(self.end,time.monotonic()+req.max_seconds)
        self.is_set()

    def exhausted(self):
        return self.used>=self.maximum or time.monotonic()>=self.end


class SprintLane(worker.WindowLane):
    def __init__(self,db,ctx,policy,connection,budget,limits):
        super().__init__(db,ctx,policy,connection,budget)
        self.limits=limits

    def authorize(self):
        super().authorize()
        self.limits.room(live._now(self.db))
        if self.lease is not None:
            require(self.lease.attempt==1 and self.lease.phase=="manual"
                    and self.lease.page==self.lease.offset==0 and self.lease.total is None,
                    "unapproved_lease")
        require(gaps.bound(self.db)==(self.ctx["store_id"],self.ctx["sid"],self.policy.profile),
                "invalid_history_binding")


def _before(db,ctx,candidate,item):
    candidate.req.dates(live._now(db))
    live._authorize(db,ctx,candidate.req.policy.profile)
    _gate(db,ctx)
    worker.guard_history(db,ctx,candidate.req)
    require(item in candidate.items and item.state=="missing"
            and queue.status(db,ctx["store_id"],item.key.task_key) is None,"window_pin_changed")
    # Includes ambiguous, partial, unprojected, extracted or unpublished
    # evidence. The normal receive and completion code repeat this guard.
    span._allowed(db,ctx,item.key,item.job)


def _run(db,ctx,limits,deadline,approved,report,progress):
    if not approved:
        return dict(report,status="finished" if not report["held"] else "partial",requests=0,
                    completed_windows=0,completed_roles=0,remaining=0,reason=None)
    req=approved[0].req
    budget=Budget(req,limits,deadline)
    connection=dict(gaps.connection_options(),grant=live.SharedGrant())
    lane=SprintLane(db,ctx,_policy(req,limits),connection,budget,limits)
    completed=roles=0
    failures=[]
    stop=None
    try:
        for expected in approved:
            w,req=expected.window,expected.req
            entry=dict(first=str(w.first),last=str(w.last),completed=0)
            try:
                limits.room(live._now(db))
                budget.enter(req)
                lane.policy.guard(db)
                current=_review(db,ctx,req,w)
                require(current==expected,"window_pin_changed")
                for item in current.items:
                    budget.is_set()
                    _before(db,ctx,current,item)
                    lane.authorize()
                    outcome=lane.capture(item)
                    status=outcome["status"]
                    if status not in fill.DONE:
                        reason=outcome.get("reason",status)
                        entry["reason"]=reason if reason in _STOP|{"validation","waiting"} else "unavailable"
                        if outcome.get("diagnostic"):
                            entry["diagnostic"]=outcome["diagnostic"]
                        if entry["reason"]=="budget" and not budget.exhausted():
                            entry["reason"]="window_budget"
                        elif entry["reason"]!="validation" or entry.get("diagnostic",{}).get("code") in {
                                "invalid_span_identity","unexpected_credentials","unapproved_lease"}:
                            stop=entry["reason"]
                        break
                    saved=queue.status(db,ctx["store_id"],item.key.task_key)
                    require(saved and saved["status"]=="captured" and saved["batch_id"]
                            and saved["reason"] is None,"unverified_window_result")
                    entry["completed"]+=1
                    roles+=1
                if entry["completed"]==len(current.items):
                    completed+=1
            except fill.LimitReached:
                if budget.exhausted():
                    stop=entry["reason"]="budget"
                else:
                    entry["reason"]="window_budget"
            except live.StorageGuard:
                stop=entry["reason"]="storage_guard"
            except InvalidEvidence as exc:
                code=str(exc)
                entry["reason"]=code if code in _SAFE else "unavailable"
                if code not in _HELD:
                    stop=entry["reason"]
            entry["requests"]=budget.used
            if "reason" in entry:
                failures.append(entry)
            if progress:
                progress(entry)
            if stop:
                break
    finally:
        lane.close()
    return dict(report,status="finished" if roles==report["tasks"] and not report["held"] else "partial",
                requests=budget.used,completed_windows=completed,completed_roles=roles,
                remaining=report["tasks"]-roles,reason=stop,failures=failures)


def execute(raw,start,cutoff,seconds,ad_budget=12,endpoint_budget=6,*,pin=None,progress=None):
    limits=Limits(start,cutoff,seconds,ad_budget,endpoint_budget)
    windows=load(raw)
    require(pin is None or type(pin) is str and queue.HASH.fullmatch(pin),"invalid_history_pin")
    with gaps.connection() as (db,scope):
        ctx,profile=gaps._session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        deadline=None
        if pin is not None:
            deadline=time.monotonic()+limits.room(live._now(db))
            live._lock(db,ctx)
        approved,report=_plan(db,ctx,profile,windows,limits,deadline)
        if pin is None:
            return report
        require(hmac.compare_digest(pin,report["plan_sha256"]),"replan_required")
        return _run(db,ctx,limits,deadline,approved,report,progress)


def main(args):
    run=bool(args) and args[0]=="--run"
    if not args or args[0] not in ("--run","--plan") or len(args) not in (4+int(run),6+int(run)):
        return 2
    nums=args[1:-1] if run else args[1:]
    if not all(re.fullmatch("[1-9][0-9]{0,3}",s) for s in nums):
        return 2
    try:
        raw=sys.stdin.buffer.read(65537)
        report=execute(raw,*map(int,nums),pin=args[-1] if run else None,
                       progress=lambda r:print(json.dumps(r,sort_keys=True),file=sys.stderr,flush=True))
    except Exception as exc:
        reason=("budget" if isinstance(exc,fill.LimitReached) else "storage_guard" if isinstance(exc,live.StorageGuard)
                else str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in _SAFE else "unavailable")
        report=dict(status="withheld",reason=reason)
    print(json.dumps(report,sort_keys=True),flush=True)
    return 0 if report["status"] in ("planned","finished") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
