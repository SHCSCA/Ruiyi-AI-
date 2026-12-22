"""Carry yesterday's last published snapshot forward. Accept D-1/D-2 corrections.

This opt-in policy applies to the designated gotonovo preview. No upstream
call, synthetic daily receipt or check result is involved here. The first
valid new-day publication advances the watermark in its own transaction.
The worker may later publish a single, genuinely newer provider receipt for
either of the two immediately preceding Pacific calendar dates.
"""
from __future__ import annotations

from datetime import timedelta
import gzip
import hashlib
import os

from v6_deployment import DATABASE, DEPLOYMENT, ENV as DEPLOYMENT_ENV, STORE
from v6_metrics import PERFORMANCE, PT, bounds
from v6_release import checked, head, projection, require
from v6_store import Page, canonical, digest, scope_of, verify_page_rows


DAY = timedelta(days=1)


def _binding(db, store, scope, stage):
    from v6_context import binding

    require(os.environ.get("RUIYI_V6_RECENT_DAYS") == "3" and
            os.environ.get(DEPLOYMENT_ENV) == DEPLOYMENT and
            db.info.dbname == DATABASE and stage == "preview" and
            isinstance(store, str) and store.lower() == STORE, "local_close_not_authorized")
    ctx = binding(db, store)
    require((ctx["store_id"], ctx["scope_id"], ctx["stage"]) == (store, scope, stage),
            "local_close_scope_mismatch")
    return ctx


def _candidate(prior, today):
    """None means no day needs sealing. Never fill a missing day from a neighbour."""
    require(prior and prior["stage"] == "preview" and prior["closed_through"],
            "missing_closed_baseline")
    last, through = prior["last"], prior["closed_through"]
    require(through == (last - DAY if prior["intraday"] else last) and last <= today,
            "invalid_business_clock")
    if through == today - DAY:
        return None
    require(prior["intraday"] and last == today - DAY and prior["batches"].get(last),
            "missing_intraday_day")
    return last


def next_gap(prior, today):
    """Identify one missing neighbour, never a replacement for an existing day.

    A whole day of downtime may leave the head at D-2 or D-3. Only a fresh
    response for the next date inside the three-day window can bridge it.
    Older gaps require an explicit repair outside the hourly collector.
    """
    if not prior or prior["last"] >= today - DAY:
        return None
    missing = prior["last"] + DAY
    require(missing >= today - 2*DAY and prior["batches"].get(prior["last"])
            and missing not in prior["batches"], "missing_intraday_day")
    return missing


def validate_schedule(db, ctx):
    """Fail before collecting if a missing neighbour lies outside this window."""
    bound = _binding(db, ctx["store_id"], ctx["scope_id"], ctx["stage"])
    require(bound["sid"] == ctx["sid"], "local_close_scope_mismatch")
    today = db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT).date()
    prior = head(db, ctx["store_id"], ctx["scope_id"], ctx["stage"])
    _candidate(prior, next_gap(prior, today) or today)


def _originals(db, scope, day, bid, meta):
    """Verify every raw page, offset and stored business row for one candidate."""
    received_at, _, total, count = meta
    offset = 0
    lower, upper = bounds(day)
    pages = db.execute("""
        SELECT page_no,request,request_sha256,observed_at,row_count,total,
               body_gzip,gzip_sha256,body_sha256
        FROM v6.ods_response WHERE batch_id=%s ORDER BY page_no""", (bid,)).fetchall()
    require(len(pages) == count, "local_close_missing_page")
    for number, (no, q, req_hash, stamp, size, expected, body, compressed_hash, sha) in enumerate(pages, 1):
        require(no == number and expected == total and size > 0 and lower <= stamp < upper
                and stamp <= received_at and digest(canonical(q)) == req_hash
                and q.get("start_date") == q.get("end_date") == str(day)
                and q.get("offset", 0) == offset and digest(canonical(scope_of(PERFORMANCE, q))) == scope
                and hashlib.sha256(body).digest() == compressed_hash, "local_close_invalid_receipt")
        page = Page.parse(dict(request=q, observed=stamp.isoformat(), records=size, sha256=sha),
                          gzip.decompress(body))
        require(not page.extracted and isinstance(page.envelope.get("data"), dict) and
                page.envelope["data"].get("total") == total, "local_close_invalid_receipt")
        verify_page_rows(db, bid, no, page, size)
        offset += size
    require(offset == total, "local_close_incomplete_receipt")


def validate_lease(lease, today):
    """Reject yesterday's unprocessed tasks even when their report is still recent."""
    require(lease is not None and lease.endpoint == PERFORMANCE and lease.slot.astimezone(PT).date() == today,
            "recent_capture_outside_slot")
    age = (today - lease.report_date).days
    require((lease.phase == "intraday" and age == 0) or (lease.phase == "manual" and age in (1,2)),
            "recent_capture_outside_window")


def validate_capture(db, bid, day, meta, slot, today, now):
    """A stale staged page may not cross midnight or predate the claimed slot."""
    stamp, source, _, pages = meta
    require(source == "response" and stamp.astimezone(PT).date() == today
            and db.execute("""
                SELECT count(*)=%s AND bool_and(p.observed_at>=%s AND p.observed_at<=%s
                    AND p.total IS NOT DISTINCT FROM b.received_rows AND p.row_count>0
                    AND (p.request->>'start_date') IS NOT DISTINCT FROM %s::text
                    AND (p.request->>'end_date') IS NOT DISTINCT FROM %s::text
                    AND b.received_at<=b.verified_at AND b.verified_at<=%s)
                FROM v6.ods_response p JOIN v6.sys_batch b USING(batch_id)
                WHERE p.batch_id=%s""", (pages, slot, stamp, str(day), str(day), now, bid)).fetchone() == (True,),
            "recent_capture_evidence_mismatch")


def validate_publication(db, store, scope, stage, prior, today, lease):
    """Called only inside append's release lock and original worker transaction."""
    from v6_readiness import _typed

    ctx = _binding(db, store, scope, stage)
    validate_lease(lease, today)
    gap = next_gap(prior, today)
    day = _candidate(prior, gap or today)
    if gap is not None:
        require(lease.phase == "manual" and lease.report_date == gap, "recent_capture_requires_neighbour")
    elif lease.phase == "manual":
        require(day is None and prior["intraday"] and prior["last"] == today
                and lease.report_date in prior["batches"], "recent_capture_requires_live")
        return None
    if day is None:
        return None
    # Never pick a newer, unpublished batch from staging. A failed attempt or
    # independently staged receipt must not replace the last published batch.
    bid = prior["batches"][day]
    meta = checked(db, store, scope, {day: bid})[day]
    observed, source, _, _ = meta
    require(source == "response" and observed.astimezone(PT).date() == day
            and prior["published"].astimezone(PT).date() == day
            and db.execute("""
                 SELECT received_at<=verified_at AND verified_at<=%s
                 FROM v6.sys_batch WHERE batch_id=%s AND sid=%s""",
                 (prior["published"], bid, ctx["sid"])).fetchone() == (True,),
            "local_close_unverified_observation")
    projection(db, store, scope, day, bid, meta)
    _originals(db, scope, day, bid, meta)
    # Restrict the existing deep identity and all-field check to the snapshot
    # being sealed. No change to the prior manifest or its actual watermark.
    candidate = dict(ctx, release_id=prior["release_id"], first=day, last=day, closed_through=day)
    proof, = _typed(db, candidate, True)
    require(proof["status"] == "pass", "local_close_projection_mismatch")
    return day
