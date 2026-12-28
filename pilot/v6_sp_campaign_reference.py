"""One OpenAPI #3 SP campaign receipt in the caller's read-only snapshot.

The caller must first prove campaign-wide membership for this exact day via
focus_links and _link_proof. A group-only or child-only report is not a grant.
The selected product never filters or apportions the campaign's own amounts.
"""
from datetime import date, timedelta

from lx_collect_routes import Job
from lx_contract import V3_VERSION, strict_loads
import v6_ad_routes as ads
from v6_campaigns import Options
import v6_focus_settings as settings
from v6_group_compare import _blank, _side, _FIELDS
from v6_metrics import PT, VERSION
from v6_native_group_window import _batch, _columns, _utc
from v6_release import require
from v6_sp_group_references import _HEADERS, _metric, _INVALID
from v6_store import canonical, digest, scope_of


# Validate every original page, but only the authorized campaign's payload
# crosses the SQL boundary. Count positions even for an empty response.
_PAGES = """
    SELECT p.page_no,p.request,p.total,p.row_count,p.observed_at,
           count(o.row_no),coalesce(max(o.row_no),0),
           bool_and(o.row_no IS NULL OR (
              o.raw_payload->>'profile_id'=%(profile)s AND o.raw_payload->>'report_date'=%(day)s
              AND o.raw_payload->>'campaign_id' ~ '^[1-9][0-9]{0,30}$'
              AND coalesce(o.raw_payload->>'sid',%(sid)s)=%(sid)s
              AND coalesce(o.raw_payload->>'currency_code','USD')='USD'
              AND coalesce(o.raw_payload->>'currency','USD')='USD'
              AND lower(coalesce(o.raw_payload->>'sponsored_type','sp'))='sp') IS TRUE),
           jsonb_agg(jsonb_build_array(o.row_no,o.raw_payload::text) ORDER BY o.row_no)
              FILTER (WHERE o.raw_payload->>'campaign_id'=%(campaign)s
                         OR o.raw_payload->>'campaignId'=%(campaign)s)
      FROM v6.ods_response p LEFT JOIN v6.ods_record o USING(batch_id,page_no)
     WHERE p.batch_id=%(bid)s
     GROUP BY p.batch_id,p.page_no,p.request,p.total,p.row_count,p.observed_at
     ORDER BY p.page_no
"""


def _check(ok):
    require(ok, "invalid_sp_campaign_reference")


def _amounts(raw, scope, q, columns):
    _check(type(raw) is dict and raw.get("report_date") == str(q.start_date)
           and raw.get("reportDate", str(q.start_date)) == str(q.start_date)
           and str(raw.get("sid", scope[1])) == str(scope[1])
           and all(raw.get(k) in (None, "USD") for k in ("currency_code", "currencyCode", "currency"))
           and all(raw.get(k, "sp") in ("SP", "sp") for k in ("sponsored_type", "sponsoredType"))
           and all(raw.get(k) is None for k in ("ad_group_id", "adGroupId", "group_id", "groupId")))
    for name, alias, wanted in (("profile_id", "profileId", scope[2]),
                                ("campaign_id", "campaignId", q.campaign_id)):
        _check(type(raw[name]) is int and str(raw[name]) == wanted and str(raw.get(alias, wanted)) == wanted)
    return [_metric(raw.get(column), key) for key, column in zip(_FIELDS, columns, strict=True)]


def _read(db, ctx, scope, q, columns):
    day, cutoff = q.start_date, ctx["published"]
    job = Job(3, scope[1], str(day), scope[2])
    candidates = []
    for row in db.execute(_HEADERS, (scope[0], scope[1], [job.path], day, cutoff, cutoff)):
        header = ads.Candidate(*row)
        if header.profile in (None, scope[2]):
            candidates.append(header)
    if not candidates:
        return _blank("missing")
    # Never fall back to a former success if the latest observation is ambiguous or unusable.
    newest = max(map(ads.Candidate.rank, candidates))
    b, = [v for v in candidates if v.rank() == newest]
    expected = dict(scope_of(job.path, job.filters), profile_id=scope[2])
    _check(b.endpoint == job.path and b.scope == expected and b.scope_id == digest(canonical(expected))
           and b.sid == scope[1] and b.currency == "USD" and b.source == "response"
           and b.version == VERSION+"+"+V3_VERSION and b.verified and not b.blocking
           and b.state in ads.OK and b.expected == b.received and type(b.received) is int and b.received >= 0
           and (b.state == "empty") == (b.received == 0) and type(b.pages) is int and b.pages > 0)
    pages = []
    values = None
    params = dict(profile=scope[2], sid=str(scope[1]), day=str(day), campaign=q.campaign_id, bid=b.batch_id)
    for page, req, total, n, at, count, last, valid, picked in db.execute(_PAGES, params):
        _check(valid is True and type(page) is int and type(n) is int and count == last == n
               and type(req.get("length")) is int and 0 <= n <= req["length"] and req["length"] > 0
               and (not pages or _utc(pages[-1][-1]) <= _utc(at)))
        pages.append((page, req, total, n, at))
        if picked is not None:
            # Two rows, even on different pages or with different targeting
            # labels, do not prove a single campaign total.
            (ordinal, payload), = picked
            _check(values is None and type(ordinal) is int and 1 <= ordinal <= n)
            values = _amounts(strict_loads(payload), scope, q, columns)
    _check(ads._pages_ok(b, day, day, pages))
    ref = ads.Batch(day, job.path, "", b.state, b.batch_id, b.scope_id, b.received_at,
                    b.version, b.source, rows=b.received)
    ref = ads._day_evidence(ref, cutoff, pages[0][-1])
    _check(_batch(ctx, (day, job.path, ""), ref) == "ok")
    result = _side(day, "openapi", b.received_at, b.received, int(values is not None), values)
    if values is None:
        result["status"] = "no_record" if b.received else "empty"
    return result


def read(db, ctx, q):
    """Return only one campaign-day side, preserving the aware receipt timestamp."""
    _check(isinstance(q, Options) and type(q.start_date) is date and q.start_date == q.end_date
           and isinstance(q.store_id, str) and type(q.release_id) is int and q.ad_group_id is None
           and all(type(v) is str for v in (q.campaign_id, q.profile_id)) and q.start_date in ctx["batches"])
    scope = settings._scope(db, ctx, q)
    _check(q.profile_id == scope[2] and ctx["last"] == ctx["published"].astimezone(PT).date()
           and ctx.get("intraday") is True and ctx["closed_through"] == ctx["last"]-timedelta(days=1))
    columns = _columns(q.window)
    try:
        return _read(db, ctx, scope, q, columns)
    except _INVALID:
        return _blank("unavailable")
