"""One-time, owner-confirmed registration from the previous PT day's SP product report.

The deployment owner and collector use separate connections. Only a full
response captured by this narrowly scoped request can support registration.
No endpoint listing, account discovery, grant reset, or advertising writes.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import hmac
import io
import socket
from threading import Event
import time
from types import SimpleNamespace

from psycopg import Error as DatabaseError

from lx_collect_routes import Job
from lx_contract import V3_VERSION, endpoint_contract
import v6_ad_facts as facts
from v6_focus_api_ads import _session
from v6_lingxing_pg import bound
from v6_metrics import PT, VERSION, InvalidEvidence, bounds
import v6_queue as queue
from v6_release import require
import v6_schedule as live
from v6_store import Page, canonical, digest, ingest, inspect_batch, verify_pages
from v6_deployment import DATA_RESERVE_MIB, REPORT_LIMIT_MIB


_DAY=timedelta(days=1)
_SIZE=1000
_PAGES=64
_LIMIT=48*1024**2
_PENDING="""
    SELECT d.updated_at
    FROM v6.dim_stores d JOIN lx_source.binding x USING(store_id,sid)
    JOIN v6.deployment_binding b USING(store_id,sid)
    WHERE d.store_id=%s AND d.sid=%s AND x.profile_id=%s AND b.stage='preview'
      AND b.database_name=current_database() AND b.deployment='gotonovo-us-test'
      AND d.status=1 AND d.advertising_authorized IS NULL AND d.profile_ids='{}'::text[]
      AND d.marketplace='US' AND d.country_code='US' AND d.currency_code='USD'
      AND d.timezone='America/Los_Angeles' AND x.marketplace='US' AND x.timezone=d.timezone
      AND x.registration_basis='campaign_receipt_and_scoped_mcp_read'
      AND NOT EXISTS(SELECT FROM v6.sys_capture_gate g WHERE g.store_id=d.store_id
          AND g.endpoint=%s AND (g.paused OR g.not_before>statement_timestamp()))
"""
_UPDATE="""
    UPDATE v6.dim_stores d
    SET advertising_authorized=TRUE,profile_ids=ARRAY[%s]::text[],updated_at=clock_timestamp()
    WHERE d.store_id=%s AND d.sid=%s AND d.status=1 AND d.updated_at=%s
      AND d.advertising_authorized IS NULL AND d.profile_ids='{}'::text[]
      AND d.marketplace='US' AND d.country_code='US' AND d.currency_code='USD'
      AND d.timezone='America/Los_Angeles'
      AND EXISTS(SELECT FROM lx_source.binding x WHERE (x.store_id,x.sid)=(d.store_id,d.sid)
                 AND x.profile_id=%s AND x.marketplace='US' AND x.timezone=d.timezone
                 AND x.registration_basis='campaign_receipt_and_scoped_mcp_read')
      AND NOT EXISTS(SELECT FROM v6.sys_capture_gate g WHERE g.store_id=d.store_id
          AND g.endpoint=%s AND (g.paused OR g.not_before>statement_timestamp()))
    RETURNING d.store_id,d.sid,d.advertising_authorized,d.profile_ids
"""
_EVIDENCE="""
   SELECT b.scope,b.received_at,b.verified_at,b.expected_rows,b.page_count,q.completed_at,
          (SELECT min(used_at) FROM v6.sys_capture_request r
             WHERE r.store_id=q.store_id AND r.task_key=q.task_key),
          (SELECT count(*) FROM v6.sys_capture_request r
             WHERE r.store_id=q.store_id AND r.task_key=q.task_key AND r.endpoint=q.endpoint
               AND r.used_at BETWEEN q.slot AND q.completed_at)
   FROM v6.sys_batch b JOIN v6.sys_capture_checkpoint q
     ON q.store_id=b.store_id AND q.last_batch=b.batch_id AND q.endpoint=b.endpoint
        AND q.scope_id=b.scope_id AND q.report_date=b.first_day
   JOIN v6.sys_capture_fence f ON f.store_id=q.store_id AND f.endpoint=q.endpoint AND f.scope_id=q.scope_id
   WHERE b.store_id=%s AND b.sid=%s AND b.batch_id=%s AND b.endpoint=%s AND b.scope_id=%s
    AND b.first_day=%s AND b.first_day=b.last_day AND b.currency='USD'
    AND b.source_kind='response' AND b.contract_version=%s AND b.state='captured'
    AND b.expected_rows=b.received_rows AND b.received_rows>0 AND b.issues->'blocking'='[]'::jsonb
    AND q.task_key=%s AND q.phase='manual' AND q.status='captured' AND q.slot=%s
    AND f.report_date=q.report_date AND f.slot=q.slot AND f.task_key=q.task_key
    AND q.page_no=b.page_count AND q.next_offset=q.expected_rows AND q.expected_rows=b.received_rows
"""
_RECEIPTS="""
    SELECT o.page_no,o.request,o.request_sha256,o.observed_at,o.row_count,o.total,
           o.body_sha256,o.body_gzip,o.gzip_sha256,p.next_offset
    FROM v6.ods_response o JOIN v6.sys_capture_checkpoint q ON q.last_batch=o.batch_id
    JOIN v6.sys_capture_page p ON (p.task_key,p.store_id,p.run_id,p.page_no)=
      (q.task_key,q.store_id,q.run_id,o.page_no)
    WHERE o.batch_id=%s AND q.task_key=%s AND p.page_sha256=o.body_sha256
      AND p.expected_rows=o.total AND p.committed_at BETWEEN o.observed_at AND q.completed_at
    ORDER BY o.page_no
"""


def _check(ok):
    require(ok,"invalid_single_store_ad_evidence")


def _pending(db,scope,*,lock=False):
    rows=db.execute(_PENDING+(" FOR UPDATE OF d" if lock else ""),(*scope,facts.PRODUCT)).fetchall()
    require(len(rows)==1 and bound(db)==scope,"ad_registration_not_pending")
    return rows[0][0]


def _contract(db):
    spec=endpoint_contract(6,V3_VERSION)
    row=db.execute("""SELECT endpoint,definition,definition_hash FROM v6.sys_contract
                        WHERE version=%s AND endpoint_id=6""",(V3_VERSION,)).fetchone()
    require(row and row[0]==spec["path"]==facts.PRODUCT and canonical(row[1])==canonical(spec)
            and row[2]==digest(canonical(spec)),"unregistered_ad_contract")


def _job(scope,now):
    shop,sid,profile=scope
    today=now.astimezone(PT).date()
    job=Job(6,sid,str(today-_DAY),profile)
    task=queue.Task(shop,job.path,live._scope(job),today-_DAY,"manual",
                    bounds(today)[0]+timedelta(seconds=2))
    return job,task


def _identity(job,page):
    _check(not page.extracted and page.data and page.envelope.get("success",True) is True
           and page.meta["endpoint_id"]==6
           and page.meta["endpoint"]==facts.PRODUCT and page.meta["sid"]==job.sid
           and page.meta["profile_id"]==job.profile_id)
    for obj in (page.envelope,*page.data):
        for name,wanted in (("sid",str(job.sid)),("profile_id",job.profile_id),("profileId",job.profile_id)):
            value=obj.get(name)
            _check(value is None or type(value) in (str,int) and str(value)==wanted)
        _check(obj.get("currency_code") in (None,"USD") and obj.get("report_date") in (None,job.report_date)
               and obj.get("sponsored_type") in (None,"SP","sp"))
    for row in page.data:
        _check(str(row.get("profile_id"))==job.profile_id and row.get("report_date")==job.report_date)


def _page(job,progress,raw,observed):
    _check(progress.status=="partial" and progress.page<_PAGES and type(raw) is bytes and raw)
    query=job.request(_SIZE,progress.page+1,progress.count,progress.cursor)
    meta=live.collect._receipt(job,query,observed,progress,live.collect._safe_body(raw),raw,_SIZE)
    page=Page.parse(meta,raw)
    _identity(job,page)
    return page


def _complete_pages(job,task,pages,now):
    _check(bool(pages) and len(pages)<=_PAGES and pages[-1].meta["status"]=="complete")
    previous=task.slot
    for page in pages:
        _check(previous<=page.observed<=now and page.observed.astimezone(PT).date()==task.report_date+_DAY)
        previous=page.observed
        page.meta["capture_state"]="complete"
    scope,first,last,n,state,reasons=inspect_batch(pages,job.sid,version=V3_VERSION)
    _check(first==last==task.report_date and state=="captured" and n>0 and not reasons["blocking"]
           and digest(canonical(scope))==task.scope_id)
    return n


def _verify(db,scope,batch_id,updated):
    _check(isinstance(batch_id,str) and queue.HASH.fullmatch(batch_id))
    _contract(db)
    now=live._now(db)
    job,task=_job(scope,now)
    version=VERSION+"+"+V3_VERSION
    rows=db.execute(_EVIDENCE,(scope[0],job.sid,batch_id,job.path,task.scope_id,
                              task.report_date,version,task.task_key,task.slot)).fetchall()
    _check(len(rows)==1)
    meta,received,verified,n,count,completed,started,requests=rows[0]
    _check(type(count) is int and 1<=count<=_PAGES and type(n) is int and n>0
           and requests>=count and all(isinstance(t,datetime) and t.utcoffset() is not None
               for t in (updated,received,verified,started,completed))
           and updated<=started and task.slot<=started<=received<=verified<=completed<=now
           and digest(canonical(meta))==task.scope_id)
    pages=[]
    limit=_LIMIT
    progress=live.collect._Progress()
    for no,query,sha,at,size,total,raw_hash,zipped,compressed,offset in db.execute(
            _RECEIPTS,(batch_id,task.task_key)):
        _check(no==len(pages)+1<=count and total==n and digest(canonical(query))==sha
               and hashlib.sha256(zipped).digest()==compressed and len(zipped)<=_LIMIT+65536)
        with gzip.GzipFile(fileobj=io.BytesIO(zipped)) as stream:
            raw=stream.read(limit+1)
        limit-=len(raw)
        _check(limit>=0 and digest(raw)==raw_hash and started<=at<=received)
        page=_page(job,progress,raw,at.astimezone(PT).isoformat(timespec="microseconds"))
        _check(canonical(query)==canonical(page.meta["request"]) and size==len(page.data)
               and progress.count==offset)
        pages.append(page)
    _check(len(pages)==count and pages[-1].observed==received
           and _complete_pages(job,task,pages,now)==n)
    trace=[[p.meta["request"],p.observed.isoformat(),p.meta["sha256"],p.meta["total"],"complete"] for p in pages]
    _check(digest(canonical([scope[0],job.path,task.scope_id,version,trace]))==batch_id)
    verify_pages(db,batch_id,pages)
    _check(backfill_state(db,dict(store_id=scope[0],sid=job.sid,stage="preview"),
                          job,task,now,expected=batch_id)=="captured")
    status=live._now(db)
    _check(_job(scope,status)[1]==task)
    proof=digest(canonical(["single-store-sp-registration/1",*scope,task.task_key,batch_id,
                            updated.astimezone(timezone.utc).isoformat(),
                            completed.astimezone(timezone.utc).isoformat(),n,count]))
    return dict(status="eligible",day=job.report_date,rows=n,pages=count,batch_id=batch_id,evidence_id=proof,
                received_at=received.astimezone(PT).isoformat(timespec="seconds"))


def verify(db,batch_id):
    """Read back current evidence on a separate connection. Never infer permission from old reports."""
    _session(db)
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        scope=bound(db)
        return _verify(db,scope,batch_id,_pending(db,scope))


def initialize(db,batch_id,evidence_id):
    """One explicit owner operation. A rejecting database trigger is never disabled."""
    _session(db)
    _check(isinstance(evidence_id,str) and queue.HASH.fullmatch(evidence_id))
    try:
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            require(db.execute("""SELECT current_user::regrole=c.relowner AND current_user=session_user
                  AND NOT c.relrowsecurity FROM pg_class c WHERE c.oid='v6.dim_stores'::regclass""").fetchone()
                    ==(True,),"ad_registration_owner_required")
            scope=bound(db)
            updated=_pending(db,scope,lock=True)
            proof=_verify(db,scope,batch_id,updated)
            require(hmac.compare_digest(evidence_id,proof["evidence_id"]),"ad_registration_proof_changed")
            _check(_pending(db,scope)==updated)
            shop,sid,profile=scope
            rows=db.execute(_UPDATE,(profile,shop,sid,updated,profile,facts.PRODUCT)).fetchall()
            require(rows==[(shop,sid,True,[profile])] and live.ad_authorized(db,dict(store_id=shop,sid=sid),profile)
                    and bound(db)==scope,"ad_registration_write_rejected")
            return dict(proof,status="registered")
    except DatabaseError:
        raise InvalidEvidence("ad_registration_write_rejected") from None


def capture(db,api,*,token=None):
    """Single read-only OpenAPI challenge, for a collector without registry UPDATE."""
    ctx,profile=_session(db)
    scope=ctx["store_id"],ctx["sid"],profile
    require(db.execute("""SELECT NOT has_column_privilege('v6.dim_stores','advertising_authorized','UPDATE')
         AND NOT has_column_privilege('v6.dim_stores','profile_ids','UPDATE')""").fetchone()==(True,),
            "separate_ad_collector_required")
    live._lock(db,ctx)
    try:
        return _capture(db,scope,api,token)
    finally:
        require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                           ("v6:preview-daemon:"+ctx["store_id"],)).fetchone()==(True,),"focus_ad_lock_lost")


def _capture(db,scope,api,token):
    updated=_pending(db,scope)
    _contract(db)
    start=live._now(db)
    job,task=_job(scope,start)
    shop,sid,profile=scope
    policy=live.Policy(profile,(6,),max_pages=_PAGES,max_batch_mib=48,storage_path="/data",
                       min_free_mib=DATA_RESERVE_MIB,max_db_mib=REPORT_LIMIT_MIB)
    policy.guard(db)
    prior=queue.status(db,shop,task.task_key)
    if prior and prior["status"]=="captured":
        return verify(db,prior["batch_id"])
    existing=backfill_state(db,ctx=dict(store_id=shop,sid=sid,stage="preview"),job=job,task=task,stamp=start)
    require(existing in ("missing","intraday_only","extracted_only"),"closed_ad_receipt_exists")
    with db.transaction():
        require(queue.enqueue(db,task)==task.task_key,"ad_registration_queue_changed")
        lease=queue.claim(db,socket.gethostname(),store_id=shop,endpoint=job.path,
                          scope_id=task.scope_id,phase=task.phase,task_key=task.task_key,
                          lease_seconds=live.LEASE_SECONDS)
        require(lease and lease.task_key==task.task_key and not lease.page,"ad_registration_not_due")
    deadline=time.monotonic()+1200
    def guard():
        _check(time.monotonic()<deadline and _job(scope,live._now(db))[1]==task)
        require(_pending(db,scope)==updated,"ad_registration_changed")
    control=SimpleNamespace(db=db,policy=policy,lease=lease,stop=Event(),authorize=guard)
    def sign(key,params):
        live.Ads.permit(control)
        return api.signed_query(key,params)
    def send(url,**kw):
        _check(url==live.collect.API_ORIGIN+facts.PRODUCT and kw.get("follow_redirects") is False)
        guard()
        return api.transport.post(url,**kw)
    phase="auth"
    try:
        guard()
        grant=live.SharedGrant()(api,authorize=guard) if token is None else nullcontext(token)
        with grant as secret:
            _check(isinstance(secret,str) and bool(secret))
            client=SimpleNamespace(transport=SimpleNamespace(post=send),signed_query=sign,
                request=api.request,clock=api.clock,sleep=api.sleep)
            pages=[]
            used=0
            phase="capture"
            progress=live.collect._Progress()
            while progress.status=="partial":
                _check(progress.page<_PAGES)
                params=job.request(_SIZE,progress.page+1,progress.count,progress.cursor)
                raw,at=live.collect._fetch(client,secret,job,params,1.1)
                used+=len(raw)
                _check(used<=_LIMIT)
                pages.append(_page(job,progress,raw,at))
        guard()
        n=_complete_pages(job,task,pages,live._now(db))
        phase="write"
        policy.guard(db)
        queue.renew(db,lease,lease_seconds=live.LEASE_SECONDS)
        with db.transaction():
            queue.assert_owner(db,lease)
            guard()
            info=ingest(db,shop,sid,pages,version=V3_VERSION)
            batch=info["batch"]
            _check(info["state"]=="captured" and info["scope"]==task.scope_id and info["rows"]==n)
            result=facts.project(db,batch)
            _check(result["status"] in ("projected","replayed") and result["source_rows"]==result["projected_rows"]==n)
            for no,p in enumerate(pages,1):
                queue.checkpoint(db,lease,page=no,offset=p.meta["records_through_page"],
                                 page_sha256=p.meta["sha256"],total=n)
            _check(queue.finish(db,lease,batch)=="captured")
            proof=_verify(db,scope,batch,updated)
            guard()
            return proof
    except Exception as exc:
        reason=live._failure(exc,phase)
        if not db.closed:
            queue.fail(db,lease,reason,max_attempts=1)
        raise InvalidEvidence("ad_registration_"+reason) from None


def backfill_state(db,ctx,job,task,stamp,expected=None):
    from v6_ad_backfill import _coverage
    return _coverage(db,ctx,{task.scope_id:job},task.report_date,task.report_date,stamp,expected=expected).get(
        (task.report_date,task.scope_id))
