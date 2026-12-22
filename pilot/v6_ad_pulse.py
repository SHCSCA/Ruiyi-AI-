"""Independent, single-store advertising intake ledger and PC controls."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path
from fastapi import APIRouter, HTTPException, Query, Request

from v6_context import current
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import require
from v6_store import canonical, connect, digest

router = APIRouter(prefix="/api/v2/ads")
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
HEALTH = timedelta(minutes=6)
QUIET = timedelta(minutes=5)
GRACE = timedelta(minutes=5)
_TABLES = ("timing_run","timing_member","timing_refresh","timing_heartbeat")


def install(db):
    """Deployment-only API; never run on the HTTP or collector path."""
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('lx_source.timing_schema',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def installed(db):
    return db.info.dbname==DATABASE and db.execute("""
        SELECT count(*)=4 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='lx_source' AND c.relkind='r' AND c.relname=ANY(%s::text[])""",
        (list(_TABLES),)).fetchone()==(True,)


def _validate(ctx,scope):
    require(ctx["stage"]=="preview" and ctx['store_id'].lower()==STORE and
            (ctx['store_id'],ctx['sid'])==scope[:2], "store_not_authorized")


@dataclass(frozen=True)
class Run:
    day: date
    phase: str
    started: datetime
    received: datetime | None
    finished: datetime
    campaigns: int | None
    shards: int | None
    budgets: int | None
    bids: int | None
    pages: int | None
    error: str | None
    retry: datetime | None

    def public(self):
        return dict(day=self.day,started_at=self.started,received_at=self.received,committed_at=self.finished,
                    timing_campaigns=self.campaigns,budget_shards=self.shards,timing_budget_events=self.budgets,
                    bid_events=self.bids,pages=self.pages)


def _hour(stamp):
    # One slot per *elapsed* hour, including both Pacific fall-back 01:00s.
    return stamp.astimezone(timezone.utc).replace(minute=0,second=0,microsecond=0)


# Keep raw bytes in PG. A timestamp in the operation log alone cannot prove
# that a full in-day campaign observation was acquired in that hour.
_HOUR_PAGES = """
    SELECT t.run_id,t.report_day,t.phase,t.started_at,t.received_at,t.finished_at,
           t.campaign_count,t.shard_count,t.budget_count,t.bid_count,t.page_count,t.error_code,t.retry_at,
           m.ordinal,c.capture_id,c.tool_id,c.filters,c.expected,c.page_count,c.first_seen,c.last_seen,
           p.page_no,p.row_count,p.receipt_id,r.acquired_at,r.byte_sha256,r.attrs->>'at',
           (c.sid=t.sid AND c.profile_id=t.profile_id AND c.first_day=t.report_day AND c.last_day=t.report_day
            AND c.status=CASE WHEN c.expected=0 THEN 'empty' ELSE 'checked' END
            AND c.first_seen>=t.started_at AND c.last_seen<=c.reviewed_at AND c.reviewed_at<=t.finished_at
            AND r.origin='lingxing-mcp' AND r.object_name=c.tool_id
            AND r.byte_sha256=encode(sha256(r.content),'hex')
            AND r.attrs->'query'=c.filters || jsonb_build_object('page',p.page_no)
            AND r.attrs-'query'-'at'='{}'::jsonb) IS TRUE
    FROM lx_source.timing_run t
    JOIN lx_source.timing_member m USING(store_id,run_id)
    LEFT JOIN lx_source.ad_capture c USING(store_id,capture_id)
    LEFT JOIN lx_source.ad_page p USING(store_id,capture_id)
    LEFT JOIN lx_source.receipt r USING(store_id,receipt_id)
    WHERE t.store_id=%s AND t.sid=%s AND t.profile_id=%s
      AND t.report_day BETWEEN %s AND %s AND t.phase IN ('hour','refresh') AND t.error_code IS NULL
      AND t.started_at>=%s AND t.started_at<%s AND t.finished_at<=%s
    ORDER BY t.run_id,m.ordinal,p.page_no
"""


def _verified_hour(scope,run,rows):
    """Check all original page links and the campaign / budget shards / bid layout."""
    from v6_lingxing_read import CAMPAIGN, LOG, request
    if len(rows)!=run.pages or any(row[-1] is not True for row in rows):
        return False
    previous=run.started
    ids=set()
    budgets=0
    members=[list(part) for _,part in groupby(rows,key=lambda r:r[0])]
    if len(members)!=run.shards+2:
        return False
    for i,pages in enumerate(members,1):
        ordinal,capture,tool,filters,count,n,lo,hi=pages[0][:8]
        if ordinal!=i or len(pages)!=n or not previous<=lo<=hi<=run.received:
            return False
        previous=hi
        if i==1:
            if tool!=CAMPAIGN or count!=run.campaigns:
                return False
            extra=dict(ads_strategy=["TimingTactics"])
        elif i==len(members):
            if tool!=LOG or count!=run.bids:
                return False
            extra=dict(operate_type=["bid"])
        else:
            group=filters.get("campaign_id")
            if (tool!=LOG or not isinstance(group,list) or not group
                    or not all(isinstance(cid,str) for cid in group)
                    or len(set(group))!=len(group) or ids.intersection(group)):
                return False
            ids.update(group)
            budgets+=count
            extra=dict(operate_type=["budget"],module_name=["TimingTactics"],campaign_id=group)
        try:
            query=request(tool,scope[2],run.day,run.day,**extra)
        except InvalidEvidence:
            return False
        del query["page"]
        if filters!=query or sum(r[9] for r in pages)!=count:
            return False
        trace=[]
        for number,row in enumerate(pages,1):
            page,_,receipt,at,sha,stamp,_=row[8:]
            if (page!=number or not lo<=at<=hi or number==1 and at!=lo or number==n and at!=hi
                    or stamp!=at.astimezone(timezone.utc).isoformat()):
                return False
            attrs=dict(query=dict(query,page=number),at=stamp)
            if receipt!=digest(canonical([scope[0],"lingxing-mcp",tool,sha,attrs])):
                return False
            trace.append([stamp,sha])
        if capture!=digest(canonical([*scope,tool,query,trace])):
            return False
    return previous==run.received and len(ids)==run.campaigns and budgets==run.budgets


def _hour_coverage(db,scope,now):
    """Only completed elapsed hours count. A folded Pacific 01:00 occurs twice."""
    today=now.astimezone(PT).date()
    oldest=today-2*DAY
    cutoff=_hour(now)
    records=db.execute(_HOUR_PAGES,(*scope,oldest,today,bounds(oldest)[0],cutoff,now)).fetchall()
    covered=set()
    for header,group in groupby(records,key=lambda r:r[:13]):
        run=Run(*header[1:])
        slot=_hour(run.started)
        if (slot not in covered and oldest<=run.day<=today and slot<cutoff
                and run.phase in ("hour","refresh") and run.error is None
                and run.started.astimezone(PT).date()==run.day==run.finished.astimezone(PT).date()
                and run.started<=run.received<=run.finished<=now
                and _verified_hour(scope,run,[r[13:] for r in group])):
            covered.add(slot)
    result=[]
    for day in (today,today-DAY,oldest):
        lo,hi=bounds(day)
        stop=min(cutoff,hi)
        missing=[]
        found=0
        slot=lo
        while slot<stop:
            if slot in covered:
                found+=1
            elif missing and missing[-1]["end"]==slot:
                missing[-1]["end"]=slot+HOUR
            else:
                missing.append(dict(start=slot,end=slot+HOUR))
            slot+=HOUR
        result.append(dict(day=day,expected=(stop-lo)//HOUR,covered=found,missing=missing))
    return result


@dataclass(frozen=True)
class Snapshot:
    now: datetime
    heartbeat: datetime | None
    requested: datetime | None
    last: Run | None
    success: Run | None
    closed: dict[date,Run]
    roster: frozenset[date]

    @property
    def today(self):
        return self.now.astimezone(PT).date()

    @property
    def online(self):
        return self.heartbeat is not None and self.now-HEALTH<=self.heartbeat<=self.now

    @property
    def pending(self):
        return bool(self.requested and self.requested.astimezone(PT).date()==self.today
                    and (not self.success or self.requested>self.success.started))

    @property
    def cooling(self):
        return bool(self.last and self.last.day==self.today and self.last.error and self.last.retry>self.now)

    def next_job(self):
        if not self.cooling:
            if not self.success or self.success.day!=self.today or _hour(self.success.started)<_hour(self.now):
                return self.today,"hour"
            if self.pending:
                return self.today,"refresh"
        # Never invent an earlier campaign roster from today's template list.
        if self.now.astimezone(PT).hour==0 and self.now.astimezone(PT).minute<5:
            return None
        if self.cooling and self.last.error in ("network","provider","unavailable"):
            return None
        for age in (1,2):
            day=self.today-age*DAY
            if day not in self.roster:
                continue
            prior=self.closed.get(day)
            if prior and not prior.error:
                continue
            if prior and prior.retry>self.now:
                if prior.error in ("network","provider","unavailable"):
                    return None
                continue
            return day,"close"
        return None

    def submission(self):
        if self.pending:
            return "coalesced"
        if self.cooling or not self.online:
            return "cooldown"
        if (self.success and self.success.finished>self.now-QUIET or
            self.requested and self.requested>self.now-QUIET):
            return "cooldown"
        return "queued"

    def public(self,admin):
        day=self.today
        yesterday=day-DAY
        close=self.closed.get(yesterday)
        done=close is not None and not close.error
        failed=self.last if self.last and self.last.error and self.last.day==day else None
        if self.pending:
            status="pending" if self.online and not failed else "failed" if failed else "stale"
        elif failed:
            status="failed"
        elif not self.success:
            status="unavailable"
        elif (not self.online or self.success.day!=day or
              self.now>_hour(self.success.started)+timedelta(hours=1)+GRACE):
            status="stale"
        else:
            status="ready"
        yesterday_state=("checked" if done else "no_roster" if yesterday not in self.roster
                         else "failed" if close and close.error else "pending")
        return dict(status=status,timezone=PT.key,server_time=self.now,day=day,worker_online=self.online,
                    last_heartbeat=self.heartbeat,interval_minutes=60,pending=self.pending,
                    may_refresh=bool(admin and self.submission()=="queued"),
                    last_success=self.success.public() if self.success else None,
                    last_error=dict(day=failed.day,at=failed.finished,reason=failed.error,retry_at=failed.retry)
                    if failed else None,
                    yesterday=dict(day=yesterday,status=yesterday_state,received_at=close.received if done else None,
                                   timing_budget_events=close.budgets if done else None,
                                   bid_events=close.bids if done else None))


def clock(db):
    return db.execute("SELECT clock_timestamp()").fetchone()[0]


def snapshot(db,scope):
    now=clock(db)
    day=now.astimezone(PT).date()
    meta=db.execute("""SELECT (SELECT last_seen FROM lx_source.timing_heartbeat WHERE store_id=%s),
        (SELECT max(requested_at) FROM lx_source.timing_refresh WHERE store_id=%s),
        ARRAY(SELECT DISTINCT first_day FROM lx_source.ad_capture
              WHERE store_id=%s AND sid=%s AND profile_id=%s AND tool_id='ad_campaign_report'
              AND filters->'ads_strategy'='["TimingTactics"]'::jsonb AND first_day=last_day
              AND first_day BETWEEN %s AND %s AND status IN ('checked','empty'))""",
        (scope[0],scope[0],*scope,day-2*DAY,day-DAY)).fetchone()
    runs=db.execute("""WITH recent AS (
        SELECT * FROM lx_source.timing_run WHERE store_id=%s AND sid=%s AND profile_id=%s
    ), chosen AS (
        (SELECT * FROM recent WHERE phase<>'close' ORDER BY finished_at DESC LIMIT 1)
        UNION
        (SELECT * FROM recent WHERE phase<>'close' AND error_code IS NULL ORDER BY finished_at DESC LIMIT 1)
        UNION
        (SELECT DISTINCT ON(report_day) * FROM recent WHERE phase='close' AND report_day>=%s
         ORDER BY report_day,finished_at DESC)
    )
    SELECT c.report_day,c.phase,c.started_at,c.received_at,c.finished_at,c.campaign_count,c.shard_count,
           c.budget_count,c.bid_count,c.page_count,c.error_code,c.retry_at,
           m.n,m.pages,m.received,m.same_scope
    FROM chosen c CROSS JOIN LATERAL (
        SELECT count(*) n,sum(a.page_count) pages,max(a.last_seen) received,
               bool_and(a.sid=c.sid AND a.profile_id=c.profile_id AND a.first_day=c.report_day
                        AND a.last_day=c.report_day AND a.first_seen>=c.started_at
                        AND a.reviewed_at<=c.finished_at) same_scope
        FROM lx_source.timing_member r JOIN lx_source.ad_capture a USING(store_id,capture_id)
        WHERE r.store_id=c.store_id AND r.run_id=c.run_id
    ) m ORDER BY c.finished_at DESC""",(*scope,day-2*DAY)).fetchall()
    last=success=None
    closed={}
    for record in runs:
        run=Run(*record[:12])
        if run.error is None:
            require(record[12:]==(run.shards+1+int(run.phase!='close'),run.pages,run.received,True),
                    'unverified_timing_members')
        if run.phase=="close":
            closed[run.day]=run
        else:
            last=last or run
            if not run.error:
                success=success or run
    return Snapshot(max(now,clock(db)),meta[0],meta[1],last,success,closed,frozenset(meta[2]))


def submit(db,scope):
    # Independent from the long-running provider transaction. Double clicks
    # share one request, while the acquisition mutex protects all consumers.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:timing-request',0))")
    s=snapshot(db,scope)
    decision=s.submission()
    if decision=="queued":
        db.execute("INSERT INTO lx_source.timing_refresh(store_id,requested_at) VALUES (%s,%s)",
                   (scope[0],s.now))
        s=snapshot(db,scope)
    return s,decision


def _status(request,store_id,release_id,write):
    from v6_data_routes import response
    q=request.query_params
    if set(q)!={"store_id","release_id"} or len(q.multi_items())!=2 or q['release_id']!=str(release_id):
        raise HTTPException(422,"请核对店铺与版本。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权访问这家店铺。")
    admin=getattr(getattr(request.state,"principal",None),"role",None)=="admin"
    if write and not admin:
        raise HTTPException(403,"仅管理员可请求更新广告数据。")
    with connect() as db,db.transaction():
        if not write:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=current(db,store_id,release_id=release_id)
        if not installed(db):
            raise HTTPException(503,"广告采集状态暂不可用。")
        scope=bound(db)
        _validate(ctx,scope)
        if write:
            state,decision=submit(db,scope)
        else:
            state,decision=snapshot(db,scope),None
        details=state.public(admin)
        if not write:
            details["hour_coverage"]=_hour_coverage(db,scope,state.now)
        return response(dict(store_id=ctx["store_id"],stage=ctx['stage'],release_id=ctx["release_id"],
                             independent_snapshot=True,request_state=decision,**details),
                        202 if decision in ("queued","coalesced") else 200)


@router.get("/capture-status")
def status(request:Request,store_id:str,release_id:int=Query(gt=0,lt=2**63)):
    return _status(request,store_id,release_id,False)


@router.post("/capture-refresh")
async def refresh(request:Request,store_id:str,release_id:int=Query(gt=0,lt=2**63)):
    from starlette.concurrency import run_in_threadpool
    async for part in request.stream():
        if part:
            raise HTTPException(422,"广告更新不接受自定义参数或凭据。")
    return await run_in_threadpool(_status,request,store_id,release_id,True)
