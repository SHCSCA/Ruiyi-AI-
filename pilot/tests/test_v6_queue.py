"""Pacific scheduling plus optional rollback-only tests against the real M1 schema."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import os
import unittest
from uuid import uuid4

import v6_queue as q
from v6_metrics import PT, PERFORMANCE, bounds

DSN = os.getenv("RUIYI_V6_INTEGRATION_DSN") or os.getenv("RUIYI_WAREHOUSE_INTEGRATION_DSN")
SCOPE = "a" * 64


class Planning(unittest.TestCase):
    def jobs(self, when, **options):
        return q.plan("test-shop", PERFORMANCE, SCOPE, datetime.fromisoformat(when), **options)

    def test_slots_deduplicate_same_second_and_separate_folded_hours(self):
        a = self.jobs("2026-11-01T01:15:02-07:00")[0]
        b = self.jobs("2026-11-01T01:15:29-07:00")[0]
        c = self.jobs("2026-11-01T01:15:02-08:00")[0]
        self.assertEqual(a.task_key, b.task_key)
        self.assertNotEqual(a.task_key, c.task_key)
        self.assertEqual(c.slot-a.slot, timedelta(hours=1))
        self.assertEqual(a.report_date, date(2026, 11, 1))
        for field, value in [("store_id", "another"), ("endpoint", "/other"), ("scope_id", "b"*64)]:
            self.assertNotEqual(replace(a, **{field: value}).task_key, a.task_key)

    def test_day_close_and_every_recheck_fit_short_and_long_dst_days(self):
        for stamp in ["2026-03-08T08:00:00Z", "2026-11-01T07:00:00Z"]:
            jobs = self.jobs(stamp)
            self.assertEqual(len(jobs), 61)
            self.assertEqual(len({job.task_key for job in jobs}), 61)
            self.assertEqual([job.phase for job in jobs].count("rolling14"), 13)
            self.assertEqual([job.phase for job in jobs].count("rolling60"), 46)
            self.assertEqual(jobs[1].phase, "close")
            self.assertEqual(jobs[1].slot, bounds(jobs[1].report_date)[1])
            for index, job in enumerate(jobs):
                self.assertEqual(job.slot.astimezone(PT).date(), jobs[0].report_date)
                self.assertEqual(job.report_date, jobs[0].report_date-timedelta(days=index))

    def test_reopen_gap_uses_original_close_identity(self):
        old = self.jobs("2026-03-09T00:01:00-07:00")[1]
        gaps = self.jobs("2026-03-11T00:00:00-07:00", history_days=0, include_today=False,
                         first_unclosed=old.report_date)
        self.assertEqual(len(gaps), 3)
        self.assertEqual(old.task_key, gaps[-1].task_key)
        self.assertTrue(all(job.phase == "close" for job in gaps))

    def test_reject_invalid_windows_secrets_and_unzoned_times(self):
        for options in ({"interval_seconds": 0}, {"history_days": 61}):
            with self.assertRaises(ValueError):
                self.jobs("2026-07-01T00:00:00Z", **options)
        with self.assertRaises(ValueError):
            self.jobs("2026-07-01T00:00:00")
        with self.assertRaisesRegex(ValueError, "^invalid_endpoint$"):
            q.plan("test-shop", "/anything?token=secret", SCOPE, datetime.now(timezone.utc))

    def test_backoff_respects_provider_and_cap(self):
        self.assertEqual([q.retry_delay(i) for i in (1, 2, 3, 20)], [5, 10, 20, 1800])
        self.assertEqual(q.retry_delay(1, 61.1), 62)
        with self.assertRaises(ValueError):
            q.retry_delay(1, float("nan"))


@unittest.skipUnless(DSN, "requires an isolated PostgreSQL test DSN")
class QueuePG(unittest.TestCase):
    def setUp(self):
        import v6_store
        self.db = db = v6_store.connect(DSN)
        self.addCleanup(db.close)
        self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
        self.enterContext(db.transaction(force_rollback=True))
        self.store = "queue-" + uuid4().hex
        self.sid = int.from_bytes(os.urandom(6), "big") + 1
        v6_store.install(db, self.store, self.sid)
        q.install(db)
        q.install(db)
        self.now = db.execute("SELECT clock_timestamp()").fetchone()[0]
        self.day = self.now.astimezone(PT).date()-timedelta(days=4)

    def submit(self, minute=1, endpoint=PERFORMANCE, scope=SCOPE):
        slot = bounds(self.day)[1]+timedelta(minutes=minute)
        return q.enqueue(self.db, q.Task(self.store, endpoint, scope, self.day, "manual", slot))

    def take(self, key):
        return q.claim(self.db, "test-worker", store_id=self.store, task_key=key)

    def ready(self, key):
        self.db.execute("""UPDATE v6.sys_capture_checkpoint SET not_before=clock_timestamp()-interval '1 second'
            WHERE store_id=%s AND task_key=%s""", (self.store, key))

    def batch(self, scope=SCOPE):
        batch = hashlib.sha256(os.urandom(16)).hexdigest()
        self.db.execute("""INSERT INTO v6.sys_batch(batch_id,store_id,sid,endpoint,scope_id,scope,source_kind,
                first_day,last_day,currency,received_at,contract_version,expected_rows,received_rows,page_count,
                state,verified_at)
            VALUES (%s,%s,%s,%s,%s,'{}','response',%s,%s,'USD',now(),'test',2,2,1,'checked',now())""",
            (batch, self.store, self.sid, PERFORMANCE, scope, self.day, self.day))
        raw = b"[]"
        body = gzip.compress(raw)
        self.db.execute("""INSERT INTO v6.ods_response(batch_id,page_no,request,request_sha256,observed_at,
                row_count,total,body_sha256,body_gzip,gzip_sha256)
            VALUES (%s,1,'{}','example',now(),2,2,%s,%s,%s)""",
            (batch, hashlib.sha256(raw).hexdigest(), body, hashlib.sha256(body).digest()))
        return batch

    def test_write_guard_fences_other_connections_without_table_grants(self):
        import v6_store
        from v6_metrics import InvalidEvidence
        # Even a statement matching zero rows must conflict with an exclusive
        # confirmation. Another regular writer can share the lock meanwhile.
        key="hashtextextended('ruiyi:v6:product-queue-write',0)"
        with v6_store.connect(DSN) as other:
            with other.transaction(force_rollback=True):
                other.execute(f"SELECT pg_advisory_xact_lock_shared({key})")
                self.db.execute("UPDATE v6.sys_capture_gate SET paused=false WHERE false")
                with self.assertRaisesRegex(InvalidEvidence,"queue_changed"):
                    q.guard_writes(self.db)
            with other.transaction(force_rollback=True):
                self.assertFalse(other.execute(f"SELECT pg_try_advisory_xact_lock({key})").fetchone()[0])
            q.guard_writes(self.db)
            self.assertFalse(other.execute(f"SELECT pg_try_advisory_xact_lock_shared({key})").fetchone()[0])
            self.submit()
        with self.db.transaction(force_rollback=True):
            self.db.execute("ALTER TABLE v6.dim_stores DISABLE TRIGGER dim_stores_queue_guard")
            with self.assertRaisesRegex(InvalidEvidence,"missing_product_queue_guard"):
                q.guard_writes(self.db)

    def test_filter_intraday_coalescing_and_midnight(self):
        db = self.db
        midnight = bounds(self.now.astimezone(PT).date())[0]
        jobs = q.plan(self.store, PERFORMANCE, SCOPE, midnight)
        keys = q.enqueue_many(db, jobs)
        self.assertEqual(keys, q.enqueue_many(db, jobs))
        self.assertIsNone(q.claim(db, "worker", store_id=self.store, scope_id="b"*64))
        lease = q.claim(db, "worker", store_id=self.store, scope_id=SCOPE, phase="intraday", endpoint=PERFORMANCE)
        self.assertEqual(lease.task_key, keys[0])
        self.assertEqual(q.enqueue(db, replace(jobs[0], slot=midnight+timedelta(seconds=30))), keys[0])
        self.assertIsNone(self.take(keys[0]))
        older = q.plan(self.store, PERFORMANCE, SCOPE, midnight-timedelta(seconds=1), history_days=0)[0]
        key = q.enqueue(db, older)
        self.assertIsNone(self.take(key))
        self.assertEqual(q.status(db, self.store, key)["reason"], "day_closed")
        self.assertEqual(q.retire(db, self.store), 1)

    def test_restart_expiry_and_monotonic_publication_fence(self):
        db, key = self.db, self.submit()
        lease = self.take(key)
        active = q.renew(db, lease, lease_seconds=300)
        self.assertGreater(active.lease_until, lease.lease_until)
        q.checkpoint(db, lease, page=1, offset=1, total=2, page_sha256="b"*64)
        db.execute("""UPDATE v6.sys_capture_checkpoint SET lease_until=clock_timestamp()-interval '1 second'
            WHERE store_id=%s AND task_key=%s""", (self.store, key))
        with self.assertRaises(q.LeaseLost):
            q.renew(db, lease)
        next_lease = self.take(key)
        self.assertEqual((next_lease.attempt, next_lease.run_id, next_lease.offset), (2, lease.run_id, 1))
        self.assertNotEqual(next_lease.lease_id, lease.lease_id)
        with self.assertRaises(q.LeaseLost):
            q.fail(db, lease, "timeout")
        latest = self.take(self.submit(2))
        with self.assertRaisesRegex(q.LeaseLost, "superseded"):
            q.assert_owner(db, next_lease)
        with self.assertRaises(q.LeaseLost):
            q.finish(db, next_lease, "d"*64)
        self.assertEqual(q.status(db, self.store, key)["reason"], "superseded")
        self.assertEqual(q.assert_owner(db, latest), latest)

    def test_conflicting_page_forces_a_fresh_run_without_erasing_receipts(self):
        db, key = self.db, self.submit()
        lease = self.take(key)
        page = dict(page=1, offset=1, total=2, page_sha256="b"*64)
        q.checkpoint(db, lease, **page)
        self.assertEqual(q.checkpoint(db, lease, **page).offset, 1)
        with self.assertRaises(q.PageDrift):
            q.checkpoint(db, lease, **{**page, "page_sha256": "c"*64})
        with self.assertRaises(q.PageDrift):
            q.checkpoint(db, lease, page=2, offset=2, total=3, page_sha256="d"*64)
        q.fail(db, lease, "pagination_drift")
        self.assertIsNone(self.take(key))
        self.ready(key)
        retry = self.take(key)
        self.assertNotEqual(retry.run_id, lease.run_id)
        self.assertEqual((retry.page, retry.offset, retry.total), (0, 0, None))
        self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_capture_page WHERE store_id=%s",
                                    (self.store,)).fetchone()[0], 1)

    def test_endpoint_and_store_limits_are_atomic_and_failures_are_redacted(self):
        db = self.db
        a, b = self.take(self.submit()), self.take(self.submit(endpoint="/other"))
        budgets = dict(store_limit=2, endpoint_limit=1, window_seconds=90)
        self.assertEqual(q.reserve(db, a, **budgets), 0)
        self.assertGreater(q.reserve(db, a, **budgets), 0)
        self.assertEqual(q.reserve(db, b, **budgets), 0)
        self.assertGreater(q.reserve(db, b, store_limit=2, endpoint_limit=9, window_seconds=90), 0)
        self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_capture_request WHERE store_id=%s",
                                    (self.store,)).fetchone()[0], 2)
        q.fail(db, a, "permission")
        self.assertIsNone(self.take(a.task_key))
        self.assertTrue(q.status(db, self.store, a.task_key)["paused"])
        self.assertEqual(q.resume(db, self.store, PERFORMANCE), 1)
        self.assertIsNotNone(self.take(a.task_key))
        q.fail(db, b, "provider-token=dont-record-this", max_attempts=1)
        state = q.status(db, self.store, b.task_key)
        self.assertEqual((state["status"], state["reason"]), ("failed", "unknown"))
        self.assertNotIn("dont-record-this", repr(state))

    def test_finish_validates_batch_and_rolls_back_with_publication(self):
        db, key = self.db, self.submit()
        lease = self.take(key)
        q.checkpoint(db, lease, page=1, offset=2, total=2, page_sha256=hashlib.sha256(b"[]").hexdigest())
        with self.assertRaisesRegex(ValueError, "batch_not_verified_for_task"):
            q.finish(db, lease, self.batch("b"*64))
        good = self.batch()
        with db.transaction(force_rollback=True):
            q.assert_owner(db, lease)
            q.finish(db, lease, good)
            self.assertEqual(q.status(db, self.store, key)["status"], "checked")
        self.assertEqual(q.status(db, self.store, key)["status"], "running")
        self.assertEqual(q.finish(db, lease, good), "checked")
        self.assertEqual(q.status(db, self.store, key)["batch_id"], good)
        with self.assertRaises(q.LeaseLost):
            q.finish(db, lease, good)
