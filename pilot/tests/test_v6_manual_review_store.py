"""Exercise real review SQL and release selection on a disposable local PostgreSQL database."""
from datetime import timedelta
from decimal import Decimal
import os
from unittest import TestCase
from unittest.mock import patch

import test_v6_manual_review_schema as fixture
import v6_focus as focus
import v6_focus_release as publication
import v6_manual_review_schema as schema
import v6_manual_review_store as store
from v6_metrics import InvalidEvidence, PT
from v6_release import days, manifest_hash
from v6_store import canonical, connect, digest


DAY = timedelta(days=1)
PARENT, CHILD = fixture.PARENT, fixture.CHILD
STORE, SID, SCOPE = fixture.STORE, fixture.SID, fixture.SCOPE
EMPTY = "SELECT to_regnamespace('v6'),to_regnamespace('lx_source')"


class ReviewStore(TestCase):
    def setUp(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        name = fixture._target(dsn)
        db = self.db = self.enterContext(connect(dsn))
        self.assertEqual(db.execute("""SELECT current_database()=%s AND
            ((inet_server_addr() IS NULL AND inet_client_addr() IS NULL) OR
             (inet_server_addr() IN ('127.0.0.1'::inet,'::1'::inet)
              AND inet_client_addr() IN ('127.0.0.1'::inet,'::1'::inet)))""", (name,)).fetchone(), (True,))
        self.assertEmpty()
        self.addCleanup(self.assertEmpty)
        self.enterContext(db.transaction(force_rollback=True))
        now = store._time(db)
        self.today = now.astimezone(PT).date()
        self.first = self.today - 365*DAY
        self.closed = self.today - 3*DAY
        # Only the fixture's calendar is dynamic. Use the actual release hash,
        # head, owner checks, queue triggers and deferred receipt constraint.
        self.enterContext(patch.multiple(publication, FIRST=self.first, EFFECTIVE=self.closed+DAY))
        mapping = {day: digest("seed/"+str(day)) for day in days(self.first, self.today)}
        history = {d: key for d, key in mapping.items() if d <= self.closed}
        with patch.multiple(fixture, DATES=history, AT=now):
            fixture._setup(db)
        schema.install(db, role=None)
        for day, key in mapping.items():
            if day > self.closed:
                self._origin(day, key, now)
        self.ctx = self._manifest(mapping)
        self.assertEqual(db.execute("SELECT count(*) FROM v6.focus_release_day").fetchone(), (366,))

    def assertEmpty(self):
        self.assertEqual(self.db.execute(EMPTY).fetchone(), (None, None))

    def tearDown(self):
        self.db.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def _origin(self, day, key, stamp):
        if day <= self.closed:
            self.db.execute("""INSERT INTO v6.focus_origin
                (store_id,sid,scope_id,batch_id,report_date,legacy_release_id,legacy_scope,received_at,verified_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (STORE, SID, SCOPE, key, day, fixture.ANCHOR_ID, fixture.LEGACY, stamp, stamp))
            return
        self.db.execute("""INSERT INTO lx_source.receipt(store_id,receipt_id,origin,acquired_at,attrs)
            VALUES (%s,%s,'lingxing-mcp',%s,%s::jsonb)""",
            (STORE, key, stamp, canonical(dict(day=str(day), kind="focus_product_capture_v1"))))
        self.db.execute("""INSERT INTO v6.focus_origin
            (store_id,sid,scope_id,batch_id,report_date,receipt_id,fact_key,received_at,verified_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (STORE, SID, SCOPE, key, day, key, digest("fact/"+key), stamp, stamp))

    def _manifest(self, mapping, previous=None):
        stamp = store._time(self.db)
        latest = self.db.execute("SELECT received_at FROM v6.focus_origin WHERE batch_id=%s",
                                 (mapping[self.today],)).fetchone()[0]
        self.db.execute("""INSERT INTO v6.focus_manifest
            (store_id,sid,scope_id,previous_id,legacy_release_id,first_day,effective_day,last_day,
             product_received_at,published_at,batches,manifest_sha256)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)""",
            (STORE, SID, SCOPE, previous, fixture.ANCHOR_ID, self.first, self.closed+DAY, self.today,
             latest, stamp, canonical({str(d): key for d, key in mapping.items()}),
             manifest_hash("preview", STORE, SCOPE, mapping)))
        return store.head(self.db, dict(store_id=STORE, sid=SID, stage="preview"))

    def _revise(self, day):
        key = digest("replacement/"+str(day))
        self._origin(day, key, store._time(self.db))
        newer = self._manifest({**self.ctx["batches"], day: key}, self.ctx["release_id"])
        self.assertEqual(self.db.execute("SELECT batch_id FROM v6.focus_release_day "
            "WHERE release_id=%s AND report_date=%s", (newer["release_id"], day)).fetchone(), (key,))
        return newer

    def _create(self, *, parent=None, child=CHILD, first=None, last=None, username="admin"):
        return store.create(self.db, self.ctx, username, parent=parent, child=child,
                            first=first or self.closed, last=last or self.closed)

    def _seal(self, key, *, stamp=None, unchanged=()):
        """Act only as a synthetic producer of sealed rows, with no provider I/O."""
        db = self.db
        stamp = stamp or store._time(db)
        db.execute("UPDATE v6.product_review_job SET state='running',updated_at=%s WHERE job_id=%s",
                   (stamp, key))
        item = store._load(db, self.ctx, "admin", key)
        with patch.multiple(fixture, RECEIVED=stamp, DATES=self.ctx["batches"]):
            for day in days(item["first_day"], item["last_day"]):
                if day in unchanged:
                    fixture._day(db, key, day, stamp=stamp)
                    continue
                scope = focus.members(PARENT) if item["parent_asin"] else {CHILD}
                receipt = fixture._receipt(db, key, day, scope)
                delta = {CHILD: {"spend": [Decimal("12.99"), Decimal("11.03")], "clicks": [2, 1]}}
                fixture._day(db, key, day, receipt, delta, stamp=stamp)
        token = store.signature(item, store._dates(db, key))
        db.execute("UPDATE v6.product_review_job SET state='preview',updated_at=%s,token=%s WHERE job_id=%s",
                   (stamp, token, key))
        return token

    def test_same_owner_coalesces_only_identical_active_requests_and_can_cancel(self):
        args = dict(parent=PARENT, child=None, first=self.first, last=self.today-DAY)
        job = self._create(**args)
        key = job["job_id"]
        self.assertRegex(key, "^[0-9a-f]{64}$")
        self.assertEqual((job["state"], job["total_days"], job["checked_days"]), ("queued", 365, 0))
        self.assertEqual((job["parent_asin"], job["child_asin"], job["token"]), (PARENT, None, None))
        self.assertEqual(self._create(**args), job)
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_busy"):
            self._create(parent=PARENT, child=None)
        self.assertEqual(self.db.execute("SELECT count(*) FROM v6.product_review_job").fetchone(), (1,))
        self.assertNotEqual(self._create(username="second", **args)["job_id"], key)
        self.assertNotEqual(self._create()["job_id"], key)
        self.assertEqual(store.cancel(self.db, self.ctx, "admin", key)["state"], "cancelled")
        self.assertNotEqual(self._create(**args)["job_id"], key)
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_not_ready"):
            store.cancel(self.db, self.ctx, "admin", key)

    def test_other_admin_cannot_read_cancel_or_approve_even_with_the_actual_token(self):
        key = self._create()["job_id"]
        token = self._seal(key)
        for operation, args in ((store.get, ()), (store.cancel, ()), (store.confirm, (token,))):
            with self.subTest(operation=operation.__name__), self.assertRaisesRegex(
                    InvalidEvidence, "manual_review_missing"):
                operation(self.db, self.ctx, "second", key, *args)
        self.assertEqual(store.get(self.db, self.ctx, "admin", key)["token"], token)
        cancelled = store.cancel(self.db, self.ctx, "admin", key)
        self.assertEqual((cancelled["state"], cancelled["token"], cancelled["changes"]),
                         ("cancelled", None, []))
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_not_ready"):
            store.confirm(self.db, self.ctx, "admin", key, token)

    def test_preview_is_bound_to_the_verified_days_and_confirmed_only_once(self):
        args = dict(parent=PARENT, child=None, first=self.closed-DAY, last=self.today-DAY)
        key = self._create(**args)["job_id"]
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_not_ready"):
            store.confirm(self.db, self.ctx, "admin", key, digest("not ready"))
        token = self._seal(key, unchanged={self.closed-DAY})
        preview = store.get(self.db, self.ctx, "admin", key)
        self.assertEqual(self._create(**args), preview)
        self.assertEqual((preview["token"], preview["checked_days"], preview["state"]), (token, 4, "preview"))
        self.assertEqual([(r["day"], r["child_asin"], r["can_apply"]) for r in preview["changes"]],
                         [(str(self.closed+i*DAY), CHILD, i == 0) for i in range(3)])
        self.assertEqual(preview["changes"][0]["fields"]["spend"], [Decimal("12.99"), Decimal("11.03")])
        checks={str(entry[0]):entry[-1] for entry in store._dates(self.db,key)}
        self.assertTrue(all(r["checked_at"]==checks[r["day"]] for r in preview["changes"]))
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_changed"):
            store.confirm(self.db, self.ctx, "admin", key, digest("wrong token"))
        self.assertEqual(store.get(self.db, self.ctx, "admin", key), preview)
        result = store.confirm(self.db, self.ctx, "admin", key, token)
        self.assertEqual((result["state"], result["token"], result["result_release_id"]), ("confirmed", None, None))
        approved = store.validate_approval(self.db, self.ctx, store._load(self.db, self.ctx, "admin", key))
        self.assertEqual([row[0] for row in approved], [self.closed])
        for operation, args in ((store.confirm, (token,)), (store.cancel, ())):
            with self.assertRaisesRegex(InvalidEvidence, "manual_review_not_ready"):
                operation(self.db, self.ctx, "admin", key, *args)
        self.assertEqual(store.head(self.db, self.ctx), self.ctx)

    def test_rolling_dates_are_preview_only(self):
        key = self._create(first=self.today-2*DAY, last=self.today-DAY)["job_id"]
        token = self._seal(key)
        result = store.get(self.db, self.ctx, "admin", key)
        self.assertEqual([r["can_apply"] for r in result["changes"]], [False, False])
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_not_ready"):
            store.confirm(self.db, self.ctx, "admin", key, token)
        self.assertEqual(store.get(self.db, self.ctx, "admin", key)["state"], "preview")

    def test_expired_preview_hides_changes_and_does_not_block_a_new_request(self):
        # Model a completed preview with an elapsed lifetime without sleeping
        # or modifying a previously issued expiry or the database clock.
        stamp = self.ctx["published"]
        expiry = stamp + timedelta(microseconds=1)
        key = fixture._job(self.db, self.ctx["release_id"], "expired", first_day=self.closed,
                           last_day=self.closed, created_at=stamp, updated_at=stamp, expires_at=expiry)
        token = self._seal(key, stamp=stamp)
        self.assertGreaterEqual(store._time(self.db), expiry)
        result = store.get(self.db, self.ctx, "admin", key)
        self.assertEqual((result["state"], result["token"], result["changes"]), ("expired", None, []))
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_expired"):
            store.confirm(self.db, self.ctx, "admin", key, token)
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_expired"):
            store.cancel(self.db,self.ctx,"admin",key)
        self.assertNotEqual(self._create()["job_id"], key)

    def test_a_changed_base_day_blocks_even_a_correct_token_on_the_new_head(self):
        key = self._create()["job_id"]
        token = self._seal(key)
        newer = self._revise(self.closed)
        self.assertNotEqual(newer["batches"][self.closed], self.ctx["batches"][self.closed])
        for ctx in (self.ctx, newer):
            with self.assertRaisesRegex(InvalidEvidence, "manual_review_changed"):
                store.confirm(self.db, ctx, "admin", key, token)
        blocked=store.get(self.db,newer,"admin",key)
        self.assertEqual((blocked["state"],blocked["token"],blocked["changes"],blocked["reason"]),
                         ("expired",None,[],"manual_review_changed"))
        fresh=store.create(self.db,newer,"admin",parent=None,child=CHILD,first=self.closed,last=self.closed)
        self.assertNotEqual(fresh["job_id"],key)
        self.assertEqual(store._load(self.db,newer,"admin",key)["state"],"expired")

    def test_another_tab_may_recover_only_its_own_subject(self):
        key=self._create()["job_id"]
        self.assertEqual(store.active(self.db,self.ctx,"admin",CHILD)["job_id"],key)
        self.assertEqual(store.active(self.db,self.ctx,"admin",PARENT),{"state":"none"})
        self.assertEqual(store.active(self.db,self.ctx,"second",CHILD),{"state":"none"})
        token=self._seal(key)
        newer=self._revise(self.today)
        resumed=store.active(self.db,newer,"admin",CHILD)
        self.assertEqual((resumed["state"],resumed["token"],resumed["base_release_id"]),
                         ("preview",token,self.ctx["release_id"]))
        store.cancel(self.db,newer,"admin",key)
        self.assertEqual(store.active(self.db,newer,"admin",CHILD),{"state":"none"})

    def test_year_boundary_expires_unchecked_and_changed_but_keeps_verified_unchanged_prefix(self):
        first=self.first
        next_day=store._time(self.db).astimezone(PT).replace(hour=0,minute=0,second=0,microsecond=0)+DAY
        for kind in ("queued","changed","checked"):
            with self.subTest(kind=kind),self.db.transaction(force_rollback=True):
                job=self._create(first=first,last=first+DAY)
                self.assertEqual(job["valid_until_pt"],next_day.strftime("%Y-%m-%d %H:%M:%S"))
                key=job["job_id"]
                if kind!="queued":
                    token=self._seal(key,unchanged={first} if kind=="checked" else ())
                with patch.object(store,"_time",return_value=next_day):
                    found=store.active(self.db,self.ctx,"admin",CHILD)
                    if kind=="checked":
                        self.assertEqual(found["prior_unchanged_days"],1)
                        self.assertEqual(found["state"],"preview")
                        self.assertEqual(found["token"],token)
                        self.assertEqual([c["day"] for c in found["changes"]],[str(first+DAY)])
                    else:
                        self.assertEqual((found["state"],found["reason"],found["changes"],found["token"]),
                                         ("expired","manual_review_window",[],None))
                        if kind=="changed":
                            with self.assertRaisesRegex(InvalidEvidence,"manual_review_changed"):
                                store.confirm(self.db,self.ctx,"admin",key,token)

    def test_a_new_intraday_batch_does_not_invalidate_unchanged_historical_evidence(self):
        key = self._create()["job_id"]
        token = self._seal(key)
        newer = self._revise(self.today)
        result = store.confirm(self.db, newer, "admin", key, token)
        self.assertEqual((result["state"], result["base_release_id"]), ("confirmed", self.ctx["release_id"]))
