"""Authenticated PG workbench. A URL may choose a pinned release, never the deployment lane."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from decimal import Decimal, ROUND_HALF_UP, localcontext
from typing import Literal, get_args
from uuid import uuid4
import v6_focus as focus

from fastapi import APIRouter, HTTPException, Query, Request, Response

from pilot_scope import DATE_PRESET, dates, preset_dates
from v6_context import binding, current
from v6_deployment import STORE
from v6_metrics import ADDITIVE, RATIOS, InvalidEvidence, PERFORMANCE, PT, decimal
from v6_reconcile import DAILY_COMPARISON, DAILY_FIELDS, totals as control_totals
from v6_read import overview, products
from v6_store import connect
from v6_worker import readback, request_refresh

router=APIRouter()


def public(value):
    if isinstance(value,datetime):
        return value.astimezone(PT).isoformat(timespec="seconds")
    if isinstance(value,date):
        return str(value)
    if isinstance(value,Decimal):
        return format(value,"f")
    if isinstance(value,dict):
        return {str(k):public(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):
        return [public(x) for x in value]
    return value


def response(data,status=200):
    # public() serializes Decimal at full precision before encoding the whole tree once.
    payload=json.dumps(public(data),ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":"))
    return Response(payload,status_code=status,media_type="application/json",
                    headers={"Cache-Control":"no-store"})


def date_options(ctx,start,end):
    last=end or ctx["closed_through"] or ctx["last"]
    first=start or max(ctx["first"],last-timedelta(days=29))
    if not ctx["first"]<=first<=last<=ctx["last"]:
        raise InvalidEvidence("outside_release_scope")
    return first,last


def _focus_info(ctx):
    if ctx.get("release_kind")!="focus":
        return {}
    return dict(scope_id=ctx["scope_id"],release_kind="focus",effective_day=ctx["effective_day"],
                product_received_at=ctx["product_received_at"],published_at=ctx["published"],
                legacy_release_id=ctx["legacy_release_id"])


def _retry_window(db,ctx,clock):
    """A live operational notice, independent of the selected product version."""
    if (ctx.get("release_kind")!="focus" or ctx.get("stage")!="preview"
            or ctx.get("store_id","").lower()!=STORE):
        return {}
    try:
        with db.transaction():
            row=db.execute("""SELECT blocked_until FROM lx_source.mcp_rate_window
                WHERE source=%s AND strikes>0 AND limited_at<=%s AND blocked_until>%s""",
                (ctx["store_id"],clock,clock)).fetchone()
            if row and isinstance(row[0],datetime) and row[0].utcoffset() is not None and row[0]>clock:
                return {"provider_retry_at":row[0]}
    except Exception:
        # Older read snapshots predate this optional table. A failed notice
        # cannot discard the verified version or disclose a driver error.
        pass
    return {}


def store_data(db,ctx):
    """Public store projection. The caller owns the binding and release snapshot."""
    extra = " AND parent_asin=ANY(%s::text[])" if focus.active() else ""
    args = (ctx["store_id"],sorted(focus.PARENTS)) if focus.active() else (ctx["store_id"],)
    clock,cats=db.execute("""SELECT clock_timestamp(), ARRAY(
        SELECT DISTINCT category FROM v6.dim_parent_categories
        WHERE store_id=%s AND category IS NOT NULL"""+extra+" ORDER BY 1)",args).fetchone()
    today=clock.astimezone(PT).date()
    window=dates(ctx["first"],ctx["last"])
    anchor=ctx["closed_through"]+timedelta(days=1) if ctx["closed_through"] else today
    item={"store_id":ctx["store_id"],"marketplace":"US","currency":"USD",
          "categories":cats,"operating_window":window,"workbench_window":window,
          "release_id":ctx["release_id"],"stage":ctx["stage"],**window}
    if focus.active():
        item.update(business_scope=focus.public_config(ctx),**_focus_info(ctx))
        if ctx.get("release_kind")=="focus":
            source=db.execute("""SELECT source_kind FROM v6.focus_batch
                WHERE store_id=%s AND scope_id=%s AND batch_id=%s AND sid=%s AND first_day=%s
                AND last_day=first_day AND received_at=%s AND state='checked'""",
                (ctx["store_id"],ctx["scope_id"],ctx["batches"][ctx["last"]],ctx["sid"],
                 ctx["last"],ctx["product_received_at"])).fetchone()
            provider={"lingxing_mcp":"mcp","lingxing_openapi":"openapi"}.get(source[0]) if source else None
            if provider:
                item["product_provider"]=provider
    return {"status":"ready","stores":[item],"multi_store_enabled":False,"timezone":PT.key,
          **_retry_window(db,ctx,clock),
          "today":str(today),"server_time":clock,"yesterday":str(today-timedelta(days=1)),"closed_through":ctx["closed_through"],
          "periods":{name:dates(*preset_dates(name,anchor if name in ("7d","30d") else today))
                     for name in get_args(DATE_PRESET) if name!="custom"},
          "release_id":ctx["release_id"],"stage":ctx["stage"]}


@router.get("/api/v1/stores")
def stores(store_id:str|None=None,release_id:int|None=None):
    with connect() as db:
        data=store_data(db,current(db,store_id,release_id=release_id))
    return response({"code":0,"message":"ok","data":data,"request_id":uuid4().hex})


Category=Literal["ALL","shower","faucet","tub","unclassified"]
_SCOPE_PARAMS={"start_date","end_date","store_id","release_id","parent_asin","child_asin","sku","category","unassigned"}


def check_scope_query(request:Request, *extra):
    """An ignored or shadowed filter can turn a partial request into store totals."""
    params=request.query_params
    if set(params).difference(_SCOPE_PARAMS,extra):
        raise HTTPException(status_code=422,detail="unsupported_scope_filter")
    if len(params.multi_items())!=len(params):
        raise HTTPException(status_code=422,detail="duplicate_scope_filter")


@router.get("/api/v2/metrics")
def metrics(request:Request,start_date:date|None=None,end_date:date|None=None,store_id:str|None=None,release_id:int|None=None,
            parent_asin:str|None=None,child_asin:str|None=None,sku:str|None=None,
            grain:Literal["day","week","month","period"]="day",category:Category="ALL",
            unassigned:bool=False,include_unassigned:bool=False):
    check_scope_query(request,"grain","include_unassigned")
    with connect() as db:
        ctx=current(db,store_id,release_id=release_id)
        first,last=date_options(ctx,start_date,end_date)
        return response(overview(db,ctx["store_id"],ctx["scope_id"],ctx["release_id"],first,last,
                         stage=ctx["stage"],grain=grain,parent_asin=parent_asin,child_asin=child_asin,sku=sku,
                         category=category,unassigned=unassigned,include_unassigned=include_unassigned))


@router.get("/api/v2/products")
def directory(request:Request,start_date:date|None=None,end_date:date|None=None,store_id:str|None=None,
              release_id:int|None=None,parent_asin:str|None=None,child_asin:str|None=None,sku:str|None=None,
              level:Literal["parent","child"]="parent",page:int=Query(1,ge=1),page_size:int=Query(50,ge=1,le=500),
              category:Category="ALL",
              search:str=Query("",max_length=180),sort:str="amount",descending:bool=True,unassigned:bool=False):
    check_scope_query(request,"level","page","page_size","search","sort","descending")
    with connect() as db:
        ctx=current(db,store_id,release_id=release_id)
        first,last=date_options(ctx,start_date,end_date)
        result=products(db,ctx["store_id"],ctx["scope_id"],ctx["release_id"],first,last,
                        stage=ctx["stage"],parent_asin=parent_asin,child_asin=child_asin,sku=sku,
                        level=level,page=page,page_size=page_size,search=search,sort=sort,
                        descending=descending,unassigned=unassigned,category=category)
        return response(result)


@router.get("/api/v2/releases")
def versions(store_id:str|None=None,before:int|None=None,limit:int=Query(40,ge=1,le=100)):
    with connect() as db:
        ctx=binding(db,store_id)
        rows=db.execute("""SELECT r.release_id,r.first_day,r.last_day,r.is_intraday,r.published_at,
                p.previous_id,p.reason,p.changed_on,p.last_closed,p.stage,r.manifest_sha256,
                (SELECT coalesce(sum(difference_count),0) FROM v6.sys_revision v
                 WHERE v.release_id=r.release_id),b.received_at,b.source_updated_at,
                 (SELECT count(*) FROM v6.sys_revision v WHERE v.release_id=r.release_id)
            FROM v6.sys_release r JOIN v6.sys_release_proof p USING(release_id)
            JOIN LATERAL (
              SELECT b.received_at, b.source_updated_at FROM v6.sys_release_day d
              JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
              WHERE d.release_id=r.release_id AND d.report_date=ANY(p.changed_on)
              ORDER BY b.received_at DESC,d.report_date DESC LIMIT 1
            ) b ON true
            WHERE r.store_id=%s AND r.scope_id=%s AND p.stage=%s
              AND (%s::bigint IS NULL OR r.release_id<%s)
            ORDER BY r.release_id DESC LIMIT %s""",(ctx["store_id"],ctx["scope_id"],ctx["stage"],
                                                    before,before,limit+1)).fetchall()
        keys=("release_id","start_date","end_date","intraday","published_at","previous_id","reason",
              "changed_dates","last_closed","stage","manifest","changed_fields","received_at","source_updated_at",
              "compared_days")
        data=[dict(zip(keys,r)) for r in rows[:limit]]
        return response({"items":data,"next":data[-1]["release_id"] if len(rows)>limit else None})


_IMPACT_KEYS=("amount","spend","ad_sales_amount","acos","tacos","roas")


def revision_impact(before,after):
    """Validate the stored presentation, then compute each delta from the full-precision amounts."""
    def checked(values):
        if not isinstance(values,dict) or not set((*ADDITIVE,*RATIOS)) <= values.keys():
            raise InvalidEvidence("incomplete_revision_summary")
        typed={key:decimal(values[key],key) for key in ADDITIVE}
        computed=control_totals({"store":typed})
        if any(computed[key]!=decimal(values[key],key,optional=True) for key in RATIOS):
            raise InvalidEvidence("inconsistent_revision_summary")
        for key,(top,base) in RATIOS.items():
            computed[key]=(typed[top]*(1 if key=="roas" else 100)/typed[base] if typed[base]>0 else None)
        return computed

    def rounded(v):
        if v is None:
            return None
        value=v.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)
        return format(value,"f") if value else "0.00"
    with localcontext() as context:
        context.prec=60
        left,right=checked(before),checked(after)
        out={}
        for key in _IMPACT_KEYS:
            old,new=left[key],right[key]
            delta=None if old is None or new is None else new-old
            out[key]=dict(old=rounded(old),new=rounded(new),delta=rounded(delta))
        return out


def revision_days(db,ctx):
    results=db.execute("""SELECT v.report_date,p.previous_id,v.cause,v.difference_count,
               v.before_values,v.after_values,a.received_at,b.received_at,a.source_kind,b.source_kind
        FROM v6.sys_revision v JOIN v6.sys_release_proof p USING(release_id)
        JOIN v6.sys_release_day curr ON curr.release_id=v.release_id AND curr.report_date=v.report_date
                   AND curr.batch_id=v.current_batch
        JOIN v6.sys_release_day prev ON prev.release_id=p.previous_id AND prev.report_date=v.report_date
                   AND prev.store_id=curr.store_id AND prev.scope_id=curr.scope_id AND prev.batch_id=v.previous_batch
        JOIN v6.sys_batch a ON a.batch_id=prev.batch_id AND a.store_id=prev.store_id AND a.scope_id=prev.scope_id
        JOIN v6.sys_batch b ON b.batch_id=curr.batch_id AND b.store_id=curr.store_id AND b.scope_id=curr.scope_id
        WHERE v.release_id=%s AND p.stage=%s AND curr.store_id=%s AND curr.scope_id=%s
          AND v.difference_count>0 ORDER BY v.report_date DESC""",
        (ctx["release_id"],ctx["stage"],ctx["store_id"],ctx["scope_id"])).fetchall()
    return [dict(day=day,previous_id=previous,cause=cause,changed_fields=n,
                 previous_received=original,current_received=updated,previous_source=kind1,current_source=kind2,
                 metrics=revision_impact(before,after))
            for day,previous,cause,n,before,after,original,updated,kind1,kind2 in results]


@router.get("/api/v2/releases/{release_id}/changes")
def amendments(release_id:int,store_id:str|None=None,child_asin:str|None=None,
               page:int=Query(1,ge=1),page_size:int=Query(50,ge=1,le=200)):
    with connect() as db:
        ctx=current(db,store_id,release_id=release_id)
        rows=db.execute("""WITH x AS (SELECT report_date,cause,c.ord,c.value
            FROM v6.sys_revision v, LATERAL jsonb_array_elements(v.changes) WITH ORDINALITY AS c(value,ord)
            WHERE v.release_id=%s AND (%s::text IS NULL OR c.value->>'asin'=%s))
            SELECT (SELECT count(*) FROM x),p.report_date,p.cause,p.value FROM (SELECT 1) dummy
            LEFT JOIN LATERAL (SELECT * FROM x ORDER BY report_date DESC,ord LIMIT %s OFFSET %s) p ON true
            ORDER BY p.report_date DESC,p.ord""",(ctx["release_id"],child_asin,child_asin,page_size,
                                                 (page-1)*page_size)).fetchall()
        # A store-level revision must never be presented as a filtered child result.
        impacts=revision_days(db,ctx) if child_asin is None else []
        if child_asin is None and sum(day["changed_fields"] for day in impacts)!=rows[0][0]:
            raise InvalidEvidence("incomplete_revision_history")
        return response({"release_id":release_id,"total":rows[0][0],"page":page,"page_size":page_size,
                      "impact_scope":"store_day" if child_asin is None else None,"impacts":impacts,
                      "items":[{"day":d,"cause":reason,**diff} for _,d,reason,diff in rows if diff]})


# Projection enforces zero or one "-" placeholder in each source receipt. Typed
# child counts exclude that row. Both the summary and the calendar use this proof.
_RECEIPTS="""WITH bounds AS (
            SELECT %s::timestamptz AS published, %s::bigint AS sid, %s::text AS endpoint
        ), daily AS (
            SELECT d.report_date,d.batch_id,d.store_id,d.scope_id,b.received_rows,b.verified_at,b.received_at,b.source_kind,
                   b.received_at>=((d.report_date+1)::timestamp AT TIME ZONE 'America/Los_Angeles') AS after_close,
                   b.source_kind='response' AND b.expected_rows=b.received_rows AND b.received_rows>0
                   AND b.page_count>0 AND b.received_at>=(d.report_date::timestamp AT TIME ZONE 'America/Los_Angeles')
                   AND b.state='checked' AND b.received_at<=b.verified_at AND b.verified_at<=t.published
                   AND b.currency='USD' AND b.issues->'blocking'='[]'::jsonb AS native
            FROM v6.sys_release_day d JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
            CROSS JOIN bounds t
            WHERE d.release_id=%s AND d.store_id=%s AND d.scope_id=%s AND d.report_date BETWEEN %s AND %s
              AND b.sid=t.sid AND b.endpoint=t.endpoint AND b.first_day=d.report_date AND b.last_day=d.report_date
        ), recent AS (
            SELECT DISTINCT ON (d.report_date) d.report_date, c.check_id,c.checked_at, c.results, c.outcome,
                CASE WHEN c.inputs->>'left'=d.batch_id THEN c.inputs->>'right' ELSE c.inputs->>'left' END AS other
            FROM daily d CROSS JOIN bounds t JOIN v6.sys_reconciliation c ON true
            WHERE c.store_id=d.store_id AND c.scope_id=d.scope_id
              AND c.first_day=d.report_date AND c.last_day=d.report_date AND c.kind='daily_recheck_v1'
              AND c.checked_at<=t.published AND d.batch_id IN (c.inputs->>'left',c.inputs->>'right')
            ORDER BY d.report_date,c.checked_at DESC,c.check_id DESC
        ), facts AS (
        SELECT d.report_date,d.batch_id,d.received_at,d.received_rows,d.native,d.source_kind,p.check_id,p.checked_at,p.results->>'rows' AS child_rows,
            r.received_at AS other_at,p.outcome,p.results->'fields' AS fields,
            p.results->>'comparison_version' AS version,
            (d.native AND d.after_close
          AND p.outcome='matched' AND p.results->>'difference_count'='0'
          AND d.verified_at<=p.checked_at AND r.page_count>0
          AND r.received_at>=((d.report_date+1)::timestamp AT TIME ZONE 'America/Los_Angeles')
          AND p.results->'differences'='[]'::jsonb AND p.results->'rows' IN
              (to_jsonb(d.received_rows),to_jsonb(greatest(1,d.received_rows-1)))
          AND ((NOT p.results ? 'comparison_version' AND p.results->'fields'=to_jsonb(%s::text[]))
             OR (p.results->>'comparison_version'=%s AND p.results->'fields'=to_jsonb(%s::text[])
                 AND p.results->'independent_responses'='true'::jsonb
                 AND ((p.results->'placeholder_rows'='{"left":0,"right":0}'::jsonb AND p.results->'rows'=to_jsonb(d.received_rows))
                   OR (p.results->'placeholder_rows'='{"left":1,"right":1}'::jsonb AND d.received_rows>1
                       AND p.results->'rows'=to_jsonb(d.received_rows-1)))))
          AND r.batch_id<>d.batch_id AND r.state='checked' AND r.source_kind='response'
          AND r.verified_at<=p.checked_at AND r.received_at<=r.verified_at
          AND r.expected_rows=r.received_rows AND r.received_rows=d.received_rows
          AND r.first_day=d.report_date AND r.last_day=d.report_date AND r.currency='USD'
          AND r.issues->'blocking'='[]'::jsonb) AS matched
        FROM daily d CROSS JOIN bounds t LEFT JOIN recent p ON p.report_date=d.report_date
        LEFT JOIN v6.sys_batch r ON r.batch_id=p.other AND r.store_id=d.store_id AND r.scope_id=d.scope_id
                                 AND r.sid=t.sid AND r.endpoint=t.endpoint
        )"""


def _proof_args(ctx,first,closed):
    return (ctx["published"],ctx["sid"],PERFORMANCE,ctx["release_id"],ctx["store_id"],ctx["scope_id"],
            first,closed,[*ADDITIVE,*RATIOS],DAILY_COMPARISON,list(DAILY_FIELDS))


def _closed_coverage(db,ctx):
    """Native response days and independent daily receipts, scoped to the pinned publication."""
    closed=ctx["closed_through"]
    if not closed:
        return dict(days=0,native=0,matched=0)
    expected=(closed-ctx["first"]).days+1
    days,native,matched=db.execute(_RECEIPTS+"""
        SELECT count(*),count(*) FILTER (WHERE native),count(*) FILTER (WHERE matched) FROM facts""",
        _proof_args(ctx,ctx["first"],closed)).fetchone()
    if days!=expected or not 0<=matched<=native<=days:
        raise InvalidEvidence("incomplete_closed_day_inventory")
    return dict(days=days,native=native,matched=matched)


def _recheck_days(db,ctx):
    """Last sixty closed calendar dates as seen at publication. Never mix in a later check or task."""
    asof=ctx["published"].astimezone(PT).date()
    closed=ctx["closed_through"]
    first=max(ctx["first"],asof-timedelta(days=60))
    days={}
    if closed and first<=closed:
        rows=db.execute(_RECEIPTS+"""
          SELECT f.report_date,CASE WHEN f.native THEN true WHEN f.source_kind='extracted' THEN false END,
                 f.matched,f.received_at,f.other_at,f.checked_at,
                 f.outcome,f.child_rows,f.fields,f.check_id,v.release_id,v.reason,v.difference_count
          FROM facts f LEFT JOIN LATERAL (
            SELECT p.release_id,p.reason,x.difference_count
            FROM v6.sys_release_day d JOIN v6.sys_release_proof p USING(release_id)
            JOIN v6.sys_release r USING(release_id)
            LEFT JOIN v6.sys_revision x ON x.release_id=d.release_id AND x.report_date=d.report_date
                                        AND x.current_batch=d.batch_id
            WHERE d.store_id=%s AND d.scope_id=%s AND p.stage=%s AND p.release_id<=%s
              AND r.published_at<=%s AND d.report_date=f.report_date AND d.batch_id=f.batch_id
              AND f.report_date=ANY(p.changed_on)
            ORDER BY p.release_id DESC LIMIT 1
          ) v ON true""",_proof_args(ctx,first,closed)+(ctx["store_id"],ctx["scope_id"],ctx["stage"],
                                                      ctx["release_id"],ctx["published"])).fetchall()
        for day,native,matched,received,other,checked,outcome,n,fields,cid,version,reason,changes in rows:
            if not version or not first<=day<=closed or day in days:
                raise InvalidEvidence("incomplete_recheck_inventory")
            fresh=bool(matched and all(t.astimezone(PT).date()==asof for t in (received,other)))
            local = day in ctx.get("local_closed_days",())
            status=("fresh" if fresh else "earlier" if matched else "conflict" if outcome=="different"
                    else "unavailable" if native is None else "extracted" if not native
                    else "carried" if local and received.astimezone(PT).date()==day
                    else "single" if local else "unconfirmed")
            days[day]=dict(status=status,received_at=received,other_received_at=other,checked_at=checked,
                           check_id=cid,fields=len(fields) if matched else None,children=int(n) if matched else None,
                           source_release=version,reason=reason,changed_fields=changes)
        if len(days)!=(closed-first).days+1:
            raise InvalidEvidence("incomplete_recheck_inventory")
    result=[]
    for age in range(1,61):
        day=asof-timedelta(days=age)
        info=days.get(day) or dict(status="unclosed" if day>=ctx["first"] else "outside")
        result.append(dict(day=day,age=age,**info))
    return dict(release_id=ctx["release_id"],as_of=ctx["published"],service_day=asof,items=result)


@router.get("/api/v2/sync/rechecks")
def rechecks(release_id:int,store_id:str|None=None):
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return response(_recheck_days(db,current(db,store_id,release_id=release_id)))


def _receipt_series(db,ctx,day,selected,control):
    # Only previously published and independently compared receipts. Restrict every
    # join to this publication so a later control cannot leak into a historical view.
    rows=db.execute("""
       WITH pin AS (SELECT %s::text AS batch,%s::text AS ref,%s::date AS day,%s::timestamptz AS cutoff,
                             %s::text AS store,%s::text AS scope),
       before AS (
          SELECT v.previous_batch AS batch FROM pin t
          JOIN v6.sys_revision v ON v.current_batch=t.batch AND v.report_date=t.day
          JOIN v6.sys_release_proof p ON p.release_id=v.release_id AND p.stage=%s AND p.release_id<=%s
          JOIN v6.sys_release r ON r.release_id=p.release_id AND r.published_at<=t.cutoff
          JOIN v6.sys_release_day d ON d.release_id=p.previous_id AND d.report_date=t.day
                AND d.store_id=t.store AND d.scope_id=t.scope AND d.batch_id=v.previous_batch
          WHERE r.store_id=t.store AND r.scope_id=t.scope ORDER BY p.release_id DESC LIMIT 1
       ), paired AS (
          SELECT CASE WHEN c.inputs->>'left'=t.batch THEN c.inputs->>'right' ELSE c.inputs->>'left' END AS batch
          FROM pin t JOIN v6.sys_reconciliation c ON c.store_id=t.store AND c.scope_id=t.scope
            AND c.first_day=t.day AND c.last_day=t.day AND c.kind='daily_recheck_v1'
            AND t.batch IN (c.inputs->>'left',c.inputs->>'right') AND c.checked_at<=t.cutoff
          ORDER BY c.checked_at DESC,c.check_id DESC LIMIT 4
       )
       SELECT b.received_at,CASE WHEN b.batch_id=t.batch THEN 'selected' WHEN b.batch_id=t.ref THEN 'reference'
               WHEN b.batch_id IN (SELECT batch FROM before) THEN 'previous' ELSE 'paired' END AS source,
              sum(x.spend),sum(x.ad_sales_amount),
              CASE WHEN count(x.impressions)=count(*) THEN sum(x.impressions) END,
              CASE WHEN count(x.clicks)=count(*) THEN sum(x.clicks) END
       FROM pin t JOIN v6.sys_batch b ON b.store_id=t.store AND b.scope_id=t.scope
            AND b.batch_id IN (SELECT batch FROM before UNION SELECT batch FROM paired UNION SELECT batch FROM pin)
            AND b.first_day=t.day AND b.last_day=t.day AND b.state='checked' AND b.currency='USD'
            AND b.source_kind='response' AND b.received_at<=b.verified_at AND b.verified_at<=t.cutoff
            AND b.endpoint=%s AND b.sid=%s AND b.expected_rows=b.received_rows AND b.page_count>0
            AND b.issues->'blocking'='[]'::jsonb
       JOIN v6.dwd_product_performance_daily x ON x.store_id=t.store AND x.scope_id=t.scope
            AND x.report_date=t.day AND x.batch_id=b.batch_id
       GROUP BY b.received_at,b.batch_id,t.batch,t.ref ORDER BY b.received_at,b.batch_id""",
       (selected,control,day,ctx["published"],ctx["store_id"],ctx["scope_id"],
        ctx["stage"],ctx["release_id"],PERFORMANCE,ctx["sid"])).fetchall()
    return [dict(received_at=stamp,source=kind,spend=spend,ad_sales_amount=sales,
                 impressions=impressions,clicks=clicks) for stamp,kind,spend,sales,impressions,clicks in rows]


def _compare_day(db,ctx,day):
    """Recheck both published day receipts without creating a new reconciliation or revising history."""
    from v6_reconcile import daily_rows
    through=ctx["closed_through"]
    if not through or not ctx["first"]<=day<=through:
        raise InvalidEvidence("outside_release_scope")
    row=db.execute(_RECEIPTS+"""
        SELECT f.batch_id,p.other,f.received_at,f.other_at,f.fields,f.child_rows
        FROM facts f JOIN recent p USING(report_date) WHERE f.matched""",_proof_args(ctx,day,day)).fetchone()
    if not row or not row[1] or row[0]!=ctx["batches"].get(day) or row[0]==row[1]:
        raise InvalidEvidence("missing_exact_control")
    selected,reference,received,other,fields,rows=row
    left,right=(daily_rows(db,ctx["store_id"],ctx["scope_id"],day,bid) for bid in (selected,reference))
    if left.keys()!=right.keys() or len(left)!=int(rows):
        raise InvalidEvidence("incomplete_recheck_inventory")
    differences=[]
    children=set()
    for k in DAILY_FIELDS:
        keys=[child for child,values in left.items() if values[k]!=right[child][k]]
        if not keys:
            continue
        children.update(keys)
        # Only additive fields have an interpretable combined change.
        delta=None
        missing=sum(left[c][k] is None or right[c][k] is None for c in keys)
        if not missing and k not in RATIOS:
            with localcontext() as context:
                context.prec=60
                delta=sum((Decimal(right[c][k])-Decimal(left[c][k]) for c in keys),Decimal(0))
        differences.append(dict(field=k,children=len(keys),delta=delta,missing=missing,original=k in fields))
    return dict(release_id=ctx["release_id"],day=day,selected_at=received,reference_at=other,
                checked_fields=len(fields),compared_fields=len(DAILY_FIELDS),children=len(left),
                changed_children=len(children),same_original=not any(d["original"] for d in differences),
                differences=differences,receipts=_receipt_series(db,ctx,day,selected,reference))


@router.get("/api/v2/sync/rechecks/{day}")
def compare_day(day:date,release_id:int,store_id:str|None=None):
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return response(_compare_day(db,current(db,store_id,release_id=release_id),day))


def _rolling_window(db,ctx,checks):
    """Explain exactly the receipts at publication, even on a later reopen."""
    service_day=ctx["published"].astimezone(PT).date()
    recent=service_day-timedelta(days=2)
    frozen=service_day-timedelta(days=3)
    if ctx["closed_through"] is not None:
        frozen=min(frozen,ctx["closed_through"])
    local=set(ctx["local_closed_days"])
    stamps=dict(db.execute("""SELECT r.report_date,b.received_at FROM v6.sys_release_day r
            JOIN v6.sys_batch b USING (store_id,scope_id,batch_id)
            WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s
              AND (r.report_date BETWEEN %s AND %s OR r.report_date=ANY(%s::date[]))
              AND b.first_day=r.report_date AND b.last_day=r.report_date AND b.sid=%s AND b.endpoint=%s
              AND b.currency='USD' AND b.issues->'blocking'='[]'::jsonb AND b.page_count>0
              AND b.received_at>=r.report_date::timestamp AT TIME ZONE 'America/Los_Angeles'
              AND b.state='checked' AND b.received_at<=b.verified_at AND b.verified_at<=%s
              AND b.source_kind='response' AND b.received_rows=b.expected_rows AND b.received_rows>0""",
            (ctx["release_id"],ctx["store_id"],ctx["scope_id"],recent,service_day,sorted(local),
             ctx["sid"],PERFORMANCE,ctx["published"])).fetchall())
    singles=local.intersection(stamps)
    carried={d for d in singles if stamps[d].astimezone(PT).date()==d}
    for report in checks:
        lo,hi=report["first"],report["last"]
        def within(values):
            return sum(lo<=day<=hi for day in values) if lo and hi else 0
        report["single_receipt_days"]=within(singles)
        report["carried_days"]=within(carried)
        if report["status"]=="pending" and within(local-singles):
            report["status"]="invalid"
    return {"first":recent,"last":service_day,"service_day":service_day,
            "fixed_through":frozen if ctx["closed_through"] and frozen>=ctx["first"] else None,
            "observations":[{"day":d,"received_at":stamps.get(d)}
                            for d in (service_day,service_day-timedelta(days=1),recent)],
            "single_receipt_days":len(singles),"carried_days":len(carried),
            "recent_single_receipts":sorted(d for d in singles if recent<=d<=service_day)}


def _sync(db,ctx,*,live=False):
    store,scope,stage=ctx["store_id"],ctx["scope_id"],ctx["stage"]
    observed,updated,n,kind,clock=db.execute(f"""SELECT received_at,source_updated_at,received_rows,source_kind,
        transaction_timestamp() FROM {focus.tables(ctx).batches} WHERE batch_id=%s""",(ctx["batches"][ctx["last"]],)).fetchone()
    today=clock.astimezone(PT).date()
    if focus.active():
        n,=db.execute(f"""SELECT count(*) FROM {focus.tables(ctx).facts} d
            WHERE d.batch_id=%s AND d.store_id=%s AND d.scope_id=%s AND d.report_date=%s AND d.sid=%s
            AND d.currency_code='USD' AND d.source_scope='asin' AND """+focus.SQL_FOCUS("d"),
            (ctx["batches"][ctx["last"]],store,scope,ctx["last"],ctx["sid"])).fetchone()
        result=dict(store_id=store,stage=stage,release_id=ctx["release_id"],start_date=ctx["first"],
                    end_date=ctx["last"],last_closed=ctx["closed_through"],intraday=ctx["intraday"],
                    received_at=observed,source_updated_at=updated,published_at=ctx["published"],
                    rows=n,source_kind=kind,timezone=PT.key,server_today=today,server_time=clock,
                    complete_scope=False,focus_active=True,latest_task=None,window_checks=[],audit_history=[])
        result.update(business_scope=focus.public_config(ctx),**_focus_info(ctx))
        return result
    task=db.execute("""SELECT q.task_key FROM v6.sys_capture_checkpoint q
        WHERE q.store_id=%s AND q.scope_id=%s AND q.endpoint=%s AND q.phase='intraday'
          AND q.report_date=%s AND q.slot<=transaction_timestamp()
        ORDER BY q.slot DESC,q.updated_at DESC,q.task_key DESC LIMIT 1""",(store,scope,PERFORMANCE,today)).fetchone() if live else None
    from v6_window_checks import window_checks
    totals=db.execute("""SELECT kind,outcome,count(*) FROM v6.sys_reconciliation
         WHERE store_id=%s AND checked_at<=%s AND (scope_id=%s OR kind='sp_campaign_reports_v1')
         AND (kind<>'period_v1' OR inputs->>'stage' IS NULL OR inputs->>'stage'=%s)
         GROUP BY 1,2 ORDER BY 1,2""",(store,ctx["published"],scope,stage)).fetchall()
    checks=window_checks(db,ctx)
    retention={"rolling_window":_rolling_window(db,ctx,checks)} if "local_closed_days" in ctx else {}
    return {**retention,"store_id":store,"stage":stage,"release_id":ctx["release_id"],"start_date":ctx["first"],
            "end_date":ctx["last"],"last_closed":ctx["closed_through"],"intraday":ctx["intraday"],
            "received_at":observed,"source_updated_at":updated,"published_at":ctx["published"],
            "rows":n,"source_kind":kind,"timezone":PT.key,"server_today":today,"server_time":clock,"complete_scope":False,
            "closed_coverage":_closed_coverage(db,ctx),"window_checks":checks,
            "audit_history":[dict(kind=k,outcome=o,checks=m) for k,o,m in totals],
            "latest_task":readback(db,ctx,task[0]) if task else None}


@router.get("/api/v2/sync")
def status(store_id:str|None=None,release_id:int|None=None):
    with connect() as db:
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            return response(_sync(db,current(db,store_id,release_id=release_id),live=release_id is None))


@router.post("/api/v2/sync/refresh")
def refresh(request:Request,store_id:str|None=None):
    if getattr(getattr(request.state,"principal",None),"role",None)!="admin":
        raise HTTPException(403,"请使用管理员账号刷新。")
    with connect() as db:
        ctx=current(db,store_id)
        key=request_refresh(db,ctx)
        state=readback(db,ctx,key)
        return response(state,200 if state["status"]=="checked" else 202)


@router.get("/api/v2/sync/tasks/{key}")
def task_status(key:str,store_id:str|None=None):
    from v6_queue import HASH
    with connect() as db:
        ctx=current(db,store_id)
        if not HASH.fullmatch(key) or not db.execute("""SELECT 1 FROM v6.sys_capture_checkpoint
             WHERE store_id=%s AND scope_id=%s AND endpoint=%s AND task_key=%s AND phase='intraday'""",
             (ctx["store_id"],ctx["scope_id"],PERFORMANCE,key)).fetchone():
            raise HTTPException(404,"任务不存在。")
        return response(readback(db,ctx,key))
