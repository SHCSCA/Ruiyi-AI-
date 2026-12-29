"""Prove an archived ad receipt's original product binding after a recheck.

Only changed product batches use this path.  Walk the pinned F manifest back
through actual predecessors. A different batch on an intervening date mapping
must be justified by the exact immutable review edge, never just by age.
"""
from datetime import date, datetime
import re

import v6_focus as focus
from v6_release import manifest_hash, require


_HASH = re.compile("[0-9a-f]{64}")
_HAS_HISTORY = "SELECT to_regclass('v6.focus_review_history') IS NOT NULL"


def _query(manual):
    # The combined view proves the original job's base manifest, unchanged
    # intervening days and final approval. Only its manual edge may predate
    # the immediately preceding publication. Keep the automatic guard intact.
    history="v6.focus_review_history" if manual else "v6.focus_recheck"
    timing="k.checked_at BETWEEN p.published_at AND a.stamp"
    if manual:
        timing=f"({timing} OR (k.checkpoint=-1 AND k.checked_at<=a.stamp))"
    return f"""
    WITH RECURSIVE requested(day,original,current_batch) AS (
        SELECT * FROM unnest(%s::date[],%s::text[],%s::text[])
    ), path(day,original,bid,id,prev,stamp,last_day,store_id,sid,scope_id,anchor,first_day,effective_day) AS (
        SELECT r.day,r.original,r.current_batch,m.release_id,m.previous_id,m.published_at,
               m.last_day,m.store_id,m.sid,m.scope_id,m.legacy_release_id,m.first_day,m.effective_day
        FROM requested r JOIN v6.focus_manifest m ON m.batches->>r.day::text=r.current_batch
        WHERE m.store_id=%s AND m.sid=%s AND m.scope_id=%s AND m.release_id=%s
          AND m.published_at=%s AND m.manifest_sha256=%s AND r.day BETWEEN m.first_day AND m.last_day-1
        UNION ALL
        SELECT a.day,a.original,p.batches->>a.day::text,p.release_id,p.previous_id,p.published_at,
               p.last_day,p.store_id,p.sid,p.scope_id,p.legacy_release_id,p.first_day,p.effective_day
        FROM path a JOIN v6.focus_manifest p ON p.release_id=a.prev
          AND p.store_id=a.store_id AND p.sid=a.sid AND p.scope_id=a.scope_id
          AND p.legacy_release_id=a.anchor AND p.first_day=a.first_day AND p.effective_day=a.effective_day
          AND p.release_id<a.id AND p.published_at<=a.stamp AND p.last_day<=a.last_day
        LEFT JOIN {history} k ON k.store_id=a.store_id AND k.sid=a.sid AND k.scope_id=a.scope_id
          AND k.report_date=a.day AND k.release_id=a.id AND k.prior_release_id=p.release_id
          AND k.batch_id=a.bid AND k.prior_batch_id=p.batches->>a.day::text
          AND k.prior_batch_id<>k.batch_id AND k.changes<>'{{}}'::jsonb
          AND k.run_day=a.last_day AND {timing}
        WHERE a.bid<>a.original AND a.day BETWEEN p.first_day AND p.last_day-1
          AND (p.batches->>a.day::text=a.bid OR k.batch_id IS NOT NULL)
    ), pins AS (
        SELECT day,bid,store_id,sid,scope_id,min(stamp) AS first_use
        FROM path GROUP BY day,bid,store_id,sid,scope_id
    )
    SELECT p.day,p.bid,d.parent_asin,d.child_asin,d.ads_sp_cost
    FROM pins p LEFT JOIN LATERAL (
        SELECT f.parent_asin,f.child_asin,f.ads_sp_cost
        FROM v6.focus_product_daily f
        WHERE f.store_id=p.store_id AND f.sid=p.sid AND f.scope_id=p.scope_id
          AND f.report_date=p.day AND f.batch_id=p.bid AND f.currency_code='USD'
          AND f.source_scope='asin' AND f.captured_at<=p.first_use
          AND (f.captured_at AT TIME ZONE 'America/Los_Angeles')::date>p.day
        OFFSET 0
    ) d ON TRUE
"""


_LINEAGE=_query(False)
_REVIEW_LINEAGE=_query(True)


def _check(value):
    require(value, "invalid_focus_ad_lineage")


def controls(db, ctx, scope, changes):
    """Check the review schema and verify all changed batch triples together.

    Return original per-child SP controls only for replaying the old proof.
    The business report still uses its own independent, unmodified ad bytes.
    """
    if not changes:
        return {}
    _check(focus.independent() and ctx and ctx.get("release_kind")=="focus" and ctx["stage"]=="preview"
           and scope[:2]==(ctx["store_id"],ctx["sid"]) and scope[0].lower()=="gotonovo-us"
           and ctx["scope_id"]==focus.data_scope(scope[1]) and type(ctx.get("release_id")) is int
           and focus.MIN_RELEASE<ctx["release_id"]<=focus.MAX_RELEASE
           and isinstance(ctx.get("published"),datetime) and ctx["published"].utcoffset() is not None
           and ctx.get("manifest_sha256")==manifest_hash(ctx["stage"],scope[0],ctx["scope_id"],ctx["batches"]))
    expected = set()
    for day,original,batch in changes:
        _check(type(day) is date and ctx["first"]<=day<=ctx["closed_through"]
               and original!=batch==ctx["batches"].get(day)
               and all(isinstance(v,str) and _HASH.fullmatch(v) for v in (original,batch)))
        expected.update(((day,original),(day,batch)))
    args = (*[list(v) for v in zip(*sorted(changes),strict=True)],*scope[:2],ctx["scope_id"],
            ctx["release_id"],ctx.get("product_published",ctx["published"]),ctx["manifest_sha256"])
    rows = {}
    installed=db.execute(_HAS_HISTORY).fetchone()
    _check(installed in ((True,), (False,)))
    query=_REVIEW_LINEAGE if installed[0] else _LINEAGE
    for day,batch,parent,child,cost in db.execute(query,args):
        group = rows.setdefault((day,batch),{})
        _check(child in focus.members(parent) and child not in group)
        group[child] = cost
    _check(expected<=rows.keys() and all(row.keys()==focus.CHILDREN for row in rows.values()))
    return {(day,old):rows[day,old] for day,old,_ in changes}
