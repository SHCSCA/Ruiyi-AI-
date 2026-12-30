"""Owner-only receipt and dated membership evidence for SP search-term calendars."""
from collections import defaultdict
from datetime import timedelta
import re

import v6_focus as focus
from v6_ad_routes import ID, OK, QUERY, select_batches
from v6_metrics import InvalidEvidence
from v6_native_group_window import _batch
from v6_release import days, require
from v6_store import canonical, digest

VERSION = "term-proof/1"
VARIANTS = ("keyword", "target")


def _binding(db, ctx):
    scope = (ctx["store_id"], ctx["sid"], ctx["publish_id"])
    manifest = db.execute("""SELECT m.scope_version,m.ad_cutoff,m.first_day,m.last_day,c.catalog_id,
            r.through_day FROM w5.publish_manifest m
        LEFT JOIN w5.ad_catalog_release c USING(store_id,sid,marketplace,release_id)
        LEFT JOIN w5.ad_catalog_receipt r USING(store_id,sid,marketplace,scope_version,catalog_id)
        WHERE m.store_id=%s AND m.sid=%s AND m.marketplace='US' AND m.release_id=%s""", scope).fetchone()
    require(manifest and manifest[:2] == (ctx["scope_version"], ctx["published"]) and
            manifest[4] == ctx.get("ad_catalog_id") and
            (not manifest[4] or manifest[5] and manifest[5] <= manifest[3]), "term_manifest_mismatch")
    roster = db.execute("""SELECT child_asin,parent_asin FROM w5.sys_scope_rule
         WHERE store_id=%s AND sid=%s AND marketplace='US' AND scope_version=%s AND active""",
         (*scope[:2], manifest[0])).fetchall()
    owners = dict(roster)
    require(len(owners) == len(roster) == 28 and len(focus.PARENTS) == 4 and
            owners == {a:p for p in focus.PARENTS for a in focus.members(p)}, "term_scope_mismatch")
    signed = db.execute("""SELECT d.pacific_date,d.batch_id,s.parents,t.keyword_state,t.target_state,
                t.keyword_batch,t.target_batch FROM w5.publish_day d
        JOIN w5.ad_day_seal s USING(store_id,sid,marketplace,pacific_date,batch_id)
        LEFT JOIN w5.term_receipt t USING(store_id,sid,marketplace,pacific_date,batch_id)
        WHERE d.store_id=%s AND d.sid=%s AND d.marketplace='US' AND d.release_id=%s AND d.domain='ads'""", scope)
    calendar, receipts = {}, {}
    for day, batch, parents, *record in signed:
        require(set(parents) == focus.PARENTS, "term_seal_scope")
        calendar[day] = batch
        if record[0] is not None:
            receipts[day] = tuple(record)
    require(calendar == ctx["ad_days"] and set(calendar) == set(days(*manifest[2:4])) and
            1 <= len(calendar) <= 366, "term_day_binding")
    return scope, owners, manifest[5], receipts


def _grade(ctx, day, kind, ref):
    """Use exactly the same latest-batch, variant, pagination and PT rules as the fact projector."""
    if ref is None:
        return "missing", None
    try:
        if _batch(ctx, (day, QUERY, kind), ref) == "ok":
            return ref.state, ref.batch_id
    except InvalidEvidence:
        return "conflict", ref.batch_id
    return (ref.state if ref.state in ("missing", "unprojected", "intraday_only") else "conflict"), ref.batch_id


def _ranges(dates):
    """A late correction of two old dates must not rescan the intervening year."""
    start = end = None
    for day in sorted(dates):
        if end and day != end + timedelta(days=1):
            yield start, end
            start = None
        start = start or day
        end = day
    if start:
        yield start, end


def _read_receipts(source, ctx, profile, dates):
    result = {}
    for lo, hi in _ranges(dates):
        refs = select_batches(source, ctx, lo, hi, profile, [QUERY])
        for day in days(lo, hi):
            (kw, k), (target, t) = [
                _grade(ctx, day, kind, refs.get((day, QUERY, kind))) for kind in VARIANTS]
            if k and k == t:
                kw, target, k, t = "conflict", "conflict", None, None
            result[day] = (kw, target, k, t)
    return result


def _receipts(db, source, scope, ctx, profile, existing):
    new = _read_receipts(source, ctx, profile, ctx["ad_days"].keys() - existing.keys())
    if new:
        with db.cursor() as cur:
            cur.executemany("""INSERT INTO w5.term_receipt
                 (store_id,sid,marketplace,pacific_date,batch_id,keyword_state,target_state,keyword_batch,target_batch)
                 VALUES(%s,%s,'US',%s,%s,%s,%s,%s,%s)""",
                 [(*scope[:2], day, ctx["ad_days"][day], *record) for day, record in new.items()])
    return {**existing, **new}


def _valid(owners, parents, members):
    return bool(members and members <= owners.keys() and parents <= set(owners.values())
                and {owners[a] for a in members} <= parents)


def _identity(c, g):
    return bool(re.fullmatch(ID, c or "") and re.fullmatch(ID, g or ""))


def _ownership(owners, dates, daily, directory, membership, through):
    """Use the actual dated group first. A directory observation proves only its own day.

    Membership days prove only the named children. The directory's campaign-wide parents
    constrain authorization, but its other children cannot be backdated into those days.
    """
    groups, blocked = {}, set()
    for day, c, g, parents, asins, selected in daily:
        key = day, c, g
        family, members, active = set(parents), set(asins), set(selected)
        if (day not in dates or not _identity(c, g) or not _valid(owners, family, members)
                or {owners[a] for a in members} != family or not active or not active <= members):
            blocked.add(key)
            continue
        groups[key] = family, members, active
    primary = groups.keys() | blocked
    allowed = {}
    for c, g, parents, asins, observed in directory:
        family, members = set(parents), set(asins)
        if not _identity(c, g) or not _valid(owners, family, members) or not through or observed > through:
            continue
        allowed[c, g] = family, members
        key = observed, c, g
        if observed in dates:
            groups[key] = _combine(groups.get(key), family, members, key in primary)
    for c, g, parents, child, proven in membership:
        if (c, g) not in allowed:
            continue
        family, members = allowed[c, g]
        for day in proven:
            if day not in dates or day > through:
                continue
            key = day, c, g
            if child not in members or set(parents) != family:
                blocked.add(key)
                continue
            groups[key] = _combine(groups.get(key), family, {child}, key in primary)
    for key in blocked:
        groups.pop(key, None)
    # W9 stores the campaign-wide permission mask. A real group has its own
    # stricter grain: include every proven sibling in this group, not other groups.
    for key in primary & groups.keys():
        _, members, active = groups[key]
        groups[key] = {owners[a] for a in members}, members, active
    return groups, groups.keys() - primary


def _combine(prior, parents, asins, primary):
    if prior is None:
        return parents, asins, asins
    family, members, active = prior
    # Never let selection of a paused sibling expose another child's active group.
    return family | parents, members | asins, active if primary else active | asins


def _groups(db, scope, ctx, owners, through):
    daily = db.execute("""SELECT p.pacific_date,g.campaign_id,g.group_id,g.parents,g.asins,g.active_asins
        FROM w5.publish_day p CROSS JOIN LATERAL (
           SELECT campaign_id,group_id,parents,asins,active_asins FROM w5.dm_ad_group_daily x
           WHERE (x.store_id,x.sid,x.marketplace,x.pacific_date,x.batch_id)=
                 (p.store_id,p.sid,p.marketplace,p.pacific_date,p.batch_id) OFFSET 0
        ) g WHERE p.store_id=%s AND p.sid=%s AND p.marketplace='US' AND p.release_id=%s AND p.domain='ads'""", scope)
    directory, membership = (), ()
    if through:
        key = scope[0], ctx["ad_catalog_id"]
        directory = db.execute("""SELECT g.campaign_id,g.group_id,g.parents,g.asins,g.observed_day
            FROM w5.ad_directory g JOIN w5.ad_directory c USING(store_id,catalog_id,ad_type,campaign_id)
            WHERE g.store_id=%s AND g.catalog_id=%s AND g.ad_type='SP' AND g.group_id<>'' AND c.group_id=''
              AND c.parents=g.parents AND c.observed_day=g.observed_day AND g.asins<@c.asins""", key)
        membership = db.execute("""SELECT campaign_id,group_id,parents,child_asin,days FROM w5.ad_membership
            WHERE store_id=%s AND catalog_id=%s""", key)
    return _ownership(owners, ctx["ad_days"], daily, directory, membership, through)


def _unpublished(source, scope, profile, receipts, fallback):
    """No group fact means no projected terms. Never convert an orphan #10 row into a zero."""
    check = []
    for day, c, g in sorted(fallback):
        kw, target, k, t = receipts[day]
        if kw in OK and target in OK:
            if kw == "captured":
                check.append((day, c, g, k, "keyword"))
            if target == "captured":
                check.append((day, c, g, t, "target"))
    if not check:
        return set()
    args = (*map(list, zip(*check)), *scope[:2], profile, check[0][0], check[-1][0])
    return set(source.execute("""WITH picked AS (
         SELECT * FROM unnest(%s::date[],%s::text[],%s::text[],%s::text[],%s::text[]) p(day,c,g,bid,kind)
       ) SELECT p.day,p.c,p.g FROM picked p JOIN v6.sys_batch b ON b.batch_id=p.bid
       CROSS JOIN LATERAL (
         SELECT 1 FROM v6.dwd_ad_search_term_daily t
          WHERE t.store_id=%s AND t.sid=%s AND t.profile_id=%s AND t.ad_type='SP' AND t.source_report='SP_QUERY_WORD'
            AND t.scope_id=b.scope_id AND t.batch_id=p.bid AND t.report_date=p.day AND t.target_type=p.kind
            AND t.campaign_id=p.c AND t.ad_group_id=p.g AND t.report_date BETWEEN %s AND %s LIMIT 1
       ) hit""", args))


def _segments(groups):
    segments = defaultdict(list)
    for (day, c, g), member in groups.items():
        key = c, g, *(tuple(sorted(values)) for values in member)
        segments[key].append(day)
    rows = []
    for i, key in enumerate(sorted(segments)):
        c, g, parents, asins, active = key
        rows.append((c, g, i, list(parents), list(asins), list(active), sorted(segments[key])))
    return rows


def _pin(db, scope, ctx, rows):
    signature = digest(canonical([VERSION, *scope[:2], ctx["scope_version"],
                         [[*row[:-1], list(map(str, row[-1]))] for row in rows]]))
    found = db.execute("""SELECT count(*) FROM w5.term_membership
        WHERE store_id=%s AND sid=%s AND marketplace='US' AND calendar_id=%s""", (*scope[:2], signature)).fetchone()[0]
    if not found and rows:
        with db.cursor() as cur:
            cur.executemany("""INSERT INTO w5.term_membership
                (store_id,sid,marketplace,calendar_id,campaign_id,group_id,segment,parents,asins,active_asins,days)
                VALUES(%s,%s,'US',%s,%s,%s,%s,%s,%s,%s,%s)""",
                [(*scope[:2], signature, *row) for row in rows])
    else:
        require(found == len(rows), "incomplete_term_members")
    pinned = db.execute("""SELECT calendar_id FROM w5.term_release
        WHERE store_id=%s AND sid=%s AND marketplace='US' AND release_id=%s""", scope).fetchone()
    if pinned:
        require(pinned == (signature,), "term_release_conflict")
    else:
        db.execute("""INSERT INTO w5.term_release(store_id,sid,marketplace,release_id,calendar_id)
                       VALUES(%s,%s,'US',%s,%s)""", (*scope, signature))


def project(db, ctx, profile, *, source=None):
    """The publisher holds the W5 owner lock. A separate, read-only source is for isolated verification."""
    require(int(db.info.transaction_status) != 0, "term_owner_transaction_required")
    if source is not None:
        require(source.execute("SHOW transaction_read_only").fetchone() == ("on",), "term_source_read_only")
    else:
        source = db
    scope, owners, through, existing = _binding(db, ctx)
    receipts = _receipts(db, source, scope, ctx, profile, existing)
    groups, fallback = _groups(db, scope, ctx, owners, through)
    excluded = _unpublished(source, scope, profile, receipts, fallback)
    for key in excluded:
        groups.pop(key)
    rows = _segments(groups)
    _pin(db, scope, ctx, rows)
    return dict(checked_days=len(receipts), complete_days=sum(k in OK and t in OK for k, t, *_ in receipts.values()),
                new_days=len(receipts)-len(existing), group_days=len(groups), segments=len(rows), withheld=len(excluded))


def inherit(db, ctx, previous):
    """W10 verifies an unchanged ads calendar and W9 catalog before taking a product-only observation."""
    db.execute("""INSERT INTO w5.term_release(store_id,sid,marketplace,release_id,calendar_id)
        SELECT store_id,sid,marketplace,%s,calendar_id FROM w5.term_release
        WHERE store_id=%s AND sid=%s AND marketplace='US' AND release_id=%s""",
        (ctx["publish_id"], ctx["store_id"], ctx["sid"], previous))
