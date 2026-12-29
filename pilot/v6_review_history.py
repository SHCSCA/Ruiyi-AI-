"""Receipt times and review metadata for selected children of a pinned PC release.

A manual approval can replace just part of the day. Its new batch timestamp is
not the time of the rows carried over from a predecessor. Keep an automatic
no-change check separate from the timestamp of those unchanged sources.
"""
from collections import defaultdict
from datetime import date, datetime, timezone

import v6_focus as focus
from v6_focus_schema import COLUMNS
from v6_focus_recheck_rules import RECORDED
from v6_metrics import PT
from v6_release import manifest_hash


_FIELDS = frozenset((*COLUMNS, "seller_skus"))
_INSTALLED = "SELECT to_regclass('v6.focus_review_history') IS NOT NULL"
# Resolve ancestry once for the whole requested period. The view binds manual
# results to the exact accepted job, its original request and final manifest.
# Do not return any sibling ASIN or sibling-only field to the caller.
_HISTORY = """
    WITH RECURSIVE requested(day,bid) AS (
        SELECT * FROM unnest(%(days)s::date[],%(keys)s::text[])
    ), relevant AS MATERIALIZED (
        SELECT h.* FROM v6.focus_review_history h JOIN requested r ON r.day=h.report_date
        WHERE h.store_id=%(store)s AND h.sid=%(sid)s AND h.scope_id=%(scope)s
          AND h.checked_at<=%(published)s AND h.release_id<=%(release)s
    ), ancestors(id,prev,stamp,earliest) AS (
        SELECT m.release_id,m.previous_id,m.published_at,a.lo
        FROM v6.focus_manifest m
        CROSS JOIN (SELECT min(prior_release_id) AS lo FROM relevant) a
        WHERE m.store_id=%(store)s AND m.sid=%(sid)s AND m.scope_id=%(scope)s
          AND m.release_id=%(release)s AND m.published_at=%(published)s
          AND m.manifest_sha256=%(signature)s AND a.lo IS NOT NULL
        UNION ALL
        SELECT p.release_id,p.previous_id,p.published_at,a.earliest
        FROM ancestors a JOIN v6.focus_manifest p ON p.release_id=a.prev
        WHERE p.release_id<a.id AND p.release_id>=a.earliest AND p.published_at<=a.stamp
          AND p.store_id=%(store)s AND p.sid=%(sid)s AND p.scope_id=%(scope)s
    )
    SELECT h.report_date,h.batch_id,h.prior_batch_id,h.release_id,h.checkpoint,h.checked_at,
           o.received_at,b.received_at,
           ARRAY(SELECT c FROM unnest(%(children)s::text[]) AS x(c)
                 WHERE h.checkpoint<>-1 OR (t.attrs#>'{query,search_value}') ? c),
           COALESCE((SELECT jsonb_object_agg(k,v) FROM jsonb_each(h.changes) AS f(k,v)
                     WHERE k=ANY(%(children)s::text[])), '{}'::jsonb)
    FROM relevant h JOIN ancestors a ON a.id=h.release_id
    JOIN v6.focus_origin o ON o.store_id=h.store_id AND o.sid=h.sid AND o.scope_id=h.scope_id
         AND o.report_date=h.report_date AND o.batch_id=h.batch_id
    JOIN v6.focus_origin b ON b.store_id=h.store_id AND b.sid=h.sid AND b.scope_id=h.scope_id
         AND b.report_date=h.report_date AND b.batch_id=h.prior_batch_id
    LEFT JOIN lx_source.receipt t ON h.checkpoint=-1 AND t.store_id=h.store_id
         AND t.receipt_id=h.batch_id AND t.attrs->>'kind'='focus_manual_product_v1'
    WHERE (a.prev=h.prior_release_id OR (h.release_id=h.prior_release_id AND h.batch_id=h.prior_batch_id))
      AND o.verified_at<=a.stamp AND b.verified_at<=a.stamp
      AND (h.checkpoint<>-1 OR t.receipt_id IS NOT NULL)
    ORDER BY h.report_date,h.release_id DESC,h.checked_at DESC
"""


def _time(stamp):
    return stamp.astimezone(PT).isoformat(timespec="seconds")


def _summary(batch, received, children, history):
    # _HISTORY orders checks newest first, including automatic matches
    # against an unchanged batch. Only follow the pinned day's own chain.
    checks = defaultdict(list)
    for row in history:
        checks[row[0]].append(row)
    if batch not in checks:
        return None
    latest = newer = None
    sources = {}
    remaining = set(children)
    key, stamp = batch, received
    seen = set()
    while remaining and key in checks:
        if key in seen:
            return None
        seen.add(key)
        for row in checks[key]:
            _, prior, version, kind, _, original, previous, covered, changed = row
            if original != stamp or (newer is not None and version >= newer):
                return None
            # An edit to an unrelated sibling carries the selected rows.
            # A family check explicitly covering them counts even if none
            # changed. Neither case moves the source clock of a carried row.
            if latest is None and covered:
                latest = row
            if key != prior:
                break
        else:
            break
        if kind != -1:
            break
        newer = version
        carried = remaining.difference(changed)
        if remaining != carried:
            sources[key] = stamp
        remaining = carried
        key, stamp = prior, previous
    if remaining:
        sources[key] = stamp
    checkpoint, checked, reviewed, changes = None, None, (), {}
    if latest:
        _, _, _, checkpoint, checked, _, _, reviewed, changes = latest
    totals={"amount","spend","ad_sales_amount"}
    return dict(reviewed_at=_time(checked) if reviewed else None, checkpoint=checkpoint if reviewed else None,
                changed_amount_children=sum(bool(totals.intersection(v)) for v in changes.values()),
                changed_children=len(changes), changed_metrics=sorted({k for fields in changes.values() for k in fields}),
                scope_children=len(reviewed), mixed_source=len(sources)>1,
                oldest_at=_time(min(sources.values())), selected_at=_time(max(sources.values())))


def read(db, ctx, rows, children):
    """Return authorized daily annotations only. No change to the caller's release or receipts."""
    if not focus.independent() or not ctx or ctx.get("release_kind") != "focus" or not rows or not children:
        return {}
    selected = frozenset(children)
    if (ctx.get("stage") != "preview" or ctx.get("store_id", "").lower() != "gotonovo-us"
            or not selected <= focus.CHILDREN or type(ctx.get("sid")) is not int or ctx["sid"] <= 0
            or ctx.get("scope_id") != focus.data_scope(ctx["sid"]) or type(ctx.get("release_id")) is not int
            or not focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE
            or not isinstance(ctx.get("published"), datetime) or ctx["published"].utcoffset() is None
            or not isinstance(ctx.get("batches"), dict) or ctx.get("manifest_sha256") !=
            manifest_hash(ctx["stage"],ctx["store_id"],ctx["scope_id"],ctx["batches"])):
        return {}
    published = ctx["published"].astimezone(timezone.utc)
    inputs = {}
    for day, batch, stamp, _ in rows:
        if (type(day) is not date or day in inputs or ctx["batches"].get(day) != batch
                or not isinstance(stamp, datetime) or stamp.utcoffset() is None):
            return {}
        if stamp.astimezone(timezone.utc) <= published:
            inputs[day] = batch, stamp.astimezone(timezone.utc)
    if not inputs or db.execute(_INSTALLED).fetchone() != (True,):
        return {}
    args = dict(days=list(inputs), keys=[bid for bid,_ in inputs.values()], children=sorted(selected),
                store=ctx["store_id"], sid=ctx["sid"], scope=ctx["scope_id"], release=ctx["release_id"],
                published=published, signature=ctx["manifest_sha256"])
    by_day = defaultdict(list)
    for day,bid,prior,release,k,at,current,previous,reviewed,changes in db.execute(_HISTORY,args):
        if (day not in inputs or release > ctx["release_id"] or k not in (-1,0,*RECORDED)
                or not isinstance(changes,dict) or not changes.keys() <= set(reviewed) <= selected
                or any(not isinstance(fields,list) or not fields or not set(fields)<=_FIELDS
                       for fields in changes.values())):
            continue
        checked, stamp, old = (t.astimezone(timezone.utc) for t in (at,current,previous))
        if not old <= stamp <= checked <= published or (bid != prior and stamp != checked):
            continue
        by_day[day].append((bid,prior,release,k,checked,stamp,old,reviewed,changes))
    result = {}
    for day, history in by_day.items():
        data = _summary(*inputs[day],selected,history)
        if data:
            result[day] = data
    return result
