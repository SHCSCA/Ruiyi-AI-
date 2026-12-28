"""Admin-only PC command for a single, externally approved timing-template gap.

The PC can request one run. It cannot issue the owner's database ticket,
supply a tool, choose a profile/date, or load the provider credential.
"""
import re
import socket
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from lx_contract import strict_loads
import pilot_auth
import v6_auth
import v6_focus as focus
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, STORE, ENV, DEPLOYMENT
from v6_pc_direct import LOGIN
from v6_read import snapshot
from v6_store import canonical, connect
import os

router = APIRouter(prefix="/api/v2/ads")
SOCKET = "/run/ruiyi-template-once.sock"
MESSAGES = {
    "busy": (409, "已有模板补查在执行，请勿重复提交。"),
    "changed": (409, "业务日或发布版本已变化，请刷新后再核对。"),
    "denied": (403, "管理员会话已失效或无此权限。"),
    "limited": (429, "补查正在冷却、已达限额或缺少有效的一次性许可。"),
    "unavailable": (503, "补查未能确认，请核对收件记录。系统不会自动重试。"),
}


def _fail(reason):
    code, text = MESSAGES.get(reason, MESSAGES["unavailable"])
    raise HTTPException(code, text, headers={"Cache-Control": "no-store"})


def _dispatch(message):
    # The socket is owned by systemd. No process launch, service name, URL or
    # environment variable can be specified by the PC client.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(210)
        conn.connect(SOCKET)
        conn.sendall(canonical(message).encode("utf8") + b"\n")
        with conn.makefile("rb") as stream:
            line = stream.readline(1025)
        if not line.endswith(b"\n") or len(line) > 1024:
            _fail("unavailable")
        return strict_loads(line)


def submit(account, release):
    try:
        with connect() as db, snapshot(db):
            if db.info.dbname != DATABASE or db.info.user != LOGIN:
                _fail("denied")
            ctx = current(db, STORE.upper())
            if ctx["release_id"] != release or ctx.get("release_kind") != "focus":
                _fail("changed")
            day = str(ctx["last"])
        result = _dispatch(dict(username=account.username, session=v6_auth.session_digest(account.session_id),
                                day=day, release_id=release))
        status = result.get("status")
        if status == "no_verified_gap":
            return response(dict(status=status, day=day, release_id=release))
        if status not in ("observed", "empty_for_pilot"):
            _fail(status)
        count, pages = result["matched_campaigns"], result["pages"]
        if (type(count) is not int or not 0 <= count <= 400 or (count > 0) != (status == "observed")
                or type(pages) is not int or pages not in (1, 2)
                or result["base_release_id"] != release or date.fromisoformat(result["day"]).isoformat() != day):
            _fail("unavailable")
        return response(dict(status=status, day=day, release_id=release, matched_campaigns=count, pages=pages))
    except HTTPException:
        raise
    except Exception:
        _fail("unavailable")


@router.post("/timing-supplement")
async def trigger(request: Request, store_id: str, release_id: int):
    account = getattr(request.state, "principal", None)
    if (getattr(account, "role", None) != "admin" or not pilot_auth.USER_NAME.fullmatch(account.username)
            or not re.fullmatch("[a-f0-9]{48}", account.session_id)
            or not focus.independent() or os.environ.get(ENV) != DEPLOYMENT
            or store_id != STORE.upper() or getattr(request.app.state, "pc_on_pg_host", False) is not True
            or len(request.headers.getlist("origin")) != 1 or not pilot_auth.same_origin(request, require=True)):
        _fail("denied")
    q = request.query_params
    if (set(q) != {"store_id", "release_id"} or len(q.multi_items()) != 2
            or str(release_id) != q["release_id"] or not focus.MIN_RELEASE <= release_id <= focus.MAX_RELEASE):
        raise HTTPException(422, "请指定当前试点店铺和发布版本。")
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(422, "分时补查不接受自定义请求、日期或凭据。")
    return await run_in_threadpool(submit, account, release_id)
