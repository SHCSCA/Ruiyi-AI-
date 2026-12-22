"""Publication-bound SP campaign observations for visible PC rows.

The report grants access to the campaign, the complete product-ad snapshot
proves ownership and only the campaign snapshot supplies its daily amount.
A template has a separate observation clock and no effect on report totals.
"""
from collections import defaultdict
from dataclasses import replace

from fastapi import HTTPException
from psycopg import Error as DatabaseError

import v6_campaigns as campaigns
import v6_focus as focus
import v6_focus_settings as settings
from v6_focus_day_budget import _on_day
from v6_metrics import PT
from v6_release import days
from v6_settings_reuse import sql as settings_read


_BAD=(HTTPException,DatabaseError,*settings._BAD)
_BATCH_ROWS="""
    SELECT o.raw_payload->>'campaign_id',o.page_no,o.row_no,p.row_count,p.observed_at,o.raw_payload::text
    FROM v6.ods_record o JOIN v6.ods_response p USING(batch_id,page_no)
    WHERE o.batch_id=%s AND o.raw_payload->>'campaign_id'=ANY(%s::text[])
    ORDER BY o.page_no,o.row_no
"""


def _active(db,ctx,q,ids):
    """Same authorization as the settings drawer, with independent vetoes per campaign."""
    period=days(q.start_date,q.end_date)
    links,refs,extra=settings.focus_links(db,ctx,q.profile_id,period,q,
                                         campaign_wide=True,campaign_ids=ids)
    result=defaultdict(set)
    for (day,cid,gid),(advertised,chosen) in links.items():
        settings._check(cid in ids)
        row=replace(q,campaign_id=cid)
        if settings._link_proof(ctx,row,period,refs,extra,day,cid,gid,advertised,chosen):
            result[cid].add(day)
    return result


def _bulk(db,source,ids):
    rows=defaultdict(list)
    for cid,*fields in db.execute(settings_read(db,_BATCH_ROWS),(source.batch,sorted(ids))):
        settings._check(cid in ids)
        rows[cid].append(fields)
    return rows


def _amounts(db,ctx,scope,q,sources,day,ids):
    campaign,roster=(sources.get((scope[2],ep,"")) for ep in (48,50))
    if not (_on_day(campaign,48,scope,ctx,day) and _on_day(roster,50,scope,ctx,day)):
        return {}
    all_children,selected=settings._roster_selection(db,ctx,q,day)
    inventory=_bulk(db,roster,ids)
    settings_rows=_bulk(db,campaign,ids)
    result={}
    for cid in sorted(ids):
        try:
            row=replace(q,campaign_id=cid)
            # No prefilter on group, state, SKU or ASIN. An unknown sibling
            # disqualifies this campaign even when that sibling is archived.
            children={(day,item["asin"]) for item,_ in
                      settings._checked_rows(roster,scope,row,inventory[cid])}
            if not children or not children<=all_children.keys() or not children.intersection(selected):
                continue
            (raw,at),=settings._checked_rows(campaign,scope,row,settings_rows[cid])
            item=settings._project(48,raw,at,scope[2])
            if item["daily_budget"] is None:
                continue
            result[cid]=dict(release_id=ctx["release_id"],profile_id=scope[2],campaign_id=cid,
                             currency="USD",timezone=PT.key,day=str(day),source="lingxing-openapi",
                             observed_at=at.astimezone(PT).isoformat(timespec="seconds"),
                             daily_budget=item["daily_budget"],template=None)
        except settings._BAD:
            continue
    return result


def _read(db,ctx,q,ids,sources):
    scope=settings._scope(db,ctx,replace(q,campaign_id=min(ids)))
    roster=sources.get((scope[2],50,""))
    # The directory's state snapshot can be newer than the user's selection.
    # Follow the settings drawer when the latest roster lies beyond that period.
    if roster and roster.received_at and roster.received_at.astimezone(PT).date()>q.end_date:
        sources=campaigns.snapshots(db,ctx,q,endpoint_ids={48,50},prefer_period=True)
        roster=sources.get((scope[2],50,""))
    if settings._grade(roster,50,scope,ctx)!="captured":
        return {}
    day=roster.received_at.astimezone(PT).date()
    if not q.start_date<=day<=q.end_date or day not in ctx["batches"]:
        return {}
    active=_active(db,ctx,q,ids)
    if not active:
        return {}
    amounts=_amounts(db,ctx,scope,q,sources,day,set(active))
    eligible={cid for cid in amounts if day in active[cid]}
    # For campaigns active earlier in this period, show a template only
    # when it is independently visible in the approved SP roster too.
    # This never authorizes log entries or metrics for an inactive day.
    if day==ctx["last"] and set(amounts)-eligible:
        from v6_timing_roster import confirmed
        try:
            with db.transaction():
                proved=confirmed(db,ctx,scope,day)
            eligible.update(set(amounts).intersection(proved))
        except _BAD:
            pass
    if eligible:
        from v6_focus_timing import directory_templates
        try:
            with db.transaction():
                observations=directory_templates(db,ctx,scope,day,eligible)
            for cid in eligible:
                amounts[cid]["template"]=observations.get(cid)
        except _BAD:
            # An unavailable optional receipt never erases an OpenAPI amount.
            pass
    return amounts


def attach(db,ctx,options,start,end,sources,items):
    if not (focus.independent() and ctx.get("release_kind")=="focus"):
        return
    for item in items:
        item["budget_context"]=None
    if not items or options.ad_group_id or options.ad_type!="SP":
        return
    try:
        ids={r["campaign_id"] for r in items}
        settings._check(len(ids)==len(items)<=200 and all(
            r["profile_id"]==options.profile_id and r["ad_type"]=="SP" and not r["ad_group_id"]
            and isinstance(r["campaign_id"],str) and campaigns.ID.fullmatch(r["campaign_id"])
            and r["campaign_id"]!=options.profile_id and options.campaign_id in (None,r["campaign_id"])
            for r in items))
        q=replace(options,store_id=ctx["store_id"],release_id=ctx["release_id"],
                  start_date=start,end_date=end,campaign_id=None)
        with db.transaction():
            amounts=_read(db,ctx,q,ids,sources)
    except _BAD:
        return
    for item in items:
        item["budget_context"]=amounts.get(item["campaign_id"])
