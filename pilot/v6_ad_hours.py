"""Store-scoped SP hourly receipts. Each report stays at its own native grain."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

from fastapi import APIRouter, HTTPException, Query, Request

from lx_collect_routes import Job, PATHS
from v6_ad_archive import daily
from v6_ad_routes import _scope
from v6_context import current
from v6_data_routes import response
from v6_interface_coverage import eligible_batches
from v6_metrics import InvalidEvidence, PT, bounds, decimal
from v6_store import canonical, connect, digest, scope_of

router=APIRouter(prefix="/api/v2/ads")
ID=re.compile(r"[1-9][0-9]{0,30}")
NAMES={26:"campaign_placements",27:"group",29:"targets"}
BASE=("impressions","clicks","cost","orders","sales","units","same_orders","same_sales","same_units")
RATES={"acos":("cost","sales",100),"roas":("sales","cost",1),"cpc":("cost","clicks",1),
       "ctr":("clicks","impressions",100),"cvr":("orders","clicks",100)}
IDENTITY={26:("placement",),27:("group_id",),29:("group_id","ad_id","targeting_id","placement")}
COMMON={"store_id","release_id","start_date","end_date","page","page_size","evidence_id"}


def _guard(request,first,last,allowed):
    params=request.query_params
    if set(params)-allowed or len(params)!=len(params.multi_items()):
        raise HTTPException(422,"unsupported_or_duplicate_hour_filter")
    if not 0<=(last-first).days<366:
        raise HTTPException(422,"invalid_hour_period")


def _pin(ctx,first,last):
    if not ctx["first"]<=first<=last<=ctx["last"]:
        raise InvalidEvidence("outside_release_scope")
    return dict(store_id=ctx["store_id"],stage=ctx["stage"],release_id=ctx["release_id"],
                start_date=str(first),end_date=str(last),published_at=ctx["published"].astimezone(PT).isoformat(),
                timezone=PT.key,source_timezone=None,attribution_window=None,currency="USD",ad_type="SP")


def _proof(meta,refs,query,expected):
    actual=digest(canonical([meta,refs,query]))
    if expected is not None and actual!=expected:
        raise HTTPException(409,"ad_evidence_changed")
    return actual


def _group_batches(db,ctx):
    """Include verified zero-row responses in the same registry check as nonempty ones."""
    from v6_interface_coverage import _EVIDENCE, _args
    return dict(db.execute(_EVIDENCE+"""
        SELECT batch_id,received_rows FROM evidence e
        WHERE category='observed' OR (category='empty' AND NOT EXISTS (
            SELECT FROM v6.ods_record r WHERE r.batch_id=e.batch_id))
    """,_args(ctx,27,narrow=True)))


def _headers(db,ctx,i,first,last,profile=None,campaign=None,*,live_group=False):
    """Select the latest request per profile/campaign/report day before testing eligibility."""
    if live_group and (i!=27 or first!=last or not profile or not campaign):
        raise InvalidEvidence("invalid_group_hour_scope")
    allowed=_group_batches(db,ctx) if live_group else {bid:n for bid,n,_ in eligible_batches(db,ctx,i)}
    rows=db.execute("""SELECT b.batch_id,b.first_day,b.scope_id,b.scope,b.received_at,b.received_rows,
              b.state,p.request,p.row_count,p.total,b.page_count,p.observed_at,b.expected_rows,b.source_kind,
              b.currency,b.issues->'blocking'='[]'::jsonb,b.verified_at
       FROM v6.sys_batch b LEFT JOIN v6.ods_response p ON p.batch_id=b.batch_id AND p.page_no=1
       WHERE b.store_id=%s AND b.sid=%s AND b.endpoint=%s AND b.first_day=b.last_day
         AND b.first_day BETWEEN %s AND %s AND b.received_at<=%s AND b.verified_at<=%s
         AND (%s::text IS NULL OR b.scope->>'profile_id'=%s)
       ORDER BY b.received_at DESC,b.batch_id""",
       (ctx["store_id"],ctx["sid"],PATHS[i],first,last,ctx["published"],ctx["published"],profile,profile))
    selected={}
    for bid,day,scope_id,scope,at,n,state,request,rows,total,pages,seen,declared,kind,ccy,clean,verified in rows:
        if not isinstance(scope,dict) or not isinstance(scope.get("filters"),dict):
            continue
        who=str(scope.get("profile_id",""))
        ids=scope["filters"].get("campaign_ids")
        if not ID.fullmatch(who) or not isinstance(ids,list):
            continue
        keys=[(day,who,str(x)) for x in ids if ID.fullmatch(str(x)) and (campaign is None or str(x)==campaign)]
        if not keys:
            continue
        valid=False
        try:
            job=Job(i,ctx["sid"],str(day),who,campaign_ids=tuple(ids))
            wanted={**scope_of(job.path,job.filters),"profile_id":who}
            valid=(canonical(scope)==canonical(wanted) and scope_id==digest(canonical(wanted))
                   and canonical(request)==canonical(job.filters) and pages==1 and seen==at<=verified
                   and n==rows==total==declared and ccy=="USD" and clean and kind=="response")
        except (TypeError,ValueError):
            pass
        if not valid or ((state=="captured" or live_group) and allowed.get(bid)!=n):
            status="conflict"
        elif live_group and (state not in ("captured","empty") or (state=="empty")!=(n==0)
                             or type(n) is not int or n<0 or at>ctx["published"] or verified>ctx["published"]
                             or at.astimezone(PT).date()<day):
            status="conflict"
        elif (live_group and ctx.get("intraday") is True and ctx.get("closed_through") is not None
              and ctx["closed_through"]<day==ctx["last"]==ctx["published"].astimezone(PT).date()):
            # Only the pinned live tail can expose the original readings as a subtotal.
            status=state
        elif day>=ctx["published"].astimezone(PT).date() or at.astimezone(PT).date()<=day:
            status="intraday_only"
        elif state=="captured" and n>0:
            status="captured"
        elif state=="empty" and not n:
            status="empty"
        else:
            status="conflict"
        for key in keys:
            if key not in selected:
                selected[key]=dict(endpoint_id=i,day=str(day),state=status,batch_id=bid,
                                   received_at=at.astimezone(PT).isoformat(),batch_rows=n,
                                   request_ids=tuple(map(str,ids)))
            elif selected[key]["received_at"]==at.astimezone(PT).isoformat():
                selected[key]["state"]="conflict"
    return selected


def _measure(raw,k):
    val=decimal(raw.get(k),k,optional=True)
    if val is not None and k in ("clicks","impressions","orders","units","same_orders","same_units") and val!=val.to_integral_value():
        raise InvalidEvidence("invalid_hour_quantity")
    return val


def _rounded(v):
    if v is None:
        return None
    z=v.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)
    return format(z.copy_abs() if not z else z,"f")


def summarize(rows,*,direct=False):
    if not rows:
        return None
    with localcontext() as prec:
        prec.prec=60
        values={}
        for k in BASE:
            vals=[_measure(r,k) for r in rows]
            values[k]=sum(vals,Decimal(0)) if None not in vals else None
        ratios,sources,raw_rates={},{},{}
        for k,(a,b,multiple) in RATES.items():
            wire=direct and len(rows)==1 and k in rows[0]
            if wire:
                val=_measure(rows[0],k)
            else:
                val=(values[a]/values[b] if values[a] is not None and values[b] is not None and values[b]>0 else None)
            sources[k]="lingxing" if wire else "ratio_of_sums" if val is not None else "unavailable"
            raw_rates[k]=val
            # An hourly percentage supplied as points by a future contract must
            # never be multiplied by 100 again. Preserve its raw value for audit.
            if wire and multiple==100 and val is not None:
                check=values[a]/values[b] if values[a] is not None and values[b] is not None and values[b]>0 else None
                if check is None or abs(val-check)>Decimal("0.00005"):
                    sources[k]="unverified_scale"
                    ratios[k]=None
                    continue
            ratios[k]=_rounded(val*multiple if val is not None else None)
    return dict(rows=len(rows),values=values,display=ratios,sources=sources,raw_rates=raw_rates)


def _gap(left,right,metrics=BASE):
    if not left or not right:
        return None
    with localcontext() as precision:
        precision.prec=60
        return {k:(left["values"][k]-right["values"][k]
                   if left["values"][k] is not None and right["values"][k] is not None else None)
                for k in metrics}


def _rows(db,ref,profile):
    """Validate the wire row ordinal and the complete account identity, including adjacent campaigns."""
    if ref["state"]!="captured":
        return []
    seen=set()
    result=[]
    keys=IDENTITY[ref["endpoint_id"]]
    for no,raw in db.execute("""SELECT row_no,raw_payload FROM v6.ods_record
                 WHERE batch_id=%s AND page_no=1 ORDER BY row_no""",(ref["batch_id"],)):
        if not isinstance(raw,dict):
            ref["state"]="conflict"
            return []
        hour=raw.get("hour")
        campaign=str(raw.get("campaign_id"))
        identity=(campaign,hour,*(str(raw.get(k)) for k in keys))
        if (no!=len(result)+1 or type(hour) is not int or not 0<=hour<24 or raw.get("report_date")!=ref["day"]
                or str(raw.get("profile_id"))!=profile or campaign not in ref["request_ids"]
                or any(raw.get(k) in (None,"") for k in keys)
                or "group_id" in keys and not ID.fullmatch(str(raw["group_id"]))
                or "ad_id" in keys and not ID.fullmatch(str(raw["ad_id"]))
                or "targeting_id" in keys and not re.fullmatch(r"0|[1-9][0-9]{0,30}",str(raw["targeting_id"]))
                or "placement" in keys and (not isinstance(raw["placement"],str) or not raw["placement"].strip())
                or identity in seen):
            ref["state"]="conflict"
            return []
        try:
            for k in (*BASE,*RATES):
                _measure(raw,k)
        except InvalidEvidence:
            ref["state"]="conflict"
            return []
        seen.add(identity)
        result.append((no,raw))
    if len(result)!=ref["batch_rows"]:
        ref["state"]="conflict"
        return []
    return result


def _public(ref):
    return {k:v for k,v in ref.items() if k!="request_ids"}


def _day_report(db,ctx,q):
    ref,=daily(db,ctx,q,[5])
    receipt=dict(ref.evidence(),endpoint_id=5)
    if ref.state!="captured" or ref.source!="response":
        return receipt,None
    if ref.batch_id not in {x[0] for x in eligible_batches(db,ctx,5)}:
        return dict(receipt,state="conflict"),None
    rows=[r for r, in db.execute("""SELECT raw_payload FROM v6.ods_record WHERE batch_id=%s
                 AND raw_payload->>'profile_id'=%s AND raw_payload->>'campaign_id'=%s
                 AND raw_payload->>'ad_group_id'=%s""",(ref.batch_id,q.profile_id,q.campaign_id,q.ad_group_id))]
    if len(rows)>1:
        return dict(receipt,state="conflict"),None
    return receipt,summarize(rows,direct=True)


def _dst(day):
    start,end=bounds(day)
    return int((end-start).total_seconds()/3600)


def _missing(day,i):
    return dict(day=str(day),state="missing",endpoint_id=i)


def _summary(series):
    return summarize([x[1] for x in series],direct=len(series)==1)


def _detail(record,targets):
    n,r=record
    item=dict(row_no=n,page_no=1,placement=r["placement"],metrics=summarize([r],direct=True))
    if targets:
        item.update(target_id=str(r["targeting_id"]),ad_id=str(r["ad_id"]),
                    targeting=r.get("targeting"),match_type=r.get("match_type"),asin=r.get("asin"))
    return item


def build(day,profile,campaign,group,raw,refs,reference,focus,page,size):
    """Never allocate campaign placement totals to one group. Do not fill gaps with zero."""
    buckets={i:defaultdict(list) for i in NAMES}
    campaign_rows=defaultdict(list)
    for i in NAMES:
        for ordinal,r in raw[i]:
            if str(r["campaign_id"])!=campaign:
                continue
            if i==27:
                campaign_rows[r["hour"]].append((ordinal,r))
            if i==26 or str(r["group_id"])==group:
                buckets[i][r["hour"]].append((ordinal,r))
    # Group membership must be proven by a group, target or daily report.
    if not buckets[27] and not buckets[29] and not reference:
        buckets[26].clear()
        campaign_rows.clear()
    length=_dst(day)
    items=[]
    for h in range(24):
        by_type={name:_summary(buckets[i].get(h,[])) for i,name in NAMES.items()}
        group_all=_summary(campaign_rows.get(h,[]))
        items.append(dict(hour=h,**by_type,all_groups=group_all,
            group_minus_target=_gap(by_type["group"],by_type["targets"]),
            all_groups_minus_placement=_gap(group_all,by_type["campaign_placements"]),
            clock_issue=("ambiguous_fall_hour" if h==1 and length==25 else
                         "nonexistent_spring_hour" if h==2 and length==23 else None)))
    available=[r for r in items if r["group"]]
    totals=summarize([r for rows in buckets[27].values() for _,r in rows])
    full=len(available)==24 and length==24
    conflict=any(r["state"]=="conflict" for r in refs)
    # Only common traffic measures. Attribution windows are not specified by the hourly APIs.
    compare=_gap(totals,reference,("cost","clicks","impressions")) if full else None
    if focus is None:
        focus=max((r for r in available if r["group"]["values"]["cost"] is not None),
                  key=lambda r:r["group"]["values"]["cost"],default={"hour":0})["hour"]
    targets=buckets[29].get(focus,[])
    placements=buckets[26].get(focus,[])
    details=dict(hour=focus,page=page,page_size=size,total=len(targets),
        placements=[_detail(r,False) for r in placements],
        targets=[_detail(r,True) for r in targets[(page-1)*size:page*size]])
    return dict(status="conflict" if conflict else "ready" if full else "partial" if available else "no_record",
                profile_id=profile,campaign_id=campaign,ad_group_id=group,report_date=str(day),
                pt_hours=length,observed_hours=len(available),full_hour_labels=full,
                missing_hours=[r["hour"] for r in items if not r["group"]],items=items,
                group_observed=totals,group_daily=reference,hourly_minus_daily=compare,detail=details)


def evidence(db,ctx,q,hour=None,page=1,size=50):
    day=q.start
    meta=_pin(ctx,day,day)
    refs=[]
    raw={}
    for i in NAMES:
        found=_headers(db,ctx,i,day,day,q.profile_id,q.campaign_id)
        ref=found.get((day,q.profile_id,q.campaign_id),_missing(day,i))
        raw[i]=_rows(db,ref,q.profile_id)
        refs.append(_public(ref))
    from w12_hours import split,NOTICE
    raw[27],blocked=split(raw[27])
    daily_ref,reference=_day_report(db,ctx,q)
    refs.append(daily_ref)
    signature=_proof(meta,refs,[q.profile_id,q.campaign_id,q.ad_group_id,size],q.evidence_id)
    data=build(day,q.profile_id,q.campaign_id,q.ad_group_id,raw,refs,reference,hour,page,size)
    if (q.campaign_id,q.ad_group_id) in blocked:
        data.update(status="negative_impressions",note=NOTICE)
    return {**meta,"evidence_id":signature,"evidence":refs,**data}


def directory(db,ctx,first,last,wanted,page,size,expected=None):
    """Find actual #27 groups for one selected day. Never infer coverage from the requested IDs."""
    meta=_pin(ctx,first,last)
    index=_headers(db,ctx,27,first,last)
    days=sorted({d for (d,_,_),r in index.items() if r["state"]=="captured"},reverse=True)
    focus=wanted or (days[0] if days else last)
    if not first<=focus<=last:
        raise HTTPException(422,"outside_hour_index")
    by_batch={}
    for (day,profile,campaign),ref in index.items():
        if day==focus and ref["state"]=="captured":
            obj=by_batch.setdefault(ref["batch_id"],(ref,profile,set()))
            obj[2].add(campaign)
    records=defaultdict(list)
    isolated=set()
    refused={r["batch_id"] for (d,_,_),r in index.items() if d==focus and r["state"]=="conflict"}
    for ref,profile,campaigns in by_batch.values():
        rows=_rows(db,ref,profile)
        if ref["state"]!="captured":
            refused.add(ref["batch_id"])
            continue
        from w12_hours import split,NOTICE
        rows,blocked=split(rows)
        isolated.update((profile,c,g) for c,g in blocked if c in campaigns)
        for _,r in rows:
            cid=str(r["campaign_id"])
            if cid in campaigns:
                records[(profile,cid,str(r["group_id"]))].append(r)
    ordered=sorted(set(records)|isolated)
    groups=[]
    for profile,cid,gid in ordered[(page-1)*size:page*size]:
        rows=records[(profile,cid,gid)]
        groups.append(dict(ad_type="SP",profile_id=profile,campaign_id=cid,ad_group_id=gid,
                           observed_hours=len(rows),metrics=summarize(rows)))
        if (profile,cid,gid) in isolated:
            groups[-1].update(status="negative_impressions",note=NOTICE)
    # Bind each assignment, including negative outcomes. A newer response
    # may supersede just one member of an older, overlapping request.
    refs=[(who,cid,_public(ref)) for (d,who,cid),ref in sorted(index.items()) if d==focus]
    signature=_proof(meta,refs,[str(focus),size],expected)
    return {**meta,"evidence_id":signature,"day":str(focus),"days":list(map(str,days)),
            "items":groups,"total":len(ordered),"page":page,"page_size":size,
            "invalid_batches":len(refused),"pt_hours":_dst(focus)}


@router.get("/hours")
def hours(request:Request,start_date:date,end_date:date,profile_id:str,campaign_id:str,ad_group_id:str,
          store_id:str|None=None,release_id:int=Query(gt=0,lt=2**63),hour:int|None=Query(None,ge=0,le=23),
          page:int=Query(1,ge=1,le=1000000),page_size:int=Query(50,ge=1,le=100),
          evidence_id:str|None=None):
    _guard(request,start_date,end_date,COMMON|{"profile_id","campaign_id","ad_group_id","hour"})
    if start_date!=end_date:
        raise HTTPException(422,"one_hourly_report_date_required")
    q=_scope(start_date,end_date,profile_id,campaign_id,ad_group_id,store_id,release_id,evidence_id=evidence_id)
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=current(db,store_id,release_id=release_id)
        return response(evidence(db,ctx,q,hour,page,page_size))


@router.get("/hour-index")
def hour_index(request:Request,start_date:date,end_date:date,day:date|None=None,
               store_id:str|None=None,release_id:int=Query(gt=0,lt=2**63),
               page:int=Query(1,ge=1,le=1000000),page_size:int=Query(50,ge=1,le=100),
               evidence_id:str|None=Query(None,pattern=r"^[a-f0-9]{64}$")):
    _guard(request,start_date,end_date,COMMON|{"day"})
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=current(db,store_id,release_id=release_id)
        return response(directory(db,ctx,start_date,end_date,day,page,page_size,evidence_id))
