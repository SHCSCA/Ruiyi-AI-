"""Independent daily SB/SBV product allocations and linked whole-campaign receipts.

Linking a creative never assigns spend to a product. Reconciliation compares
all product rows and all campaign rows from the same Pacific calendar day.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from v6_campaigns import ASIN, ID, Options, _membership
import v6_focus as focus
from v6_context import current
from v6_data_routes import public, response
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_mcp_product_routes import (_HASH, _aggregate, _calendar, _conversion_pending, _inventory,
                                   _partial_metrics, _receipt_keys as _brand_keys)
from v6_mcp_terms import _label, _metrics
from v6_metrics import InvalidEvidence, PT, decimal
from v6_read import _release
from v6_release import days, require
from v6_store import canonical, connect, digest


router = APIRouter(prefix="/api/v2/ads")
_KEYS = {"store_id","start_date","end_date","release_id","child_asin","parent_asin",
         "category","unassigned","ad_type","page","page_size","evidence_id","detail_id"}
_FIELDS = {"shared_ads_sb_cost": ("SB","cost"), "shared_ads_sbv_cost": ("SBV","cost"),
           "shared_ads_sb_sales": ("SB","sales"), "shared_ads_sbv_sales": ("SBV","sales")}
_KINDS = {"SB","SBV","MIXED","UNKNOWN"}


def _check(ok):
    require(ok,"invalid_brand_evidence")


def _selected(db,ctx,profile,first,last):
    from v6_mcp_brand import selected
    from v6_partial_brand import with_partial
    from v6_pending_metrics import with_pending
    sealed = selected(db,ctx,profile,first,last)
    measured = with_partial(db,ctx,profile,first,last,sealed)
    return with_pending(db,ctx,profile,first,last,measured,brand=True)


def _sums(picked):
    where = " FILTER (WHERE chosen)" if picked else ""
    return ", ".join(f"CASE WHEN count({k}){where}=count(*){where} THEN sum({k}){where} END"
                     for k in _FIELDS)


def _amounts(seq):
    return {k:decimal(value,k,optional=True) for k,value in zip(_FIELDS,seq,strict=True)}


def _product_days(db, ctx, opts, dates):
    """Preserve the store population; filters affect only the chosen amounts and ASINs."""
    release = _release(db,ctx["store_id"],ctx["scope_id"],ctx["release_id"],dates[0],dates[-1],ctx["stage"])
    _check(release.sid == ctx["sid"])
    predicate,args = _membership(opts,"p")
    if opts.child_asin:
        predicate += " AND p.child_asin=%s"
        args.append(opts.child_asin)
    if opts.parent_asin:
        predicate += " AND p.parent_asin=%s"
        args.append(opts.parent_asin)
    # Pin the small release/date slice first. Joining the whole store and
    # grouping later can re-read the same batch metadata once per ASIN and
    # visit every published day even for a one-day view.
    query = f"""
        WITH facts AS (
            SELECT r.report_date,r.batch_id,b.received_at,totals.*
            FROM v6.sys_release_day r
            JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
            CROSS JOIN LATERAL (
                SELECT count(*) AS population,
                       array_agg(child_asin ORDER BY child_asin) FILTER (WHERE chosen) AS members,
                       {_sums(False)}, {_sums(True)}
                FROM (
                    SELECT p.child_asin,p.captured_at,TRUE {predicate} AS chosen,
                           {','.join('p.'+name for name in _FIELDS)}
                    FROM v6.dwd_product_performance_daily p
                    WHERE p.store_id=r.store_id AND p.scope_id=r.scope_id
                      AND p.batch_id=r.batch_id AND p.report_date=r.report_date
                      AND p.sid=%s AND p.currency_code='USD' AND p.source_scope='asin'
                      AND p.report_date BETWEEN %s AND %s
                ) AS products
                HAVING bool_and((captured_at=b.received_at) IS TRUE)
            ) totals
            WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s
              AND r.report_date BETWEEN %s AND %s AND b.received_at<=b.verified_at AND b.verified_at<=%s
        )
        SELECT * FROM facts ORDER BY report_date"""
    args.extend((ctx["sid"],dates[0],dates[-1],ctx["release_id"],ctx["store_id"],ctx["scope_id"],
                 dates[0],dates[-1],ctx["published"]))
    result = {}
    for day,bid,stamp,n,asins,*values in db.execute(query,tuple(args)):
        members = set(asins or ())
        _check(day not in result and release.batches.get(day)==bid and n>0 and len(members)==len(asins or ())
               and len(members)<=n and all(ASIN.fullmatch(a) for a in members)
               and (not opts.child_asin or not members or members=={opts.child_asin})
               and isinstance(stamp,datetime) and stamp.utcoffset() is not None and stamp<=ctx["published"])
        result[day] = dict(batch=bid,received=stamp,members=members,store=_amounts(values[:4]),
                           allocation=_amounts(values[4:]) if members else None)
    _check(set(result)==set(dates))
    return result


def _campaign_days(db, shop, profile, selected, dates):
    """Read each campaign once, including campaigns with zero or unknown creative ASINs."""
    by_id = _inventory(selected,dates)
    result,seen = defaultdict(dict),set()

    def add(day,cid,name,state,kind,types,asins,n,metrics):
        _check(ID.fullmatch(cid) and cid not in result[day] and kind in _KINDS
               and isinstance(types,(list,tuple)) and all(isinstance(t,str) for t in types)
               and isinstance(asins,(list,tuple)) and all(ASIN.fullmatch(a) for a in asins)
               and all(k is None or isinstance(k,str) for k in (name,state))
               and (n is None or type(n) is int and n>=0))
        result[day][cid] = dict(campaign_name=_label(name,profile),state=_label(state,profile),
                                kind=kind,template_count=n,asins=set(asins),
                                creative_types=sorted({s for t in types if (s:=_label(t,profile))}),
                                metrics=metrics)

    official = {}
    for cap, day in by_id.items():
        entry = selected[day]
        if entry.get("partial"):
            incomplete = 0
            for row in entry["rows"]:
                _check(isinstance(row,(tuple,list)) and len(row)==16)
                metrics = _partial_metrics(row[7:],brand=True)
                incomplete += metrics is None or _conversion_pending(metrics)
                add(day,*row[:7],metrics=metrics)
            _check(0<incomplete<entry["row_count"])
            continue
        if not entry.get("pending"):
            official[cap] = day
            continue
        for entity in entry["entities"]:
            _check(isinstance(entity,(tuple,list)) and len(entity)==7)
            add(day,*entity,metrics=None)
    rows = db.execute("""
        SELECT capture_id,page_no,row_no,campaign_id,campaign_name,state,kind,
               creative_types,creative_asins,template_count,
               impressions,clicks,spends,orders,sales,ad_units,cpc,acos,roas
        FROM lx_source.brand_day_item
        WHERE store_id=%s AND capture_id=ANY(%s::text[])
        ORDER BY capture_id,page_no,row_no""", (shop,sorted(official))) if official else ()
    for cap,page,ordinal,cid,name,state,kind,types,asins,n,*values in rows:
        day = official[cap]
        _check((cap,page,ordinal) not in seen and type(page) is int and page>=1
               and type(ordinal) is int and 2<=ordinal<=201
               and all(values[i] is None or type(values[i]) is int for i in (0,1,3,5)))
        seen.add((cap,page,ordinal))
        add(day,cid,name,state,kind,types,asins,n,_metrics(1,values))
    _check(all(len(result[d])==s["row_count"] for d,s in selected.items()))
    return result


def _sum(values):
    if not values or any(v is None for v in values):
        return None
    with localcontext() as context:
        context.prec = 60
        return sum(values,Decimal(0))


def _combine(records):
    return {key:_sum([r[key] for r in records]) for key in _FIELDS} if records else None


def _store_day(product, reports):
    """An unknown kind blocks only the fields it could affect, even when netting to zero."""
    missing = reports is None
    rows = list((reports or {}).values())
    unsplit = [r["metrics"] for r in rows if r["kind"] in ("MIXED","UNKNOWN")]
    campaign,delta,blocked = {},{},[]
    for key,(kind,field) in _FIELDS.items():
        known = _sum([r["metrics"][field] for r in rows if r["kind"]==kind])
        campaign[key] = known
        if any(v[field] is None or v[field]!=0 for v in unsplit):
            blocked.append(key)
        ready = product[key] is not None and known is not None and key not in blocked
        delta[key] = _sum([product[key],known.copy_negate()]) if ready else None
    return dict(scope="store",product=product,campaign=campaign if rows else None,
                difference=delta if rows else None,blocked_fields=blocked,
                unsplit_campaigns=None if missing else len(unsplit),
                unsplit_cost=_sum([r["cost"] for r in unsplit]),
                unsplit_sales=_sum([r["sales"] for r in unsplit]))


def _store_period(comparisons):
    if any(c["campaign"] is None for c in comparisons):
        return None
    unsplit = [c for c in comparisons if c["unsplit_campaigns"]]
    return dict(scope="store",product=_combine([c["product"] for c in comparisons]),
                campaign=_combine([c["campaign"] for c in comparisons]),
                difference=_combine([c["difference"] for c in comparisons]),
                blocked_fields=sorted({k for c in comparisons for k in c["blocked_fields"]}),
                unsplit_campaigns=sum(c["unsplit_campaigns"] for c in comparisons),
                unsplit_cost=_sum([c["unsplit_cost"] for c in unsplit]),
                unsplit_sales=_sum([c["unsplit_sales"] for c in unsplit]))


def _attributes(entries):
    """Do not convert an unknown or changing format into a specific creative type."""
    if not entries:
        return dict(kind=None,state=None,template_count=None,creative_types=[],
                    product_count=None,matched_product_count=None,shared=None)
    records = list(entries.values())
    kinds = {r["kind"] for r in records}
    products = {a for r in records for a in r["asins"]}
    latest = entries[max(entries)]
    return dict(kind=next(iter(kinds)) if len(kinds)==1 else "MIXED",state=latest["state"],
                template_count=latest["template_count"],
                creative_types=sorted({t for r in records for t in r["creative_types"]}),
                product_count=len(products),shared=len(products)>1,
                matched_product_count=len({a for r in records for a in r["included"]}))


def _rank(item):
    cost = item["metrics"]["cost"] if item["metrics"] is not None else None
    return (cost is None, cost.copy_negate() if cost is not None else 0, item["campaign_id"])


def _review_card(scope,day,product,originals,packets):
    """Report a fully replayed disagreement separately from valid day totals."""
    from lx_contract import strict_loads
    from v6_brand_dispute import _result
    from v6_brand_group_review import _trace

    amount=_sum([product["store"][name] for name in ("shared_ads_sb_cost","shared_ads_sbv_cost")])
    if amount is None:
        return None
    report=_result(scope,day,amount,originals)
    trace=_trace(scope,day,originals,packets)
    if (report["independent_match"] or not trace["different"] or trace["campaign_only"]
            or trace["group_only"] or trace["incomplete"]):
        return None
    # A list of specific activities can explain a store discrepancy only if
    # every mandatory header delta was accounted for, even when opposite
    # discrepancies happen to net to zero.
    for name in ("impressions","clicks","spends","sales","orders"):
        totals=report["metrics"][name]
        _check(totals["difference"] is not None and
               totals["difference"]==_sum([x["differences"].get(name,0) for x in trace["different"]]))
    index={str(row["campaign_id"]):row for _,_,raw in originals[:-1]
           for row in strict_loads(raw)["data"]["data"][1:]}
    _check(trace["campaign_count"]==report["campaign_rows"]==len(index)==
           trace["matched"]+len(trace["different"]))
    items=[]
    for change in trace["different"]:
        cid=change["campaign_id"]
        row=index[cid]
        items.append(dict(campaign_id=cid,campaign_name=_label(row.get("name"),scope[2]) or "名称未提供",
                         group_ids=change["group_ids"],
                         linked=bool(product["members"] & set(row.get("creative_asins") or ())),
                         metrics={k:dict(campaign=change["campaign"][k],group=change["groups"][k])
                                  for k in report["metrics"]}))
    items.sort(key=lambda item:(not item["linked"],
               -abs(item["metrics"]["spends"]["campaign"]-item["metrics"]["spends"]["group"]),
               item["campaign_id"]))
    return dict(day=day,checked_at=trace["received_at"],product_spend=amount,
                campaign_count=trace["campaign_count"],group_count=trace["group_count"],
                matched=trace["matched"],different_count=len(items),items=items,
                metrics={k:dict(campaign=v["campaign"],group=v["group"]) for k,v in report["metrics"].items()})


def _held_reviews(db,scope,products,missing):
    """Only read previously archived evidence. No collection on an operator request."""
    from v6_brand_dispute import KIND,CAUSE,_saved
    from v6_brand_group_review import KIND as GROUP_KIND,_key,_stored
    from v6_gap_attempts import latest
    if not missing or db.execute("""SELECT to_regclass('lx_source.report_recovery_attempt') IS NOT NULL
                  AND to_regclass('lx_source.receipt') IS NOT NULL""").fetchone()!=(True,):
        return {}
    ledger=latest(db,scope,min(missing),max(missing))
    held={d for (d,k),e in ledger.items() if d in missing and k=="brand"
          and e["state"]=="held" and e["reason"]==CAUSE}
    if not held:
        return {}
    archived=db.execute("""SELECT DISTINCT r.attrs->>'day',r.attrs->>'product_batch' FROM lx_source.receipt r
        WHERE r.store_id=%s AND r.origin='lingxing-mcp' AND r.attrs->>'kind'=%s
          AND r.attrs->>'day'=ANY(%s::text[]) AND EXISTS (
             SELECT 1 FROM lx_source.receipt g WHERE g.store_id=r.store_id AND g.origin=r.origin
               AND g.attrs->>'kind'=%s AND g.attrs->>'day'=r.attrs->>'day')""",
        (scope[0],KIND,[str(d) for d in held],GROUP_KIND)).fetchall()
    result={}
    for value,batch in archived:
        day=date.fromisoformat(value)
        _check(day in held and day not in result)
        product=products[day]
        if product["batch"]!=batch:
            continue
        originals=_saved(db,scope,day,batch)
        _check(bool(originals))
        packets=_stored(db,scope,day,_key(scope,day,originals))
        _check(bool(packets))
        card=_review_card(scope,day,product,originals,packets)
        if card:
            result[day]=card
    return result



def _read(db, ctx, dates, opts, page, page_size, evidence_id, detail_id):
    if focus.active():
        raise HTTPException(403,"试点范围暂不开放整店品牌分摊核对。")
    shop,sid,profile = bound(db)
    require((shop,sid)==(ctx["store_id"],ctx["sid"]) and shop.lower()==STORE
            and ctx["stage"]=="preview","store_not_authorized")
    products = _product_days(db,ctx,opts,dates)
    selected = _selected(db,ctx,profile,dates[0],dates[-1])
    reports = _campaign_days(db,shop,profile,selected,dates)
    missing=set(dates)-set(selected)
    reviews=_held_reviews(db,(shop,sid,profile),products,missing) if missing else {}
    pin = digest(canonical(["brand-allocations/2",shop,sid,profile,ctx["release_id"],ctx["stage"],
        opts.child_asin,opts.parent_asin,opts.unassigned,opts.category,page_size,
        [(str(day),v["batch"],v["received"].isoformat(),sorted(v["members"]),v["allocation"],v["store"])
         for day,v in sorted(products.items())],
        _brand_keys(selected),public(reviews)]))
    if evidence_id and evidence_id!=pin:
        raise HTTPException(409,"品牌日报或商品关联已更新，请重新查询。")

    matched,counts,exposures,conversions = defaultdict(dict),Counter(),Counter(),Counter()
    partial = {day for day,entry in selected.items() if entry.get("partial")}
    for day in dates:
        for cid,row in reports.get(day,{}).items():
            overlap = products[day]["members"] & row["asins"]
            if overlap:
                matched[cid][day] = dict(row,included=overlap)
                counts[day] += 1
                if day in partial and row["metrics"] is None:
                    exposures[day] += 1
                elif day in partial and _conversion_pending(row["metrics"]):
                    conversions[day] += 1
    calendar = _calendar(dates,selected,counts,ctx["published"],conversions=conversions)
    for card in calendar:
        day = card["day"]
        p = products[day]
        if day in reviews:
            _check(card["status"]=="missing")
            card["held_review"]=reviews[day]
        # Product allocation is pinned independently of the brand report.
        # Identity alone never qualifies a store-wide financial comparison.
        unavailable = card["status"]=="pending" or day in partial
        card.update(allocation=p["allocation"],product_count=len(p["members"]),product_received_at=p["received"],
                    exposure_only_rows=exposures[day],
                    store_comparison=_store_day(p["store"],None if unavailable else reports.get(day)))
    live = sum(c["status"]=="intraday" for c in calendar)
    pending = sum(c["status"]=="pending" for c in calendar)
    closed = len(selected)-live-pending
    status = ("unavailable" if not selected else "partial" if closed<len(dates) else
              "ready" if matched else "empty")
    allocation = [d["allocation"] for d in calendar if d["allocation"] is not None]
    comparison = (_store_period([d["store_comparison"] for d in calendar])
                  if closed==len(dates) and ctx["closed_through"] and dates[-1]<=ctx["closed_through"] else None)
    items = []
    for cid,entries in matched.items():
        waiting = sum(row["metrics"] is None for row in entries.values())
        exposure_only = sum(day in partial and row["metrics"] is None for day,row in entries.items())
        missing = sum(day in partial and _conversion_pending(row["metrics"]) for day,row in entries.items())
        items.append(dict(id=digest(canonical([pin,cid])),scope="campaign",campaign_id=cid,
                          campaign_name=entries[max(entries)]["campaign_name"],observed_days=len(entries),
                          pending_days=waiting,pending_rows=waiting,exposure_only_days=exposure_only,
                          conversion_pending_days=missing,conversion_pending_rows=missing,
                          source_rows=len(entries),first_observed=min(entries),last_observed=max(entries),
                          metrics=_aggregate([row["metrics"] for row in entries.values()]),**_attributes(entries)))
    items.sort(key=_rank)
    total = len(items)
    offset = (page-1)*page_size
    items = items[offset:offset+page_size]
    if detail_id:
        items = [row for row in items if row["id"]==detail_id]
        if not items:
            raise HTTPException(404,"当前页没有对应的活动。")
        item = items[0]
        entries = matched[item["campaign_id"]]
        item["days"] = _calendar(dates,selected,Counter({day:1 for day in entries}),ctx["published"])
        for card in item["days"]:
            day = card["day"]
            record = entries.get(day)
            zero_only = day in partial and record is not None and record["metrics"] is None
            card.update(metrics=record["metrics"] if record else None,
                        conversion_pending_rows=int(day in partial and record is not None
                                                    and _conversion_pending(record["metrics"])),
                        exposure_only_rows=int(zero_only),
                        **_attributes({day:record} if record else {}))
    observed = max((s["last_seen"] for s in selected.values()),default=None)
    return dict(store_id=shop,release_id=ctx["release_id"],stage=ctx["stage"],published_at=ctx["published"],
                start_date=dates[0],end_date=dates[-1],timezone=PT.key,currency="USD",
                source="lingxing-mcp",attribution="provider_default",ad_type="SB",independent_snapshot=True,
                child_asin=opts.child_asin,parent_asin=opts.parent_asin,category=opts.category,
                unassigned=opts.unassigned,observed_at=observed,after_release=observed>ctx["published"] if observed else None,
                evidence_id=pin,status=status,expected_days=len(dates),covered_days=len(selected),matched_days=len(counts),
                intraday_days=live,pending_days=pending,partial_days=len(partial),
                closed_days=closed,days=calendar,page=page,page_size=page_size,total=total,
                has_more=total>page*page_size,detail_id=detail_id,items=items,allocation_days=len(allocation),
                allocation=_combine(allocation),store_comparison=comparison)


@router.get("/brand-allocation")
def brand_allocation(request: Request, store_id: str, start_date: date, end_date: date,
                     release_id: int=Query(gt=0,lt=2**63), ad_type: Literal["SB"]="SB",
                     child_asin: str|None=None, parent_asin: str|None=None, unassigned: bool=False,
                     category: Literal["ALL","shower","faucet","tub","unclassified"]="ALL",
                     page: int=Query(1,ge=1,le=100000000), page_size: int=Query(20,ge=1,le=100),
                     evidence_id: str|None=None, detail_id: str|None=None):
    if focus.active():
        raise HTTPException(403,"试点范围暂不开放整店品牌分摊核对。")
    params = request.query_params
    if (set(params)-_KEYS or len(params)!=len(params.multi_items()) or not (child_asin or parent_asin)
            or parent_asin and unassigned
            or any(v is not None and not ASIN.fullmatch(v.upper()) for v in (child_asin,parent_asin))
            or any(v is not None and not _HASH.fullmatch(v) for v in (evidence_id,detail_id))
            or (page>1 or detail_id) and not evidence_id or not 0<=(end_date-start_date).days<365
            or any(k in params and params[k]!=str(v) for k,v in (("page",page),("page_size",page_size),
                ("start_date",start_date),("end_date",end_date),("release_id",release_id)))):
        raise HTTPException(422,"请核对品牌广告的商品、日期和分页范围。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权读取这家店铺。")
    opts = Options(child_asin=child_asin and child_asin.upper(),parent_asin=parent_asin and parent_asin.upper(),
                   category=category,unassigned=unassigned)
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if db.info.dbname!=DATABASE:
            raise HTTPException(503,"品牌广告日报尚未就绪。")
        ctx = current(db,store_id,release_id=release_id)
        if not ctx["first"]<=start_date<=end_date<=ctx["last"]:
            raise HTTPException(422,"日期超出当前商品版本范围。")
        try:
            return response(_read(db,ctx,days(start_date,end_date),opts,page,page_size,evidence_id,detail_id))
        except (InvalidEvidence,KeyError,TypeError,ValueError,IndexError,ArithmeticError) as error:
            if isinstance(error,InvalidEvidence) and str(error)=="store_not_authorized":
                raise HTTPException(403,"广告范围不匹配。") from None
            raise HTTPException(503,"品牌广告日报未通过核验，已停止展示。") from None
