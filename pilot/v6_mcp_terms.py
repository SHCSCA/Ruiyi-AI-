"""Single-store terms. Read default attribution only, never substitute a fixed window."""
from __future__ import annotations

from datetime import date, datetime
from decimal import localcontext
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from lx_contract import redact_sensitive
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT, bounds, decimal
from v6_release import days, require
from v6_store import canonical, connect, digest
import v6_product_terms as product_terms
import v6_focus as focus

router = APIRouter(prefix="/api/v2/ads")
_TOOL = "ad_campaign_search_term_report"
_HASH = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[1-9][0-9]{0,30}")
_CHANNELS = ("SP", "SB", "SD")
_KEYS = {"store_id","release_id","start_date","end_date","ad_type","campaign_id","group_id",
         "profile_id","search","page","page_size","evidence_id","term_id","detail_date"}
_STORE_KEYS = _KEYS | {"search_mode","match_type","traffic","include_partial"} | {
    f"{metric}_{side}" for metric in product_terms._LIMIT_NAMES for side in ("min","max")}
_TOTALS = ("impressions","clicks","cost","orders","sales","units")
_RATIOS = ("cpc","acos","roas")
_COUNTS = {"impressions","clicks","orders","units"}
_MAX_DAYS = 365
_RECEIPT_DAYS = 62
_SCHEMA = """SELECT count(*)=5 FROM pg_catalog.pg_class c
             JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
             WHERE n.nspname='lx_source' AND c.relkind='r'
               AND c.relname IN ('binding','ad_capture','ad_page','term_batch','term_item')"""

# Select the latest seal first. A broken or ambiguous selected receipt is a
# validation failure; it cannot silently promote an earlier observation.
_BATCHES = """
WITH candidates AS (
    SELECT t.*,lead(last_seen) OVER w AS other_seen,
           row_number() OVER w AS choice
    FROM lx_source.term_batch t
    WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s
    WINDOW w AS (PARTITION BY report_day ORDER BY last_seen DESC,sealed_at DESC,capture_id DESC)
), selected AS MATERIALIZED (SELECT * FROM candidates WHERE choice=1)
SELECT s.report_day,s.capture_id,s.first_seen,s.last_seen,s.sealed_at,s.row_count,s.page_count,
       s.manifest_sha256,c.filters,
       (c.tool_id=%s AND c.profile_id=s.profile_id AND c.sid=s.sid
        AND c.first_day=s.report_day AND c.last_day=s.report_day
        AND c.first_seen=s.first_seen AND c.last_seen=s.last_seen
        AND c.last_seen<=c.reviewed_at AND c.reviewed_at<=s.sealed_at AND s.sealed_at<=statement_timestamp()
        AND c.expected=s.row_count AND c.page_count=s.page_count
        AND c.status=CASE WHEN s.row_count=0 THEN 'empty' ELSE 'checked' END
        AND s.other_seen IS DISTINCT FROM s.last_seen
       ) IS TRUE AS valid,inventory.pages
FROM selected s
LEFT JOIN lx_source.ad_capture c USING(store_id,capture_id)
CROSS JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_array(a.page_no,a.receipt_id,a.row_count,coalesce(b.n,0))
                     ORDER BY a.page_no) AS pages
    FROM (SELECT page_no,receipt_id,row_count FROM lx_source.ad_page
          WHERE store_id=s.store_id AND capture_id=s.capture_id) a
    FULL JOIN (SELECT page_no,count(*) AS n FROM lx_source.term_item
               WHERE store_id=s.store_id AND capture_id=s.capture_id GROUP BY page_no) b USING(page_no)
) inventory
ORDER BY s.report_day
"""

# Term identity is stable across releases. The separate evidence ID pins the
# selected capture for every requested day, including gaps and empty days.
_TERM_ID = """encode(sha256(convert_to(%(prefix)s::text || ':' || i.ad_type || ':' ||
       i.campaign_id || ':' || i.group_id || ':' || i.query_raw,'UTF8')),'hex')"""
_SELECT = """
WITH scoped AS (
    SELECT d.report_day,i.ad_type,i.campaign_id,i.group_id,i.query_raw COLLATE "C" AS query_raw,
           i.campaign_name,i.group_name,i.page_no,i.row_no,
           i.impressions,i.clicks,i.cost,i.orders,i.sales,i.units,i.cpc,i.acos,i.roas,
           CASE WHEN i.target_type='target' THEN 'TARGET'
                WHEN upper(i.match_type) IN ('EXACT','PHRASE','BROAD') THEN upper(i.match_type)
                ELSE 'UNKNOWN' END AS kind
    FROM unnest(%(ids)s::text[],%(dates)s::date[]) AS d(capture_id,report_day)
    JOIN lx_source.term_item i ON i.store_id=%(store)s AND i.capture_id=d.capture_id
    WHERE (%(ad)s::text='ALL' OR i.ad_type=%(ad)s)
      AND (%(campaign)s::text IS NULL OR i.campaign_id=%(campaign)s)
      AND (%(group)s::text IS NULL OR i.group_id=%(group)s)
      AND (%(search)s::text='' OR CASE WHEN %(exact)s::bool THEN i.query_raw COLLATE "C"=%(search)s
           ELSE strpos(lower(i.query_raw),lower(%(search)s))>0 END)
"""
_AGG = ("""count(*) AS source_rows,count(DISTINCT report_day) AS observed_days,
    min(report_day) AS first_observed,max(report_day) AS last_observed,
    (array_agg(campaign_name ORDER BY report_day DESC,page_no DESC,row_no DESC))[1] AS campaign_name,
    (array_agg(group_name ORDER BY report_day DESC,page_no DESC,row_no DESC))[1] AS group_name,"""
    + ",".join(f"CASE WHEN count({k})=count(*) THEN sum({k}) END AS {k}" for k in _TOTALS)
    + "," + ",".join(f"CASE WHEN count(*)=1 THEN max({k}) END AS {k}" for k in _RATIOS))
_ORDER = 'cost DESC NULLS LAST,ad_type,campaign_id,group_id,query_raw COLLATE "C"'
_LIST = _SELECT + f"""
), grouped AS MATERIALIZED (
    SELECT ad_type,campaign_id,group_id,query_raw,{_AGG}
    FROM scoped GROUP BY ad_type,campaign_id,group_id,query_raw
)
SELECT total.n,p.* FROM (SELECT count(*) AS n FROM grouped) total
LEFT JOIN (SELECT * FROM grouped ORDER BY {_ORDER} LIMIT %(limit)s OFFSET %(offset)s) p ON true
ORDER BY {_ORDER}
"""
_DAILY = _SELECT + f""" AND {_TERM_ID}=%(term)s
)
SELECT report_day,ad_type,campaign_id,group_id,query_raw,{_AGG}
FROM scoped GROUP BY ad_type,campaign_id,group_id,query_raw,ROLLUP(report_day)
ORDER BY report_day NULLS FIRST
"""
_TARGETS = """
SELECT target_type,target_text,match_type,target_id,page_no,row_no,
       impressions,clicks,cost,orders,sales,units,cpc,acos,roas
FROM lx_source.term_item
WHERE store_id=%s AND capture_id=%s AND ad_type=%s AND campaign_id=%s AND group_id=%s
      AND query_raw COLLATE "C"=%s
ORDER BY cost DESC NULLS LAST,page_no,row_no LIMIT %s OFFSET %s
"""


def _filtered_list(db,params,filters):
    """Filter whole term/group totals, never just rows on the current page."""
    where,args=product_terms._predicate(filters)
    # Re-qualify a drill against the same filters before any target is read.
    # Match type locates the customer term, not a subset of its spend.
    restriction=f" AND {_TERM_ID}=%(term)s" if params["term"] else ""
    statement=_SELECT+restriction+f"""
    ), grouped AS (
        SELECT ad_type,campaign_id,group_id,query_raw,{_AGG},array_agg(DISTINCT kind) AS kinds
        FROM scoped GROUP BY ad_type,campaign_id,group_id,query_raw
    ), filtered AS MATERIALIZED (
        SELECT ad_type,campaign_id,group_id,query_raw,source_rows,observed_days,first_observed,
               last_observed,campaign_name,group_name,impressions,clicks,cost,orders,sales,units,cpc,acos,roas
        FROM grouped WHERE {where}
    )
    SELECT total.n,p.* FROM (SELECT count(*) AS n FROM filtered) total
    LEFT JOIN (SELECT * FROM filtered ORDER BY {_ORDER} LIMIT %(limit)s OFFSET %(offset)s) p ON true
    ORDER BY {_ORDER}"""
    if params["term"]:
        args.update(limit=1,offset=0)
    return db.execute(statement,{**params,**args}).fetchall()


def _check(value):
    require(value,"invalid_mcp_term_evidence")


def _label(value, profile):
    if (not isinstance(value,str) or not value.strip() or len(value)>2048 or "\0" in value
            or profile in value or redact_sensitive(value)!=value
            or re.search(r"(?i)(?:password|app_secret|secret_key|x-mcp-key|authorization|(?:refresh|access)_token)\s*[:=]",value)):
        return None
    if focus.active():
        from v6_campaigns import focus_public
        return focus_public(value)
    return value


def _inventory(rows, scope, dates):
    shop,sid,profile=scope
    by_day={}
    wanted=set(dates)
    seen=set()
    for day,key,first,last,sealed,n,page_count,manifest,filters,valid,pages in rows:
        _check(valid is True and day in wanted and day not in by_day and key not in seen
               and _HASH.fullmatch(key) and _HASH.fullmatch(manifest)
               and all(isinstance(v,datetime) and v.utcoffset() is not None for v in (first,last,sealed))
               and bounds(day)[0]<=first<=last<=sealed
               and first.astimezone(PT).date()==last.astimezone(PT).date()
               and type(n) is int and n>=0 and type(page_count) is int and page_count==max(1,(n+199)//200)
               and isinstance(pages,list) and len(pages)==page_count)
        expected=dict(profile_ids=[profile],report_date=f"{day} - {day}",length=200,
                      sort_field="spends",sort_type="desc",with_ring=False)
        _check(canonical(filters)==canonical(expected))
        trace=[]
        for i,(number,receipt,count,projected) in enumerate(pages,1):
            _check(number==i and _HASH.fullmatch(receipt) and count==projected
                   and type(count) is int and count==min(expected["length"],n-(i-1)*expected["length"]))
            trace.append([number,receipt,count])
        _check(sum(r[2] for r in trace)==n and len(set(r[1] for r in trace))==page_count
               and digest(canonical([shop,sid,profile,key,str(day),trace]))==manifest)
        state="intraday" if day==last.astimezone(PT).date() else "ready" if n else "empty"
        by_day[day]=(key,manifest,last,n,state)
        seen.add(key)
    return by_day


def _period(db,scope,dates):
    """Verify disjoint PT receipt windows inside the same read-only snapshot.

    Keep one ordered capture-to-day map before grouping. A term can span
    windows, so neither sums of per-window ratios nor concatenated pages are
    valid. A receipt reused on two dates is an evidence error.
    """
    selected={}
    seen=set()
    for offset in range(0,len(dates),_RECEIPT_DAYS):
        window=dates[offset:offset+_RECEIPT_DAYS]
        records=_inventory(db.execute(_BATCHES,(*scope,window[0],window[-1],_TOOL)),scope,window)
        for day in window:
            if day not in records:
                continue
            key=records[day][0]
            _check(key not in seen and day not in selected)
            seen.add(key)
            selected[day]=records[day]
    return selected


def _metrics(n, values, *, derived=False):
    _check(type(n) is int and n>0 and len(values)==9)
    out={}
    for k,v in zip((*_TOTALS,*_RATIOS),values,strict=True):
        x=decimal(v,k,optional=True)
        if k in _COUNTS and x is not None:
            _check(0<=x<=2**53-1)
            x=int(x)
        out[k]=x
    # The direct provider ACOS column is in percentage points, including its
    # zero-denominator convention. Never multiply a direct value a second time.
    if n>1 or derived:
        with localcontext() as c:
            c.prec=60
            for k,top,bottom,factor in (("cpc","cost","clicks",1),("acos","cost","sales",100),
                                        ("roas","sales","cost",1)):
                a,b=out[top],out[bottom]
                out[k]=None if a is None or b is None or b<=0 else a*factor/b
    out["basis"]="source" if n==1 and not derived else "ratio_of_sums"
    return out


def _verify_rollup(expected,rows):
    """Reconcile independent groupings, preserving incomplete totals as unknown."""
    _check(bool(rows))
    if len(rows)==1:
        _check(expected==rows[0])
        return
    with localcontext() as ctx:
        ctx.prec=96
        for name in _TOTALS:
            values=[row[name] for row in rows]
            total=None if None in values else sum(values)
            _check(expected[name]==total)


def _term(row,prefix,profile,*,native=()):
    ad,campaign,group,query,n,observed,first,last,cname,gname,*metrics=row
    _check(ad in _CHANNELS and _ID.fullmatch(campaign) and _ID.fullmatch(group) and query.strip()
           and 1<=observed<=n and first<=last)
    term=digest(":".join([prefix,ad,campaign,group,query]))
    return dict(term_id=term,query=_label(query,profile) or "原词含受限信息",
                ad_type=ad,campaign_id=campaign,group_id=group,
                campaign_name=_label(cname,profile),group_name=_label(gname,profile),
                source_rows=n,observed_days=observed,first_observed=str(first),last_observed=str(last),
                metrics=_metrics(n,metrics,derived=first in native))


def _target(row,profile,*,derived=False):
    kind,text,match,key,page,ordinal,*metrics=row
    _check(kind in ("keyword","target","other") and type(page) is int and page>=1
           and type(ordinal) is int and 2<=ordinal<=201)
    return dict(target_type=kind,target_text=_label(text,profile),match_type=_label(match,profile),
                target_id=_label(key,profile),page=page,row=ordinal,metrics=_metrics(1,metrics,derived=derived))

def _details(db,result,params,selected,profile,term_id,detail_date):
    args=dict(params,exact=params.get("exact",False))
    exact=args.pop("exact_rows",None)
    sql=_DAILY
    if exact:
        from v6_group_word_sql import overlay
        sql,bindings=overlay(sql,exact)
        args.update(bindings)
    rows=db.execute(sql,args).fetchall()
    if not rows:
        raise HTTPException(404,"当前广告范围未发现该原词。")
    top=rows[0]
    _check(top[0] is None)
    native={r["day"] for r in result["days"] if r.get("term_provider")=="openapi"}
    term=_term(top[1:],params["prefix"],profile,native=native)
    _check(term["term_id"]==term_id)
    metrics={}
    for row in rows[1:]:
        day=row[0]
        _check(day in selected and day not in metrics and row[1:5]==top[1:5]
               and row[6]==1 and row[7]==row[8]==day and row[5]<=selected[day][3])
        metrics[day]=(row[5],_metrics(row[5],row[11:],derived=day in native))
    _check(len(metrics)==term["observed_days"] and sum(v[0] for v in metrics.values())==term["source_rows"]
           and str(min(metrics))==term["first_observed"] and str(max(metrics))==term["last_observed"])
    _verify_rollup(term["metrics"],[v for _,v in metrics.values()])
    items=[]
    for card in result["days"]:
        d=card["day"]
        count,values=metrics.get(d,(None if card["status"]=="missing" else 0,None))
        state=card["status"] if card["status"]!="ready" or count else "no_record"
        items.append(dict(day=d,status=state,source_rows=count,received_at=card["received_at"],metrics=values))
    focus=detail_date or max(metrics)
    total=metrics.get(focus,(0,None))[0]
    targets=[]
    if total:
        detail=(params["store"],selected[focus][0],*top[1:5],params["limit"],params["offset"])
        query=_TARGETS
        if exact:
            scoped=[row for row in exact if row[1]==detail[1]]
            if scoped:
                query,extra=overlay(query,scoped,target=True)
                detail=extra+detail
        targets=[_target(r,profile,derived=focus in native) for r in db.execute(query,detail)]
        _check(len(targets)==min(params["limit"],max(0,total-params["offset"]))
               and len({(t["page"],t["row"]) for t in targets})==len(targets))
        if len(targets)==total:
            _verify_rollup(metrics[focus][1],[t["metrics"] for t in targets])
    return dict(result,term=term,term_id=term_id,detail_date=focus,items=items,total=len(items),
                targets=targets,target_total=total,has_more=total>params["offset"]+params["limit"])


def _focus_counts(db,shop,selected,links):
    """Only expose the count of actual SP term rows on authorized group-days."""
    keys=sorted(k for k in links if k[0] in selected)
    counts={}
    if keys:
        counts=dict(db.execute("""
            SELECT w.day,count(*) FROM unnest(%s::date[],%s::text[],%s::text[],%s::text[])
                     w(day,bid,cid,gid)
            JOIN lx_source.term_item i ON i.store_id=%s AND i.capture_id=w.bid AND i.ad_type='SP'
                AND i.campaign_id=w.cid AND i.group_id=w.gid
            GROUP BY w.day""",
            ([k[0] for k in keys],[selected[k[0]][0] for k in keys],
             [k[1] for k in keys],[k[2] for k in keys],shop)))
    _check(all(d in selected and 0<n<=selected[d][3] for d,n in counts.items()))
    return {d:(cap,manifest,at,counts.get(d,0),
               "intraday" if state=="intraday" else "ready" if d in counts else "empty")
            for d,(cap,manifest,at,_,state) in selected.items()}


def read(db,ctx,start_date,end_date,*,ad_type="ALL",campaign_id=None,group_id=None,profile_id=None,
         search="",page=1,page_size=25,evidence_id=None,term_id=None,detail_date=None,product=None,
         filters=None,through=None,compare_group=False,attribution_date=None,
         source_groups_day=None,source_groups_page=None):
    """Read sealed customer terms inside a caller-owned read-only repeatable snapshot."""
    group_page=source_groups_day is not None or source_groups_page is not None
    if group_page:
        if (not focus.independent() or ctx.get("release_kind")!="focus" or ad_type!="SP"
                or type(start_date) is not date or type(end_date) is not date
                or type(source_groups_day) is not date or not start_date<=source_groups_day<=end_date
                or type(source_groups_page) is not int or not 1<=source_groups_page<=100000000
                or product is None or campaign_id is not None or group_id is not None
                or product.get("campaign_id") is not None or product.get("ad_group_id") is not None
                or product.get("unassigned") or not evidence_id or through is None
                or page!=1 or term_id is not None or detail_date is not None or filters
                or compare_group or attribution_date is not None):
            raise HTTPException(422,"来源组只能按已核实的试点商品和业务日查询。")
    if (type(start_date) is not date or type(end_date) is not date or not 0<=(end_date-start_date).days<_MAX_DAYS
            or ad_type not in ("ALL",*_CHANNELS) or type(page) is not int or not 1<=page<=100000000
            or type(page_size) is not int or not 1<=page_size<=100
            or any(s is not None and (not isinstance(s,str) or not _ID.fullmatch(s))
                   for s in (profile_id,campaign_id,group_id))
            or group_id and not campaign_id or not isinstance(search,str) or "\0" in search or len(search)>160
            or any(s is not None and (not isinstance(s,str) or not _HASH.fullmatch(s)) for s in (term_id,evidence_id))
            or (page>1 or term_id) and not evidence_id
            or attribution_date is not None and (type(attribution_date) is not date or compare_group is not True
                                                or not start_date<=attribution_date<=end_date)
            or detail_date is not None and (type(detail_date) is not date or not term_id
                                            or not start_date<=detail_date<=end_date)):
        raise HTTPException(422,"请核对搜索词日期、分组和分页范围。")
    if filters and (product is not None or filters.get("search_mode","contains") not in ("exact","contains")
            or filters.get("match_type","ALL") not in ("ALL","EXACT","PHRASE","BROAD","TARGET")
            or filters.get("traffic","ALL") not in ("ALL","CLICKS_NO_ORDERS")
            or type(filters.get("include_partial",False)) is not bool):
        raise HTTPException(422,"请核对搜索词筛选条件。")
    if not ctx["first"]<=start_date<=end_date<=ctx["last"]:
        raise HTTPException(422,"所选日期超出产品版本的可核对范围。")
    if db.info.dbname!=DATABASE or db.execute(_SCHEMA).fetchone()!=(True,):
        raise HTTPException(503,"搜索词的独立数据源尚未就绪。")
    scope=bound(db)
    require(scope[:2]==(ctx["store_id"],ctx["sid"]) and scope[0].lower()==STORE
            and ctx["stage"]=="preview","store_not_authorized")
    shop,sid,profile=scope
    if profile_id and profile_id!=profile:
        raise HTTPException(403,"广告范围不匹配。")
    if focus.active() and product is None:
        from v6_campaigns import require_focus_group
        require_focus_group(db,ctx,profile,campaign_id,group_id,start_date,end_date,ad_type=ad_type)
    if _label(search,profile) is None and search.strip():
        raise HTTPException(422,"检索内容含有受限信息。")
    dates=days(start_date,end_date)
    try:
        if through is not None or compare_group:
            _check(focus.independent() and ctx.get("release_kind")=="focus" and ad_type=="SP"
                   and product is not None and through is not None and through.utcoffset() is not None)
        if compare_group:
            _check(group_id and campaign_id and evidence_id and not term_id and not detail_date and page==1)
        deadline={"through":through} if through is not None else {}
        from v6_group_sources import enabled
        native,extra,proof={},{},{}
        if product is not None:
            products=product_terms.prepare(db,ctx,profile,dates,product,ad_type,**deadline)
            if enabled(ctx) and products["links"] and ad_type in ("SP","ALL"):
                from v6_native_terms import build
                native,extra,proof=build(db,ctx,scope,products,through or ctx["published"])
        if native:
            from v6_coverage_terms import _fallback
            selected=_fallback(db,scope,[(d,) for d in dates if d not in native])
            _check(not native.keys() & selected.keys() and native.keys()<=set(dates))
            products["native_terms"]=native
            products["native_proof"]=proof
        else:
            selected=_period(db,scope,dates)
        trace=[[str(d),*selected[d][:2]] if d in selected else [str(d),None] for d in dates]
        pin=digest(canonical(["mcp-terms/1",*scope,ctx["release_id"],ctx["stage"],
                              ad_type,campaign_id,group_id,search,page_size,trace]))
        if product is not None:
            pin = digest(canonical(["product-terms/1",pin,products["signature"]]))
            if native:
                pin=digest(canonical(["openapi-default-terms/1",pin,proof]))
            if through is not None:
                pin=digest(canonical(["group-receipt-cutoff/1",pin,through.isoformat(timespec="microseconds")]))
                if group_id and campaign_id or group_page:
                    # Authorized native report rows include their default values.
                    # Never replace these by a second capture or fixed window.
                    batches=dict(products["supplemental"])
                    products["comparison_batches"]=batches
                    products["common_terms"]=dict(selected)
                    # Keep the parent list pin unchanged when opening its
                    # independent daily coverage. The product signature
                    # already includes the exact supplemental captures.
                    if not group_page:
                        pin=digest(canonical(["group-amount-evidence/1",pin,[
                            [str(d),r["capture_id"],r["manifest_sha256"]] for d,r in sorted(batches.items())]]))
        elif filters:
            pin = digest(canonical(["store-term-filters/1",pin,filters]))
        if focus.active():
            links=products["links"] if product is not None else [(d,campaign_id,group_id) for d in dates]
            selected=_focus_counts(db,shop,selected,links)
            if product is not None:
                from v6_group_sources import combine,signature
                if native:
                    selected=dict(sorted((selected|native).items()))
                    _check(len({r[0] for r in selected.values()})==len(selected))
                selected=combine(db,ctx,products,selected,**deadline)
                if native:
                    products["group_rows"]=[*products.get("group_rows",()),*extra]
                if products.get("group_words"):
                    pin=digest(canonical(["scoped-term-receipts/1",pin,signature(products["group_words"])]))
            pin=digest(canonical([focus.SCOPE,pin]))
        if evidence_id and pin!=evidence_id:
            raise HTTPException(409,"搜索词快照或筛选范围已更新，请重新查询。")
        observed=max((t[2] for t in selected.values()),default=None)
        live=sum(t[4]=="intraday" for t in selected.values())
        calendar=[dict(day=d,status=selected[d][4],rows=selected[d][3],received_at=selected[d][2])
                  if d in selected else dict(day=d,status="missing",rows=None,received_at=None) for d in dates]
        provider="lingxing-mcp"
        if native:
            provider="lingxing-openapi" if native.keys()==selected.keys() else "lingxing-mixed"
            for r in calendar:
                d=r["day"]
                r["term_provider"]="openapi" if d in native else "mcp" if d in selected else None
        result=dict(store_id=shop,stage=ctx["stage"],release_id=ctx["release_id"],published_at=ctx["published"],
                    start_date=start_date,end_date=end_date,ad_type=ad_type,campaign_id=campaign_id,
                    group_id=group_id,search=search,independent_snapshot=True,source=provider,
                    attribution="provider_default",timezone=PT.key,currency="USD",evidence_id=pin,
                    observed_at=observed,after_release=observed>ctx["published"] if observed else None,
                    covered_days=len(selected),closed_days=len(selected)-live,intraday_days=live,
                    expected_days=len(dates),days=calendar,page=page,page_size=page_size,total=0,
                    has_more=False,items=[],status="unavailable" if not selected else
                    "partial" if live or len(selected)<len(dates) else "ready")
        if product is not None:
            if through is not None:
                result["targeted_as_of"]=through.isoformat(timespec="microseconds")
            if group_page:
                from v6_term_group_day import read as source_groups
                result["group_day"]=source_groups(db,ctx,scope,products,selected,result,
                                                 source_groups_day,source_groups_page)
            elif attribution_date is not None:
                from v6_group_attribution import breakdown
                result["group_attribution"]=breakdown(db,ctx,scope,products,selected,result,attribution_date)
            elif compare_group:
                from v6_group_compare import compare
                from v6_compare_totals import summarize
                evidence=compare(db,ctx,profile,dates,products,selected,campaign_id,group_id)
                result["comparison"]=summarize(evidence,result)
            params=dict(prefix=digest(canonical([_TOOL,*scope])),ad=ad_type,store=shop,campaign=campaign_id,
                        group=group_id,search=search,ids=[r[0] for r in selected.values()],dates=list(selected),
                        limit=page_size,offset=(page-1)*page_size,term=term_id)
            return product_terms.lookup(db,result,params,selected,profile,term_id,detail_date,products)
        if filters and product_terms.apply_metric_scope(result,filters):
            if term_id:
                raise HTTPException(404,"缺少完整日报，无法核对该原词。")
            return result
        if not selected:
            if term_id:
                raise HTTPException(404,"当前范围未取得搜索词回执。")
            return dict(result,status="unavailable")
        params=dict(prefix=digest(canonical([_TOOL,*scope])),ad=ad_type,store=shop,campaign=campaign_id,
                    group=group_id,search=search,ids=[r[0] for r in selected.values()],dates=list(selected),
                    limit=page_size,offset=(page-1)*page_size,term=term_id,
                    exact=bool(filters and filters.get("search_mode")=="exact"))
        filtered=_filtered_list(db,params,filters) if filters else None
        if term_id:
            if filtered is not None and not filtered[0][0]:
                raise HTTPException(404,"该筛选范围内未发现此原词。")
            detail=_details(db,result,params,selected,profile,term_id,detail_date)
            if filtered is not None:
                _check(len(filtered)==filtered[0][0]==1 and
                       _term(filtered[0][1:],params["prefix"],profile)==detail["term"])
            return detail
        rows=filtered if filtered is not None else db.execute(_LIST,params).fetchall()
        total=rows[0][0]
        items=[_term(r[1:],params["prefix"],profile) for r in rows if r[1] is not None]
        _check(len(items)==min(page_size,max(0,total-params["offset"]))
               and len({item["term_id"] for item in items})==len(items))
        if not total and result["status"]=="ready":
            result["status"]="empty"
        return dict(result,items=items,total=total,has_more=total>page*page_size)
    except (InvalidEvidence,KeyError,TypeError,ValueError,IndexError,ArithmeticError):
        raise HTTPException(503,"搜索词回执未通过核验，已停止展示。") from None


@router.get("/mcp-terms")
def terms(request:Request,store_id:str,start_date:date,end_date:date,
          release_id:int=Query(gt=0,lt=2**63),ad_type:Literal["ALL","SP","SB","SD"]="ALL",
          campaign_id:str|None=None,group_id:str|None=None,profile_id:str|None=None,
          search:str=Query("",max_length=160),page:int=Query(1,ge=1,le=100000000),
          page_size:int=Query(25,ge=1,le=100),evidence_id:str|None=None,term_id:str|None=None,
          detail_date:date|None=None,search_mode:Literal["contains","exact"]="contains",
          match_type:Literal["ALL","EXACT","PHRASE","BROAD","TARGET"]="ALL",
          traffic:Literal["ALL","CLICKS_NO_ORDERS"]="ALL",include_partial:bool=False,
          spend_min:str|None=None,spend_max:str|None=None,clicks_min:str|None=None,clicks_max:str|None=None,
          orders_min:str|None=None,orders_max:str|None=None,acos_min:str|None=None,acos_max:str|None=None):
    if focus.active() and (ad_type!="SP" or not campaign_id or not group_id):
        raise HTTPException(403,"仅开放已核实的试点 SP 广告组。")
    params=request.query_params
    if (set(params)-_STORE_KEYS or len(params)!=len(params.multi_items()) or
            "include_partial" in params and params["include_partial"] not in ("true","false") or
            any(params[k]!=str(v) for k,v in (("start_date",start_date),("end_date",end_date),
                ("release_id",release_id),("page",page),("page_size",page_size),
                ("detail_date",detail_date)) if k in params)):
        raise HTTPException(422,"请核对搜索词查询参数。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权访问这家店铺。")
    limits=product_terms._parse_bounds(spend_min=spend_min,spend_max=spend_max,clicks_min=clicks_min,
              clicks_max=clicks_max,orders_min=orders_min,orders_max=orders_max,acos_min=acos_min,acos_max=acos_max)
    filters=None
    if (search_mode!="contains" or match_type!="ALL" or traffic!="ALL" or include_partial
            or any(v is not None for v in limits.values())):
        filters=dict(search_mode=search_mode,match_type=match_type,traffic=traffic,
                     include_partial=include_partial,shared="ALL",**limits)
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=current(db,store_id,release_id=release_id)
        return response(read(db,ctx,start_date,end_date,ad_type=ad_type,campaign_id=campaign_id,
                             group_id=group_id,profile_id=profile_id,search=search,page=page,page_size=page_size,
                             evidence_id=evidence_id,term_id=term_id,detail_date=detail_date,filters=filters))


router.include_router(product_terms.router)
