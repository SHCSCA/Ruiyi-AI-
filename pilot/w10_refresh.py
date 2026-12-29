"""Authenticated web entry. The web process has no supplier credential and never chooses an ASIN or date."""
import json
import os
from pathlib import Path
import socket
import re

from fastapi import APIRouter,HTTPException,Request
from starlette.concurrency import run_in_threadpool
from v6_data_routes import response
from v6_store import connect
from w3_identity import audit
from w4_access import authorize,scope
from w5_runtime import head,web

router=APIRouter(prefix="/api/v2/operations")
PERMISSION="overview:read"
LANE=os.getenv("RUIYI_REFRESH_LANE","ruiyi-w10")
if not re.fullmatch(r"ruiyi-w[0-9]+",LANE):
    raise ValueError("invalid refresh lane")
SOCKET=f"/run/{LANE}/refresh.sock"
TEXT={
    "running":"今日数据正在同步，请稍候。",
    "cooldown":"数据刚更新过，请稍后再试。",
    "updated":"今日盘中已更新。",
    "unavailable":"上游暂时不可用，已保留上次核实的数据。",
}
REASONS={
    "capacity":"存储空间接近保留线，暂停刷新并保留已发布数据。",
    "cutover":"美西换日核对中，完成后可刷新今日。",
    "throttled":"领星暂时限制请求，稍后再试。已保留当前数据。",
    "pending":"最新一批数据正在核对，稍后再试。",
    "maintenance":"维护期间暂不刷新，已保留上次核实的数据。",
}


def socket_path():
    if os.getenv("W10_ISOLATED")=="1":
        path=Path(os.environ["RUIYI_W10_SOCKET"])
        if path.name!="refresh.sock" or path.parent.parent!=Path("/dev/shm") or not path.parent.name.startswith("w6-dr-"):
            raise ValueError("unexpected test endpoint")
        return str(path)
    return SOCKET


def command(kind=b"manual\n"):
    # Two literal commands only, no arbitrary paths or arguments from a request.
    if kind not in (b"manual\n",b"timer\n"):
        raise ValueError("unknown source")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(socket_path())
        s.settimeout(135)
        s.sendall(kind)
        with s.makefile("rb") as stream:
            line=stream.readline(1025)
        if not line.endswith(b"\n") or len(line)>1024:
            raise ValueError("invalid worker response")
        data=json.loads(line)
        if not isinstance(data,dict) or data.get("status") not in TEXT:
            raise ValueError("invalid result")
        return data


def deliver(request):
    with connect() as auth,auth.transaction():
        access=authorize(auth,request,PERMISSION)
        audit(auth,access.principal.username,"refresh.today.request",202,PERMISSION)
    try:
        reply=command()
    except (ValueError,KeyError,OSError,AttributeError):
        reply={"status":"unavailable"}
    # Read back the authoritative publication, including on timeout or rejection.
    with web() as db:
        current=head(db,access)
    state=reply["status"]
    if state=="updated" and (type(reply.get("release_id"))!=int or current["release_id"]<reply["release_id"]):
        state="unavailable"
    result=dict(status=state,release_id=current["release_id"],published_at=current["published"],
                message=REASONS.get(reply.get("reason"),TEXT[state]))
    if state in ("cooldown","unavailable"):
        retry=reply.get("retry_after_seconds")
        if type(retry) is int and 1<=retry<=180:
            result.update(retry_after_seconds=retry)
    with connect() as auth,auth.transaction():
        verified=authorize(auth,request,PERMISSION)
        audit(auth,verified.principal.username,"refresh.today."+state,200,PERMISSION,
              after=dict(release_id=result["release_id"],status=state))
    return response(result)


@router.post("/refresh-today")
async def refresh_today(request:Request):
    # w3_auth checks the same origin, active session, CSRF and write gate before dispatch.
    scope(request,PERMISSION)
    if request.query_params or request.headers.get("content-length","0") not in ("0","2"):
        raise HTTPException(422,"仅可刷新今日，无需填写条件。")
    async for piece in request.stream():
        if piece not in (b"",b"{}"):
            raise HTTPException(422,"仅可刷新今日，无需填写条件。")
    return await run_in_threadpool(deliver,request)
