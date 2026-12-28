"""The last three Pacific dates of a specific product release, never a live provider call.

The public response contains receipt metadata only. Independent SP accounting
feeds must not grant access to an account roster, unlinked data or amounts.
"""
from datetime import date,datetime,timedelta
from fastapi import APIRouter,HTTPException,Request
from psycopg import Error as DatabaseError

import v6_focus as focus
from v6_ad_routes import PRODUCT,QUERY,PLACEMENT,LOG,VARIANTS,OK,select_batches
from v6_context import current
from v6_data_routes import response
from v6_deployment import STORE,DATABASE
from v6_focus_release import _verify_dates
from v6_lingxing_pg import bound
from v6_metrics import PT,InvalidEvidence
from v6_release import require
from v6_store import connect

router=APIRouter()
DAY=timedelta(days=1)
_FEEDS=(("promotion",PRODUCT),("terms",QUERY),("placements",PLACEMENT),("operations",LOG))
_PATH="/api/v2/sync/receipts"
_TIMEZONE=PT.key


def _aware(value):
    return isinstance(value,datetime) and value.utcoffset() is not None


def _status(ref,key,ctx):
    day,ep,variant=key
    def missing(state):
        return dict(part=variant or "report",status=state,received_at=None)
    if ref is None or (ref.day,ref.endpoint,ref.variant)!=key:
        return missing("unverified")
    if ref.state=="missing":
        return missing("unverified" if ref.reason or ref.batch_id else "missing")
    if (ref.source!="response" or not ref.batch_id or not ref.scope_id or not _aware(ref.received_at)
            or not _aware(ref.first_received_at)
            or not ref.first_received_at<=ref.received_at<=ctx["published"]
            or type(ref.rows) is not int or ref.rows<0):
        return missing("unverified")
    previous=day<ctx["last"]
    seen=ref.first_received_at.astimezone(PT).date()
    if ref.state=="intraday_only" and previous and seen==day and ref.reason=="post_close_recapture_required":
        return missing("needs_close")
    if (ref.state not in OK or (ref.rows==0)!=(ref.state=="empty")
            or (previous and (seen<=day or ref.reason is not None))
            or (not previous and (seen!=day or ref.reason!="intraday_as_of_release"))):
        return missing("unverified")
    return dict(part=variant or "report",status=ref.state,received_at=ref.received_at)


def read(db,ctx):
    shop,sid,profile=bound(db)
    last=ctx["last"]
    first=last-2*DAY
    require(focus.independent() and ctx.get("stage")=="preview" and ctx.get("release_kind")=="focus"
            and (shop,sid)==(ctx["store_id"],ctx["sid"]) and shop.lower()==STORE
            and ctx["scope_id"]==focus.data_scope(sid) and type(last) is date
            and ctx["first"]<=first and ctx["closed_through"]==last-DAY and ctx["intraday"] is True
            and ctx["published"].astimezone(PT).date()==last,"invalid_receipt_scope")
    clock=db.execute("SELECT clock_timestamp()").fetchone()[0]
    require(_aware(clock) and clock>=ctx["published"],"invalid_receipt_clock")
    facts=_verify_dates(db,ctx,first,last)
    # A missing advertising table or coverage conflict is not a missing
    # product. Keep that independently verified scope available.
    try:
        with db.transaction():
            db.execute("SET LOCAL statement_timeout='9s'")
            selected=select_batches(db,ctx,first,last,profile,[ep for name,ep in _FEEDS])
    except (InvalidEvidence,DatabaseError,KeyError,ValueError,TypeError):
        selected={}
    days=[]
    for r in reversed(facts):
        day,at,provider,count=r[0],r[2],r[4],r[14]
        require(day==last-len(days)*DAY and count==len(focus.CHILDREN) and
                _aware(at) and at<=ctx["published"],"invalid_product_receipt")
        feeds={name:[_status(selected.get((day,ep,v)),(day,ep,v),ctx)
                     for v in VARIANTS[ep]] for name,ep in _FEEDS}
        days.append(dict(day=day,product=dict(rows=count,received_at=at,
                source={"lingxing_openapi":"openapi","lingxing_mcp":"mcp",
                        "response":"openapi","extracted":"archive"}.get(provider,"unknown")),
                intraday=day==last,feeds=feeds))
    require(len(days)==3 and days[0]["product"]["received_at"]==ctx["product_received_at"],
            "incomplete_product_receipts")
    from v6_sp_log_rejection import attach,describe
    parts={(item["day"],part["part"]):part for item in days for part in item["feeds"]["operations"]}
    attach(db,ctx,profile,parts,include_recovery=True)
    describe(parts)
    return dict(store_id=shop,release_id=ctx["release_id"],timezone=_TIMEZONE,stage=ctx["stage"],
                release_kind="focus",published_at=ctx["published"],server_time=clock,days=days,
                child_count=len(focus.CHILDREN),parent_count=len(focus.PARENTS))


@router.get(_PATH)
def receipt_calendar(request:Request,store_id:str,release_id:int):
    params=request.query_params
    if (len(params.multi_items())!=2 or set(params)!={"store_id","release_id"}
            or params["release_id"]!=str(release_id)):
        raise HTTPException(422,"请核对版本和店铺。")
    if (not focus.independent() or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE
            or store_id.lower()!=STORE):
        raise HTTPException(403,"仅可查看已授权的试点版本。")
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            require(db.info.dbname==DATABASE,"invalid_receipt_database")
            ctx=current(db,store_id,release_id=release_id)
            require(ctx["release_id"]==release_id,"focus_release_unavailable")
            return response(read(db,ctx))
    except InvalidEvidence as exc:
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,"无法核对本店授权。") from None
        if str(exc)=="focus_release_unavailable":
            raise HTTPException(409,"此版本已不可用，请查看最新版本。") from None
    except DatabaseError:
        pass
    raise HTTPException(503,"本版收件依据未能核实，请稍后重试。")
