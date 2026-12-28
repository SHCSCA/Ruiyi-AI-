"""Per-product channel ledger, solely from the same published product facts.

Brand amounts are provider allocations. This endpoint never joins campaign or
account receipts and cannot be used as evidence for ad group ownership.
"""
from collections import defaultdict
from datetime import date,datetime,timedelta

from fastapi import APIRouter,HTTPException,Request

import v6_focus as focus
from v6_channel_math import FIELDS,summarize
from v6_context import current
from v6_data_routes import Category,response
from v6_deployment import STORE
from v6_metrics import InvalidEvidence,PT
from v6_read import Filters,_facts,_release,snapshot
from v6_release import days,require
from v6_store import PRODUCT_FIELDS,connect

router=APIRouter()
_ALLOWED={"store_id","release_id","start_date","end_date","parent_asin","child_asin","category"}


def _check(ok):
    require(ok,"channel_ledger_not_verified")


def _family(parent,child):
    _check(bool(parent or child) and (parent is None or parent in focus.PARENTS)
           and (child is None or child in focus.CHILDREN) and focus.allowed(parent,child))
    if not parent:
        parent=next(p for p in focus.PARENTS if child in focus.members(p))
    return parent,({child} if child else focus.members(parent))


def aggregate(ctx,first,last,parent,child,category,rows):
    """The release owns every date and its denominator, including zero days."""
    _check(ctx.get("release_kind")=="focus" and ctx["stage"]=="preview"
           and ctx["store_id"].lower()==STORE and ctx["scope_id"]==focus.data_scope(ctx["sid"])
           and focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE
           and type(first) is date and type(last) is date and ctx["first"]<=first<=last<=ctx["last"]
           and ctx["closed_through"]==ctx["last"]-timedelta(days=1) and (last-first).days<365)
    family,expected=_family(parent,child)
    daily=defaultdict(dict)
    stamps={}
    for day,owner,asin,batch,at,*values in rows:
        _check(type(day) is date and first<=day<=last and owner==family and asin in expected
               and asin not in daily[day] and batch and batch==ctx["batches"].get(day)
               and len(values)==len(FIELDS) and isinstance(at,datetime) and at.utcoffset() is not None
               and at<=ctx["published"] and stamps.setdefault(day,at)==at)
        observed=at.astimezone(PT).date()
        _check(observed==day if day==ctx["last"] else observed>day)
        daily[day][asin]=dict(zip(FIELDS,values,strict=True))
    dates=days(first,last)
    _check(len(daily)==len(dates) and len({ctx["batches"][d] for d in dates})==len(dates))
    result=[]
    all_rows=[]
    for day in dates:
        _check(daily[day].keys()==expected)
        items=list(daily[day].values())
        all_rows.extend(items)
        result.append(dict(day=day,child_count=len(items),received_at=stamps[day],
                           intraday=day>ctx["closed_through"],**summarize(items)))
    return dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage=ctx["stage"],
                release_kind="focus",published_at=ctx["published"],currency="USD",timezone=PT.key,
                source="lingxing_product_asin",start_date=first,end_date=last,
                parent_asin=parent,child_asin=child,category=category,child_count=len(expected),
                expected_days=len(dates),last_closed=ctx["closed_through"],days=result,
                summary=summarize(all_rows))


def ledger(db,ctx,first,last,parent,child,category):
    release=_release(db,ctx["store_id"],ctx["scope_id"],ctx["release_id"],first,last,ctx["stage"])
    filters=Filters.parse(parent,child,None,False,category=category)
    sql,args=_facts(release,filters,constrain_release=True)
    names=",".join("d."+PRODUCT_FIELDS[k] for k in FIELDS)
    rows=db.execute("SELECT d.report_date,d.parent_asin,d.child_asin,d.batch_id,d.captured_at,"+
                    names+sql+" ORDER BY d.report_date,d.child_asin",tuple(args)).fetchall()
    if not rows:
        raise HTTPException(404,"当前商品和品类下没有可核对的渠道数据。")
    return aggregate(ctx,first,last,parent,child,category,rows)


@router.get("/api/v2/products/coverage")
@router.get("/api/v2/products/channels")
def channels(request:Request,store_id:str,release_id:int,start_date:date,end_date:date,
             parent_asin:str|None=None,child_asin:str|None=None,category:Category="ALL"):
    q=request.query_params
    if (set(q)-_ALLOWED or len(q)!=len(q.multi_items())
            or q.get("start_date")!=str(start_date) or q.get("end_date")!=str(end_date)
            or q.get("release_id")!=str(release_id) or not 0<=(end_date-start_date).days<365
            or parent_asin=="" or child_asin==""):
        raise HTTPException(422,"请核对商品、日期和发布版本。")
    if (not focus.independent() or store_id.lower()!=STORE or not (parent_asin or child_asin)
            or not focus.allowed(parent_asin,child_asin) or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE):
        raise HTTPException(403,"仅开放本期试点商品的渠道明细。")
    with connect() as db,snapshot(db):
        ctx=current(db,store_id,release_id=release_id)
        if (ctx.get("release_kind")!="focus" or ctx["stage"]!="preview"
                or ctx["release_id"]!=release_id or ctx["store_id"]!=store_id):
            raise HTTPException(403,"商品所属范围与版本不一致。")
        if not ctx["first"]<=start_date<=end_date<=ctx["last"]:
            raise HTTPException(422,"日期超出当前商品版本范围。")
        try:
            data=ledger(db,ctx,start_date,end_date,parent_asin,child_asin,category)
            if request.scope["path"].rstrip("/").endswith("/products/coverage"):
                from v6_product_coverage import read
                return response(read(db,ctx,data))
            return response(data)
        except (InvalidEvidence,ArithmeticError,KeyError,TypeError,ValueError):
            raise HTTPException(503,"渠道明细的批次或商品范围未核齐，已停止展示。") from None
