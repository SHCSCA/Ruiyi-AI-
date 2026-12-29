"""Single SP group, single date, read-only hourly observations of a pinned pilot.

The #27 labels do not identify a source time zone or attribution window.
The #5 reference can only be compared on traffic and only after close.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from psycopg import Error as DatabaseError

import v6_ad_hours as hours
from v6_ad_routes import Scope
import v6_campaigns as campaigns
from v6_context import current
from v6_data_routes import Category, response
from v6_deployment import STORE
import v6_focus as focus
import v6_focus_settings as settings
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical, connect, digest

router=APIRouter(prefix="/api/v2/ads")
_KEYS={"store_id","release_id","start_date","end_date","ad_type","profile_id",
       "campaign_id","ad_group_id","parent_asin","child_asin","category"}
_COUNTS={"impressions","clicks","orders","units","same_orders","same_units"}
_TRAFFIC=("cost","clicks","impressions")
_DENIED="未核实该商品与广告组在所选日的完整关联。"
_BAD=(InvalidEvidence,ValueError,TypeError,KeyError,ArithmeticError,IndexError,AttributeError)


def _scope(db,ctx,options):
    # _report invokes focus_links with the exact product and category. This
    # verifies every sibling before filtering and rejects targeted-only proof.
    # In particular, do not call group_sources.extend for account reports.
    if (type(options.start_date) is not date or options.start_date!=options.end_date
            or not options.profile_id or not options.ad_group_id):
        raise HTTPException(422,"请选择一个报告日、广告活动和广告组。")
    scope=settings._scope(db,ctx,options)
    if (scope[2]!=options.profile_id or options.start_date not in ctx["batches"] or
            ctx.get("intraday") is not True or ctx["last"]!=ctx["published"].astimezone(PT).date() or
            ctx.get("closed_through")!=ctx["last"]-timedelta(days=1)):
        raise HTTPException(403,_DENIED)
    campaigns.require_focus_product(options.parent_asin,options.child_asin)
    try:
        _,proof=settings._report(db,ctx,options)
    except (HTTPException,*_BAD):
        raise HTTPException(403,_DENIED) from None
    return proof


def _valid_row(row,*,allow_negative_impressions=False):
    # V3 #27 has integer IDs and counts. Costs and rates are JSON numbers.
    # Reject booleans, excessive precision, non-integral quantities and missing
    # base measures. Nullable and absent rates never replace a base measure.
    for k in ("campaign_id","group_id","profile_id"):
        if type(row[k]) is not int or not hours.ID.fullmatch(str(row[k])):
            return False
    for k in (*hours.BASE,*hours.RATES,"cpa"):
        v=row.get(k)
        if v is None and k not in hours.BASE:
            continue
        if type(v) not in (int,Decimal):
            return False
        x=Decimal(v)
        isolated=allow_negative_impressions and k=="impressions"
        if (not x.is_finite() or (x<0 and not isolated) or x.adjusted()>=30 or x.as_tuple().exponent < -24
                or k in _COUNTS and (type(v) is not int or abs(v)>2**53-1)):
            return False
    return True


def _hourly(db,ctx,q):
    key=q.start,q.profile_id,q.campaign_id
    refs=hours._headers(db,ctx,27,q.start,q.end,q.profile_id,q.campaign_id,live_group=True)
    ref=refs.get(key,hours._missing(q.start,27))
    rows=hours._rows(db,ref,q.profile_id)
    if ref["state"] not in {"captured","empty"}:
        return ("missing" if ref["state"] in {"intraday_only","missing"} else "conflict"),None,{},None
    from w12_hours import split
    try:
        rows,blocked=split(rows)
    except InvalidEvidence:
        return "conflict",None,{},None
    if (q.campaign_id,q.ad_group_id) in blocked:
        return "negative_impressions",None,{},ref["batch_id"]
    # Validate the whole page above, then discard every unrequested row.
    exact={r["hour"]:r for _,r in rows if str(r["campaign_id"])==q.campaign_id
           and str(r["group_id"])==q.ad_group_id}
    at=datetime.fromisoformat(ref["received_at"])
    return ref["state"],campaigns._pt(at),exact,ref["batch_id"]


def _reference(db,ctx,q):
    # An unusable independent reference cannot turn a valid #27 into a
    # zero or grant access. Do not return a receipt time for a sibling row.
    try:
        receipt,summary=hours._day_report(db,ctx,q)
        if (not summary or receipt["state"]!="captured" or receipt["source"]!="response"
                or receipt["day"]!=str(q.start) or receipt["endpoint"]!=hours.PATHS[5]):
            return None,None,None
        first=datetime.fromisoformat(receipt["first_received_at"])
        stamp=datetime.fromisoformat(receipt["received_at"])
        if (not settings._aware(first) or not settings._aware(stamp)
                or not first<=stamp<=ctx["published"] or first.astimezone(PT).date()<q.start
                or q.start<=ctx["closed_through"] and first.astimezone(PT).date()==q.start):
            return None,None,None
        if any(x is None or x<0 for x in summary["values"].values()):
            return None,None,None
        return summary,campaigns._pt(stamp),receipt["batch_id"]
    except _BAD:
        return None,None,None


def _point(row):
    """Flag inconsistent wire values without replacing them with synthetic rates."""
    m=hours.summarize([row],direct=True)
    with localcontext() as precision:
        precision.prec=80
        for metric in ("roas","cpc"):
            top,bottom,_=hours.RATES[metric]
            value=m["raw_rates"][metric]
            if value is None or m["sources"][metric]!="lingxing":
                continue
            den=m["values"][bottom]
            if not den or abs(value-m["values"][top]/den)>Decimal("0.005"):
                m["sources"][metric]="unverified_rate"
                m["display"][metric]=None
    return m


def read(db,ctx,options):
    proof=_scope(db,ctx,options)
    day=options.start_date
    profile,cid,gid=options.profile_id,options.campaign_id,options.ad_group_id
    q=Scope(day,day,profile,cid,gid,ctx["store_id"],ctx["release_id"])
    state,received,rows,batch=_hourly(db,ctx,q)
    reference,daily_at,daily_batch=_reference(db,ctx,q)
    length=hours._dst(day)
    live=day==ctx["last"]
    status=state
    if state=="captured":
        status=("no_record" if not rows else "intraday" if live else
                "ready" if length==24 and len(rows)==24 else "partial")
    items=[]
    for h in range(24):
        issue=("ambiguous_fall_hour" if length==25 and h==1 else
               "nonexistent_spring_hour" if length==23 and h==2 else None)
        items.append(dict(hour=h,clock_issue=issue,
                          metrics=_point(rows[h]) if h in rows else None))
    observed=hours.summarize(list(rows.values()))
    gap=hours._gap(observed,reference,_TRAFFIC) if status=="ready" and reference else None
    payload=dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage="preview",
                 start_date=str(day),end_date=str(day),published_at=campaigns._pt(ctx["published"]),
                 profile_id=profile,campaign_id=cid,ad_group_id=gid,ad_type="SP",
                 category=options.category,parent_asin=options.parent_asin,child_asin=options.child_asin,
                 source="lingxing-openapi",endpoint_id=27,basis="whole_group",timezone=PT.key,
                 source_timezone=None,attribution_window=None,currency="USD",received_at=received,
                 status=status,intraday=live,pt_hours=length,observed_hours=len(rows),items=items,
                 group_observed=observed,group_daily=reference,daily_received_at=daily_at,
                 hourly_minus_daily=gap)
    if state=="negative_impressions":
        from w12_hours import NOTICE
        payload["note"]=NOTICE
    payload["evidence_id"]=digest(canonical(["focus-group-hours/1",proof,batch,daily_batch,payload]))
    return payload


@router.get("/focus-group-hours")
def group_hours(request:Request,store_id:str,release_id:int,start_date:date,end_date:date,
                ad_type:Literal["SP"],profile_id:str,campaign_id:str,ad_group_id:str,
                parent_asin:str|None=None,child_asin:str|None=None,category:Category="ALL"):
    params=request.query_params
    if (set(params)-_KEYS or len(params.multi_items())!=len(params) or
            params["release_id"]!=str(release_id) or params["start_date"]!=str(start_date) or
            params["end_date"]!=str(end_date) or start_date!=end_date or "" in (parent_asin,child_asin)
            or any(not campaigns.ID.fullmatch(v) for v in (profile_id,campaign_id,ad_group_id))):
        raise HTTPException(422,"请选择一个报告日、广告活动和广告组。")
    if (not focus.independent() or store_id.lower()!=STORE
            or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE
            or not (parent_asin or child_asin) or not focus.allowed(parent_asin,child_asin)):
        raise HTTPException(403,_DENIED)
    options=campaigns.Options(store_id=store_id,release_id=release_id,start_date=start_date,
                              end_date=end_date,ad_type=ad_type,profile_id=profile_id,
                              campaign_id=campaign_id,ad_group_id=ad_group_id,parent_asin=parent_asin,
                              child_asin=child_asin,category=category)
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx=current(db,store_id,release_id=release_id)
            return response(read(db,ctx,options))
    except InvalidEvidence as exc:
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,_DENIED) from None
        if str(exc) in ("focus_release_unavailable","release_unavailable"):
            raise HTTPException(409,"商品版本不可用，请刷新。") from None
        raise HTTPException(503,"广告组小时报表依据核验失败。") from None
    except (DatabaseError,*_BAD):
        raise HTTPException(503,"广告组小时报表暂不可用。") from None
