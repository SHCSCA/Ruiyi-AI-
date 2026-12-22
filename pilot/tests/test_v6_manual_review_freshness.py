"""Later observations must supersede stale previews, including unchanged checks."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock, patch

import test_v6_manual_review_schema as fixture
import test_v6_manual_review_store as users
import v6_focus as focus
import v6_focus_recheck_schema as checks
import v6_manual_review_freshness as freshness
import v6_manual_review_store as store
import v6_manual_review_worker as worker
from v6_metrics import InvalidEvidence, PT
from v6_store import digest


PARENT, CHILD = fixture.PARENT, fixture.CHILD
SIBLING = min(focus.members(PARENT) - {CHILD})
CHANGE = {CHILD: {"spend": [10, 11]}}
OTHER = {CHILD: {"spend": [10, 12]}}
DAY = timedelta(days=1)


class Freshness(TestCase):
    def test_compare_exact_amounts_complete_field_set_and_unordered_skus(self):
        a = {"seller_skus": [["A", "B"], ["B", "C"]], "spend": [10, Decimal("11.0000")]}
        b = {"seller_skus": [["B", "A"], ["C", "B"]], "spend": [10, 11]}
        self.assertFalse(freshness._different(a, b))
        for other in (None, {}, dict(b, clicks=[1, 2]), dict(b, seller_skus=[["A", "B"], ["B"]]),
                      dict(b, spend=[10, Decimal("11.00000000000000000001")])):
            with self.subTest(other=other):
                self.assertTrue(freshness._different(a, other))

    def test_missing_automatic_ledger_only_allowed_for_isolated_tests(self):
        db = MagicMock()
        for db.info.dbname in ("ruiyi", "postgres", "test_", "test_foo-bar"):
            db.execute.return_value.fetchone.return_value = (False,)
            with self.assertRaisesRegex(InvalidEvidence, "manual_review_changed"):
                freshness.conflicts(db, {}, date.today())

    def test_bind_exact_store_day_and_scope(self):
        db = MagicMock()
        db.info.dbname = "test_review"
        item = dict(job_id="current", store_id="shop", sid=1, scope_id="scope")
        closed = date(2026, 12, 18)
        for installed in (False, True):
            marker = MagicMock()
            marker.fetchone.return_value = (installed,)
            db.execute.side_effect = [marker, [(CHANGE[CHILD], None)]]
            self.assertTrue(freshness.conflicts(db, item, closed))
            query, args = db.execute.call_args.args
            self.assertEqual("v6.focus_recheck" in query, installed)
            self.assertEqual((args["job"], args["closed"], args["store"], args["sid"], args["scope"]),
                             ("current", closed, "shop", 1, "scope"))


class Observations(TestCase):
    def setUp(self):
        case = users.ReviewStore()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.addCleanup(case.tearDown)
        self.case, self.db, self.ctx = case, case.db, case.ctx
        self.day = case.closed
        self.n = 0

    def observed(self, changes, *, parent=None, child=CHILD, day=None, owner="admin", end=None, at=None):
        day = day or self.day
        self.n += 1
        at = at or store._time(self.db)
        job = fixture._job(self.db, self.ctx["release_id"], f"observed/{self.n}",
                           first_day=day, last_day=day, parent_asin=parent, child_asin=child,
                           username=owner, created_at=at, updated_at=at, expires_at=at+2*DAY)
        self.db.execute("UPDATE v6.product_review_job SET state='running' WHERE job_id=%s", (job,))
        item = store._load(self.db, self.ctx, owner, job)
        with patch.multiple(fixture, RECEIVED=at, DATES=self.ctx["batches"]):
            receipt = fixture._receipt(self.db, job, day, store.members(item)) if changes else None
            fixture._day(self.db, job, day, receipt, changes, stamp=at)
        if end != "running":
            worker._seal(self.db, item)
            if end:
                fixture._state(self.db, job, end)
        return store._load(self.db, self.ctx, owner, job)

    def automatic(self, day, *, at=None):
        batch = self.ctx["batches"][day]
        self.db.execute("""INSERT INTO v6.focus_recheck
            (store_id,sid,scope_id,report_date,checkpoint,run_day,checked_at,prior_release_id,
             release_id,prior_batch_id,batch_id,source_sha256,changes)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'{}'::jsonb)""",
            (fixture.STORE, fixture.SID, fixture.SCOPE, day, (self.case.today-day).days, self.case.today,
             at or store._time(self.db), self.ctx["release_id"], self.ctx["release_id"], batch, batch, digest("matched")))

    def stale(self, item):
        return freshness.conflicts(self.db, item, self.case.closed)

    def test_same_instant_disagreement_blocks_both_until_a_later_consistent_result(self):
        at = store._time(self.db)
        a = self.observed(CHANGE, at=at)
        b = self.observed(OTHER, parent=PARENT, child=None, owner="second", at=at)
        for item in (a, b):
            self.assertTrue(self.stale(item))
            hidden = store.get(self.db, self.ctx, item["username"], item["job_id"])
            self.assertEqual((hidden["state"], hidden["reason"], hidden["changes"], hidden["token"]),
                             ("expired", "manual_review_superseded", [], None))
            with self.assertRaisesRegex(InvalidEvidence, "manual_review_changed"):
                store.confirm(self.db, self.ctx, item["username"], item["job_id"], item["token"])
            with self.assertRaisesRegex(InvalidEvidence, "manual_review_changed"):
                store.validate_approval(self.db, self.ctx, item)
        newer = self.observed(CHANGE, owner="second")
        self.assertFalse(self.stale(a))
        self.assertFalse(self.stale(newer))
        self.assertTrue(self.stale(b))
        self.assertEqual(store.head(self.db, self.ctx), self.ctx)

    def test_equal_instant_agreement_and_unrelated_or_stopped_work_are_not_conflicts(self):
        at = store._time(self.db)
        a = self.observed(CHANGE, at=at)
        b = self.observed(CHANGE, parent=PARENT, child=None, at=at)
        self.observed({}, child=SIBLING, at=at)
        self.observed({}, day=self.day-DAY, at=at)
        for state in ("running", "cancelled", "failed", "expired"):
            self.observed(OTHER, end=state, at=at)
        self.assertFalse(self.stale(a))
        self.assertFalse(self.stale(b))
        self.observed({}, owner="second", at=at)
        self.assertTrue(self.stale(a))
        self.assertTrue(self.stale(b))

    def test_equal_instant_automatic_no_change_stops_an_already_confirmed_revision(self):
        checks.install(self.db, role=None)
        at = store._time(self.db)
        item = self.observed(CHANGE, at=at)
        store.confirm(self.db, self.ctx, "admin", item["job_id"], item["token"])
        approved = store._load(self.db, self.ctx, "admin", item["job_id"])
        self.assertEqual(approved["state"], "confirmed")
        self.automatic(self.day, at=at)
        self.assertTrue(self.stale(approved))
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_changed"):
            store.validate_approval(self.db, self.ctx, approved)
        self.assertEqual(store.head(self.db, self.ctx), self.ctx)

    def stale_at(self, item, stamp):
        # Advance the query's single clock, not PostgreSQL's transaction start
        # or the host wall clock. The full production predicates still run.
        self.db.execute("SELECT set_config('test.review_clock',%s,true)", (stamp.isoformat(),))
        sql = freshness._MANUAL.replace("statement_timestamp()", "current_setting('test.review_clock')::timestamptz")
        with patch.object(freshness, "_MANUAL", sql):
            return self.stale(item)

    def test_year_prefix_expires_at_pacific_midnight_not_transaction_start(self):
        first = self.case.first
        last = first+2*DAY
        a = self.observed(CHANGE, day=last)
        first_edge = datetime.combine(self.case.today+DAY, time(), PT)
        second_edge = first_edge+DAY
        for changed_day in (first, first+DAY, None):
            for state in ("preview", "confirmed"):
                with self.subTest(changed_day=changed_day, state=state), self.db.transaction(force_rollback=True):
                    # The synthetic expiry is deliberately after both local midnights,
                    # even on a 25-hour fall-back day.
                    created = store._time(self.db)
                    key = fixture._job(self.db, self.ctx["release_id"], "older-prefix",
                                       parent_asin=PARENT, child_asin=None, first_day=first, last_day=last,
                                       created_at=created, updated_at=created, expires_at=second_edge+DAY)
                    self.case._seal(key, unchanged={first, first+DAY}-{changed_day})
                    if state == "confirmed":
                        fixture._state(self.db, key, state)
                    b = store._load(self.db, self.ctx, "admin", key)
                    for stamp in (first_edge-timedelta(microseconds=1), first_edge,
                                  second_edge-timedelta(microseconds=1), second_edge,
                                  b["expires_at"]-timedelta(microseconds=1), b["expires_at"]):
                        deadline, _ = store._window(self.db, b, stamp)
                        self.assertEqual(self.stale_at(a, stamp), stamp < deadline, stamp)

    def test_incomplete_or_untrusted_aged_prefix_cannot_veto_another_preview(self):
        first = self.case.first
        last = first+2*DAY
        a = self.observed(CHANGE, day=last)
        cutoff = datetime.combine(self.case.today+2*DAY, time(), PT)
        created = store._time(self.db)
        key = fixture._job(self.db, self.ctx["release_id"], "prefix-copy", parent_asin=PARENT,
                           child_asin=None, first_day=first, last_day=last, created_at=created,
                           updated_at=created, expires_at=cutoff+DAY)
        self.case._seal(key, unchanged={first, first+DAY})
        # Sealed production rows are immutable. Exercise missing/corrupt rows
        # on a transaction-local copy instead of disabling any ledger guard.
        self.db.execute("""CREATE TEMP TABLE review_day_copy ON COMMIT DROP AS
                           SELECT * FROM v6.product_review_day""")
        sql = freshness._MANUAL.replace("v6.product_review_day", "pg_temp.review_day_copy")
        with patch.object(freshness, "_MANUAL", sql):
            self.assertTrue(self.stale_at(a, cutoff))
            for action in ("DELETE FROM pg_temp.review_day_copy",
                           "UPDATE pg_temp.review_day_copy SET receipt_id='unexpected'",
                           """UPDATE pg_temp.review_day_copy SET changes='{"unexpected":{}}'::jsonb"""):
                with self.subTest(action=action), self.db.transaction(force_rollback=True):
                    query = action+" WHERE job_id=%s AND report_date=%s"
                    self.assertEqual(self.db.execute(query, (key, first+DAY)).rowcount, 1)
                    self.assertFalse(self.stale_at(a, cutoff))

    def test_unfinished_work_does_not_block_and_completed_checks_survive_expiry(self):
        a = self.observed(CHANGE)
        after_expiry = store._time(self.db) + 3*DAY
        self.observed(OTHER, end="running")
        self.assertFalse(self.stale(a))
        self.observed(OTHER, owner="second")
        self.assertFalse(self.stale_at(a, after_expiry))
        self.observed({}, parent=PARENT, child=None)
        self.assertTrue(self.stale_at(a, after_expiry))

    def test_newer_automatic_no_change_supersedes_older_preview_on_same_batch(self):
        checks.install(self.db, role=None)
        item = self.observed(CHANGE)
        self.automatic(self.case.today-8*DAY)
        self.assertFalse(self.stale(item))
        self.automatic(self.day)
        self.assertTrue(self.stale(item))
        expired=store.active(self.db,self.ctx,"admin",CHILD)
        self.assertEqual((expired["state"],expired["reason"],expired["changes"],expired["token"]),
                         ("expired","manual_review_superseded",[],None))
        self.assertNotIn("valid_until_pt",expired)
        with self.assertRaisesRegex(InvalidEvidence,"manual_review_changed"):
            store.confirm(self.db,self.ctx,"admin",item["job_id"],item["token"])
        with self.assertRaisesRegex(InvalidEvidence,"manual_review_changed"):
            store.validate_approval(self.db,self.ctx,item)
        self.assertEqual(store.head(self.db, self.ctx), self.ctx)
        fresh = self.observed(CHANGE, parent=PARENT, child=None)
        self.assertFalse(self.stale(fresh))
        self.assertFalse(self.stale(item))

    def test_parent_not_invalidated_by_unrelated_sibling_or_identical_child_result(self):
        item = self.observed(CHANGE, parent=PARENT, child=None)
        self.observed({}, child=SIBLING)
        self.observed({}, child=fixture.OTHER)
        self.observed({}, day=self.day-DAY)
        self.observed(CHANGE)
        self.assertFalse(self.stale(item))
        self.observed(OTHER, owner="second")
        self.assertTrue(self.stale(item))
        self.observed(CHANGE)
        self.assertFalse(self.stale(item))

    def test_child_invalidated_by_parent_only_if_this_child_no_longer_matches(self):
        item = self.observed(CHANGE)
        self.observed({**CHANGE, SIBLING: {"clicks": [0, 12]}}, parent=PARENT, child=None)
        self.assertFalse(self.stale(item))
        self.observed({SIBLING: {"clicks": [0, 12]}}, parent=PARENT, child=None)
        self.assertTrue(self.stale(item))
        self.observed(CHANGE)
        self.assertFalse(self.stale(item))
        self.observed({}, parent=PARENT, child=None)
        self.assertTrue(self.stale(item))

    def test_only_sealed_live_conclusions_participate_and_rolling_days_are_excluded(self):
        item = self.observed(CHANGE)
        for state in ("running", "cancelled", "failed", "expired"):
            self.observed(OTHER, end=state)
            self.assertFalse(self.stale(item))
        recent = self.observed(CHANGE, day=self.day+DAY)
        self.observed({}, day=self.day+DAY)
        self.assertFalse(self.stale(recent))
        self.assertFalse(self.stale(item))
        self.observed(OTHER, end="confirmed")
        self.assertTrue(self.stale(item))
