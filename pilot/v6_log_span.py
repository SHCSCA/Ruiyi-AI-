"""One SP operation-log role per immutable 2–7 day OpenAPI response.

The caller proves all seven roles are missing before authorizing a new
window, holds the store lock and supplies the quota-enforcing transport.
The daily reader selects the same original batch for each covered PT day.
No fabricated daily payloads, historical settings or ad mutations.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date,timedelta,timezone

import lx_collect as collect
from lx_contract import V3_VERSION
from lx_collect_routes import Job
import v6_ad_facts as facts
import v6_ad_routes as ads
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence,PT,VERSION,bounds,instant
from v6_operation_fragments import _read_batch
import v6_queue as queue
from v6_sp_log_kinds import matches
from v6_release import days,require
import v6_schedule as live
from v6_store import Page,canonical,digest,ingest,inspect_batch


ROLES=ads.VARIANTS[ads.LOG]
_SIZE=1000
_DAY=timedelta(days=1)


@dataclass(frozen=True)
class SpanJob(Job):
    end_date: str=""

    def __post_init__(self):
        super().__post_init__()
        require(self.endpoint_id==1 and self.profile_id and self.sponsored_type=="sp"
                and self.operate_type in ROLES and str(self.last)==self.end_date
                and 1<=(self.last-self.first).days<=6
                and not any((self.target_type,self.campaign_ids,self.items,self.country,self.advertiser_id,
                             self.department_scope,self.group_type,self.campaign_id)),
                "invalid_sp_log_span")

    @property
    def first(self):
        return date.fromisoformat(self.report_date)

    @property
    def last(self):
        return date.fromisoformat(self.end_date)

    @property
    def kind(self):
        return "span"

    @property
    def filters(self):
        return dict(super().filters,end_date=self.end_date)

    @property
    def scope(self):
        # The first day identifies the queue window. No individual day owns
        # the records; the request contains both actual inclusive boundaries.
        return dict(super().scope,report_date=None)


def jobs(sid,profile,first,last):
    require(type(first) is date and type(last) is date and 1<=(last-first).days<=6,
            "invalid_sp_log_span")
    return tuple(SpanJob(1,sid,str(first),profile,sponsored_type="sp",operate_type=role,end_date=str(last))
                 for role in ROLES)


def task(ctx,job):
    require(type(job) is SpanJob and ctx["stage"]=="preview" and ctx["store_id"].lower()==STORE
            and ctx["sid"]==job.sid,"invalid_sp_log_span")
    scope=digest(canonical(["sp-log-span/1",ctx["stage"],live._scope(job),job.report_date,job.end_date]))
    return queue.Task(ctx["store_id"],job.path,scope,job.first,"manual",bounds(job.last)[1])


def _allowed(db,ctx,lease,job):
    expected=task(ctx,job)
    require(lease.task_key==expected.task_key and lease.phase==expected.phase
            and bound(db)==(ctx["store_id"],job.sid,job.profile_id),"unapproved_lease")
    live._authorize(db,ctx,job.profile_id)
    today=live._now(db).astimezone(PT).date()
    require(max(ctx["first"],today-365*_DAY)<=job.first<job.last<=today-3*_DAY
            and ctx["last"]==today,"outside_focus_history")
    # Check again before network and under the write transaction. Also hold
    # ambiguous, unverified and extracted originals for review, never overwrite.
    existing=db.execute("""SELECT EXISTS (
        SELECT FROM v6.sys_batch b WHERE b.store_id=%s AND b.sid=%s AND b.endpoint=%s
          AND b.first_day<=%s AND b.last_day>=%s
          AND lower(coalesce(b.scope#>>'{filters,sponsored_type}','sp'))='sp'
          AND coalesce(b.scope#>>'{filters,operate_type}',%s) IN (%s,'all')
          AND coalesce(b.scope->>'profile_id',b.scope#>>'{filters,profile_id}',%s)=%s)""",
        (ctx["store_id"],job.sid,job.path,job.last,job.first,job.operate_type,job.operate_type,
         job.profile_id,job.profile_id)).fetchone()
    require(existing==(False,),"sp_log_span_already_observed")


def _identity(job,value):
    require(str(value.get("sid",job.sid))==str(job.sid)
            and str(value.get("profile_id",job.profile_id))==job.profile_id
            and str(value.get("profileId",job.profile_id))==job.profile_id
            and value.get("sponsored_type","sp") in ("sp","SP")
            and ("operate_type" not in value or matches(value,job.operate_type))
            and value.get("currency_code") in (None,"USD"),"invalid_span_identity")


class _Progress:
    """The standard collector hard-codes a single day. #1 uses row offsets."""
    def __init__(self):
        self.expected=None
        self.page=self.count=0
        self.status="partial"
        self.seen=set()

    def advance(self,job,payload,rows,limit):
        _identity(job,payload)
        require(payload.get("success",True) is True and not payload.get("error_details")
                and payload.get("start_date",job.report_date)==job.report_date
                and payload.get("end_date",job.end_date)==job.end_date
                and payload.get("log_source","all")=="all"
                and self.status=="partial","invalid_span_response")
        total=collect._total(payload.get("total"))
        if self.expected is not None and total!=self.expected:
            raise collect.CaptureError("total_drift")
        if len(rows)>limit or self.count+len(rows)>total or (not rows and total):
            raise collect.CaptureError("missing_or_extra_rows")
        signature=digest(canonical(rows))
        if signature in self.seen:
            raise collect.CaptureError("repeated_page")
        self.seen.add(signature)
        self.expected=total
        self.page+=1
        self.count+=len(rows)
        if self.count==total:
            self.status="complete" if total else "empty"


def _operation(job,row,observed):
    _identity(job,row)
    require(str(row.get("profile_id"))==job.profile_id and matches(row,job.operate_type)
            and row.get("sponsored_type") in ("sp","SP") and isinstance(row.get("operate_time"),str),
            "invalid_span_identity")
    at=facts._pacific(row["operate_time"])
    require(job.first<=at.date()<=job.last and at.astimezone(timezone.utc)<=observed.astimezone(timezone.utc)
            and row.get("report_date") in (None,str(at.date())),"outside_sp_log_span")
    return at.date()


def _pages(job,pages):
    """Recheck the exact request chain and ordinal layout before committing."""
    scope,first,last,n,state,issues=inspect_batch(pages,job.sid,version=V3_VERSION)
    require((first,last)==(job.first,job.last) and digest(canonical(scope))==live._scope(job)
            and state in ads.OK and not issues["blocking"],"invalid_span_receipt")
    offset=0
    daily=Counter()
    for no,page in enumerate(pages,1):
        meta=page.meta
        require(not page.extracted and page.path==("data",) and meta["scope"]==job.scope
                and meta["scope_key"]==job.key and meta["page"]==no and meta["endpoint_id"]==1
                and meta["endpoint"]==ads.LOG and meta["profile_id"]==job.profile_id
                and meta["request"]==job.request(_SIZE,no,offset,None) and meta["sha256"]==digest(page.body)
                and meta["total"]==n and meta["records"]==len(page.data),"invalid_span_receipt")
        require(page.observed==instant(meta["observed"]) and page.observed>=bounds(last)[1]
                and pages[0].observed.astimezone(PT).date()==page.observed.astimezone(PT).date()
                and (no==1 or page.observed>=pages[no-2].observed),"invalid_span_clock")
        daily.update(_operation(job,row,page.observed) for row in page.data)
        offset+=len(page.data)
    require(offset==n,"unfinished_backfill")
    return state,daily


def receive(db,ctx,lease,job,policy,api=None,token=None,*,fold_prefix=None):
    """Fetch or replay a whole original. An interrupted cursor cannot be appended."""
    _allowed(db,ctx,lease,job)
    if fold_prefix is not None:
        from v6_log_fold_prefix import eligible,inspect_row
        require(eligible(job,fold_prefix) and not lease.page and lease.attempt==2
                and lease.run_id!=fold_prefix.run and lease.phase=="manual","partial_restart_refused")
    has_fold=False
    require(policy.profile==job.profile_id and policy.ads==(1,) and not policy.hourly,
            "unapproved_sp_log_scope")
    replay=live._restore(db,lease,policy) if lease.page else None
    require(replay is not None or api is not None and bool(token),"missing_span_transport")
    progress=_Progress()
    pages=[]
    used=0
    while progress.status=="partial":
        require(progress.page<policy.max_pages,"ad_page_limit")
        params=job.request(_SIZE,progress.page+1,progress.count,None)
        if replay is None:
            policy.guard(db)
            raw,stamp=collect._fetch(api,token,job,params,1.1)
        else:
            entry=next(replay,None)
            if entry is None:
                raise queue.PageDrift("truncated_manual_receipt")
            saved,raw=entry
            stamp=collect._validate_observed(saved["observed"])
        used+=len(raw)
        require(used<=policy.max_batch_mib*live.MIB,"ad_batch_limit")
        meta=collect._receipt(job,params,stamp,progress,collect._safe_body(raw),raw,_SIZE)
        if replay is not None and canonical(meta)!=canonical(saved):
            raise queue.PageDrift("changed_manual_receipt")
        page=Page.parse(meta,raw)
        require(page.observed>=lease.slot and (not pages or pages[-1].observed<=page.observed and
                pages[0].observed.astimezone(PT).date()==page.observed.astimezone(PT).date()),"invalid_span_clock")
        for row in page.data:
            if fold_prefix is None:
                _operation(job,row,page.observed)
            else:
                _,folded=inspect_row(job,row,page.observed)
                has_fold |= folded
        if replay is None:
            policy.guard(db)
            live._stage(db,lease,meta,raw)
        pages.append(page)
    if replay is not None and (next(replay,None) is not None or progress.count!=lease.total):
        raise queue.PageDrift("extra_manual_receipt")
    for page in pages:
        page.meta["capture_state"]=progress.status
    if has_fold:
        # Only the restricted retry can read this result. It must re-read
        # both runs before reporting day counts. Never project these pages.
        return FoldObservation(pages)
    _pages(job,pages)
    return pages


@dataclass(frozen=True)
class FoldObservation:
    pages: list


def _readback(db,ctx,job,pages,batch,state,daily):
    view={**ctx,"published":live._now(db)}
    refs=ads.select_batches(db,view,job.first,job.last,job.profile_id,[ads.LOG])
    calendar=days(job.first,job.last)
    chosen={}
    for day in calendar:
        ref=refs.get((day,ads.LOG,job.operate_type))
        require(ref and (ref.day,ref.endpoint,ref.variant)==(day,ads.LOG,job.operate_type)
                and ref.batch_id==batch and ref.scope_id==live._scope(job) and ref.state==state
                and ref.reason is None and ref.source=="response" and ref.contract_version==VERSION+"+"+V3_VERSION
                and ref.rows==sum(daily.values()) and ref.first_received_at==pages[0].observed
                and ref.received_at==pages[-1].observed,"invalid_span_selection")
        chosen[day]=day
    # Re-read the actual wire bytes once. A changed field may have multiple
    # DWD rows; count page/row pairs, never projected fields or distinct times.
    originals=Counter()
    for day,no,ordinal,row in _read_batch(db,view,ref,chosen,job.profile_id):
        require(day in chosen and canonical(row)==canonical(pages[no-1].data[ordinal-1]),"invalid_span_original")
        originals[day]+=1
    stored=dict(db.execute("""SELECT event_date_pst,
            count(DISTINCT (split_part(event_id,':',2),split_part(event_id,':',3)))
        FROM v6.dwd_ad_operation_timeline
        WHERE store_id=%s AND sid=%s AND scope_id=%s AND batch_id=%s
          AND profile_id=%s AND ad_type='SP' AND object_type=%s AND event_date_pst BETWEEN %s AND %s
        GROUP BY event_date_pst""",(ctx["store_id"],job.sid,live._scope(job),batch,job.profile_id,
                                    facts.LEVELS[job.operate_type],job.first,job.last)))
    require(originals==daily and stored==dict(daily),"invalid_span_projection")
    return dict(scope="span",days=[str(d) for d in calendar],event_days=[str(d) for d in calendar if d in daily],
                days_without_events=[str(d) for d in calendar if d not in daily],
                rows_by_day={str(d):daily.get(d) for d in calendar},independent_empty_days=[])


def complete(db,ctx,lease,job,pages):
    """One queue task, one response batch, one atomic projection across all its days."""
    require(not isinstance(pages,FoldObservation),"ambiguous_pacific_time")
    queue.renew(db,lease,lease_seconds=live.LEASE_SECONDS)
    with db.transaction():
        current=queue.assert_owner(db,lease)
        _allowed(db,ctx,current,job)
        require(current.page==len(pages) and current.offset==current.total==sum(len(p.data) for p in pages),
                "invalid_manual_checkpoint")
        state,daily=_pages(job,pages)
        info=ingest(db,ctx["store_id"],job.sid,pages,version=V3_VERSION)
        require(info["scope"]==live._scope(job) and info["endpoint"]==ads.LOG and info["state"]==state
                and (info["first"],info["last"])==(job.report_date,job.end_date)
                and info["rows"]==current.total,"wrong_backfill_batch")
        batch=info["batch"]
        projection=None
        if state=="captured":
            projected=facts.project(db,batch)
            projection=projected["status"]
            require(projection in ("projected","replayed") and projected["source_rows"]==current.total
                    and projected["projected_rows"]>=current.total,"invalid_span_projection")
        result=_readback(db,ctx,job,pages,batch,state,daily)
        live._cleanup(db,lease,batch,len(pages))
        queue._update(db,lease,"""status='captured',last_batch=%s,last_error=NULL,
                      completed_at=clock_timestamp(),lease_id=NULL,lease_until=NULL""",(batch,))
        live._authorize(db,ctx,job.profile_id)
        return dict(result,status=state,rows=current.total,projection=projection)


_receive=receive
_complete=complete
