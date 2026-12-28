"""Release-bound Lingxing traffic and conversion rates, for exactly one child.

Keep provider fields separate from the immutable historical projection. No
writes or live provider calls belong on this path. Parent reports use a
different source grain and must never be synthesized by adding child traffic.
"""
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext

from fastapi import APIRouter, HTTPException, Request
from psycopg import Error as DatabaseError

import v6_focus as focus
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, STORE
from v6_group_sources import _verified
from v6_lingxing_pg import bound
from v6_metrics import PT, InvalidEvidence
from v6_release import days, require
from v6_store import connect
from v6_traffic_fields import notices

router = APIRouter()
_COUNTS = ("sessions", "sessions_mobile", "sessions_total",
           "page_views", "page_views_mobile", "page_views_total",
           "order_items", "volume", "ad_order_quantity", "clicks")
_RATES = {"cvr": ("order_items", "sessions_total"), "volume_cvr": ("volume", "sessions_total"),
          "ad_cvr": ("ad_order_quantity", "clicks")}
_KEYS = frozenset(_COUNTS) | _RATES.keys()


def _check(ok):
    require(ok, "invalid_traffic_evidence")


def _number(value, *, count=False):
    if value is None:
        return None
    _check(type(value) in (int, Decimal))
    n = Decimal(value)
    _check(n.is_finite() and n >= 0 and n.adjusted() < 30 and n.as_tuple().exponent >= -30)
    if count:
        _check(n == n.to_integral_value() and n < 2**63)
        return str(int(n))
    # Single-day rates are delivered by the provider in fractional units.
    # Do not recompute a missing rate or change the upstream rounding rule.
    return format(n*100, "f")


def _daily(values):
    _check(isinstance(values,dict) and set(values)==_KEYS)
    result={k:_number(values[k],count=True) for k in _COUNTS}
    for k in ("sessions","page_views"):
        a,b,total=(values[name] for name in (k,k+"_mobile",k+"_total"))
        if None not in (a,b,total):
            _check(a+b==total)
    result.update({k:_number(values[k]) for k in _RATES})
    return result


def _summary(rows):
    if len(rows)==1:
        return dict(rows[0]["values"])
    result={}
    for k in _COUNTS:
        inputs=[r["values"][k] for r in rows]
        result[k]=None if None in inputs else str(sum(map(int,inputs)))
    for k,(numerator,denominator) in _RATES.items():
        x,y=result[numerator],result[denominator]
        result[k]=None
        if x is not None and y is not None and int(y)>0:
            percent=(Decimal(x)*100/Decimal(y)).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)
            result[k]=format(percent,"f")
    return result


def presentation(ctx,child,start,end,records):
    calendar=days(start,end)
    _check(1<=len(calendar)<=366 and isinstance(records,list) and len(records)==len(calendar))
    rows=[]
    with localcontext() as precision:
        precision.prec=100
        for day,r in zip(calendar,records,strict=True):
            _check(r["day"]==day and day in ctx["batches"] and r["source"] in ("openapi","mcp"))
            at=r["received_at"]
            _check(isinstance(at,datetime) and at.utcoffset() is not None and
                   at.astimezone(timezone.utc)<=ctx["published"].astimezone(timezone.utc))
            received=at.astimezone(PT).date()
            _check(received==day if day==ctx["last"] else received>day)
            values=_daily(r["values"])
            warnings=notices(values,r["values"]["sessions_total"],r["values"]["clicks"])
            rows.append(dict(day=day,source=r["source"],received_at=at,values=values,
                             **({"warnings":warnings} if warnings else {})))
        summary=_summary(rows)
    return dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage="preview",release_kind="focus",
                published_at=ctx["published"],timezone=PT.key,child_asin=child,start_date=start,end_date=end,
                days=rows,summary=summary,basis="source" if len(rows)==1 else "ratio_of_sums")


@router.get("/api/v2/sync/product-traffic")
def traffic(request:Request,store_id:str,release_id:int,child_asin:str,start_date:date,end_date:date):
    params=request.query_params
    expected=dict(store_id=store_id,release_id=str(release_id),child_asin=child_asin,
                  start_date=str(start_date),end_date=str(end_date))
    if dict(params)!=expected or len(params.multi_items())!=len(expected) or not 0<=(end_date-start_date).days<366:
        raise HTTPException(422,"请核对版本、商品及美西业务日。")
    if (not focus.independent() or store_id.lower()!=STORE or child_asin not in focus.CHILDREN
            or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE):
        raise HTTPException(403,"仅允许查看本店试点子体的流量。")
    from v6_product_traffic_source import read
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx=current(db,store_id,release_id=release_id)
            _verified(ctx)
            _check(db.info.dbname==DATABASE and ctx["store_id"].lower()==STORE and ctx["release_id"]==release_id
                   and bound(db)[:2]==(ctx["store_id"],ctx["sid"]) and ctx["scope_id"]==focus.data_scope(ctx["sid"])
                   and ctx["last"]==ctx["published"].astimezone(PT).date())
            if not ctx["first"]<=start_date<=end_date<=ctx["last"]:
                raise HTTPException(409,"该范围不在当前商品版本内。")
            rows=read(db,ctx,start_date,end_date,child_asin)
            return response(presentation(ctx,child_asin,start_date,end_date,rows))
    except InvalidEvidence as exc:
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,"无法核实店铺授权。") from None
        if str(exc)=="focus_release_unavailable":
            raise HTTPException(409,"此版本已不可用，请查看最新版本。") from None
    except (DatabaseError,KeyError,ValueError,TypeError,IndexError,ArithmeticError,AttributeError):
        pass
    raise HTTPException(503,"该款商品的流量原件未能完整核实。")
