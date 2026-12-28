"""Seven Pacific days per page, under one immutable campaign and product selection."""
from collections import defaultdict
from dataclasses import replace
from datetime import date,datetime,timedelta
from typing import Literal

from fastapi import APIRouter,HTTPException,Query,Request

import v6_campaigns as campaigns
import v6_campaign_budget_log as ledger
import v6_directory_budget as directory
import v6_focus as focus
import v6_focus_settings as settings
from v6_context import current
from v6_data_routes import Category,public,response
from v6_deployment import STORE
from v6_metrics import PT,InvalidEvidence
from v6_release import require
from v6_store import canonical,connect,digest


router=APIRouter()
_FIELDS={"store_id","release_id","profile_id","campaign_id","parent_asin","child_asin","category",
         "ad_type","start_date","end_date","window","page","observation_day","observation_cutoff","performance_day"}
_SIZE=7


def _canonical_cutoff(value):
    try:
        parsed=datetime.fromisoformat(value)
        return parsed.utcoffset() is not None and parsed.astimezone(PT).isoformat(timespec="microseconds")==value
    except (ValueError,TypeError,OverflowError):
        return False


def _candidate_days(db,ctx,scope,approved):
    """A paired collection slot is a discovery hint only. Do not read settings on page load."""
    if not approved:
        return []
    from lx_collect_routes import PATHS
    with db.transaction():
        found=db.execute("""
            SELECT DISTINCT report_date FROM (
              SELECT c.report_date,c.slot
              FROM v6.sys_capture_checkpoint c
              JOIN v6.sys_batch b ON b.batch_id=c.last_batch AND b.store_id=c.store_id
                AND b.endpoint=c.endpoint AND b.scope_id=c.scope_id
              WHERE c.store_id=%s AND c.report_date=ANY(%s::date[]) AND c.phase='intraday'
                AND c.status='captured' AND c.completed_at<=%s AND b.sid=%s
                AND b.scope->>'profile_id'=%s AND b.verified_at<=%s AND b.first_day=c.report_date
                AND b.last_day=c.report_date AND c.endpoint=ANY(%s::text[])
              GROUP BY c.report_date,c.slot HAVING count(DISTINCT c.endpoint)=2
            ) available ORDER BY report_date DESC""",
            (scope[0],sorted(approved),ctx["published"],scope[1],scope[2],ctx["published"],
             [PATHS[48],PATHS[50]])).fetchall()
    return [str(day) for day, in found if day in approved]


def _metrics(db,ctx,q,start,end,approved):
    sales,_,reports=campaigns._report_rows(db,ctx,[q.profile_id],q,start,end,daily=True)
    received={r["day"]:r.get("received_at") for r in reports if r["profile_id"]==q.profile_id
              and r["endpoint"]==campaigns.PRODUCT and r["source"]=="response" and r["state"]=="captured"}
    grouped=defaultdict(list)
    for profile,cid,gid,child,sku,parent,dates,n,*amounts in sales:
        day,=dates
        require(profile==q.profile_id and cid==q.campaign_id and campaigns.ID.fullmatch(gid)
                and start<=day<=end and str(day) in received and campaigns._matches(q,child,parent)
                and n>0 and len(amounts)==len(campaigns.AMOUNTS),"invalid_budget_metrics")
        if day in approved:
            grouped[day].append((dates,n,amounts))
    result={}
    for day,rows in grouped.items():
        values=campaigns._totals(rows,1)
        result[day]=dict(received_at=received[str(day)],impressions=values["impressions"],clicks=values["clicks"],
                         spend=values["spend"],ad_sales=values["ad_sales"],orders=values["orders"],
                         acos=values["display"]["acos"])
    return result


def _performance(db,ctx,scope,q,day):
    """Prove every campaign sibling first. Only return groups tied to this product-day."""
    from v6_sp_campaign_reference import read as original
    import v6_sp_placement_reference as placement
    one=replace(q,start_date=day,end_date=day,page=1)
    groups=[]
    proofs=[]
    try:
        links,refs,extra=settings.focus_links(db,ctx,scope[2],[day],one,campaign_wide=True)
        for (d,cid,gid),(advertised,chosen) in sorted(links.items()):
            require(d==day and cid==q.campaign_id and gid!=scope[2],"invalid_campaign_link")
            proof=settings._link_proof(ctx,one,[day],refs,extra,d,cid,gid,advertised,chosen)
            if not proof:
                continue
            proofs.append([gid,sorted(advertised),sorted(chosen),proof])
            groups.append(dict(ad_group_id=gid,shared=len(set(advertised))>1))
    except settings._BAD:
        raise HTTPException(403,"无法确认该商品在本日的完整活动归属。") from None
    if not groups:
        raise HTTPException(403,"未核实该日的活动与商品归属。")
    # The original campaign report and hour data are independent receipts.
    # Missing #3 must not hide an otherwise verifiable group or its #27.
    try:
        with db.transaction():
            daily=original(db,ctx,one)
    except directory._BAD as exc:
        if isinstance(exc,HTTPException):
            raise
        from v6_group_compare import _blank
        daily=_blank("unavailable")
    # A placement is a campaign-level observation. It can arrive before or
    # after the campaign report and cannot supply missing campaign amounts.
    try:
        with db.transaction():
            locations=placement.read(db,ctx,one)
    except directory._BAD as exc:
        if isinstance(exc,HTTPException):
            raise
        locations=placement._blank("unavailable")
    return dict(campaign_daily=daily,placement_daily=locations,groups=groups),proofs


def read(db,ctx,q,*,observation_day=None,observation_cutoff=None,performance_day=None):
    scope=settings._scope(db,ctx,q)
    require(q.profile_id==scope[2] and q.ad_group_id is None and q.window in (1,7,14,30),
            "invalid_budget_scope")
    total=(q.end_date-q.start_date).days+1
    if not 1<=q.page<=(total+_SIZE-1)//_SIZE:
        raise HTTPException(422,"所选范围没有这一页。")
    end=q.end_date-timedelta(days=(q.page-1)*_SIZE)
    start=max(q.start_date,end-timedelta(days=_SIZE-1))
    cutoff=ctx["published"].astimezone(PT).isoformat(timespec="microseconds")
    base=dict(store_id=scope[0],release_id=ctx["release_id"],stage="preview",published_at=ctx["published"],
              profile_id=scope[2],campaign_id=q.campaign_id,ad_type="SP",category=q.category,
              parent_asin=q.parent_asin,child_asin=q.child_asin,start_date=q.start_date,end_date=q.end_date,
              window=q.window,currency="USD",timezone=PT.key,page=q.page,page_size=_SIZE,total_days=total,
              observation_cutoff=cutoff)
    selected=observation_day or performance_day
    if selected is not None:
        if (observation_day is not None and performance_day is not None) or not start<=selected<=end:
            raise HTTPException(422,"请选择当前页内的美西业务日。")
        if observation_cutoff!=cutoff:
            raise HTTPException(409,"预算观测版本已变更，请重新打开活动。")
        if performance_day is not None:
            data,proofs=_performance(db,ctx,scope,q,performance_day)
            out=dict(base,performance_day=performance_day,source="lingxing-openapi",basis="whole_campaign",**data)
            out["evidence_id"]=digest(canonical(["sp-budget-performance/1",ctx["manifest_sha256"],proofs,public(out)]))
            return out
        start=end=selected
    active=directory._active(db,ctx,replace(q,start_date=start,end_date=end,campaign_id=None),{q.campaign_id})
    approved=set(active.get(q.campaign_id,()))
    period=[end-timedelta(days=i) for i in range((end-start).days+1)]
    require(approved<=set(period),"invalid_budget_day")
    if observation_day is not None:
        if observation_day not in approved:
            raise HTTPException(403,"未核实该日的活动与商品归属。")
        from v6_campaign_budget_observations import read as observations
        trace=observations(db,ctx,scope,q,observation_day)
        return dict(base,observation_day=observation_day,source="lingxing-openapi",
                    basis="campaign_snapshot",observation=trace)
    entries={}
    metrics={}
    if approved:
        try:
            with db.transaction():
                entries=ledger.read(db,ctx,scope,q.campaign_id,approved,include_states=True)
                require(set(entries)==approved,"invalid_budget_log")
        except directory._BAD:
            entries={day:dict(status="unverified",received_at=None,events=[]) for day in approved}
        from v6_sp_log_rejection import attach
        attach(db,ctx,scope[2],{(day,"campaigns"):item for day,item in entries.items()})
        try:
            with db.transaction():
                metrics=_metrics(db,ctx,q,start,end,approved)
        except directory._BAD:
            metrics={}
    # Every withheld day has the same shape, even if the campaign does not exist.
    days=[dict(day=str(day),intraday=day==ctx["last"] and ctx.get("intraday") is True,
               log=entries.get(day,dict(status="restricted",received_at=None,events=[])),
               metrics=metrics.get(day)) for day in period]
    try:
        available=_candidate_days(db,ctx,scope,approved)
    except directory._BAD:
        available=[]
    return dict(base,days=days,observation_days=available)


@router.get("/api/v2/ads/campaign-budget-days")
def history(request:Request,store_id:str,release_id:int,start_date:date,end_date:date,ad_type:Literal["SP"],
            campaign_id:str,profile_id:str,window:int,page:int=Query(ge=1,le=53),parent_asin:str|None=None,
            child_asin:str|None=None,category:Category="ALL",observation_day:date|None=None,
            observation_cutoff:str|None=None,performance_day:date|None=None):
    p=request.query_params
    selected=observation_day or performance_day
    if (set(p)-_FIELDS or len(p.multi_items())!=len(p) or p["release_id"]!=str(release_id)
            or window not in (1,7,14,30) or not 0<=(end_date-start_date).days<365
            or (observation_day is not None and performance_day is not None)
            or (selected is None)!=(observation_cutoff is None)
            or selected is not None and (p["observation_day" if observation_day else "performance_day"]!=str(selected)
                or not _canonical_cutoff(observation_cutoff) or not start_date<=selected<=end_date)
            or performance_day is not None and any(p[k]!=str(v) for k,v in
                (("page",page),("window",window),("start_date",start_date),("end_date",end_date)))
            or not all(campaigns.ID.fullmatch(i) for i in (campaign_id,profile_id))):
        raise HTTPException(422,"请核对活动、日期和归因窗口。")
    if (not focus.independent() or store_id.lower()!=STORE or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE
            or not (child_asin or parent_asin) or not focus.allowed(parent_asin,child_asin)):
        raise HTTPException(403,"仅可查询试点商品的广告活动。")
    q=campaigns.Options(store_id=store_id,release_id=release_id,ad_type=ad_type,profile_id=profile_id,
                        campaign_id=campaign_id,window=window,page=page,start_date=start_date,end_date=end_date,
                        parent_asin=parent_asin,child_asin=child_asin,category=category)
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx=current(db,store_id,release_id=release_id)
            return response(read(db,ctx,q,observation_day=observation_day,observation_cutoff=observation_cutoff,
                                 performance_day=performance_day))
    except InvalidEvidence as exc:
        if str(exc)=="focus_release_unavailable":
            raise HTTPException(409,"此版本已不可用。") from None
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,"无法核实店铺授权。") from None
    except directory._BAD as exc:
        if isinstance(exc,HTTPException):
            raise
    raise HTTPException(503,"活动回执暂时无法核实。")
