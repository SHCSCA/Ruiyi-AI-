"""Archive held SP/brand originals without promoting unknown metrics to zero.

Each raw page belongs to one immutable, non-business manifest. Only an
explicit operator request for a previously failed, absent report may fetch.
"""
from datetime import date
import gzip
import time

from psycopg.pq import TransactionStatus

from lx_contract import strict_loads
from v6_context import current
from v6_gap_attempts import latest
from v6_gap_audit import _original
from v6_history_worker import CheckedReader,_reserved
from v6_lingxing_pg import receipt
from v6_lingxing_read import AD_PRODUCT,CAMPAIGN,clean_keys
from v6_metrics import PT
from v6_read import snapshot
from v6_release import require
from v6_store import canonical,digest
import v6_report_gaps as gaps
import v6_mcp_product as sp
import v6_mcp_brand as brand

KIND="incomplete_ad_day_gzip_v1"
_LAYOUT={"sp":(sp,AD_PRODUCT,sp.ADDITIVE,("sp",)),
         "brand":(brand,CAMPAIGN,brand._CORE,("sb","sbv","hsa"))}


def _state(raw,name):
    if name not in raw:
        return "missing"
    if raw[name] is None:
        return "null"
    return "placeholder" if raw[name] in ("","-","--","—") else "value"


def _counts(row):
    v=sp._values(row)
    require(all(v[k] is None or v[k]>=0 for k in ("impressions","clicks","orders","ad_units")),
            "negative_history_count")
    return v


def _page(scope,day,feed,no,raw):
    mod,_,fields,types=_LAYOUT[feed]
    require(isinstance(raw,bytes) and 0<len(raw)<16*1024**2,"invalid_history_bytes")
    doc=strict_loads(raw)
    require(isinstance(doc,dict) and clean_keys(doc),"invalid_history_envelope")
    info=doc.get("data")
    require(all(isinstance(x,dict) and x.get("success") is True and type(x.get("code")) is int
                and x["code"]==1 for x in (doc,info)),"invalid_history_envelope")
    count,rows=info.get("recordsFiltered"),info.get("data")
    require(type(count) is int and 0<count<=mod.MAX_PAGES*mod.LENGTH and
            0<(no-1)*mod.LENGTH+1<=count and isinstance(rows,list) and
            len(rows)==1+min(mod.LENGTH,count-(no-1)*mod.LENGTH) and
            all(isinstance(x,dict) for x in rows),"invalid_history_page")
    head=rows[0]
    require(all(head.get(k) is None for k in ("ad_id","campaign_id","profile_id","ad_group_id","key"))
            and all(x.get("report_date") in (None,str(day),f"{day} - {day}")
                    and x.get("currency_code") in (None,"USD") and x.get("store_country") in (None,"US")
                    and (x.get("sponsored_type") is None or x["sponsored_type"] in types)
                    for x in (doc,info,*rows)),"invalid_history_scope")
    _counts(head)
    states={k:_state(head,k) for k in fields}
    require(any(v!="value" for v in states.values()),"complete_header_requires_regular_review")
    return count,head,states,rows[1:]


def _inspect(scope,day,feed,packets):
    require(feed in _LAYOUT and type(day) is date and packets,"invalid_history_review")
    mod,_,fields,types=_LAYOUT[feed]
    require(len(packets)<=mod.MAX_PAGES,"invalid_history_page")
    seen=set()
    valued=dict.fromkeys(fields,0)
    first=prior=sp._recovery_time(day,packets[0][0])
    for i,(at,query,raw) in enumerate(packets,1):
        t=sp._recovery_time(day,at)
        require(t>=prior and t.astimezone(PT).date()==first.astimezone(PT).date() and
                canonical(query)==canonical(mod.parameters(scope[2],day,i)),"invalid_history_query")
        prior=t
        n,head,states,items=_page(scope,day,feed,i,raw)
        marker=canonical([n,states,sp._values(head)])
        if i==1:
            signature=marker
            require(len(packets)==(n+mod.LENGTH-1)//mod.LENGTH,"incomplete_history_pages")
        require(marker==signature,"historical_summary_changed")
        for row in items:
            require(row.get("profile_id")==scope[2] and row.get("store_country")=="US" and
                    str(row.get("store_name")).lower()==scope[0].lower() and row.get("sponsored_type") in types,
                    "invalid_history_identity")
            ids=("campaign_id","ad_group_id","ad_id") if feed=="sp" else ("campaign_id",)
            identity=str(row.get(ids[-1]))
            require(all(sp.NUMERIC_ID.fullmatch(str(row.get(k))) for k in ids)
                    and str(row.get("key"))==identity and identity not in seen,
                    "invalid_history_identity")
            if feed=="brand":
                require(row.get("ads_type") in ("sb","sb2","sbv"),"invalid_history_identity")
            else:
                child=row.get("asin")
                require(child is None or isinstance(child,str) and sp.ASIN.fullmatch(child),"invalid_history_identity")
            seen.add(identity)
            values=_counts(row)
            for k in fields:
                valued[k]+=int(values[k] is not None)
    require(len(seen)==n,"incomplete_history_pages")
    return dict(rows=n,pages=len(packets),missing_fields=[k for k in fields if states[k]!="value"],
                summary_states=states,detail_values=valued)


def _sign(scope,day,feed,batch,packets):
    return digest(canonical([KIND,*scope,str(day),feed,batch,
                  [[sp._instant(t),q,digest(raw)] for t,q,raw in packets]]))


def _stored(db,scope,day,feed,batch):
    mod,tool,_,_=_LAYOUT[feed]
    rows=db.execute("""SELECT receipt_id,acquired_at,content,byte_sha256,attrs FROM lx_source.receipt
        WHERE store_id=%s AND origin='lingxing-mcp' AND object_name=%s AND attrs->>'kind'=%s
          AND attrs->>'day'=%s ORDER BY acquired_at,receipt_id""",(scope[0],tool,KIND,str(day))).fetchall()
    if not rows:
        return None
    require(len(rows)<=mod.MAX_PAGES,"invalid_review_page_count")
    packets={}
    for key,t,zipped,sha,attrs in rows:
        i=attrs.get("page")
        require(type(i) is int and 1<=i<=len(rows) and i not in packets and attrs.get("feed")==feed
                and attrs.get("batch")==batch and attrs.get("received")==sp._instant(t)
                and attrs.get("pages")==len(rows) and t<=gaps._stamp(db)
                and key==digest(canonical([scope[0],"lingxing-mcp",tool,sha,attrs])),
                "invalid_review_page")
        packets[i]=(t,attrs["query"],_original(zipped,bytes.fromhex(sha),attrs["raw_sha"]))
    data=[packets[i] for i in range(1,len(rows)+1)]
    manifest=_sign(scope,day,feed,batch,data)
    require(all(r[-1].get("manifest")==manifest for r in rows),"invalid_review_manifest")
    return data


def _guard(db,scope,day,feed):
    ctx=current(db)
    stamp=gaps._stamp(db)
    today=gaps._validate(ctx,scope,feed,day,stamp)
    event=latest(db,scope,day,day).get((day,feed))
    require(event and event["state"]=="held" and event["reason"]=="incomplete_recovery_summary"
            and event["attempted_at"]<=stamp and gaps._absent(db,scope,feed,day) and
            gaps.ad_days(db,ctx,scope,feed,[day],stamp)[day]["state"]=="missing",
            "held_incomplete_report_required")
    return ctx["batches"][day],today


def review(db,day,feed,*,collect=False):
    require(feed in _LAYOUT and type(day) is date and type(collect) is bool and db.autocommit and
            db.info.transaction_status==TransactionStatus.IDLE,"idle_review_required")
    return _review(db,day,feed,collect)


def _review(db,day,feed,collect):
    scope=gaps._scope(db)
    name=f"ruiyi:ad-recovery:{scope[0]}:{scope[2]}:{feed}:{day}"
    require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(name,)).fetchone()==(True,),
            "review_busy")
    mod,tool,_,_=_LAYOUT[feed]
    try:
        with snapshot(db):
            batch,today=_guard(db,scope,day,feed)
            packets=_stored(db,scope,day,feed,batch)
            if packets:
                return dict(day=str(day),feed=feed,source="archive",**_inspect(scope,day,feed,packets))
            if not collect:
                return dict(day=str(day),feed=feed,source="missing")
            gaps._capacity(db)
        reader=CheckedReader(db,day,today)
        packets=[]
        for no in range(1,mod.MAX_PAGES+1):
            if no>1:
                time.sleep(1.2)
            require(_reserved(db,dict(now=gaps._stamp(db),scope=scope)) is None,"live_priority")
            query=mod.parameters(scope[2],day,no)
            raw,_=reader.fetch(tool,query,scope[2])
            at=gaps._stamp(db)
            n,_,_,_=_page(scope,day,feed,no,raw)
            if no==1:
                total=n
            require(total==n and at.astimezone(PT).date()==today,"historical_summary_changed")
            packets.append((at,query,raw))
            if no*mod.LENGTH>=n:
                break
        proof=_inspect(scope,day,feed,packets)
        signature=_sign(scope,day,feed,batch,packets)
        with db.transaction():
            require(gaps._scope(db)==scope and _guard(db,scope,day,feed)==(batch,today)
                    and not _stored(db,scope,day,feed,batch),"review_scope_changed")
            gaps._capacity(db)
            for idx,(t,q,body) in enumerate(packets,1):
                attrs=dict(kind=KIND,day=str(day),feed=feed,query=q,page=idx,pages=len(packets),batch=batch,
                           received=sp._instant(t),raw_sha=digest(body),manifest=signature)
                _,created=receipt(db,scope[0],"lingxing-mcp",tool,t,gzip.compress(body,compresslevel=3,mtime=0),attrs)
                require(created,"duplicate_review_page")
            replay=_stored(db,scope,day,feed,batch)
            require(replay==packets and _inspect(scope,day,feed,replay)==proof and
                    gaps._stamp(db).astimezone(PT).date()==today,"invalid_review_replay")
            gaps._capacity(db)
        return dict(day=str(day),feed=feed,source="new",**proof)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(name,)).fetchone()==(True,),
                    "review_lock_lost")
