"""Record an operator's review of the published daily report, brief and negative handoff."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

import search_terms as terms
from asin_matrix_routes import matrix_response, require_same_origin
from assemble_reconciliation import PACIFIC
from core import StorageError
from daily_export import daily_csv
from daily_morning_brief import compose_brief
from daily_snapshot import scoped_report
from negative_handoff import prepare
from operating_report_store import PublishedMatrix
from pilot_auth import INSPECTION_PATH
from search_terms_routes import classify_rows, db_path
from warehouse import DSN_ENV, WarehouseUnavailable, connect

REQUIRED_WORKDAYS = 3
router = APIRouter()


class InspectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    store_id: str = Field(min_length=1,max_length=64)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


def workdays(end):
    dates = []
    while len(dates) < REQUIRED_WORKDAYS:
        if end.weekday() < 5:
            dates.append(end)
        end -= timedelta(days=1)
    return dates


def progress(records, today):
    complete = None
    for day in sorted(day for day in records if day <= today):
        if day.weekday() >= 5:
            continue
        days = workdays(day)
        if all(date in records for date in days):
            complete = list(map(str,reversed(days)))
            break
    return {"required_workdays":REQUIRED_WORKDAYS, "qualified_dates":complete,
            "recent":[records.get(day,{"inspection_date":str(day)}) for day in workdays(today)]}


def history(db, store):
    records = db.execute("""SELECT inspection_date, report_date, operator_id, completed_at, evidence
        FROM public.sys_pilot_inspection WHERE store_id=%s""", (store,)).fetchall()
    return {day:{"inspection_date":str(day), "report_date":str(report), "operator_id":operator,
                 "completed_at":stamp.astimezone(PACIFIC).isoformat(), **evidence}
            for day,report,operator,stamp,evidence in records}


def capture_evidence(matrix, report, scoped, context, day):
    if day > report.available_end_date or (daily := daily_csv(report,day,scoped,context)) is None:
        return "awaiting_daily_evidence", None
    brief = compose_brief(matrix,scoped,context,day,report,"ready")
    if not brief["brief_text"]:
        return "awaiting_daily_evidence", None
    date = str(day)
    store = terms.store(context["store_id"])
    rows, _, receipts = terms.review_window(db_path(),store,date,date,"ALL",verified_sid=matrix.lingxing_sid)
    if date not in receipts:
        return "awaiting_search_terms", None
    result = prepare(classify_rows(store,rows),store_id=store,start=date,end=date,category="ALL",
                     match_type="ALL",rule_cat="ALL",search="")
    csv_digest = sha256()
    if result.items:
        for chunk in result.csv():
            csv_digest.update(chunk)
    return "ready", {
        "publication_sha256":matrix.publication_sha256, "daily_sha256":sha256(daily).hexdigest(),
        "brief_sha256":sha256(brief["brief_text"].encode("utf-8")).hexdigest(), "brief_status":brief["status"],
        "negative_revision":result.revision, "negative_ready":len(result.items), "negative_withheld":len(result.withheld),
        "negative_csv_sha256":csv_digest.hexdigest() if result.items else None,
    }


def inspection_state(store_id, today, can_record):
    status, matrix, scoped, context, report = scoped_report(store_id,"ALL","ALL")
    state = {**progress({},today), "inspection_date":str(today), "can_record":False}
    if matrix is None or report is None:
        return {"status":status,**state}
    if not isinstance(matrix, PublishedMatrix):
        return {"status":"awaiting_publication",**state}
    store = terms.store(matrix.store_id)
    import psycopg

    try:
        with connect(os.environ[DSN_ENV]) as db:
            records = history(db,store)
    except psycopg.Error as exc:
        raise WarehouseUnavailable("巡检记录暂不可读") from exc
    state.update(progress(records,today),store_id=store)
    if today in records:
        return {"status":"recorded",**state,"record":records[today]}
    day = today-timedelta(days=1)
    status, evidence = capture_evidence(matrix,report,scoped,context,day)
    if evidence is None:
        return {"status":status,**state,"report_date":str(day)}
    encoded = json.dumps([store,str(today),evidence],sort_keys=True,separators=(",",":"))
    revision = sha256(encoded.encode("utf-8")).hexdigest()
    return {**state,"status":"ready","can_record":can_record,"report_date":str(day),
            "revision":revision,"evidence":evidence}


def can_confirm(request):
    user = getattr(request.state,"principal",None)
    return user is not None and user.role in ("operator","admin")


@router.get(INSPECTION_PATH)
def inspection_status(request: Request, store_id: str | None = None):
    try:
        return matrix_response(**inspection_state(store_id,datetime.now(PACIFIC).date(),can_confirm(request)))
    except (WarehouseUnavailable, StorageError):
        return matrix_response("data_unavailable",status_code=503)


@router.post(INSPECTION_PATH)
def record_inspection(values: InspectionInput, request: Request):
    require_same_origin(request)
    if not can_confirm(request):
        return matrix_response("operator_required",status_code=403)
    today = datetime.now(PACIFIC).date()
    try:
        state = inspection_state(values.store_id,today,True)
        if state["status"] == "recorded":
            return matrix_response(**state)
        if state["status"] != "ready":
            return matrix_response(status_code=409,**state)
        if state["revision"] != values.revision:
            return matrix_response("evidence_changed",status_code=409)
        return save_inspection(state,today,request.state.principal.username)
    except (WarehouseUnavailable, StorageError):
        return matrix_response("data_unavailable",status_code=503)


def save_inspection(state, today, username):
    import psycopg

    store, evidence = state["store_id"],state["evidence"]
    try:
        with connect(os.environ[DSN_ENV]) as db, db.transaction():
            db.execute("""INSERT INTO public.sys_pilot_inspection
                (store_id,inspection_date,report_date,publication_sha256,operator_id,evidence)
                VALUES(%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT (store_id,inspection_date) DO NOTHING""",
                       (store,today,today-timedelta(days=1),evidence["publication_sha256"],username,json.dumps(evidence)))
            records = history(db,store)
    except psycopg.Error as exc:
        raise WarehouseUnavailable("巡检记录暂不可写") from exc
    return matrix_response("recorded",**progress(records,today),store_id=store,
                           inspection_date=str(today),can_record=False,record=records[today])
