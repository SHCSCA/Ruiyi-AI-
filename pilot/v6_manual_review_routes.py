"""Admin gateway for a single approved product on the bound PC test service.

The API records a request or an explicit decision. Only the test-host worker
can contact the provider. The store binds each task and decision to its owner.
"""
from datetime import date, datetime, timedelta
import os
import re

from fastapi import APIRouter, HTTPException, Request
from psycopg import Error as DatabaseError
from starlette.concurrency import run_in_threadpool

from lx_contract import strict_loads
import pilot_auth
import v6_focus as focus
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, DEPLOYMENT, ENV, STORE
from v6_metrics import InvalidEvidence, PT
from v6_pc_direct import LOGIN
from v6_store import connect


router = APIRouter(prefix="/api/v2/product-review")
_HEX = re.compile(r"[0-9a-f]{64}")
_CREATE = {"release_id", "start_date", "end_date", "parent_asin", "child_asin"}
_CONFLICTS = {
    "manual_review_expired": "复核预览已过期，请重新发起复核。",
    "manual_review_changed": "复核依据已变化，旧预览不能提交。请刷新到最新版本后重新复核。",
    "manual_review_busy": "已有复核任务在处理，请稍后重试。",
    "manual_review_not_ready": "任务状态已变化，请刷新后查看。",
}


def _reject(code, message, *, stale=False):
    headers = {"Cache-Control": "no-store"}
    if stale:
        headers["X-Review-Conflict"] = "stale-preview"
    raise HTTPException(code, message, headers=headers)


def _admin(request):
    account = getattr(request.state, "principal", None)
    if account is None:
        _reject(401, "请登录后再复核商品数据。")
    username = getattr(account, "username", None)
    if (getattr(account, "role", None) != "admin" or not isinstance(username, str)
            or not pilot_auth.USER_NAME.fullmatch(username)):
        _reject(403, "仅管理员可复核商品数据。")
    if not focus.independent() or os.environ.get(ENV) != DEPLOYMENT:
        _reject(403, "仅开放指定测试服的试点商品复核。")
    # The session middleware also supports bearer clients. These decisions
    # require a same-origin POST even when a bearer token is supplied.
    if (len(request.headers.getlist("origin")) > 1
            or not pilot_auth.same_origin(request, require=request.method == "POST")):
        _reject(403, "请从当前工作台发起操作。")
    if request.query_params:
        _reject(422, "商品复核不接受额外查询条件。")
    return username


async def _body(request):
    media = request.headers.getlist("content-type")
    if len(media) != 1 or media[0].split(";", 1)[0].strip().lower() != "application/json":
        _reject(415, "请使用 JSON 提交复核请求。")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 4096:
            _reject(413, "复核请求过大。")
        raw.extend(chunk)
    try:
        data = strict_loads(raw.decode("utf-8"))
    except (ValueError, ArithmeticError, RecursionError):
        _reject(422, "请检查复核请求格式。")
    if not isinstance(data, dict):
        _reject(422, "请检查复核请求格式。")
    return data


def _day(value):
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError):
        _reject(422, "请使用完整的美西业务日。")
    if str(day) != value:
        _reject(422, "请使用完整的美西业务日。")
    return day


def _selection(data):
    release = data.get("release_id")
    if (data.keys() - _CREATE or type(release) is not int
            or not focus.MIN_RELEASE <= release <= focus.MAX_RELEASE):
        _reject(422, "请核对商品版本和请求字段。")
    parent, child = data.get("parent_asin"), data.get("child_asin")
    if (parent is None) == (child is None):
        _reject(422, "请单独选择一个父体或一个子体。")
    asin, allowed = (parent, focus.PARENTS) if parent is not None else (child, focus.CHILDREN)
    if not isinstance(asin, str) or asin not in allowed:
        _reject(403, "仅可复核已授权的试点商品。")
    first, last = _day(data.get("start_date")), _day(data.get("end_date"))
    if first > last:
        _reject(422, "开始日期不能晚于结束日期。")
    return release, dict(parent=parent, child=child, first=first, last=last)


def _context(db):
    if db.info.dbname != DATABASE or db.info.user != LOGIN:
        _reject(403, "仅可访问指定测试库。")
    ctx = current(db)
    if (ctx.get("stage") != "preview" or ctx.get("release_kind") != "focus"
            or ctx.get("store_id", "").lower() != STORE
            or ctx.get("scope_id") != focus.data_scope(ctx.get("sid"))):
        _reject(403, "仅可访问试点商品版本。")
    return ctx


def _serve(action, username, *args):
    try:
        # An uninstalled queue must not prevent the rest of the PC app starting.
        import v6_manual_review_store as store
        with connect() as db, db.transaction():
            if action in ("get", "active"):
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx = _context(db)
            if action == "create":
                release, selection = args
                if release != ctx["release_id"]:
                    _reject(409, "当前版本已更新，请先查看最新版本。")
                stamp = db.execute("SELECT clock_timestamp()").fetchone()[0]
                if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
                    raise InvalidEvidence("invalid_business_clock")
                today = stamp.astimezone(PT).date()
                if not (max(ctx["first"], today - timedelta(days=365)) <= selection["first"]
                        <= selection["last"] <= ctx["closed_through"] < today):
                    _reject(422, "请选择近 365 个已结束且已发布的美西业务日。")
                result = store.create(db, ctx, username, **selection)
            elif action == "get":
                result = store.get(db, ctx, username, *args)
            elif action == "active":
                result = store.active(db, ctx, username, *args)
            elif action == "confirm":
                result = store.confirm(db, ctx, username, *args)
            else:
                result = store.cancel(db, ctx, username, *args)
            if not isinstance(result, dict):
                raise InvalidEvidence("invalid_review_result")
            return response(result)
    except InvalidEvidence as exc:
        reason = str(exc)
        if reason == "manual_review_missing":
            _reject(404, "找不到该复核任务。")
        if reason in _CONFLICTS:
            _reject(409, _CONFLICTS[reason], stale=reason == "manual_review_changed")
        if reason == "store_not_authorized":
            _reject(403, "无权访问该店铺。")
    except (DatabaseError, ModuleNotFoundError):
        pass
    _reject(503, "商品复核服务暂不可用。")


def _job(job_id):
    if not _HEX.fullmatch(job_id):
        _reject(422, "请核对复核任务编号。")
    return job_id


@router.post("")
async def create(request: Request):
    username = _admin(request)
    selection = _selection(await _body(request))
    return await run_in_threadpool(_serve, "create", username, *selection)


async def _lookup_admin(request):
    username = _admin(request)
    async for chunk in request.stream():
        if chunk:
            _reject(422, "查询复核任务不接受请求体。")
    return username


@router.get("/active/{asin}")
async def active(request: Request, asin: str):
    username = await _lookup_admin(request)
    if not focus.reviewable_asin(asin):
        _reject(403, "仅可复核已授权的试点商品。")
    return await run_in_threadpool(_serve, "active", username, asin)


@router.get("/{job_id}")
async def get(request: Request, job_id: str):
    username = await _lookup_admin(request)
    return await run_in_threadpool(_serve, "get", username, _job(job_id))


@router.post("/{job_id}/confirm")
async def confirm(request: Request, job_id: str):
    username = _admin(request)
    data = await _body(request)
    token = data.get("token")
    if set(data) != {"token"} or not isinstance(token, str) or not _HEX.fullmatch(token):
        _reject(422, "请从复核预览中确认本次修订。")
    return await run_in_threadpool(_serve, "confirm", username, _job(job_id), token)


@router.post("/{job_id}/cancel")
async def cancel(request: Request, job_id: str):
    username = _admin(request)
    if await _body(request):
        _reject(422, "取消复核不接受自定义参数。")
    return await run_in_threadpool(_serve, "cancel", username, _job(job_id))
