"""Keep automatic proof lookup and the W1 two-phase queue behind the same guard."""
from datetime import date
from fastapi import APIRouter, HTTPException, Request
import v6_focus as focus
import v6_focus_calendar as calendar
import v6_manual_review_routes as manual
from v6_context import current
from v6_data_routes import response
from v6_metrics import PT
from v6_store import connect
from w3_policy import AUDIT

router = APIRouter(prefix=AUDIT.rstrip("/"))


def review_data(db, run_day=None, report_date=None, release_id=None):
    latest = current(db)
    ctx = latest if release_id in (None,latest["release_id"]) else current(db,release_id=release_id)
    if ctx["release_kind"]!="focus" or ctx["stage"]!="preview":
        raise HTTPException(403,"仅支持已授权的试点版本。")
    data = (calendar.read_business(db,ctx,report_date) if report_date
            else calendar.read(db,ctx,run_day))
    today = db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT).date()
    data.update(latest_id=latest["release_id"], closed_through=ctx["closed_through"],
                server_today=today, first_business_day=ctx["first"],
                parents=sorted(focus.PARENTS), children=sorted(focus.CHILDREN),
                pairs={p:sorted(focus.members(p)) for p in sorted(focus.PARENTS)})
    return data


@router.get("/reviews")
def reviews(request:Request,run_day:date|None=None,report_date:date|None=None,release_id:int|None=None):
    params = request.query_params
    if (set(params)-{"run_day","report_date","release_id"} or run_day and report_date
            or any(params[k]!=str(v) for k,v in (("run_day",run_day),("report_date",report_date),
                                                  ("release_id",release_id)) if k in params)
            or release_id is not None and not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE):
        raise HTTPException(422,"请核对日期和版本。")
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return response(review_data(db,run_day,report_date,release_id))


router.add_api_route("/product-review",manual.create,methods=["POST"])
router.add_api_route("/product-review/active/{asin}",manual.active,methods=["GET"])
router.add_api_route("/product-review/{job_id}",manual.get,methods=["GET"])
router.add_api_route("/product-review/{job_id}/confirm",manual.confirm,methods=["POST"])
router.add_api_route("/product-review/{job_id}/cancel",manual.cancel,methods=["POST"])
