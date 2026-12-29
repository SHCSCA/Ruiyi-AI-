"""One child's verified review trail, in the caller's pinned read-only snapshot.

A later publication can carry an unrelated manual change, and a no-change
check can postdate the manifest it checked. Follow the selected day's batches
along the release ancestry, never the newest job or a sibling's timestamps.
"""
from datetime import date, datetime
from itertools import groupby
import re
from typing import NamedTuple

from psycopg import Error as DatabaseError

import v6_focus as focus
import v6_focus_calendar as calendar
import v6_focus_capture as capture
import v6_focus_openapi as api
import v6_focus_release as publication
from v6_focus_recheck_rules import RECORDED, ROLLING_FROM, compare
from v6_group_sources import _verified
from v6_metrics import PERFORMANCE, PT
from v6_release import require
from v6_store import canonical, digest


_VALUES = (*calendar._TOTALS, "acos", "tacos", "roas")
_HASH = re.compile("[a-f0-9]{64}")
# Keep the first rolling predecessor as evidence for the first closed review.
# Include unaccounted-for changes too: a corrupt approval can disappear from
# the accepted history view and must never turn into a clean empty result.
_PATH = """
    WITH RECURSIVE chain(id,prev,stamp,tail,bid,later) AS (
        SELECT m.release_id,m.previous_id,m.published_at,m.last_day,
               m.batches->>%(iso)s,%(cutoff)s::timestamptz
        FROM v6.focus_manifest m
        WHERE m.store_id=%(store)s AND m.sid=%(sid)s AND m.scope_id=%(scope)s
          AND m.release_id=%(release)s AND m.published_at=%(cutoff)s
          AND m.manifest_sha256=%(signature)s AND m.last_day=%(last)s
          AND m.batches->>%(iso)s=%(bid)s AND m.first_day=%(first)s
          AND m.effective_day=%(effective)s AND m.legacy_release_id=%(anchor)s
        UNION ALL
        SELECT p.release_id,p.previous_id,p.published_at,p.last_day,p.batches->>%(iso)s,c.stamp
        FROM chain c JOIN v6.focus_manifest p ON p.release_id=c.prev
        WHERE c.tail>=%(closed)s AND p.release_id<c.id AND p.published_at<=c.stamp
          AND p.last_day<=c.tail AND p.store_id=%(store)s AND p.sid=%(sid)s AND p.scope_id=%(scope)s
          AND p.first_day=%(first)s AND p.effective_day=%(effective)s AND p.legacy_release_id=%(anchor)s
    ), reviews AS MATERIALIZED (
        SELECT h.* FROM v6.focus_review_history h
        WHERE h.store_id=%(store)s AND h.sid=%(sid)s AND h.scope_id=%(scope)s
          AND h.report_date=%(day)s AND h.release_id<=%(release)s AND h.checked_at<=%(cutoff)s
    )
    SELECT c.id,c.prev,c.stamp,c.tail,c.bid,c.later,p.stamp,p.tail,p.bid,
           h.run_day,h.checkpoint,h.checked_at,h.prior_release_id,
           h.prior_batch_id,h.batch_id,h.changes,h.source_sha256
    FROM chain c LEFT JOIN chain p ON p.id=c.prev
    LEFT JOIN reviews h ON h.release_id=c.id
    WHERE c.tail>=%(closed)s AND (c.id=%(release)s OR h.release_id IS NOT NULL OR c.bid IS NULL
          OR (c.prev IS NOT NULL AND (p.id IS NULL OR c.bid IS DISTINCT FROM p.bid)))
    ORDER BY c.id DESC,h.checked_at DESC,h.checkpoint DESC
"""
_ORIGINAL = """
    SELECT content,byte_sha256,attrs FROM lx_source.receipt
    WHERE store_id=%s AND receipt_id=%s AND acquired_at=%s
      AND origin='lingxing-openapi' AND object_name=%s
"""


class _Step(NamedTuple):
    version: int
    previous: int | None
    published: datetime
    last: date
    bid: str
    later: datetime
    previous_at: datetime | None
    previous_last: date | None
    previous_bid: str | None
    run: date | None
    point: int | None
    checked: datetime | None
    prior: int | None
    old: str | None
    new: str | None
    changes: dict | None
    sha: str | None


def _check(ok):
    require(ok, "invalid_product_review_trail")


def _original(db, scope, day, step, before, after):
    # Read only a published replacement, never an unapproved job's bytes.
    raw, sha, attrs = db.execute(_ORIGINAL, (scope[0], step.new, step.checked, PERFORMANCE)).fetchone()
    _check(sha == step.sha == digest(raw) and attrs["day"] == str(day)
           and step.new == digest(canonical([scope[0], capture.OPENAPI_ORIGIN, PERFORMANCE, sha, attrs])))
    query = attrs["query"]
    if step.point == -1:
        _check(attrs["kind"] == "focus_manual_product_v1" and attrs["prior_batch_id"] == step.old
               and _HASH.fullmatch(attrs["job_id"]))
        # manual_decode checks the complete single-child or single-family
        # request, including ordering, echoes and all children in the response.
        selected = query["search_value"]
        parent = child = None
        if len(selected) == 1:
            child = selected[0]
        else:
            parent, = [p for p in focus.PARENTS if sorted(focus.members(p)) == selected]
        _, decoded = api.manual_decode(scope, day, query, raw, parent=parent, child=child)
        covered = {r["child_asin"]: r for r in decoded}
        _check(step.changes.keys() <= covered.keys())
        expected = [covered.get(r["child_asin"], r) for r in before]
    else:
        _check(attrs["kind"] == capture.KIND and attrs["source_kind"] == "response"
               and attrs["original"] is None and attrs["scope_sha256"] == capture._scope_hash(scope)
               and datetime.fromisoformat(attrs["at"]) == step.checked)
        _, expected = api.decode(scope, day, query, raw)
        covered = focus.CHILDREN
    _check(not compare(expected, after))
    return covered


def _one(db, scope, day, child, step, rows):
    manual = step.point == -1
    new_version = step.prior != step.version
    before_at = step.previous_at if new_version else step.published
    _check(step.run == step.last and step.new == step.bid and _HASH.fullmatch(step.sha)
           and step.checked <= step.later and isinstance(step.changes, dict)
           and bool(step.changes) == (step.old != step.new))
    if new_version:
        _check(step.prior == step.previous and step.old == step.previous_bid and step.checked <= step.published)
    else:
        _check(step.old == step.new)
    age = (step.run-day).days
    if manual:
        # The administrator can approve a preview after an intervening
        # publication or a Pacific midnight, if the day was still unchanged.
        _check(new_version and step.changes and 3 <= age <= 365
               and 3 <= (step.checked.astimezone(PT).date()-day).days <= age)
    else:
        _check(before_at <= step.checked and step.checked.astimezone(PT).date() == step.run
               and (step.point == 0 and 1 <= age <= 60 or step.point in RECORDED and age == step.point))
    before = rows(step.prior, before_at, step.old)
    after = rows(step.version, step.published, step.new) if new_version else before
    _, changes, products = calendar._compare(before, after, step.changes)
    if step.changes and child not in _original(db, scope, day, step, before, after):
        return None
    product, = [p for p in products if p["child_asin"] == child]
    fields = next((c["fields"] for c in changes if c["child_asin"] == child), [])
    return dict(checkpoint=step.point, run_day=step.run, checked_at=step.checked,
                from_id=step.prior, to_id=step.version, before_published_at=before_at,
                after_published_at=step.published, fields=fields,
                before={k: product["before"][k] for k in _VALUES},
                after={k: product["after"][k] for k in _VALUES})


def _trail(db, ctx, scope, day, child):
    # Older D+1/D+2 rolling replacements were not historical reviews.
    closed = min(day + 3*calendar.DAY, max(day + calendar.DAY, ROLLING_FROM))
    if ctx["last"] < closed:
        publication._verify_dates(db, ctx, day, day)
        return []
    wanted = ctx["batches"][day]
    args = dict(store=scope[0],sid=scope[1],scope=ctx["scope_id"],release=ctx["release_id"],
                cutoff=ctx["published"],signature=ctx["manifest_sha256"],bid=wanted,day=day,
                iso=str(day),last=ctx["last"],first=ctx["first"],closed=closed,
                anchor=ctx["legacy_release_id"],effective=ctx["effective_day"])
    edges = [_Step(*row) for row in db.execute(_PATH, args)]
    _check(edges and edges[0].version == ctx["release_id"])
    cache = {}

    def rows(version, stamp, bid):
        if version not in cache:
            ver = ctx if version == ctx["release_id"] else publication.head(db, ctx, version)
            _check(ver["release_id"] == version and ver["published"] == stamp)
            cache[version] = (stamp, bid, calendar._rows(db, ver, day, bid))
        t, key, data = cache[version]
        _check((t, key) == (stamp, bid))
        return data

    items = []
    for _, group in groupby(edges, key=lambda s: s.version):
        steps = list(group)
        edge = steps[0]
        _check(edge.bid == wanted and _HASH.fullmatch(wanted)
               and edge.published <= edge.later <= ctx["published"]
               and (edge.previous is None or edge.previous < edge.version
                    and edge.previous_at <= edge.published and edge.previous_last <= edge.last))
        # Only the initial import and the close of an intervening rolling
        # day can introduce a historical batch without a review.
        legacy_poll = (edge.last <= ROLLING_FROM and edge.last <= day + 2*calendar.DAY
                       and all(s.point is None for s in steps))
        if edge.previous is not None and edge.previous_last > day and not legacy_poll:
            _check(sum(s.old != s.new for s in steps) == int(edge.previous_bid != wanted))
        if edge.previous is not None and edge.previous_last > day:
            wanted = edge.previous_bid
        for step in steps:
            if step.point is not None:
                item = _one(db, scope, day, child, step, rows)
                if item is not None:
                    items.append(item)
    if ctx["release_id"] not in cache:
        publication._verify_dates(db, ctx, day, day)
    return items


def read(db, ctx, day, child):
    """The caller authorizes the product and holds a repeatable read-only snapshot."""
    _verified(ctx)
    _check(db.info.dbname == calendar.DATABASE and ctx["store_id"].lower() == calendar.STORE
           and ctx["scope_id"] == focus.data_scope(ctx["sid"])
           and type(ctx["release_id"]) is int and focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE
           and ctx["last"] == ctx["published"].astimezone(PT).date()
           and type(day) is date and ctx["first"] <= day <= ctx["last"] and day in ctx["batches"]
           and type(child) is str and child in focus.CHILDREN)
    scope = calendar.bound(db)
    _check(scope[:2] == (ctx["store_id"],ctx["sid"]))
    try:
        with db.transaction():
            items = _trail(db, ctx, scope, day, child)
    except (DatabaseError, ValueError, TypeError, KeyError, IndexError, ArithmeticError, AttributeError, RecursionError):
        return dict(status="unverified", items=[])
    return dict(status="ready" if items else "empty", items=items)
