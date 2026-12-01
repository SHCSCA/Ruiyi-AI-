"""Expose manual backfill state and accept authenticated operator requests."""
import hmac
from datetime import timedelta
import os
from pathlib import Path
import re
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from asin_matrix_routes import matrix_response, require_same_origin
from daily_snapshot import previous_business_day
from lingxing_backfill_queue import BackfillConflict, DB_ENV, MAX_DAYS, OPERATOR_ENV, state, submit
from pilot_auth import configured as auth_enabled
from reconcile_30d import parse_day

Day = Annotated[str, Field(min_length=10, max_length=10)]
RequestID = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
OPERATOR_KEY = re.compile(rb"[a-f0-9]{64}\Z")
router = APIRouter()


class BackfillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_date: Day
    end_date: Day
    request_id: RequestID
    retry_job_id: RequestID | None = None


def operator_key():
    name = os.environ.get(OPERATOR_ENV)
    if not name:
        return None
    try:
        with Path(name).open("rb") as stream:
            raw = stream.read(67).strip()
    except OSError:
        return None
    return raw if OPERATOR_KEY.fullmatch(raw) else None


def backfill_status():
    path = os.environ.get(DB_ENV)
    configured = bool(path and (auth_enabled() or operator_key()))
    base = {"operator_configured": configured, "max_days": MAX_DAYS, "latest_closed_date": str(previous_business_day())}
    if not path:
        return {**base, "worker": {"status": "not_configured", "observed_at": None}, "jobs": []}
    try:
        return {**base, **state(Path(path))}
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return {**base, "worker": {"status": "storage_unavailable", "observed_at": None}, "jobs": []}


@router.get("/api/v1/sync/backfill")
def backfill_queue(request: Request):
    status = backfill_status()
    account = getattr(request.state, "principal", None)
    if account is not None:
        status.update(authentication="session", can_enqueue=(account.role == "admin" and status["operator_configured"]))
    return matrix_response("ok", **status)


@router.post("/api/v1/sync/backfill")
def enqueue(values: BackfillRequest, request: Request):
    require_same_origin(request)
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        return matrix_response("invalid_content_type", status_code=415)
    path = os.environ.get(DB_ENV)
    if not path:
        return matrix_response("pending_configuration", status_code=503)
    account = getattr(request.state, "principal", None)
    if account is not None and account.role != "admin":
        return matrix_response("operator_required", status_code=403)
    if account is None:
        expected = operator_key()
        if expected is None:
            return matrix_response("pending_configuration", status_code=503)
        supplied = request.headers.get("x-ruiyi-backfill-key", "").encode("utf-8")
        if not OPERATOR_KEY.fullmatch(supplied) or not hmac.compare_digest(supplied, expected):
            return matrix_response("operator_required", status_code=403)
    first, last = parse_day(values.start_date, "回刷开始日期"), parse_day(values.end_date, "回刷结束日期")
    latest = previous_business_day()
    if not 1 <= (last - first).days + 1 <= MAX_DAYS or last > latest:
        raise ValueError("仅支持 1 至 14 个连续的已结束美西业务日")
    try:
        job, flag = submit(Path(path), first, last, values.request_id, values.retry_job_id, as_of=latest + timedelta(days=1))
    except BackfillConflict as exc:
        return matrix_response("conflict", status_code=409, detail=str(exc))
    except (OSError, sqlite3.Error):
        return matrix_response("storage_unavailable", status_code=503)
    if job is None:
        return matrix_response(flag, status_code=503)
    return matrix_response("accepted", status_code=200 if flag else 202, job=job, reused_request=flag)
