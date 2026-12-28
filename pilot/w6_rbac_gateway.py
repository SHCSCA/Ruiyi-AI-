"""W6 gateway helpers shared by the current and read-only rollback packages."""
import hmac
import os
from pathlib import Path
import re
import time

import jwt
from fastapi.responses import JSONResponse
from lx_contract import strict_loads
import pilot_auth
import w3_identity
from w3_policy import RBAC

ISSUER="ruiyi-w6"
AUDIENCE="ruiyi-web"
CLAIMS=["iss","aud","sub","jti","iat","nbf","exp","scope","ver"]


def _signing_key(key):
    # Keep this trust domain separate from legacy JWTs and from CSRF.
    return hmac.digest(key,b"ruiyi/w6/login/hs256","sha256")


def issue(key,name,access):
    now=int(time.time())
    body=dict(iss=ISSUER,aud=AUDIENCE,sub=access.principal.username,
              jti=access.principal.session_id,iat=now,nbf=now,
              exp=now+pilot_auth.SESSION_SECONDS,scope=name,ver=access.auth_version)
    return jwt.encode(body,_signing_key(key),algorithm="HS256")


def identify(key,name,value):
    if not value or len(value)>2048 or not value.isascii():
        return None
    try:
        body=jwt.decode(value,_signing_key(key),algorithms=["HS256"],issuer=ISSUER,
                        audience=AUDIENCE,options={"require":CLAIMS,"strict_aud":True})
    except (jwt.InvalidTokenError,TypeError,ValueError):
        return None
    if (body["scope"]!=name or not isinstance(body["jti"],str)
            or type(body["ver"]) is not int or not isinstance(body["sub"],str)):
        return None
    access=w3_identity.resolve(body["jti"],name)
    if access and access.principal.username==body["sub"] and access.auth_version==body["ver"]:
        return access
    return None


def writable():
    if os.getenv("RUIYI_READ_ONLY","0")!="0":
        return False
    path=os.getenv("RUIYI_WRITE_GATE_FILE")
    if path is None:
        return True
    gate=Path(path)
    try:
        if not gate.is_absolute() or gate.is_symlink() or not gate.is_file():
            return False
        with gate.open("rb") as stream:
            return stream.read(32) in {b"writable",b"writable\n",b"writable\r\n"}
    except (OSError,ValueError):
        return False


async def selector(request,response,access):
    # A read permission for one report does not confer the other reports' figures.
    kind=request.query_params.get("kind")
    direct="ads:read" if kind in ("campaign","group") else "matrix:read"
    if access.allows(direct):
        return response
    fields={"id","name","label","parent_asin","child_asin","campaign_id","asin"}
    raw=b"".join([chunk async for chunk in response.body_iterator])
    doc=strict_loads(raw)
    items=[{k:v for k,v in item.items() if k in fields} for item in doc["items"]]
    return JSONResponse(dict(release_id=doc["release_id"],items=items,total=doc["total"],page_size=20),
                        headers={"X-W5-Cache":response.headers.get("X-W5-Cache","BYPASS")})


def target(request):
    # Never log raw URLs, query strings, bodies, hashes, credentials or headers.
    path=request.scope["path"]
    if path.startswith(RBAC):
        match=re.fullmatch(r"(users|roles)(?:/([a-z0-9][a-z0-9_.-]{1,63})(?:/scope|/reset-password)?)?",
                           path[len(RBAC):])
        if match:
            return match[2] or match[1]
        return "rbac"
    match=re.fullmatch(r"/api/v2/products/(?:parents/)?([A-Z0-9]{10})/[a-z-]+",path)
    if match:
        return match[1]
    for key in ("parent_asin","child_asin"):
        value=request.query_params.get(key,"")
        if re.fullmatch("[A-Z0-9]{10}",value):
            return value
    if path.startswith("/api/v2/admin/"):
        return "audit"
    if path in {"/admin/audit","/admin/rbac","/workbench","/workbench-next"}:
        return path
    return getattr(request.scope.get("route"),"path",None) or "gateway"
