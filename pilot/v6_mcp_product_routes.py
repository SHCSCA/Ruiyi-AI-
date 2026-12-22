"""Product-scoped SP daily evidence, independent of OpenAPI attribution windows.

Only a checked MCP observation joined to its child on the release's business
day contributes known amounts. Configuration provides navigation and labels,
never metrics, historical budget inference or a replacement for a missing day.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
import json
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

import v6_campaigns as campaigns
import v6_focus as focus
import v6_sp_filters as filtering
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_mcp_terms import _label, _metrics
from v6_metrics import InvalidEvidence, PT, bounds, decimal
from v6_release import days, require
from v6_store import canonical, connect, digest

router = APIRouter(prefix="/api/v2/ads")
_PATH = "/product-performance-evidence"
_KEYS = frozenset({"store_id", "release_id", "start_date", "end_date", "profile_id", "ad_type",
                   "child_asin", "parent_asin", "category", "unassigned", "level", "campaign_id",
                   "ad_group_id", "page", "page_size", "evidence_id", "detail_id",
                   "targeted_as_of","selection_id","export","review_days"}) | filtering.KEYS
_HASH = re.compile(r"[a-f0-9]{64}")
_FIELDS = ("impressions", "clicks", "cost", "orders", "sales", "units")


def _check(ok):
    require(ok, "invalid_product_day_evidence")


def _selected(db, ctx, profile, first, last):
    from v6_mcp_product import selected
    from v6_partial_product import with_partial
    from v6_pending_metrics import with_pending
    sealed = selected(db, ctx, profile, first, last)
    measured = with_partial(db, ctx, profile, first, last, sealed)
    return with_pending(db, ctx, profile, first, last, measured)


def _product_reports(db,ctx,scope,dates,members):
    """A verified account day takes precedence before any product-specific query."""
    from itertools import groupby
    from v6_group_sources import enabled
    shop,_,profile=scope
    primary,rows,amounts={},{},{}
    if enabled(ctx):
        from v6_native_product import build
        primary,rows,amounts=build(db,ctx,scope,dates,members)
        _check(primary.keys()<=set(dates) and all(e.get("openapi") is True for e in primary.values()))
    selected={}
    for covered,part in groupby(dates,key=primary.__contains__):
        if covered:
            continue
        span=list(part)
        extra=_selected(db,ctx,profile,span[0],span[-1])
        _check(extra.keys()<=set(span))
        selected.update(extra)
    every=dict(sorted((selected|primary).items()))
    inventory=_inventory(every,dates)
    facts,costs=_facts(db,shop,profile,selected,{k:v for k,v in inventory.items() if v in selected},members)
    _check(not (costs.keys() & amounts.keys()))
    costs.update(amounts)
    for day,cid,gid,cname,gname,metrics in rows:
        _check(day in primary and metrics is not None)
        # #6 has amount and traffic columns. Do not call derived ratios source fields.
        numbers=_metrics(1, [metrics[k] for k in _FIELDS]+[None]*3,derived=True)
        facts.append((day,cid,gid,cname,gname,numbers))
    return every,facts,costs


def _members(db, ctx, options, first, last):
    """A missing product record cannot prove an unassigned parent."""
    tables = focus.tables(ctx)
    predicates, args = campaigns._membership(options, "p")
    if options.child_asin:
        predicates += " AND p.child_asin=%s"
        args.append(options.child_asin)
    if options.parent_asin:
        predicates += " AND p.parent_asin=%s"
        args.append(options.parent_asin)
    query = f"""
        SELECT p.report_date,p.child_asin,p.parent_asin,p.batch_id,p.ads_sp_cost,b.received_at,
               (b.state='checked' AND b.sid=p.sid AND b.currency='USD' AND {focus.product_test(ctx,"b")}
                AND b.issues->'blocking'='[]'::jsonb AND b.expected_rows=b.received_rows AND b.received_rows>0
                AND b.first_day=r.report_date AND b.last_day=r.report_date
                AND b.received_at=p.captured_at AND b.received_at<=b.verified_at
                AND b.verified_at<=%s) IS TRUE AS verified
        FROM {tables.days} r JOIN {tables.day_facts} p
          USING(store_id,scope_id,batch_id,report_date)
        LEFT JOIN {tables.batches} b USING(store_id,scope_id,batch_id)
        WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s AND p.sid=%s
          AND p.currency_code='USD' AND p.source_scope='asin'
          AND r.report_date BETWEEN %s AND %s
          AND p.report_date BETWEEN %s AND %s {predicates}"""
    if ctx.get("release_kind")=="focus" and (last-first).days>=7:
        # Bind the publication and validate a batch once per day. Joining
        # focus_batch after the lateral child expansion can repeat the entire
        # archive lookup for every child, exhausting the host query timeout.
        # Short periods already have a selective batch lookup. Keep it so that
        # transaction-time rechecks never materialize the rest of the year.
        query=f"""
            WITH checked AS MATERIALIZED (
                SELECT r.*,b.received_at,b.sid,
                       (b.state='checked' AND b.currency='USD' AND {focus.product_test(ctx,"b")}
                        AND b.issues->'blocking'='[]'::jsonb AND b.expected_rows=b.received_rows
                        AND b.received_rows=28 AND b.first_day=r.report_date AND b.last_day=r.report_date
                        AND b.received_at<=b.verified_at AND b.verified_at<=%s) IS TRUE AS valid
                FROM {tables.days} r LEFT JOIN {tables.batches} b USING(store_id,scope_id,batch_id)
                WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s
            )
            SELECT p.report_date,p.child_asin,p.parent_asin,p.batch_id,p.ads_sp_cost,r.received_at,
                   (r.valid AND p.sid=r.sid AND r.received_at=p.captured_at) IS TRUE
            FROM checked r JOIN {tables.day_facts} p USING(store_id,scope_id,batch_id,report_date)
            WHERE p.sid=%s AND p.currency_code='USD' AND p.source_scope='asin'
              AND r.report_date BETWEEN %s AND %s AND p.report_date BETWEEN %s AND %s {predicates}"""
    members,prices = {},{}
    for day,child,parent,bid,cost,at,verified in db.execute(query, (ctx["published"],ctx["release_id"],
                              ctx["store_id"],ctx["scope_id"],ctx["sid"],first,last,first,last,*args)):
        _check(first <= day <= last and (day, child) not in members and campaigns.ASIN.fullmatch(child)
               and (parent is None or campaigns.ASIN.fullmatch(parent))
               and verified is True and ctx["batches"].get(day)==bid
               and isinstance(at,datetime) and at.utcoffset() is not None and bounds(day)[0]<=at<=ctx["published"]
               and campaigns._matches(options, child, parent))
        members[day, child] = parent
        prices[day,child] = (bid,at,decimal(cost,"ads_sp_cost",optional=True))
    return members,prices


def _inventory(selected, dates):
    by_id = {}
    valid = set(dates)
    for day, entry in selected.items():
        cap, n = entry["capture_id"], entry["row_count"]
        first, last = entry["first_seen"], entry["last_seen"]
        pending, partial = entry.get("pending", False), entry.get("partial", False)
        _check(day in valid and _HASH.fullmatch(cap) and cap not in by_id
               and _HASH.fullmatch(entry["manifest_sha256"]) and type(n) is int and n >= 0
               and type(pending) is bool and type(partial) is bool
               and (not pending or (n>0 and isinstance(entry["entities"], (list,tuple))
                                    and len(entry["entities"])==n))
               and all(isinstance(t, datetime) and t.utcoffset() is not None for t in (first,last))
               and bounds(day)[0] <= first <= last
               and first.astimezone(PT).date() == last.astimezone(PT).date())
        if partial:
            _check(not pending and last.astimezone(PT).date()==day and n>1
                   and isinstance(entry["rows"],(list,tuple)) and len(entry["rows"])==n)
        by_id[cap] = day
    return by_id


def _receipt_keys(selected):
    # A pending observation and its eventual numeric receipt must never be
    # interchangeable across pages, even when the membership stayed constant.
    # Keep the original five-element evidence key for sealed receipts.
    result = []
    for day,entry in sorted(selected.items()):
        key = (str(day),entry["capture_id"],entry["manifest_sha256"],
               entry["row_count"],entry["last_seen"].isoformat())
        if entry.get("pending"):
            # Identity arrays are strings, integers and nulls only.
            links = json.dumps(entry["entities"],ensure_ascii=False,separators=(",",":"),allow_nan=False)
            key += ("pending",digest(links))
        elif entry.get("partial"):
            # Pin even unlinked rows. An updated provisional observation
            # cannot be mixed with a previous page or detail.
            key += ("partial",entry["first_seen"].isoformat(),digest(canonical(entry["rows"])))
        result.append(key)
    return result


def _partial_metrics(values, *, brand=False, targeted=False):
    # Both projected formats put sales before orders. A missing conversion
    # set is admissible only after three explicit numeric traffic/spend zeros.
    from v6_mcp_product import is_conversion_pending,is_historical_gap
    impressions,clicks,spends,sales,orders,units,cpc,acos,roas = values
    if targeted and not brand and is_historical_gap(values):
        return _metrics(1,(None,clicks,spends,None,None,None,None,None,None))
    _check(type(impressions) is int and impressions>=0)
    if brand and impressions==0 and all(v is None for v in values[1:]):
        return None
    _check(type(clicks) is int and clicks>=0 and type(spends) in (int,Decimal))
    if not is_conversion_pending(values):
        _check(type(orders) is int and orders>=0 and sales is not None
               and (brand and units is None or type(units) is int and units>=0))
    return _metrics(1,(impressions,clicks,spends,orders,sales,units,cpc,acos,roas))


def _conversion_pending(metrics):
    """Only used for validated partial rows, never to reclassify a sealed null."""
    return metrics is not None and metrics["sales"] is None


def _provisional_rows(selected, profile, members, costs):
    result = []
    for day,entry in sorted(selected.items()):
        partial = entry.get("partial")
        if not partial and not entry.get("pending"):
            continue
        seen = set()
        waiting = 0
        for entity in (entry["rows"] if partial else entry["entities"]):
            _check(isinstance(entity,(tuple,list)) and len(entity)==(18 if partial else 9))
            channel,cid,gid,ad_id,child,sku,cname,gname,state = entity[:9]
            _check(channel=="SP" and all(campaigns.ID.fullmatch(x) for x in (cid,gid,ad_id))
                   and ad_id not in seen and (child is None or campaigns.ASIN.fullmatch(child))
                   and all(v is None or isinstance(v,str) for v in (sku,cname,gname,state)))
            seen.add(ad_id)
            metrics = _partial_metrics(entity[9:]) if partial else None
            waiting += _conversion_pending(metrics)
            if child is not None and (day,child) in members:
                if metrics is not None:
                    costs[day,child].append(("partial",ad_id,cid,gid,metrics["cost"]))
                result.append((day,cid,gid,_label(cname,profile),_label(gname,profile),metrics))
        if partial:
            _check(0<waiting<entry["row_count"])
    return result


def _facts(db, shop, profile, selected, by_id, members):
    # Form exact pairs, never a cross-product of all days with all matching
    # children. Multiple SKU/ad rows remain distinct even for one child-day.
    costs = defaultdict(list)
    result = _provisional_rows(selected,profile,members,costs)
    pairs = sorted((selected[day]["capture_id"], child) for day, child in members
                   if day in selected and not selected[day].get("pending") and not selected[day].get("partial")
                   and selected[day]["row_count"])
    if not pairs:
        return result,costs
    rows = db.execute("""
        SELECT i.capture_id,i.page_no,i.row_no,i.child_asin,
               i.campaign_id,i.group_id,i.campaign_name,i.group_name,
               i.impressions,i.clicks,i.spends,i.orders,i.sales,i.ad_units,i.cpc,i.acos,i.roas
        FROM unnest(%s::text[],%s::text[]) AS d(capture_id,child_asin)
        JOIN lx_source.product_day_item i USING(capture_id,child_asin)
        WHERE i.store_id=%s AND i.ad_type='SP' AND i.child_asin IS NOT NULL
        ORDER BY i.capture_id,i.page_no,i.row_no""",
        ([cap for cap, _ in pairs], [child for _, child in pairs], shop))
    seen, totals = set(), Counter()
    for cap, page, row, child, cid, gid, cname, gname, *values in rows:
        day = by_id[cap]
        totals[day] += 1
        _check(not selected[day].get("pending") and not selected[day].get("partial")
               and (day, child) in members and (cap, page, row) not in seen
               and type(page) is int and page > 0 and type(row) is int and 2 <= row <= 1001
               and totals[day] <= selected[day]["row_count"]
               and campaigns.ID.fullmatch(cid) and campaigns.ID.fullmatch(gid)
               and all(values[i] is None or type(values[i]) is int for i in (0, 1, 3, 5)))
        seen.add((cap, page, row))
        metrics=_metrics(1,values)
        costs[day,child].append((page,row,cid,gid,metrics["cost"]))
        result.append((day,cid,gid,_label(cname,profile),_label(gname,profile),metrics))
    return result,costs


def _include_targeted(db,ctx,profile,selected,members,prices,facts,costs,*,through=None):
    """Only the product evidence route can consume a child-specific receipt.

    Do not mutate the account selector or use these rows for group ownership.
    Keep every member in the denominator, including zero-spend siblings.
    """
    if not focus.independent() or ctx.get("release_kind")!="focus":
        return selected
    from v6_focus_sp_receipt import supplement
    children=supplement(db,ctx,profile,selected,members,prices,through=through)
    combined=dict(selected)
    grouped=defaultdict(list)
    for (day,child),(pages,head,ids) in sorted(children.items()):
        _check(day not in selected and (day,child) in members and (day,child) not in costs
               and pages and len(ids)==len(pages))
        grouped[day].append((child,pages,ids))
    for day,records in grouped.items():
        seen=set()
        times=[]
        trace=[]
        for child,pages,ids in records:
            trace.append((child,ids))
            for at,_,_,items in pages:
                times.append(at)
                for row in items:
                    channel,cid,gid,ad_id,asin,_,cname,gname,_=row[:9]
                    _check(channel=="SP" and asin==child and ad_id not in seen)
                    seen.add(ad_id)
                    values=_partial_metrics(row[9:],targeted=True)
                    _check(values and values["cost"] is not None)
                    costs[day,child].append(("targeted",ad_id,cid,gid,values["cost"]))
                    facts.append((day,cid,gid,_label(cname,profile),_label(gname,profile),values))
        _check(seen and times)
        key=digest(canonical(["focused-sp/1",str(day),trace]))
        combined[day]=dict(capture_id=key,manifest_sha256=key,row_count=len(seen),
                           first_seen=min(times),last_seen=max(times),targeted_children=len(records))
    return combined


def _spend_checks(dates,selected,prices,costs,*,subsets=None):
    """Compare the full product scope before filtering by campaign or group.

    Multiple ads for a child share one product total. A missing ad row cannot
    prove zero spend. Opposing child differences must not cancel the warning.
    """
    def strict_sum(values):
        return sum(values,Decimal(0)) if values and None not in values else None

    check={}
    population=defaultdict(list)
    for (day,child),(_,at,value) in prices.items():
        population[day].append((child,at,value))
    _check(set(costs)<=set(prices))
    with localcontext() as dec:
        dec.prec=60
        for day in dates:
            entry=selected.get(day)
            roster=population[day]
            stamps={at for _,at,_ in roster}
            _check(len(stamps)<=1)
            left,right=[],[]
            hits=compared=different=0
            for child,_,cost in roster:
                lines=costs.get((day,child),())
                amount=strict_sum([line[-1] for line in lines])
                hits+=bool(lines)
                left.append(cost)
                right.append(amount)
                if cost is not None and amount is not None:
                    compared+=1
                    different+=int(cost!=amount)
            _check(not hits or (entry and not entry.get("pending") and entry["row_count"]>0))
            status=("missing" if not entry else "pending" if entry.get("pending") else
                    "no_match" if not hits else "incomplete" if compared!=len(roster) else
                    "different" if different else "matched")
            product,report=strict_sum(left),strict_sum(right)
            if subsets is not None and status=="incomplete" and compared:
                pairs=[(a,b) for a,b in zip(left,right,strict=True) if a is not None and b is not None]
                a,b=(sum(parts,Decimal(0)) for parts in zip(*pairs))
                subsets[day]=dict(product_cost=a,report_cost=b,difference=a-b)
            diff=product-report if status in ("matched","different") else None
            check[day]=dict(scope="product",status=status,children=len(roster),compared_children=compared,
                            different_children=different,product_cost=product,report_cost=report,
                            difference=diff,product_received_at=next(iter(stamps),None))
    return check


def _configurations(db, ctx, options, first, last, members):
    """Only SP product-ad links observed on an included business day qualify."""
    if not members:
        return {}, {}
    sources = campaigns.snapshots(db, ctx, options, endpoint_ids={48,49,50})
    profile = options.profile_id
    source = sources.get((profile,50,""))
    if not source or source.state != "captured" or not any(
            first <= t.astimezone(PT).date() <= last for t in campaigns._page_times(source)):
        return {}, {}
    candidates = sorted({child for _, child in members})
    from v6_settings_reuse import sql as settings_read
    sql, args = campaigns._config_sql(campaigns._selectors(sources,{50}), options)
    sql=settings_read(db,sql)
    rows = db.execute(sql + """
        SELECT cid,gid,r->'asin',page_no,row_no FROM items
        WHERE r->>'asin'=ANY(%s::text[]) OR
              (jsonb_typeof(r->'asin')='array' AND (r->'asin') ?| %s::text[])""",
        (*args, candidates, candidates))
    links = defaultdict(set)
    for cid, gid, raw, page, row in rows:
        if not campaigns.ID.fullmatch(cid or "") or not campaigns.ID.fullmatch(gid or ""):
            continue
        for child, parent, observed in campaigns._product_links(
                source, {"asin":raw}, (page,row), first, last, members, options):
            if (observed,child) in members and members[observed,child] == parent:
                links[cid,gid].add((str(observed),child))
    if not links:
        return {}, {}
    # Do not read wide target/negative snapshots or allow a snapshot from a
    # different day to supply the state for a dated product link.
    selected = campaigns._selectors(sources, {48,49})
    details = {}
    if selected:
        cids = sorted({cid for cid,_ in links})
        sql, args = campaigns._config_sql(selected, options, cids)
        sql=settings_read(db,sql)
        rows = db.execute(sql + """
            SELECT endpoint,cid,gid,r->>'name',r->>'state',page_no,row_no FROM items""", tuple(args))
        for endpoint, cid, gid, name, state, page, row in rows:
            stamp = campaigns._object_time(sources[profile,endpoint,""], (page,row))[0]
            observed = stamp.astimezone(PT).date()
            if first <= observed <= last:
                key = (cid, gid if endpoint==49 else None, str(observed))
                value = (_label(name,profile),_label(state,profile))
                details[key] = value if key not in details else None
    return links, details


def _aggregate(metrics):
    # None marks identity-only observations. A confirmed row containing a
    # nullable measure still makes that measure unknown in the aggregate.
    metrics = [m for m in metrics if m is not None]
    if not metrics:
        return None
    if len(metrics)==1:
        return metrics[0]
    with localcontext() as context:
        context.prec = 60
        sums = [sum((m[k] for m in metrics), Decimal(0))
                if all(m[k] is not None for m in metrics) else None for k in _FIELDS]
        return _metrics(len(metrics), [*sums, None, None, None])


def _calendar(dates, inventory, counts, published, details=None, *, conversions=None):
    result = []
    native=any(row.get("openapi") for row in inventory.values())
    for day in dates:
        cap = inventory.get(day)
        stamp = cap["last_seen"] if cap else None
        n = counts[day] if cap else None
        status = ("missing" if not cap else "pending" if cap.get("pending") else
                  "intraday" if stamp.astimezone(PT).date()==day else
                  "empty" if not cap["row_count"] else "ready" if n else "no_record")
        partial = bool(cap and cap.get("partial"))
        item = dict(day=day,status=status,received_at=stamp,source_rows=n,partial_report=partial,
                    conversion_pending_rows=conversions[day] if conversions is not None else 0,
                    after_release=stamp>published if stamp else None)
        if cap and cap.get("targeted_children"):
            item["targeted_children"]=cap["targeted_children"]
        if native:
            item["report_provider"]=("openapi" if cap.get("openapi") else "mcp") if cap else None
        if details is not None:
            lines = details.get(day, [])
            item["metrics"] = None if status=="pending" else _aggregate(lines)
            if partial or (cap and cap.get("targeted_children")):
                item["conversion_pending_rows"] = sum(map(_conversion_pending,lines))
        result.append(item)
    return result


def _selection(items,filters,group_index,pin,level,options,closed,expected,selection_id):
    for item in items:
        item["period_status"]=filtering.classify(item,closed,expected)
    matching=filtering.apply(items,filters,group_index)
    sid=digest(canonical(["sp-filter/1",pin,level,options.campaign_id,options.ad_group_id,
                          filters,[r["id"] for r in matching]]))
    if selection_id and sid!=selection_id:
        raise HTTPException(409,"筛选条件或日报范围已变化，请重新查询。")
    measured=[r["metrics"] for r in matching if r["metrics"] is not None]
    with localcontext() as dec:
        dec.prec=70
        cost=(sum((m["cost"] for m in measured),Decimal(0))
              if measured and all(m["cost"] is not None for m in measured) else None)
    totals={k:sum(r[k] for r in matching) for k in
            ("source_rows","pending_rows","conversion_pending_rows")}
    totals.update(cost=cost,priced_items=len(measured))
    return matching,dict(filters=filters,unfiltered_total=len(items),selection_id=sid,selection_totals=totals)


def _cutoff(db,requested,evidence_id,*,from_review=False):
    if requested is None:
        return None
    now=db.execute("SELECT transaction_timestamp()").fetchone()[0].astimezone(timezone.utc)
    if requested=="latest" and not evidence_id:
        return now
    if (evidence_id or from_review) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00",requested):
        try:
            at=datetime.fromisoformat(requested)
            if at<=now:
                return at
        except ValueError:
            pass
    raise HTTPException(422,"定向回执时点无效，请重新读取日报。")


def _read(db, ctx, dates, level, options, page, page_size, evidence_id, detail_id,*,
          filters=None,selection_id=None,through=None,export=False,review_days=False):
    campaigns.require_focus_product(options.parent_asin,options.child_asin,options.unassigned)
    shop, sid, profile = bound(db)
    require((shop, sid)==(ctx["store_id"],ctx["sid"]) and shop.lower()==STORE
            and ctx["stage"]=="preview","store_not_authorized")
    if options.profile_id and profile != options.profile_id:
        raise HTTPException(403,"广告范围不匹配。")
    filters=filters or {}
    if "keyword" in filters and _label(filters["keyword"],profile)!=filters["keyword"]:
        raise HTTPException(422,"请使用当前商品相关的活动名、广告组名或 ID。")
    cutoff=through.isoformat(timespec="microseconds") if through is not None else None
    # Read the whole selected product before projecting a campaign, group,
    # page or date drill. One proof permits movement between these levels.
    scope = campaigns.Options(ad_type="SP",profile_id=profile,parent_asin=options.parent_asin,
                              child_asin=options.child_asin,category=options.category,unassigned=options.unassigned)
    first,last = dates[0],dates[-1]
    members,prices = _members(db,ctx,scope,first,last)
    selected,facts,costs = _product_reports(db,ctx,(shop,sid,profile),dates,members)
    selected = _include_targeted(db,ctx,profile,selected,members,prices,facts,costs,through=through)
    subsets = {}
    checks = _spend_checks(dates,selected,prices,costs,subsets=subsets)
    links, labels = _configurations(db,ctx,scope,first,last,members)
    pin = digest(canonical(["mcp-sp-product/4",shop,sid,profile,ctx["release_id"],ctx["stage"],cutoff,
        str(first),str(last),scope.parent_asin,scope.child_asin,scope.unassigned,scope.category,page_size,
        _receipt_keys(selected),
        [(str(day),child,members[day,child],bid,stamp.isoformat(),cost,costs.get((day,child),()))
         for (day,child),(bid,stamp,cost) in sorted(prices.items())],
        [(cid,gid,sorted(values)) for (cid,gid),values in sorted(links.items())],
        sorted([(cid,gid or "",day,value) for (cid,gid,day),value in labels.items()]),
        [(str(d),cid,gid,cname,gname,values) for d,cid,gid,cname,gname,values in facts]]))
    if evidence_id and pin != evidence_id:
        raise HTTPException(409,"报表、配置或商品归属已更新，请从该商品重新查询。")

    def matches(cid,gid):
        return ((not options.campaign_id or options.campaign_id==cid) and
                (not options.ad_group_id or options.ad_group_id==gid))

    def key(cid,gid):
        return (cid, gid if level=="groups" else None)

    grouped, names, observed = defaultdict(list), {}, {}
    group_index=defaultdict(set)
    counts, conversions = Counter(), Counter()
    partial = {d for d,entry in selected.items() if entry.get("partial")}
    nullable = partial | {d for d,entry in selected.items() if entry.get("targeted_children")}
    for day,cid,gid,cname,gname,values in sorted(facts,key=lambda x:x[0]):
        if not matches(cid,gid):
            continue
        k = key(cid,gid)
        counts[day] += 1
        if day in nullable and _conversion_pending(values):
            conversions[day] += 1
        grouped[k].append((day,values))
        previous=names.get(k,(None,None))
        names[k] = (cname or previous[0],(gname or previous[1]) if k[1] else None)
        group_index[cid].add(gid)
        if gname:
            group_index[cid].add(gname)
    for (cid,gid), values in links.items():
        if matches(cid,gid):
            k = key(cid,gid)
            grouped.setdefault(k,[])
            observed[k] = max(observed.get(k,""),max(day for day,_ in values))
            group_index[cid].add(gid)
            for stamp,_ in values:
                label=labels.get((cid,gid,stamp))
                if label and label[0]:
                    group_index[cid].add(label[0])
    if focus.active() and (options.campaign_id or options.ad_group_id) and not grouped:
        raise HTTPException(403,"当前活动或广告组未核实与试点商品的关联。")

    items = []
    for (cid,gid), entries in grouped.items():
        k = cid,gid
        at = observed.get(k)
        cname,gname = names.get(k,(None,None))
        campaign = labels.get((cid,None,at)) or (None,None)
        config = labels.get((cid,gid,at)) or (None,None)
        metrics = _aggregate([v for _,v in entries])
        waiting = [day for day,v in entries if v is None]
        missing = [day for day,v in entries if day in nullable and _conversion_pending(v)]
        items.append(dict(id=digest(canonical([pin,level,cid,gid])),campaign_id=cid,ad_group_id=gid,
                          campaign_name=cname or campaign[0],group_name=(gname or config[0]) if gid else None,
                          configuration_day=at,state=config[1],configuration_only=not entries,
                          pending_days=len(set(waiting)),pending_rows=len(waiting),
                          conversion_pending_days=len(set(missing)),conversion_pending_rows=len(missing),
                          observed_days=len({d for d,_ in entries}),source_rows=len(entries),metrics=metrics))

    def rank(item):
        m = item["metrics"]
        cost = m["cost"] if m else None
        return (m is None, item["configuration_only"], cost is None, cost.copy_negate() if cost is not None else 0,
                item["campaign_id"],item["ad_group_id"] or "")

    items.sort(key=rank)
    observed_at = max((s["last_seen"] for s in selected.values()),default=None)
    calendar = _calendar(dates,selected,counts,ctx["published"],conversions=conversions)
    for card in calendar:
        card["spend_check"]=checks[card["day"]]
        if card["day"] in subsets:
            card["sibling_check"]=subsets[card["day"]]
    intraday = sum(d["status"]=="intraday" for d in calendar)
    pending = sum(d["status"]=="pending" for d in calendar)
    limited = sum("targeted_children" in d and d["targeted_children"]<d["spend_check"]["children"]
                  for d in calendar)
    closed = len(selected)-intraday-pending-limited
    items,selection=_selection(items,filters,group_index,pin,level,options,closed,len(dates),selection_id)
    total = len(items)
    offset = (page-1)*page_size
    if not export:
        items = items[offset:offset+page_size]
    if detail_id:
        items = [row for row in items if row["id"]==detail_id]
        if not items:
            raise HTTPException(404,"本页未找到该活动或广告组。")
        item = items[0]
        selected_days = defaultdict(list)
        for day,values in grouped[item["campaign_id"],item["ad_group_id"]]:
            selected_days[day].append(values)
        item["days"] = _calendar(dates,selected,Counter({d:len(v) for d,v in selected_days.items()}),
                                  ctx["published"],selected_days)
    if review_days and not export and items:
        from dataclasses import replace
        from v6_group_review import attach
        from v6_group_outcomes import attach as attach_outcomes
        _check(focus.independent() and ctx.get("release_kind")=="focus" and level=="groups" and options.campaign_id)
        attach(db,ctx,profile,dates,replace(options,ad_type="SP",profile_id=profile),items,grouped,selected,
               **({"through":through} if through is not None else {}))
        attach_outcomes(db,ctx,profile,dates,replace(options,ad_type="SP",profile_id=profile),items,grouped,selected)
    status = ("unavailable" if not selected else "partial" if closed<len(dates) else
              "ready" if counts else "empty")
    native_days=sum(bool(r.get("openapi")) for r in selected.values())
    provider="lingxing-mcp" if not native_days else "lingxing-openapi" if native_days==len(selected) else "lingxing-mixed"
    return dict(store_id=shop,release_id=ctx["release_id"],stage=ctx["stage"],published_at=ctx["published"],
                start_date=first,end_date=last,timezone=PT.key,currency="USD",source=provider,
                attribution="provider_default",ad_type="SP",independent_snapshot=True,
                parent_asin=scope.parent_asin,child_asin=scope.child_asin,category=scope.category,
                unassigned=scope.unassigned,level=level,campaign_id=options.campaign_id,
                ad_group_id=options.ad_group_id,observed_at=observed_at,
                after_release=observed_at>ctx["published"] if observed_at else None,
                evidence_id=pin,status=status,expected_days=len(dates),covered_days=len(selected),
                matched_days=len(counts),intraday_days=intraday,pending_days=pending,partial_days=len(partial),
                closed_days=closed,days=calendar,
                page=page,page_size=page_size,total=total,has_more=total>page*page_size,
                detail_id=detail_id,items=items,targeted_as_of=cutoff,**selection)


@router.get(_PATH)
def product_evidence(request: Request, store_id: str, start_date: date, end_date: date,
                     release_id: int=Query(gt=0,lt=2**63), ad_type: Literal["SP"]="SP",
                     child_asin: str|None=None, parent_asin: str|None=None, unassigned: bool=False,
                     category: Literal["ALL","shower","faucet","tub","unclassified"]="ALL",
                     level: Literal["campaigns","groups"]="campaigns", profile_id: str|None=None,
                     campaign_id: str|None=None, ad_group_id: str|None=None,
                     page: int=Query(1,ge=1,le=100000000), page_size: int=Query(20,ge=1,le=100),
                     evidence_id: str|None=None, detail_id: str|None=None,
                     selection_id: str|None=None,targeted_as_of:str|None=None,
                     export:Literal["csv"]|None=None,review_days:Literal["1"]|None=None):
    campaigns.require_focus_product(parent_asin and parent_asin.upper(),child_asin and child_asin.upper(),unassigned)
    params = request.query_params
    if (set(params)-_KEYS or len(params)!=len(params.multi_items()) or
            not (child_asin or parent_asin) or parent_asin and unassigned or
            any(v is not None and not campaigns.ASIN.fullmatch(v.upper()) for v in (child_asin,parent_asin)) or
            any(v is not None and not campaigns.ID.fullmatch(v) for v in (campaign_id,ad_group_id,profile_id)) or
            any(v is not None and not _HASH.fullmatch(v) for v in (evidence_id,detail_id,selection_id)) or
            selection_id and not evidence_id or
            review_days and (not focus.independent() or not campaign_id or level!="groups" or not evidence_id) or
            export and (not selection_id or page!=1 or detail_id) or
            (page>1 or detail_id) and not selection_id and (targeted_as_of or set(params)&filtering.KEYS) or
            ad_group_id and (level!="groups" or not campaign_id) or
            (page>1 or detail_id) and not evidence_id or not 0<=(end_date-start_date).days<365 or
            any(k in params and params[k]!=str(v) for k,v in (("page",page),("page_size",page_size),
                ("start_date",start_date),("end_date",end_date),("release_id",release_id)))):
        raise HTTPException(422,"请核对商品、日期和分页范围。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权读取这家店铺。")
    filters=filtering.parse(params)
    opts = campaigns.Options(profile_id=profile_id,campaign_id=campaign_id,ad_group_id=ad_group_id,
                             parent_asin=parent_asin and parent_asin.upper(),
                             child_asin=child_asin and child_asin.upper(),category=category,unassigned=unassigned)
    with connect() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if db.info.dbname!=DATABASE:
            raise HTTPException(503,"推广商品日报尚未就绪。")
        ctx = current(db,store_id,release_id=release_id)
        if not ctx["first"]<=start_date<=end_date<=ctx["last"]:
            raise HTTPException(422,"日期超出当前商品版本范围。")
        try:
            through=_cutoff(db,targeted_as_of,evidence_id)
            data=_read(db,ctx,days(start_date,end_date),level,opts,page,page_size,evidence_id,detail_id,
                       filters=filters,selection_id=selection_id,through=through,export=bool(export),
                       review_days=bool(review_days))
            if export:
                from v6_sp_export import csv_response
                return csv_response(data)
            return response(data)
        except (InvalidEvidence,KeyError,TypeError,ValueError,IndexError,ArithmeticError) as error:
            if isinstance(error,InvalidEvidence) and str(error)=="store_not_authorized":
                raise HTTPException(403,"广告范围不匹配。") from None
            raise HTTPException(503,"推广商品日报未通过核验，已停止展示。") from None
