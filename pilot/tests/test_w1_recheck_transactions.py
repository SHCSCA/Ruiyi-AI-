"""T03: transaction boundaries, late faults and pinned interval rollback."""
from contextlib import contextmanager
from datetime import date, timedelta
import os
from unittest import TestCase
from unittest.mock import Mock, patch

from psycopg.pq import TransactionStatus

import test_v6_focus_schema as demo
import test_v6_recheck_retry_pg as fixture
import test_v6_recheck_retry_guards as guards
import v6_focus_recheck as review
from v6_metrics import InvalidEvidence
from v6_store import connect


DAY = timedelta(days=1)
TODAY = date(2026, 12, 27)
PLAN = {TODAY - k*DAY: k for k in (3, 8, 14)}


class CommitBoundary(TestCase):
    def test_unlock_failure_does_not_put_a_committed_day_back_on_the_retry_list(self):
        case = guards.Guards()
        self.addCleanup(case.doCleanups)
        case.setUp()

        @contextmanager
        def lose_lock(db, name):
            yield
            raise InvalidEvidence("focus_lock_lost")

        with patch.object(review, "_guard", lose_lock):
            result = case.go()
        self.assertEqual((result["status"], result["reason"], result["failures"]),
                         ("partial", "focus_lock_lost", []))
        self.assertEqual(result["rows"], 28)
        self.assertEqual(result["pending"], [str(guards.DAY - k*DAY) for k in (*range(2,15),30,60)])
        self.assertEqual(case.go()["rows"], 15*28)
        self.assertEqual(case.reader.read.call_count, 16)

    def test_wrong_checkpoint_multi_day_auto_or_incomplete_repair_never_starts(self):
        db = Mock()
        plan = ({}, {}, PLAN, "pinned")
        one = {min(PLAN): 14}
        for interval, selection, receipts in (
            (None, PLAN, PLAN),
            (None, one, PLAN),
            (None, {min(PLAN): 8}, one),
            (None, {TODAY - 30*DAY: 30}, {TODAY - 30*DAY: 30}),
            ((min(PLAN), max(PLAN)), one, one),
        ):
            with self.subTest(selection=selection), self.assertRaisesRegex(InvalidEvidence, "recheck_plan_changed"):
                review._commit(db, fixture.SCOPE, TODAY, interval, None, plan, selection, receipts, None)
        db.transaction.assert_not_called()

    def test_server_session_must_still_be_idle_after_network_io(self):
        db = Mock(autocommit=True)
        db.info.transaction_status = TransactionStatus.INTRANS
        one = {min(PLAN): 14}
        with self.assertRaisesRegex(InvalidEvidence, "not_focus_host_session"):
            review._commit(db, fixture.SCOPE, TODAY, None, None, ({}, {}, PLAN, ""), one, one, None)
        db.transaction.assert_not_called()

    def test_top_level_pg_transactions_have_distinct_ids_and_rollback_a_whole_day(self):
        # Unlike the schema fixtures, there is no outer rollback transaction.
        # A connection-local temp table disappears when this connection closes.
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires isolated PostgreSQL")
        name = demo._target(dsn)
        db = self.enterContext(connect(dsn))
        self.assertEqual(db.execute("SELECT current_database()").fetchone(), (name,))
        db.execute("""CREATE TEMP TABLE marked (
            d date, child text, xid xid8 DEFAULT pg_current_xact_id(), PRIMARY KEY (d, child))""")
        plan = ({}, {}, PLAN, "synthetic")

        def apply(conn, scope, legacy, prior, selected, *args):
            day, = selected
            conn.execute("INSERT INTO pg_temp.marked(d,child) SELECT %s, unnest(%s::text[])",
                         (day, sorted(review.focus.CHILDREN)))
            if day == min(PLAN):
                raise InvalidEvidence("recheck_readback_difference")

        self.enterContext(patch.object(review.cap, "_service", side_effect=lambda conn:
            self.assertEqual(conn.info.transaction_status, TransactionStatus.IDLE)))
        self.enterContext(patch.object(review, "_capacity"))
        self.enterContext(patch.object(review.job, "bound", return_value=fixture.SCOPE))
        self.enterContext(patch.object(review, "_plan", return_value=plan))
        self.enterContext(patch.object(review, "_apply", side_effect=apply))
        for day, age in PLAN.items():
            one = {day: age}
            try:
                review._commit(db, fixture.SCOPE, TODAY, None, Mock(), plan, one, one, None)
            except InvalidEvidence as error:
                self.assertEqual((day, str(error)), (min(PLAN), "recheck_readback_difference"))
            self.assertEqual(db.info.transaction_status, TransactionStatus.IDLE)
        self.assertEqual(db.execute("""SELECT d, count(*), count(DISTINCT xid) FROM pg_temp.marked
                                      GROUP BY d ORDER BY d DESC""").fetchall(),
                         [(TODAY - k*DAY, 28, 1) for k in (3, 8)])
        self.assertEqual(db.execute("SELECT count(DISTINCT xid) FROM pg_temp.marked").fetchone(), (2,))


class LateWriteFaults(TestCase):
    def setUp(self):
        self.case = fixture.RecheckRetryPG()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.db = self.case.db
        self.today = self.case.today

    def observe(self, sid, day, children, guard):
        age = (self.today - day).days
        self.case.requests.append(age)
        return review.api.query(sid, day), fixture.packet(1 if age == 30 else age)

    def test_last_in_window_fault_after_ledger_insert_rolls_back_only_that_day(self):
        original = review._apply
        bad = self.today - 14*DAY

        def fault(db, scope, legacy, prior, selected, *rest):
            out = original(db, scope, legacy, prior, selected, *rest)
            if bad in selected:
                raise InvalidEvidence("recheck_readback_difference")
            return out

        with patch.object(self.case, "read", self.observe):
            with patch.object(review, "_apply", side_effect=fault):
                first = review.run(self.db)
            self.assertEqual(first["pending"], [str(bad)])
            self.assertEqual(first["failures"], [dict(day=str(bad), checkpoint=14,
                                                     reason="recheck_readback_difference")])
            partial = self.case.check_ledger([*range(2,14), 60])
            self.assertEqual(partial["batches"][bad], self.case.original["batches"][bad])
            self.assertEqual(review.run(self.db)["rows"], 3*28)
            self.assertEqual(review.run(self.db)["status"], "reviewed")
        self.assertEqual(self.case.requests, [*range(1,15),30,60,1,14,30,1,30])
        self.case.check_ledger([*range(2,14),60,14])

    def test_pinned_two_day_repair_rolls_back_every_projection_on_last_readback_error(self):
        end = self.today - 7*DAY
        span = (end - DAY, end)
        options = dict(interval=span, pin=review.run(self.db, interval=span, plan_only=True)["plan"])
        real = review._rows

        def bad_read(db, ctx, day):
            rows = real(db, ctx, day)
            if day == end and ctx["release_id"] != self.case.original["release_id"]:
                rows[-1]["amount"] += 1
            return rows

        with patch.object(self.case, "read", self.observe), patch.object(review, "_rows", side_effect=bad_read):
            with self.assertRaisesRegex(InvalidEvidence, "recheck_readback_difference"):
                review.run(self.db, **options)
        self.assertEqual(self.case.requests, [8, 7])
        self.case.check_ledger([])
