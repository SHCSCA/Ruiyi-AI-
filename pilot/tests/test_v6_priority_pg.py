"""Two dedicated sessions on a disposable local test_* database, no data writes."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from unittest import TestCase, skipUnless
from unittest.mock import patch

from psycopg.pq import TransactionStatus

from test_v6_focus_schema import _target
from v6_focus_job import LOCK
from v6_metrics import InvalidEvidence
import v6_report_priority as priority
from v6_store import connect


REPORTS = "ruiyi-ads-reports"
CHECK = "ruiyi-ads-check"
REPORT_LOCK = "ruiyi:gotonovo-us:ads-host:reports"
SLOT = datetime(2026, 11, 1, 8, tzinfo=timezone.utc)  # first of two PT 01:00 hours
TIMEOUTS = """SELECT current_setting('statement_timeout'), current_setting('lock_timeout'),
                     current_setting('idle_in_transaction_session_timeout')"""


@skipUnless(os.environ.get("RUIYI_V6_INTEGRATION_DSN"), "isolated test database required")
class ProductPriority(TestCase):
    def setUp(self):
        dsn = os.environ["RUIYI_V6_INTEGRATION_DSN"]
        name = _target(dsn)  # Reject non-local endpoints and production names before connecting.
        self.reports = self.enterContext(connect(dsn))
        self.holder = self.enterContext(connect(dsn))
        for session, app_name in ((self.reports, REPORTS), (self.holder, CHECK)):
            self.assertEqual(session.info.dbname, name)
            self.assertTrue(session.autocommit)
            self.set_name(session, app_name)
        self.assertEqual(self.reports.info.user, self.holder.info.user)
        self.assertNotEqual(self.reports.info.backend_pid, self.holder.info.backend_pid)
        self.assertTrue(self.reports.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (REPORT_LOCK,)).fetchone()[0])
        self.timeouts = self.reports.execute(TIMEOUTS).fetchone()
        self.window = self.enterContext(patch.object(priority, "_in_window", return_value=SLOT))

    def set_name(self, session, name):
        self.assertEqual(session.execute(
            "SELECT set_config('application_name',%s,false)", (name,)).fetchone(), (name,))

    @contextmanager
    def product_lock(self, *, shared=False, name=LOCK):
        suffix = "_shared" if shared else ""
        acquire = f"SELECT pg_try_advisory_lock{suffix}(hashtextextended(%s,0))"
        release = f"SELECT pg_advisory_unlock{suffix}(hashtextextended(%s,0))"
        self.assertEqual(self.holder.execute(acquire, (name,)).fetchone(), (True,))
        held = True

        def unlock():
            nonlocal held
            self.assertEqual(self.holder.execute(release, (name,)).fetchone(), (True,))
            held = False

        try:
            yield unlock
        finally:
            if held:
                unlock()

    def assert_idle_and_owns_reports(self):
        db = self.reports
        self.assertTrue(db.autocommit)
        self.assertEqual(db.info.transaction_status, TransactionStatus.IDLE)
        # Confirm from the independent backend, not just the driver's local state.
        self.assertEqual(self.holder.execute("""
            SELECT xact_start IS NULL AND backend_xid IS NULL
            FROM pg_catalog.pg_stat_activity WHERE pid=%s AND datname=current_database()
              AND usename=current_user""", (db.info.backend_pid,)).fetchone(), (True,))
        self.assertEqual(self.holder.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (REPORT_LOCK,)).fetchone(), (False,))

    def assert_usable(self):
        self.assert_idle_and_owns_reports()
        self.assertEqual(self.reports.execute(TIMEOUTS).fetchone(), self.timeouts)
        self.assertEqual(self.reports.execute("SELECT 1").fetchone(), (1,))

    def test_wakes_on_actual_unlock_while_still_owning_service_lock(self):
        delays = []
        with self.product_lock() as release:
            self.assertEqual(self.reports.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (LOCK,)).fetchone(), (False,))

            def wake(seconds):
                self.assert_idle_and_owns_reports()
                self.assertGreater(seconds, 0)
                delays.append(seconds)
                release()

            self.assertIs(priority.wait_for_product(self.reports, pause=wake), True)
        self.assertEqual(len(delays), 1)
        self.assert_usable()

    def test_nonmatching_service_lock_kind_and_out_of_window_do_not_pause(self):
        def immediate():
            self.assertIs(priority.wait_for_product(self.reports, pause=self.fail), True)

        immediate()  # Correct application names, but the product job has no lock.
        with self.product_lock(name=LOCK + "-other"):
            immediate()
        with self.product_lock(shared=True):
            immediate()
        # Advisory locks in the two-int namespace can have the same classid
        # and objid. They must not impersonate the single-bigint product lock.
        key, = self.holder.execute("SELECT hashtextextended(%s,0)", (LOCK,)).fetchone()
        pair = tuple(((v + 2**31) % 2**32) - 2**31 for v in (key >> 32, key))
        self.assertEqual(self.holder.execute(
            "SELECT pg_try_advisory_lock(%s::int,%s::int)", pair).fetchone(), (True,))
        try:
            immediate()
        finally:
            self.assertEqual(self.holder.execute(
                "SELECT pg_advisory_unlock(%s::int,%s::int)", pair).fetchone(), (True,))
        with self.product_lock():
            self.set_name(self.holder, "fixture-check")
            immediate()
            self.set_name(self.holder, CHECK)
            self.set_name(self.reports, "fixture-reports")
            immediate()
            self.set_name(self.reports, REPORTS)
            self.window.return_value = None
            immediate()
        self.assert_usable()

    def test_timeout_leaves_both_sessions_intact_and_can_try_again(self):
        delays = []

        def advance(seconds):
            self.assert_idle_and_owns_reports()
            self.assertGreater(seconds, 0)
            self.assertLessEqual(sum(delays) + seconds, 150)
            delays.append(seconds)

        with self.product_lock():
            result = priority.wait_for_product(self.reports, pause=advance, monotonic=lambda: sum(delays))
            self.assertIs(result, False)
            self.assertEqual(sum(delays), 150)
            self.assert_usable()
        self.assertIs(priority.wait_for_product(self.reports, pause=self.fail), True)
        self.assert_usable()

    def test_shared_cycle_budget_and_pacific_fold_do_not_extend_the_wait(self):
        with self.product_lock():
            budget = [1]
            delays = []
            self.assertIs(priority.wait_for_product(self.reports, pause=delays.append,
                                                    monotonic=lambda: 0, budget=budget), False)
            self.assertEqual(delays, [1])
            self.assertIs(priority.wait_for_product(self.reports, pause=self.fail, budget=budget), False)
            self.window.side_effect = (SLOT, SLOT + timedelta(hours=1))
            self.assertIs(priority.wait_for_product(self.reports, pause=delays.append), False)
            self.assertEqual(len(delays), 2)
        self.assert_usable()

    def test_no_wait_inside_transaction_or_on_non_autocommit_session(self):
        with self.product_lock():
            with self.reports.transaction():
                with self.assertRaisesRegex(InvalidEvidence, "report_connection_not_idle"):
                    priority.wait_for_product(self.reports, pause=self.fail)
            self.reports.autocommit = False
            try:
                with self.assertRaisesRegex(InvalidEvidence, "report_connection_not_idle"):
                    priority.wait_for_product(self.reports, pause=self.fail)
            finally:
                self.reports.autocommit = True
        self.assert_usable()
