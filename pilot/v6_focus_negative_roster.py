"""Derive campaign-scoped #53 collection jobs from one published SP roster.

The host supplies the already authorized shop/profile pair. Nothing here
requires access to product-day tables or grants access to a business page.
Never filter children or ad states before checking every campaign sibling.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
import re

from lx_collect_routes import Job, PATHS
from lx_contract import V3_VERSION
import v6_campaigns as campaigns
import v6_focus as focus
from v6_deployment import STORE
from v6_group_sources import _verified
from v6_metrics import PT, VERSION
from v6_native_product import _native
from v6_release import days, require
from v6_settings_reuse import sql as settings_read
from v6_store import canonical, digest, scope_of


_VERSION = VERSION+"+"+V3_VERSION
_HASH = re.compile(r"[0-9a-f]{64}")
_DAY = timedelta(days=1)
_SETTINGS = """
    SELECT o.batch_id,o.page_no,o.row_no,p.row_count,p.observed_at,
           a->>'profile_id',a->>'campaign_id',a->>'ad_group_id',a->>'ad_id',a->>'asin',a->>'state',
           (coalesce(a->>'sid',%s)=%s AND coalesce(a->>'currency_code','USD')='USD'
            AND lower(coalesce(a->>'sponsored_type','sp'))='sp') IS TRUE
    FROM v6.ods_record o JOIN v6.ods_response p USING(batch_id,page_no)
    CROSS JOIN LATERAL (SELECT o.raw_payload AS a) x
    WHERE o.batch_id=ANY(%s::text[])
"""
_REPORTS = """
    SELECT d.report_date,d.batch_id,d.scope_id,d.campaign_id,d.ad_group_id,d.ad_id,d.child_asin,d.captured_at,
           (d.impressions>0 OR d.clicks>0 OR d.cost>0) IS TRUE,
           (d.raw_payload->>'profile_id'=d.profile_id AND d.raw_payload->>'campaign_id'=d.campaign_id
            AND d.raw_payload->>'ad_group_id'=d.ad_group_id AND d.raw_payload->>'ad_id'=d.ad_id
            AND d.raw_payload->>'asin'=d.child_asin AND d.raw_payload->>'report_date'=to_char(d.report_date,'YYYY-MM-DD')
            AND coalesce(d.raw_payload->>'sid',d.sid::text)=d.sid::text
            AND coalesce(d.raw_payload->>'currency_code','USD')='USD'
            AND lower(coalesce(d.raw_payload->>'sponsored_type','sp'))='sp') IS TRUE
    FROM unnest(%s::date[],%s::text[],%s::text[]) AS src(day,bid,scope)
    JOIN v6.dwd_ad_product_daily d ON (d.report_date,d.batch_id,d.scope_id)=(src.day,src.bid,src.scope)
    WHERE d.store_id=%s AND d.sid=%s AND d.profile_id=%s AND d.ad_type='SP'
      AND d.source_report='SP_PRODUCT_AD' AND d.report_date BETWEEN %s AND %s
"""


def _check(ok):
    require(ok, "invalid_negative_roster")


def _id(x):
    return isinstance(x, str) and campaigns.ID.fullmatch(x)


def _aware(x):
    return isinstance(x, datetime) and x.utcoffset() is not None


def _scope(ep, ctx, profile, day):
    job = Job(ep, ctx["sid"], str(day), profile)
    return dict(scope_of(job.path, job.filters), profile_id=profile)


def _settings(db, ctx, profile, today, *, observed_day=None):
    selection={} if observed_day is None else {"observed_day":observed_day}
    inventory = campaigns.snapshots(db, ctx, campaigns.Options(profile_id=profile, ad_type="SP"),
                                    endpoint_ids={48, 50},**selection)
    chosen = {}
    for ep in (48, 50):
        src = inventory.get((profile, ep, ""))
        if not src or src.state != "captured" or src.source != "response":
            return None
        _check(src.scope == _scope(ep, ctx, profile, today) and src.version == _VERSION
               and (src.profile, src.endpoint, src.variant) == (profile, ep, "")
               and _HASH.fullmatch(src.batch) and src.rows >= src.pages > 0
               and len(src.page_times) == src.pages and all(_aware(t) for t in src.page_times)
               and src.page_times == tuple(sorted(src.page_times)) and src.first_received_at == src.page_times[0]
               and src.received_at == src.page_times[-1] <= ctx["published"])
        if any(t.astimezone(PT).date() != today for t in src.page_times):
            return None
        chosen[ep] = src
    return chosen


def _members(db, ctx, profile, sources):
    by_batch = {s.batch:s for s in sources.values()}
    _check(len(by_batch) == 2)
    positions, keys = defaultdict(set), set()
    enabled, veto = set(), set()
    members = defaultdict(set)
    sid = str(ctx["sid"])
    for bid, page, row, n, at, owner, cid, gid, ad, asin, state, ok in db.execute(
            settings_read(db, _SETTINGS), (sid, sid, list(by_batch))):
        _check(bid in by_batch)
        s = by_batch[bid]
        _check(ok is True and owner == profile and _id(cid)
               and type(page) is int and 1 <= page <= s.pages and at == s.page_times[page-1]
               and type(row) is type(n) is int and 1 <= row <= n <= s.rows
               and (page, row) not in positions[bid])
        positions[bid].add((page, row))
        if s.endpoint == 48:
            _check(cid not in keys)
            keys.add(cid)
            if isinstance(state, str) and state.lower() == "enabled":
                enabled.add(cid)
        else:
            # Include paused and archived product ads. A missing or foreign
            # ASIN invalidates the campaign even if every active ad is ours.
            identity = (cid, gid, ad)
            if not (_id(gid) and _id(ad) and asin in focus.CHILDREN) or identity in keys:
                veto.add(cid)
            keys.add(identity)
            members[cid].add((gid, ad, asin))
    _check(all(len(positions[k]) == v.rows for k,v in by_batch.items()))
    return {cid:members[cid] for cid in enabled.intersection(members) - veto}


def _reports(db, ctx, profile, period, members):
    selected = _native(db, ctx, profile, period)
    refs = {}
    for day, ref in selected.items():
        _check(day in period and ref.source == "response" and ref.contract_version == _VERSION
               and (ref.day, ref.endpoint, ref.variant) == (day, PATHS[6], "")
               and ref.scope_id == digest(canonical(_scope(6, ctx, profile, day))))
        if ref.state == "captured":
            refs[day] = ref
    if not refs:
        return {}, {}
    args = (list(refs), [r.batch_id for r in refs.values()], [r.scope_id for r in refs.values()],
            ctx["store_id"], ctx["sid"], profile, period[0], period[-1])
    rows, veto, seen = Counter(), set(), set()
    activity = defaultdict(set)
    for day, bid, scope, cid, gid, ad, asin, at, active, ok in db.execute(_REPORTS, args):
        _check(day in refs and _id(cid))
        ref = refs[day]
        _check((bid, scope) == (ref.batch_id, ref.scope_id) and _aware(at)
               and ref.first_received_at <= at <= ref.received_at)
        rows[day] += 1
        if cid not in members:
            continue
        identity = (day, cid, gid, ad)
        if not (ok is True and _id(gid) and _id(ad) and asin in focus.CHILDREN) or identity in seen:
            veto.add(cid)
        elif active is True and (gid, ad, asin) in members[cid]:
            activity[cid].add((str(day), gid, ad, asin))
        seen.add(identity)
    _check(all(rows[d] == r.rows for d, r in refs.items()))
    return {cid:sorted(proof) for cid, proof in activity.items() if cid not in veto}, selected


def roster(db, ctx, profile, now):
    """Return authorized campaign IDs as exact strings with a stable proof per release."""
    _verified(ctx)
    _check(ctx["store_id"].lower() == STORE and ctx["scope_id"] == focus.data_scope(ctx["sid"])
           and focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE and _id(profile)
           and _aware(now) and _aware(ctx["published"]) and ctx["published"] <= now
           and len(focus.PARENTS) == 4 and len(focus.CHILDREN) == 28)
    today = now.astimezone(PT).date()
    if today != ctx["last"] or today != ctx["published"].astimezone(PT).date():
        return {}
    period = days(max(ctx["first"], today-2*_DAY), today)
    _check(all(_HASH.fullmatch(ctx["batches"].get(d, "")) for d in period))
    settings = _settings(db, ctx, profile, today)
    if not settings:
        return {}
    members = _members(db, ctx, profile, settings)
    if not members:
        return {}
    activity, reports = _reports(db, ctx, profile, period, members)
    anchor = ["sp-negative-roster/1", ctx["store_id"], ctx["sid"], profile, str(today),
              ctx["release_id"], ctx["manifest_sha256"], settings[48].batch, settings[50].batch,
              [[str(d), reports[d].batch_id if d in reports else None] for d in period]]
    return {cid:digest(canonical([anchor, cid, sorted(members[cid]), activity[cid]]))
            for cid in sorted(activity)}
