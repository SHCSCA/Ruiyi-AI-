"""Later observations must supersede stale previews, including unchanged checks."""
from datetime import date, timedelta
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
from v6_metrics import InvalidEvidence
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

    def observed(self, changes, *, parent=None, child=CHILD, day=None, owner="admin", end=None):
        day = day or self.day
        self.n += 1
        at = store._time(self.db)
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

    def automatic(self, day):
        batch = self.ctx["batches"][day]
        self.db.execute("""INSERT INTO v6.focus_recheck
            (store_id,sid,scope_id,report_date,checkpoint,run_day,checked_at,prior_release_id,
             release_id,prior_batch_id,batch_id,source_sha256,changes)
            VALUES (%s,%s,%s,%s,%s,%s,clock_timestamp(),%s,%s,%s,%s,%s,'{}'::jsonb)""",
            (fixture.STORE, fixture.SID, fixture.SCOPE, day, (self.case.today-day).days, self.case.today,
             self.ctx["release_id"], self.ctx["release_id"], batch, batch, digest("matched")))

    def stale(self, item):
        return freshness.conflicts(self.db, item, self.case.closed)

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
