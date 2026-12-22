"""Calendar of actual #53 observations for one authorized pilot SP group.

The ordinary snapshot endpoint answers a different question (the latest
configuration at release). Here each Pacific day is independent. A receipt
can supply its own date only, never the days before or after it.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date

from fastapi import HTTPException

from lx_collect_routes import Job, PATHS
import v6_ad_archive as archive
import v6_ad_routes as ads
import v6_campaigns as campaigns
import v6_focus as focus
import v6_focus_negative_snapshot as campaign
from v6_data_routes import public
from v6_metrics import PT, bounds
from v6_release import days, require
from v6_store import canonical, digest, scope_of


_ROLES = ("keyword", "target")
_PATH = PATHS[53]
# The coverage view exposes only immutable, sealed and count-checked bulk
# projections or a verified, one-page empty receipt. Do not expand historical
# keyword payloads to choose a day or count objects belonging to other groups.
_BULK = """
    SELECT target_type,batch_id,scope_id,campaign_id,state,received_rows,
           first_received_at,received_at,verified_at
    FROM v6.negative_coverage
    WHERE store_id=%s AND sid=%s AND profile_id=%s
      AND (campaign_id IS NULL OR campaign_id=%s)
      AND received_at>=%s AND received_at<%s AND received_at<=%s AND verified_at<=%s
"""
# Rank all applicable observations, including broken ones. A newer
# incomplete end on a day cannot resurrect a previous, complete snapshot.
_HEADS = """
    SELECT b.batch_id,b.scope_id,b.scope,b.currency,b.source_kind,b.state,
           b.first_day,b.last_day,b.received_at,b.verified_at,b.expected_rows,
           b.received_rows,b.page_count,b.issues->'blocking'='[]'::jsonb,
           (SELECT min(p.observed_at) FROM v6.ods_response p WHERE p.batch_id=b.batch_id)
    FROM v6.sys_batch b
    WHERE b.store_id=%s AND b.sid=%s AND b.endpoint=%s AND b.contract_version=%s
      AND (b.scope->>'profile_id'=%s OR b.scope->>'profile_id' IS NULL)
      AND (b.scope#>>'{filters,campaign_id}'=%s OR b.scope#>>'{filters,campaign_id}' IS NULL)
      AND b.received_at>=%s AND b.received_at<%s AND b.received_at<=%s
      AND (b.verified_at IS NULL OR b.verified_at<=%s)
"""
# One set-based check for every winning ODS batch. Check every sibling in
# PostgreSQL before any search, group, level or pagination predicate.
_PAGES = """
    WITH chosen AS (
        SELECT * FROM jsonb_to_recordset(%s::jsonb) c(bid text,variant text,cid text)
    ), original AS (
        SELECT o.batch_id,o.page_no,o.row_no,c.variant,c.cid,o.raw_payload AS a,
               count(*) OVER (PARTITION BY o.batch_id,o.raw_payload->>'campaign_id',
                                  o.raw_payload->>'ad_group_id',o.raw_payload->>'target_id') AS copies
        FROM chosen c JOIN v6.ods_record o ON o.batch_id=c.bid
        WHERE o.batch_id=ANY(%s::text[])
    ), counts AS (
        SELECT batch_id,page_no,count(*) AS n,max(row_no) AS tail,
               bool_and((copies=1 AND jsonb_typeof(a->'profile_id')='number' AND a->>'profile_id'=%s
                 AND jsonb_typeof(a->'campaign_id')='number' AND a->>'campaign_id' ~ '^[1-9][0-9]{0,30}$'
                 AND (cid IS NULL OR a->>'campaign_id'=cid)
                 AND (jsonb_typeof(a->'ad_group_id')='null' OR
                      (jsonb_typeof(a->'ad_group_id')='number' AND a->>'ad_group_id' ~ '^[1-9][0-9]{0,30}$'))
                 AND jsonb_typeof(a->'target_id')='number' AND a->>'target_id' ~ '^[1-9][0-9]{0,30}$'
                 AND jsonb_typeof(a->'negative_text')='string' AND btrim(a->>'negative_text')<>''
                 AND jsonb_typeof(a->'state')='string' AND btrim(a->>'state')<>''
                 AND ((variant='keyword' AND a->>'negative_type'='negativeKeyword'
                       AND a->>'negative_match_type' IN ('negativeExact','negativePhrase'))
                   OR (variant='target' AND a->>'negative_type'='negativeAsin'
                       AND a->>'negative_match_type'=''))) IS TRUE) AS valid
        FROM original GROUP BY batch_id,page_no
    )
    SELECT p.batch_id,p.page_no,p.request,p.row_count,p.total,p.observed_at,
           coalesce(n,0),coalesce(tail,0),coalesce(valid,true)
    FROM v6.ods_response p LEFT JOIN counts USING(batch_id,page_no)
    WHERE p.batch_id=ANY(%s::text[]) ORDER BY p.batch_id,p.page_no
"""


def _check(ok):
    require(ok, "invalid_negative_day_evidence")


@dataclass(frozen=True)
class _Observation:
    ref: ads.Batch
    job: Job
    pages: int | None = None


def _candidate(ctx, q, role, bid, sig, cid, state, count, first, last, verified,
               *, pages=None, valid=True):
    _check(role in _ROLES and cid in (None, q.campaign_id) and campaign._aware(last)
           and last <= ctx["published"] and q.start <= last.astimezone(PT).date() <= q.end)
    day = last.astimezone(PT).date()
    job = Job(53, ctx["sid"], str(day), q.profile_id, target_type=role, campaign_id=cid)
    native = pages is not None
    origin = "response" if native else "bulk_campaign" if cid else "bulk_store"
    ref = ads.Batch(day, _PATH, role, state, bid, sig, last, campaign._VERSION if native else None,
                    origin, rows=count, first_received_at=first)
    if not (valid and campaign._hash(bid) and campaign._hash(sig) and (native or sig == job.key)
            and type(count) is int and state in ads.OK and count >= 0 and (count == 0) == (state == "empty")):
        ref = campaign._conflict(ref)
    elif not (campaign._aware(first) and campaign._aware(verified) and first <= last <= verified <= ctx["published"]
              and first.astimezone(PT).date() == day):
        ref = campaign._conflict(ref, "snapshot_time_unverified")
    return _Observation(ref, job, pages)


def _observations(db, ctx, q):
    lo, hi = bounds(q.start)[0], bounds(q.end)[1]
    interval = (lo, hi, ctx["published"], ctx["published"])
    shop, sid = ctx["store_id"], ctx["sid"]
    if db.execute("""SELECT to_regclass('v6.negative_coverage') IS NOT NULL
                       AND to_regclass('v6.negative_snapshot') IS NOT NULL""").fetchone()[0]:
        for role, bid, sig, cid, state, count, first, last, verified in db.execute(
                _BULK, (shop, sid, q.profile_id, q.campaign_id, *interval)):
            yield _candidate(ctx, q, role, bid, sig, cid, "captured" if state == "checked" else state,
                             count, first, last, verified, valid=state in ("checked", "empty"))
    args = (shop, sid, _PATH, campaign._VERSION, q.profile_id, q.campaign_id, *interval)
    for bid, sig, scope, currency, source, state, start, end, at, verified, total, n, pages, valid, first in db.execute(
            _HEADS, args):
        filters = scope["filters"]
        role, cid = filters["target_type"], filters.get("campaign_id")
        cid = str(cid) if cid is not None else None
        _check(type(pages) is int and campaign._aware(at))
        obs = _candidate(ctx, q, role, bid, sig, cid, state, n, first, at, verified, pages=pages,
                         valid=valid is True and currency == "USD" and source == "response"
                         and type(total) is int and total == n and pages > 0
                         and (pages == 1 if total == 0 else pages <= total))
        wanted = dict(scope_of(_PATH, obs.job.filters), profile_id=q.profile_id)
        if start != end or end != obs.ref.day or canonical(scope) != canonical(wanted) or sig != digest(canonical(wanted)):
            obs = replace(obs, ref=campaign._conflict(obs.ref))
        yield obs


def _choose(options):
    latest = max(options, key=lambda x:(x.ref.received_at, x.ref.batch_id))
    ref = latest.ref
    if ref.state in ads.OK and any(other is not latest and other.ref.received_at >= ref.first_received_at
                                   for other in options):
        latest = replace(latest, ref=campaign._conflict(ref, "ambiguous_negative_snapshot"))
    return latest


def _complete(obs, rows):
    ref = obs.ref
    if len(rows) != obs.pages or not rows:
        return False
    length = rows[0][1].get("length") if isinstance(rows[0][1], dict) else None
    if type(length) is not int or not 1 <= length <= 1000:
        return False
    cursors, total, previous = set(), 0, ref.first_received_at
    for seq, (page, query, n, expected, at, actual, tail, valid) in enumerate(rows, 1):
        if (page != seq or valid is not True or not isinstance(query, dict)
                or type(n) is not int or n != actual or n != tail or not 0 <= n <= length
                or (n == 0) != (ref.state == "empty") or expected != ref.rows
                or not campaign._aware(at) or not previous <= at <= ref.received_at
                or seq == 1 and at != ref.first_received_at):
            return False
        request = dict(obs.job.filters, length=length)
        if seq > 1:
            cursor = query.get("cursor_sha256")
            if not campaign._hash(cursor) or cursor in cursors:
                return False
            cursors.add(cursor)
            request["cursor_sha256"] = cursor
        if canonical(request) != canonical(query):
            return False
        previous, total = at, total+n
    return total == ref.rows and previous == ref.received_at


def _calendar(db, ctx, q, dates):
    candidates = defaultdict(list)
    for obs in _observations(db, ctx, q):
        candidates[obs.ref.day, obs.ref.variant].append(obs)
    by_day, inspect = {}, {}
    for day in dates:
        selected = {role:_choose(candidates[day, role]) for role in _ROLES if candidates[day, role]}
        last = max(selected.values(), default=None,
                   key=lambda o:(o.ref.received_at, o.job.campaign_id is not None))
        result = by_day[day] = {}
        for role in _ROLES:
            obs = selected.get(role)
            if obs is None:
                result[role] = ads.Batch(day, _PATH, role)
            elif obs.job.campaign_id != last.job.campaign_id:
                result[role] = ads.Batch(day, _PATH, role, reason="campaign_snapshot_missing")
            else:
                ref = result[role] = obs.ref
                if obs.pages is not None and ref.state in ads.OK:
                    _check(ref.batch_id not in inspect)
                    inspect[ref.batch_id] = obs
    if inspect:
        picked = [dict(bid=bid, variant=o.ref.variant, cid=q.campaign_id if o.job.campaign_id else None)
                  for bid, o in inspect.items()]
        groups = defaultdict(list)
        for bid, *row in db.execute(_PAGES, (canonical(picked), list(inspect), q.profile_id, list(inspect))):
            _check(bid in inspect)
            groups[bid].append(row)
        for bid, obs in inspect.items():
            if not _complete(obs, groups[bid]):
                r = obs.ref
                by_day[r.day][r.variant] = campaign._conflict(r)
    return by_day


def _status(refs):
    usable = [r for r in refs if r.state in ads.OK]
    if len(usable) == 2:
        return "empty" if all(r.state == "empty" for r in usable) else "ready"
    if usable:
        return "partial"
    return "conflict" if any(r.state == "conflict" for r in refs) else "missing"


def _evidence(ref):
    if ref.state not in ads.OK:
        ref = ads.Batch(ref.day, _PATH, ref.variant, state=ref.state, reason=ref.reason)
    info = ref.evidence()
    info.pop("batch_rows")
    info["snapshot_date"] = info.pop("day") if info["received_at"] else None
    info.pop("day", None)
    return info


def read(db, ctx, q, *, detail_date=None, include_campaign=False, search="", page=1, page_size=25):
    """Read in the caller's release-pinned, read-only REPEATABLE READ transaction."""
    if (not focus.independent() or q.ad_type != "SP" or ctx.get("release_kind") != "focus"
            or q.store_id not in (None, ctx["store_id"]) or q.release_id not in (None, ctx["release_id"])):
        raise HTTPException(403, "仅开放试点 SP 广告组。")
    if (type(include_campaign) is not bool or type(page) is not int or not 1 <= page <= 100000000
            or type(page_size) is not int or not 1 <= page_size <= 200
            or not isinstance(search, str) or len(search) > 2048 or "\0" in search
            or detail_date is not None and (type(detail_date) is not date or not q.start <= detail_date <= q.end)
            or page > 1 and (not q.evidence_id or not detail_date)):
        raise HTTPException(422, "请核对快照日期、查询条件和页码。")
    if campaigns.focus_public(search) != search:
        raise HTTPException(403, "仅可查询试点范围内的商品。")
    campaigns.require_focus_group(db, ctx, q.profile_id, q.campaign_id, q.ad_group_id, q.start, q.end,
                                  ad_type="SP", campaign_wide=include_campaign)
    campaign._authorize(db, ctx, q)
    dates = days(q.start, q.end)
    calendar = _calendar(db, ctx, q, dates)
    selected = detail_date or next((d for d in reversed(dates)
                                    if any(r.state in ads.OK for r in calendar[d].values())), dates[-1])
    rows, trace = [], []
    for day in dates:
        refs = calendar[day]
        row = dict(day=str(day), status=_status(refs.values()))
        for role, ref in refs.items():
            row[role] = dict(state=ref.state, reason=ref.reason,
                             received_at=ads._time(ref.received_at) if ref.state in ads.OK else None)
            trace.append([str(day), role, ref.state, ref.batch_id, ref.scope_id])
        rows.append(row)
    refs = list(calendar[selected].values())
    result = dict(store_id=ctx["store_id"], release_id=ctx["release_id"], stage=ctx["stage"],
                  published_at=ads._time(ctx["published"]), timezone=PT.key, currency="USD",
                  start_date=str(q.start), end_date=str(q.end), ad_type="SP", profile_id=q.profile_id,
                  campaign_id=q.campaign_id, ad_group_id=q.ad_group_id, window=q.window,
                  basis="daily_snapshot", historical_match_inference=False, days=rows, detail_date=str(selected),
                  include_campaign=include_campaign, search=search, status=_status(refs),
                  evidence=[_evidence(r) for r in refs])
    pin = digest(canonical(["negative-days/1", ctx["manifest_sha256"], page_size, trace, public(result)]))
    if q.evidence_id is not None and q.evidence_id != pin:
        raise HTTPException(409, "历史快照依据已变化，请重新选择日期。")
    daily = replace(q, start=selected, end=selected)
    sql, args = archive._negative_query(ctx, daily, refs, include_campaign, search)
    body = (ads._paged(db, sql, args, "level,object_id,batch_id,page_no,row_no", page, page_size)
            if sql else dict(items=[], page=page, page_size=page_size, total=0, has_more=False))
    available = {r.batch_id:r for r in refs if r.state == "captured"}
    for item in body["items"]:
        ref = available.get(item["batch_id"])
        _check(ref and ads._negative_page_allowed(daily, ref, item["observed_at"])
               and (item["level"] == "group" or include_campaign and item["level"] == "campaign"))
    return campaigns.focus_public(dict(result, evidence_id=pin, **body))
