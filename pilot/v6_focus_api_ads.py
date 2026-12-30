"""Finite test-host Lingxing OpenAPI SP acquisition for the four-parent pilot.

Only the caller supplies an already secured read-only OpenApi instance. No
credential discovery, store discovery, product publication or ad mutation.
"""
from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import os
import re
import socket
from threading import Event
import time
from types import SimpleNamespace

from psycopg import Error as DatabaseError
from psycopg.pq import TransactionStatus

from lx_collect_routes import Job, SETTINGS
import v6_ad_backfill as backfill
from v6_ad_routes import VARIANTS, QUERY, LOG
from v6_context import current
from v6_deployment import DATABASE, DEPLOYMENT, ENV, PROJECTION_LIMIT_MIB, PROJECTION_MIN_FREE_MIB, STORE
import v6_focus as focus
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT, bounds
import v6_queue as queue
from v6_release import require
import v6_schedule as live
from w12_ad_dispatch import measured,stage,ordered,staged,preserve_timeout


IDS = (6, 10, 4, 3, 5, 1, 48, 49, 50, 51, 52)
REPORTS = (41, 21, 7, 8, 9, 2, 11, 12, 13, 14, 15, 16, 17, 19, 20, 22, 23, 24)
AGES = (0, 1, 2)
_VARIANTS = {1: VARIANTS[LOG], 10: VARIANTS[QUERY], 15: VARIANTS[QUERY]}
_DAY = timedelta(days=1)


def _selection(values,allowed):
    if values is None:
        return allowed
    require(isinstance(values,(list,tuple)) and values and all(type(i) is int for i in values)
            and len(set(values))==len(values) and set(values)<=set(allowed),"invalid_focus_ad_selection")
    return tuple(values)


def _session(db):
    require(os.name=="posix" and os.environ.get(ENV)==DEPLOYMENT and os.path.ismount("/data")
            and db.info.dbname==DATABASE and db.autocommit and db.info.transaction_status==TransactionStatus.IDLE
            and focus.independent() and len(focus.PARENTS)==4 and len(focus.CHILDREN)==28,
            "focus_ad_host_required")
    ctx=current(db)
    shop,sid,profile=bound(db)
    require(shop.lower()==STORE and (shop,sid)==(ctx["store_id"],ctx["sid"])
            and ctx["stage"]=="preview" and ctx["release_kind"]=="focus"
            and ctx["scope_id"]==focus.data_scope(sid),"invalid_focus_ad_binding")
    return ctx,profile


def _jobs(endpoint,sid,profile,day):
    for variant in _VARIANTS.get(endpoint,("",)):
        yield Job(endpoint,sid,str(day),profile,
                  sponsored_type="sp" if endpoint==1 else "",
                  operate_type=variant if endpoint==1 else "",
                  target_type=variant if endpoint in (10,15) else "")


def _bucket(now):
    return now.astimezone(timezone.utc).replace(minute=0,second=0,microsecond=0)


def _task(shop,job,now,age):
    require(isinstance(now,datetime) and now.utcoffset() is not None,"invalid_focus_ad_clock")
    today=now.astimezone(PT).date()
    day=today-age*_DAY
    require(job.report_date==str(day) and age in AGES and (not age or job.endpoint_id not in SETTINGS),
            "invalid_focus_ad_slot")
    if job.endpoint_id==1:
        # No morning exclusion or UTC date substitution. A 102 only describes
        # that request. The next regular hourly pass uses its own PT day.
        expected=dict(sid=job.sid,sponsored_type="sp",operate_type=job.operate_type,
                      log_source="all",start_date=str(day),end_date=str(day))
        require(job.profile_id and job.operate_type in VARIANTS[LOG] and job.filters==expected,
                "invalid_focus_log_request")
    # The queue key excludes phase. Don't collide with legacy :00 intraday,
    # midnight close or the :01/:02 product revision slots. One close per
    # business day and age, even if an hourly invocation is repeated.
    slot=_bucket(now)+timedelta(seconds=3) if not age else bounds(today)[0]+timedelta(seconds=3+age)
    return queue.Task(shop,job.path,live._scope(job),day,"manual" if age else "intraday",slot)


@dataclass(frozen=True)
class _Item:
    job: Job
    task: queue.Task
    age: int
    state: str
    reason: str | None = None

    def public(self):
        return dict(endpoint_id=self.job.endpoint_id,variant=self.job.operate_type or self.job.target_type,
                    day=self.job.report_date,age=self.age,status=self.state,reason=self.reason)


def _authorized(db,ctx,policy,today):
    approved,blocked={},{}
    if not live.ad_authorized(db,ctx,policy.profile):
        return approved,dict.fromkeys(policy.ads,"ad_profile_not_authorized")
    for endpoint in policy.ads:
        try:
            # One unavailable V3 definition must not activate an unverified
            # scope or hide the independently approved endpoints.
            with db.transaction():
                templates=live.approved(db,ctx,replace(policy,ads=(endpoint,)),today)
        except live.AdAuthorizationDenied:
            return {},dict.fromkeys(policy.ads,"ad_profile_not_authorized")
        except InvalidEvidence as exc:
            code=str(exc)
            blocked[endpoint]=code if code in ("ad_contract_mismatch","unregistered_ad_contract",
                                                "invalid_ad_scope_digest") else "v3_not_verified"
        except (KeyError,ValueError,TypeError,OSError,RuntimeError):
            blocked[endpoint]="v3_not_verified"
        except DatabaseError:
            blocked[endpoint]="registry_unavailable"
        else:
            for expected in _jobs(endpoint,ctx["sid"],policy.profile,today):
                key=live._scope(expected)
                if templates.get(key)==expected:
                    approved[key]=expected
    return approved,blocked


def _safe_close_checkpoint(status):
    if status["page"]==0:
        return status["offset"]==0 and status["total"] is None
    return status["total"] is not None and status["offset"]==status["total"]


def _held_timeout(task,prior,now):
    return (task.phase=="manual" and prior["reason"]=="timeout"
            and (prior.get("attempt")==1 or prior.get("attempt")==2 and prior["page"]>0)
            and prior["phase"]==task.phase and prior["report_date"]==task.report_date
            and prior["slot"]==task.slot and prior["batch_id"] is None and prior["lease_until"] is None
            and not prior["paused"] and prior["not_before"]<=now
            and (not prior["gate_until"] or prior["gate_until"]<=now)
            and _safe_close_checkpoint(prior))


def _reopen_timeout(db,task):
    # Only same-PT-day manual close tasks under the collector lock, after
    # _prepare independently proved the gap. Never reset pages, attempts,
    # run identifiers, cooldowns or a different writer's fence.
    preserve_timeout(db,task)
    row=db.execute("""UPDATE v6.sys_capture_checkpoint q
        SET status='retry',updated_at=clock_timestamp()
        FROM v6.sys_capture_fence f
        WHERE (q.store_id,q.endpoint,q.scope_id,q.report_date,q.slot,q.task_key)=
              (f.store_id,f.endpoint,f.scope_id,f.report_date,f.slot,f.task_key)
          AND (q.store_id,q.endpoint,q.scope_id,q.report_date,q.slot,q.task_key)=(%s,%s,%s,%s,%s,%s)
          AND q.phase='manual' AND q.last_batch IS NULL AND q.completed_at IS NULL
          AND q.status='failed' AND q.last_error='timeout'
          AND (q.attempt=1 OR q.attempt=2 AND q.page_no>0)
          AND q.not_before<=clock_timestamp() AND q.lease_id IS NULL AND q.lease_until IS NULL
          AND (q.page_no=0 AND q.next_offset=0 AND q.expected_rows IS NULL
               OR q.page_no>0 AND q.next_offset=q.expected_rows)
          AND (q.slot AT TIME ZONE 'America/Los_Angeles')::date =
              (clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date
          AND NOT EXISTS (SELECT FROM v6.sys_capture_gate g WHERE g.store_id=q.store_id
                  AND g.endpoint=q.endpoint AND (g.paused OR g.not_before>clock_timestamp()))
        RETURNING q.task_key""",(task.store_id,task.endpoint,task.scope_id,task.report_date,task.slot,task.task_key))
    if row.fetchone()!=(task.task_key,):
        raise _Unavailable()


def _prepare(db,ctx,profile,ids,ages):
    # The collector can preflight either group independently or schedule both
    # in one bounded pass. The default plan keeps the original SP-only scope.
    ids=IDS if ids is None else _selection(ids,IDS+REPORTS)
    ages=_selection(ages,AGES)
    policy=live.Policy(profile,ids,hourly=(),history_days=1,ad_history_days=1,
                       storage_path="/data",min_free_mib=PROJECTION_MIN_FREE_MIB,
                       max_db_mib=PROJECTION_LIMIT_MIB)
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        now=live._now(db)
        today=now.astimezone(PT).date()
        require(ctx["published"]<=now and ctx["last"]<=today,"invalid_focus_ad_clock")
        approved,blocked=_authorized(db,ctx,policy,today)
        coverage={}
        for age in ages:
            if not age:
                continue
            day=today-age*_DAY
            group={k:v for k,v in approved.items() if v.endpoint_id not in SETTINGS}
            if group:
                try:
                    with db.transaction():
                        # Reuse each channel's latest header and page checks within the same cutoff.
                        coverage.update(backfill._coverage(db,ctx,group,day,day,now,
                            fresh_since=bounds(today)[0] if age==2 else None))
                except (DatabaseError,InvalidEvidence,ValueError,TypeError,KeyError):
                    # No reliable coverage assessment means no historical request.
                    pass
        items=[]
        for age in ages:
            day=today-age*_DAY
            for endpoint in ids:
                if age and endpoint in SETTINGS:
                    continue
                for job in _jobs(endpoint,ctx["sid"],profile,day):
                    task=_task(ctx["store_id"],job,now,age)
                    reason=blocked.get(endpoint)
                    state="due"
                    if task.scope_id not in approved:
                        state,reason="blocked",reason or "unproven_scope"
                    elif age:
                        receipt=coverage.get((day,task.scope_id))
                        if receipt in backfill.DONE:
                            state,reason="retained",receipt
                        elif receipt not in ("missing","intraday_only","extracted_only","revision_due"):
                            state,reason="blocked","closed_evidence_unverified"
                    if state=="due":
                        prior=queue.status(db,task.store_id,task.task_key)
                        if prior and prior["status"] in ("captured","checked"):
                            state,reason=("blocked","closed_evidence_unverified") if age else ("retained","same_slot")
                        elif prior and prior["status"]=="failed":
                            if age and _held_timeout(task,prior,now):
                                reason="resume_staged_timeout" if prior.get("page") else "resume_manual_timeout"
                            else:
                                state,reason="blocked",prior["reason"] or "failed_task"
                        elif prior and prior.get("page") and _safe_close_checkpoint(prior):
                            reason="resume_staged"
                    items.append(_Item(job,task,age,state,reason))
        try:
            policy.guard(db)
            storage="ready"
        except live.StorageGuard:
            storage="blocked"
    return policy,now,items,storage


def _summary(ctx,now,storage,items):
    return dict(day=str(now.astimezone(PT).date()),release_id=ctx["release_id"],storage=storage,
                counts=dict(Counter(it["status"] for it in items)),items=items)


def plan(db,*,ids=None,ages=None):
    """Read-only account and contract preflight. Never enqueue or perform I/O to Lingxing."""
    ctx,profile=_session(db)
    _,now,items,storage=_prepare(db,ctx,profile,ids,ages)
    return dict(_summary(ctx,now,storage,[it.public() for it in items]),status="planned")


class _Expired(Exception):
    pass


class _Unavailable(Exception):
    pass


class _PriorPending(Exception):
    pass


def _claim(db,task):
    lease=queue.claim(db,socket.gethostname(),store_id=task.store_id,endpoint=task.endpoint,
                      scope_id=task.scope_id,phase=task.phase,task_key=task.task_key,
                      lease_seconds=live.LEASE_SECONDS)
    if lease is None:
        raise _Unavailable()
    require(lease.task_key==task.task_key and lease.phase==task.phase and lease.slot==task.slot,
            "unapproved_focus_ad_lease")
    return lease


class _Lane(live.Ads):
    def __init__(self,db,ctx,policy,now,deadline):
        super().__init__(db,ctx,policy,{"grant":live.SharedGrant()},Event())
        self.slot=_bucket(now)
        self.deadline=deadline

    def authorize(self):
        if time.monotonic()>=self.deadline:
            raise _Expired("time_budget")
        if _bucket(live._now(self.db))!=self.slot:
            raise _Expired("slot_changed")
        if bound(self.db)!=(self.ctx["store_id"],self.ctx["sid"],self.policy.profile):
            raise live.AdAuthorizationDenied("ad_profile_not_authorized")
        super().authorize()

    def _guarded(self,api,job):
        # The caller's API also owns authentication. This proxy is used only by
        # lx_collect._fetch. Each SDK retry signs afresh after reserving budget.
        def sign(token,params):
            self.permit()
            return api.signed_query(token,params)

        def post(url,**kwargs):
            require(url==live.collect.API_ORIGIN+job.path and kwargs.get("follow_redirects") is False,
                    "invalid_focus_ad_destination")
            self.authorize()
            with stage("network"):
                return api.transport.post(url,**kwargs)
        def delay(seconds):
            with stage("quota_wait"):
                api.sleep(seconds)
        return SimpleNamespace(transport=SimpleNamespace(post=post),signed_query=sign,
                               request=api.request,sleep=delay,clock=api.clock)

    def _previous(self,item,key):
        """Resolve only an older D0 slot of this lane under enqueue's row and domain locks."""
        db,task=self.db,item.task
        prior=queue.status(db,task.store_id,key) if not item.age and task.phase=="intraday" else None
        slot=prior.get("slot") if prior else None
        if not (prior and prior["status"] in ("pending","retry","running") and prior["phase"]=="intraday"
                and prior["report_date"]==task.report_date and prior["batch_id"] is None
                and isinstance(slot,datetime) and slot.utcoffset() is not None and slot<task.slot
                and slot.astimezone(PT).date()==task.report_date):
            raise _PriorPending("prior_intraday_pending")
        # Reconstruct the exact :03 key. The legacy scheduler and other phases
        # share the same table and are never eligible for this handoff.
        old=_task(task.store_id,item.job,slot,0)
        if old.slot!=slot or old.task_key!=key:
            raise _PriorPending("prior_intraday_pending")
        # claim enforces the lease, not_before, store binding, endpoint pause,
        # PT day and publication fence. No old slot authorizes a network call.
        lease=_claim(db,old)
        self.authorize()
        if lease.page and lease.total is not None and lease.offset==lease.total:
            try:
                pages=live._receive(db,lease,item.job,self.policy)
                if any(_bucket(page.observed)!=_bucket(old.slot) for page in pages):
                    raise _PriorPending("prior_receipt_unverified")
                self.policy.guard(db)
                # A complete staged page still has to pass this lane's checks
                # before it can be sealed and handed off to the current slot.
                result=self._commit(lease,item.job,pages)
                if result["status"]!="captured":
                    raise _PriorPending("prior_receipt_unverified")
            except live.AdAuthorizationDenied:
                raise
            except (ValueError,live.collect.CaptureError,OSError):
                raise _PriorPending("prior_receipt_unverified") from None
        else:
            # A partial cursor cannot be resumed in another hour. Preserve
            # run_id, page receipts and all staged bytes under the original key.
            require(queue.fail(db,lease,"superseded",max_attempts=1)=="failed","prior_lease_not_retired")
        self.authorize()

    def _acquire(self,item):
        # Old receipt verification or retirement, the new enqueue and its
        # fence commit together. A blocked claim restores the old slot intact.
        db,task=self.db,item.task
        with db.transaction():
            if item.age and item.reason in ("resume_manual_timeout","resume_staged_timeout"):
                _reopen_timeout(db,task)
            key=queue.enqueue(db,task)
            if key!=task.task_key:
                self._previous(item,key)
                if queue.enqueue(db,task)!=task.task_key:
                    raise _PriorPending("prior_intraday_pending")
            return _claim(db,task)

    def _check_item(self,item):
        policy,job,task=self.policy,item.job,item.task
        require(item.state=="due" and job.endpoint_id in policy.ads and job.sid==self.ctx["sid"]
                and job.profile_id==policy.profile and task==_task(self.ctx["store_id"],job,self.slot,item.age),
                "unapproved_focus_ad_task")

    def _commit(self,lease,job,pages):
        return live._complete(self.db,self.ctx,lease,job,pages)

    def capture(self,item,api,token):
        db,policy,job,task=self.db,self.policy,item.job,item.task
        self.authorize()
        policy.guard(db)
        self._check_item(item)
        try:
            lease=self._acquire(item)
        except _PriorPending as exc:
            return dict(status="blocked",reason=str(exc))
        except queue.LeaseLost:
            return dict(status="blocked",reason="lost_lease")
        except _Unavailable:
            return dict(status="waiting",reason="not_due_or_locked")
        self.lease=lease
        phase="capture"
        try:
            self.authorize()
            if lease.page:
                pages=live._receive(db,lease,job,policy)
            else:
                phase="auth"
                grant=self.grant(api,authorize=self.authorize) if token is None else nullcontext(token)
                with grant as key:
                    require(isinstance(key,str) and key,"invalid_focus_ad_grant")
                    phase="capture"
                    pages=live._receive(db,lease,job,policy,self._guarded(api,job),key)
            phase="write"
            self.authorize()
            policy.guard(db)
            with stage("database"),db.transaction():
                result=self._commit(lease,job,pages)
                if result["status"]=="captured" and item.age:
                    proof=backfill._coverage(db,self.ctx,{task.scope_id:job},task.report_date,
                                             task.report_date,live._now(db),expected=result["batch"])
                    require(proof.get((task.report_date,task.scope_id))==result["state"],
                            "unverified_closed_ad_batch")
                self.authorize()
            if result["status"]!="captured":
                return dict(status="failed",reason="validation")
            return dict(status=result["state"],rows=result["rows"],projection=result.get("projection"),
                        isolated_groups=result.get("isolated_groups",0))
        except queue.LeaseLost:
            return dict(status="blocked",reason="lost_lease")
        except live.AdAuthorizationDenied:
            live._withdraw(db,lease)
            raise
        except Exception as exc:
            reason="timeout" if isinstance(exc,_Expired) else live._failure(exc,phase)
            try:
                state=queue.fail(db,lease,reason,retry_after=60 if reason in ("storage","rate_limit") else 0,
                                 max_attempts=1 if isinstance(exc,_Expired) or reason=="validation" else 8)
            except queue.LeaseLost:
                return dict(status="blocked",reason="lost_lease")
            info=dict(status=state,reason=str(exc) if isinstance(exc,_Expired) else reason)
            if isinstance(exc,live.collect.CaptureError) and re.fullmatch(
                    r"(?:http_[1-5][0-9]{2}|provider_[0-9]{1,10})",str(exc)):
                info["provider_status"]=str(exc)
                if job.endpoint_id==1 and info["provider_status"]=="provider_102":
                    from v6_log_response_note import attach
                    attach(info,job,exc)
                    from v6_sp_log_rejection import record
                    record(db,lease,job,exc,info)
            return info
        finally:
            self.lease=None


def run(db,api,*,ids=None,ages=None,token=None,max_jobs=44,max_seconds=1200):
    """One bounded round. To probe just SP products pass ids=(6,), ages=(0,), max_jobs=1."""
    require(type(max_jobs) is int and 1<=max_jobs<=101 and type(max_seconds) is int and
            1<=max_seconds<=3600 and api is not None,"invalid_focus_ad_budget")
    deadline=time.monotonic()+max_seconds
    ctx,profile=_session(db)
    live._lock(db,ctx)
    try:
        with measured() as timing:
            result=_dispatch(db,ctx,api,ids,ages,token,max_jobs,profile,deadline,timing)
        return dict(result,seconds=timing)
    finally:
        release=db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                           ("v6:preview-daemon:"+ctx["store_id"],)).fetchone()
        require(release==(True,),"focus_ad_lock_lost")


def _dispatch(db,ctx,api,ids,ages,token,max_jobs,profile,deadline,timing):
    with stage("preflight"):
        policy,now,items,storage=_prepare(db,ctx,profile,ids,ages)
        lane=_Lane(db,ctx,policy,now,deadline)
        report=[item.public() for item in items]
        attempted=0
        stopped="storage" if storage!="ready" else None
    for index,item in ordered(db,policy,items):
        info=report[index]
        if stopped or attempted>=max_jobs:
            for pending in report:
                if pending["status"]=="due":
                    pending.update(status="deferred",reason=stopped or "job_budget")
            break
        attempted+=1
        if staged(item):
            timing["staged"]+=1
        try:
            result=lane.capture(item,api,token)
        except live.AdAuthorizationDenied:
            result=dict(status="blocked",reason="ad_profile_not_authorized")
        except live.StorageGuard:
            result=dict(status="blocked",reason="storage")
        except _Expired as exc:
            result=dict(status="deferred",reason=str(exc))
        info.update(result)
        if result.get("reason") in ("auth","rate_limit","storage","slot_changed","time_budget",
                                    "ad_profile_not_authorized"):
            stopped=result["reason"]
    complete=all(r["status"] in ("retained","captured","empty") for r in report)
    return dict(_summary(ctx,now,storage,report),status="complete" if complete else "incomplete",
                attempted=attempted)
