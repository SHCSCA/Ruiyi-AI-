"""Administrator intake audit. Publish metadata only and keep W2's one-shot gate."""
from datetime import date, timedelta, timezone
import logging
import os

from fastapi import APIRouter, HTTPException, Request
from psycopg import Error as DatabaseError

import v6_focus as focus
import v6_manual_supplement as once
import v6_sp_log_rejection as rejection
import w3_monitor_host as host
import w3_monitor_schedule as schedule
from w3_ad_clock import advertising
from v6_ad_routes import LOG, VARIANTS, select_batches
from v6_capacity import MIB, _db_limit, _state
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, DATA_RESERVE_MIB, DEPLOYMENT, ENV, HISTORY_LIMIT_MIB, STORE
from v6_focus_receipts import _status
from v6_interface_coverage import inventory
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT
from v6_store import connect

router = APIRouter(prefix="/api/v2/admin/audit")
# Snapshot from the documented full-store inventory of 2026-12-23. Do not
# query the sealed rows to render a dashboard. The UI identifies the date.
_ARCHIVE = dict(parents=1098, children=1666, counted_on="2026-12-15", recorded_on="2026-12-23",
                access="sealed", cleanup="paused")
_SAFE_FIELDS = ("id", "name", "group", "status", "contract_verified", "catalog_only", "field_count",
                "first", "last", "batches", "observed", "empty", "partial", "extracted",
                "invalid", "quarantined")
_MISSING = (DatabaseError, InvalidEvidence, ValueError, KeyError, TypeError, OSError, IndexError)
_CLOCK = """SELECT transaction_timestamp(),host(inet_server_addr()),pg_database_size(current_database())"""


def _admin(request):
    if getattr(getattr(request.state, "principal", None), "role", None) != "admin":
        raise HTTPException(403, "仅管理员可访问审计中心。")


def _inputs(request, allowed):
    _admin(request)
    q = request.query_params
    if set(q) - allowed or len(q.multi_items()) != len(q):
        raise HTTPException(422, "请核对查询条件。")
    if not focus.independent() or os.environ.get(ENV) != DEPLOYMENT:
        raise HTTPException(403, "仅可查看指定店铺的试点数据。")


def enabled(request):
    return (os.environ.get("RUIYI_W3_TEMPLATE_ONCE") == "1"
            and getattr(request.app.state, "pc_on_pg_host", False) is True)


def _cooled(db, ctx, now, allow):
    row = db.execute("""SELECT limited_at,blocked_until,last_request_at FROM lx_source.mcp_rate_window
                        WHERE source=%s""", (ctx["store_id"],)).fetchone()
    if not row:
        return None
    limited, blocked, last = row
    # The app has no permission to read owner tickets. This is only a lower
    # bound. Rolling quota, single-use ticket, ownership and gap stay in W2.
    retry_at = max((x for x in (blocked, last + timedelta(hours=6) if last else None)
                    if x and x > now), default=None)
    reason = None
    if not allow:
        reason = "单次补查已暂停。日常采集仍由开放接口执行。"
    elif ctx["last"] != now.astimezone(PT).date():
        reason = "美西今日尚未发布，不能补查旧日期。"
    elif retry_at:
        reason = "尚未达到服务端等待时间或六小时间隔。"
    return dict(paused=not allow, limited_at=limited, blocked_until=blocked, last_request_at=last,
                retry_at=retry_at, reason=reason, may_request=reason is None)


def _coverage(db, ctx):
    data = inventory(db, ctx)
    if {item["id"] for item in data["items"]} != set(range(1, 67)) or len(data["items"]) != 66:
        raise InvalidEvidence("invalid_catalogue")
    return dict(verified=data["contract_verified_count"], version=data["contract"],
                complete=data["contract_complete"], as_of=data["as_of"],
                items=[{k: row[k] for k in _SAFE_FIELDS} for row in data["items"]])


def _rejections(db, ctx, profile):
    """Only count traceable same-day 102s. A later D+1 rejection is separate."""
    day, cutoff = ctx["last"], ctx["published"]
    rows = db.execute(rejection._QUERY, (ctx["store_id"], [day], cutoff, cutoff)).fetchall()
    facts = []
    for observed, role, scope, key, slot, at, recorded, page, code, reason, field in rows:
        if (observed != day or code != 102 or type(page) is not int or not 0 < page <= 1_000_000
                or not rejection._valid_note(reason, field)
                or not all(rejection._stamp(v) for v in (at, slot, recorded))
                or not rejection._matches(ctx, profile, day, role, scope, key, slot)):
            continue
        start, event, saved = (v.astimezone(timezone.utc) for v in (slot, at, recorded))
        if start <= event <= saved <= cutoff and event-start < timedelta(hours=1) and event.astimezone(PT).date() == day:
            facts.append(event)
    return dict(count=len(facts), first=min(facts, default=None), last=max(facts, default=None))


def _logs(db, ctx, profile, day):
    if day != ctx["last"]:
        row = db.execute("""SELECT release_id FROM v6.focus_manifest
          WHERE store_id=%s AND sid=%s AND scope_id=%s AND last_day=%s AND release_id<=%s
          ORDER BY release_id DESC LIMIT 1""",
                         (ctx["store_id"], ctx["sid"], ctx["scope_id"], day, ctx["release_id"])).fetchone()
        if not row:
            return None
        ctx = advertising(db, current(db, ctx["store_id"], release_id=row[0]), historical=True)
        if ctx["last"] != day:
            raise InvalidEvidence("wrong_operation_day")
    selected = select_batches(db, ctx, day, day, profile, [LOG])
    parts = {(day, key): _status(selected.get((day, LOG, key)), (day, LOG, key), ctx)
             for key in VARIANTS[LOG]}
    # Surface inaccessible diagnostics as a distinct state. W2's attach()
    # intentionally lets its ordinary callers continue if this grant is absent.
    diagnostics = _optional(db, lambda: _rejections(db, ctx, profile))
    if diagnostics is not None:
        rejection.attach(db, ctx, profile, parts, include_recovery=True)
        rejection.describe(parts)
    return dict(day=day, release_id=ctx["release_id"], as_of=ctx["published"],
                diagnostics=diagnostics, items=list(parts.values()))


def _optional(db, read):
    """Do not lose independent evidence or turn missing grants into empty rows."""
    try:
        with db.transaction():
            return read()
    except _MISSING as exc:
        logging.getLogger(__name__).warning("optional receipt unavailable type=%s sqlstate=%s",
                                            type(exc).__name__, getattr(exc,"sqlstate",None))
        return None


def _snapshot(request, *, log_day=None, receipts=False):
    hosted = getattr(request.app.state, "pc_on_pg_host", False) is True
    try:
        with connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db.execute("SET LOCAL statement_timeout='10s'")
            if db.info.dbname != DATABASE:
                raise HTTPException(403, "当前数据库未获授权。")
            ctx = current(db, STORE.upper())
            shop, sid, profile = bound(db)
            if (ctx.get("release_kind") != "focus" or ctx.get("stage") != "preview"
                    or (shop, sid) != (ctx["store_id"], ctx["sid"]) or shop.lower() != STORE
                    or ctx["scope_id"] != focus.data_scope(sid)):
                raise HTTPException(403, "无法核实试点范围。")
            now, server, size = db.execute(_CLOCK).fetchone()
            ads = advertising(db, ctx)
            result = dict(store_id=shop, release_id=ctx["release_id"], published=ctx["published"],
                          observed=now, jobs=schedule.read(db, dict(ctx,ad_cutoff=ads["published"]), profile, now))
            if receipts:
                day = log_day or ctx["last"]
                if not ctx["first"] <= day <= ctx["last"]:
                    raise HTTPException(422, "请选择试点发布范围内的日期。")
                result.update(first=ctx["first"], last=ctx["last"], log_day=day,
                              coverage=_coverage(db, ads),
                              operations=_optional(db, lambda: _logs(db, ads, profile, day)),
                              supplement=_optional(db, lambda: _cooled(db, ctx, now, enabled(request))))
    except _MISSING as exc:
        logging.getLogger(__name__).warning("audit snapshot unavailable type=%s sqlstate=%s",
                                            type(exc).__name__, getattr(exc,"sqlstate",None))
        raise HTTPException(503, "试点收件依据暂不可用，请稍后重试。") from None
    # Never hold open a DB transaction while observing systemd.
    timers, space = host.observe(hosted, server)
    for job in result["jobs"]:
        job["heartbeat"] = timers.get(job["key"])
    if not receipts:
        result.update(_capacity(size, space))
    return response(result)


def _capacity(size, space):
    if type(size) is not int or size <= 0:
        raise HTTPException(503, "未取得数据库容量。")
    total, free = space
    remaining = free - DATA_RESERVE_MIB * MIB if free is not None else None
    return dict(database_bytes=size, history=_db_limit(size, HISTORY_LIMIT_MIB), archive=_ARCHIVE,
                roster=dict(parents=len(focus.PARENTS), children=len(focus.CHILDREN)),
                disk=dict(total_bytes=total, free_bytes=free, remaining_bytes=remaining,
                          reserve_mib=DATA_RESERVE_MIB, state=_state(remaining, disk=True)))


@router.get("/receipts")
def receipts(request: Request, log_day: date | None = None):
    _inputs(request, {"log_day"})
    if log_day and request.query_params.get("log_day") != log_day.isoformat():
        raise HTTPException(422, "请选择美西业务日。")
    return _snapshot(request, log_day=log_day, receipts=True)


@router.get("/capacity")
def capacity(request: Request):
    _inputs(request, set())
    return _snapshot(request)


@router.post("/supplement")
async def supplement(request: Request, store_id: str, release_id: int):
    _admin(request)
    if not enabled(request):
        raise HTTPException(409, "补查已暂停。未调用辅助接口，也不会自动重试。",
                            headers={"Cache-Control": "no-store"})
    return await once.trigger(request, store_id, release_id)
