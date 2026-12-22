"""Compare one published store-day with independent ad receipts, without allocating either source."""
from __future__ import annotations

from datetime import date, datetime
from fastapi import APIRouter, HTTPException, Query, Request

import v6_brand_routes as brand
import v6_mcp_product_routes as sp
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds, decimal
from v6_release import product_scope, require
from v6_store import canonical, connect, digest, product_payload_matches


router = APIRouter(prefix="/api/v2/ads")
_COSTS = {"SP":"ads_sp_cost", "SB":"shared_ads_sb_cost", "SBV":"shared_ads_sbv_cost", "SD":"ads_sd_cost"}
_FIELDS = tuple(_COSTS.values())
_VALUES = ", ".join(f"{k} numeric" for k in _FIELDS)
_SAME = " AND ".join(f"d.{k} IS NOT DISTINCT FROM v.{k}" for k in _FIELDS)
_ZERO = " AND ".join(f"v.{k}=0" for k in _FIELDS)
_SUMS = ", ".join(f"CASE WHEN count(d.{k})=count(d.child_asin) THEN sum(d.{k}) END" for k in _FIELDS)

# Use the exact daily batch from current()'s checked manifest. Pair by original
# ordinal, never by SKU. A provider '-' placeholder has no corresponding fact.
_PRODUCT = f"""
    WITH published AS MATERIALIZED (
        SELECT b.batch_id,b.received_at,b.verified_at,b.scope,b.received_rows
        FROM v6.sys_release_day r JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
        WHERE r.store_id=%(store)s AND r.scope_id=%(scope)s AND r.batch_id=%(batch)s
          AND r.release_id=%(release)s AND r.report_date=%(day)s
          AND b.first_day=r.report_date AND b.last_day=r.report_date AND b.sid=%(sid)s
          AND b.endpoint=%(endpoint)s AND b.currency='USD' AND b.state='checked'
          AND b.expected_rows=b.received_rows AND b.received_rows>0 AND b.issues->'blocking'='[]'::jsonb
    ), facts AS (
        SELECT * FROM v6.dwd_product_performance_daily
        WHERE report_date=%(day)s AND batch_id=%(batch)s
    ), originals AS (
        SELECT page_no,row_no,raw_payload FROM v6.ods_record WHERE batch_id=%(batch)s
    )
    SELECT b.batch_id,b.received_at,b.verified_at,b.scope,b.received_rows,t.*
    FROM published b CROSS JOIN LATERAL (
        SELECT count(*),count(d.child_asin),count(DISTINCT d.child_asin),
               bool_and((jsonb_array_length(v.asins)=1 AND v.asins#>>'{{0,sid}}'=%(sid)s::text
                 AND jsonb_array_length(v.sids)=1 AND v.sids->>0=%(sid)s::text AND v.currency_code='USD'
                 AND CASE WHEN v.asins#>>'{{0,asin}}'='-' THEN d.child_asin IS NULL AND {_ZERO}
                     ELSE d.child_asin=v.asins#>>'{{0,asin}}' AND d.child_asin ~ '^[A-Z0-9]{{10}}$'
                       AND d.store_id=%(store)s AND d.scope_id=%(scope)s AND d.sid=%(sid)s
                       AND d.source_scope='asin' AND d.currency_code='USD' AND d.captured_at=b.received_at
                       AND {product_payload_matches()} AND {_SAME} END) IS TRUE), {_SUMS}
        FROM originals o FULL JOIN facts d USING(page_no,row_no)
        LEFT JOIN LATERAL jsonb_to_record(o.raw_payload) v(asins jsonb,sids jsonb,currency_code text,{_VALUES}) ON true
    ) t
"""


def _products(db,ctx,day):
    key=ctx["batches"][day]
    row=db.execute(_PRODUCT,dict(store=ctx["store_id"],scope=ctx["scope_id"],sid=ctx["sid"],
                    batch=key,release=ctx["release_id"],day=day,endpoint=PERFORMANCE)).fetchone()
    require(row is not None,"missing_store_day")
    bid,at,verified,scope,total,n,children,unique,valid,*values=row
    require(bid==key and digest(canonical(scope))==ctx["scope_id"]==product_scope(ctx["sid"])
            and isinstance(at,datetime) and at.utcoffset() is not None
            and bounds(day)[0]<=at<=verified<=ctx["published"] and valid is True
            and total==n and children==unique>0 and n-children in (0,1),"invalid_store_day")
    return at,{k:decimal(value,k,optional=True) for k,value in zip(_FIELDS,values,strict=True)}


def _state(entry):
    if not entry:
        return "missing"
    if entry.get("pending"):
        return "pending"
    if entry.get("partial"):
        return "partial"
    return None if entry["row_count"] else "empty"


def _channel(name,product,entry,status,report=None):
    cost=product[_COSTS[name]]
    difference=None
    if status is None:
        if cost is None or report is None:
            status="unavailable"
        else:
            difference=brand._sum([cost,report.copy_negate()])
            status="matched" if difference==0 else "different"
    return dict(channel=name,product_cost=cost,report_cost=report,difference=difference,status=status,
                report_received_at=entry["last_seen"] if entry else None)


def _sponsored_products(db,ctx,profile,day,product):
    selected=sp._selected(db,ctx,profile,day,day)
    sp._inventory(selected,[day])
    entry=selected.get(day)
    status=_state(entry)
    amount=None
    if status in ("pending","partial"):
        # Validate the entire roster, including ads with no assigned ASIN.
        sp._provisional_rows(selected,profile,{}, {})
        if status=="partial":
            amount=brand._sum([decimal(r[-7],"spends") for r in entry["rows"]])
    elif status is None:
        # This is an account total. Do not drop ads missing a product link.
        n,unique,known,amount=db.execute("""
            SELECT count(*),count(DISTINCT ad_id),count(spends),sum(spends)
            FROM lx_source.product_day_item
            WHERE store_id=%s AND capture_id=%s AND ad_type='SP'
            """,(ctx["store_id"],entry["capture_id"])).fetchone()
        require(n==unique==entry["row_count"],"invalid_sp_cost_roster")
        amount=decimal(amount,"spends",optional=True) if known==n else None
    return _channel("SP",product,entry,status,amount)


def _brands(db,ctx,profile,day,product):
    selected=brand._selected(db,ctx,profile,day,day)
    rows=brand._campaign_days(db,ctx["store_id"],profile,selected,[day]).get(day)
    entry=selected.get(day)
    status=_state(entry)
    if status:
        return [_channel(k,product,entry,status) for k in ("SB","SBV")]
    check=brand._store_day({key:product.get(key) for key in brand._FIELDS},rows)
    result=[]
    for name in ("SB","SBV"):
        key=_COSTS[name]
        if key in check["blocked_fields"]:
            result.append(_channel(name,product,entry,"unsplit"))
        elif not any(row["kind"]==name for row in rows.values()):
            result.append(_channel(name,product,entry,"empty"))
        else:
            result.append(_channel(name,product,entry,None,check["campaign"][key]))
    return result


@router.get("/store-cost-check")
def store_cost_check(request: Request, store_id: str, day: date, release_id: int=Query(gt=0,lt=2**63)):
    params=request.query_params
    if (set(params)!={"store_id","release_id","day"} or len(params.multi_items())!=3
            or params["day"]!=str(day) or params["release_id"]!=str(release_id)):
        raise HTTPException(422,"请指定单一店铺、经营版本和美西业务日。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权访问这家店铺。")
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if db.info.dbname!=DATABASE:
            raise HTTPException(503,"广告费用对照尚未就绪。")
        ctx=current(db,store_id,release_id=release_id)
        if not ctx["first"]<=day<=ctx["last"]:
            raise HTTPException(422,"日期超出当前商品版本范围。")
        try:
            shop,sid,profile=bound(db)
            require((shop,sid)==(ctx["store_id"],ctx["sid"]) and shop.lower()==STORE
                    and ctx["stage"]=="preview" and ctx["release_id"]==release_id,"store_not_authorized")
            at,product=_products(db,ctx,day)
            channels=[_sponsored_products(db,ctx,profile,day,product),
                      *_brands(db,ctx,profile,day,product),_channel("SD",product,None,"unavailable")]
            return response(dict(store_id=shop,release_id=release_id,stage=ctx["stage"],day=day,
                            timezone=PT.key,currency="USD",scope="store",product_received_at=at,channels=channels))
        except (InvalidEvidence,ValueError,TypeError,KeyError,IndexError,ArithmeticError) as exc:
            if isinstance(exc,InvalidEvidence) and str(exc)=="store_not_authorized":
                raise HTTPException(403,"广告范围不匹配。") from None
            raise HTTPException(503,"广告费用未通过核验，已停止展示。") from None
