"""One authenticated Lingxing read session per pass. No SQL writes or ad mutations."""
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import os
import shutil
import time

from lingxing_openapi_probe import RATE_LIMIT
import lx_collect
from lx_collect_routes import Job, SETTINGS
from lx_contract import V3_VERSION, endpoint_contract
import v6_primary
import v6_schedule as schedule
from v6_deployment import PROJECTION_LIMIT_MIB, PROJECTION_RESERVE_MIB
from v6_lingxing_pg import bound
from v6_metrics import PT
from v6_release import require
from v6_store import Page, canonical, digest, inspect_batch

CONFIG=(47,48,49,50,54,55,57,60,61,62)
REPORTS={3:"SP",11:"SB",21:"SD"}
LIMIT=240
MAX_BYTES=48*1024**2


@dataclass(frozen=True,repr=False)
class Receipt:
    endpoint: int
    day: date
    rows: list
    observed: datetime
    proof: str
    source: str
    bodies: tuple=()

    def evidence(self):
        return dict(endpoint=self.endpoint,day=str(self.day),observed_at=self.observed.isoformat(),
                    proof=self.proof,source=self.source,body_sha256=list(self.bodies))


def capacity(db):
    size=db.execute("SELECT pg_database_size(current_database())").fetchone()[0]
    require(type(size) is int and 0<size<PROJECTION_LIMIT_MIB*1024**2
            and shutil.disk_usage("/data").free>PROJECTION_RESERVE_MIB*1024**2,"collector_capacity")


def scoped(scope,rows,*,day=None):
    store,sid,profile=scope
    for row in rows:
        require(isinstance(row,dict) and str(row.get("profile_id"))==profile
                and str(row.get("profileId",profile))==profile and str(row.get("sid",sid))==str(sid)
                and str(row.get("store_id",store)).upper()==store
                and row.get("currency_code","USD") in (None,"USD")
                and row.get("country_code","US") in (None,"US")
                and (day is None or row.get("report_date")==str(day)),
                "unexpected_ad_identity")


def checked(job,pages,scope,today):
    """Only complete V3 receipts qualify, including the existing independent SD #21 validator."""
    for p in pages:
        require(not p.extracted and p.path==("data",) and p.envelope.get("success",True) is True
                and p.observed.astimezone(PT).date()==today,"invalid_ad_response")
        scoped(scope,p.data,day=None if job.endpoint_id in SETTINGS else date.fromisoformat(job.report_date))
    request,start,end,n,state,issues=inspect_batch(pages,scope[1],version=V3_VERSION)
    require(digest(canonical(request))==schedule._scope(job)
            and start==end==date.fromisoformat(job.report_date)
            and state in ("captured","empty") and not issues["blocking"]
            and n==sum(len(p.data) for p in pages),"unverified_ad_response")
    identity=digest(canonical([job.key,[[p.meta["request_sha256"],p.meta["sha256"]] for p in pages]]))
    return Receipt(job.endpoint_id,start,[r for p in pages for r in p.data],pages[-1].observed,
                   identity,"openapi",tuple(p.meta["sha256"] for p in pages))


class Relay(ExitStack):
    """Use the existing pinned primary, per-route authorizations and provider cooldowns."""
    def __init__(self,db,scope,ctx,today):
        super().__init__()
        self.db,self.scope,self.ctx,self.today=db,scope,ctx,today
        self.api=self.token=self.job=None
        self.allowed=set()
        self.seen=set()
        self.calls=0
        self.deadline=time.monotonic()+600

    def permit(self):
        capacity(self.db)
        require(self.job and self.job.endpoint_id in self.allowed and self.calls<LIMIT
                and time.monotonic()<self.deadline and bound(self.db)==self.scope
                and schedule._now(self.db).astimezone(PT).date()==self.today
                and schedule.ad_authorized(self.db,self.ctx,self.scope[2]),"ad_collection_fenced")
        require(not self.db.execute("""SELECT 1 FROM v6.sys_capture_gate WHERE store_id=%s
                AND endpoint=%s AND (paused OR not_before>clock_timestamp())""",
                (self.scope[0],self.job.path)).fetchone(),"ad_source_cooldown")
        self.calls+=1

    def authorize(self,job):
        if job.endpoint_id in self.allowed:
            return
        spec=endpoint_contract(job.endpoint_id,V3_VERSION)
        row=self.db.execute("""SELECT endpoint,definition_hash,definition FROM v6.sys_contract
            WHERE version=%s AND endpoint_id=%s""",(V3_VERSION,job.endpoint_id)).fetchone()
        require(row and row[0]==spec["path"]==job.path and row[1]==digest(canonical(spec))
                and canonical(row[2])==canonical(spec) and schedule.ad_authorized(self.db,self.ctx,self.scope[2]),
                "ad_endpoint_not_approved")
        self.allowed.add(job.endpoint_id)

    def fetch(self,endpoint,day):
        require(endpoint in CONFIG or endpoint in REPORTS,"invalid_ad_endpoint")
        require(day==self.today if endpoint in SETTINGS else
                self.today-timedelta(days=30)<=day<=self.today,"invalid_ad_window")
        require((endpoint,day) not in self.seen,"duplicate_ad_call")
        self.seen.add((endpoint,day))
        self.job=job=Job(endpoint,self.scope[1],str(day),self.scope[2])
        self.authorize(job)
        if not self.api:
            require(os.name=="posix" and os.environ.get("RUIYI_FOCUS_OPENAPI")=="relay",
                    "missing_primary_relay")
            capacity(self.db)
            api=self.api=self.enter_context(v6_primary.connect(self.scope[1],permit=self.permit))
            api.request=lambda send,*,success_code,declined,rate_limit_codes=(RATE_LIMIT,): api._request_once(
                send,success_code,declined,rate_limit_codes)
            self.token=api.authenticate()
        progress=lx_collect._Progress()
        pages=[]
        size=0
        while progress.status=="partial":
            require(len(pages)<64,"ad_page_limit")
            params=job.request(1000,progress.page+1,progress.count,progress.cursor)
            raw,at=lx_collect._fetch(self.api,self.token,job,params,1.25)
            size+=len(raw)
            require(size<=MAX_BYTES,"ad_size_limit")
            meta=lx_collect._receipt(job,params,at,progress,lx_collect._safe_body(raw),raw,1000)
            pages.append(Page.parse(meta,raw))
        require(progress.status in ("complete","empty") and progress.count==progress.expected,
                "incomplete_ad_collection")
        return checked(job,pages,self.scope,self.today)
