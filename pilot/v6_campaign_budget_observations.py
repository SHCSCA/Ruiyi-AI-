"""Observed SP campaign budgets from paired OpenAPI setting receipts.

The caller proves the campaign-wide link for this business day in the same
read-only snapshot. Each hour still needs its own complete product roster.
These observations never supply an operation time, cause or schedule.
"""
from collections import defaultdict
from datetime import date, timedelta, timezone

import v6_campaigns as campaigns
import v6_focus_settings as settings
from v6_focus_day_budget import _on_day
from v6_metrics import PT, bounds
from v6_queue import Task
from v6_settings_reuse import sql as settings_read
from v6_store import canonical, digest, scope_of


_HOUR = timedelta(hours=1)
_ENDPOINTS = (48, 50)
_HEADERS = """
    SELECT c.slot,c.endpoint,c.scope_id,c.task_key,c.last_batch,c.completed_at,
           b.scope,b.received_at,b.verified_at,b.contract_version,b.page_count,b.received_rows,
           (b.source_kind='response' AND b.state='captured' AND b.currency='USD'
            AND b.expected_rows=b.received_rows AND b.received_rows>0
            AND b.issues->'blocking'='[]'::jsonb AND b.first_day=c.report_date
            AND b.last_day=c.report_date AND b.sid=%(sid)s
            AND c.lease_id IS NULL AND c.last_error IS NULL
            AND (c.page_no=0 OR (c.page_no=b.page_count AND c.next_offset=b.received_rows
                 AND (c.expected_rows IS NULL OR c.expected_rows=b.received_rows)))) IS TRUE
      FROM v6.sys_capture_checkpoint c
      LEFT JOIN v6.sys_batch b ON b.batch_id=c.last_batch AND b.store_id=c.store_id
        AND b.scope_id=c.scope_id AND b.endpoint=c.endpoint AND b.verified_at<=%(cutoff)s
     WHERE c.store_id=%(store)s AND c.report_date=%(day)s AND c.phase='intraday'
       AND c.status='captured' AND c.endpoint=ANY(%(paths)s::text[])
       AND c.scope_id=ANY(%(scopes)s::text[]) AND c.completed_at<=%(cutoff)s
       AND c.slot>=%(lo)s AND c.slot<%(hi)s AND c.slot<=%(cutoff)s
     ORDER BY c.slot,c.endpoint
"""
# Aggregate page integrity for the account. Only the requested campaign's
# original rows can cross the SQL boundary, including paused/archived siblings.
_PAGE_SQL = """
    SELECT p.batch_id,p.page_no,p.request,p.row_count,p.total,
           v.n,v.last_ordinal,v.profile_ok,p.observed_at,v.picked
      FROM v6.ods_response p
      CROSS JOIN LATERAL (
          SELECT count(*) AS n,coalesce(max(o.row_no),0) AS last_ordinal,
                 coalesce(bool_and(coalesce(o.raw_payload->>'profile_id','')=%(profile)s{group_guard}),true) AS profile_ok,
                 jsonb_agg(jsonb_build_array(o.row_no,o.raw_payload::text) ORDER BY o.row_no)
                   FILTER (WHERE o.raw_payload->>'campaign_id'=%(campaign)s
                              OR o.raw_payload->>'campaignId'=%(campaign)s) AS picked
          FROM v6.ods_record o WHERE o.batch_id=p.batch_id AND o.page_no=p.page_no
      ) v
     WHERE p.batch_id=ANY(%(batches)s::text[])
     ORDER BY p.batch_id,p.page_no
"""
_PAGES = _PAGE_SQL.format(group_guard="")
# Only the group reader needs this additional veto. Check every page row,
# including rows excluded by the campaign-only JSON aggregate below. SQL IN
# may be NULL when an alias is absent, so reject only an actual group match.
_GROUP_PAGES = _PAGE_SQL.format(group_guard="""
                     AND (o.raw_payload->>'campaign_id' IS NOT DISTINCT FROM %(campaign)s
                          OR (%(group)s IN (o.raw_payload->>'ad_group_id',o.raw_payload->>'adGroupId',
                                            o.raw_payload->>'group_id',o.raw_payload->>'groupId')) IS NOT TRUE)""")


def _utc(stamp):
    settings._check(settings._aware(stamp))
    return stamp.astimezone(timezone.utc)


def _stamp(stamp):
    return stamp.astimezone(PT).isoformat(timespec="microseconds")


def _snapshot(header, ep, ctx, scope, day, pages):
    slot, path, sid_hash, task_key, bid, completed, meta, received, verified, version, n, rows, valid = header
    slot = _utc(slot)
    task = Task(scope[0], path, sid_hash, day, "intraday", slot)
    settings._check(valid is True and task.task_key == task_key and path == campaigns.PATHS[ep]
                    and sid_hash == digest(canonical(meta)) and settings._HASH.fullmatch(bid)
                    and slot <= _utc(received) <= _utc(verified) <= _utc(completed) <= _utc(ctx["published"]))
    source = campaigns.Snapshot(ep,"",scope[2],bid,meta,received,version,"response","captured",n,rows)
    info = [row[:-1] for row in pages]
    settings._check(campaigns._validate_pages(source, info))
    source.page_times = tuple(row[-1] for row in info)
    source.first_received_at = source.page_times[0]
    end = slot.replace(minute=0,second=0,microsecond=0) + _HOUR
    settings._check(_on_day(source,ep,scope,ctx,day) and slot <= _utc(source.first_received_at)
                    and _utc(received) < end)
    items = [(page,ordinal,size,at,raw) for page,_,size,_,_,_,_,at,records in pages
             for ordinal,raw in (records or ())]
    return source,items


def _observe(headers, pages, ctx, scope, q, day, members, selected):
    campaign, roster = sorted(headers, key=lambda row: campaigns.ENDPOINT[row[1]])
    settings._check(_utc(campaign[0]) == _utc(roster[0]) and campaign[4] != roster[4])
    setting, amounts = _snapshot(campaign,48,ctx,scope,day,pages[campaign[4]])
    inventory, products = _snapshot(roster,50,ctx,scope,day,pages[roster[4]])
    children = set()
    for item,_ in settings._checked_rows(inventory,scope,q,products):
        settings._check(str(item.get("campaignId",q.campaign_id)) == q.campaign_id
                        and str(item.get("profileId",scope[2])) == scope[2])
        children.add((day,item["asin"]))
    settings._check(children and children <= members.keys() and children.intersection(selected))
    (raw, at), = settings._checked_rows(setting,scope,q,amounts)
    settings._check(str(raw.get("campaignId",q.campaign_id)) == q.campaign_id
                    and str(raw.get("profileId",scope[2])) == scope[2])
    amount = settings._project(48,raw,at,scope[2])["daily_budget"]
    settings._check(amount is not None)
    observation = dict(observed_at=_stamp(at),roster_at=_stamp(inventory.received_at),daily_budget=amount)
    proof = [[h[3],h[4],_stamp(h[5]),h[9],
              [[p,r,_stamp(t),digest(s)] for p,r,_,t,s in rows]]
             for h,rows in ((campaign,amounts),(roster,products))]
    return observation,proof


def read(db,ctx,scope,q,day):
    """Access only the caller-approved day. Keep each independently proved pair."""
    settings._check(type(day) is date and q.ad_group_id is None and q.profile_id == scope[2]
                    and q.start_date <= day <= q.end_date and day in ctx["batches"]
                    and settings._scope(db,ctx,q) == scope)
    lo,hi = bounds(day)
    cutoff = _utc(ctx["published"])
    settings._check(lo <= cutoff)
    paths = [campaigns.PATHS[ep] for ep in _ENDPOINTS]
    scopes = [digest(canonical(dict(scope_of(p,{"sid":scope[1]}),profile_id=scope[2]))) for p in paths]
    buckets = defaultdict(list)
    for header in db.execute(_HEADERS,dict(sid=scope[1],store=scope[0],paths=paths,scopes=scopes,
                                           day=day,lo=lo,hi=hi,cutoff=cutoff)):
        hour = _utc(header[0]).replace(minute=0,second=0,microsecond=0)
        settings._check(lo <= hour < hi and hour <= cutoff)
        buckets[hour].append(header)
    candidates = [pair for _,pair in sorted(buckets.items()) if len(pair)==2]
    batches = [h[4] for pair in candidates for h in pair if h[-1] is True]
    empty = dict(status="unavailable",observations=[],evidence_id=None)
    if not batches:
        return empty
    members,selected = settings._roster_selection(db,ctx,q,day)
    pages = defaultdict(list)
    for bid,*row in db.execute(settings_read(db,_PAGES),dict(batches=batches,profile=scope[2],
                                                             campaign=q.campaign_id)):
        pages[bid].append(row)
    observations,trace = [],[]
    for pair in candidates:
        try:
            item,proof = _observe(pair,pages,ctx,scope,q,day,members,selected)
        except settings._BAD:
            continue
        observations.append(item)
        trace.append(proof)
    if not observations:
        return empty
    expected = min((hi-lo)//_HOUR,(cutoff-lo)//_HOUR+1)
    status = "ready" if len(observations)==expected else "partial"
    pin = digest(canonical(["campaign-budget-observations/1",*scope,ctx["release_id"],ctx["manifest_sha256"],
                            _stamp(cutoff),q.campaign_id,q.parent_asin,q.child_asin,q.category,q.window,
                            str(q.start_date),str(q.end_date),str(day),observations,trace]))
    return dict(status=status,observations=observations,evidence_id=pin)
