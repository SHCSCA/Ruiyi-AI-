"""Strict validation of a failed #1 prefix. Old and new attempts never share cursors.

Only a first-attempt validation failure with a nonempty, incomplete and
fully committed page prefix is eligible. Old rows remain under the original
run. All their occurrences must survive the new, complete response.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import gzip
import hashlib
from io import BytesIO
import math
import zlib

import lx_collect as collect
from lx_contract import V3_VERSION
import v6_ad_facts as facts
import v6_log_span as span
from v6_metrics import InvalidEvidence,PT,instant
from v6_release import require
import v6_schedule as live
from v6_store import Page,canonical,digest,inspect_batch


_FAILED="""
    SELECT q.run_id::text,q.updated_at,q.page_no,q.next_offset,q.expected_rows
    FROM v6.sys_capture_checkpoint q JOIN v6.sys_capture_fence f
      USING(store_id,endpoint,scope_id,report_date,slot,task_key)
    WHERE q.store_id=%s AND q.task_key=%s AND q.endpoint=%s AND q.scope_id=%s
      AND q.report_date=%s AND q.slot=%s AND q.phase='manual' AND q.status='failed'
      AND q.attempt=1 AND q.last_error='validation' AND q.run_id IS NOT NULL
      AND q.page_no>0 AND q.next_offset>0 AND q.next_offset<q.expected_rows
      AND q.last_batch IS NULL AND q.completed_at IS NULL AND q.not_before<=statement_timestamp()
      AND q.lease_id IS NULL AND q.lease_until IS NULL
      AND NOT EXISTS (SELECT FROM v6.sys_capture_gate g WHERE g.store_id=q.store_id
          AND g.endpoint=q.endpoint AND (g.paused OR g.not_before>statement_timestamp()))
      AND NOT EXISTS (SELECT FROM v6.sys_capture_page p WHERE p.store_id=q.store_id
          AND p.task_key=q.task_key AND p.run_id<>q.run_id)
      AND NOT EXISTS (SELECT FROM v6.sys_product_inflight i WHERE i.store_id=q.store_id
          AND i.task_key=q.task_key AND i.run_id<>q.run_id)
"""
_PAGES="""
    SELECT p.page_no,p.next_offset,p.expected_rows,p.page_sha256,p.committed_at,
           i.meta,i.body_gzip,i.compressed_sha256
    FROM v6.sys_capture_page p LEFT JOIN v6.sys_product_inflight i
      USING(store_id,task_key,run_id,page_no)
    WHERE p.store_id=%s AND p.task_key=%s AND p.run_id=%s ORDER BY p.page_no
"""
_RESTART="""
    UPDATE v6.sys_capture_checkpoint
       SET status='retry',run_id=gen_random_uuid(),page_no=0,next_offset=0,
           expected_rows=NULL,updated_at=clock_timestamp()
     WHERE store_id=%s AND task_key=%s AND run_id=%s AND updated_at=%s
       AND phase='manual' AND status='failed' AND last_error='validation'
       AND attempt=1 AND lease_id IS NULL AND last_batch IS NULL
       AND page_no=%s AND next_offset=%s AND expected_rows=%s
    RETURNING run_id::text
"""


@dataclass(frozen=True)
class Prefix:
    run: str
    updated: datetime
    pages: int
    rows: int
    total: int
    signature: str
    events: Counter


def _events(job,pages):
    records=Counter()
    for no,page in enumerate(pages,1):
        for ordinal,row in enumerate(page.data,1):
            day=span._operation(job,row,page.observed)
            signature=digest(canonical(row))
            try:
                changes=list(facts._events(row,job.filters,signature,no,ordinal))
            except (KeyError,TypeError,AttributeError,ArithmeticError):
                raise InvalidEvidence("partial_projection_invalid") from None
            require(changes and all(d==day and event["event_id"]==f"{signature}:{no}:{ordinal}:{seq}"
                    and event["object_type"]==facts.LEVELS[job.operate_type]
                    for seq,(d,event) in enumerate(changes,1)),"partial_projection_invalid")
            records[day,signature]+=1
    return records


def _read(db,task,job,policy,run,updated,n,offset,total):
    require(1<=n<policy.max_pages and 0<offset<total<=policy.max_pages*span._SIZE
            and offset<=n*span._SIZE,"invalid_partial_chain")
    calls=[stamp for stamp, in db.execute("""SELECT used_at FROM v6.sys_capture_request
            WHERE store_id=%s AND endpoint=%s AND task_key=%s AND used_at BETWEEN %s AND %s
            ORDER BY used_at""",(task.store_id,task.endpoint,task.task_key,task.slot,updated))]
    require(len(calls)>n,"invalid_partial_permits")
    progress=span._Progress()
    remaining=policy.max_batch_mib*live.MIB
    pages=[]
    trace=[]
    previous=task.slot
    for i,entry in enumerate(db.execute(_PAGES,(task.store_id,task.task_key,run)),1):
        no,through,declared,sha,committed,meta,body,zipped=entry
        require(no==i<=n and declared==total and isinstance(meta,dict) and progress.status=="partial",
                "invalid_partial_chain")
        require(isinstance(body,bytes) and hashlib.sha256(body).digest()==zipped,"invalid_partial_digest")
        try:
            with gzip.GzipFile(fileobj=BytesIO(body)) as stream:
                raw=stream.read(remaining+1)
        except (OSError,zlib.error,EOFError):
            raise InvalidEvidence("invalid_partial_digest") from None
        remaining-=len(raw)
        require(remaining>=0,"ad_batch_limit")
        require(digest(raw)==sha==meta.get("sha256"),"invalid_partial_digest")
        stamp=collect._validate_observed(meta.get("observed"))
        at=instant(stamp)
        require(previous<=at<=committed<=updated and any(previous<=call<=at for call in calls)
                and (not pages or pages[0].observed.astimezone(PT).date()==at.astimezone(PT).date()),
                "partial_clock_mismatch")
        request=job.request(span._SIZE,i,progress.count,None)
        notice=collect._receipt(job,request,stamp,progress,collect._safe_body(raw),raw,span._SIZE)
        require(canonical(meta)==canonical(notice) and progress.expected==total and through==progress.count
                and progress.status=="partial","invalid_partial_chain")
        page=Page.parse(notice,raw)
        require(not page.extracted and page.path==("data",),"invalid_partial_source")
        pages.append(page)
        previous=committed
        trace.append([no,through,total,sha,zipped.hex(),digest(canonical(meta)),committed.isoformat()])
    require(len(pages)==n and progress.count==offset and calls[-1]>=previous,"invalid_partial_chain")
    scope,first,last,count,state,issues=inspect_batch(pages,job.sid,version=V3_VERSION)
    # Only the missing suffix is allowed. Reuse the reviewed SP history-note
    # exception without declaring an incomplete page chain complete.
    failures=set(issues["blocking"])
    required={"partial_rows","unfinished_collection"}
    if failures!=required:
        from v6_sp_history_note import review
        require(required<failures and review(pages,scope,job.sid,first,last,failures-required),
                "invalid_partial_source")
    require(state in ("partial","quarantine") and (first,last,count)==(job.first,job.last,offset)
            and digest(canonical(scope))==live._scope(job),"invalid_partial_source")
    signature=digest(canonical(["sp-prefix/1",task.task_key,run,updated.isoformat(),trace,
                                [t.isoformat() for t in calls]]))
    return Prefix(run,updated,n,offset,total,signature,_events(job,pages))


def inspect(db,task,job,req,*,lock):
    args=task.store_id,task.task_key,task.endpoint,task.scope_id,task.report_date,task.slot
    rows=db.execute(_FAILED+(" FOR UPDATE OF q,f NOWAIT" if lock else ""),args).fetchall()
    require(len(rows)==1,"unavailable_retry_task")
    old=_read(db,task,job,req.policy,*rows[0])
    calls=math.ceil(old.total/span._SIZE)
    rounds,tail=divmod(calls-1,min(req.policy.ad_budget,req.policy.endpoint_budget))
    require(calls<=req.max_requests and rounds*60+math.ceil(1.1*(tail+1))<=req.max_seconds,
            "invalid_history_budget")
    return old


def restart(db,task,old):
    found=db.execute(_RESTART,(task.store_id,task.task_key,old.run,old.updated,old.pages,
                               old.rows,old.total)).fetchone()
    require(found and found[0] and found[0]!=old.run,"partial_restart_refused")
    return found[0]


def verify(db,job,lease,policy,pages,old):
    """Check the original bytes again inside the final publication transaction."""
    require(lease.run_id!=old.run and lease.attempt==2 and lease.page==0
            and lease.offset==0 and lease.total is None,"partial_restart_refused")
    require(sum(len(p.data) for p in pages)==old.total,"partial_totals_changed")
    previous=_read(db,lease,job,policy,old.run,old.updated,old.pages,old.rows,old.total)
    require(previous==old,"partial_archive_changed")
    require(old.events<=_events(job,pages),"partial_events_missing")
