"""Server-side timing observations. This module name is retained for import compatibility."""
from __future__ import annotations

from datetime import date, timezone
from itertools import groupby
import re
import sys

from v6_context import binding
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_lingxing_read import CAMPAIGN, LOG, Reader, capture, request
from v6_metrics import InvalidEvidence, PT, bounds
from v6_pc_direct import LOGIN, direct
from v6_release import require
from v6_store import canonical, connect, digest

SHARD = 40
_LOCK = "SELECT pg_try_advisory_xact_lock(hashtextextended('ruiyi:gotonovo-us:pc-timing',0))"
_DAY = "SELECT (clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date"

# capture() has already compared the original bytes and each JSONB business
# row with its ordinal in that page. Read the same capture back by its exact key
# and filters, never by recency. The provider may include a campaign summary
# row, so the business rows need not start at ordinal 1.
_READBACK = """
    SELECT p.page_no,p.row_count,r.acquired_at,
           r.origin='lingxing-mcp' AND r.object_name=c.tool_id
           AND r.byte_sha256=encode(sha256(r.content),'hex')
           AND r.attrs->'query'=c.filters || jsonb_build_object('page',p.page_no)
           AND r.acquired_at BETWEEN c.first_seen AND c.last_seen
           AND (p.page_no<>1 OR r.acquired_at=c.first_seen)
           AND (p.page_no<>c.page_count OR r.acquired_at=c.last_seen),
           a.object_key,a.campaign_id,a.raw_payload->>'campaign_id',
           a.raw_payload->'is_apply_time',a.raw_payload->>'sponsored_type'
    FROM lx_source.ad_capture c
    JOIN lx_source.ad_page p USING(store_id,capture_id)
    JOIN lx_source.receipt r USING(store_id,receipt_id)
    LEFT JOIN lx_source.ad_row a USING(store_id,capture_id,page_no,receipt_id)
    WHERE c.store_id=%s AND c.sid=%s AND c.profile_id=%s
      AND c.capture_id=%s AND c.tool_id=%s AND c.filters=%s::jsonb
      AND c.first_day=%s AND c.last_day=%s AND c.page_count=%s AND c.expected=%s
      AND c.status=CASE WHEN c.expected=0 THEN 'empty' ELSE 'checked' END
    ORDER BY p.page_no,a.row_no
"""

# Retain every full observation made during that PT day, including campaigns
# removed from a template before the last observation. Never use a report for
# the same date that was actually acquired later, or a filtered subset. PG
# validates the original bytes and row ordinals without sending the full ad
# configuration for each observation back to the PC.
_ROSTER = """
    WITH pages AS MATERIALIZED (
        SELECT c.store_id,c.profile_id,c.capture_id,c.filters,c.page_count,c.expected,
               c.first_seen,c.last_seen,c.status,p.page_no,p.row_count,p.receipt_id,
               r.acquired_at,r.byte_sha256,r.attrs,convert_from(r.content,'UTF8')::jsonb AS body,
               r.origin='lingxing-mcp' AND r.object_name=c.tool_id
                 AND r.byte_sha256=encode(sha256(r.content),'hex') AS intact
        FROM lx_source.ad_capture c
        LEFT JOIN lx_source.ad_page p USING (store_id,capture_id)
        LEFT JOIN lx_source.receipt r USING (store_id,receipt_id)
        WHERE c.store_id=%s AND c.sid=%s AND c.profile_id=%s AND c.tool_id=%s
          AND c.first_day=%s AND c.last_day=%s AND c.first_seen>=%s AND c.last_seen<%s
          AND c.filters->'ads_strategy'='["TimingTactics"]'::jsonb
          AND NOT (c.filters ? 'campaign_id')
    )
    SELECT p.capture_id,p.filters,p.page_count,p.expected,p.first_seen,p.last_seen,p.status,
           p.page_no,p.row_count,p.receipt_id,p.acquired_at,p.byte_sha256,p.attrs,
           p.intact AND p.body @> '{"success":true,"code":1,"data":{"success":true,"code":1}}'::jsonb
             AND p.body#>'{data,recordsFiltered}'=to_jsonb(p.expected)
             AND jsonb_typeof(p.body#>'{data,data}')='array'
             AND wire.counted=p.row_count AND wire.summaries<=1
             AND projection.indexed=p.row_count AND projection.valid,
           projection.ids
    FROM pages p CROSS JOIN LATERAL (
        SELECT count(*) FILTER (WHERE NOT summary) AS counted,
               count(*) FILTER (WHERE summary) AS summaries
        FROM (
            SELECT jsonb_typeof(v)='object' AND v->>'profile_id' IS NULL
               AND v->>'campaign_id' IS NULL AND v->>'key' IS NULL AS summary
            FROM jsonb_array_elements(p.body#>'{data,data}') t(v)
        ) u
    ) wire CROSS JOIN LATERAL (
        SELECT count(*) AS indexed, coalesce(bool_and((
                   a.receipt_id=p.receipt_id AND a.row_no>0
                   AND a.raw_payload=(p.body#>'{data,data}')->(a.row_no-1)
                   AND a.raw_payload->>'campaign_id'=a.campaign_id
                   AND a.raw_payload->>'profile_id'=p.profile_id
                   AND a.raw_payload->>'store_country'='US'
                   AND lower(a.raw_payload->>'store_name')=lower(p.store_id)
                   AND a.raw_payload->'is_apply_time'='true'::jsonb
                   AND lower(a.raw_payload->>'sponsored_type') IN ('sp','hsa','sd')
               ) IS TRUE),true) AS valid,
               coalesce(jsonb_agg(jsonb_build_array(a.campaign_id,a.object_key)
                   ORDER BY a.row_no),'[]'::jsonb) AS ids
        FROM lx_source.ad_row a WHERE a.store_id=p.store_id
             AND a.capture_id=p.capture_id AND a.page_no=p.page_no
    ) projection
    ORDER BY p.capture_id,p.page_no
"""


def _historical_roster(db, scope, day):
    start, end = bounds(day)
    args = request(CAMPAIGN, scope[2], day, day, ads_strategy=["TimingTactics"])
    del args["page"]
    rows = db.execute(_ROSTER, (*scope, CAMPAIGN, day, day, start, end))
    roster = set()
    error = "invalid_timing_roster"
    for batch, source in groupby(rows, key=lambda r:r[0]):
        pages = list(source)
        filters, n, expected, first, last, status = pages[0][1:7]
        require(filters == args and n == len(pages) and start <= first <= last < end
                and status == ("checked" if expected else "empty"), error)
        seen, trace = set(), []
        for ix, row in enumerate(pages, 1):
            page, count, oid, at, sha, attrs, valid, items = row[7:]
            require(valid is True and page == ix and first <= at <= last
                    and (page != 1 or at == first) and (page != n or at == last)
                    and len(items) == count <= args["length"] and (count or n == 1), error)
            stamp = at.astimezone(timezone.utc).isoformat()
            require(attrs == dict(query=dict(filters,page=page),at=stamp)
                    and oid == digest(canonical([scope[0],"lingxing-mcp",CAMPAIGN,sha,attrs])), error)
            trace.append([stamp,sha])
            for cid, key in items:
                require(isinstance(cid,str) and re.fullmatch("[1-9][0-9]{0,30}",cid)
                        and cid not in seen and key == digest(canonical([cid])), error)
                seen.add(cid)
        require(len(seen) == expected and batch == digest(canonical([*scope,CAMPAIGN,filters,trace])), error)
        roster.update(seen)
    require(roster, "missing_timing_roster")
    return roster


def _scope(db):
    require(db.info.dbname == DATABASE and db.info.user == LOGIN, "wrong_pc_connection")
    ctx = binding(db)
    store, sid, profile = bound(db)
    require(ctx["stage"] == "preview" and store.lower() == STORE
            and (store, sid) == (ctx["store_id"], ctx["sid"]), "store_not_authorized")
    return store, sid, profile


def _day(db):
    day, = db.execute(_DAY).fetchone()
    require(type(day) is date, "invalid_business_day")
    return day


class _ScopedReader:
    def __init__(self, db, day, profile, today):
        self.db, self.day, self.profile, self.today = db, day, profile, today
        self.reader = Reader()

    def fetch(self, tool, params, profile):
        require(profile == self.profile and (tool == LOG or (tool == CAMPAIGN and self.day == self.today))
                and params["report_date"] == f"{self.day} - {self.day}", "store_not_authorized")
        require(_day(self.db) == self.today, "business_day_changed")
        return self.reader.fetch(tool, params, profile)


def _collect(db, reader, scope, tool, **filters):
    day = reader.day
    result = capture(db, reader, tool, day, day, include_capture_id=True, **filters)
    args = request(tool, scope[2], day, day, **filters)
    del args["page"]
    n, total = result["pages"], result["rows"]
    rows = db.execute(_READBACK, (*scope, result["capture_id"], tool,
                                  canonical(args), day, day, n, total)).fetchall()
    keys, ids, remaining = set(), set(), {}
    for page, count, at, verified, key, cid, wire_id, applied, channel in rows:
        require(verified is True and 1 <= page <= n, "mcp_readback_failed")
        require(at.astimezone(PT).date() == reader.today, "business_day_changed")
        remaining.setdefault(page, count)
        if key is None:
            require(n == 1 and count == total == 0, "mcp_readback_failed")
            continue
        require(key not in keys, "non_unique_ad_page")
        keys.add(key)
        remaining[page] -= 1
        if tool == CAMPAIGN:
            require(isinstance(cid, str) and re.fullmatch("[1-9][0-9]{0,30}", cid)
                    and cid == wire_id and key == digest(canonical([cid]))
                    and applied is True and isinstance(channel, str)
                    and channel.lower() in ("sp", "hsa", "sd"), "invalid_timing_campaign")
            ids.add(cid)
        elif "campaign_id" in filters:
            require(cid in filters["campaign_id"], "unexpected_campaign")
    require(n >= 1 and len(remaining) == n and not any(remaining.values())
            and len(keys) == total, "mcp_readback_failed")
    return (ids if tool == CAMPAIGN else keys), n, result["at"], result["capture_id"]


def _start(db):
    require(db.execute(_LOCK).fetchone() == (True,), "capture_busy")
    return _scope(db), _day(db)


def _round(db, scope, day, today, closing):
    require(type(closing) is bool and type(day) is date
            and (1 <= (today-day).days <= 2 if closing else today == day), "invalid_report_date")
    captures, pages = [], 0
    if closing:
        ids = _historical_roster(db, scope, day)
        require(_day(db) == today, "business_day_changed")
    reader = _ScopedReader(db, day, scope[2], today)
    if not closing:
        ids, pages, _, key = _collect(db, reader, scope, CAMPAIGN, ads_strategy=["TimingTactics"])
        captures.append(key)
    roster = sorted(ids)
    budgets = set()
    shards = 0
    for i in range(0, len(roster), SHARD):
        keys, n, _, key = _collect(db, reader, scope, LOG, module_name=["TimingTactics"],
                                   operate_type=["budget"], campaign_id=roster[i:i+SHARD])
        require(keys.isdisjoint(budgets), "overlapping_budget_logs")
        budgets.update(keys)
        shards += 1
        pages += n
        captures.append(key)
    # Bid changes include actions unrelated to the timing templates.
    bids, n, at, key = _collect(db, reader, scope, LOG, operate_type=["bid"])
    captures.append(key)
    require(bids.isdisjoint(budgets) and len(set(captures)) == len(captures), "overlapping_ad_logs")
    require(_scope(db) == scope, "store_binding_changed")
    require(_day(db) == today, "business_day_changed")
    summary = dict(status="committed", day=day.isoformat(), timezone=PT.key, last_received_at=at,
                   timing_campaigns=len(ids), budget_shards=shards, timing_budget_events=len(budgets),
                   bid_events=len(bids), pages=pages+n)
    return summary, captures


def collect_round(db, scope, day, *, closing=False):
    """Return the summary and exact new capture IDs inside a caller-owned transaction.

    The caller must commit the outer transaction before reporting success. A
    closing round queries only historical operations, never today's templates.
    """
    from psycopg.pq import TransactionStatus
    require(db.info.transaction_status == TransactionStatus.INTRANS, "capture_transaction_required")
    with db.transaction():
        actual, today = _start(db)
        require(actual == scope, "store_binding_changed")
        return _round(db, actual, day, today, closing)


def observe(db):
    require(db.autocommit, "autocommit_required")
    with db.transaction():
        scope, today = _start(db)
        summary, _ = _round(db, scope, today, today, False)
    return summary


def main(argv=None):
    if (sys.argv[1:] if argv is None else argv) != ["today"]:
        print("Use the managed timing service on the test server.",file=sys.stderr)
        return 2
    print(canonical(dict(status="unavailable",reason="capture_unavailable")))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
