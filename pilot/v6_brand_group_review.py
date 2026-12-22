"""Trace a held brand discrepancy to its source campaigns and groups.

A group control has only a header and two samples. Record all rows for that
exact filter separately and compare only when the control remains identical.
The result is diagnostic. No daily ledger or amount is replaced.
"""
from collections import defaultdict
from datetime import date,timezone
from decimal import localcontext
import re

from psycopg.pq import TransactionStatus

from lx_contract import strict_loads
import v6_brand_dispute as disputed
import v6_report_gaps as gaps
from v6_group_rollup import ADDITIVE,_values
from v6_lingxing_pg import receipt
from v6_lingxing_read import GROUP,business,clean_keys,receive_pages,request
from v6_metrics import PT
from v6_read import snapshot
from v6_release import require
from v6_store import canonical,digest


KIND="held_brand_group_pages_v1"
FILTER={"sponsored_type":["sb","sbv"]}


def _identifier(row,key):
    val=str(row.get(key))
    require(re.fullmatch("[1-9][0-9]{0,30}",val),"invalid_review_id")
    return val


def _sums(items):
    return {k:sum((row[k] for row in items),0) if items and all(row[k] is not None for row in items)
            else None for k in ADDITIVE}


def _counts(row):
    values=_values(row)
    require(all(values[k] is None or values[k]>=0 for k in ("impressions","clicks","orders","ad_units")),
            "negative_review_count")
    return values


def compare_rows(campaigns,groups):
    """Never net two distinct campaigns or substitute a zero for an absent group."""
    left={}
    right=defaultdict(dict)
    for item in campaigns:
        cid=_identifier(item,"campaign_id")
        require(cid not in left,"duplicate_campaign")
        left[cid]=_counts(item)
    for item in groups:
        cid,gid=(_identifier(item,k) for k in ("campaign_id","ad_group_id"))
        require(gid not in right[cid],"duplicate_group")
        right[cid][gid]=_counts(item)
    different=[]
    incomplete=[]
    matched=0
    with localcontext() as precision:
        precision.prec=64
        for cid in sorted(left.keys()&right.keys()):
            a,b=left[cid],_sums(list(right[cid].values()))
            if any(a[k] is None or b[k] is None for k in disputed.brand._CORE):
                incomplete.append(cid)
                continue
            changes={k:a[k]-b[k] for k in ADDITIVE
                     if a[k] is not None and b[k] is not None and a[k]!=b[k]}
            if changes:
                different.append(dict(campaign_id=cid,group_ids=sorted(right[cid]),differences=changes,
                                      campaign=a,groups=b))
            else:
                matched+=1
    return dict(matched=matched,different=different,incomplete=incomplete,
                campaign_only=sorted(left.keys()-right.keys()),group_only=sorted(right.keys()-left.keys()))


def _key(scope,day,originals):
    return digest(canonical([*scope,str(day),[[at.astimezone(timezone.utc).isoformat(),query,digest(body)]
                                             for at,query,body in originals]]))


def _stored(db,scope,day,anchor):
    rows=db.execute("""SELECT receipt_id,acquired_at,attrs,content,byte_sha256
             FROM lx_source.receipt WHERE store_id=%s AND origin='lingxing-mcp'
             AND object_name=%s AND attrs->>'kind'=%s AND attrs->>'day'=%s""",
             (scope[0],GROUP,KIND,str(day))).fetchall()
    if not rows:
        return None
    pages=[]
    for oid,t,attrs,body,sha in rows:
        require(attrs.get("anchor")==anchor and attrs.get("time")==t.astimezone(timezone.utc).isoformat()
                and digest(body)==sha and digest(canonical([scope[0],"lingxing-mcp",GROUP,sha,attrs]))==oid
                and type(attrs.get("ordinal")) is int,"invalid_group_review")
        pages.append((attrs["ordinal"],t,attrs["query"],body))
    pages.sort(key=lambda r:r[0])
    require([r[0] for r in pages]==list(range(1,len(rows)+1))
            and pages[-1][1]<=gaps._stamp(db),"invalid_group_review_index")
    return [p[1:] for p in pages]


def _trace(scope,day,originals,stored):
    original=strict_loads(originals[-1][2])["data"]
    header=_counts(original["data"][0])
    n=original["recordsFiltered"]
    require(0<n<=200*100 and len(stored)==(n+199)//200,"group_count_changed")
    campaigns=[x for _,_,raw in originals[:-1] for x in strict_loads(raw)["data"]["data"][1:]]
    groups=[]
    prior=originals[-1][0]
    for i,(stamp,query,raw) in enumerate(stored,1):
        require(prior<=stamp and stamp.astimezone(PT).date()==stored[0][0].astimezone(PT).date()
                and canonical(query)==canonical(request(GROUP,scope[2],day,day,page=i,**FILTER)),
                "group_review_scope")
        prior=stamp
        doc=strict_loads(raw)
        require(isinstance(doc,dict) and doc.get("success") is True and type(doc.get("code")) is int
                and doc["code"]==1 and clean_keys(doc),"invalid_group_review_envelope")
        d=doc.get("data")
        records=business(d,GROUP,scope[0],scope[2],day,day)
        require(type(d["code"]) is int and d["recordsFiltered"]==n
                and len(d["data"])==len(records)+1 and len(records)==min(200,n-len(groups)),
                "group_count_changed")
        head=d["data"][0]
        require(all(head.get(k) is None for k in ("campaign_id","ad_group_id","profile_id","key"))
                and all(x.get("currency_code") in (None,"USD") and x.get("store_country") in (None,"US")
                    and x.get("report_date") in (None,str(day),query["report_date"])
                    and x.get("sponsored_type") in (None,"sb","sbv","hsa") for x in (doc,d,*d["data"]))
                and all(row[4].get("sponsored_type") in ("sb","sbv","hsa") for row in records),
                "group_review_scope")
        require(_values(head)==header,"group_control_changed")
        groups.extend(r[4] for r in records)
    with localcontext() as precision:
        precision.prec=64
        by_id={(_identifier(g,"campaign_id"),_identifier(g,"ad_group_id")):g for g in groups}
        for sample in original["data"][1:]:
            item=by_id.get((_identifier(sample,"campaign_id"),_identifier(sample,"ad_group_id")))
            require(item is not None and item["sponsored_type"]==sample["sponsored_type"] and
                    all(_counts(item)[k]==_counts(sample)[k] for k in ADDITIVE),"group_sample_changed")
        sums=_sums([_counts(item) for item in groups])
        for k in ADDITIVE:
            if k=="ad_units" and (header[k] is None or sums[k] is None):
                continue
            require(sums[k] is not None and sums[k]==header[k],"group_detail_does_not_match")
        diff=compare_rows(campaigns,groups)
        campaign_header=_counts(strict_loads(originals[0][2])["data"]["data"][0])
        complete_units=(sums["ad_units"] is not None and header["ad_units"] is not None and
                        campaign_header["ad_units"] is not None and
                        all(_counts(c)["ad_units"] is not None for c in campaigns))
    return dict(day=day,received_at=prior,group_count=n,campaign_count=len(campaigns),
                unit_totals_comparable=complete_units,**diff)


def explain(db,day,*,collect=False):
    require(type(day) is date and type(collect) is bool and db.autocommit
            and db.info.transaction_status==TransactionStatus.IDLE,"idle_review_required")
    return _explain(db,day,collect)


def _explain(db,day,collect):
    scope=gaps._scope(db)
    name=f"ruiyi:ad-recovery:{scope[0]}:{scope[2]}:brand:{day}"
    require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(name,)).fetchone()==(True,),
            "review_busy")
    try:
        with snapshot(db):
            batch,today,ctx=disputed._guard(db,scope,day)
            originals=disputed._saved(db,scope,day,batch)
            require(originals,"missing_review")
            product=gaps._control(db,ctx,"brand",day,cross_check=True)
            require(not disputed._result(scope,day,product,originals)["independent_match"],"no_group_discrepancy")
            anchor=_key(scope,day,originals)
            stored=_stored(db,scope,day,anchor)
            if stored:
                return dict(_trace(scope,day,originals,stored),source="archive")
            if not collect:
                return dict(day=day,source="missing")
            gaps._capacity(db)
        from v6_history_worker import CheckedReader
        _,pages,_=receive_pages(scope,CheckedReader(db,day,today),GROUP,day,day,
            receipt_clock=lambda:gaps._stamp(db),**FILTER)
        packets=[(t,query,raw) for raw,t,query,_ in pages]
        proof=_trace(scope,day,originals,packets)
        with db.transaction():
            require(gaps._scope(db)==scope and disputed._guard(db,scope,day)[:2]==(batch,today) and
                    _key(scope,day,disputed._saved(db,scope,day,batch))==anchor and
                    _stored(db,scope,day,anchor) is None and packets[0][0].astimezone(PT).date()==today,
                    "group_review_scope_changed")
            gaps._capacity(db)
            for i,(t,query,raw) in enumerate(packets,1):
                attrs=dict(kind=KIND,anchor=anchor,query=query,day=str(day),ordinal=i,
                           time=t.astimezone(timezone.utc).isoformat())
                _,added=receipt(db,scope[0],"lingxing-mcp",GROUP,t,raw,attrs)
                require(added,"duplicate_group_review")
            replay=_stored(db,scope,day,anchor)
            require(replay==packets and _trace(scope,day,originals,replay)==proof
                    and gaps._stamp(db).astimezone(PT).date()==today,"group_review_changed")
            gaps._capacity(db)
        return dict(proof,source="new")
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(name,)).fetchone()==(True,),
                    "review_lock_lost")
