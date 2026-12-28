"""Uniform authentication and fail-closed gateway for the PG pilot launchers."""
from __future__ import annotations

import hmac
import re
from urllib.parse import urlencode
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from lx_contract import strict_loads
import pilot_auth as legacy
import v6_auth
import v6_focus
import w3_identity as identity
from w3_policy import AUDIT, AUTH, READ, legacy_code, registered
from w3_web import PREFIX, ASSET

router = APIRouter(prefix="/api/v2/auth")
READ_METHODS = {"GET", "HEAD"}
COOKIE = "ruiyi_w3_"


def _fail(status, message, **data):
    return JSONResponse({"detail":message,**data},status_code=status,
                        headers={"Cache-Control":"private, no-store"})


async def json_body(request, limit=8192):
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].split(";")[0].lower().strip() != "application/json":
        raise HTTPException(415,"请使用 JSON 提交。")
    data = bytearray()
    async for part in request.stream():
        if len(part)+len(data)>limit:
            raise HTTPException(413,"请求过大。")
        data.extend(part)
    try:
        doc = strict_loads(data.decode("utf-8"))
        if isinstance(doc,dict):
            return doc
    except (ArithmeticError,ValueError,RecursionError):
        pass
    raise HTTPException(422,"请求格式不正确。")


def _signature(key, name, token):
    return hmac.digest(key, (name+"/"+token).encode(),"sha256").hex()


def _config(request):
    cfg = legacy.config_from_env()
    if not cfg or cfg.path is not None:
        raise legacy.ConfigUnavailable()
    name = legacy._pc_scope(request, cfg) or "browser"
    return cfg.key, name


def _identify(request):
    key, name = _config(request)
    value = request.cookies.get(COOKIE+name,"")
    if not re.fullmatch("[a-f0-9]{48}\\.[a-f0-9]{64}",value):
        return None
    token, signature = value.split(".")
    if not hmac.compare_digest(signature, _signature(key,name,token)):
        return None
    actor = identity.resolve(token, name)
    if actor:
        return actor, identity.csrf(key, actor.principal)
    return None


def _identity_response(access, csrf):
    menus = ["/workbench-next"]
    if access.allows(READ,admin=True):
        menus.append("/admin/audit")
    if _full_admin(access):
        menus.append("/workbench")
    return dict(user=dict(username=access.principal.username,role=access.principal.role),
                permissions=sorted(access.permissions),auth_version=access.auth_version,
                menus=menus,csrf_token=csrf)


def _full_admin(access):
    # The old HTML embeds the whole roster and multiple administrative readers.
    return access.admin and access.unrestricted and access.permissions == identity.PERMISSIONS


def _login(request, username, password):
    key, name = _config(request)
    access = identity.login(username,password,name)
    if not access:
        return _fail(401,"用户名、密码或账户状态有误。")
    token = access.principal.session_id
    response = JSONResponse(_identity_response(access,identity.csrf(key,access.principal)))
    response.set_cookie(COOKIE+name,token+"."+_signature(key,name,token),
                        max_age=legacy.SESSION_SECONDS,httponly=True,
                        secure=request.url.scheme=="https",samesite="strict",path="/")
    return response


def _text(value, limit=256):
    if not isinstance(value,str) or not 1<=len(value)<=limit or not value.strip():
        return False
    try:
        value.encode("utf-8")
        return True
    except UnicodeError:
        return False


@router.post("/login")
async def login(request:Request):
    data = await json_body(request)
    if (set(data)!={"username","password"} or not _text(data["username"],64)
            or not legacy.USER_NAME.fullmatch(data["username"].lower()) or not _text(data["password"])):
        raise HTTPException(422,"请检查用户名和密码格式。")
    return await run_in_threadpool(_login,request,data["username"].lower(),data["password"])


@router.get("/me")
def me(request:Request):
    return _identity_response(request.state.access,request.state.csrf)


def _clear(request):
    _, name = _config(request)
    response = JSONResponse({"ok":True})
    response.delete_cookie(COOKIE+name,httponly=True,secure=request.url.scheme=="https",samesite="strict")
    return response


@router.post("/logout")
def logout(request:Request):
    identity.logout(request.state.principal)
    return _clear(request)


@router.put("/password")
async def password(request:Request):
    doc = await json_body(request)
    old, new = doc.get("current_password"), doc.get("new_password")
    if (set(doc)!={"current_password","new_password"} or not _text(old) or not _text(new,128)
            or len(new)<12 or old==new or new.strip().lower()==request.state.principal.username):
        raise HTTPException(422,"新密码须为 12–128 个字符，不能与原密码或用户名相同。")
    if not await run_in_threadpool(identity.change_password,request.state.access,old,new):
        raise HTTPException(403,"原密码或账户状态有误。")
    return _clear(request)


def _record(access, action, status, permission):
    with v6_auth.connection() as db:
        identity.audit(db,access.principal.username,action,status,permission)


async def _deny(access, permission):
    await run_in_threadpool(_record,access,"denied",403,permission)
    return _fail(403,"当前账号无权访问该功能或数据范围。",permission=permission,
                 missing_permission=permission)


def _origin(request):
    return (len(request.headers.getlist("origin"))==1 and len(request.headers.getlist("host"))==1
            and legacy.same_origin(request,require=True))


async def _guard(request, call_next):
    path, method = request.scope["path"], request.method
    if not legacy.local_transport(request):
        return _fail(403,"请通过 HTTPS 或本机受信转发访问。")
    if not v6_focus.independent():
        return _fail(503,"试点授权范围未就绪。")
    if method=="GET" and path.startswith(PREFIX) and ASSET.fullmatch(path[len(PREFIX):]):
        return await call_next(request)
    if method=="GET" and path=="/login":
        return await call_next(request)
    if method=="POST" and path==AUTH+"login":
        if not _origin(request) or request.query_params:
            return _fail(403,"请从当前工作台登录。")
        return await call_next(request)
    subject = await run_in_threadpool(_identify,request)
    if subject is None:
        if method=="GET" and path in ("/","/workbench","/admin/audit","/workbench-next"):
            return RedirectResponse("/login?"+urlencode({"next":path}),status_code=303)
        return _fail(401,"请先登录工作台。")
    access, csrf = subject
    request.state.principal = access.principal
    request.state.access = access
    request.state.csrf = csrf
    registered_route, permission = registered(method,path)
    from w4_access import required
    operation = required(method,path)
    if path == "/api/v2/ads/campaigns" and request.headers.get("x-ruiyi-legacy")=="1":
        if not _full_admin(access) or method!="GET":
            return await _deny(access,"ads:read")
        request.scope["path"]="/_original/campaigns"
    elif path.startswith("/_original/"):
        return await _deny(access,"ads:read")
    elif operation:
        permission = operation
        if not access.allows(operation):
            return await _deny(access,operation)
        if "export" in request.query_params and not access.allows("export:csv"):
            return await _deny(access,"export:csv")
    elif path.startswith("/api/v2/admin/"):
        permission = permission or READ
        if not (registered_route and access.allows(READ,admin=True) and access.allows(permission,admin=True)):
            return await _deny(access,permission)
    elif path.startswith(AUTH):
        if not registered_route:
            return await _deny(access,"auth")
    elif path == "/admin/audit" and method=="GET":
        if not access.allows(READ,admin=True):
            await run_in_threadpool(_record,access,"denied",403,READ)
            return await call_next(request)  # The Vue shell has no private data and renders the 403.
    elif path == "/" and method=="GET":
        return RedirectResponse("/workbench" if _full_admin(access) else "/workbench-next",status_code=303)
    elif (path,method) not in {("/workbench-next","GET"),(legacy.LOGOUT,"POST"),(legacy.ME,"GET")}:
        # Before W4 no old heterogeneous aggregate can safely be sliced by a URL argument.
        permission = legacy_code(method,path,request.query_params)
        if (not _full_admin(access) or path.rstrip("/") in
                {legacy.LOGIN,legacy.TOKEN,"/api/v2/ads/timing-supplement"}
                or not legacy.permitted(method,path,access.principal.role)):
            return await _deny(access,permission)
    if method not in READ_METHODS:
        headers = request.headers.getlist("x-csrf-token")
        if not (_origin(request) and len(headers)==1 and headers[0].isascii()
                and hmac.compare_digest(headers[0],csrf)):
            return await _deny(access,"csrf")
    if path==legacy.LOGOUT and method=="POST":
        return await run_in_threadpool(logout,request)
    response = await call_next(request)
    if operation and response.status_code == 403:
        return await _deny(access,operation)
    if method not in READ_METHODS and permission:
        action = "write" if not path.startswith(AUDIT) else "audit/"+path[len(AUDIT):].split("/")[0]
        await run_in_threadpool(_record,access,action,response.status_code,permission)
    return response


async def authentication(request, call_next):
    try:
        response = await _guard(request,call_next)
    except (legacy.ConfigUnavailable,v6_auth.Unavailable):
        return _fail(503,"账户服务暂不可用，请稍后重试。")
    if not request.scope["path"].startswith((PREFIX,"/api/v2/assets/asin-thumb/")) or response.status_code != 200:
        response.headers["Cache-Control"]="private, no-store"
    return response
