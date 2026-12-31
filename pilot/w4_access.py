"""Common W4 gateway. Resolve request identity again in the data transaction."""
from contextlib import contextmanager
import re

from fastapi import HTTPException
import v6_focus as focus
import w3_identity as identity
from v6_auth import session_digest
from v6_context import current
from v6_store import connect

ROOT="/api/v2/"
STATIC={
    "operations/context":"overview:read","overview/trend":"overview:read",
    "daily/summary":"overview:read","matrix":"matrix:read","entities":"matrix:read",
    "ads/campaigns":"ads:read","ads/entities":"ads:read","ads/top-group":"terms:read",
    "terms/review":"terms:read",
}
PARAMS=(
    ("GET",r"terms/review/[a-f0-9]{64}","terms:read"),
    ("POST",r"operations/refresh-today","overview:read"),
    ("GET",r"products/parents/[A-Z0-9]{10}/core-keywords","matrix:read"),
    ("POST",r"products/parents/[A-Z0-9]{10}/core-keywords/distribute","keywords:write"),
    ("POST",r"products/[A-Z0-9]{10}/core-keywords/monitor","keywords:write"),
    ("POST",r"products/parents/[A-Z0-9]{10}/target-acos","profile:write"),
    ("GET",r"assets/asin-thumb/[A-Z0-9]{10}","matrix:read"),
    ("GET",r"products/[A-Z0-9]{10}/core-keywords","matrix:read"),
    ("PUT",r"products/[A-Z0-9]{10}/core-keywords","keywords:write"),
    ("PUT",r"products/[A-Z0-9]{10}/target-acos","profile:write"),
    ("PUT",r"products/parents/[A-Z0-9]{10}/category","category:write"),
    ("GET",r"products/parents/[A-Z0-9]{10}/category-impact","category:write"),
    ("GET",r"ads/campaigns/[1-9][0-9]{0,30}/(hourly-performance|placements|timeline)","ads:read"),
    ("GET",r"ads/groups/[1-9][0-9]{0,30}/(terms|targetings|negatives)","terms:read"),
)


def required(method,path):
    if not path.startswith(ROOT):
        return None
    key=path[len(ROOT):]
    if method=="GET" and key in STATIC:
        return STATIC[key]
    return next((p for m,r,p in PARAMS if method==m and re.fullmatch(r,key)),None)


def deny(permission):
    raise HTTPException(403,"当前账号无权访问该范围或执行此操作。", headers={"X-Required-Permission":permission})


def scope(request,permission):
    access=getattr(request.state,"access",None)
    if not access or not (access.allows(permission) or context_allowed(request,access,permission)):
        deny(permission)
    if "export" in request.query_params and not access.allows("export:csv"):
        deny("export:csv")
    return access


def context_allowed(request,access,permission):
    # Date context and minimal selectors are shared by multiple operating pages.
    # No report, export or numerical filter can be opened by these exceptions.
    if not access.permissions & identity.OP_READ:
        return False
    path=getattr(getattr(request,"url",None),"path","")
    if permission=="overview:read" and path==ROOT+"operations/context":
        return True
    if (path!=ROOT+"entities" or permission not in {"ads:read","matrix:read"}
            or set(request.query_params)-{"q","kind","parent_asin","child_asin","category",
                                        "release_id","start_date","end_date","campaign_id"}):
        return False
    kind=request.query_params.get("kind")
    if kind in ("campaign","group"):
        return bool({"ads:read","terms:read"} & access.permissions)
    return kind in ("product","category") and permission=="matrix:read"


def authorize(db,request,permission,*,lock=False):
    access=scope(request,permission)
    user=access.principal
    if lock:
        # Serialize the authorization decision with a concurrent category reassignment.
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("profile:"+identity.STORE,))
    row=db.execute("""
       SELECT a.role,u.auth_version
       FROM w3.sys_session s JOIN w3.sys_user u USING(username,auth_version)
       JOIN v6.sys_accounts a ON a.username=u.username AND a.active
       WHERE s.session_hash=%s AND s.username=%s AND s.store_id=%s
         AND s.revoked_at IS NULL AND s.expires_at>clock_timestamp()
    """+(" FOR UPDATE OF u,s" if lock else ""),
      (session_digest(user.session_id),user.username,identity.STORE)).fetchone()
    if not row or row!=(user.role,access.auth_version):
        deny(permission)
    fresh=identity.role_scope(db,user.username,*row,user.session_id)
    if not fresh or fresh!=access:
        deny(permission)
    return access


def pin(request):
    params=request.query_params
    if len(params)!=len(params.multi_items()):
        raise HTTPException(422,"查询条件不得重复。")
    value=params.get("release_id")
    if value is not None and (not re.fullmatch("[1-9][0-9]{9}",value)
                              or not focus.MIN_RELEASE<=int(value)<=focus.MAX_RELEASE):
        raise HTTPException(422,"无效的查询版本。")
    return int(value) if value else None


def bind(db,release=None):
    if not focus.independent():
        deny("matrix:read")
    ctx=current(db,identity.STORE,release_id=release)
    if (ctx.get("stage")!="preview" or ctx.get("release_kind")!="focus"
            or ctx["store_id"]!=identity.STORE or ctx["scope_id"]!=focus.data_scope(ctx["sid"])):
        deny("matrix:read")
    if release is not None and ctx["release_id"]!=release:
        raise HTTPException(409,"所选数据已更新，请重新查询。")
    return ctx


@contextmanager
def snapshot(request,permission):
    release=pin(request)
    from contextlib import nullcontext
    from w5_runtime import head,web
    access=scope(request,permission)
    active=getattr(request.state,"w5_bound",None)
    with (nullcontext(active[0]) if active else web(export="export" in request.query_params)) as db:
        ctx=active[1] if active else head(db,access,release)
        q=request.query_params
        parent,child=q.get("parent_asin"),q.get("child_asin")
        if (parent or child) and not access.permits_product(parent,child):
            deny(permission)
        if q.get("store_id",identity.STORE)!=identity.STORE:
            deny(permission)
        if ("export" in q or q.get("page","1")!="1") and release is None:
            raise HTTPException(409,"请先按当前条件查询并锁定数据。")
        yield db,ctx,access
