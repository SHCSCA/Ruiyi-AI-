"""A single pinned V6 batch per lookup, verified against its immutable compressed receipts."""
from collections import defaultdict
import gzip
import io

from lx_collect import _Progress, _safe_body, business_rows
from lx_collect_routes import Job, PATHS, SETTINGS
from v6_ad_compare import Batch
from v6_ad_routes import _pages_ok
from v6_campaigns import Snapshot, _validate_pages
from v6_metrics import PT
from v6_release import require
from v6_store import canonical, digest, scope_of
from w9_source_live import CONFIG, REPORTS, Receipt, scoped

_ENDPOINTS={v:k for k,v in PATHS.items()}
_RECEIPTS="""SELECT page_no,request,request_sha256,total,row_count,observed_at,body_sha256,body_gzip,gzip_sha256
              FROM v6.ods_response WHERE batch_id=%s ORDER BY page_no"""
_HEADERS="""SELECT first_day,batch_id,endpoint,scope_id,scope,sid,currency,contract_version,received_at,
          source_kind,state,verified_at>=received_at,expected_rows,received_rows,page_count,
          (issues->'blocking' IS DISTINCT FROM '[]'::jsonb OR
            (endpoint='/pb/openapi/newad/sdProductAdReports' AND state='captured'
             AND issues->>'sd_schema' IS DISTINCT FROM 'sd-product/1'))
       FROM v6.sys_batch WHERE store_id=%s AND sid=%s AND endpoint=ANY(%s::text[])
       AND first_day=last_day AND first_day BETWEEN %s AND %s
       AND received_at<=%s AND verified_at<=%s"""


def select(db,scope,endpoints,first,last,cutoff):
    candidates={}
    seen=set()
    for day,*fields in db.execute(_HEADERS,(*scope[:2],[PATHS[i] for i in endpoints],first,last,cutoff,cutoff)):
        row=Batch(*fields)
        endpoint=_ENDPOINTS[row.endpoint]
        if row.profile not in (None,scope[2]):
            continue
        job=Job(endpoint,scope[1],str(day),scope[2])
        expected=scope_of(row.endpoint,job.filters)
        if "profile_id" in row.scope:
            expected["profile_id"]=scope[2] if row.scope["profile_id"] is not None else None
        if row.filters.get("profile_id") is not None:
            if str(row.filters["profile_id"])!=scope[2]:
                continue
            expected["filters"]["profile_id"]=row.filters["profile_id"]
        if row.filters!=expected["filters"]:
            continue
        require(row.scope==expected and row.scope_id==digest(canonical(expected)),"unverified_ad_scope")
        key=endpoint,day
        if key not in candidates or candidates[key].rank()<row.rank():
            candidates[key]=row
            seen.discard(key)
        elif row.rank()==candidates[key].rank():
            seen.add(key)
    return {key:b for key,b in candidates.items() if key not in seen and b.source=="response"
            and b.currency=="USD" and b.verified and not b.blocking and b.pages>0
            and b.state in ("captured","empty") and b.expected==b.received
            and (b.state=="empty")==(b.received==0)
            and (b.profile or b.filters.get("profile_id") or b.received)}


def pages(db,scope,endpoint,day,batch,*,intraday=False):
    """Read the original, even when a reused setting has no physical ODS row at this batch."""
    job=Job(endpoint,scope[1],str(day),scope[2])
    progress=_Progress()
    checks,hashes,records=[],[],[]
    previous=None
    for n,request,qsha,total,count,at,sha,compressed,gsha in db.execute(_RECEIPTS,(batch.batch_id,)):
        require(qsha==digest(canonical(request)) and digest(bytes(compressed))==bytes(gsha).hex()
                and (previous is None or previous<=at) and progress.status=="partial","invalid_ad_page")
        previous=at
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            raw=stream.read(16*1024**2+1)
        require(len(raw)<=16*1024**2 and digest(raw)==sha,"invalid_ad_page_digest")
        envelope=_safe_body(raw)
        rows=business_rows(endpoint,envelope)
        require(envelope.get("success",True) is True and count==len(rows)
                and total==envelope["total"] and str(request.get("sid"))==str(scope[1]),
                "invalid_ad_page_identity")
        scoped(scope,rows,day=day if endpoint not in SETTINGS else None)
        if endpoint in SETTINGS:
            require(at.astimezone(PT).date()==day,"mixed_ad_snapshot_dates")
            checks.append((n,request,count,total,count,count,True,at))
        else:
            if at.astimezone(PT).date()<day or not intraday and at.astimezone(PT).date()==day:
                return None
            checks.append((n,request,total,count,at))
        if progress.cursor:
            require(request.get("cursor_sha256")==digest(progress.cursor),"invalid_ad_cursor")
        progress.advance(job,envelope,rows,request.get("length",1000))
        hashes.append(sha)
        records.extend(rows)
    if endpoint in SETTINGS:
        ref=Snapshot(endpoint,"",scope[2],batch.batch_id,batch.scope,batch.received_at,
                     batch.version,batch.source,batch.state,batch.pages,batch.received)
        valid=_validate_pages(ref,checks)
    else:
        valid=_pages_ok(batch,day,day,checks)
    require(valid and progress.status in ("complete","empty") and progress.count==batch.received,
            "incomplete_ad_receipt")
    return Receipt(endpoint,day,records,batch.received_at,batch.batch_id,"v6",tuple(hashes))


def settings(db,scope,ctx,today,*,cached=False):
    wanted=(48,49,50) if cached else CONFIG
    chosen=select(db,scope,(*wanted,51,52),today,today,ctx["published"])
    received={}
    methods=defaultdict(set)
    proofs=[]
    for (endpoint,day),batch in chosen.items():
        if endpoint not in (51,52):
            received[endpoint]=pages(db,scope,endpoint,day,batch)
        elif (51,today) in chosen and (52,today) in chosen:
            targets=pages(db,scope,endpoint,day,batch)
            proofs.append(targets.evidence())
            for row in targets.rows:
                if str(row.get("state","")).upper() in ("ENABLED","PAUSED","ARCHIVED"):
                    methods[str(row["campaign_id"]),str(row["ad_group_id"])].add(endpoint)
    return received,methods,proofs


def reports(db,scope,ctx,first,last):
    chosen=select(db,scope,(*REPORTS,19),first,last,ctx["published"])
    by_day={}
    for (endpoint,day),batch in chosen.items():
        receipt=pages(db,scope,endpoint,day,batch,intraday=day==last)
        if receipt is not None:
            by_day[endpoint,day]=receipt
    return by_day


def templates(db,ctx,scope,day,campaigns):
    from v6_focus_timing import directory_bindings
    permitted=sorted(item["campaign_id"] for item in campaigns if item["ad_type"]=="SP"
                     and item["observed_day"]==str(day))
    if not permitted or day!=ctx["last"]:
        return {}
    out={}
    for i in range(0,len(permitted),200):
        subset=set(permitted[i:i+200])
        labels=directory_bindings(db,ctx,scope,day,subset)
        require(labels.keys()<=subset,"invalid_timing_scope")
        out.update(labels)
    return out
