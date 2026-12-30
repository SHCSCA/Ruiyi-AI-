"""Uniform authentication and fail-closed gateway for the PG pilot launchers."""
from __future__ import annotations

import hmac
from uuid import uuid4
from urllib.parse import urlencode
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from lx_contract import strict_loads
import pilot_auth as legacy
import v6_auth
import v6_focus
import w3_identity as identity
from w3_policy import AUDIT, AUTH, READ, MANAGE, RBAC, legacy_code, registered
import w6_rbac_gateway as gateway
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


def _config(request):
    cfg = legacy.config_from_env()
    if not cfg or cfg.path is not None:
        raise legacy.ConfigUnavailable()
    name = legacy._pc_scope(request, cfg) or "browser"
    return cfg.key, name


def _identify(request):
    key, name = _config(request)
    value = request.cookies.get(COOKIE+name,"")
    actor = gateway.identify(key,name,value)
    if actor:
        return actor, identity.csrf(key, actor.principal)
    return None


def _identity_response(access, csrf):
    menus = ["/workbench-next"]
    if access.allows(READ,admin=True):
        menus.append("/admin/audit")
        if access.allows(MANAGE,admin=True):
            menus.append("/admin/rbac")
    return dict(user=dict(username=access.principal.username,role=access.principal.role,
                          role_code=access.role_code or access.principal.role,role_name=access.role_name),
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
    token = gateway.issue(key,name,access)
    response = JSONResponse(_identity_response(access,identity.csrf(key,access.principal)))
    response.set_cookie(COOKIE+name,token,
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


def _record(request, action, status, permission,reason=None):
    who=getattr(request.state,"principal",None)
    # This transaction starts after the handler has unwound any failed business transaction.
    with v6_auth.connection() as db:
        identity.audit(db,who.username if who else "anonymous",action,status,permission,
                       target=gateway.target(request),reason=reason)


async def _deny(request, permission, reason="当前账号缺少此权限或管理身份"):
    request.state.denial=(permission,reason)
    return _fail(403,"当前账号无权访问该功能或数据范围。",permission=permission,
                 missing_permission=permission)


def _origin(request):
    return (len(request.headers.getlist("origin"))==1 and len(request.headers.getlist("host"))==1
            and legacy.same_origin(request,require=True))


async def _guard(request, call_next):
    path, method = request.scope["path"], request.method
    if not legacy.local_transport(request):
        request.state.denial=("transport","连接来源未获授权")
        return _fail(403,"请通过 HTTPS 或本机受信转发访问。")
    if not v6_focus.independent():
        return _fail(503,"试点授权范围未就绪。")
    if getattr(request.state,"focus_denied",False):
        subject=await run_in_threadpool(_identify,request)
        if subject:
            request.state.principal=subject[0].principal
        code=registered(method,path)[1] or legacy_code(method,path,request.query_params)
        return await _deny(request,code,"接口或查询条件未获授权")
    if method=="GET" and path.startswith(PREFIX) and ASSET.fullmatch(path[len(PREFIX):]):
        return await call_next(request)
    if method=="GET" and path=="/login":
        return await call_next(request)
    if method=="POST" and path==AUTH+"login":
        if not _origin(request) or request.query_params:
            request.state.denial=("auth","登录来源或条件未获授权")
            return _fail(403,"请从当前工作台登录。")
        return await call_next(request)
    subject = await run_in_threadpool(_identify,request)
    if subject is None:
        if method=="GET" and path in ("/","/workbench","/admin/audit","/admin/rbac","/workbench-next"):
            return RedirectResponse("/login?"+urlencode({"next":path}),status_code=303)
        return _fail(401,"请先登录工作台。")
    access, csrf = subject
    request.state.principal = access.principal
    request.state.access = access
    request.state.csrf = csrf
    registered_route, permission = registered(method,path)
    from w4_access import required,context_allowed
    operation = required(method,path)
    if path.startswith("/_original/") or "x-ruiyi-legacy" in request.headers:
        return await _deny(request,"ads:read","不允许从旧版入口访问")
    elif path.startswith(("/api/v2/alerts/","/api/v2/admin/alerts/")):
        from m1_policy import route,A
        permission="alerts:admin" if path.startswith(A) else (
            "alerts:handle" if path.endswith(("/actions","/undo")) else "alerts:read")
        if not route(method,path,request.query_params) or (path.startswith(A) and not access.allows(READ,admin=True)):
            return await _deny(request,permission)
    elif operation:
        permission = operation
        if not (access.allows(operation) or context_allowed(request,access,operation)):
            return await _deny(request,operation)
        if "export" in request.query_params and not access.allows("export:csv"):
            return await _deny(request,"export:csv")
    elif path.startswith("/api/v2/admin/"):
        permission = permission or READ
        if not (registered_route and access.allows(READ,admin=True) and access.allows(permission,admin=True)):
            return await _deny(request,permission)
    elif path.startswith(AUTH):
        if not registered_route:
            return await _deny(request,"auth")
    elif path in ("/admin/audit","/admin/rbac") and method=="GET":
        permission=READ if path=="/admin/audit" else MANAGE
        if not access.allows(permission,admin=True):
            request.state.denial=(permission,"当前账号没有后台访问权限")
            return await call_next(request)  # The Vue shell has no private data and renders the 403.
    elif path == "/" and method=="GET":
        return RedirectResponse("/workbench-next",status_code=303)
    elif path=="/workbench" and method=="GET" and _full_admin(access):
        return RedirectResponse("/workbench-next",status_code=303)
    elif (path,method) not in {("/workbench-next","GET"),(legacy.LOGOUT,"POST"),(legacy.ME,"GET")}:
        # Before W4 no old heterogeneous aggregate can safely be sliced by a URL argument.
        permission = legacy_code(method,path,request.query_params)
        if (path.startswith("/api/") or not _full_admin(access) or path.rstrip("/") in
                {legacy.LOGIN,legacy.TOKEN,"/api/v2/ads/timing-supplement"}
                or not legacy.permitted(method,path,access.principal.role)):
            return await _deny(request,permission)
    if method not in READ_METHODS:
        headers = request.headers.getlist("x-csrf-token")
        if not (_origin(request) and len(headers)==1 and headers[0].isascii()
                and hmac.compare_digest(headers[0],csrf)):
            return await _deny(request,"csrf","请求来源或防伪凭据无效")
        if path not in (legacy.LOGOUT,AUTH+"logout") and not gateway.writable():
            await run_in_threadpool(_record,request,"write",503,permission,"维护期间暂停写入")
            return _fail(503,"维护期间暂停写入，请稍后再试。")
    if path==legacy.LOGOUT and method=="POST":
        return await run_in_threadpool(logout,request)
    response = await call_next(request)
    if path=="/api/v2/entities" and response.status_code==200:
        return await gateway.selector(request,response,access)
    if response.status_code==403:
        if path==AUTH+"password":
            request.state.denial=("auth","当前密码或账号状态不正确")
            return response
        return await _deny(request,response.headers.get("X-Required-Permission") or permission or "auth",
                           getattr(request.state,"failure_reason","目标超出授权范围或权限已变更"))
    if (method not in READ_METHODS and permission
            and (not (path.startswith(RBAC) or operation) or response.status_code>=400)):
        action = "write" if not path.startswith(AUDIT) else "audit/"+path[len(AUDIT):].split("/")[0]
        await run_in_threadpool(_record,request,action,response.status_code,permission,
                                getattr(request.state,"failure_reason",None))
    return response


async def authentication(request, call_next):
    tag=uuid4().hex
    token=identity.request_id.set(tag)
    request.state.gateway_active=True
    try:
        response = await _guard(request,call_next)
        if response.status_code==403:
            code,reason=getattr(request.state,"denial",("auth","请求未获授权"))
            await run_in_threadpool(_record,request,"denied",403,code,reason)
    except (legacy.ConfigUnavailable,v6_auth.Unavailable):
        response=_fail(503,"账户服务暂不可用，请稍后重试。")
    finally:
        identity.request_id.reset(token)
    response.headers["X-Request-ID"]=tag
    if not request.scope["path"].startswith((PREFIX,"/api/v2/assets/asin-thumb/")) or response.status_code != 200:
        response.headers["Cache-Control"]="private, no-store"
    return response
