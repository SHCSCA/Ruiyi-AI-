"""A separate uncached FastAPI router underneath the established W3 session gateway."""
from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from m1_db import ADMIN, READ, HANDLE, enabled, session
from m1_actions import change, save_pref
from m1_read import detail, listing, markers, parents, summary
from w3_auth import json_body

USER="/api/v2/alerts/"
ADMIN_ROOT="/api/v2/admin/alerts/"
router=APIRouter(include_in_schema=False)
from m2_api import router as notifications
router.include_router(notifications)


@router.get(USER+"summary")
def header(request:Request):
    if not enabled():
        return {"enabled":False}
    with session(request,None) as s:
        return summary(s)


@router.get(USER+"parents")
def choices(request:Request):
    with session(request,None) as s:
        from m1_db import permit
        permit(READ in s.caps or ADMIN in s.caps)
        return parents(s,request.query_params)


@router.get(USER+"incidents")
def incidents(request:Request):
    with session(request) as s:
        return listing(s,request.query_params)


@router.get(USER+"incidents/{pid}")
def incident(request:Request,pid:str):
    with session(request) as s:
        return detail(s,pid)


async def submit(request,func,capability,*,write=True,limit=8192,manage=False):
    doc=await json_body(request,limit)
    def run():
        with session(request,capability,write=write,manage=manage) as s:
            return func(s,doc)
    return await run_in_threadpool(run)


@router.post(USER+"markers")
async def badges(request:Request):
    return await submit(request,markers,READ,write=False,limit=100000)


@router.post(USER+"actions")
async def act(request:Request):
    return await submit(request,change,HANDLE)


@router.post(USER+"undo")
async def undo(request:Request):
    return await submit(request,lambda s,d:change(s,d,True),HANDLE)


@router.put(USER+"me/preferences")
async def update_me(request:Request):
    return await submit(request,save_pref,READ,limit=16384)


@router.get(ADMIN_ROOT+"rules")
def rules(request:Request):
    from m1_store import settings
    with session(request,ADMIN) as s:
        return settings(s.db)


@router.put(ADMIN_ROOT+"rules")
async def configure(request:Request):
    from m1_admin import save_rules
    return await submit(request,save_rules,ADMIN,limit=262144)


@router.post(ADMIN_ROOT+"backtest")
async def compare(request:Request):
    from m1_admin import preview
    return await submit(request,preview,ADMIN,write=False,limit=262144)


@router.get(ADMIN_ROOT+"role-capabilities")
def role_caps(request:Request):
    from m1_admin import capabilities
    with session(request,ADMIN,manage=True) as s:
        return capabilities(s)


@router.put(ADMIN_ROOT+"role-capabilities")
async def update_caps(request:Request):
    from m1_admin import save_capabilities
    return await submit(request,save_capabilities,ADMIN,manage=True)


@router.get(ADMIN_ROOT+"templates")
def templates(request:Request):
    from m1_templates import listing
    with session(request,ADMIN) as s:
        return listing(s,request.query_params)


@router.get(ADMIN_ROOT+"templates/{key}")
def template(request:Request,key:str):
    from m1_templates import detail
    with session(request,ADMIN) as s:
        return detail(s,key)


@router.post(ADMIN_ROOT+"templates/{key}/preview")
async def preview(request:Request,key:str):
    from m1_templates import preview
    return await submit(request,lambda s,d:preview(s,key,d),ADMIN,write=False,limit=131072)


@router.put(ADMIN_ROOT+"templates/{key}")
async def schedule(request:Request,key:str):
    from m1_templates import save
    return await submit(request,lambda s,d:save(s,key,d),ADMIN,limit=131072)
