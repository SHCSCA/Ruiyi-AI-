"""Read-only SP budget operations for a page of witnessed template bindings.

The observation identifies campaigns, not the cause of any historical change.
Each operation day needs its own campaign-wide product proof in the same
published snapshot. No fallback to current settings or another template.
"""
from collections import defaultdict
from datetime import date, datetime, timezone
import re

from fastapi import APIRouter, HTTPException, Request

import v6_campaign_budget_log as ledger
import v6_campaigns as campaigns
import v6_directory_budget as directory
import v6_focus as focus
import v6_timing_roster as roster
from v6_ad_routes import repeated_selection
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, STORE
from v6_group_sources import _verified
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT
from v6_release import days, require
from v6_sp_log_rejection import attach
from v6_store import connect


router=APIRouter()
_PATH="/api/v2/ads/timing-budget-log"
_HASH=re.compile("[0-9a-f]{64}")
_LIMIT=20


def _check(ok):
    require(ok,"invalid_timing_budget_log")


def _validate(observed_day,template_key,start_date,end_date,campaign_ids):
    if not (type(observed_day) is type(start_date) is type(end_date) is date
            and 0<=(end_date-start_date).days<7 and type(template_key) is str
            and _HASH.fullmatch(template_key) and type(campaign_ids) is list
            and 1<=len(campaign_ids)<=_LIMIT
            and all(type(cid) is str and campaigns.ID.fullmatch(cid) for cid in campaign_ids)
            and campaign_ids==sorted(set(campaign_ids))):
        raise HTTPException(422,"请核对模板编号、活动及美西日期，单次最多 20 个活动和 7 天。")


def _allow(valid):
    if not valid:
        raise HTTPException(403,"无法核实所选活动与当日模板的绑定。")


def _parents(data,ctx,observed_day,template_key,campaign_ids):
    _allow(data["store_id"]==ctx["store_id"] and data["release_id"]==ctx["release_id"]
           and data["published_at"]==ctx["published"] and data["stage"]=="preview"
           and data["timezone"]==PT.key and data["currency"]=="USD"
           and data["day"]==ctx["last"] and data["requested_day"]==observed_day
           and data.get("observed_day")==observed_day and data["status"]=="ready"
           and data["basis"]=="observed_bindings" and data["rule_definition"] is None)
    selected=set(campaign_ids)
    parents=defaultdict(set)
    seen=set()
    templates=set()
    for template in data["templates"]:
        key=template["template_key"]
        _allow(key not in templates)
        templates.add(key)
        for item in template["campaigns"]:
            cid=item["campaign_id"]
            if cid not in selected:
                continue
            _allow(key==template_key and cid not in seen and template["timezone"]==PT.key
                   and template["template_type"]==2 and template["status"]==1 and template["is_valid"]==1)
            observed=datetime.fromisoformat(item["observed_at"])
            _allow(observed.utcoffset() is not None and observed.astimezone(PT).date()==observed_day
                   and observed.astimezone(PT).isoformat(timespec="seconds")==item["observed_at"]
                   and observed.astimezone(timezone.utc)<=ctx["published"].astimezone(timezone.utc))
            children=item["children"]
            owners=item["parents"]
            _allow(children and owners and children==sorted(set(children)) and owners==sorted(set(owners))
                   and set(children)<=focus.CHILDREN and set(owners)<=focus.PARENTS
                   and set(owners)=={p for p in focus.PARENTS if focus.members(p).intersection(children)})
            seen.add(cid)
            for parent in owners:
                parents[parent].add(cid)
    _allow(seen==selected)
    return parents


def _logs(db,ctx,scope,cid,approved):
    if not approved:
        return {}
    try:
        with db.transaction():
            result=ledger.read(db,ctx,scope,cid,approved,include_states=True)
            _check(set(result)==approved)
            # Only the public fields from the campaign-level reader are needed.
            logs={d:dict(status=row["status"],received_at=row["received_at"],
                         events=[{k:e[k] for k in ("at","origin","before","after","changed")}
                                 for e in row["events"]]) for d,row in result.items()}
            for d,row in result.items():
                if row.get("state_events"):
                    _check(row["status"]=="received")
                    logs[d]["state_events"]=[{k:e[k] for k in ("at","origin","before","after")}
                                             for e in row["state_events"]]
            return logs
    except directory._BAD:
        return {d:ledger._blank("unverified") for d in approved}


def _diagnostics(db,ctx,profile,entries):
    # Rejections belong to the account's campaigns shard. Identical states
    # and receipt times can share one check even though their events differ.
    groups=defaultdict(lambda:defaultdict(list))
    for by_day in entries.values():
        for d,item in by_day.items():
            groups[d][item["status"],item["received_at"]].append(item)
    while groups:
        wave={d:parts.popitem()[1] for d,parts in groups.items()}
        attach(db,ctx,profile,{(d,"campaigns"):parts[0] for d,parts in wave.items()})
        for parts in wave.values():
            for field in ("rejection","latest_failed_refresh"):
                if field in parts[0]:
                    for item in parts[1:]:
                        item[field]=dict(parts[0][field])
        groups={d:parts for d,parts in groups.items() if parts}


def read(db,ctx,observed_day,template_key,start_date,end_date,campaign_ids):
    _validate(observed_day,template_key,start_date,end_date,campaign_ids)
    _verified(ctx)
    scope=bound(db)
    _check(db.info.dbname==DATABASE and ctx["store_id"].lower()==STORE
           and scope[:2]==(ctx["store_id"],ctx["sid"]) and ctx["scope_id"]==focus.data_scope(scope[1])
           and campaigns.ID.fullmatch(scope[2]) and type(ctx["release_id"]) is int
           and focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE
           and ctx["published"].utcoffset() is not None and ctx["published"].astimezone(PT).date()==ctx["last"])
    _allow(scope[2] not in campaign_ids)
    period=days(start_date,end_date)
    if not (ctx["first"]<=start_date<=end_date<=ctx["last"] and ctx["first"]<=observed_day<=ctx["last"]
            and all(d in ctx["batches"] for d in (*period,observed_day))):
        raise HTTPException(409,"所选观测日或日志日期不在本版范围内。")
    with repeated_selection(db,ctx):
        return _page(db,ctx,scope,observed_day,template_key,start_date,end_date,campaign_ids,period)


def _page(db,ctx,scope,observed_day,template_key,start_date,end_date,campaign_ids,period):
    data=roster.read(db,ctx,observed_day)
    parents=_parents(data,ctx,observed_day,template_key,campaign_ids)
    approved={cid:set() for cid in campaign_ids}
    for parent,ids in parents.items():
        q=campaigns.Options(store_id=scope[0],release_id=ctx["release_id"],profile_id=scope[2],
                            ad_type="SP",parent_asin=parent,start_date=start_date,end_date=end_date)
        by_id=directory._active(db,ctx,q,ids)
        _check(by_id.keys()<=ids)
        for cid,dates in by_id.items():
            _check(set(dates)<=set(period))
            approved[cid].update(dates)
    entries={cid:_logs(db,ctx,scope,cid,dates) for cid,dates in approved.items()}
    _diagnostics(db,ctx,scope[2],entries)
    items=[]
    for cid in campaign_ids:
        rows=[dict(day=str(d),intraday=d==ctx["last"] and ctx.get("intraday") is True,
                   log=entries[cid].get(d,ledger._blank("restricted"))) for d in reversed(period)]
        items.append(dict(campaign_id=cid,days=rows))
    return dict(store_id=scope[0],release_id=ctx["release_id"],stage="preview",published_at=ctx["published"],
                timezone=PT.key,currency="USD",observed_day=observed_day,template_key=template_key,
                start_date=start_date,end_date=end_date,items=items)


@router.get(_PATH)
def timing_budget_log(request:Request,store_id:str,release_id:int,observed_day:date,template_key:str,
                      start_date:date,end_date:date,campaign_ids:str):
    expected=dict(store_id=store_id,release_id=str(release_id),observed_day=str(observed_day),
                  template_key=template_key,start_date=str(start_date),end_date=str(end_date),
                  campaign_ids=campaign_ids)
    p=request.query_params
    if dict(p)!=expected or len(p.multi_items())!=len(expected) or len(campaign_ids)>32*_LIMIT-1:
        raise HTTPException(422,"请核对模板、版本和日志参数。")
    ids=campaign_ids.split(",")
    _validate(observed_day,template_key,start_date,end_date,ids)
    if not focus.independent() or store_id.lower()!=STORE or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE:
        raise HTTPException(403,"仅开放本店试点范围。")
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx=current(db,store_id,release_id=release_id)
            _check(ctx["release_id"]==release_id and ctx["store_id"].lower()==store_id.lower())
            return response(read(db,ctx,observed_day,template_key,start_date,end_date,ids))
    except InvalidEvidence as exc:
        if str(exc)=="focus_release_unavailable":
            raise HTTPException(409,"此发布版本不可用。") from None
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,"无法核实店铺授权。") from None
    except directory._BAD as exc:
        if isinstance(exc,HTTPException):
            raise
    raise HTTPException(503,"本版预算操作暂时无法核实。")


@router.get("/api/v2/ads/timing-strategy")
def timing_strategy(request:Request,store_id:str,release_id:int,observed_day:date,template_key:str,campaign_id:str):
    from v6_timing_strategy import serve
    return serve(request,store_id,release_id,observed_day,template_key,campaign_id)
