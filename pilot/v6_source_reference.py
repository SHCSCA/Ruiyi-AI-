"""Read a single pinned Lingxing store-day for local merchant file comparisons.

The merchant file never goes through this API. The application role can read
selected ODS columns, not compressed response bodies, auth material or the
private store name. Ingestion verifies the envelope's bytes. Here the ODS rows,
page ordinals, store binding and typed projection must still agree.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import localcontext
import json

from fastapi import APIRouter, HTTPException, Query, Request

from v6_context import current
from v6_data_routes import public, response
from v6_metrics import (ADDITIVE, COUNT_FIELDS, EXTRAS, PERFORMANCE, PT, RATIOS,
                        InvalidEvidence, aggregate, bounds, decimal, display, validate_product)
from v6_reconcile import DAILY_FIELDS
from v6_release import product_scope, require
from v6_store import CONTRACT, PRODUCT_FIELDS, canonical, connect, digest, scope_of, product_payload_matches


router = APIRouter(prefix="/api/v2/audit")
OUTPUT = ("amount", "spend", "ad_sales_amount", "order_items", "volume", "clicks", *RATIOS)
_REQUIRED_KEYS = [*ADDITIVE, *RATIOS]
_IDENTITIES = ("sids", "currency_code", "asins", "parent_asins", "price_list")
# Identifiers below are module constants. No source keys or filter values are SQL.
_COLUMNS = ",".join(f"d.{PRODUCT_FIELDS[k]}" for k in DAILY_FIELDS)
_RAW = ",".join(f"{k} jsonb" for k in (*_IDENTITIES, *DAILY_FIELDS))
_ROWS_SQL = f"""
    WITH src AS (
        SELECT page_no,row_no,raw_payload FROM v6.ods_record WHERE batch_id=%s
    ), facts AS (
        SELECT * FROM v6.dwd_product_performance_daily
        WHERE report_date=%s AND batch_id=%s
    )
    SELECT page_no,row_no,to_jsonb(v),s.raw_payload ?& %s::text[],
           d.child_asin,d.parent_asin,d.seller_skus,
           d.store_id=%s AND d.sid=%s AND d.scope_id=%s AND d.currency_code='USD'
             AND d.source_scope='asin' AND d.captured_at=%s
             AND {product_payload_matches('d','s')} AS bound,
           {_COLUMNS}
    FROM src s FULL JOIN facts d USING(page_no,row_no)
    LEFT JOIN LATERAL jsonb_to_record(s.raw_payload) v({_RAW}) ON true
    ORDER BY page_no,row_no
"""


def _header(db, ctx, day):
    through = ctx["closed_through"]
    if (through is None or not ctx["first"] <= day <= through or day not in ctx["batches"]
            or through != ctx["last"] - timedelta(days=int(ctx["intraday"]))):
        raise HTTPException(409, "请选择当前版本已日结的美西日期。")
    start, end = bounds(day)
    require(ctx["scope_id"] == product_scope(ctx["sid"]), "source_scope_mismatch")
    bid = ctx["batches"][day]
    header = db.execute("""
        SELECT b.received_at,b.source_updated_at,b.page_count,b.received_rows,b.scope
        FROM v6.sys_batch b
        WHERE b.batch_id=%s AND b.store_id=%s AND b.sid=%s AND b.scope_id=%s
          AND b.endpoint=%s AND b.first_day=%s AND b.last_day=%s
          AND b.currency='USD' AND b.state='checked' AND b.source_kind='response'
          AND b.contract_version=%s AND b.page_count>0 AND b.received_rows>0
          AND b.received_rows=b.expected_rows AND b.issues->'blocking'='[]'::jsonb
          AND b.received_at>=%s AND b.received_at<=b.verified_at
          AND b.verified_at<=%s AND %s<=statement_timestamp()
        """, (bid,ctx["store_id"],ctx["sid"],ctx["scope_id"],PERFORMANCE,day,day,
              CONTRACT,end,ctx["published"],ctx["published"])).fetchone()
    if not header:
        raise HTTPException(409, "该日缺少完整的领星产品表现原始回执，暂不能作为对照基准。")
    stamp, updated, page_count, n, scope = header
    require(digest(canonical(scope)) == ctx["scope_id"], "source_scope_mismatch")
    pages = db.execute("""
        SELECT page_no,request,total,row_count,observed_at
        FROM v6.ods_response WHERE batch_id=%s ORDER BY page_no""", (bid,))
    sizes = []
    offset = 0
    latest = None
    for number, request, total, count, seen in pages:
        require(number == len(sizes)+1 and count > 0 and total == n and end <= seen <= stamp
                and isinstance(request,dict) and scope_of(PERFORMANCE,request) == scope
                and request.get("start_date") == request.get("end_date") == str(day)
                and type(request.get("offset",0)) is int and request.get("offset",0) == offset,
                "invalid_source_page")
        sizes.append(count)
        offset += count
        latest = seen if latest is None or seen > latest else latest
    require(len(sizes) == page_count and offset == n and latest == stamp, "incomplete_source_pages")
    return dict(store_id=ctx["store_id"], store_name=None, marketplace="US", summary_field="asin",
                stat_scope="ALL", is_recently_enum=False, timezone=PT.key, currency="USD",
                release_id=ctx["release_id"], stage=ctx["stage"], day=day, first_day=ctx["first"],
                last_closed=through, day_start=start, day_end_exclusive=end,
                published_at=ctx["published"], received_at=stamp, source_kind="response",
                source_updated_at=updated, source_time_known=updated is not None,
                raw_rows=n, page_count=page_count), sizes


def _metrics(values):
    # Child ratios are wire values. Even a null with a positive denominator
    # must stay null. Only the store roll-up is evaluated from additive sums.
    clean = {k: None if values[k] is None else str(int(values[k])) if k in COUNT_FIELDS
             else format(values[k], "f") for k in OUTPUT}
    return dict(values=clean,
                display={k: None if values[k] is None else format(display(k,values[k]),"f")
                         for k in RATIOS},
                zero_denominators=[k for k,(_,den) in RATIOS.items() if values[den] == 0])


def _children(rows, sid, sizes, items):
    seen = set()
    placeholder = 0
    counts = [0] * len(sizes)
    for page, ordinal, raw, required, child, parent, skus, bound, *typed in rows:
        require(1 <= page <= len(sizes) and counts[page-1]+1 == ordinal <= sizes[page-1],
                "source_ordinal_mismatch")
        counts[page-1] += 1
        require(required is True and isinstance(raw,dict), "missing_source_fields")
        try:
            identity = validate_product(raw,sid,"USD")
        except (TypeError, AttributeError, KeyError) as exc:
            raise InvalidEvidence("invalid_source_identity") from exc
        values = {k:decimal(raw.get(k),k,optional=k not in ADDITIVE) for k in DAILY_FIELDS}
        if identity.child == "-":
            placeholder += 1
            require(placeholder == 1 and child is None and
                    all(values[k] in (None,0) for k in EXTRAS), "invalid_source_placeholder")
            continue
        require(bound is True and child == identity.child and parent == identity.parent
                and isinstance(skus,list) and tuple(sorted(skus)) == identity.skus
                and child not in seen and typed == list(values.values()), "source_projection_mismatch")
        seen.add(child)
        items.append(dict(child_asin=child,parent_asin=parent,seller_skus=identity.skus,
                          source_page=page,source_row=ordinal,**_metrics(values)))
        yield values
    require(counts == sizes and len(items)+placeholder == sum(sizes), "incomplete_source_records")


def reference(db, ctx, day):
    header,sizes = _header(db,ctx,day)
    items = []
    with localcontext() as precision, db.cursor(name="merchant_reference") as rows:
        precision.prec = 60
        rows.itersize = 512
        rows.execute(_ROWS_SQL, (ctx["batches"][day],day,ctx["batches"][day],_REQUIRED_KEYS,
                                 ctx["store_id"],ctx["sid"],ctx["scope_id"],header["received_at"]))
        total = aggregate(_children(rows,ctx["sid"],sizes,items))
        header.update(items=items, children=len(items), placeholder_rows=header["raw_rows"]-len(items),
                      total=_metrics(total["values"]))
    # Hash exactly the public payload (except this digest). The caller can
    # reproduce it without access to the source request or private batch ID.
    result = public(header)
    result["evidence_id"] = digest(json.dumps(result,ensure_ascii=False,sort_keys=True,
                                               allow_nan=False,separators=(",",":")))
    return result


@router.get("/merchant-reference")
def merchant_reference(request: Request, day: date, release_id: int = Query(gt=0,lt=2**63),
                       store_id: str | None = None):
    params = request.query_params
    if (set(params) - {"store_id","release_id","day"} or len(params) != len(params.multi_items())
            or params.get("day") != str(day) or params.get("release_id") != str(release_id)):
        raise HTTPException(422, "仅支持单一版本、单一美西闭日的全店子 ASIN 对照。")
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return response(reference(db,current(db,store_id,release_id=release_id),day))
