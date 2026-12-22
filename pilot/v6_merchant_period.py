"""Release-bound reference for reconciling a local multi-day merchant export.

The browser reads a sorted system catalogue first. Only its positions can
select detail, so no merchant file, raw ASIN, MSKU, or metric enters a request.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import localcontext
import re

from fastapi import APIRouter, HTTPException, Query, Request

from v6_context import current
from v6_data_routes import public, response
from v6_metrics import (ADDITIVE, COUNT_FIELDS, PERFORMANCE, PT, RATIOS, InvalidEvidence,
                        bounds, decimal, validate_product)
from v6_release import days, product_scope, require
from v6_source_reference import _IDENTITIES, _metrics
from v6_store import CONTRACT, PRODUCT_FIELDS, canonical, connect, digest, scope_of, product_payload_matches

router = APIRouter(prefix="/api/v2/audit")
FIELDS = ("amount", "volume", "order_items", "impressions", "clicks", "spend",
          "ads_sp_cost", "shared_ads_sb_cost", "shared_ads_sbv_cost", "ads_sd_cost",
          "ad_sales_amount", "ads_sp_sales", "shared_ads_sb_sales", "shared_ads_sbv_sales",
          "ads_sd_sales", "ads_sales_volume_quantity", "ad_order_quantity",
          "ad_direct_sales_amount", "nature_order_items", "acos", "tacos", "roas")
MAX_DAYS, MAX_POSITIONS, MAX_ROWS = 366, 100, 10000
_POSITION = re.compile(r"(?:0|[1-9][0-9]{0,8})")
_HASH = re.compile(r"[0-9a-f]{64}")
_REQUIRED = [*ADDITIVE, *RATIOS]

# Small, materialized key sets allow verification of all day/page counts without
# transferring every day's titles, listings and wide raw payloads to the app.
_COVERAGE = """
WITH pinned AS MATERIALIZED (
    SELECT d.report_date AS day,d.batch_id,b.received_at,b.source_updated_at,b.scope,
           b.page_count,b.received_rows
    FROM v6.sys_release_day d JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
    WHERE d.release_id=%(release)s AND d.store_id=%(store)s AND d.scope_id=%(scope)s
      AND d.report_date BETWEEN %(first)s AND %(last)s
      AND b.sid=%(sid)s AND b.endpoint=%(endpoint)s AND b.contract_version=%(contract)s
      AND b.first_day=d.report_date AND b.last_day=d.report_date AND b.currency='USD'
      AND b.source_kind='response' AND b.state='checked' AND b.issues->'blocking'='[]'::jsonb
      AND b.page_count>0 AND b.received_rows>0 AND b.expected_rows=b.received_rows
      AND b.received_at<=b.verified_at AND b.verified_at<=%(published)s
      AND %(published)s<=statement_timestamp()
), checked_page AS MATERIALIZED (
    SELECT b.day,b.batch_id,b.received_at,b.source_updated_at,b.scope,b.page_count,b.received_rows,
           p.page_no,p.request,p.total,p.row_count,p.observed_at,src.n,src.hi,
           c.children,c.valid,c.ordinals,c.lo,c.top,
           CASE WHEN p.row_count=coalesce(cardinality(c.children),0)+1 THEN
               (SELECT z.raw_payload FROM v6.ods_record z
                WHERE z.batch_id=p.batch_id AND z.page_no=p.page_no
                  AND z.row_no=p.row_count*(p.row_count+1)/2-coalesce(c.row_sum,0)) END AS omitted
    FROM pinned b JOIN v6.ods_response p USING(batch_id)
    CROSS JOIN LATERAL (
        SELECT count(*) AS n,max(row_no) AS hi FROM v6.ods_record o
        WHERE o.batch_id=p.batch_id AND o.page_no=p.page_no
    ) src
    CROSS JOIN LATERAL (
        SELECT array_agg(d.child_asin ORDER BY d.row_no) AS children,
               bool_and(d.sid=%(sid)s AND d.captured_at=b.received_at AND d.currency_code='USD'
                    AND d.source_scope='asin' AND d.child_asin<>'-') AS valid,
               count(DISTINCT d.row_no) AS ordinals,min(d.row_no) AS lo,
               max(d.row_no) AS top,sum(d.row_no) AS row_sum
        FROM v6.dwd_product_performance_daily d
        WHERE d.batch_id=b.batch_id AND d.page_no=p.page_no AND d.report_date=b.day
          AND d.store_id=%(store)s AND d.scope_id=%(scope)s
          AND d.report_date BETWEEN %(first)s AND %(last)s
    ) AS c
)
"""
_RAW_SPEC = ",".join(f"{k} jsonb" for k in (*_IDENTITIES, *FIELDS))
_TYPED = ",".join(f"d.{PRODUCT_FIELDS[k]}" for k in FIELDS)
CATALOG_SQL = _COVERAGE + "SELECT p.*,NULL::jsonb FROM checked_page p ORDER BY p.day,p.page_no"

# Aggregate per page instead of sorting all row coordinates for a long period.
# Fence narrow DWD lookups before touching toasted receipts. OFFSET 0 preserves
# the lateral plan even on a sparse directory hundreds of times larger than the
# requested selection. Only selected rows and a possible '-' fetch raw payloads.
DETAIL_SQL = _COVERAGE + f"""
, catalogue AS (
    SELECT child_asin,row_number() OVER (ORDER BY child_asin)-1 AS position
    FROM (SELECT DISTINCT unnest(children) COLLATE "C" AS child_asin FROM checked_page) AS ids
), wanted AS MATERIALIZED (
    SELECT array_agg(child_asin) AS ids FROM catalogue
    WHERE position=ANY(%(positions)s::bigint[])
)
SELECT p.*,s.items FROM checked_page p CROSS JOIN wanted w
CROSS JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object(
        'child',d.child_asin,'ordinal',d.row_no,'parent',d.parent_asin,'skus',d.seller_skus,
        'bound',{product_payload_matches()}
            AND o.raw_payload ?& %(required)s::text[],
        'raw',to_jsonb(v),'values',jsonb_build_array({_TYPED})
    )) AS items
    FROM (
        SELECT d.* FROM v6.dwd_product_performance_daily d
        WHERE d.store_id=%(store)s AND d.scope_id=%(scope)s AND d.batch_id=p.batch_id
          AND d.report_date BETWEEN %(first)s AND %(last)s AND d.report_date=p.day
          AND d.page_no=p.page_no AND d.child_asin=ANY(w.ids)
        OFFSET 0
    ) AS d
    CROSS JOIN LATERAL (
        SELECT o.raw_payload FROM v6.ods_record o
        WHERE o.batch_id=d.batch_id AND o.page_no=d.page_no AND o.row_no=d.row_no OFFSET 0
    ) AS o
    CROSS JOIN LATERAL jsonb_to_record(o.raw_payload) AS v({_RAW_SPEC})
) s
ORDER BY p.day,p.page_no
"""


def _scope(first, last, positions, evidence_id):
    length = (last-first).days+1
    if not 1 <= length <= MAX_DAYS:
        raise HTTPException(422, "美西日期范围须为 1 至 366 天。")
    if (positions is None) != (evidence_id is None):
        raise HTTPException(422, "明细必须同时指定目录位置和核对依据。")
    limit = min(MAX_POSITIONS, MAX_ROWS // length)
    if positions is not None and (
            not _HASH.fullmatch(evidence_id) or not 1 <= len(positions) <= limit
            or any(type(x) is not int or x<0 for x in positions) or len(set(positions))!=len(positions)):
        raise HTTPException(422, f"目录位置必须唯一，本期最多选择 {limit} 个。")
    return limit


def _identity(raw, sid):
    require(isinstance(raw,dict), "invalid_source_row")
    try:
        identity = validate_product(raw,sid,"USD")
    except (TypeError,AttributeError,KeyError) as exc:
        raise InvalidEvidence("invalid_source_identity") from exc
    values = {k:decimal(raw.get(k),k,optional=k not in ADDITIVE) for k in FIELDS}
    return identity,values


def _sku_evidence(raw):
    # Preserve each original seller SKU link. A deletion flag alone cannot
    # explain which links an historical file included. Never sum SKU volumes.
    result=[]
    for entry in raw.get("price_list") or []:
        sku=entry.get("seller_sku")
        if not sku:
            continue
        flag=entry.get("is_delete")
        deleted = True if flag in (1,"1",True,"true","True") else (
            False if flag in (0,"0",False,"false","False") else None)
        volume=entry.get("volume")
        if volume in ("",None):
            quantity=None
        else:
            quantity=str(int(decimal(volume,"volume")))
        result.append(dict(sku=sku,deleted=deleted,volume=quantity))
    return result


def _item(record,sid,day,page):
    raw=record["raw"]
    identity,values=_identity(raw,sid)
    require(record["bound"] is True and record["child"]==identity.child
            and record["parent"]==identity.parent and identity.child!="-"
            and isinstance(record["skus"],list) and tuple(sorted(record["skus"]))==identity.skus
            and record["values"]==list(values.values()), "source_projection_mismatch")
    amounts=_metrics(values)
    amounts["values"]={k: None if v is None else str(int(v)) if k in COUNT_FIELDS else format(v,"f")
                       for k,v in values.items()}
    return dict(day=str(day),child_asin=identity.child,parent_asin=identity.parent,
                seller_skus=list(identity.skus),sku_evidence=_sku_evidence(raw),
                source_page=page,source_row=record["ordinal"],**amounts)


def _catalog(ctx,dates,rows):
    counts=defaultdict(list)
    all_asins=set()
    headers=[]
    for row in rows:
        counts[row[0]].append(row)
    if set(counts)!=set(dates):
        raise HTTPException(409,"区间有日期缺少完整原包，请调整到已核验的闭日。")
    for day in dates:
        data=counts[day]
        _,bid,received,updated,scope,n_pages,total=data[0][:7]
        require(bid==ctx["batches"][day] and digest(canonical(scope))==ctx["scope_id"]
                and received<=ctx["published"] and len(data)==n_pages, "invalid_source_batch")
        cut=bounds(day)[1]
        offset=omitted_count=0
        unique=set()
        seen_times=[]
        for i,row in enumerate(data,1):
            p,request,declared,n,at,physical,hi,children,ok,ordinals,lo,top,omitted=row[7:20]
            require(row[:7]==data[0][:7] and p==i and n==physical==hi and n>0 and declared==total
                    and cut<=at<=received and isinstance(request,dict)
                    and scope_of(PERFORMANCE,request)==scope
                    and request.get("start_date")==request.get("end_date")==str(day)
                    and type(request.get("offset",0)) is int and request.get("offset",0)==offset,
                    "invalid_source_page")
            labels=children or []
            require(not labels or (ok is True and ordinals==len(labels) and 1<=lo<=top<=n),
                    "invalid_source_ordinal")
            if len(labels)!=n:
                ident,values=_identity(omitted,ctx["sid"])
                require(omitted_count==0 and len(labels)+1==n and ident.child=="-"
                        and all(v in (None,0) for k,v in values.items() if k not in RATIOS),
                        "invalid_source_placeholder")
                omitted_count+=1
            require(all(isinstance(x,str) and x.strip() and x!="-" for x in labels),
                    "invalid_source_child")
            unique.update(labels)
            offset+=n
            seen_times.append(at)
        require(unique and max(seen_times)==received and offset==total==len(unique)+omitted_count,
                "incomplete_source_records")
        all_asins.update(unique)
        headers.append(dict(day=day,received_at=received,source_updated_at=updated,
                            children=len(unique),raw_rows=total,placeholder_rows=omitted_count,page_count=n_pages))
    return headers,sorted(all_asins)


def period(db,ctx,start_date,end_date,positions=None,evidence_id=None):
    limit=_scope(start_date,end_date,positions,evidence_id)
    through=ctx["closed_through"]
    dates=days(start_date,end_date)
    if (through is None or not ctx["first"]<=start_date<=end_date<=through
            or through!=ctx["last"]-timedelta(days=int(ctx["intraday"]))
            or any(d not in ctx["batches"] for d in dates)):
        raise HTTPException(409,"请选择该版本已日结的美西日期范围。")
    require(ctx["scope_id"]==product_scope(ctx["sid"]),"source_scope_mismatch")
    params=dict(release=ctx["release_id"],store=ctx["store_id"],scope=ctx["scope_id"],sid=ctx["sid"],
                first=start_date,last=end_date,published=ctx["published"],contract=CONTRACT,
                endpoint=PERFORMANCE,positions=positions,required=_REQUIRED)
    rows=db.execute(CATALOG_SQL if positions is None else DETAIL_SQL,params).fetchall()
    headers,catalog=_catalog(ctx,dates,rows)
    result=public(dict(store_id=ctx["store_id"],store_name=None,release_id=ctx["release_id"],stage=ctx["stage"],
                  published_at=ctx["published"],first_day=ctx["first"],last_closed=through,
                  start_date=start_date,end_date=end_date,currency="USD",timezone=PT.key,marketplace="US",
                  source_kind="response",summary_field="asin",stat_scope="ALL",is_recently_enum=False,
                  max_positions=limit,days=headers))
    token=digest(canonical(["merchant-period-v1",result,catalog,[ctx["batches"][d] for d in dates]]))
    if positions is None:
        return dict(result,evidence_id=token,catalog=catalog)
    if token!=evidence_id:
        raise HTTPException(409,"核对依据已变化，请重新加载所选版本。")
    if max(positions)>=len(catalog):
        raise HTTPException(422,"目录位置超出当前商品范围。")
    wanted={catalog[x]:i for i,x in enumerate(positions)}
    items={}
    expected=set()
    with localcontext() as precision:
        precision.prec=60
        for row in rows:
            day,page,children,detail=row[0],row[7],row[14] or [],row[20] or []
            expected.update((day,key) for key in children if key in wanted)
            for r in detail:
                item=_item(r,ctx["sid"],day,page)
                key=(day,item["child_asin"])
                require(key not in items and key[1] in wanted and key[1] in children
                        and 1<=item["source_row"]<=row[10],"invalid_source_selection")
                items[key]=item
    require(expected==items.keys(),"incomplete_source_selection")
    order=sorted(items,key=lambda pair:(pair[0],wanted[pair[1]]))
    return dict(result,evidence_id=token,positions=positions,items=[items[key] for key in order])


@router.get("/merchant-period")
def merchant_period(request:Request,store_id:str=Query(min_length=1,max_length=128),
                    release_id:int=Query(gt=0,lt=2**63),start_date:date=Query(),end_date:date=Query(),
                    evidence_id:str|None=None,positions:str|None=Query(None,max_length=999)):
    params=request.query_params
    if (set(params)-{"store_id","release_id","start_date","end_date","evidence_id","positions"}
            or len(params)!=len(params.multi_items()) or params.get("release_id")!=str(release_id)
            or params.get("start_date")!=str(start_date) or params.get("end_date")!=str(end_date)):
        raise HTTPException(422,"只支持已选版本的美西日期范围和系统目录位置。")
    selection=None
    if positions is not None:
        parts=positions.split(",")
        if not all(_POSITION.fullmatch(s) for s in parts):
            raise HTTPException(422,"请使用系统目录的位置编号。")
        selection=[int(s) for s in parts]
    _scope(start_date,end_date,selection,evidence_id)
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=current(db,store_id,release_id=release_id)
        return response(period(db,ctx,start_date,end_date,selection,evidence_id))
