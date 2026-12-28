"""Synthetic advertising receipts. No database, HTTP or wall-clock dependencies."""
from dataclasses import astuple
from datetime import date, timedelta
from decimal import Decimal
import json
import unittest
from unittest.mock import MagicMock

from lx_collect_routes import Job
import v6_ad_archive as archive
import v6_ad_backfill as backfill
import v6_ad_routes as ads
from v6_campaigns import _product_coverage
from v6_metrics import bounds
from v6_store import canonical, digest, scope_of


DAY = date(2026, 11, 1)
OPEN, CLOSE = bounds(DAY)
SECOND = timedelta(seconds=1)
CTX = dict(store_id="fixture", sid=12, published=CLOSE + 10 * SECOND)
PROFILE = "42"


def receipt(i, stamps, *, day=DAY, last=None, channel="SP", variant="", empty=False, valid=True):
    """Mock the rows used by select_batches / daily, including sanitized paging metadata."""
    job = Job(i, CTX["sid"], str(day), PROFILE,
              sponsored_type=channel.lower() if i == 1 else "",
              operate_type=variant if i == 1 else "", target_type=variant if i in (10, 15) else "")
    projected = channel == "SP" and job.path in ads.VARIANTS
    scope = dict(scope_of(job.path, job.filters), profile_id=PROFILE)
    total, count = (0, 0) if empty else (len(stamps), 1)
    bid = digest(job.key + max(stamps).isoformat())
    b = ads.Candidate(bid, job.path, digest(canonical(scope)), scope, CTX["sid"], "USD",
                      "fixture", max(stamps), "response", "empty" if empty else "captured",
                      True, total, total, len(stamps), False)
    pages = []
    for page, observed in enumerate(stamps, 1):
        req = job.request(1, page, page - 1, None)
        if last:
            req["end_date"] = str(last)
        if page > 1 and "offset" not in req:
            req["cursor_sha256"] = digest(str(page))
        row = (bid, page, req, total, count, observed)
        pages.append(row if projected else (*row, count, count))
    db = MagicMock()
    if projected:
        db.execute.side_effect = [[(*astuple(b), day, last or day)], pages, [(bid, total, valid)]]
    else:
        db.execute.side_effect = [[(*astuple(b), day)], pages, [(bid, total, valid, True)]]
    return db, job


def selected(db, job, ctx=CTX, *, channel="SP"):
    day = date.fromisoformat(job.report_date)
    variant = job.target_type or job.operate_type
    if channel == "SP" and job.path in ads.VARIANTS:
        return ads.select_batches(db, ctx, day, day, PROFILE, [job.path])[day, job.path, variant]
    q = ads.Scope(day, day, PROFILE, ad_type=channel)
    return next(r for r in archive.daily(db, ctx, q, [job.endpoint_id]) if r.variant == variant)


class AdvertisingCutoff(unittest.TestCase):
    def test_snapshot_clock_preserves_live_evidence_but_does_not_close_the_day(self):
        seen = CLOSE - SECOND
        for empty in (False, True):
            with self.subTest(empty=empty):
                live = selected(*receipt(6, [seen], empty=empty), dict(CTX, published=seen))
                self.assertEqual(live.state, "empty" if empty else "captured")
                self.assertEqual(live.reason, "intraday_as_of_release")
                stale = selected(*receipt(6, [seen], empty=empty), dict(CTX, published=CLOSE))
                self.assertEqual(stale.state, "intraday_only")
                self.assertEqual(stale.reason, "post_close_recapture_required")
                self.assertEqual(stale.batch_id, live.batch_id)
                self.assertEqual(stale.rows, live.rows)
                self.assertEqual(stale.first_received_at, seen)
                self.assertEqual(ads._status([stale]), "unavailable")
                coverage = _product_coverage([dict(stale.evidence(), profile_id=PROFILE)], DAY, DAY)
                self.assertEqual(coverage[PROFILE]["available_days"], 0)
                self.assertEqual(coverage[PROFILE]["empty_days"], 0)
                self.assertEqual(archive._next(stale), "collect")
                self.assertIn(stale.state, backfill.DUE)
                closed = selected(*receipt(6, [CLOSE], empty=empty))
                self.assertEqual(closed.state, live.state)
                self.assertIsNone(closed.reason)

    def test_midnight_is_local_on_short_and_long_days(self):
        for day, hours in ((date(2026, 3, 8), 23), (DAY, 25)):
            start, end = bounds(day)
            self.assertEqual(end - start, timedelta(hours=hours))
            ctx = dict(CTX, published=end + SECOND)
            for observed, expected in ((end - SECOND, "intraday_only"), (end, "captured")):
                with self.subTest(day=day, observed=observed):
                    ref = selected(*receipt(4, [observed], day=day), ctx)
                    self.assertEqual(ref.state, expected)

    def test_multi_day_log_closes_each_day_independently(self):
        earlier = DAY - timedelta(days=1)
        db, job = receipt(1, [OPEN + SECOND], day=earlier, last=DAY, variant="campaigns")
        refs = ads.select_batches(db, CTX, earlier, DAY, PROFILE, [ads.LOG])
        old, new = (refs[d, ads.LOG, "campaigns"] for d in (earlier, DAY))
        self.assertEqual(old.batch_id, new.batch_id)
        self.assertEqual((old.state, new.state), ("captured", "intraday_only"))
        q = ads.Scope(earlier, DAY, PROFILE, "1", "2")
        _, args = ads._facts(CTX, q, [old, new], job.path)
        self.assertEqual([r["day"] for r in json.loads(args[0])], [str(earlier)])

    def test_earliest_page_is_required_across_advertising_channels(self):
        for i, channel, variant in ((6, "SP", ""), (10, "SP", "target"), (13, "SB", ""),
                                    (15, "SB", "keyword"), (20, "SD", ""), (1, "SB", "campaigns")):
            with self.subTest(i=i):
                db, job = receipt(i, [CLOSE - SECOND, CLOSE + SECOND], channel=channel, variant=variant)
                ref = selected(db, job, channel=channel)
                self.assertEqual((ref.first_received_at, ref.received_at), (CLOSE - SECOND, CLOSE + SECOND))
                self.assertEqual(ref.state, "intraday_only")
                self.assertEqual(archive._picked([ref], i), "[]")
                sql, args = db.execute.call_args_list[0].args
                self.assertIn("verified_at>=received_at", sql)
                self.assertEqual(args[-2:], (CTX["published"], CTX["published"]))

    def test_incomplete_search_report_exposes_only_observed_subtotal(self):
        stale = selected(*receipt(10, [CLOSE - SECOND], variant="keyword"))
        complete = selected(*receipt(10, [CLOSE], variant="target"))
        refs = [stale, complete]
        q = ads.Scope(DAY, DAY, PROFILE, "1", "2")
        _, args = ads._facts(CTX, q, refs, ads.QUERY)
        self.assertEqual([r["bid"] for r in json.loads(args[0])], [complete.batch_id])
        row = dict(dict.fromkeys(ads.COLUMNS, Decimal(1)), report_date=DAY)
        item, = ads._daily_items(q, refs, ads.QUERY, [row])
        self.assertEqual(item["status"], "partial")
        self.assertIsNone(item["metrics"])
        self.assertEqual(item["observed_metrics"]["cost"], 1)

    def test_intraday_marker_cannot_hide_bad_evidence_or_disable_backfill(self):
        for i, channel in ((6, "SP"), (13, "SB")):
            rejected = selected(*receipt(i, [CLOSE - SECOND], channel=channel, valid=False), channel=channel)
            self.assertEqual(rejected.state, "conflict")
        db, job = receipt(6, [CLOSE - SECOND])
        result = backfill._coverage(db, CTX, {"fixture": job}, DAY, DAY, CTX["published"])
        self.assertEqual(result[DAY, "fixture"], "intraday_only")
        self.assertIn(backfill._status(result[DAY, "fixture"], None), backfill.DUE)
