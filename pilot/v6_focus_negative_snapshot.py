"""Read campaign-scoped #53 originals inside an already authorized SP read.

The caller proves the requested group (and campaign when requested) before
selecting a snapshot. Resolve coverage *before* looking up the group, object,
or search text. Only the winner may supply #53 configuration evidence. The
matching key and the historical log's own match type remain independent.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
import re

from lx_collect_routes import Job, PATHS
from lx_contract import V3_VERSION
import v6_ad_routes as ads
import v6_focus as focus
from v6_deployment import STORE
from v6_group_sources import _verified
from v6_lingxing_pg import bound
from v6_metrics import PT, VERSION
from v6_release import require
from v6_store import canonical, digest, scope_of


_PATH = PATHS[53]
_VERSION = VERSION+"+"+V3_VERSION
_ROLES = ("keyword", "target")
_HASH = re.compile(r"[a-f0-9]{64}")
# Keep the previous end time to reject a recapture whose earlier pages overlap
# the prior capture. Never select only successful candidates before ranking.
_HEADS = """
    WITH ranked AS (
        SELECT b.*,b.scope#>>'{filters,target_type}' AS variant,
               lead(b.received_at) OVER w AS prior_end, row_number() OVER w AS seq
        FROM v6.sys_batch b
        WHERE b.store_id=%s AND b.sid=%s AND b.endpoint=%s AND b.contract_version=%s
          AND b.scope#>>'{filters,campaign_id}'=%s
          AND (b.scope->>'profile_id'=%s OR b.scope->>'profile_id' IS NULL)
          AND b.received_at<=%s AND (b.verified_at IS NULL OR b.verified_at<=%s)
        WINDOW w AS (PARTITION BY b.scope#>>'{filters,target_type}'
                     ORDER BY b.received_at DESC,b.batch_id DESC)
    )
    SELECT variant,batch_id,scope_id,scope,currency,source_kind,state,
           first_day,last_day,received_at,verified_at,expected_rows,received_rows,
           page_count,issues->'blocking'='[]'::jsonb,prior_end,
           (SELECT min(observed_at) FROM v6.ods_response p WHERE p.batch_id=b.batch_id)
    FROM ranked b WHERE seq=1
"""
_PAGES = """
    SELECT p.page_no,p.request,p.row_count,p.total,p.observed_at,
           count(o.row_no),coalesce(max(o.row_no),0)
    FROM v6.ods_response p LEFT JOIN v6.ods_record o USING(batch_id,page_no)
    WHERE p.batch_id=%s GROUP BY p.batch_id,p.page_no ORDER BY p.page_no
"""
# Only aggregates of the complete, selected campaign leave the database.
# Explicit JSON null identifies a campaign negative. A missing group key
# cannot confer campaign visibility or prove a match to a group event.
_CHECK = """
    WITH original AS (SELECT raw_payload AS a FROM v6.ods_record WHERE batch_id=%s)
    SELECT count(*),count(DISTINCT (a->>'ad_group_id',a->>'target_id')),
           bool_and(coalesce(
               jsonb_typeof(a->'profile_id')='number' AND a->>'profile_id'=%s
           AND jsonb_typeof(a->'campaign_id')='number' AND a->>'campaign_id'=%s
           AND (jsonb_typeof(a->'ad_group_id')='null' OR
                (jsonb_typeof(a->'ad_group_id')='number' AND a->>'ad_group_id' ~ '^[1-9][0-9]{0,30}$'))
           AND jsonb_typeof(a->'target_id')='number' AND a->>'target_id' ~ '^[1-9][0-9]{0,30}$'
           AND jsonb_typeof(a->'negative_text')='string' AND btrim(a->>'negative_text')<>''
           AND jsonb_typeof(a->'state')='string' AND btrim(a->>'state')<>''
           AND ((%s='keyword' AND a->>'negative_type'='negativeKeyword'
                              AND a->>'negative_match_type' IN ('negativeExact','negativePhrase'))
             OR (%s='target' AND a->>'negative_type'='negativeAsin' AND a->>'negative_match_type'='')),
               false))
    FROM original
"""


def _check(value):
    require(value, "invalid_campaign_negative_snapshot")


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _hash(value):
    return isinstance(value, str) and _HASH.fullmatch(value)


def _authorize(db, ctx, q):
    _verified(ctx)
    _check(ctx["store_id"].lower() == STORE and focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE
           and ctx["scope_id"] == focus.data_scope(ctx["sid"]) and _aware(ctx["published"])
           and q.store_id in (None, ctx["store_id"]) and q.release_id in (None, ctx["release_id"])
           and all(isinstance(k, str) and re.fullmatch(ads.ID, k)
                   for k in (q.profile_id, q.campaign_id, q.ad_group_id))
           and type(q.start) is type(q.end) is date and ctx["first"] <= q.start <= q.end <= ctx["last"]
           and (q.end-q.start).days < 365
           and bound(db) == (ctx["store_id"], ctx["sid"], q.profile_id))


def _conflict(ref, reason="incomplete_snapshot"):
    return replace(ref, state="conflict", reason=reason, rows=None)


def _header(row, ctx, q):
    (variant, bid, signature, scope, currency, origin, state, first_day, last_day,
     end, verified, expected, count, pages, clear, prior, first) = row
    _check(variant in _ROLES and _aware(end) and end <= ctx["published"])
    day = end.astimezone(PT).date()
    job = Job(53, ctx["sid"], str(day), q.profile_id, target_type=variant, campaign_id=q.campaign_id)
    wanted = dict(scope_of(job.path, job.filters), profile_id=q.profile_id)
    ref = ads.Batch(day, _PATH, variant, state, bid if _hash(bid) else None,
                    signature if _hash(signature) else None, end, _VERSION, "response",
                    rows=count, first_received_at=first if _aware(first) else None)
    if not (_hash(bid) and canonical(scope) == canonical(wanted) and signature == digest(canonical(wanted))
            and currency == "USD" and origin == "response" and state in ads.OK and clear is True
            and _aware(first) and _aware(verified) and first <= end <= verified <= ctx["published"]
            and first_day == last_day == first.astimezone(PT).date() == day
            and type(expected) is type(count) is type(pages) is int and pages > 0 and expected == count
            and (state == "empty" and count == 0 and pages == 1 or state == "captured" and count >= pages)):
        ref = _conflict(ref)
    elif prior is not None and (not _aware(prior) or prior >= first):
        ref = _conflict(ref, "ambiguous_negative_snapshot")
    return ref, job, pages


def _complete(db, ref, job, pages):
    seen, cursors, last, length = 0, set(), None, None
    rows = db.execute(_PAGES, (ref.batch_id,)).fetchall()
    if len(rows) != pages:
        return False
    for seq, (page, request, count, total, stamp, actual, ordinal) in enumerate(rows, 1):
        if (page != seq or not isinstance(request, dict) or type(count) is not int or count < 0
                or count != actual or count != ordinal or total != ref.rows or (count == 0) != (ref.state == "empty")
                or not _aware(stamp) or stamp > ref.received_at
                or (stamp != ref.first_received_at if last is None else stamp < last)):
            return False
        if seq == 1:
            length = request.get("length")
            if type(length) is not int or not 1 <= length <= 1000:
                return False
        expected = dict(job.filters, length=length)
        if seq > 1:
            cursor = request.get("cursor_sha256")
            if not _hash(cursor) or cursor in cursors:
                return False
            cursors.add(cursor)
            expected["cursor_sha256"] = cursor
        if canonical(request) != canonical(expected) or count > length:
            return False
        seen += count
        last = stamp
    if seen != ref.rows or last != ref.received_at:
        return False
    if ref.state == "empty":
        return True
    proof = db.execute(_CHECK, (ref.batch_id, job.profile_id, str(job.campaign_id),
                               ref.variant, ref.variant)).fetchone()
    return proof == (seen, seen, True)


def merge(db, ctx, q, refs):
    """Merge per-campaign V3 ODS with the existing full/bulk winners.

    Called only after require_focus_group. The original winner remains pinned
    for pagination; _negative_in_period redacts out-of-range metadata before
    disclosure and _negative_page_allowed checks the actual observation time.
    """
    if not focus.independent() or q.ad_type != "SP":
        return refs
    _authorize(db, ctx, q)
    winners = {r.variant:r for r in refs}
    _check(len(refs) == len(winners) == 2 and set(winners) == set(_ROLES)
           and all(r.endpoint == _PATH for r in refs))
    chosen = {}
    params = (ctx["store_id"], ctx["sid"], _PATH, _VERSION, q.campaign_id, q.profile_id,
              ctx["published"], ctx["published"])
    for row in db.execute(_HEADS, params):
        ref, job, pages = _header(row, ctx, q)
        role = ref.variant
        _check(role not in chosen)
        previous = winners[role]
        if previous.received_at is not None:
            prior_start = previous.first_received_at or previous.received_at
            _check(_aware(prior_start) and _aware(previous.received_at)
                   and prior_start <= previous.received_at <= ctx["published"])
            if prior_start > ref.received_at:
                continue
            if ref.first_received_at is None or ref.first_received_at <= previous.received_at:
                ref = _conflict(ref if ref.received_at >= previous.received_at else previous,
                                "ambiguous_negative_snapshot")
        chosen[role] = (job, pages)
        winners[role] = ref
    if not chosen:
        return refs
    # Both variants are independent observations. Never fill an incomplete
    # campaign pair with yesterday's other variant or a store-wide snapshot.
    def campaign(ref):
        return ref.variant in chosen or ref.source == "bulk_campaign"
    latest = max((r for r in winners.values() if r.received_at is not None),
                 key=lambda r:(r.received_at, campaign(r)))
    for role, ref in winners.items():
        if ref.received_at is None:
            continue
        if ref.day != latest.day or campaign(ref) != campaign(latest):
            winners[role] = ads.Batch(q.end, _PATH, role, reason="campaign_snapshot_missing")
        elif role in chosen and ref.state in ads.OK:
            if not q.start <= ref.day <= q.end:
                # Leave timestamps for the release pin, but make the row
                # ineligible even before the caller applies its period guard.
                winners[role] = _conflict(ref, "snapshot_outside_period")
            elif not _complete(db, ref, *chosen[role]):
                winners[role] = _conflict(ref)
    return [winners[ref.variant] for ref in refs]
