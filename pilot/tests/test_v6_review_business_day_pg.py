"""Rollback-only PostgreSQL checks for the calendar's business-day view.

ProductTrailPG wraps CalendarHistoryPG's guarded, disposable local test_*
database, synthetic 28-child provider and real automatic/manual publications.
"""
from datetime import datetime, time
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

import test_v6_product_review_trail_pg as trail
import test_v6_recheck_retry_pg as retry
import v6_focus as focus
import v6_focus_calendar as calendar
import v6_focus_recheck as auto
import v6_manual_review_store as manual
from v6_metrics import PT


DAY = retry.DAY


class ReviewBusinessDayPG(TestCase):
    def setUp(self):
        self.trail = trail.ProductTrailPG()
        self.addCleanup(self.trail.doCleanups)
        self.trail.setUp()
        self.db = self.trail.db
        self.today = self.trail.today
        self.seed = self.trail.seed

    def read(self, ctx, report_date):
        # Do not replace receipt lookups, the ledger CTE or manifest ancestry.
        with patch.object(calendar, "DATABASE", self.trail.case.name), \
             patch.object(calendar, "bound", return_value=retry.SCOPE), \
             patch.object(focus, "active", return_value=True), \
             patch.object(focus, "independent", return_value=True):
            result = calendar.read_business(self.db, ctx, report_date)
        self.assertEqual(result["report_date"], report_date)
        self.assertEqual((result["first_day"], result["last_day"]), (ctx["first"], ctx["last"]))
        self.assertEqual((result["release_id"], result["published_at"]), (ctx["release_id"], ctx["published"]))
        self.assertEqual(result["timezone"], PT.key)
        self.assertEqual(tuple(row["checkpoint"] for row in result["items"]), retry.AGES)
        self.assertNotRegex(str(result), r"qa_reviewer|source_sha256|receipt_id|job_id|batch_id|raw_payload")
        for row in result["items"]:
            run = report_date + DAY * row["checkpoint"]
            planned = datetime.combine(run, time(18, 35), tzinfo=PT)
            self.assertEqual((row["day"], row["run_day"], row["planned_at"]), (report_date, run, planned))
            if row["status"] in ("unchanged", "revised"):
                self.assertLessEqual(run, ctx["last"])
                self.assertLessEqual(row["checked_at"], ctx["published"])
                self.assertEqual(row["checked_at"].astimezone(PT).date(), run)
                self.assertLessEqual(row["from_id"], row["to_id"])
                self.assertLessEqual(row["to_id"], ctx["release_id"])
                self.assertLessEqual(row["after_published_at"], ctx["published"])
                self.assertEqual([r["child_asin"] for r in row["products"]], sorted(focus.CHILDREN))
            else:
                self.assertEqual(row["changes"], [])
                for key in ("net", "from_id", "to_id", "checked_at"):
                    self.assertIsNone(row[key])
                self.assertTrue({"products", "before_published_at", "after_published_at"}.isdisjoint(row))
            if run > ctx["last"]:
                self.assertEqual(row["status"], "scheduled")
        return {row["checkpoint"]: row for row in result["items"]}

    def expect_missing_today(self, ctx, k):
        row = self.read(ctx, self.today - k*DAY)[k]
        self.assertEqual(row["status"], "scheduled" if ctx["published"] < row["planned_at"] else "pending")

    def test_calendar_is_pinned_to_one_report_day_even_when_five_days_share_a_run(self):
        partial = self.trail.automatic()
        # The worker accepted D+3, +8, +30, +60. Its D+15 had only 27 children.
        # Reading by report date must not transpose any sibling date's outcome.
        _, run_rows = self.trail.case.read(partial)
        for k in retry.AGES:
            with self.subTest(age=k):
                self.expect_missing_today(self.seed, k)
                rows = self.read(partial, self.today - k*DAY)
                for earlier in (n for n in retry.AGES if n < k):
                    self.assertEqual(rows[earlier]["status"], "no_record")
                expected = run_rows[k]
                self.assertEqual({key: rows[k][key] for key in expected}, expected)
        self.assertEqual(self.seed["first"], self.today - 60*DAY)
        oldest = self.read(partial, self.seed["first"])[60]
        self.assertEqual(oldest["status"], "revised")
        self.assertEqual(Decimal(oldest["net"]["spend"]), 28*(60-1))
        self.assertEqual(len(oldest["changes"]), 28)
        self.assertEqual({r["status"] for r in self.read(partial, self.today).values()}, {"scheduled"})
        for day in (self.seed["first"] - DAY, self.today + DAY, partial["published"]):
            with self.subTest(day=day), self.assertRaises(HTTPException) as exc:
                self.read(partial, day)
            self.assertEqual(exc.exception.status_code, 422)

    def test_unchanged_result_requires_later_publication_and_the_correct_branch(self):
        partial = self.trail.automatic()
        day = self.today - 30*DAY
        unchanged = self.read(partial, day)[30]
        self.assertEqual(unchanged["status"], "unchanged")
        self.assertEqual(unchanged["from_id"], unchanged["to_id"])
        self.assertEqual(unchanged["changes"], [])
        self.assertTrue(all(Decimal(x) == 0 for x in unchanged["net"].values()))
        self.assertTrue(all(p["before"] == p["after"] for p in unchanged["products"]))
        # This receipt referenced an existing manifest *after* its publication.
        prior = self.trail.published(unchanged["to_id"])
        self.assertGreater(unchanged["checked_at"], prior["published"])
        self.expect_missing_today(prior, 30)
        self.assertEqual(self.read(prior, self.today - 8*DAY)[8]["status"], "revised")
        fork = self.trail.published(self.trail.case.next_version(self.seed))
        self.assertGreater(fork["release_id"], partial["release_id"])
        self.assertGreater(fork["published"], partial["published"])
        self.assertEqual(fork["batches"][day], partial["batches"][day])
        for k in (8, 30):
            self.expect_missing_today(fork, k)
        self.assertEqual(self.read(partial, day)[30], unchanged)

    def test_failed_receipt_then_retry_never_rewrites_the_old_version(self):
        day = self.today - 15*DAY
        partial = self.trail.automatic()
        self.expect_missing_today(partial, 15)
        initial = self.read(partial, day)
        self.assertEqual(auto.run(self.db)["status"], "revised")
        complete = self.trail.case.fixture.check_ledger([3, 8, 30, 60, 15])
        final = self.read(complete, day)
        self.assertEqual(final[15]["status"], "revised")
        self.assertEqual(Decimal(final[15]["net"]["spend"]), 28*(15-1))
        self.assertEqual(self.read(partial, day), initial)
        with self.db.transaction(force_rollback=True):
            self.assertEqual(self.db.execute(
                "UPDATE lx_source.receipt SET content=%s WHERE receipt_id=%s",
                (b"damaged fixture", complete["batches"][day])).rowcount, 1)
            damaged = self.read(complete, day)
            self.assertEqual(damaged[15]["status"], "unverified")
            for k in (3, 8, 30, 60):
                self.assertEqual(damaged[k], final[k])
        self.assertEqual(self.read(complete, day), final)

    def test_manual_preview_and_approval_do_not_replace_automatic_evidence(self):
        base = self.trail.automatic()
        day = self.trail.day
        original = self.read(base, day)
        self.assertEqual(original[8]["status"], "revised")
        job, token = self.trail.preview(base, {trail.CHILD: 9})
        self.assertEqual(self.read(base, day), original)
        manual.confirm(self.db, base, trail.USER, job, token)
        self.assertEqual(self.read(base, day), original)
        approved = self.trail.publish(base, job)
        self.assertNotEqual(approved["batches"][day], base["batches"][day])
        self.assertEqual(self.read(approved, day), original)
