"""Receipt coverage for an already authorized SP group, in the caller's read snapshot.

A receipt proves the scope of one query, not that an operation occurred (or
that no later operations can surface). Empty queries undergo the same replay.
"""
from collections import defaultdict
from datetime import date, datetime, timezone
import re
from time import monotonic

from psycopg import Error as DatabaseError

from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_lingxing_read import LOG, request
from v6_metrics import InvalidEvidence, PT
from v6_release import days
from v6_store import canonical


_ID = re.compile("[1-9][0-9]{0,30}")
_ERROR = "invalid_operation_coverage"
# Keep the optional replay within the primary reader's row budget. Two
# one-page queries on every day of a full year still fit the page allowance.
_MAX_ROWS = 20_000
_MAX_PAGES = 1_024
_MAX_BYTES = 64 * 1024**2
_MAX_SECONDS = 8
_BATCH_PAGES = 64

# Rank only the exact two query shapes. A later, narrower query is not
# evidence of a full bid search. Never filter by status, row count or page
# validity until after selection: an invalid latest receipt must not roll back.
_LATEST = """
    WITH candidates AS (
        SELECT c.*, c.filters->'operate_type'->>0 AS kind
        FROM lx_source.ad_capture c
        WHERE c.store_id=%(store)s AND c.sid=%(sid)s AND c.profile_id=%(profile)s
          AND c.tool_id='ad_operation_log_standard' AND c.first_day=c.last_day
          AND c.first_day BETWEEN %(first)s AND %(last)s
          AND (
            (c.filters->'operate_type'='["bid"]'::jsonb
             AND c.filters-ARRAY['profile_id','log_type','report_date','operate_type','order']::text[]='{}'::jsonb)
            OR (%(allow_budget)s AND c.filters->'operate_type'='["budget"]'::jsonb
                AND c.filters->'module_name'='["TimingTactics"]'::jsonb
                AND c.filters->'campaign_id' @> jsonb_build_array(%(campaign)s::text)
                AND c.filters-ARRAY['profile_id','log_type','report_date','operate_type','order',
                                    'module_name','campaign_id']::text[]='{}'::jsonb)
          )
    ), ranked AS (
        SELECT c.*,row_number() OVER w AS position,lead(c.last_seen) OVER w AS other_seen
        FROM candidates c
        WINDOW w AS (PARTITION BY first_day,kind ORDER BY last_seen DESC, reviewed_at DESC,capture_id)
    )
    SELECT capture_id,first_day,last_day,first_seen,last_seen,reviewed_at,status,expected,page_count,filters,
           (last_seen IS DISTINCT FROM other_seen AND reviewed_at<=statement_timestamp()
            AND page_count=inventory.n AND inventory.n=inventory.receipts
            AND expected=(SELECT count(*) FROM lx_source.ad_row a
                          WHERE a.store_id=c.store_id AND a.capture_id=c.capture_id)) AS valid,
           inventory.bytes
    FROM ranked c
    CROSS JOIN LATERAL (
        SELECT count(*) AS n, count(r.receipt_id) AS receipts, sum(octet_length(r.content)) AS bytes
        FROM lx_source.ad_page p
        LEFT JOIN lx_source.receipt r USING(store_id,receipt_id)
        WHERE p.store_id=c.store_id AND p.capture_id=c.capture_id
    ) inventory
    WHERE c.position=1 ORDER BY first_day,kind
"""


def _check(ok):
    if not ok:
        raise InvalidEvidence(_ERROR)


def _utc(t):
    _check(isinstance(t, datetime) and t.utcoffset() is not None)
    return t.astimezone(timezone.utc)


def _verify(db, scope, chosen, deadline):
    from v6_execution_routes import _PAGES, _ROWS, _verified

    args = scope[0], list(chosen)
    pages = defaultdict(list)
    records = defaultdict(lambda: defaultdict(list))
    _check(monotonic() < deadline)
    for key, number, size, receipt, content, sha, at, attrs in db.execute(_PAGES, args):
        _check(monotonic() < deadline and key in chosen and type(number) is int and type(size) is int)
        at = _utc(at)
        _check(not pages[key] or pages[key][-1][5] <= at)
        pages[key].append((number, size, receipt, content, sha, at, attrs))
    _check(monotonic() < deadline)
    for key, number, *values in db.execute(_ROWS, args):
        _check(monotonic() < deadline and key in chosen and type(number) is int and 1 <= number <= chosen[key][8])
        records[key][number].append(tuple(values))
    for key, cap in chosen.items():
        # Reuse the ledger's independent byte, request, ordinal, event time,
        # account, shard membership and capture digest checks. Discard events.
        _check(monotonic() < deadline)
        _verified(scope, cap, pages[key], records[key])


def _calendar(db, scope, first, last, campaign, campaign_access):
    deadline = monotonic() + _MAX_SECONDS
    _check(type(first) is date and type(last) is date and 0 <= (last-first).days < 365
           and type(campaign_access) is bool and type(scope) is tuple and len(scope) == 3
           and isinstance(scope[0], str) and scope[0].lower() == STORE
           and type(scope[1]) is int and scope[1] > 0
           and all(isinstance(v, str) and _ID.fullmatch(v) for v in (scope[2], campaign))
           and scope == bound(db))
    calendar = {day:dict(day=str(day), budget=None, bid=None) for day in days(first, last)}
    args = dict(store=scope[0], sid=scope[1], profile=scope[2], first=first, last=last,
                campaign=campaign if campaign_access else None, allow_budget=campaign_access)
    # Preflight the entire selection before transferring any receipt bodies.
    # The caller owns one repeatable-read snapshot for all of these queries.
    selected = {}
    row_count = page_count = raw_bytes = 0
    _check(monotonic() < deadline)
    for key, day, end, lo, hi, reviewed, status, total, count, filters, valid, size in db.execute(_LATEST, args):
        lo, hi, reviewed = map(_utc, (lo, hi, reviewed))
        # A post-close query may arrive later. Mixing two local receipt
        # dates in one query would label an intraday first page as closed.
        _check(valid is True and day in calendar and day == end
               and day <= lo.astimezone(PT).date() == hi.astimezone(PT).date()
               and lo <= hi <= reviewed and key not in selected and type(size) is int and size > 0
               and type(count) is int and 1 <= count <= 100 and type(total) is int
               and (count <= total <= 100*count or count == 1 and total == 0))
        row_count += total
        page_count += count
        raw_bytes += size
        _check(row_count <= _MAX_ROWS and page_count <= _MAX_PAGES and raw_bytes <= _MAX_BYTES
               and monotonic() < deadline)
        kind, = filters["operate_type"]
        extra = {}
        if kind == "budget":
            ids = filters["campaign_id"]
            _check(campaign_access and isinstance(ids, list) and campaign in ids)
            extra = dict(campaign_id=ids, module_name=["TimingTactics"])
        _check(kind in ("bid", "budget") and calendar[day][kind] is None)
        query = request(LOG, scope[2], day, day, operate_type=[kind], **extra)
        del query["page"]
        _check(canonical(filters) == canonical(query))
        selected[key] = (key, day, end, lo, hi, reviewed, status, total, count, filters)
        calendar[day][kind] = hi.astimezone(PT).isoformat(timespec="seconds")
    chosen, pages = {}, 0
    for key, cap in selected.items():
        if chosen and pages + cap[8] > _BATCH_PAGES:
            _verify(db, scope, chosen, deadline)
            chosen, pages = {}, 0
        chosen[key] = cap
        pages += cap[8]
    if chosen:
        _verify(db, scope, chosen, deadline)
    _check(monotonic() < deadline)
    return list(calendar.values())


def coverage(db, scope, first, last, campaign, *, campaign_access):
    """Return only PT day and latest verified budget/bid receipt times."""
    try:
        return _calendar(db, scope, first, last, campaign, campaign_access)
    except (DatabaseError, ValueError, TypeError, AttributeError, KeyError, IndexError, ArithmeticError,
            RecursionError):
        raise InvalidEvidence(_ERROR) from None
