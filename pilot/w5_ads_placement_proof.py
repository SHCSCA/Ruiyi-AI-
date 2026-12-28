"""Whole-campaign, explicit-window SP placement observations (#4).

Both entry points require the caller's campaign-wide, date-specific product
authorization in this same read-only transaction. A group ID is not a filter
for the campaign's placements. Never pool the campaign and group reports.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, localcontext
import re

from lx_collect_routes import Job
from lx_contract import V3_VERSION, strict_loads
import v6_ad_routes as ads
from v6_campaigns import Options
import v6_focus as focus
import v6_focus_settings as settings
from v6_group_archive import _scope
from v6_group_compare import _FIELDS, _COUNTS
from v6_group_sources import _verified
from v6_metrics import PT, VERSION, report_rate
from v6_native_group_window import _batch, _columns, _utc
from v6_operation_summary import _safe, _private
from v6_release import days, require
from v6_sp_campaign_reference import _amounts
from v6_sp_group_references import _INVALID
from v6_store import canonical, digest, scope_of


# Check complete page counts and account identity, then return only original
# positions for the authorized campaign. An alias can veto, never grant access.
_PAGES = """
    WITH wanted AS (
        SELECT * FROM unnest(%(days)s::text[],%(bids)s::text[]) AS w(day,bid)
    )
    SELECT w.bid,p.page_no,p.request,p.total,p.row_count,p.observed_at,
           count(o.row_no),coalesce(max(o.row_no),0),
           bool_and(o.row_no IS NULL OR (
               o.raw_payload->>'profile_id'=%(profile)s AND o.raw_payload->>'report_date'=w.day
               AND o.raw_payload->>'campaign_id' ~ '^[1-9][0-9]{0,30}$'
               AND coalesce(o.raw_payload->>'sid',%(sid_text)s)=%(sid_text)s
               AND coalesce(o.raw_payload->>'currency_code','USD')='USD'
               AND coalesce(o.raw_payload->>'currency','USD')='USD'
               AND lower(coalesce(o.raw_payload->>'sponsored_type','sp'))='sp') IS TRUE),
           jsonb_agg(jsonb_build_array(o.row_no,o.raw_payload::text) ORDER BY o.row_no)
              FILTER (WHERE o.raw_payload->>'campaign_id'=%(campaign)s
                         OR o.raw_payload->>'campaignId'=%(campaign)s)
      FROM wanted w JOIN v6.ods_response p ON p.batch_id=w.bid
      LEFT JOIN v6.ods_record o USING(batch_id,page_no)
     GROUP BY w.bid,p.page_no,p.request,p.total,p.row_count,p.observed_at
     ORDER BY w.bid,p.page_no
"""
_PROJECTED = """
    SELECT d.batch_id,d.scope_id,d.report_date,d.campaign_id,d.placement_code,d.placement_raw,
           d.captured_at,d.raw_payload::text,{columns}
      FROM v6.dwd_ad_placement_daily d
     WHERE d.store_id=%(store)s AND d.sid=%(sid)s AND d.profile_id=%(profile)s AND d.ad_type='SP'
       AND d.report_date BETWEEN %(first)s AND %(last)s AND d.batch_id=ANY(%(bids)s::text[])
       AND (d.campaign_id=%(campaign)s OR d.raw_payload->>'campaign_id'=%(campaign)s
            OR d.raw_payload->>'campaignId'=%(campaign)s)
"""
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9 .()/_-]{0,95}")


def _check(ok):
    require(ok, "invalid_sp_placement_reference")


def _blank(status):
    return dict(source=None, status=status, received_at=None, rows=None, items=[], total=None)


def _metrics(values):
    def rate(top, bottom, scale=1):
        a, b = values[top], values[bottom]
        return report_rate(a*scale/b) if a is not None and b is not None and b > 0 else None
    return dict(values=values, display=dict(cpc=rate("cost", "clicks"), acos=rate("cost", "sales", 100),
                                          roas=rate("sales", "cost")))


def _day(scope, q, ref, columns, pages, projected):
    original, positions, cursors = {}, set(), set()
    n = 0
    previous = _utc(ref.first_received_at)
    job = Job(4, scope[1], str(ref.day), scope[2])
    identity = Options(start_date=ref.day, campaign_id=q.campaign_id)
    _check(pages and _utc(pages[0][4]) == previous)
    for index, (page, req, total, size, at, actual, last, valid, picked) in enumerate(pages, 1):
        stamp = _utc(at)
        _check(valid is True and type(page) is int and page == index and type(total) is int and total == ref.rows
               and type(size) is int and size == actual == last and 0 <= size <= ref.rows
               and (size > 0 or ref.rows == 0) and previous <= stamp <= _utc(ref.received_at)
               and type(req.get("length")) is int and req["length"] >= max(1, size)
               and req.get("report_date") == str(ref.day)
               and scope_of(job.path, req)["filters"] == scope_of(job.path, job.filters)["filters"])
        cursor = req.get("cursor_sha256")
        if "offset" in req:
            _check(not cursor and type(req["offset"]) is int and req["offset"] == n)
        elif index > 1:
            _check(type(cursor) is str and re.fullmatch("[0-9a-f]{64}", cursor) and cursor not in cursors)
            cursors.add(cursor)
        else:
            _check(not cursor)
        n += size
        previous = stamp
        for ordinal, text in picked or ():
            _check(type(ordinal) is int and 1 <= ordinal <= size and (page, ordinal) not in positions)
            positions.add((page, ordinal))
            raw = strict_loads(text)
            code = raw["placement_type"]
            _check(_CODE.fullmatch(code) and code == code.strip() and code not in original
                   and raw.get("placementType", code) == code and not re.search(r"[a-fA-F0-9]{24}|[0-9]{10}", code)
                   and _safe(code, _private(raw, scope[2])) == code)
            original[code] = (stamp, text, _amounts(raw, scope, identity, columns))
    _check(previous == _utc(ref.received_at) and n == ref.rows and len(projected) == len(original))
    items = []
    with localcontext() as precision:
        precision.prec = 110
        for key, day, cid, code, wire_code, at, text, *values in projected:
            _check((key, day, cid, code) == (ref.scope_id, ref.day, q.campaign_id, wire_code))
            stamp, payload, expected = original.pop(code)
            _check(stamp == _utc(at) and text == payload and expected == values
                   and all(x is None or type(x) in (int, Decimal) for x in values))
            items.append(dict(placement=code, **_metrics(dict(zip(_FIELDS, expected, strict=True)))))
        _check(not original)
        items.sort(key=lambda r: r["placement"])
        total = None
        if items:
            sums = {}
            for field in _FIELDS:
                numbers = [r["values"][field] for r in items]
                sums[field] = None if None in numbers else sum(numbers, 0 if field in _COUNTS else Decimal(0))
                if field in _COUNTS and sums[field] is not None:
                    _check(sums[field] <= 2**53-1)
            total = _metrics(sums)
    status = ("empty" if ref.rows == 0 else "no_record" if not items else
              "intraday" if ref.reason == "intraday_as_of_release" else "ready")
    return dict(source="openapi", status=status, received_at=ref.received_at,
                rows=len(items), items=items, total=total)


def _many(db, ctx, scope, q, refs):
    columns = _columns(q.window)
    expected = days(q.start, q.end)
    result = {day: _blank("unavailable") for day in expected}
    seen, approved = set(), {}
    for ref in refs:
        if ref.endpoint != ads.PLACEMENT:
            continue
        day = ref.day
        _check(day in result and day not in seen)
        seen.add(day)
        try:
            state = _batch(ctx, (day, ads.PLACEMENT, ""), ref)
            if state != "ok":
                result[day] = _blank(state)
                continue
            job = Job(4, scope[1], str(day), scope[2])
            request_scope = dict(scope_of(job.path, job.filters), profile_id=scope[2])
            if ref.scope_id != digest(canonical(request_scope)) or ref.contract_version != VERSION+"+"+V3_VERSION:
                continue
        except _INVALID:
            continue
        _check(ref.batch_id not in approved)
        approved[ref.batch_id] = ref
    if not approved:
        return result
    args = dict(days=[str(r.day) for r in approved.values()], bids=list(approved), first=q.start, last=q.end,
                store=scope[0], sid=scope[1], sid_text=str(scope[1]), profile=scope[2], campaign=q.campaign_id)
    by_page, by_fact = defaultdict(list), defaultdict(list)
    for bid, *row in db.execute(_PAGES, args):
        _check(bid in approved)
        by_page[bid].append(row)
    sql = _PROJECTED.format(columns=",".join("d."+name for name in columns))
    for bid, *row in db.execute(sql, args):
        _check(bid in approved)
        by_fact[bid].append(row)
    for bid, ref in approved.items():
        try:
            result[ref.day] = _day(scope, q, ref, columns, by_page[bid], by_fact[bid])
        except _INVALID:
            # Withhold the whole affected day, without dropping verified peers.
            continue
    return result


def read_many(db, ctx, scope, refs):
    """The group caller has already checked campaign-wide access for *each* day."""
    _verified(ctx)
    bound = _scope(db, ctx)
    _check(isinstance(scope, ads.Scope) and scope.ad_type == "SP"
           and (scope.store_id, scope.profile_id, scope.release_id) == (bound[0], bound[2], ctx["release_id"])
           and type(scope.release_id) is int and focus.MIN_RELEASE <= scope.release_id <= focus.MAX_RELEASE
           and all(type(x) is str and re.fullmatch(ads.ID, x) for x in (scope.campaign_id, scope.ad_group_id))
           and scope.profile_id not in (scope.campaign_id, scope.ad_group_id)
           and type(scope.start) is type(scope.end) is date and ctx["first"] <= scope.start <= scope.end <= ctx["last"]
           and (scope.end-scope.start).days < 365 and all(d in ctx["batches"] for d in days(scope.start, scope.end))
           and ctx["last"] == ctx["published"].astimezone(PT).date() and ctx.get("intraday") is True
           and ctx["closed_through"] == ctx["last"]-timedelta(days=1))
    return _many(db, ctx, bound, scope, refs)


def read(db, ctx, q):
    """One authorized product/campaign-day. Never return other campaign identifiers."""
    _check(isinstance(q, Options) and type(q.start_date) is date and q.start_date == q.end_date
           and isinstance(q.store_id, str) and type(q.release_id) is int and q.ad_group_id is None
           and all(type(v) is str for v in (q.campaign_id, q.profile_id)) and q.start_date in ctx["batches"])
    bound = settings._scope(db, ctx, q)
    _check(q.profile_id == bound[2] and ctx["last"] == ctx["published"].astimezone(PT).date()
           and ctx.get("intraday") is True and ctx["closed_through"] == ctx["last"]-timedelta(days=1))
    _columns(q.window)
    day = q.start_date
    picked = ads.select_batches(db, ctx, day, day, q.profile_id, [ads.PLACEMENT])
    span = ads.Scope(day, day, q.profile_id, q.campaign_id, None, bound[0], q.release_id, q.window)
    return _many(db, ctx, bound, span, picked.values())[day]
