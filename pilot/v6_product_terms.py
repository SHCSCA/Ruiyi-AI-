"""Product-scoped discovery of MCP customer terms via dated SP product receipts.

An ASIN is a way to find a group. None of the group's costs or sales are
assigned to an ASIN. Product-day, group-day and term identity are independent.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from v6_ad_routes import OK, PRODUCT, select_batches
import v6_focus as focus
from v6_campaigns import ASIN, ID, Options, _membership, _parse_bounds, require_focus_product
from v6_data_routes import response
from v6_deployment import STORE
from v6_metrics import PT, bounds
from v6_release import require
from v6_store import canonical, digest

router = APIRouter()
_LIMIT_NAMES = ("spend", "orders", "clicks", "acos")
_EXTRA = {"child_asin", "parent_asin", "category", "unassigned", "shared", "match_type", "search_mode",
          "traffic", "include_partial","targeted_as_of","compare_group","attribution_date",
          "source_groups_day","source_groups_page"}
_EXTRA.update(f"{k}_{b}" for k in _LIMIT_NAMES for b in ("min", "max"))


def _links(db, ctx, profile, options, captured, *, mcp=False):
    """One entry per date/campaign/group, never one entry per ad or SKU.

    Collect ALL advertised ASINs before applying a product filter. Otherwise a
    group with A+B would look exclusive whenever only A was requested.
    """
    if not captured:
        return {}
    membership, args = _membership(options, "p")
    condition = "p.batch_id IS NOT NULL" + membership
    if options.parent_asin:
        condition += " AND p.parent_asin=%s"
        args.append(options.parent_asin)
    if options.child_asin:
        condition += " AND p.child_asin=%s"
        args.append(options.child_asin)
    entities = ""
    entity_args = []
    for field, value in (("campaign_id", options.campaign_id), ("ad_group_id", options.ad_group_id)):
        if value:
            entities += f" AND d.{field}=%s"
            entity_args.append(value)
    if mcp:
        # This is just a dated membership witness. No spend, orders, sales or
        # attribution window crosses over from this independent report.
        report = """
            JOIN (
                SELECT a.store_id,a.sid,a.profile_id,a.capture_id,a.report_day AS report_date,
                       i.campaign_id,i.group_id AS ad_group_id,i.child_asin
                FROM lx_source.product_day_item i JOIN lx_source.product_day_batch a USING(store_id,capture_id)
                WHERE a.tool_id='ad_campaign_product_report' AND a.status='checked'
                  AND i.ad_type='SP'
                  AND (i.impressions>0 OR i.clicks>0 OR i.spends>0)
            ) d ON d.capture_id=x.batch AND d.report_date=x.day"""
        scope = [dict(day=str(d),batch=b["capture_id"]) for d,b in captured.items()]
    else:
        report = """
            JOIN v6.dwd_ad_product_daily d
              ON d.scope_id=x.scope AND d.batch_id=x.batch AND d.report_date=x.day
             AND d.ad_type='SP' AND d.source_report='SP_PRODUCT_AD'
             AND (d.impressions>0 OR d.clicks>0 OR d.cost>0)"""
        scope = [dict(day=str(day), scope=b.scope_id, batch=b.batch_id) for day, b in captured.items()]
    # Match only the release's actual child assignment for that business day.
    # An absent listing is not an unassigned listing.
    # In either feed a positive row with unknown identity makes its group-day
    # ambiguous. Inactive rows must not establish or invalidate a link.
    tables=focus.tables(ctx)
    sql = f"""
        WITH refs AS (
            SELECT * FROM jsonb_to_recordset(%s::jsonb) AS x(day date, scope text, batch text)
        ), grouped AS (
            SELECT d.report_date, d.campaign_id, d.ad_group_id,
                   array_agg(DISTINCT d.child_asin COLLATE "C" ORDER BY d.child_asin COLLATE "C") AS advertised,
                   array_agg(DISTINCT d.child_asin COLLATE "C" ORDER BY d.child_asin COLLATE "C")
                       FILTER (WHERE {condition}) AS choices
            FROM refs x
            {report}
            JOIN {tables.days} r
              ON r.release_id=%s AND r.store_id=d.store_id AND r.scope_id=%s AND r.report_date=d.report_date
            LEFT JOIN {tables.day_facts} p
              ON p.batch_id=r.batch_id AND p.scope_id=r.scope_id AND p.store_id=r.store_id
             AND p.report_date=r.report_date AND p.child_asin=d.child_asin AND p.sid=d.sid
             AND p.currency_code='USD' AND p.source_scope='asin'
            WHERE d.store_id=%s AND d.sid=%s AND d.profile_id=%s
              AND d.report_date BETWEEN %s AND %s
              {entities}
            GROUP BY d.report_date, d.campaign_id, d.ad_group_id
            HAVING bool_and(d.child_asin IS NOT NULL AND d.child_asin ~ '^[A-Z0-9]{{10}}$')
        )
        SELECT * FROM grouped WHERE choices IS NOT NULL ORDER BY 1,2,3"""
    rows = db.execute(sql, (canonical(scope), *args, ctx["release_id"], ctx["scope_id"],
                           ctx["store_id"], ctx["sid"], profile, min(captured), max(captured), *entity_args))
    links = {}
    for day, campaign, group, advertised, choices in rows:
        key = (day, campaign, group)
        require(day in captured and key not in links and ID.fullmatch(campaign) and ID.fullmatch(group)
                and (not options.campaign_id or options.campaign_id == campaign)
                and (not options.ad_group_id or options.ad_group_id == group)
                and choices and set(choices) <= set(advertised)
                and advertised == sorted(set(advertised)) and choices == sorted(set(choices))
                and all(ASIN.fullmatch(a) for a in advertised)
                and (not options.child_asin or choices == [options.child_asin]), "invalid_product_term_link")
        links[key] = (advertised, choices)
    return links


def _fallback(db, ctx, profile, refs):
    """Only fill gaps. Never combine two sources for the same product day."""
    missing = {d for d,b in refs.items() if b.state in ("missing","intraday_only")}
    if not missing:
        return {}
    from v6_mcp_product import selected
    # The selector verifies the entire range before returning. A shadowed MCP
    # receipt must not invalidate an authoritative OpenAPI day in the middle.
    windows = []
    for day in sorted(missing):
        if windows and (day-windows[-1][1]).days == 1:
            windows[-1] = (windows[-1][0],day)
        else:
            windows.append((day,day))
    choices = {d:r for first,last in windows for d,r in selected(db,ctx,profile,first,last).items()
               if first <= d <= last}
    accepted, identities = {}, set()
    for day, record in choices.items():
        first, last = record["first_seen"], record["last_seen"]
        key, manifest = record["capture_id"], record["manifest_sha256"]
        require(re.fullmatch("[a-f0-9]{64}",key) and re.fullmatch("[a-f0-9]{64}",manifest)
                and key not in identities and type(record["row_count"]) is int and record["row_count"] >= 0
                and all(isinstance(t,datetime) and t.utcoffset() is not None for t in (first,last))
                and bounds(day)[0] <= first <= last
                and first.astimezone(PT).date() == last.astimezone(PT).date(),
                "invalid_product_link_receipt")
        accepted[day] = record
        identities.add(key)
    return accepted


def _focus_sources(db,ctx,refs,reports):
    """A past day needs a post-close roster even when reading an older release."""
    live=None
    last,closed=ctx["last"],ctx.get("closed_through")
    if (last in refs and ctx.get("intraday") is True and (not closed or last>closed)
            and ctx["published"].astimezone(PT).date()==last):
        today=db.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date").fetchone()[0]
        require(type(today) is date,"invalid_focus_calendar")
        if last==today:
            live=last
    native,supplemental={},{}
    for day,ref in refs.items():
        can_fill=ref.state in ("missing","intraday_only") and ref.reason!="empty_profile_unproven"
        if ref.state in OK:
            stamp=ref.first_received_at or ref.received_at
            if ref.source!="response":
                # Extracted records do not prove the full group population.
                refs[day]=replace(ref,state="unprojected",reason="unverified_group_roster")
                can_fill=ref.source=="extracted"
            elif day!=live and (ref.reason=="intraday_as_of_release"
                               or stamp and stamp.astimezone(PT).date()<=day):
                refs[day]=replace(ref,state="intraday_only",reason="post_close_recapture_required")
                can_fill=True
            elif ref.state=="captured":
                native[day]=ref
        if not can_fill or day not in reports:
            continue
        row=reports[day]
        lo,hi=row["first_seen"],row["last_seen"]
        require(all(isinstance(t,datetime) and t.utcoffset() is not None for t in (lo,hi))
                and bounds(day)[0]<=lo<=hi and lo.astimezone(PT).date()==hi.astimezone(PT).date(),
                "invalid_product_link_receipt")
        if day!=live and lo.astimezone(PT).date()==day:
            refs[day]=replace(ref,state="intraday_only",reason="post_close_recapture_required")
            continue
        supplemental[day]=row
    return native,supplemental


def focus_links(db,ctx,profile,dates,options,*,campaign_wide=False,blocked_days=None,campaign_ids=None):
    """Prove every advertised child before applying a product predicate.

    A second sealed source can disprove exclusivity, never add money or
    duplicate a group. Unknown ASINs and inactive non-pilot rows also veto.
    """
    from v6_mcp_product import selected
    require(focus.active() and dates,"focus_required")
    if campaign_ids is not None:
        # Only the already paged SP directory may ask for a batch of proofs.
        # Always include every group and every sibling in each campaign.
        require(focus.independent() and ctx.get("release_kind")=="focus" and campaign_wide
                and not options.campaign_id and not options.ad_group_id
                and options.ad_type=="SP" and (options.parent_asin or options.child_asin)
                and isinstance(campaign_ids,(set,frozenset)) and 1<=len(campaign_ids)<=200
                and all(isinstance(cid,str) and ID.fullmatch(cid) for cid in campaign_ids),
                "invalid_campaign_batch")
    first,last=dates[0],dates[-1]
    inventory=select_batches(db,ctx,first,last,profile,[PRODUCT])
    refs={d:inventory[d,PRODUCT,""] for d in dates}
    reports=selected(db,ctx,profile,first,last)
    native,supplemental=_focus_sources(db,ctx,refs,reports)
    sources=[]
    args=dict(store=ctx["store_id"],sid=ctx["sid"],profile=profile,release=ctx["release_id"],
              scope=ctx["scope_id"],cutoff=ctx["published"],first=first,last=last)
    if native:
        args["native"]=canonical([dict(day=str(d),scope=r.scope_id,bid=r.batch_id) for d,r in native.items()])
        sources.append("""
            SELECT x.day,d.campaign_id AS cid,d.ad_group_id AS gid,d.child_asin,
                   (d.impressions>0 OR d.clicks>0 OR d.cost>0) AS active,true AS valid
            FROM jsonb_to_recordset(%(native)s::jsonb) x(day date,scope text,bid text)
            JOIN v6.dwd_ad_product_daily d ON d.store_id=%(store)s AND d.sid=%(sid)s
              AND d.batch_id=x.bid AND d.scope_id=x.scope AND d.report_date=x.day
              AND d.ad_type='SP' AND d.profile_id=%(profile)s AND d.source_report='SP_PRODUCT_AD'
              AND d.report_date BETWEEN %(first)s AND %(last)s""")
    checks=[dict(day=str(d),bid=r["capture_id"],preferred=d in supplemental)
            for d,r in reports.items() if d in native or d in supplemental]
    if checks:
        args["mcp"]=canonical(checks)
        sources.append("""
            SELECT x.day,i.campaign_id,i.group_id,i.child_asin,
                   x.preferred AND (i.impressions>0 OR i.clicks>0 OR i.spends>0),
                   a.last_seen<=a.sealed_at AND a.sealed_at<=statement_timestamp()
            FROM jsonb_to_recordset(%(mcp)s::jsonb) x(day date,bid text,preferred boolean)
            JOIN lx_source.product_day_batch a ON a.store_id=%(store)s AND a.sid=%(sid)s
              AND a.profile_id=%(profile)s AND a.report_day=x.day AND a.capture_id=x.bid
              AND a.tool_id='ad_campaign_product_report' AND a.status='checked'
            JOIN lx_source.product_day_item i USING(store_id,capture_id) WHERE i.ad_type='SP'""")
    if not sources:
        return {},refs,supplemental
    restrict=""
    for field,name,value in (("cid","campaign",options.campaign_id),
                             ("gid","grp",None if campaign_wide else options.ad_group_id)):
        if value:
            restrict+=f" AND d.{field}=%({name})s"
            args[name]=value
    choice="d.active"
    for field,value in (("child_asin",options.child_asin),("parent_asin",options.parent_asin)):
        if value:
            choice+=f" AND p.{field}=%({field})s"
            args[field]=value
    if options.category!="ALL":
        choice+=""" AND coalesce((SELECT category FROM v6.dim_parent_categories c
                          WHERE c.store_id=p.store_id AND c.parent_asin=p.parent_asin),'unclassified')=%(category)s"""
        args["category"]=options.category
    # Do not remove unknown children before bool_and. A filtered join can
    # make an out-of-scope shared group look exclusive.
    tables=focus.tables(ctx)
    requested=({options.child_asin} if options.child_asin else focus.members(options.parent_asin))
    # Identify group-days, not rows. When browsing a product across many
    # campaigns, carry every sibling of each candidate into the veto below.
    # A campaign-wide proof must still inspect unrelated groups and ads.
    prefix=f"""WITH product_ads(day,cid,gid,child_asin,active,valid) AS ({" UNION ALL ".join(sources)})"""
    relation="product_ads"
    releases,membership,batches=tables.days,tables.day_facts,tables.batches
    if (ctx.get("release_kind")=="focus" and requested and (not campaign_wide or campaign_ids is not None)
            and not options.campaign_id and not options.ad_group_id):
        require(set(requested)<=focus.CHILDREN,"outside_pilot_products")
        if campaign_ids is not None:
            args["campaign_ids"]=sorted(campaign_ids)
            match="cid=ANY(%(campaign_ids)s::text[])"
        else:
            args["requested"]=sorted(requested)
            match="child_asin=ANY(%(requested)s::text[])"
        prefix+=f""",
          candidate AS MATERIALIZED (
              SELECT DISTINCT day,cid,gid FROM product_ads WHERE {match}
          ), relevant_ads AS MATERIALIZED (
              SELECT a.* FROM product_ads a JOIN candidate c
              ON a.day=c.day AND coalesce(a.cid,'')=coalesce(c.cid,'')
                AND coalesce(a.gid,'')=coalesce(c.gid,'')
          ), pinned_days AS MATERIALIZED (
              SELECT r.* FROM {tables.days} r
              WHERE r.release_id=%(release)s AND r.store_id=%(store)s AND r.scope_id=%(scope)s
                AND r.report_date BETWEEN %(first)s AND %(last)s
                AND r.report_date IN (SELECT day FROM candidate)
          ), daily_roster AS MATERIALIZED (
              SELECT p.store_id,p.scope_id,p.batch_id,p.sid,p.report_date,p.parent_asin,
                     p.child_asin,p.currency_code,p.source_scope,p.captured_at
                FROM pinned_days r JOIN {tables.day_facts} p ON TRUE
          ), verified_batches AS MATERIALIZED (
              SELECT b.* FROM pinned_days r JOIN {tables.batches} b
                ON b.store_id=r.store_id AND b.scope_id=r.scope_id AND b.batch_id=r.batch_id
          )"""
        relation="relevant_ads"
        releases,membership,batches="pinned_days","daily_roster","verified_batches"
    sql=f"""{prefix}
        SELECT d.day,d.cid,d.gid,
          bool_and((d.valid AND b.batch_id IS NOT NULL AND {focus.SQL_FOCUS('p')}) IS TRUE),
          array_agg(DISTINCT d.child_asin COLLATE "C" ORDER BY d.child_asin COLLATE "C"),
          array_agg(DISTINCT d.child_asin COLLATE "C" ORDER BY d.child_asin COLLATE "C") FILTER (WHERE {choice})
        FROM {relation} d
        LEFT JOIN {releases} r ON r.release_id=%(release)s AND r.store_id=%(store)s
          AND r.scope_id=%(scope)s AND r.report_date=d.day
        LEFT JOIN {membership} p ON p.store_id=r.store_id AND p.scope_id=r.scope_id
          AND p.batch_id=r.batch_id AND p.report_date=r.report_date AND p.child_asin=d.child_asin
        LEFT JOIN {batches} b ON b.store_id=r.store_id AND b.scope_id=r.scope_id
          AND b.batch_id=r.batch_id AND b.sid=p.sid AND b.sid=%(sid)s AND {focus.product_test(ctx,"b")}
          AND b.first_day=d.day AND b.last_day=d.day AND b.state='checked'
          AND b.currency='USD' AND p.currency_code='USD' AND p.source_scope='asin'
          AND b.received_at=p.captured_at AND b.received_at<=b.verified_at AND b.verified_at<=%(cutoff)s
          AND b.issues->'blocking'='[]'::jsonb AND b.received_rows=b.expected_rows AND b.received_rows>0
        WHERE true {restrict}
        GROUP BY d.day,d.cid,d.gid"""
    links={}
    veto=set()
    for day,cid,gid,valid,advertised,choices in db.execute(sql,args):
        if campaign_ids is not None:
            require(cid in campaign_ids,"invalid_campaign_batch")
        if day not in native and day not in supplemental:
            continue
        if (valid is not True or not advertised or not set(advertised)<=focus.CHILDREN
                or not ID.fullmatch(cid or "") or not ID.fullmatch(gid or "")):
            if campaign_ids is not None:
                veto.add(cid)
                continue
            if campaign_wide:
                return {},refs,supplemental
            # Only mark dates that concern this selection. Never return the
            # excluded group's identity, roster, count or any of its terms.
            if blocked_days is not None and (
                    requested.intersection(advertised or ()) or requested.intersection(choices or ())
                    or (options.ad_group_id and gid==options.ad_group_id and cid==options.campaign_id)):
                blocked_days.add(day)
            continue
        if choices and (not options.ad_group_id or gid==options.ad_group_id):
            require(day in refs and (not options.campaign_id or cid==options.campaign_id)
                    and set(choices)<=set(advertised) and (not options.child_asin or choices==[options.child_asin])
                    and (not options.parent_asin or set(choices)<=focus.members(options.parent_asin)),
                    "invalid_focus_link")
            links[day,cid,gid]=(advertised,choices)
    if veto:
        links={key:value for key,value in links.items() if key[1] not in veto}
    return links,refs,supplemental


def prepare(db, ctx, profile, dates, product, ad_type,*,through=None):
    if not ctx["first"] <= dates[0] <= dates[-1] <= ctx["last"]:
        raise HTTPException(422, "所选日期超出产品版本的可核对范围。")
    if (product.get("traffic","ALL") not in ("ALL","CLICKS_NO_ORDERS")
            or type(product.get("include_partial",False)) is not bool):
        raise HTTPException(422, "请核对搜索词筛选条件。")
    require_focus_product(product.get("parent_asin"),product.get("child_asin"),product.get("unassigned"))
    if not product.get("parent_asin") and not product.get("child_asin"):
        raise HTTPException(422, "请先选定父体或子体。")
    refs = {}
    if not focus.active() and ad_type in ("SP", "ALL"):
        inventory = select_batches(db, ctx, dates[0], dates[-1], profile, [PRODUCT])
        refs = {d: inventory[d, PRODUCT, ""] for d in dates}
    captured = {d: b for d, b in refs.items() if b.state == "captured"}
    options = Options(**{k: product[k] for k in ("child_asin", "parent_asin", "unassigned", "category",
                                                "campaign_id", "ad_group_id")})
    blocked=set()
    exact={}
    if focus.active():
        if ad_type not in ("SP","ALL") or options.ad_group_id and not options.campaign_id:
            raise HTTPException(403,"仅开放已核实的试点 SP 广告组。")
        links,refs,supplemental=focus_links(db,ctx,profile,dates,options,blocked_days=blocked)
        from v6_group_sources import extend,signature
        exact=extend(db,ctx,profile,dates,options,links,refs,supplemental,
                     **({"through":through} if through is not None else {}))
        if options.campaign_id and not links:
            raise HTTPException(403,"当前活动或广告组缺少试点关联证据。")
    else:
        links = _links(db, ctx, profile, options, captured)
        supplemental = _fallback(db,ctx,profile,refs)
    if supplemental and not focus.active():
        extras = _links(db,ctx,profile,options,
                        {d:r for d,r in supplemental.items() if r["row_count"]},mcp=True)
        require(not links.keys() & extras.keys(),"ambiguous_product_term_source")
        links.update(extras)
    # Pin all membership choices too. Current parent categories can change
    # independently of the immutable release and of an MCP term seal.
    batches = [[str(d), b.state, b.batch_id, b.scope_id] for d,b in refs.items()]
    assignments = [[str(d), c, g, *links[d,c,g]] for d,c,g in sorted(links)]
    proof = [product, batches, assignments]
    if exact:
        proof.append(["verified-group-roster/1",signature(exact)])
    if blocked:
        proof.append(["incomplete-product-links/1",sorted(map(str,blocked))])
    if supplemental:
        # A new capture can change scope even when the term report is unchanged.
        # Pin empty product captures as well, but not a shadowed MCP observation.
        proof.append(["mcp-product-link/1",[
            [str(d),r["capture_id"],r["manifest_sha256"],r["row_count"],
             r["first_seen"].isoformat(),r["last_seen"].isoformat()]
            for d,r in sorted(supplemental.items())]])
    result=dict(refs=refs, links=links, signature=digest(canonical(proof)), product=product,
                supplemental=supplemental)
    if blocked:
        result["blocked_days"]=frozenset(blocked)
    if exact:
        result["group_roster"]=exact
    return result


def requires_full(opts):
    """A numeric threshold, including zero, applies to the complete period by default."""
    return opts.get("include_partial") is not True and (
        opts.get("traffic","ALL")!="ALL" or
        any(opts.get(f"{name}_{side}") is not None for name in _LIMIT_NAMES for side in ("min","max")))


def apply_metric_scope(result,filters):
    """Check report coverage before pagination, not whether the term ran every day."""
    if result["status"] in ("partial","unavailable") and requires_full(filters):
        result["metric_filter_blocked"]=True
        return True
    return False


def _predicate(product, *, native=False):
    where, args = [], {}
    if product.get("traffic")=="CLICKS_NO_ORDERS":
        # _AGG gives NULL for an incomplete column. Never coalesce it to zero.
        where.append("clicks>0 AND orders=0")
    for key in _LIMIT_NAMES:
        for suffix, op in (("min", ">="), ("max", "<=")):
            param = key + "_" + suffix
            value = product.get(param)
            if value is None:
                continue
            args[param] = value
            if key == "acos":
                # A single term row uses MCP percentage points directly.
                # Never match a zero-sales sentinel as a valid percentage.
                direct="source_rows=1 AND NOT (first_observed=ANY(%(derived_days)s::date[]))" if native else "source_rows=1"
                where.append(f"""(sales>0 AND CASE WHEN {direct} THEN acos {op} %({param})s
                                  ELSE cost*100 {op} sales*%({param})s END)""")
            else:
                column = "cost" if key == "spend" else key
                where.append(f"{column} {op} %({param})s")
    if product.get("shared","ALL") != "ALL":
        where.append("is_shared" if product["shared"] == "SHARED" else "NOT is_shared")
    if product.get("match_type","ALL") != "ALL":
        where.append("%(match_type)s=ANY(kinds)")
        args["match_type"] = product["match_type"]
    return (" AND ".join(where) if where else "true"), args


def _listing(db, params, products):
    from v6_mcp_terms import _AGG, _TERM_ID, _ORDER
    opts = products["product"]
    links = products["links"]
    native=products.get("native_terms")
    where, args = _predicate(opts,native=bool(native))
    if native:
        args["derived_days"]=sorted(native)
    if opts["search_mode"] == "exact":
        search = 'i.query_raw COLLATE "C"=%(search)s'
    else:
        search = "strpos(lower(i.query_raw),lower(%(search)s))>0"
    # Each link joins just once, even for a shared group or repeat SKU.
    # Match type locates a term without shrinking its financial totals.
    sql = f"""
        WITH scoped AS (
            SELECT d.report_day, i.ad_type, i.campaign_id, i.group_id, i.query_raw COLLATE "C" AS query_raw,
                   i.campaign_name, i.group_name, i.page_no, i.row_no, i.impressions,
                   i.clicks,i.cost,i.orders,i.sales,i.units,i.cpc,i.acos,i.roas,
                   l.representative, l.multi,
                   CASE WHEN i.target_type='target' THEN 'TARGET'
                        WHEN upper(i.match_type) IN ('EXACT','PHRASE','BROAD') THEN upper(i.match_type)
                        ELSE 'UNKNOWN' END AS kind
            FROM unnest(%(ids)s::text[],%(dates)s::date[]) AS d(capture_id,report_day)
            JOIN lx_source.term_item i ON i.store_id=%(store)s AND i.capture_id=d.capture_id
            JOIN unnest(%(days)s::date[],%(campaigns)s::text[],%(groups)s::text[],
                        %(representatives)s::text[],%(multi)s::bool[])
                 AS l(day,campaign,grp,representative,multi)
              ON l.day=d.report_day AND l.campaign=i.campaign_id AND l.grp=i.group_id
            WHERE i.ad_type='SP'
              AND (%(search)s::text='' OR {search})
              AND (%(term)s::text IS NULL OR {_TERM_ID}=%(term)s)
        ), aggregated AS (
            SELECT ad_type,campaign_id,group_id,query_raw,{_AGG},
                   array_agg(DISTINCT report_day ORDER BY report_day) AS linked_dates,
                   array_agg(DISTINCT kind ORDER BY kind) AS kinds,
                   bool_or(multi) OR min(representative)<>max(representative) AS is_shared
            FROM scoped GROUP BY ad_type,campaign_id,group_id,query_raw
        ), filtered AS MATERIALIZED (
            SELECT * FROM aggregated WHERE {where}
        )
        SELECT total.n,p.* FROM (SELECT count(*) AS n FROM filtered) total
        LEFT JOIN (SELECT * FROM filtered ORDER BY {_ORDER} LIMIT %(list_size)s OFFSET %(list_start)s) p ON true
        ORDER BY {_ORDER}"""
    keys = sorted(links)
    args.update(params, days=[k[0] for k in keys], campaigns=[k[1] for k in keys], groups=[k[2] for k in keys],
                representatives=[links[k][0][0] for k in keys], multi=[len(links[k][0])>1 for k in keys],
                list_size=1 if params["term"] else params["limit"], list_start=0 if params["term"] else params["offset"])
    if products.get("group_rows"):
        from v6_group_word_sql import overlay
        sql,bindings=overlay(sql,products["group_rows"])
        args.update(bindings)
    return db.execute(sql, args).fetchall()

def _decorate(row, prefix, profile, links, *, native=()):
    from v6_mcp_terms import _term
    dates, kinds, shared = row[-3:]
    term = _term(row[:-3], prefix, profile,native=native)
    all_asins, targets = set(), set()
    for d in dates:
        advertised, choices = links[d,term["campaign_id"],term["group_id"]]
        all_asins.update(advertised)
        targets.update(choices)
    require(len(set(dates)) == len(dates) == term["observed_days"] and dates == sorted(dates)
            and str(dates[0]) == term["first_observed"] and str(dates[-1]) == term["last_observed"]
            and shared is (len(all_asins)>1) and term["ad_type"] == "SP"
            and set(kinds) <= {"EXACT","PHRASE","BROAD","TARGET","UNKNOWN"},
            "invalid_product_term_scope")
    return dict(term, shared=shared, product_count=len(all_asins), child_asins=sorted(targets),
                linked_dates=list(map(str, dates)), match_types=kinds)


def lookup(db, result, params, selected, profile, term_id, detail_date, products):
    from v6_mcp_terms import _details
    from v6_group_sources import calendar
    scoped=calendar(products,selected)
    opts, refs, links = products["product"], products["refs"], products["links"]
    matched = {key[0] for key in links}
    available = matched.intersection(selected)
    supplemental = products.get("supplemental",{})
    blocked = products.get("blocked_days",set())
    openapi = {d for d, ref in refs.items() if ref.state in OK}
    covered = openapi.union(supplemental,scoped.roster)
    require(not openapi.intersection(supplemental) and matched <= covered, "invalid_product_link_days")
    product = {k: opts[k] for k in ("child_asin", "parent_asin", "unassigned", "category")}
    product.update(channel="SP", covered_days=len(covered), matched_days=len(matched), available_days=len(available),
                   metrics_basis="group_on_linked_days", supported=result["ad_type"] in ("ALL","SP"))
    mcp_live = {d for d,r in supplemental.items() if r["last_seen"].astimezone(PT).date()==d}
    if supplemental or scoped.counts:
        product.update(openapi_days=len(openapi),mcp_days=len(supplemental),
                       mcp_intraday_days=len(mcp_live),
                       mcp_after_release_days=sum(r["last_seen"]>result["published_at"] for r in supplemental.values()))
    if scoped.counts:
        product.update(group_days=len(scoped.roster),term_group_days=len(scoped.words))
    result["product"] = product
    sources = {}
    for day in result["days"]:
        d = day["day"]
        source = sources[d] = "openapi" if d in openapi else "mcp" if d in supplemental else None
        status = refs[d].state if d in refs else "unsupported"
        observed = refs[d].received_at if d in openapi else None
        intraday = d in openapi and refs[d].reason=="intraday_as_of_release"
        if d in supplemental:
            detail = supplemental[d]
            status = "captured" if detail["row_count"] else "empty"
            observed = detail["last_seen"]
            intraday = d in mcp_live
        if d in scoped.roster:
            require(source is None,"ambiguous_group_sources")
            source=sources[d]="group"
            observed=scoped.roster[d]
            status="captured"
            intraday=False
        if d in scoped.words:
            day["term_source"]="group"
            if scoped.empty_counts[d]:
                day["term_empty_groups"]=scoped.empty_counts[d]
        if d in scoped.counts:
            day["term_expected_groups"],day["term_received_groups"]=scoped.counts[d]
        day.update(product_source=source,product_observed_at=observed,product_status=status,
                   product_intraday=intraday,product_matched=d in matched,
                   product_after_release=(d in supplemental or d in scoped.roster) and observed>result["published_at"])
        if focus.active() and (d in blocked or d not in covered or d in scoped.counts):
            day["product_incomplete"]=True
    if not selected:
        result["status"] = "unavailable"
    elif scoped.counts or blocked or len(covered) != len(result["days"]) or any(d["product_intraday"] for d in result["days"]):
        result["status"] = "partial"
    if apply_metric_scope(result,opts):
        if term_id:
            raise HTTPException(404, "所选日期的商品或搜索词报表不完整，无法按整段指标筛选。")
        return result
    # Empty group receipts count as queries only. Keep the receipt in the
    # calendar but never ask the physical account table for its synthetic ID.
    empty_days={d for d in scoped.words if selected[d][3]==0}
    if not (available-empty_days):
        if term_id:
            raise HTTPException(404, "没有可核对的商品关联日。")
        if result["status"] == "ready":
            result["status"] = "empty"
        return result
    if empty_days:
        queried=[d for d in selected if d not in empty_days]
        params=dict(params,ids=[selected[d][0] for d in queried],dates=queried)
    rows = _listing(db, params, products)
    total = rows[0][0]
    items = [_decorate(r[1:], params["prefix"], profile, links,native=products.get("native_terms",()))
             for r in rows if r[1] is not None]
    if not term_id:
        require(len(items) == min(params["limit"], max(0,total-params["offset"]))
                and len({i["term_id"] for i in items}) == len(items), "invalid_product_term_page")
        if not total and result["status"] == "ready":
            result["status"] = "empty"
        return dict(result, items=items, total=total, has_more=total>params["limit"]+params["offset"])
    if not total:
        raise HTTPException(404, "该商品范围内未发现此原词。")
    require(total == len(items) == 1 and items[0]["term_id"] == term_id, "invalid_product_term_drill")
    term = items[0]
    # The original whole-group drill remains available only outside the
    # pilot. For a pilot term, never select another day's unlinked targets.
    daily_params = dict(params, ad="SP", campaign=term["campaign_id"], group=term["group_id"],
                        exact=opts["search_mode"]=="exact")
    if products.get("group_rows"):
        daily_params["exact_rows"]=[r for r in products["group_rows"]
            if r[5]==term["campaign_id"] and r[7]==term["group_id"]]
    if focus.active():
        selected={d:r for d,r in selected.items() if (d,term["campaign_id"],term["group_id"]) in links}
        # A different group's rows on the same day cannot supply this term.
        nonempty=products.get("group_words",{}).keys()-scoped.empty
        queried=[d for d in selected if d not in scoped.words or
                 (d,term["campaign_id"],term["group_id"]) in nonempty]
        daily_params.update(ids=[selected[d][0] for d in queried],dates=queried)
    detail_day = detail_date or date.fromisoformat(term["last_observed"])
    details = _details(db, result, daily_params, selected, profile, term_id, detail_day)
    linked = []
    for day in details["items"]:
        relation = links.get((day["day"],term["campaign_id"],term["group_id"]))
        if day["day"] in scoped.counts and day["day"] in matched:
            k=(day["day"],term["campaign_id"],term["group_id"])
            day["term_group_received"]=bool(relation and day["day"] in selected and
                (day["day"] not in scoped.words or k in products["group_words"]))
            require(day["term_group_received"] or day["metrics"] is None,"unproved_group_target")
            if day["term_group_received"]:
                # The date card is the latest receipt across all groups.
                # Preserve the actual acquisition time of the selected group.
                day["term_group_received_at"]=(products["group_words"][k].seen
                    if day["day"] in scoped.words else day["received_at"])
                require(day["term_group_received_at"]<=day["received_at"],"invalid_group_term_clock")
                if k in scoped.empty:
                    require(day["metrics"] is None and day["source_rows"]==0,"invalid_empty_group_row")
                    day.update(term_group_empty=True,status="empty")
            else:
                day.update(term_group_received_at=None,received_at=None,
                           status="missing",source_rows=None)
        day.update(linked=bool(relation), product_source=sources[day["day"]],
                   product_count=len(relation[0]) if relation else None,
                   child_asins=relation[1] if relation else [])
        if relation and day["metrics"] is not None:
            linked.append(day)
    require([str(d["day"]) for d in linked] == term["linked_dates"]
            and sum(d["source_rows"] for d in linked) == term["source_rows"],
            "inconsistent_product_term_days")
    from v6_mcp_terms import _verify_rollup
    _verify_rollup(term["metrics"], [d["metrics"] for d in linked])
    return dict(details, term=term, daily_basis="whole_group")


@router.get("/product-terms")
def terms(request: Request, store_id: str, start_date: date, end_date: date,
          release_id: int=Query(gt=0,lt=2**63), ad_type: Literal["ALL","SP","SB","SD"]="SP",
          campaign_id: str | None=None, group_id: str | None=None, profile_id: str | None=None,
          child_asin: str | None=None, parent_asin: str | None=None, unassigned: bool=False,
          category: Literal["ALL","shower","faucet","tub","unclassified"]="ALL",
          search: str=Query("",max_length=160), page: int=Query(1,ge=1,le=100000000),
          page_size: int=Query(25,ge=1,le=100), evidence_id: str | None=None, term_id: str | None=None,
          detail_date: date | None=None, search_mode: Literal["exact","contains"]="contains",
          match_type: Literal["ALL","EXACT","PHRASE","BROAD","TARGET"]="ALL",
          shared: Literal["ALL","SHARED","SINGLE"]="ALL",
           traffic: Literal["ALL","CLICKS_NO_ORDERS"]="ALL", include_partial: bool=False,
          spend_min: str | None=None, spend_max: str | None=None,
          clicks_min: str | None=None, clicks_max: str | None=None,
          orders_min: str | None=None, orders_max: str | None=None,
          acos_min: str | None=None, acos_max: str | None=None,
          targeted_as_of: str | None=None,compare_group: Literal["1"] | None=None,
          attribution_date: date | None=None,source_groups_day:date|None=None,
          source_groups_page:int|None=Query(None,ge=1,le=100000000)):
    from v6_mcp_terms import _KEYS, connect, current, read
    require_focus_product(parent_asin and parent_asin.upper(),child_asin and child_asin.upper(),unassigned)
    params = request.query_params
    if source_groups_day is not None or source_groups_page is not None:
        if (not focus.independent() or ad_type!="SP" or params.get("ad_type")!="SP"
                or source_groups_day is None or source_groups_page is None or not evidence_id
                or not targeted_as_of or targeted_as_of=="latest" or page!=1
                or not start_date<=source_groups_day<=end_date or unassigned
                or set(params)&{"term_id","detail_date","campaign_id","group_id","compare_group","attribution_date"}
                or params.get("source_groups_day")!=str(source_groups_day)
                or params.get("source_groups_page")!=str(source_groups_page)):
            raise HTTPException(422,"请从已核实的商品搜索词列表选择业务日和来源组页码。")
    if (set(params)-_KEYS-_EXTRA or len(params)!=len(params.multi_items())
            or (targeted_as_of is not None or compare_group) and (not focus.independent() or ad_type!="SP")
            or compare_group and (not campaign_id or not group_id or not evidence_id or term_id
                                  or detail_date or page!=1 or not targeted_as_of)
            or attribution_date is not None and (not compare_group or not start_date<=attribution_date<=end_date)
            or not (child_asin or parent_asin) or parent_asin and unassigned
            or "include_partial" in params and params["include_partial"] not in ("true","false")
            or any(a is not None and not ASIN.fullmatch(a.upper()) for a in (child_asin,parent_asin))
            or any(params[k]!=str(v) for k,v in (("start_date",start_date),("end_date",end_date),
                ("release_id",release_id),("page",page),("page_size",page_size),
                ("detail_date",detail_date),("attribution_date",attribution_date)) if k in params)):
        raise HTTPException(422, "请选择有效的商品、日期和筛选条件。")
    if store_id.lower()!=STORE:
        raise HTTPException(403, "无权访问这家店铺。")
    limits = _parse_bounds(spend_min=spend_min, spend_max=spend_max, orders_min=orders_min,
                           orders_max=orders_max, clicks_min=clicks_min, clicks_max=clicks_max,
                           acos_min=acos_min, acos_max=acos_max)
    product = dict(child_asin=child_asin and child_asin.upper(), parent_asin=parent_asin and parent_asin.upper(),
                   unassigned=unassigned, category=category, campaign_id=campaign_id, ad_group_id=group_id,
                   search_mode=search_mode, match_type=match_type, shared=shared, **limits)
    # Keep the existing evidence hash for the default selection.
    if traffic!="ALL":
        product["traffic"]=traffic
    if include_partial:
        product["include_partial"]=True
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx = current(db, store_id, release_id=release_id)
        extras={}
        if targeted_as_of is not None:
            from v6_mcp_product_routes import _cutoff
            # An exact product-level comparison inherits the timestamp of
            # the source list. Its filter and evidence hashes must be new.
            # Membership and the release are independently checked by read().
            peer_first=(page==1 and not evidence_id and not term_id and not detail_date
                        and not compare_group and not campaign_id and not group_id
                        and search_mode=="exact" and bool(search.strip()) and all(v is None for v in limits.values())
                        and match_type==shared==traffic=="ALL" and not include_partial)
            extras["through"]=_cutoff(db,targeted_as_of,evidence_id,
                                      from_review=bool(campaign_id and group_id) or peer_first)
        if compare_group:
            extras["compare_group"]=True
        if attribution_date is not None:
            extras["attribution_date"]=attribution_date
        if source_groups_day is not None:
            extras.update(source_groups_day=source_groups_day,source_groups_page=source_groups_page)
        return response(read(db,ctx,start_date,end_date,ad_type=ad_type,campaign_id=campaign_id,
                             group_id=group_id,profile_id=profile_id,search=search,page=page,page_size=page_size,
                             evidence_id=evidence_id,term_id=term_id,detail_date=detail_date,product=product,**extras))
