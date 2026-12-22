"""Prior published SP report samples, subordinate to a proved closed group-day.

The caller holds one read-only repeatable snapshot. Each previous release needs
its own product receipt and group permission. No schedule or ad operations are
inferred from different arrival times of independent reports.
"""
from datetime import date, datetime, timedelta, timezone
import re

from fastapi import HTTPException
from psycopg import Error as DatabaseError

import v6_ad_routes as ads
import v6_campaigns as campaigns
import v6_focus as focus
import v6_focus_release as publication
import v6_native_group_window as native
from v6_group_archive import _scope
from v6_group_sources import _verified
from v6_metrics import PT, InvalidEvidence
from v6_release import require


_PHASES = ("intraday", "next_day", "second_day")
_ID = re.compile(ads.ID)
_HASH = re.compile("[0-9a-f]{64}")
_BAD = (DatabaseError, HTTPException, InvalidEvidence, ValueError, KeyError, IndexError,
        TypeError, AttributeError, ArithmeticError)
# Stop after reaching the predecessor of the report day. Read the entire
# linked span, not unrelated snapshots sharing its publication date or ASIN.
_CHAIN = """
    WITH RECURSIVE chain(id,prev,tail,stamp) AS (
      SELECT m.release_id,m.previous_id,m.last_day,m.published_at
        FROM v6.focus_manifest m
       WHERE m.store_id=%(store)s AND m.scope_id=%(scope)s AND m.sid=%(sid)s
         AND m.release_id=%(version)s AND m.manifest_sha256=%(signature)s
         AND m.published_at=%(published)s AND m.published_at<=statement_timestamp()
         AND m.first_day=%(first)s AND m.effective_day=%(effective)s
         AND m.legacy_release_id=%(anchor)s AND m.last_day=%(last)s
         AND m.batches->>%(iso)s=%(batch)s
      UNION ALL
      SELECT p.release_id,p.previous_id,p.last_day,p.published_at
        FROM chain c JOIN v6.focus_manifest p ON p.release_id=c.prev
       WHERE c.tail>=%(day)s AND p.release_id<c.id
         AND p.last_day<=c.tail AND p.published_at<=c.stamp
         AND p.store_id=%(store)s AND p.scope_id=%(scope)s AND p.sid=%(sid)s
         AND p.first_day=%(first)s AND p.effective_day=%(effective)s
         AND p.legacy_release_id=%(anchor)s
    )
    SELECT id,prev,tail,stamp FROM chain ORDER BY id DESC
"""
# The ordinary group permission may include additional MCP witnesses. Only
# the exact, complete set independently present in OpenAPI can be compared.
_ROSTER = """
    SELECT count(*),count(DISTINCT raw_payload->>'asin'),
           bool_and((raw_payload->>'asin'=ANY(%(children)s::text[])
                     AND raw_payload->>'profile_id'=%(profile)s
                     AND raw_payload->>'report_date'=%(day)s) IS TRUE)
      FROM v6.ods_record WHERE batch_id=%(bid)s
       AND raw_payload->>'campaign_id'=%(cid)s AND raw_payload->>'ad_group_id'=%(gid)s
"""


def _check(condition):
    require(condition, "invalid_group_source_history")


def _utc(stamp):
    _check(isinstance(stamp, datetime) and stamp.utcoffset() is not None)
    return stamp.astimezone(timezone.utc)


def _cutoff(ctx):
    return _utc(ctx["published"]).isoformat(timespec="microseconds")


def _phases(db, ctx, day):
    args = dict(store=ctx["store_id"], sid=ctx["sid"], scope=ctx["scope_id"],
                version=ctx["release_id"], published=ctx["published"], signature=ctx["manifest_sha256"],
                first=ctx["first"], effective=ctx["effective_day"], anchor=ctx["legacy_release_id"],
                last=ctx["last"], day=day, iso=str(day), batch=ctx["batches"][day])
    chain = db.execute(_CHAIN, args).fetchall()
    _check(chain and chain[0][0] == ctx["release_id"] and chain[0][2:] == (ctx["last"],ctx["published"]))
    selected = {}
    expected, ceiling = ctx["release_id"], _utc(ctx["published"])
    for i,(rid,prev,tail,at) in enumerate(chain):
        stamp = _utc(at)
        _check(rid == expected and focus.MIN_RELEASE <= rid <= ctx["release_id"]
               and (prev is None or prev < rid) and stamp <= ceiling and stamp.astimezone(PT).date() == tail)
        expected, ceiling = prev, stamp
        if not i:
            continue
        age = (tail-day).days
        if age == 0:
            selected.setdefault("intraday", (rid,tail,stamp))
        elif age in (1,2):
            # Descending release order. Keep the first release of the day,
            # even when a later candidate would have more complete receipts.
            selected[_PHASES[age]] = rid,tail,stamp
    _check(expected is None or chain[-1][2] < day)
    return selected


def _members(links, q, day):
    advertised, active = links[day,q.campaign_id,q.ad_group_id]
    children = frozenset(advertised)
    _check(active and len(children) == len(advertised) and len(set(active)) == len(active)
           and set(active) <= children <= focus.CHILDREN)
    return children


def _intraday(db, ctx, q, day, children):
    from v6_group_intraday_proof import read_links
    return read_links(db, ctx, q, day, children)


def _product(db, ctx, q, day, children, *, live=False):
    if live:
        links = _intraday(db,ctx,q,day,children)
        ref = ads.select_batches(db,ctx,day,day,q.profile_id,[ads.PRODUCT])[day,ads.PRODUCT,""]
    else:
        _check(day <= ctx["closed_through"] and day < ctx["last"])
        profile, links, refs = campaigns.require_focus_group(
            db,ctx,q.profile_id,q.campaign_id,q.ad_group_id,day,day,
            ad_type="SP",campaign_wide=False,return_links=True)
        _check(profile == q.profile_id)
        ref = refs[day]
    _check(_members(links,q,day) == children and ref.state == "captured"
           and native._batch(ctx,(day,ads.PRODUCT,""),ref) == "ok")
    count, distinct, valid = db.execute(_ROSTER,dict(
        bid=ref.batch_id,cid=q.campaign_id,gid=q.ad_group_id,profile=q.profile_id,
        day=str(day),children=sorted(children))).fetchone()
    _check(valid is True and distinct == len(children) and 0 < count <= ref.rows)
    return links, ref, count


def _current(db, ctx, q, day, verified_links, detail):
    _verified(ctx)
    scope = _scope(db,ctx)
    _check(q.store_id == ctx["store_id"] and q.release_id == ctx["release_id"]
           and q.profile_id == scope[2] and q.ad_type == "SP"
           and type(day) is date and ctx["first"] <= q.start <= day <= q.end <= ctx["last"]
           and day < ctx["last"] and day in ctx["batches"] and (q.end-q.start).days < 365
           and ctx["last"] == _utc(ctx["published"]).astimezone(PT).date()
           and all(_ID.fullmatch(v) for v in (q.profile_id,q.campaign_id,q.ad_group_id))
           and q.profile_id not in (q.campaign_id,q.ad_group_id))
    children = _members(verified_links,q,day)
    expected = dict(store_id=q.store_id,release_id=q.release_id,stage="preview",day=str(day),
                    start_date=str(q.start),end_date=str(q.end),campaign_id=q.campaign_id,
                    group_id=q.ad_group_id,window=q.window,ad_type="SP",timezone=PT.key,currency="USD",
                    shared=len(children)>1,attribution="openapi_window",basis="whole_group",
                    targeted_as_of=_cutoff(ctx))
    _check(all(detail[k] == v for k,v in expected.items())
           and _HASH.fullmatch(detail["source_digest"]) and _HASH.fullmatch(detail["evidence_id"])
           and (q.evidence_id is None or q.evidence_id == detail["evidence_id"]))
    item = detail["reports"]["product"]
    _check(item["status"] == "ready" and item["source"] == "openapi")
    links, ref, count = _product(db,ctx,q,day,children)
    # Recheck original positions, all children (including inactive products)
    # and the exact window values against the current displayed side.
    groups,_ = native._rows(db,scope,q.campaign_id,q.ad_group_id,native._columns(q.window),
                            {ref.batch_id:ref},{day:links[day,q.campaign_id,q.ad_group_id]})
    actual = native._sum(day,[ref],groups)
    actual["received_at"] = actual["received_at"].astimezone(PT).isoformat(timespec="microseconds")
    _check(actual == item and actual["rows"] == count)
    return scope, children


def _snapshot(db, ctx, q, day, phase, sample, scope, children):
    rid, tail, stamp = sample
    previous = publication.head(db,ctx,rid)
    _verified(previous)
    _check(all(previous[k] == ctx[k] for k in ("store_id","sid","scope_id","first",
           "effective_day","legacy_release_id","stage","release_kind"))
           and previous["release_id"] == rid < ctx["release_id"] and day in previous["batches"]
           and previous["last"] == tail and _utc(previous["published"]) == stamp
           and stamp < _utc(ctx["published"]) and tail == day+timedelta(days=_PHASES.index(phase)))
    selected = ads.Scope(day,day,q.profile_id,q.campaign_id,q.ad_group_id,
                         store_id=q.store_id,release_id=rid,ad_type="SP",window=q.window)
    links, product, count = _product(db,previous,selected,day,children,live=phase=="intraday")
    terms = ads.select_batches(db,previous,day,day,q.profile_id,[ads.QUERY])
    proof = {**terms, (day,ads.PRODUCT,""):product}
    group = native.compare(db,previous,scope,q.campaign_id,q.ad_group_id,[day],q.window,
                           links,refs=proof,source_day=day)
    item = group["source_reports"]["product"]
    _check(item["source"] == "openapi" and item["rows"] == count
           and item["status"] == ("intraday" if phase=="intraday" else "ready"))
    refs = [terms[day,ads.QUERY,k] for k in ads.VARIANTS[ads.QUERY]]
    headers = ads._headers(previous,selected,refs,"terms",dict(window_sources=group["evidence_id"]))
    headers["window_compare_at"] = _cutoff(previous)
    detail = ads._source_detail(db,previous,selected,day,links,headers,group)
    return dict(phase=phase,status="ready",release_id=rid,detail_digest=detail["detail_digest"],
                published_at=stamp.astimezone(PT).isoformat(timespec="microseconds"),
                targeted_as_of=headers["window_compare_at"],reports=detail["reports"])


def read(db,ctx,q,day,verified_links,current_detail):
    """No proof grants no history. A bad ancestor never replaces a good one."""
    signature = current_detail["detail_digest"]
    _check(_HASH.fullmatch(signature))
    result = dict(day=str(day),current_digest=signature,items=[])
    try:
        with db.transaction():
            scope, children = _current(db,ctx,q,day,verified_links,current_detail)
            selected = _phases(db,ctx,day)
    except _BAD:
        return result
    for phase in _PHASES:
        if phase not in selected:
            continue
        try:
            with db.transaction():
                item = _snapshot(db,ctx,q,day,phase,selected[phase],scope,children)
        except _BAD:
            item = dict(phase=phase,status="unavailable")
        result["items"].append(item)
    return result
