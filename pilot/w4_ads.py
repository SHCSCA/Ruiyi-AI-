"""Read-only, snapshot-pinned W4 advertising routes."""
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Request

from v6_metrics import InvalidEvidence
from w4_access import snapshot
from w4_ads_common import parse, invalid
from w4_ads_detail import hourly, placements, timeline
from w4_ads_scope import Session
from w4_ads_settings import directory
from w4_ads_terms import bid_keywords, hot_terms, negatives, targetings, terms

router = APIRouter(prefix="/api/v2/ads")


@router.get("/top-group")
def automatic_group(request:Request):
    from w8_ads import top_group
    from v6_data_routes import response
    with session(request,"terms:read",campaign=request.query_params.get("campaign_id")) as s:
        return response(dict(release_id=s.ctx["release_id"],group=top_group(s)))


@contextmanager
def session(request,permission="ads:read",*,entities=False,campaign=None,group=None,directory_only=False):
    q=parse(request)
    if not entities and "kind" in q:
        invalid()
    try:
        with snapshot(request,permission) as (db,ctx,access):
            wide=q.get("mode")=="compare"
            active=Session(db,ctx,access,q,campaign_id=None if wide else campaign,
                           group_id=None if wide else group,directory=directory_only)
            active.path=request.url.path
            yield active
    except InvalidEvidence as exc:
        if str(exc)=="focus_release_unavailable":
            raise HTTPException(409,"数据已更新，请重新查询。") from None
        raise HTTPException(503,"本次广告数据无法完整核实，请稍后重试。") from None


@router.get("/entities")
def entities(request:Request):
    with session(request,entities=True,directory_only=True) as s:
        if s.q.get("kind") not in ("campaign","group"):
            invalid()
        return directory(s,entity=True)


@router.get("/campaigns")
def campaigns(request:Request):
    with session(request,directory_only=True) as s:
        return directory(s)


def _campaign(request,campaign_id,read):
    with session(request,campaign=campaign_id,group=request.query_params.get("group_id")) as s:
        if s.q.get("campaign_id",campaign_id)!=campaign_id or "export" in s.q:
            invalid()
        return read(s,campaign_id,s.q.get("group_id"))


def _group(request,group_id,read):
    with session(request,"terms:read",campaign=request.query_params.get("campaign_id"),group=group_id) as s:
        if s.q.get("group_id",group_id)!=group_id:
            invalid()
        return read(s,s.q.get("campaign_id"),group_id)


@router.get("/campaigns/{campaign_id}/hourly-performance")
def campaign_hours(request:Request,campaign_id:str):
    return _campaign(request,campaign_id,hourly)


@router.get("/campaigns/{campaign_id}/placements")
def campaign_placements(request:Request,campaign_id:str):
    return _campaign(request,campaign_id,placements)


@router.get("/campaigns/{campaign_id}/timeline")
def campaign_timeline(request:Request,campaign_id:str):
    kind=request.query_params.get("ad_type")
    if kind in ("SB","SBV","SD"):
        import w9_ads_read
        with session(request,directory_only=True) as s:
            if s.q.get("campaign_id",campaign_id)!=campaign_id or "export" in s.q:
                invalid()
            return w9_ads_read.timeline(s,campaign_id,kind)
    return _campaign(request,campaign_id,timeline)


@router.get("/groups/{group_id}/terms")
def group_terms(request:Request,group_id:str):
    return _group(request,group_id,terms)


@router.get("/groups/{group_id}/targetings")
def group_targets(request:Request,group_id:str):
    return _group(request,group_id,targetings)


@router.get("/groups/{group_id}/negatives")
def group_negatives(request:Request,group_id:str):
    return _group(request,group_id,negatives)
