"""Independent OpenAPI SP group, keyword and targeting observations.

Run inside the caller's pinned, read-only transaction. Product membership grants
access to one group-day only. Never filter its money by a child or a search term.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
import re

from lx_collect_routes import Job, PATHS
from lx_contract import V3_VERSION, strict_loads
import v6_ad_routes as ads
import v6_focus as focus
from v6_group_archive import _scope
from v6_group_compare import _blank, _side, _FIELDS, _COUNTS
from v6_group_sources import _verified
from v6_metrics import VERSION, decimal
from v6_native_group_window import _batch, _columns, _utc
from v6_release import require
from v6_store import canonical, digest, scope_of


_ROLES = {"group": 5, "keyword": 7, "target": 8}
_OBJECTS = {7: ("keyword_id", "keywordId", "keyword_text", "match_type"),
            8: ("target_id", "targetId", "targeting_expression", "targeting_type")}
_ID = re.compile(ads.ID)
_AMOUNT = re.compile(r"[+]?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?")
_INVALID = (ValueError, TypeError, KeyError, ArithmeticError, AttributeError, IndexError, RecursionError)

_HEADER_SQL = """
    SELECT {day}batch_id,endpoint,scope_id,scope,sid,currency,contract_version,received_at,source_kind,
           state,(verified_at IS NOT NULL AND verified_at>=received_at),expected_rows,received_rows,
           page_count,(issues->'blocking' IS DISTINCT FROM '[]'::jsonb)
    FROM v6.sys_batch WHERE store_id=%s AND sid=%s AND endpoint=ANY(%s::text[])
      AND first_day={dates} AND last_day=first_day AND received_at<=%s AND verified_at<=%s
"""
_HEADERS = _HEADER_SQL.format(day="", dates="%s")
_MANY_HEADERS = _HEADER_SQL.format(day="first_day,", dates="ANY(%s::date[])")
# As in archive.daily, validate all page counts and the account before looking
# up a group. Do not use its default-column guard: these receipts permit decimal
# strings, and the explicit attribution window is independent of default sales.
_PAGES = """
    SELECT p.batch_id,p.page_no,p.request,p.total,p.row_count,p.observed_at,
           count(o.row_no),coalesce(max(o.row_no),0),
           bool_and(o.row_no IS NULL OR (
               o.raw_payload->>'profile_id'=%s AND o.raw_payload->>'report_date'=wanted.day_iso
               AND o.raw_payload->>'campaign_id' ~ '^[1-9][0-9]{0,30}$'
               AND o.raw_payload->>'ad_group_id' ~ '^[1-9][0-9]{0,30}$') IS TRUE)
    FROM unnest(%s::text[],%s::text[]) AS wanted(day_iso,batch_id)
    JOIN v6.ods_response p USING(batch_id)
    LEFT JOIN v6.ods_record o USING(batch_id,page_no)
    GROUP BY p.batch_id,p.page_no,p.request,p.total,p.row_count,p.observed_at
    ORDER BY p.batch_id,p.page_no
"""
_ROWS = """
    SELECT o.batch_id,o.page_no,o.row_no,o.raw_payload::text
    FROM v6.ods_record o WHERE o.batch_id=ANY(%s::text[])
      AND o.raw_payload->>'profile_id'=%s AND o.raw_payload->>'campaign_id'=%s
      AND o.raw_payload->>'ad_group_id'=%s
    ORDER BY o.batch_id,o.page_no,o.row_no
"""


def _check(ok):
    require(ok, "invalid_sp_group_reference")


def _choose(ctx, q, day, trace, options, chosen):
    for role, i in _ROLES.items():
        job = Job(i, ctx["sid"], str(day), q.profile_id)
        candidates = options[job.path]
        if not candidates:
            continue
        newest = max(map(ads.Candidate.rank, candidates))
        winners = [b for b in candidates if b.rank() == newest]
        trace[role] = [sorted((b.batch_id, b.scope_id, b.version, _utc(b.received_at).isoformat(),
                               b.source, b.state, b.received, b.pages) for b in winners)]
        b = winners[0]
        expected = dict(scope_of(job.path, job.filters), profile_id=q.profile_id)
        if (len(winners) == 1 and b.scope == expected and b.scope_id == digest(canonical(expected))
                and b.sid == ctx["sid"] and b.currency == "USD" and b.source == "response"
                and b.version == VERSION + "+" + V3_VERSION and b.verified and not b.blocking
                and b.state in ads.OK and b.expected == b.received and b.received >= 0
                and (b.state == "empty") == (b.received == 0) and b.pages >= 1):
            _check(b.batch_id not in chosen)
            chosen[b.batch_id] = day, role, b


def _select(db, ctx, q, dates, traces):
    cutoff = ctx["published"]
    paths = [PATHS[i] for i in _ROLES.values()]
    many = len(dates) > 1
    args = q.store_id, ctx["sid"], paths, list(dates) if many else dates[0], cutoff, cutoff
    options = {day: defaultdict(list) for day in dates}
    for row in db.execute(_MANY_HEADERS if many else _HEADERS, args):
        day = row[0] if many else dates[0]
        _check(day in options)
        b = ads.Candidate(*(row[1:] if many else row))
        if b.profile in (None, q.profile_id):
            options[day][b.endpoint].append(b)
    chosen = {}
    for day in dates:
        _choose(ctx, q, day, traces[day], options[day], chosen)
    good = {day: {} for day in dates}
    if not chosen:
        return good
    # Every page is checked against its own batch's day, including rows
    # outside the requested group. Membership in a set of dates is insufficient.
    bids = list(chosen)
    pages, damaged = defaultdict(list), set()
    for bid, page, req, total, n, at, actual, last, valid in db.execute(
            _PAGES, (q.profile_id, [str(chosen[k][0]) for k in bids], bids)):
        _check(bid in chosen)
        if valid is not True or not n == actual == last:
            damaged.add(bid)
        pages[bid].append((page, req, total, n, at))
    for bid, (day, role, b) in chosen.items():
        try:
            items = pages[bid]
            _check(bid not in damaged and ads._pages_ok(b, day, day, items))
            ref = ads.Batch(day, b.endpoint, "", b.state, bid, b.scope_id, b.received_at,
                            b.version, b.source, rows=b.received)
            ref = ads._day_evidence(ref, cutoff, min(p[-1] for p in items))
            _check(_batch(ctx, (day, b.endpoint, ""), ref) == "ok")
            traces[day][role].append([[p, digest(canonical(req)), n, _utc(at).isoformat()]
                                      for p, req, _, n, at in items])
            good[day][bid] = role, ref, {p: n for p, _, _, n, _ in items}
        except _INVALID:
            continue
    return good


def _metric(value, field):
    if value is None:
        return None
    if field in _COUNTS:
        _check(type(value) is int and 0 <= value <= 2**53-1)
        return value
    _check(not isinstance(value, str) or _AMOUNT.fullmatch(value))
    n = decimal(value, field)
    _check(n >= 0 and n.adjusted() < 30 and n.as_tuple().exponent >= -18)
    return n


def _identity(raw, sid, q, day, ep):
    _check(type(raw) is dict and raw["report_date"] == str(day)
           and raw.get("sponsored_type", "sp") in ("SP", "sp")
           and str(raw.get("sid", sid)) == str(sid)
           and all(raw.get(k) in (None, "USD") for k in ("currency_code", "currency")))
    for name, alias, value in (("profile_id", "profileId", q.profile_id),
                               ("campaign_id", "campaignId", q.campaign_id),
                               ("ad_group_id", "adGroupId", q.ad_group_id)):
        _check(type(raw[name]) is int and str(raw[name]) == value and str(raw.get(alias, value)) == value)
    if ep == 5:
        return q.ad_group_id
    key, alias, text, subtype = _OBJECTS[ep]
    obj = raw[key]
    _check(type(obj) is int and _ID.fullmatch(str(obj)) and str(raw.get(alias, obj)) == str(obj)
           and isinstance(raw[text], str) and isinstance(raw[subtype], str))
    return obj


def _summarize(ctx, q, role, ref, pages, rows, columns):
    identities, positions = set(), set()
    totals = [0 if k in _COUNTS else Decimal(0) for k in _FIELDS]
    with localcontext() as math:
        math.prec = 100
        for page, ordinal, raw in rows:
            _check(type(page) is type(ordinal) is int and 1 <= ordinal <= pages[page]
                   and (page, ordinal) not in positions)
            positions.add((page, ordinal))
            ident = _identity(raw, ctx["sid"], q, ref.day, _ROLES[role])
            _check(ident not in identities)
            identities.add(ident)
            for i, (field, column) in enumerate(zip(_FIELDS, columns, strict=True)):
                value = _metric(raw.get(column), field)
                totals[i] = None if value is None or totals[i] is None else totals[i] + value
    return _side(ref.day, "openapi", ref.received_at, ref.rows, len(rows), totals)


def _result(ctx, q, day, scope, link, columns, trace, good, records):
    advertised, selected = link
    sides = {r: _blank("unavailable" if r in trace else "missing") for r in _ROLES}
    for bid, (role, ref, pages) in good.items():
        try:
            rows = [(p, n, strict_loads(payload)) for p, n, payload in records[bid]]
            trace[role].append([[p, n, digest(canonical(raw))] for p, n, raw in rows])
            sides[role] = _summarize(ctx, q, role, ref, pages, rows, columns)
        except _INVALID:
            continue
    pin = digest(canonical(["sp-group-references/1", *scope, q.release_id, ctx["manifest_sha256"],
                            _utc(ctx["published"]).isoformat(), str(q.start), str(q.end), str(day),
                            q.campaign_id, q.ad_group_id, q.window, sorted(advertised), sorted(selected), trace,
                            {r: s["status"] for r, s in sides.items()}]))
    return sides, pin


def read_many(db, ctx, q, dates, verified_links):
    """Read one contiguous page. The digest remains bound to the full query range."""
    _verified(ctx)
    columns = _columns(q.window)
    pair = q.campaign_id, q.ad_group_id
    _check(q.ad_type == "SP" and q.store_id == ctx["store_id"] and q.release_id == ctx["release_id"]
           and focus.MIN_RELEASE <= q.release_id <= focus.MAX_RELEASE
           and all(type(x) is str and _ID.fullmatch(x) for x in (q.profile_id, *pair))
           and q.profile_id not in pair and type(q.start) is type(q.end) is date
           and isinstance(dates, (list, tuple)) and 1 <= len(dates) <= 31
           and all(type(d) is date and (d-dates[0]).days == i for i, d in enumerate(dates))
           and ctx["first"] <= q.start <= dates[0] <= dates[-1] <= q.end <= ctx["last"]
           and (q.end-q.start).days < 365)
    links = {}
    for day in dates:
        key = (day, *pair)
        _check(day in ctx["batches"] and key in verified_links)
        advertised, selected = verified_links[key]
        _check(selected and set(selected) <= set(advertised) <= focus.CHILDREN
               and len(set(selected)) == len(selected) and len(set(advertised)) == len(advertised))
        links[day] = advertised, selected
    scope = _scope(db, ctx)
    _check(scope[2] == q.profile_id)
    traces = {day: {} for day in dates}
    good = _select(db, ctx, q, dates, traces)
    bids = [bid for group in good.values() for bid, (_, ref, _) in group.items() if ref.rows]
    records = defaultdict(list)
    if bids:
        allowed = set(bids)
        for bid, page, ordinal, raw in db.execute(_ROWS, (bids, q.profile_id, *pair)):
            _check(bid in allowed)
            records[bid].append((page, ordinal, raw))
    return {day: _result(ctx, q, day, scope, links[day], columns, traces[day], good[day], records)
            for day in dates}


def read(db, ctx, q, day, verified_links):
    """Return three independent sides plus a pin for this authorized day."""
    return read_many(db, ctx, q, [day], verified_links)[day]
