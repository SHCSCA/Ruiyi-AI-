"""Administrator-only source comparisons. Everything here is read-only, including XLSX."""
from contextlib import contextmanager
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from psycopg import Error as DatabaseError
from starlette.concurrency import run_in_threadpool

import v6_focus as focus
from v6_ad_routes import repeated_selection
from v6_context import current
from v6_data_routes import response
from v6_group_archive import _scope
from v6_group_sources import _verified
from v6_lingxing_read import AD_PRODUCT, CAMPAIGN, GROUP
from v6_metrics import InvalidEvidence
from v6_store import connect
import w3_evidence_excel as excel
import w3_evidence_reports as comparisons
from w3_ad_clock import advertising


def _guard(request: Request):
    # Also guard against an accidental mount without the application gate.
    principal = getattr(request.state, "principal", None)
    access = getattr(request.state, "access", None)
    if (getattr(principal, "role", None) != "admin" or access is None
            or not access.allows("audit:read", admin=True)):
        raise HTTPException(403, "缺少 audit:read 权限，仅管理员可核对原件。")
    params = request.query_params
    allowed = {p.alias for p in request.scope["route"].dependant.query_params}
    if len(params.multi_items()) != len(params) or set(params) - allowed:
        raise HTTPException(422, "请核对查询条件，勿使用重复参数。")


router = APIRouter(prefix="/api/v2/admin/audit", dependencies=[Depends(_guard)])
Release = Annotated[int, Query(ge=focus.MIN_RELEASE, le=focus.MAX_RELEASE)]
Parent = Annotated[str, Query(pattern=r"^[A-Z0-9]{10}$")]
Identifier = Annotated[str, Query(pattern=r"^[1-9][0-9]{0,30}$")]
Page = Annotated[int, Query(ge=1, le=100000)]
Pin = Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")]


@contextmanager
def _snapshot(release_id, *, products=False):
    if not focus.independent():
        raise HTTPException(403, "仅支持已授权的试点发布版本。")
    try:
        with connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db.execute("SET LOCAL statement_timeout='25s'")
            ctx = current(db, release_id=release_id)
            if release_id is not None and ctx["release_id"] != release_id:
                raise HTTPException(409, "该发布版本不可用，请重新选择。")
            _verified(ctx)
            scope = _scope(db, ctx)
            if not products:
                previous = release_id is not None and current(db)["release_id"] != release_id
                ctx = advertising(db, ctx, historical=previous)
            with repeated_selection(db, ctx):
                yield db, ctx, scope
    except InvalidEvidence as exc:
        if str(exc) in ("focus_release_unavailable", "release_unavailable"):
            raise HTTPException(409, "该发布版本不可用，请重新选择。") from None
        if str(exc) in ("store_not_authorized", "invalid_group_archive_binding"):
            raise HTTPException(403, "未核实本店试点授权。") from None
        raise HTTPException(503, "原件或归属校验未完成，请稍后重试。") from None
    except (DatabaseError, ValueError, KeyError, AttributeError, TypeError, ArithmeticError, IndexError):
        raise HTTPException(503, "当前无法核实所选原件，请稍后重试。") from None


# Holds describe the availability of a source, not the account's financials.
# Some original files predate the first pilot day. Return metadata only, never
# select an unrelated child or expose any account totals from those files.
_HOLDS = """
WITH cases AS (
    SELECT report_day,feed,reason,max(attempted_at) AS attempted_at
      FROM lx_source.report_recovery_attempt
     WHERE store_id=%(store)s AND sid=%(sid)s AND profile_id=%(profile)s
       AND report_day<=%(last)s AND attempted_at<=%(cutoff)s AND state='held'
       AND ((feed IN ('brand','sp') AND reason='incomplete_recovery_summary')
         OR (feed='brand' AND reason='independent_daily_totals_differ'))
     GROUP BY report_day,feed,reason
), files AS (
    SELECT attrs->>'day' AS day,
           CASE WHEN attrs->>'kind'='held_brand_check_v1' THEN 'brand' ELSE attrs->>'feed' END AS feed,
           CASE WHEN attrs->>'kind'='held_brand_check_v1' THEN 'independent_daily_totals_differ'
                ELSE 'incomplete_recovery_summary' END AS reason,
           object_name,acquired_at,byte_sha256
      FROM lx_source.receipt
     WHERE store_id=%(store)s AND origin='lingxing-mcp' AND acquired_at<=%(cutoff)s
       AND received_at<=%(cutoff)s AND acquired_at<=received_at
       AND ((attrs->>'kind'='held_brand_check_v1' AND object_name IN (%(campaign)s,%(group)s))
         OR (attrs->>'kind'='incomplete_ad_day_gzip_v1' AND
             ((attrs->>'feed'='sp' AND object_name=%(product)s)
               OR (attrs->>'feed'='brand' AND object_name=%(campaign)s))))
)
SELECT c.report_day,c.feed,c.reason,c.attempted_at,f.object_name,f.acquired_at,f.byte_sha256
  FROM cases c LEFT JOIN files f ON f.day=c.report_day::text AND f.feed=c.feed AND f.reason=c.reason
 ORDER BY c.report_day DESC,c.feed,c.reason,f.acquired_at,f.byte_sha256
"""


def holds(db, ctx, scope):
    records = {}
    args = dict(store=scope[0], sid=scope[1], profile=scope[2], last=ctx["last"],
                cutoff=ctx["published"], campaign=CAMPAIGN, group=GROUP, product=AD_PRODUCT)
    for day, feed, reason, attempted, name, at, sha in db.execute(_HOLDS, args):
        key = day, feed, reason
        entry = records.setdefault(key, dict(day=day, feed=feed, attempted_at=attempted,
                                   issue="conflict" if reason == "independent_daily_totals_differ"
                                   else "incomplete", in_release=day in ctx["batches"], files=[]))
        if sha:
            entry["files"].append(dict(source=name, at=at, sha256=sha))
    return list(records.values())


@router.get("/evidence")
def index(release_id: Annotated[int | None, Query(ge=focus.MIN_RELEASE, le=focus.MAX_RELEASE)] = None):
    with _snapshot(release_id) as (db, ctx, scope):
        warnings = None
        try:
            with db.transaction():
                warnings = holds(db, ctx, scope)
        except DatabaseError:
            # Unavailable archive permissions must not block the other tools.
            pass
        return response(dict(release_id=ctx["release_id"], published_at=ctx["published"],
                             first=ctx["first"], last=ctx["last"], closed_through=ctx["closed_through"],
                             parents=sorted(focus.PARENTS), archive=warnings))


@router.get("/evidence/groups")
def groups(request: Request, release_id: Release, day: date, parent_asin: Parent, page: Page = 1):
    with _snapshot(release_id) as (db, ctx, scope):
        data=comparisons.groups(db, ctx, scope, day, parent_asin, page)
        if getattr(request.state.access,"scope_version",0):
            from w8_ads import evidence_names
            evidence_names(request,ctx,scope,day,data["items"])
        return response(data)


@router.get("/evidence/reports")
def reports(release_id: Release, day: date, parent_asin: Parent, campaign_id: Identifier,
            group_id: Identifier, window: int = 7):
    if window not in (1, 7, 14, 30):
        raise HTTPException(422, "请选 1、7、14 或 30 天归因窗。")
    with _snapshot(release_id) as (db, ctx, scope):
        return response(comparisons.reports(db, ctx, scope, day, parent_asin, campaign_id, group_id, window))


@router.get("/evidence/snapshots")
def snapshots(release_id: Release, day: date, parent_asin: Parent,
              campaign_id: Identifier, group_id: Identifier, page: Page = 1,
              page_size: Annotated[int, Query(ge=1, le=8)] = 4, evidence_id: Pin = None):
    with _snapshot(release_id) as (db, ctx, scope):
        return response(comparisons.snapshots(db, ctx, scope, day, parent_asin, campaign_id, group_id,
                                              page, page_size, evidence_id))


def _workbook(data, release_id, page, page_size):
    book = excel.parse(data)
    with _snapshot(release_id, products=True) as (db, ctx, _):
        return response(excel.compare(db, ctx, book, page, page_size))


@router.post("/evidence/excel")
async def workbook(request: Request, release_id: Release, page: Page = 1,
                   page_size: Annotated[int, Query(ge=1, le=100)] = 50):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != excel.CONTENT_TYPE or request.headers.get("content-encoding", "identity") != "identity":
        raise HTTPException(415, "仅接收原始 XLSX 文件。")
    length = request.headers.get("content-length")
    if length and (not length.isascii() or not length.isdigit() or len(length) > 10
                   or int(length) > excel.MAX_BYTES):
        raise HTTPException(413, "原件不得超过 24 MiB。")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > excel.MAX_BYTES:
            raise HTTPException(413, "原件不得超过 24 MiB。")
        data.extend(chunk)
    return await run_in_threadpool(_workbook, bytes(data), release_id, page, page_size)
