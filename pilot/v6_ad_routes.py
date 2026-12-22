"""Read-only, release-bound advertising evidence. No legacy files."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
import re
import json

from fastapi import APIRouter, Depends, HTTPException, Request

import v6_context
import v6_focus as focus
from v6_ad_compare import Batch as Candidate, WINDOWS
from v6_ad_facts import LOG, PLACEMENT, PRODUCT, QUERY, TABLE, LEVELS, METRICS
from v6_data_routes import response
from v6_metrics import InvalidEvidence, PT, display, instant
from v6_release import days
from v6_store import canonical, connect, digest, scope_of


_SCOPE_KEYS = {"store_id", "release_id", "start_date", "end_date", "profile_id",
               "campaign_id", "ad_group_id", "window", "ad_type", "evidence_id"}
_PAGE_KEYS = {"page", "page_size"}
_TERM_KEYS = _PAGE_KEYS | {"query", "target_type", "target_id"}
_MODE_KEYS = {
    "daypart": set(), "group": set(), "archive-plan": set(),
    "timeline": _PAGE_KEYS | {"action_type", "object_type", "include_campaign", "include_configuration",
                              "placement_before"},
    "terms": _TERM_KEYS | {"search","compare_group","source_day","source_digest",
                           "source_start","source_end","history_digest"},
    "term-days": _TERM_KEYS | {"detail_date"},
    "negatives": _PAGE_KEYS | {"search", "include_campaign"},
    "negative-days": _PAGE_KEYS | {"search", "include_campaign", "detail_date"},
}


async def _guard_request(request: Request):
    # FastAPI otherwise drops misspelled query keys. A silently ignored filter
    # can change the attribution window or present whole-group data as a subset.
    params = request.query_params
    mode = request.url.path.rsplit("/", 1)[-1]
    if focus.active() and (mode=="archive-plan" or params.get("ad_type")!="SP"
                           or not params.get("campaign_id") or not params.get("ad_group_id")):
        raise HTTPException(403,"仅开放已核实归属的试点 SP 广告组。")
    if any(len(params.getlist(k)) != 1 for k in params):
        raise HTTPException(422, "ambiguous_ad_filter")
    if mode == "daypart" and set(params) - _SCOPE_KEYS:
        raise HTTPException(422, "unsupported_daypart_filter")
    if set(params) & {"parent_asin", "child_asin", "asin", "seller_sku", "sku", "unassigned", "category"}:
        # Product association is a discovery filter, never a pro-rata allocation.
        raise HTTPException(422, "asin_filter_not_supported_at_ad_grain")
    if mode not in _MODE_KEYS or set(params).difference(_SCOPE_KEYS, _MODE_KEYS[mode]):
        raise HTTPException(422, "unsupported_ad_filter")


router = APIRouter(prefix="/api/v2/ads", dependencies=[Depends(_guard_request)])
VARIANTS = {
    PRODUCT: ("",), PLACEMENT: ("",), QUERY: ("keyword", "target"),
    LOG: ("campaigns", "adGroups", "productAds", "keywords", "targets", "negativeKeywords", "negativeTargets"),
}
ID = r"^[1-9][0-9]{0,30}$"
OK = {"captured", "empty"}
STEMS = ("orders", "sales", "units", "same_orders", "same_sales", "same_units")
BASE = ("impressions", "clicks", "cost")
COLUMNS = BASE + STEMS + tuple(f"{k}_{w}d" for w in WINDOWS for k in STEMS)
assert set(COLUMNS) <= set(METRICS)


def _time(value):
    return value.astimezone(PT).isoformat() if value else None


@dataclass(frozen=True)
class Batch:
    day: date
    endpoint: str
    variant: str
    state: str = "missing"
    batch_id: str | None = None
    scope_id: str | None = None
    received_at: datetime | None = None
    contract_version: str | None = None
    source: str | None = None
    reason: str | None = None
    rows: int | None = None
    first_received_at: datetime | None = None

    def evidence(self):
        return dict(day=str(self.day), endpoint=self.endpoint, variant=self.variant, state=self.state,
                    batch_id=self.batch_id, scope_id=self.scope_id, received_at=_time(self.received_at),
                    contract_version=self.contract_version, source=self.source, batch_rows=self.rows,
                    reason=self.reason,first_received_at=_time(self.first_received_at))


def _variant(b):
    if b.endpoint == QUERY:
        return b.filters.get("target_type")
    if b.endpoint == LOG:
        return b.filters.get("operate_type")
    return ""


def _scope_ok(b, ctx):
    filters = b.filters
    allowed = {"sid", "profile_id", "sponsored_type"}
    if b.endpoint == LOG:
        allowed.update(("log_source", "operate_type"))
        if filters.get("log_source") != "all" or str(filters.get("sponsored_type", "")).lower() != "sp":
            return False
    else:
        allowed.add("show_detail")
        if str(filters.get("show_detail")) != "1":
            return False
        if b.endpoint == QUERY:
            allowed.add("target_type")
    return (not b.scope.keys() - {"endpoint", "filters", "profile_id", "zone"}
            and not filters.keys() - allowed and b.scope.get("endpoint") == b.endpoint
            and b.scope.get("zone") == PT.key and b.scope_id == digest(canonical(b.scope))
            and ("profile_id" not in filters or str(filters["profile_id"]) == b.profile)
            and str(filters.get("sid")) == str(ctx["sid"]) and b.sid == ctx["sid"]
            and b.currency == "USD" and b.source in {"extracted", "response"})


def _pick(candidates, ctx, start, end, profile, endpoints):
    """Choose exactly one receipt per PT date and role. A newer failure blocks fallback."""
    slots = {(d, e, v): [] for e in endpoints for d in days(start, end) for v in VARIANTS[e]}
    for b, first, last in candidates:
        if (b.endpoint not in endpoints or b.received_at > ctx["published"]
                or b.profile is not None and b.profile != profile
                or str(b.filters.get("sponsored_type", "sp")).lower() != "sp"):
            continue
        variant = _variant(b)
        if (variant not in VARIANTS[b.endpoint] or b.endpoint != LOG and first != last
                or max(first, start) > min(last, end)):
            continue
        for day in days(max(first, start), min(last, end)):
            slots[day, b.endpoint, variant].append((b, first, last))
    result, selected = {}, {}
    for key, options in slots.items():
        if not options:
            result[key] = Batch(*key)
            continue
        options.sort(key=lambda x: x[0].rank(), reverse=True)
        b, first, last = options[0]
        if len(options) > 1 and b.rank() == options[1][0].rank():
            result[key] = Batch(*key, state="conflict", reason="ambiguous_latest_batch")
            continue
        item = Batch(*key, state=b.state, batch_id=b.batch_id, scope_id=b.scope_id,
                     received_at=b.received_at, contract_version=b.version, source=b.source,
                     rows=b.received)
        if not _scope_ok(b, ctx):
            item = replace(item, state="conflict", reason="incompatible_request_scope")
        elif (b.state not in OK or b.expected != b.received or b.blocking or not b.verified
              or b.pages < 1 or b.received < 0 or (b.state == "empty") != (b.received == 0)):
            item = replace(item, state="conflict", reason="incomplete_or_blocked_batch")
        elif not b.profile and b.state == "empty":
            item = replace(item, state="missing", reason="empty_profile_unproven")
        else:
            selected[b.batch_id] = b, first, last
        result[key] = item
    return result, selected


def _pages_ok(candidate, first, last, pages):
    if len(pages) != candidate.pages:
        return False
    count, cursors = 0, set()
    for n, (page, request, total, rows, captured_at) in enumerate(pages, 1):
        expected = (None if candidate.endpoint.endswith("/autoRuleLogs") and n < candidate.pages
                    else candidate.expected)
        if (n != page or total != expected or captured_at > candidate.received_at
                or rows < 0 or rows == 0 and candidate.state != "empty"
                or scope_of(candidate.endpoint, request)["filters"] != candidate.filters):
            return False
        if candidate.endpoint == LOG:
            if request.get("start_date") != str(first) or request.get("end_date") != str(last):
                return False
        elif candidate.endpoint.endswith("/autoRuleLogs"):
            if request.get("startDate") != str(first) or request.get("endDate") != str(last):
                return False
        elif request.get("report_date") != str(first):
            return False
        cursor = request.get("cursor_sha256")
        if "offset" in request:
            if cursor or request["offset"] != count:
                return False
        elif n > 1:
            if not cursor or cursor in cursors:
                return False
            cursors.add(cursor)
        elif cursor:
            return False
        count += rows
    return count == candidate.received and max(r[-1] for r in pages) == candidate.received_at


def _projection_counts(db, ctx, profile, endpoint, selected):
    """A projected batch is atomic. Check the full source range even for a one-day slice."""
    group = [(b, first, last) for b, first, last in selected.values()
             if b.endpoint == endpoint and b.state == "captured"]
    if not group:
        return {}
    data = [dict(bid=b.batch_id, scope=b.scope_id, lo=str(first), hi=str(last), received=b.received_at.isoformat(),
                 variant=LEVELS[_variant(b)] if endpoint == LOG else _variant(b))
            for b, first, last in group]
    field = "event_date_pst" if endpoint == LOG else "report_date"
    guard = {
        QUERY: "d.source_report='SP_QUERY_WORD' AND d.target_type=p.variant AND d.query_raw=d.query_term",
        PRODUCT: "d.source_report='SP_PRODUCT_AD'",
        PLACEMENT: "d.placement_code=d.placement_raw",
        LOG: """d.object_type=p.variant AND d.occurred_at<=o.observed_at AND d.captured_at=o.observed_at
                AND r.row_no<=o.row_count AND d.raw_payload=r.raw_payload
                AND split_part(d.event_id,':',1)=p.bid
                AND d.event_id ~ '^[a-f0-9]{64}:[1-9][0-9]*:[1-9][0-9]*:[1-9][0-9]*$'
                AND (d.occurred_at AT TIME ZONE 'America/Los_Angeles')::date=d.event_date_pst""",
    }[endpoint]
    # Only primitive fields are sent to jsonb_to_recordset. Keep the exact
    # scope hash and the evidence signature separate from this SQL parameter.
    args = (json.dumps(data, separators=(",", ":")), ctx["sid"], profile, ctx["store_id"],
            min(x[1] for x in group), max(x[2] for x in group))
    picked = """WITH picked AS (SELECT * FROM jsonb_to_recordset(%s::jsonb)
           AS p(bid text,scope text,lo date,hi date,received timestamptz,variant text))"""
    valid = f"""bool_and(coalesce(d.sid=%s AND d.ad_type='SP' AND d.profile_id=%s
                      AND d.captured_at<=p.received AND ({guard}),false))"""
    if endpoint == QUERY and all(first == last for _, first, last in group):
        # The leading PK columns locate one full daily receipt. Validate every
        # row, including other campaigns, terms and targets, without sorting
        # the whole date range by text batch IDs. Absent batches still fail.
        rows = db.execute(f"""
            {picked}
            SELECT p.bid,a.n,a.ok FROM picked p
            CROSS JOIN LATERAL (
                SELECT count(*) AS n,{valid} AS ok
                FROM v6.{TABLE[endpoint]} d
                WHERE d.store_id=%s AND d.report_date BETWEEN %s AND %s
                  AND d.scope_id=p.scope AND d.batch_id=p.bid AND d.report_date=p.lo
            ) a WHERE p.lo=p.hi AND a.n>0""", args)
        return {bid: (n, ok) for bid, n, ok in rows}
    # One log record may describe multiple changed fields. Its page/ordinal
    # remains in the event id. Do not collapse two independent source records.
    # A row's compound page:ordinal key is delimited by the writer. Sorting
    # these small byte strings avoids PostgreSQL's composite-record comparator.
    source_count = ("""count(DISTINCT (split_part(d.event_id,':',2)||':'||
                                      split_part(d.event_id,':',3)) COLLATE "C")"""
                    if endpoint == LOG else "count(*)")
    # A full log can span several pages fetched at different times. Preserve
    # invalid projections in the validation result even when no original row
    # exists. Never cast a malformed or out-of-range ordinal into an integer.
    source_join = ""
    if endpoint == LOG:
        source_join = """
        LEFT JOIN v6.ods_response o ON o.batch_id=d.batch_id AND o.page_no=
            CASE WHEN split_part(d.event_id,':',2) ~ '^[1-9][0-9]{0,8}$'
                 THEN split_part(d.event_id,':',2)::integer END
        LEFT JOIN v6.ods_record r ON (r.batch_id,r.page_no)=(o.batch_id,o.page_no) AND r.row_no=
            CASE WHEN split_part(d.event_id,':',3) ~ '^[1-9][0-9]{0,8}$'
                 THEN split_part(d.event_id,':',3)::integer END"""
    rows = db.execute(f"""
        {picked}
        SELECT p.bid,{source_count},{valid}
        FROM v6.{TABLE[endpoint]} d JOIN picked p ON d.batch_id=p.bid AND d.scope_id=p.scope
           AND d.{field} BETWEEN p.lo AND p.hi
        {source_join}
        WHERE d.store_id=%s AND d.{field} BETWEEN %s AND %s
        GROUP BY p.bid""", args)
    return {bid: (n, valid) for bid, n, valid in rows}


def _day_evidence(ref, published, first_seen):
    """Grade a verified receipt per PT day, relative to this release, not today's clock."""
    # The earliest page matters: a last page after midnight cannot close earlier
    # pages collected intraday. A multi-day log may close only its earlier days.
    ref = replace(ref, first_received_at=first_seen)
    observed_day = first_seen.astimezone(PT).date()
    release_day = published.astimezone(PT).date()
    if ref.day > release_day or observed_day < ref.day:
        return replace(ref, state="conflict", reason="capture_before_report_day")
    if ref.day == release_day:
        return replace(ref, reason="intraday_as_of_release")
    if observed_day == ref.day:
        return replace(ref, state="intraday_only", reason="post_close_recapture_required")
    return ref


_selection_window=ContextVar("ad_selection_window",default=None)


@contextmanager
def repeated_selection(db,ctx):
    """Reuse frozen report descriptors within one synchronous repeatable read.

    Store only account batch selection, before any campaign-specific fold
    resolution or product authorization. Never carry it across transactions.
    """
    selected={}
    token=_selection_window.set((db,ctx,selected))
    try:
        yield
    finally:
        selected.clear()
        _selection_window.reset(token)


def select_batches(db, ctx, start, end, profile_id, endpoints):
    """Shared query contract for SP lists and details. Keys are (date, endpoint, variant)."""
    if (not re.fullmatch(ID, profile_id or "") or not endpoints or set(endpoints) - VARIANTS.keys()
            or end < start):
        raise InvalidEvidence("invalid_ad_selection")
    window=_selection_window.get()
    if window is None or window[0] is not db or window[1] is not ctx:
        return _select_batches(db,ctx,start,end,profile_id,endpoints)
    key=(ctx["store_id"],ctx["sid"],ctx["release_id"],ctx["scope_id"],
         ctx["published"].astimezone(timezone.utc),start,end,profile_id,tuple(endpoints))
    memo=window[2]
    if key not in memo:
        memo[key]=_select_batches(db,ctx,start,end,profile_id,endpoints)
    return memo[key].copy()


def _select_batches(db,ctx,start,end,profile_id,endpoints):
    rows = db.execute("""
        SELECT batch_id,endpoint,scope_id,scope,sid,currency,contract_version,received_at,
            source_kind,state,(verified_at IS NOT NULL AND verified_at>=received_at),expected_rows,received_rows,page_count,
            (issues->'blocking' IS DISTINCT FROM '[]'::jsonb),first_day,last_day
        FROM v6.sys_batch
        WHERE store_id=%s AND sid=%s AND endpoint=ANY(%s::text[]) AND first_day<=%s AND last_day>=%s
          AND received_at<=%s AND verified_at<=%s""",
        (ctx["store_id"], ctx["sid"], list(endpoints), end, start, ctx["published"], ctx["published"]))
    candidates = ((Candidate(*r[:-2]), r[-2], r[-1]) for r in rows)
    result, selected = _pick(candidates, ctx, start, end, profile_id, endpoints)
    if not selected:
        return result
    pages = defaultdict(list)
    for row in db.execute("""SELECT batch_id,page_no,request,total,row_count,observed_at
                  FROM v6.ods_response WHERE batch_id=ANY(%s::text[]) ORDER BY batch_id,page_no""",
                          (list(selected),)):
        pages[row[0]].append(row[1:])
    first_seen = {bid: min(page[-1] for page in pages[bid]) for bid, args in selected.items()
                  if _pages_ok(*args, pages[bid])}
    counts = {}
    for endpoint in endpoints:
        counts.update(_projection_counts(db, ctx, profile_id, endpoint, selected))
    wall_days={}
    if LOG in endpoints:
        from v6_fold_selection import account_days,reviewed_window
        for bid,entry in selected.items():
            batch=entry[0]
            if bid not in first_seen or batch.endpoint!=LOG:
                continue
            n,valid=counts.get(bid,(0,False))
            if reviewed_window(entry):
                dates=account_days(db,ctx,profile_id,entry,n,valid)
                if dates:
                    wall_days[bid]=dates
                else:
                    counts[bid]=(n,False)
    for k, ref in result.items():
        if ref.state not in OK:
            continue
        if ref.batch_id not in first_seen:
            result[k] = replace(ref, state="conflict", reason="incomplete_pages")
        elif ref.state == "captured":
            n, profile_ok = counts.get(ref.batch_id, (0, False))
            if n != ref.rows and ref.batch_id not in wall_days:
                result[k] = replace(ref, state="unprojected", reason="projection_count_mismatch")
            elif not profile_ok:
                result[k] = replace(ref, state="conflict", reason="projection_scope_mismatch")
        if result[k].state in OK:
            result[k] = _day_evidence(ref, ctx["published"], first_seen[ref.batch_id])
            if ref.day in wall_days.get(ref.batch_id,()) and not result[k].reason:
                result[k]=replace(result[k],state="unprojected",reason="ambiguous_pacific_time")
    return result


@dataclass(frozen=True)
class Scope:
    start: date
    end: date
    profile_id: str
    campaign_id: str | None = None
    ad_group_id: str | None = None
    store_id: str | None = None
    release_id: int | None = None
    window: int = 7
    evidence_id: str | None = None
    ad_type: str = "SP"


def _scope(start_date: date, end_date: date, profile_id: str,
           campaign_id: str | None = None, ad_group_id: str | None = None,
           store_id: str | None = None, release_id: int | None = None,
           window: int = 7, ad_type: str = "SP", evidence_id: str | None = None):
    if ad_type not in ("SP", "SB", "SD"):
        raise HTTPException(422, "unsupported_ad_type")
    if not 0 <= (end_date - start_date).days < 366 or window not in WINDOWS:
        raise HTTPException(422, "invalid_report_period_or_window")
    if not profile_id or any(v is not None and not re.fullmatch(ID, v)
                             for v in (profile_id, campaign_id, ad_group_id)):
        raise HTTPException(422, "invalid_ad_identifier")
    if release_id is not None and not 1 <= release_id < 2**63:
        raise HTTPException(422, "invalid_release_request")
    if evidence_id is not None and not re.fullmatch("[0-9a-f]{64}", evidence_id):
        raise HTTPException(422, "invalid_evidence_id")
    return Scope(start_date, end_date, profile_id, campaign_id, ad_group_id,
                 store_id, release_id, window, evidence_id, ad_type)


def _status(refs):
    valid = sum(b.state in OK for b in refs)
    if not valid:
        return "unavailable"
    if valid < len(refs):
        return "partial"
    return "ready" if any(b.state == "captured" for b in refs) else "empty"


def _negative_in_period(ctx, q, ref):
    """Keep #53 selection release-pinned, but never read an out-of-scope snapshot.

    A later snapshot cannot establish a prior configuration. Neither can an
    earlier snapshot replace an ineligible winner. Multi-page receipts must
    fit entirely within the authorized Pacific days.
    """
    if not focus.active() or q.ad_type != "SP" or ref.state == "missing" and ref.received_at is None:
        return ref
    last = ref.received_at
    first = ref.first_received_at or last
    reason = "snapshot_time_unverified"
    if (all(isinstance(v, datetime) and v.utcoffset() is not None for v in (first, last))
            and first <= last <= ctx["published"] and ref.day == last.astimezone(PT).date()):
        if q.start <= first.astimezone(PT).date() <= ref.day <= q.end:
            return ref
        reason = "snapshot_outside_period"
    # Never pass the identity, count, clocks or page key to the public reply.
    return Batch(q.end, ref.endpoint, ref.variant, reason=reason)


def _negative_page_allowed(q, ref, observed):
    """Legacy single-page receipts may lack a separate first-page stamp."""
    try:
        at = instant(observed)
        return (ref.state == "captured" and q.start <= at.astimezone(PT).date() <= q.end
                and at <= ref.received_at and (ref.first_received_at is None or ref.first_received_at <= at))
    except (InvalidEvidence, ValueError, TypeError, OverflowError):
        return False


def _live_term_dates(refs):
    # A complete set of query-word receipts can still be an in-progress
    # Pacific day. Never infer the day from the browser or the current time.
    return {r.day for r in refs if r.endpoint == QUERY and r.state in OK
            and r.reason == "intraday_as_of_release"}


def _headers(ctx, q, refs, mode, filters):
    by_day = defaultdict(list)
    for b in refs:
        by_day[b.day].append(b)
    evidence = [b.evidence() for b in refs]
    query = dict(store_id=ctx["store_id"], release_id=ctx["release_id"], stage=ctx["stage"],
                 published_at=_time(ctx["published"]), start_date=str(q.start), end_date=str(q.end),
                 profile_id=q.profile_id, campaign_id=q.campaign_id, ad_group_id=q.ad_group_id,
                 ad_type=q.ad_type, window=q.window)
    # Page and offset are deliberately absent. Pin all filters, the release and the actual receipts.
    # All public fields in this preimage are strings, integers, booleans or null.
    # Keep exactly the original canonical key order and hash.
    signature = digest(json.dumps([mode, query, filters, evidence], sort_keys=True,
                                  ensure_ascii=False, allow_nan=False, separators=(",",":")))
    if q.evidence_id is not None and q.evidence_id != signature:
        raise HTTPException(409, "ad_evidence_changed")
    live = _live_term_dates(refs) if q.ad_type == "SP" and mode in ("terms", "term-days") else set()
    coverage = []
    for day, group in sorted(by_day.items()):
        card = dict(day=str(day), status=_status(group),
                    available=sum(r.state in OK for r in group), required=len(group))
        if day in live:
            # Only call a report empty if all requested variants were received
            # and all were empty. A missing second variant is never an empty one.
            card.update(intraday=True, receipt_status=card["status"], status="partial")
        coverage.append(card)
    result = {**query, "timezone": PT.key, "currency": "USD", "status": _status(refs),
              "evidence_id": signature, "evidence": evidence, "coverage": coverage}
    if live:
        result.update(status="partial", intraday_days=len(live),
                      intraday_empty_days=sum(c.get("receipt_status") == "empty" for c in coverage))
    return result


def _facts(ctx, q, refs, endpoint, *, query=None, target_type=None, target_id=None,
           search="", include_campaign=True, action_type=None, object_type=None):
    if q.ad_type != "SP":
        from v6_ad_archive import report_facts
        return report_facts(q, refs, endpoint, query, target_type, target_id, search)
    # A multi-day operation receipt is joined once for each selected local day.
    # A complete newer overlap replaces only the corresponding local day and role.
    picked = [dict(bid=b.batch_id, scope=b.scope_id, day=str(b.day))
              for b in refs if b.endpoint == endpoint and b.state == "captured"]
    day = "event_date_pst" if endpoint == LOG else "report_date"
    where = [f"d.{day} BETWEEN %s AND %s", "d.store_id=%s", "d.sid=%s",
             "d.ad_type='SP'", "d.profile_id=%s"]
    args = [json.dumps(picked, separators=(",", ":")), q.start, q.end, ctx["store_id"], ctx["sid"], q.profile_id]
    if q.campaign_id:
        where.append("d.campaign_id=%s")
        args.append(q.campaign_id)
    if endpoint == LOG:
        where.append("""(d.ad_group_id=%s OR (d.ad_group_id='' AND
                   ((d.object_type='AD_GROUP' AND d.object_id=%s) OR
                    (%s AND (d.object_type='CAMPAIGN' OR
                        (d.object_type IN ('NEGATIVE_KEYWORD','NEGATIVE_TARGET')
                         AND d.raw_payload->'ad_group_id'='null'::jsonb))))))""")
        args.extend([q.ad_group_id, q.ad_group_id, include_campaign])
        if focus.independent():
            # Keep the field drill-down consistent with the verified native
            # timeline. A blank group alone does not establish the level.
            where.append("""(d.ad_group_id<>'' OR
                  d.object_type NOT IN ('NEGATIVE_KEYWORD','NEGATIVE_TARGET') OR
                  (d.object_type='NEGATIVE_KEYWORD'
                   AND d.raw_payload->>'operate_type'='campaignNegativeKeywords'
                   AND d.raw_payload->'ad_group_id'='null'::jsonb
                   AND d.raw_payload->>'ad_group_name' IS NULL
                   AND d.raw_payload->>'profile_id'=d.profile_id
                   AND d.raw_payload->>'campaign_id'=d.campaign_id
                   AND d.raw_payload->>'object_id'=d.object_id AND d.object_id<>d.campaign_id))""")
        where.append("d.context_note IS DISTINCT FROM 'unchanged'")
        for key, value in (("action_type", action_type), ("object_type", object_type)):
            if value:
                where.append(f"d.{key}=%s")
                args.append(value)
    elif endpoint != PLACEMENT and q.ad_group_id:
        where.append("d.ad_group_id=%s")
        args.append(q.ad_group_id)
    if endpoint == QUERY:
        if query is not None:
            # A captured SP batch has passed query_raw=query_term for every
            # row. Use the indexed key as well as the byte-exact raw test.
            where.append("d.query_term=%s")
            args.append(query)
        for key, value in (("query_raw", query), ("target_type", target_type), ("target_id", target_id)):
            if value is not None:
                where.append(f'd.{key} COLLATE "C"=%s')
                args.append(value)
        if search:
            # Literal substring, never a caller-supplied LIKE pattern or regular expression.
            where.append("strpos(lower(d.query_raw), lower(%s))>0")
            args.append(search)
    prefix = f"""WITH picked AS (
            SELECT * FROM jsonb_to_recordset(%s::jsonb) AS p(bid text,scope text,day date)
        ), facts AS (
            SELECT d.* FROM v6.{TABLE[endpoint]} d JOIN picked p
              ON d.batch_id=p.bid AND d.scope_id=p.scope AND d.{day}=p.day
            WHERE {' AND '.join(where)}
        )"""
    return prefix, args


def _rows(db, sql, args):
    cursor = db.execute(sql, args)
    keys = [col.name for col in cursor.description]
    return [dict(zip(keys, row)) for row in cursor]


def _paged(db, sql, args, order, page, size):
    # The LEFT JOIN retains the count even for a page past the last item.
    data = _rows(db, sql + f"""
        SELECT c.n,z.* FROM (SELECT count(*) AS n FROM result) c
        LEFT JOIN LATERAL (SELECT true AS present,* FROM result ORDER BY {order}
                          LIMIT %s OFFSET %s) z ON true ORDER BY {order}""",
                 [*args, size, (page - 1) * size])
    total = data[0]["n"]
    items = []
    for r in data:
        if r.pop("present"):
            del r["n"]
            items.append(r)
    return dict(page=page, page_size=size, total=total, has_more=page * size < total, items=items)


def _sums():
    return ",".join(f"CASE WHEN count({name})=count(*) THEN sum({name}) END AS {name}"
                    for name in COLUMNS)


def _metrics(row, window, ad_type="SP"):
    """Remove the SQL metric columns and emit ratios of sums, never averages of ratios."""
    values = {k: row.pop(k) for k in COLUMNS}
    for key, value in values.items():
        if key != "cost" and "sales" not in key and value is not None:
            values[key] = int(value)  # PostgreSQL sum(bigint) is numeric.
    result = {k: values[k] for k in BASE}
    cost, clicks = values["cost"], values["clicks"]
    windows = {}
    with localcontext() as context:
        context.prec = 60
        cpc = Decimal(cost) / clicks if clicks is not None and clicks > 0 and cost is not None else None
        for w in (*WINDOWS, None) if ad_type == "SB" else WINDOWS:
            attrs = {key: values[f"{key}_{w}d" if w else key] for key in STEMS}
            sales = attrs["sales"]
            acos = Decimal(cost) / sales if sales is not None and sales > 0 and cost is not None else None
            roas = Decimal(sales) / cost if cost is not None and cost > 0 and sales is not None else None
            attrs.update(acos=acos, roas=roas,
                         display=dict(acos=display("acos", acos), roas=display("roas", roas)))
            if w:
                windows[str(w)] = attrs
            else:
                result["provider_metrics"] = {**attrs, "window_days": None}
    result.update(windows[str(window)], windows=windows, cpc=cpc, tacos=None,
                  tacos_reason="no_total_sales_at_this_grain")
    return result


def _daily(db, ctx, q, refs, endpoint, **filters):
    source, args = _facts(ctx, q, refs, endpoint, **filters)
    extra = (", count(DISTINCT (target_type,target_id,match_type)) AS target_count"
             if endpoint == QUERY else ", count(DISTINCT ad_id) AS ad_count" if q.ad_type == "SP" else "")
    records = _rows(db, source + f"""
        SELECT report_date, count(*) AS source_rows, {_sums()} {extra}
        FROM facts GROUP BY report_date ORDER BY report_date""", args)
    return _daily_items(q, refs, endpoint, records)


def _daily_items(q, refs, endpoint, records):
    data = {r.pop("report_date"): r for r in records}
    by_day = defaultdict(list)
    for b in refs:
        if b.endpoint == endpoint or q.ad_type != "SP" and b.endpoint.endswith(
                ("/hsaAdGroupReports", "/sdAdGroupReports", "/hsaQueryWordReports")):
            by_day[b.day].append(b)
    result = []
    for day in days(q.start, q.end):
        r = data.get(day)
        status = _status(by_day[day])
        if r is None and status == "ready":
            status = "no_record"
        metrics = _metrics(r, q.window, q.ad_type) if r is not None else None
        result.append(dict(day=str(day), status=status,
                           intraday=any(getattr(ref,"reason",None)=="intraday_as_of_release" for ref in by_day[day]),
                           metrics=metrics if status == "ready" else None,
                           observed_metrics=metrics if status == "partial" else None, **(r or {})))
    return result


def _group(db, ctx, q, refs):
    items = _daily(db, ctx, q, refs, PRODUCT)
    if q.ad_type == "SD":
        return dict(items=items, source="sdAdGroupReports", campaign_placements=[],
                    placement_scope="unsupported")
    source, args = _facts(ctx, q, refs, PLACEMENT)
    creative = "creative_type," if q.ad_type == "SB" else ""
    suffix = ", creative_type" if creative else ""
    placements = _rows(db, source + f"""
        SELECT report_date AS day, batch_id, placement_code, {creative} bidding_strategy, bid_adjustment_pct,
               {','.join(COLUMNS)} FROM facts ORDER BY report_date,placement_code COLLATE "C" {suffix}""", args)
    for r in placements:
        r["metrics"] = _metrics(r, q.window, q.ad_type)
    return dict(items=items, source="spProductAdReports" if q.ad_type == "SP" else "hsaAdGroupReports",
                campaign_placements=placements, placement_scope="campaign_only")


def _term_id(ctx, q, campaign_id, group_id, term):
    return digest(canonical([ctx["store_id"], q.ad_type, q.profile_id, campaign_id, group_id, term]))


def _terms(db, ctx, q, refs, page, size, **filters):
    source, args = _facts(ctx, q, refs, QUERY, **filters)
    sql = source + f""", result AS (
        SELECT campaign_id, ad_group_id, query_raw COLLATE "C" AS query,
               count(*) AS source_rows, count(DISTINCT report_date) AS observed_days,
               min(report_date) AS first_observed, max(report_date) AS last_observed,
               count(DISTINCT (target_type,target_id,match_type)) AS target_count, {_sums()}
        FROM facts GROUP BY campaign_id, ad_group_id, query_raw COLLATE "C")"""
    result = _paged(db, sql, args, 'cost DESC NULLS LAST,campaign_id,ad_group_id,query COLLATE "C"', page, size)
    live = _live_term_dates(refs) if q.ad_type == "SP" else set()
    complete = _status(refs) == "ready" and not live
    for r in result["items"]:
        r["term_id"] = _term_id(ctx, q, r["campaign_id"], r["ad_group_id"], r["query"])
        if live:
            r["intraday"] = r.get("last_observed") in live
        metrics = _metrics(r, q.window, q.ad_type)
        r["metrics"] = metrics if complete else None
        r["observed_metrics"] = None if complete else metrics
    return result


def _term_days(db, ctx, q, refs, page, size, query, detail_date, **filters):
    source, args = _facts(ctx, q, refs, QUERY, query=query, **filters)
    detail = "WHERE report_date=%s" if detail_date else ""
    if detail_date:
        args.append(detail_date)
    # Read the exact query once, keeping raw_payload and other wide fields out
    # of the spool. Only the detail count/page, never the daily series, is
    # restricted to detail_date. UNION ALL keeps the native PG numeric values.
    order = 'report_date DESC,target_type,target_id,match_type COLLATE "C"'
    sql = source + f""", term_rows AS MATERIALIZED (
        SELECT report_date,batch_id,target_type,target_id,target_text,match_type,{','.join(COLUMNS)}
        FROM facts
    ), detail AS NOT MATERIALIZED (
        SELECT * FROM term_rows {detail}
    ), combined AS (
        SELECT NULL::bigint AS n,count(*) AS source_rows,
               count(DISTINCT (target_type,target_id,match_type)) AS target_count,report_date,
               NULL::text AS batch_id,NULL::text AS target_type,NULL::text AS target_id,
               NULL::text AS target_text,NULL::text AS match_type,{_sums()}
        FROM term_rows GROUP BY report_date
        UNION ALL
        SELECT c.n,NULL::bigint,NULL::bigint,t.*
        FROM (SELECT count(*) AS n FROM detail) c
        LEFT JOIN (SELECT * FROM detail ORDER BY {order} LIMIT %s OFFSET %s) t ON true
    )
    SELECT * FROM combined ORDER BY {order}"""
    rows = _rows(db, sql, [*args, size, (page - 1) * size])
    daily, targets = [], []
    total = None
    for row in rows:
        n = row.pop("n")
        if n is None:
            daily.append({k: row[k] for k in ("report_date", "source_rows", "target_count", *COLUMNS)})
        else:
            total = n
            if row["report_date"] is None:
                continue  # No targets on this page. The LEFT JOIN still returns the count.
            del row["source_rows"], row["target_count"]
            row["day"] = row.pop("report_date")
            row["metrics"] = _metrics(row, q.window, q.ad_type)
            targets.append(row)
    if total is None:
        raise InvalidEvidence("missing_term_page_count")
    from v6_term_history import term_history
    items = _daily_items(q, refs, QUERY, daily)
    # A live partial day can be viewed, but is not a full-day comparison to yesterday.
    for item in items:
        item["intraday"] = item["day"] == str(ctx["published"].astimezone(PT).date())
    history = term_history(items, ad_type=q.ad_type, window=q.window, filters={**filters, "query":query})
    return dict(query=query, term_id=_term_id(ctx, q, q.campaign_id, q.ad_group_id, query), history=history,
                items=items, targets=targets, detail_date=detail_date,
                page=page, page_size=size, total=total, has_more=page * size < total)


def attach_removal_evidence(row, before, after):
    """Use the same log's pre-removal fields only. Never join a later configuration."""
    if row.get("action_type")!="NEGATIVE_REMOVE" or row.get("negative_match_type"):
        return row
    def matches(values):
        return {x["value"] for x in (values or []) if isinstance(x,dict)
                and x.get("code") in {"MATCH_TYPE","NEGATIVE_MATCH_TYPE"}
                and isinstance(x.get("value"),str) and x["value"].strip()}
    old = matches(before)
    if len(old)==1 and not matches(after):
        match = next(iter(old))
        row = dict(row,negative_match_type=match,
                   negative_details={**(row.get("negative_details") or {}),
                                     "match_type":match,"match_source":"operate_before"})
    return row


def _timeline_sql(ctx, q, refs, **filters):
    source, args = _facts(ctx, q, refs, LOG, **filters)
    # Keep a distinct row for every field in every original operation, even for
    # matching UI/API operations. Only the source timestamp is displayed.
    from v6_log_pairs import pair_ctes
    sql = source + """, original AS (
        SELECT event_date_pst AS day,event_id,batch_id,occurred_at,
               CASE WHEN object_type='CAMPAIGN' OR (ad_group_id='' AND object_type!='AD_GROUP')
                    THEN 'campaign' ELSE 'group' END AS level,
               object_type,object_id,object_name,action_type,execution_source,
               raw_payload->>'function_name' AS function_name,
               raw_payload->>'change_type' AS source_change,
               field_changed,before_value,after_value,negative_match_type,negative_details,context_note,
               CASE WHEN action_type='NEGATIVE_REMOVE' AND negative_match_type IS NULL
                    THEN raw_payload->'operate_before' END AS prior_fields,
               CASE WHEN action_type='NEGATIVE_REMOVE' AND negative_match_type IS NULL
                    THEN raw_payload->'operate_after' END AS later_fields,
               count(*) OVER (PARTITION BY occurred_at,campaign_id,ad_group_id,object_type,object_id,
                        action_type,field_changed,before_value,after_value,context_note)>1 AS possible_duplicate
        FROM facts)"""
    return sql + pair_ctes(compare_format=True), args


def _timeline(db, ctx, q, refs, page, size, **filters):
    sql, args = _timeline_sql(ctx, q, refs, **filters)
    result = _paged(db, sql, args, "occurred_at DESC,event_id", page, size)
    result["items"] = [attach_removal_evidence(row,row.pop("prior_fields",None),row.pop("later_fields",None))
                       for row in result["items"]]
    return result


def _placement_before(db, ctx, q, refs, page, size, include_campaign):
    """Page original log rows with unmatched placement codes, never extra events.

    The selected SP projection already requires raw_payload = the exact ODS row.
    Pick one projected field per original even when a mixed edit has several
    projected actions. Same-code occurrence counts include null/unchanged slots.
    Revalidate the representative field with the ODS after paging.
    """
    from v6_event_context import PLACEMENTS, annotate
    source,args=_facts(ctx,q,refs,LOG,include_campaign=include_campaign)
    sql=source+""", originals AS (
        SELECT DISTINCT ON (batch_id,split_part(event_id,':',2),split_part(event_id,':',3))
               event_date_pst AS day,event_id,batch_id,occurred_at,
               CASE WHEN object_type='CAMPAIGN' OR (ad_group_id='' AND object_type!='AD_GROUP')
                    THEN 'campaign' ELSE 'group' END AS level,
               object_type,object_id,execution_source,raw_payload->>'function_name' AS function_name,
               field_changed,before_value,after_value,context_note,raw_payload
        FROM facts WHERE raw_payload->>'change_type'='update'
        ORDER BY batch_id,split_part(event_id,':',2),split_part(event_id,':',3),event_id
    ), result AS (
        SELECT day,event_id,batch_id,occurred_at,level,object_type,object_id,execution_source,
               function_name,field_changed,before_value,after_value,context_note
        FROM originals o
        WHERE EXISTS (
          SELECT 1 FROM (
            SELECT v->>'code' AS code,count(*) AS earlier
            FROM jsonb_array_elements(o.raw_payload->'operate_before') v
            WHERE v->>'code'=ANY(%s::text[]) GROUP BY 1
          ) b WHERE b.earlier > (SELECT count(*)
                FROM jsonb_array_elements(o.raw_payload->'operate_after') x WHERE x->>'code'=b.code)
        )
    )"""
    result=_paged(db,sql,[*args,sorted(PLACEMENTS)],"occurred_at DESC,event_id",page,size)
    annotate(db,ctx,q,refs,result["items"],placement_only=True)
    selected={(r.batch_id,r.day):r for r in refs if r.endpoint==LOG and r.state=="captured"}
    for item in result["items"]:
        extra=item.get("source_context")
        ref=selected.get((item.get("batch_id"),item.get("day")))
        if (not ref or ref.source not in ("response","extracted")
                or not extra or not (extra["before_only"] or extra["oversized"])
                or not include_campaign and item["level"]=="campaign"):
            raise InvalidEvidence("invalid_placement_context")
        # The representative may be a budget, bid or other unrelated
        # field. It is not the adjustment and its values are never exposed.
        for name in ("field_changed","before_value","after_value"):
            item.pop(name)
        item.update(action_type="PLACEMENT_BEFORE_ONLY",context_note="before_only",
                    source_kind=ref.source,source_received_at=_time(ref.received_at))
    result.update(placement_before=True,record_kind="placement_before",include_campaign=include_campaign)
    return result


ACTIONS = {"DAYPART_BUDGET", "BUDGET_CHANGE", "DAYPART_BID", "BID_CHANGE", "PLACEMENT_ADJUST",
           "STATE_TOGGLE", "NEGATIVE_ADD", "NEGATIVE_REMOVE", "STRATEGY_CHANGE", "OTHER"}
MODES = {"group": (PRODUCT, PLACEMENT), "daypart": (LOG,), "timeline": (LOG,), "terms": (QUERY,), "term-days": (QUERY,)}


def _source_detail(db,ctx,q,day,links,result,group,*,reference=None):
    """One approved group-day inside the comparison's read-only transaction."""
    from v6_sp_group_references import read
    from v6_release import require
    from v6_group_compare import _FIELDS
    row=group["days"][(day-q.start).days]
    require(row["day"]==day and row["linked"] is True and group["basis"]=="whole_group"
            and (group["campaign_id"],group["group_id"])==(q.campaign_id,q.ad_group_id)
            and type(row["shared"]) is bool and row["shared"]==(len(links[day,q.campaign_id,q.ad_group_id][0])>1)
            and group["source_reports"]["product"]==row["product"],"invalid_group_source_day")
    sides,refs_digest=read(db,ctx,q,day,links) if reference is None else reference
    require(set(sides)=={"group","keyword","target"} and
            set(group["source_reports"])=={"product","keyword_terms","target_terms"} and
            all(re.fullmatch("[0-9a-f]{64}",s) for s in (refs_digest,group["reports_digest"])),
            "invalid_group_source_roles")
    reports={}
    for role,side in (sides|group["source_reports"]).items():
        stamp=side["received_at"]
        if stamp is not None:
            require(side["source"]=="openapi" and isinstance(stamp,datetime) and stamp.utcoffset() is not None
                    and day<=stamp.astimezone(PT).date() and stamp.astimezone(timezone.utc)<=ctx["published"].astimezone(timezone.utc)
                    and (side["status"]=="intraday")== (stamp.astimezone(PT).date()==day)
                    and side["status"] in ("ready","intraday","no_record","empty")
                    and type(side["rows"]) is int and side["rows"]>=0
                    and (side["values"] is None if not side["rows"] else set(side["values"])==set(_FIELDS)),
                    "invalid_group_source_receipt")
            stamp=stamp.astimezone(PT).isoformat(timespec="microseconds")
        else:
            require(side["status"] in ("missing","unavailable") and
                    side["source"] is side["rows"] is side["values"] is None,"invalid_group_source_gap")
        # Keep page keys, counts for the whole account and raw dimensions private.
        reports[role]=dict(source=side["source"],received_at=stamp,status=side["status"],
                           rows=side["rows"],values=side["values"])
    detail={k:result[k] for k in ("store_id","stage","release_id","campaign_id","ad_type","start_date",
                                  "end_date","timezone","currency","evidence_id","window")}
    detail.update(group_id=q.ad_group_id,day=str(day),shared=row["shared"],basis=group["basis"],
                  targeted_as_of=result["window_compare_at"],attribution="openapi_window",
                  source_digest=group["evidence_id"],reports=reports)
    detail["detail_digest"]=digest(canonical(["sp-day-reports/1",group["reports_digest"],refs_digest,detail]))
    return detail


def _read(db, ctx, mode, q, page=1, size=50, **filters):
    campaign_wide=False
    compare_requested=filters.pop("compare_group",None)
    source_day=filters.pop("source_day",None)
    source_digest=filters.pop("source_digest",None)
    source_start=filters.pop("source_start",None)
    source_end=filters.pop("source_end",None)
    history_digest=filters.pop("history_digest",None)
    source_days=None
    if history_digest is not None and (source_day is None or not re.fullmatch("[0-9a-f]{64}",history_digest)):
        raise HTTPException(422,"请从已核实的当日来源明细查看历史。")
    if source_start is not None or source_end is not None:
        try:
            a,b=date.fromisoformat(source_start),date.fromisoformat(source_end)
            if (compare_requested!="1" or source_day is not None or history_digest is not None or
                    not re.fullmatch("[0-9a-f]{64}",source_digest or "") or
                    (str(a),str(b))!=(source_start,source_end) or not q.start<=a<=b<=q.end or (b-a).days>=31):
                raise ValueError
            source_days=days(a,b)
        except (ValueError,TypeError):
            raise HTTPException(422,"请从同组对照中选择不超过 31 天的连续日期。") from None
    elif source_day is not None or source_digest is not None:
        try:
            day=date.fromisoformat(source_day)
            if (compare_requested!="1" or str(day)!=source_day or not q.start<=day<=q.end
                    or not re.fullmatch("[0-9a-f]{64}",source_digest or "")):
                raise ValueError
            source_day=day
        except (ValueError,TypeError):
            raise HTTPException(422,"请从同组逐日对照选择一个已核实的日期。") from None
    window_terms=(mode=="terms" and focus.independent() and ctx.get("release_kind")=="focus"
                  and q.ad_type=="SP" and q.store_id and q.release_id==ctx["release_id"]
                  and q.campaign_id and q.ad_group_id and (q.end-q.start).days<365)
    if compare_requested is not None and (compare_requested!="1" or not window_terms or page!=1
                                          or not q.evidence_id):
        raise HTTPException(422,"请从已核实的 SP 广告组搜索词报表打开对照。")
    if mode=="negative-days":
        if not focus.independent() or q.ad_type!="SP" or not q.store_id or not q.release_id:
            raise HTTPException(403,"仅可查看已发布的试点 SP 广告组历史快照。")
        if not ctx["first"]<=q.start<=q.end<=ctx["last"]:
            raise HTTPException(409,"outside_release_scope")
        from v6_focus_negative_days import read
        return read(db,ctx,q,page=page,page_size=size,**filters)
    if focus.active():
        from v6_campaigns import require_focus_group
        if mode=="archive-plan":
            raise HTTPException(403,"试点不可查阅整店采集清单。")
        campaign_wide=(mode in ("group","daypart") or
                       mode in ("timeline","negatives") and filters.get("include_campaign",True)
                       or filters.get("placement_before",False))
        approval=require_focus_group(db,ctx,q.profile_id,q.campaign_id,q.ad_group_id,q.start,q.end,
                            ad_type=q.ad_type,campaign_wide=campaign_wide,**({"return_links":True} if window_terms else {}))
    if not ctx["first"] <= q.start <= q.end <= ctx["last"]:
        raise HTTPException(409, "outside_release_scope")
    if mode == "daypart" and q.ad_type != "SP":
        raise HTTPException(422, "sp_event_summary_only")
    include_configuration = filters.pop("include_configuration", False)
    placement_before=filters.pop("placement_before",False)
    if placement_before and (q.ad_type!="SP" or mode!="timeline" or include_configuration
                             or filters.get("action_type") or filters.get("object_type")):
        raise HTTPException(422,"invalid_placement_context_scope")
    if include_configuration and (q.ad_type != "SP" or mode != "timeline"):
        raise HTTPException(422, "sp_timeline_configuration_only")
    if q.ad_type != "SP" or mode in ("negatives", "archive-plan"):
        from v6_ad_archive import read_archive
        return read_archive(db, ctx, mode, q, page, size, **filters)
    selected = select_batches(db, ctx, q.start, q.end, q.profile_id, MODES[mode])
    if focus.independent() and LOG in MODES[mode] and campaign_wide:
        from v6_fold_selection import scoped
        selected=scoped(db,selected,q.campaign_id)
    refs = [b for b in selected.values()
            if (not filters.get("target_type") or b.variant == filters["target_type"])
            and (not filters.get("object_type") or LEVELS[b.variant] == filters["object_type"])
            and (filters.get("include_campaign", True) or b.variant != "campaigns")]
    refs.sort(key=lambda b: (b.day, b.endpoint, b.variant))
    pinned = {k: str(v) if isinstance(v, date) else v for k, v in filters.items()}
    if window_terms:
        # Pin both product and search-term sources, including the shard not
        # displayed by a filtered list. Never recalculate a group from the page.
        profile,links,product_refs=approval
        calendar=days(q.start,q.end)
        if profile!=q.profile_id or any((d,q.campaign_id,q.ad_group_id) not in links for d in calendar):
            raise HTTPException(403,"未核实完整广告组归属。")
        proof={**selected,**{(d,PRODUCT,""):product_refs[d] for d in calendar}}
        identities=[[str(d),*map(sorted,links[d,q.campaign_id,q.ad_group_id])] for d in calendar]
        pinned["window_sources"]=digest(canonical(["openapi-group-window/1",ctx["manifest_sha256"],
              identities,[proof[key].evidence() for key in sorted(proof)]]))
    if placement_before:
        pinned["placement_before"]=True
    # A configuration has a different time basis from an event. Pin it across
    # all pages without letting it affect log coverage, even on a page with no negatives.
    snapshot = None
    if include_configuration:
        from v6_negative_history import select_snapshot
        snapshot = select_snapshot(db, ctx, q)
        # Pin the original winner (even when withheld) exactly as before.
        pinned["keyword_configuration"] = snapshot.evidence()
        snapshot = _negative_in_period(ctx, q, snapshot)
    result = _headers(ctx, q, refs, mode, dict(size=size, **pinned))
    if window_terms:
        cutoff=ctx["published"].astimezone(timezone.utc).isoformat(timespec="microseconds")
        result.update(window_compare_at=cutoff)
        if compare_requested:
            from v6_native_group_window import compare
            from v6_compare_totals import summarize
            scope=(ctx["store_id"],ctx["sid"],q.profile_id)
            options=({"source_days":source_days} if source_days else
                     {"source_day":source_day} if source_day is not None else {})
            group=compare(db,ctx,scope,q.campaign_id,q.ad_group_id,calendar,q.window,links,refs=proof,**options)
            if options:
                if source_digest!=group["evidence_id"]:
                    raise HTTPException(409,"ad_evidence_changed")
                if source_days:
                    from v6_sp_group_references import read_many
                    references=read_many(db,ctx,q,source_days,links)
                    page=group.pop("report_days")
                    if set(references)!=set(page) or set(page)!=set(source_days):
                        raise InvalidEvidence("invalid_group_reference_page")
                    items=[_source_detail(db,ctx,q,d,links,result,{**group,**page[d]},reference=references[d])
                           for d in source_days]
                    return {**result,"source_list":dict(start_date=source_start,end_date=source_end,
                                                          source_digest=source_digest,items=items)}
                detail=_source_detail(db,ctx,q,source_day,links,result,group)
                if history_digest is not None:
                    if history_digest!=detail["detail_digest"]:
                        raise HTTPException(409,"ad_evidence_changed")
                    from v6_group_source_history import read as snapshots
                    detail["history"]=snapshots(db,ctx,q,source_day,links,detail)
                return {**result,"source_detail":detail}
            # The public ID is bound to the exact list, filter and three
            # inputs. Keep the row verification digest separate.
            signature=group.pop("evidence_id")
            report=dict(result,group_id=q.ad_group_id,targeted_as_of=cutoff,start_date=q.start,end_date=q.end)
            comparison=summarize(group,report)
            comparison.update(window=q.window,attribution="openapi_window",source_digest=signature)
            return {**result,"comparison":comparison}
    if placement_before:
        body=_placement_before(db,ctx,q,refs,page,size,filters.get("include_campaign",True))
    elif mode == "daypart":
        from v6_daypart import summarize
        body = summarize(db, ctx, q, refs)
    elif mode == "group":
        body = _group(db, ctx, q, refs)
    elif mode == "terms":
        body = _terms(db, ctx, q, refs, page, size, **filters)
    elif mode == "term-days":
        body = _term_days(db, ctx, q, refs, page, size, **filters)
    else:
        body = _timeline(db, ctx, q, refs, page, size, **filters)
        from v6_event_context import annotate as annotate_context
        annotate_context(db,ctx,q,refs,body["items"])
        if snapshot is not None:
            from v6_negative_history import annotate
            annotate(db, ctx, q, snapshot, body["items"])
            info = snapshot.evidence()
            if focus.active():
                if info["reason"] in ("snapshot_outside_period", "snapshot_time_unverified"):
                    info["day"] = None
                for item in body["items"]:
                    ev = item.get("configuration_evidence")
                    if ev and ev.get("status") == "matched" and (ev.get("batch_id") != snapshot.batch_id
                            or not _negative_page_allowed(q, snapshot, ev.get("observed_at"))):
                        item["configuration_evidence"] = {"status": "unverified"}
            body["keyword_configuration"] = info
    return {**result, **body}


def _serve(mode, q, page=1, size=50, **filters):
    if q.ad_group_id and not q.campaign_id and mode != "terms":
        raise HTTPException(422, "campaign_required_for_group")
    if mode not in ("terms", "archive-plan") and not (q.campaign_id and q.ad_group_id):
        raise HTTPException(422, "campaign_and_group_required")
    if not 1 <= page <= 100000000 or not 1 <= size <= 100:
        raise HTTPException(422, "invalid_page")
    if filters.get("target_type") not in (None, "keyword", "target"):
        raise HTTPException(422, "invalid_target_type")
    if filters.get("action_type") is not None and filters["action_type"] not in ACTIONS:
        raise HTTPException(422, "invalid_action_type")
    kind = filters.get("object_type")
    if kind is not None and (kind not in {LEVELS[k] for k in VARIANTS[LOG]}
                             or kind == "CAMPAIGN" and not filters["include_campaign"]):
        raise HTTPException(422, "invalid_object_type")
    detail = filters.get("detail_date")
    if detail and not q.start <= detail <= q.end:
        raise HTTPException(422, "invalid_detail_date")
    for key in ("query", "search", "target_id"):
        value = filters.get(key)
        if value is not None and ("\0" in value or len(value) > 2048
                                  or key != "search" and not value.strip()):
            raise HTTPException(422, "invalid_term_filter")
    try:
        with connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            ctx = v6_context.current(db, q.store_id, release_id=q.release_id)
            data = _read(db, ctx, mode, q, page, size, **filters)
            if focus.active():
                from v6_campaigns import focus_public
                for item in [*data.get("evidence",[]),data.get("keyword_configuration")]:
                    if not item:
                        continue
                    item.pop("batch_rows",None)
                    if (mode in ("negatives","negative-days") or item is data.get("keyword_configuration")) and item.get("received_at"):
                        observed=item.get("snapshot_date") or item.get("day")
                        if (not observed or not str(q.start)<=observed<=str(q.end)
                                or mode=="negative-days" and observed!=data.get("detail_date")):
                            raise HTTPException(403,"快照不在已核实的试点日期内。")
                data=focus_public(data)
        return response(data)
    except InvalidEvidence as exc:
        reason = str(exc)
        code = 403 if reason == "store_not_authorized" else 503
        if reason == "release_unavailable" and q.release_id is not None:
            code = 409
        raise HTTPException(code, reason) from None
    except KeyError as exc:
        if exc.args == ("RUIYI_V6_DSN",):
            raise HTTPException(503, "ad_storage_unavailable") from None
        raise


@router.get("/group")
def group(q: Scope = Depends(_scope)):
    return _serve("group", q)


@router.get("/daypart")
def daypart(q: Scope = Depends(_scope)):
    return _serve("daypart", q)


@router.get("/timeline")
def timeline(q: Scope = Depends(_scope), action_type: str | None = None, object_type: str | None = None,
             include_campaign: bool = True, page: int = 1, page_size: int = 50, include_configuration: bool = False,
             placement_before: bool = False):
    return _serve("timeline", q, page, page_size, action_type=action_type, object_type=object_type,
                  include_campaign=include_campaign, include_configuration=include_configuration,
                  placement_before=placement_before)


@router.get("/terms")
def terms(q: Scope = Depends(_scope), search: str = "", query: str | None = None,
          target_type: str | None = None, target_id: str | None = None,
          page: int = 1, page_size: int = 50, compare_group: str | None = None,
          source_day: str | None = None, source_digest: str | None = None,
          source_start: str | None = None, source_end: str | None = None, history_digest: str | None = None):
    return _serve("terms", q, page, page_size, search=search, query=query,
                  target_type=target_type, target_id=target_id,compare_group=compare_group,
                  source_day=source_day,source_digest=source_digest,source_start=source_start,
                  source_end=source_end,history_digest=history_digest)


@router.get("/term-days")
def term_days(query: str, q: Scope = Depends(_scope), detail_date: date | None = None,
              target_type: str | None = None, target_id: str | None = None,
              page: int = 1, page_size: int = 50):
    return _serve("term-days", q, page, page_size, query=query, detail_date=detail_date,
                  target_type=target_type, target_id=target_id)


@router.get("/negatives")
def negatives(q: Scope = Depends(_scope), include_campaign: bool = True, search: str = "",
              page: int = 1, page_size: int = 50):
    return _serve("negatives", q, page, page_size, include_campaign=include_campaign, search=search)


@router.get("/negative-days")
def negative_days(q: Scope = Depends(_scope), include_campaign: bool = False, search: str = "",
                  detail_date: date | None = None, page: int = 1, page_size: int = 25):
    return _serve("negative-days", q, page, page_size, include_campaign=include_campaign,
                  search=search, detail_date=detail_date)


@router.get("/archive-plan")
def archive_plan(q: Scope = Depends(_scope)):
    return _serve("archive-plan", q)
