"""Release-bound SP settings observed during one Pacific day.

Every row keeps its own acquisition time. These are settings, not operation
receipts, effective times, spending or a reconstruction of a schedule.
"""
from datetime import date, datetime, timedelta, timezone
from typing import Literal
import re

from fastapi import APIRouter, HTTPException, Request
from psycopg import Error as DatabaseError

import v6_campaigns as campaigns
import v6_campaign_budget_log as ledger
import v6_focus as focus
import v6_focus_settings as settings
import v6_sp_config_slots as slots
from v6_context import current
from v6_data_routes import Category, response
from v6_deployment import DATABASE, STORE
from v6_metrics import PT, InvalidEvidence, bounds
from v6_operation_summary import _private, _safe
from v6_release import require
from v6_store import canonical, connect, digest


router = APIRouter(prefix="/api/v2/ads")
_KEYS = {"store_id","release_id","start_date","end_date","ad_type","profile_id","campaign_id",
         "ad_group_id","parent_asin","child_asin","category"}
_NAMES = {48:"campaign",49:"group",50:"products",51:"keywords",52:"targets"}
_PLACES = {
    "placementTop":"top","placementRestOfSearch":"rest","placementProductPage":"product",
    "siteAmazonBusiness":"business","PLACEMENT_TOP":"top","PLACEMENT_REST_OF_SEARCH":"rest",
    "PLACEMENT_PRODUCT_PAGE":"product","SITE_AMAZON_BUSINESS":"business",
}
_STATES = {"enabled","paused","archived","disabled","active"}
_SERVICE = re.compile("[A-Z][A-Z_]{0,63}")
_HOUR = timedelta(hours=1)


def _check(valid):
    require(valid,"invalid_group_observations")


def _utc(t):
    _check(isinstance(t,datetime) and t.utcoffset() is not None)
    return t.astimezone(timezone.utc)


def _clock(t):
    return t.astimezone(PT).isoformat(timespec="seconds")


def _one(ep, raw, at, q):
    obj = settings._id(raw[settings._FIELDS[ep]])
    _check(obj != q.profile_id and str(raw["profile_id"])==q.profile_id
           and str(raw["campaign_id"])==q.campaign_id
           and (ep==48 or str(raw["ad_group_id"])==q.ad_group_id))
    state = raw.get("state")
    serving = raw.get("serving_status")
    private = _private(raw,q.profile_id)
    item = dict(id=obj,at=_clock(at),
                state=state.lower() if isinstance(state,str) and state.lower() in _STATES else None,
                serving=_safe(serving,private) if isinstance(serving,str) and _SERVICE.fullmatch(serving) else None)
    if ep==50:
        _check(type(raw["asin"]) is str and raw["asin"] in focus.CHILDREN)
        return dict(item,asin=raw["asin"])
    projected = settings._project(ep,raw,at,q.profile_id)
    if ep==48:
        places = dict.fromkeys(_PLACES.values())
        seen = set()
        for point in projected["placement_adjustments"]:
            name = _PLACES.get(point["placement"])
            if name is not None:
                _check(name not in seen)
                seen.add(name)
                places[name] = point["percentage"]
        return dict(item,budget=projected["daily_budget"],strategy=projected["strategy"],placements=places)
    if ep==49:
        return dict(item,bid=projected["default_bid"])
    text = projected["text"]
    match = projected["match_type"]
    return dict(item,bid=projected["bid"],text=_safe(text,private) if text and len(text)<=500 else None,
                match=match.lower() if match and match.lower() in ("auto","manual","exact","broad","phrase") else None)


def _part(ep, entries, start, cutoff, q):
    if entries is None:
        return None
    _check(type(entries) is list and (ep not in (48,49) or len(entries)<=1))
    public = []
    seen = set()
    for raw,at in entries:
        _check(start<=_utc(at)<start+_HOUR and _utc(at)<=cutoff)
        item = _one(ep,raw,at,q)
        _check(item["id"] not in seen)
        public.append(item)
        seen.add(item["id"])
    return sorted(public,key=lambda i:i["id"])


def _budget_log(db,ctx,q,observations):
    # The association is already proved for the entire campaign on this
    # day. Only look up an independent log if a campaign observation exists.
    if not any(x["campaign"] for x in observations):
        return None
    try:
        with db.transaction():
            scope=ctx["store_id"],ctx["sid"],q.profile_id
            report=ledger.read(db,ctx,scope,q.campaign_id,{q.start_date})[q.start_date]
            return dict(status=report["status"],received_at=report["received_at"],
                        events=[{k:v[k] for k in ("at","origin","before","after","changed")}
                                for v in report["events"]])
    except (DatabaseError,*settings._BAD):
        return ledger._blank("unverified")


def read(db,ctx,options):
    q = options
    proof,series = slots.read_slots(db,ctx,q)
    day = q.start_date
    first,end = bounds(day)
    published = _utc(ctx["published"])
    _check(settings._HASH.fullmatch(proof) and ctx["last"]==published.astimezone(PT).date()
           and ctx["release_id"]==q.release_id and ctx["store_id"]==q.store_id
           and ctx["first"]<=day<=ctx["last"] and day==q.end_date and q.ad_type=="SP"
           and first<=published and len(series)==min((end-first)//_HOUR,(published-first)//_HOUR+1))
    observations = []
    for index,(hour,parts) in enumerate(series):
        start = first+index*_HOUR
        _check(_utc(hour)==start and type(parts) is dict)
        row = dict(start=_clock(start),**dict.fromkeys(_NAMES.values()))
        for ep in (50,48,49,51,52):
            try:
                row[_NAMES[ep]] = _part(ep,parts.get(ep),start,published,q)
            except settings._BAD:
                row[_NAMES[ep]] = None
            if ep==50 and not row["products"]:
                row["products"]=None
                break
        observations.append(row)
    complete = all(x["campaign"] and x["group"] and x["products"] and x["keywords"] is not None
                   and x["targets"] is not None for x in observations)
    status = "ready" if complete else "partial" if any(x["products"] for x in observations) else "unavailable"
    result = dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage="preview",
                  start_date=str(day),end_date=str(day),published_at=_clock(published),timezone=PT.key,
                  profile_id=q.profile_id,campaign_id=q.campaign_id,ad_group_id=q.ad_group_id,ad_type="SP",
                  category=q.category,parent_asin=q.parent_asin,child_asin=q.child_asin,
                  source="lingxing-openapi",basis="group_settings",currency="USD",status=status,slots=observations,
                  budget_log=_budget_log(db,ctx,q,observations))
    from v6_historical_evidence import snapshot_gaps
    gaps = snapshot_gaps(observations, published)
    if gaps:
        result["snapshot_gaps"] = gaps
    result["evidence_id"] = digest(canonical(["sp-group-observations/1",proof,result]))
    return result


@router.get("/focus-group-observations")
def observations(request:Request,store_id:str,release_id:int,start_date:date,end_date:date,
                 ad_type:Literal["SP"],profile_id:str,campaign_id:str,ad_group_id:str,
                 parent_asin:str|None=None,child_asin:str|None=None,category:Category="ALL"):
    params=request.query_params
    if (set(params)-_KEYS or len(params.multi_items())!=len(params)
            or params["release_id"]!=str(release_id) or params["start_date"]!=str(start_date)
            or params["end_date"]!=str(end_date) or start_date!=end_date or "" in (parent_asin,child_asin)
            or any(not campaigns.ID.fullmatch(v) for v in (profile_id,campaign_id,ad_group_id))):
        raise HTTPException(422,"请选择同一美西业务日、活动和广告组。")
    if (not focus.independent() or store_id.lower()!=STORE or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE
            or not (parent_asin or child_asin) or not focus.allowed(parent_asin,child_asin)):
        raise HTTPException(403,settings._DENIED)
    q=campaigns.Options(store_id=store_id,release_id=release_id,start_date=start_date,end_date=end_date,
                        ad_type=ad_type,profile_id=profile_id,campaign_id=campaign_id,ad_group_id=ad_group_id,
                        parent_asin=parent_asin,child_asin=child_asin,category=category)
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx=current(db,store_id,release_id=release_id)
            _check(db.info.dbname==DATABASE and ctx["release_id"]==release_id)
            return response(read(db,ctx,q))
    except InvalidEvidence as exc:
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,settings._DENIED) from None
        if str(exc) in ("focus_release_unavailable","release_unavailable"):
            raise HTTPException(409,"此发布版本不可用，请刷新。") from None
    except (DatabaseError,*settings._BAD):
        pass
    raise HTTPException(503,"该日配置回执暂时无法核实。")
