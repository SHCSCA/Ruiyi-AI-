"""Synthetic scheduling cases. No durable database, network, subprocess or real credentials."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import unittest
from unittest.mock import MagicMock, patch

from lx_collect_routes import Job
import v6_queue as queue
import v6_schedule as schedule
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds
from v6_store import canonical, digest, scope_of

DAY = date(2026, 11, 1)
NOW = bounds(DAY)[0] + timedelta(hours=8)
CTX = dict(store_id="demo", sid=41, stage="preview", scope_id=digest("products"))
POLICY = schedule.Policy("77", (6, 48), (6,))
PRIOR = dict(first=DAY - 10 * schedule.DAY, last=DAY, closed_through=DAY - schedule.DAY, intraday=True,
             batches={DAY - i * schedule.DAY: digest(str(i)) for i in range(11)}, release_id=2)
PRODUCT = Job(6, 41, str(DAY), "77")
SETTINGS = Job(48, 41, str(DAY), "77")
JOBS = {schedule._scope(t): t for t in (PRODUCT, SETTINGS)}


def lease(job=PRODUCT):
    return queue.Lease(CTX["store_id"], job.path, schedule._scope(job), DAY, "intraday",
                       NOW, "lease", NOW + timedelta(minutes=3), 1, "run", 0, 0, None)


def receipt(identifier=1, total=1, **extra):
    row = dict(profile_id=77, campaign_id=11, ad_group_id=111, ad_id=identifier, report_date=str(DAY))
    return canonical(dict(code=0, total=total, data=[row], **extra)).encode(), NOW.isoformat()


class Schedule(unittest.TestCase):
    def test_blocked_inputs(self):
        for invalid in ({"ads": (53,), "hourly": ()}, {"ads": (18,), "hourly": ()},
                        {"profile": None}, {"hourly": (13,)}, {"interval": 20}, {"interval": 65},
                        {"ad_budget": 20}, {"max_pages": 0}, {"min_free_mib": 2047}):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidEvidence):
                replace(POLICY, **invalid)

    def test_request_whitelist_and_profile(self):
        original = {**scope_of(PRODUCT.path, PRODUCT.filters), "profile_id": "77"}
        self.assertEqual(schedule._template(6, 41, "77", original, DAY), PRODUCT)
        self.assertIsNone(schedule._template(6, 41, "78", original, DAY))
        other = {**original, "filters": {**original["filters"], "campaign_id": 1}}
        self.assertIsNone(schedule._template(6, 41, "77", other, DAY))
        self.assertIsNone(schedule._template(6, 42, "77", original, DAY))

    def test_only_previously_approved_scopes_and_same_registry(self):
        policy = replace(POLICY, ads=(6,))
        scope = {**scope_of(PRODUCT.path, PRODUCT.filters), "profile_id": "77"}
        spec = dict(path=PRODUCT.path)
        ok = (6, PRODUCT.path, digest(canonical(spec)), spec)
        source = (PRODUCT.path, digest(canonical(scope)), scope)
        db = MagicMock()
        db.execute.side_effect = [[ok], [source, source]]
        with patch.object(schedule, "endpoint_contract", return_value=spec):
            self.assertEqual(schedule._historical_scopes(db, CTX, policy, DAY), {source[1]: PRODUCT})
            db.execute.side_effect = [[(6, PRODUCT.path, "invalid", spec)]]
            with self.assertRaisesRegex(InvalidEvidence, "contract_mismatch"):
                schedule._historical_scopes(db, CTX, policy, DAY)
        sql = db.execute.call_args_list[1].args[0]
        self.assertIn("source_kind='response'", sql)
        self.assertIn("verified_at<=statement_timestamp()", sql)

    def test_exactly_one_close_and_all_rechecks_on_short_day(self):
        day = date(2026, 3, 8)
        now = bounds(day)[0] + timedelta(hours=3)
        prior = dict(PRIOR, closed_through=day - 3 * schedule.DAY)
        tasks = schedule.historical(CTX, now, prior, POLICY, JOBS, {})
        self.assertEqual(len(tasks), len({t.task_key for t in tasks}))
        self.assertFalse([t for t in tasks if t.endpoint == SETTINGS.path])
        close = [t for t in tasks if t.phase == "close" and t.endpoint == PERFORMANCE]
        self.assertEqual(sorted(t.report_date for t in close), [day - 2 * schedule.DAY, day - schedule.DAY])
        ads = [t for t in tasks if t.endpoint == PRODUCT.path]
        self.assertEqual(sum(t.phase == "rolling14" for t in ads), 13)
        self.assertEqual(sum(t.phase == "rolling60" for t in ads), 46)
        self.assertTrue(all(t.slot.astimezone(PT).date() == day for t in ads))
        self.assertEqual(tasks, schedule.historical(CTX, now, prior, POLICY, JOBS, {}))

    def test_restart_catches_up_using_original_keys(self):
        previous = {schedule._scope(PRODUCT): DAY - 4 * schedule.DAY}
        tasks = schedule.historical(CTX, NOW, PRIOR, POLICY, JOBS, previous)
        rows = [t for t in tasks if t.endpoint == PRODUCT.path and t.phase == "close"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(t.slot == bounds(t.report_date)[1] for t in rows))
        self.assertFalse([t for t in tasks if t.endpoint == PERFORMANCE and t.phase == "close"])

    def test_fold_hours_stay_separate_but_daily_snapshot_merges(self):
        before = datetime(2026, 11, 1, 8, 15, tzinfo=timezone.utc)
        after = before + timedelta(hours=1)
        self.assertEqual(before.astimezone(PT).hour, after.astimezone(PT).hour)
        first = {t.endpoint: t.task_key for t in schedule.ad_live(CTX, before, POLICY, JOBS)}
        second = {t.endpoint: t.task_key for t in schedule.ad_live(CTX, after, POLICY, JOBS)}
        self.assertEqual(first[SETTINGS.path], second[SETTINGS.path])
        self.assertNotEqual(first[PRODUCT.path], second[PRODUCT.path])

    def test_manual_and_automatic_refresh_share_30_second_identity(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (NOW - timedelta(seconds=900),)
        with patch.object(schedule.Policy, "guard"), patch.object(schedule, "_release", return_value=PRIOR), \
                patch.object(schedule, "_now", return_value=NOW), patch.object(queue, "enqueue") as put, \
                patch.object(schedule, "run_once", return_value={"status": "checked"}):
            schedule.product_once(db, CTX, replace(POLICY, interval=600), {})
            current, = queue.plan("demo", PERFORMANCE, CTX["scope_id"], NOW, history_days=0)
            self.assertEqual(put.call_args.args[1].task_key, current.task_key)

    def test_oldest_close_precedes_any_other_release(self):
        old = dict(PRIOR, closed_through=DAY - 5 * schedule.DAY)
        with patch.object(schedule.Policy, "guard"), patch.object(schedule, "_release", return_value=old), \
                patch.object(schedule, "_now", return_value=NOW), patch.object(queue, "enqueue") as put, \
                patch.object(schedule, "run_once") as run:
            schedule.product_once(None, CTX, POLICY, {})
        self.assertEqual(put.call_args.args[1].report_date, DAY - 4 * schedule.DAY)
        self.assertEqual(run.call_args.kwargs["task"], put.return_value)

    def test_hourly_late_receipt_does_not_push_the_next_hour_or_drop_the_fold(self):
        first = bounds(DAY)[0] + timedelta(hours=1)
        second = first + timedelta(hours=1)
        self.assertEqual(first.astimezone(PT).hour,second.astimezone(PT).hour)
        for latest, now, interval, expected in (
                (first, first+timedelta(minutes=59,seconds=59), 3600, False),
                (second-timedelta(seconds=5), second, 3600, True),
                (second-timedelta(seconds=5), second, 600, False),
                (second-timedelta(seconds=5), second+timedelta(minutes=10), 600, True)):
            with self.subTest(interval=interval,now=now), patch.object(schedule.Policy,"guard"), \
                    patch.object(schedule,"_release",return_value=PRIOR), patch.object(schedule,"_now",return_value=now), \
                    patch.object(queue,"enqueue") as put, patch.object(schedule,"run_once",return_value={"status":"idle"}), \
                    patch.object(schedule,"_due",return_value=None):
                db = MagicMock()
                db.execute.return_value.fetchone.return_value = (latest,)
                schedule.product_once(db, CTX, replace(POLICY, interval=interval), {})
                self.assertEqual(put.called, expected)
                if expected:
                    manual, = queue.plan("demo", PERFORMANCE, CTX["scope_id"], now, history_days=0)
                    self.assertEqual(put.call_args.args[1].task_key, manual.task_key)

    def test_revision_uses_existing_worker_and_defers_at_midnight(self):
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(NOW,)
        with patch.object(schedule.Policy,"guard"), patch.object(schedule,"_release",return_value=PRIOR), \
             patch.object(schedule,"_now",return_value=NOW), patch.object(schedule,"_due") as due, \
             patch.object(schedule.v6_day_revision,"enqueue_if_due") as submit, \
             patch.object(schedule,"run_once",return_value={"status":"idle"}) as work:
            submit.return_value={"task":"test-revision"}
            schedule.product_once(db,CTX,POLICY,{"connector":"relay"})
            submit.assert_called_once_with(db,CTX)
            work.assert_called_with(db,CTX,task="test-revision",connector="relay")
            submit.side_effect=InvalidEvidence("business_day_changed")
            self.assertEqual(schedule.product_once(db,CTX,POLICY,{}),{"status":"idle"})
            due.assert_not_called()
            submit.side_effect=InvalidEvidence("queue_readback_failed")
            with self.assertRaisesRegex(InvalidEvidence,"queue_readback_failed"):
                schedule.product_once(db,CTX,POLICY,{})
            submit.reset_mock()
            work.return_value={"status":"checked"}
            schedule.product_once(db,CTX,POLICY,{})
            submit.assert_not_called()

    def test_filesystem_and_database_guards(self):
        db = MagicMock()
        with patch.object(schedule.shutil, "disk_usage") as free:
            free.return_value.free = 1
            with self.assertRaisesRegex(schedule.StorageGuard, "filesystem"):
                POLICY.guard(db)
            db.execute.assert_not_called()
            free.return_value.free = 5000 * schedule.MIB
            db.execute.return_value.fetchone.return_value = (500 * schedule.MIB,)
            with self.assertRaisesRegex(schedule.StorageGuard, "database"):
                replace(POLICY, max_db_mib=500).guard(db)


class AdvertisingAuthorization(unittest.TestCase):
    def test_explicit_store_and_profile_registration_in_both_stages(self):
        for stage in ("preview", "verified"):
            ctx = {**CTX, "stage": stage}
            db = MagicMock()
            db.execute.return_value.fetchone.return_value = (False,)
            with self.subTest(stage=stage), patch.object(schedule, "_historical_scopes", return_value=JOBS) as history:
                with self.assertRaises(schedule.AdAuthorizationDenied):
                    schedule.approved(db, ctx, POLICY, DAY)
                history.assert_not_called()
                sql, args = db.execute.call_args.args
                self.assertEqual(args, (CTX["store_id"], CTX["sid"], POLICY.profile))
                for clause in ("status=1", "advertising_authorized IS TRUE", "ANY(profile_ids)",
                               "marketplace='US'", "country_code='US'", "currency_code='USD'",
                               "timezone='America/Los_Angeles'"):
                    self.assertIn(clause, sql)
                db.execute.return_value.fetchone.return_value = (True,)
                self.assertEqual(schedule.approved(db, ctx, POLICY, DAY), JOBS)
                history.assert_called_once()

    def test_audit_reveals_history_but_no_ad_tasks(self):
        with patch.object(schedule, "_release", return_value=PRIOR), \
                patch.object(schedule, "ad_authorized", return_value=False), \
                patch.object(schedule, "_historical_scopes", return_value=JOBS) as history:
            templates, past, live, report = schedule.schedule(MagicMock(), CTX, POLICY, NOW, audit=True)
            self.assertEqual(report["historical_ad_scopes"], len(JOBS))
            self.assertEqual(report["ad_authorization"], "blocked")
            self.assertEqual(report["skipped_ids"], sorted(POLICY.ads))
            self.assertFalse(templates or live or report["ad_scopes"])
            self.assertTrue(past and all(t.endpoint == PERFORMANCE for t in past))
            schedule.schedule(MagicMock(), CTX, POLICY, NOW)
            history.assert_called_once()

    def test_product_work_still_runs_while_advertising_is_blocked(self):
        db, ad_db = MagicMock(), MagicMock()
        with patch.object(schedule, "_lock"), patch.object(schedule, "binding", return_value=CTX), \
                patch.object(schedule.Policy, "guard"), patch.object(schedule, "_now", return_value=NOW), \
                patch.object(schedule, "_release", return_value=PRIOR), patch.object(schedule, "_emit"), \
                patch.object(schedule, "ad_authorized", return_value=False), patch.object(queue, "retire"), \
                patch.object(queue, "enqueue_many") as enqueue, patch.object(schedule.Ads, "once") as collect, \
                patch.object(schedule, "product_once", return_value={"status": "checked"}) as product:
            self.assertEqual(schedule._drive(db, CTX, POLICY, {}, ad_db, once=True), 2)
            product.assert_called_once()
            collect.assert_not_called()
            self.assertTrue(all(task.endpoint == PERFORMANCE for task in enqueue.call_args.args[1]))

    def test_denial_before_claim_and_revocation_after_claim(self):
        for allowed in (False, True):
            db = MagicMock()
            active = lease()
            lane = schedule.Ads(db, CTX, POLICY, {"grant": schedule.SharedGrant()}, MagicMock())
            with patch.object(schedule, "ad_authorized", side_effect=[allowed, False]), \
                    patch.object(schedule.Policy, "guard"), patch.object(schedule, "api_session") as session, \
                    patch.object(schedule, "_due", return_value=(active.task_key, active.scope_id)), \
                    patch.object(queue, "claim", return_value=active) as claim, patch.object(queue, "assert_owner"), \
                    patch.object(queue, "_update") as update, patch.object(queue, "fail") as pause:
                result = lane.once(JOBS)
                self.assertEqual(result["reason"], "ad_profile_not_authorized")
                self.assertEqual(claim.call_count, int(allowed))
                self.assertEqual(update.call_count, int(allowed))
                if allowed:
                    self.assertIn("last_error='permission'", update.call_args.args[2])
                session.assert_not_called()
                pause.assert_not_called()

    def test_token_lock_checks_authorization_for_new_and_cached_token(self):
        api, grant = MagicMock(), schedule.SharedGrant()
        rejected = MagicMock(side_effect=schedule.AdAuthorizationDenied("denied"))
        with self.assertRaises(schedule.AdAuthorizationDenied), grant(api, authorize=rejected):
            self.fail("unexpected token exchange")
        api.authenticate.assert_not_called()
        with grant(api):
            pass
        with self.assertRaises(schedule.AdAuthorizationDenied), grant(api, authorize=rejected):
            self.fail("cached token used after withdrawal")
        api.authenticate.assert_called_once_with()

    def test_revoked_between_reservation_and_send(self):
        stop = MagicMock()
        stop.is_set.return_value = False
        lane = schedule.Ads(MagicMock(), CTX, POLICY, {"grant": schedule.SharedGrant()}, stop)
        lane.lease = lease()
        with patch.object(schedule, "ad_authorized", side_effect=[True, False]), \
                patch.object(schedule.Policy, "guard"), patch.object(queue, "renew"), \
                patch.object(queue, "reserve", return_value=0), self.assertRaises(schedule.AdAuthorizationDenied):
            lane.permit()

    def test_withdrawn_response_does_not_enter_staging(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (False,)
        meta = dict(page=1, sid=CTX["sid"], profile_id=POLICY.profile)
        with patch.object(queue, "assert_owner"), self.assertRaises(schedule.AdAuthorizationDenied):
            schedule._stage(db, lease(), meta, b"fixture")
        self.assertFalse(any("INSERT" in c.args[0] for c in db.execute.call_args_list))

    def test_final_recheck_aborts_receipt_transaction(self):
        db, active = MagicMock(), lease()
        with patch.object(queue, "renew"), patch.object(queue, "assert_owner"), \
                patch.object(schedule, "ad_authorized", side_effect=[True, False]), \
                patch.object(schedule, "ingest", return_value=dict(batch="fixture", scope=active.scope_id,
                                                                   state="empty", rows=0)), \
                patch.object(schedule, "_cleanup"), patch.object(queue, "finish", return_value="captured"), \
                self.assertRaises(schedule.AdAuthorizationDenied):
            schedule._complete(db, CTX, active, PRODUCT, [])
        self.assertIs(db.transaction.return_value.__exit__.call_args.args[0], schedule.AdAuthorizationDenied)

    def test_recovery_respects_ad_authorization_and_keeps_product_independent(self):
        db, active = MagicMock(), lease()
        product = queue.Task(CTX["store_id"], PERFORMANCE, CTX["scope_id"], DAY, "intraday", NOW)
        with patch.object(schedule, "_lock"), patch.object(schedule, "_now", return_value=NOW), \
                patch.object(schedule, "ad_authorized", return_value=False) as check, \
                patch.object(queue, "resume", return_value=1) as resume:
            db.execute.return_value.fetchone.return_value = (
                active.endpoint, active.scope_id, DAY, "intraday", NOW, "retry", "permission")
            with self.assertRaises(schedule.AdAuthorizationDenied):
                schedule.recover(db, CTX, POLICY, active.task_key, resume_auth=True)
            resume.assert_not_called()
            db.execute.return_value.fetchone.side_effect = [
                (PERFORMANCE, product.scope_id, DAY, "intraday", NOW, "retry", "auth"), (product.task_key,)]
            result = schedule.recover(db, CTX, POLICY, product.task_key, resume_auth=True)
            self.assertEqual(result["status"], "endpoint_resumed")
            resume.assert_called_once_with(db, CTX["store_id"], PERFORMANCE)
            check.assert_called_once()


class SharedAuthorization(unittest.TestCase):
    def test_overlapping_product_and_ad_requests_borrow_the_same_token(self):
        grant = schedule.SharedGrant()
        product = MagicMock()
        ads = MagicMock()
        with patch.object(schedule.time, "monotonic", return_value=100.0) as clock:
            with grant(product) as first:
                with grant(ads) as second:
                    self.assertIs(first, second)
                clock.return_value = 2200.0
                with grant(ads) as overlapping:
                    self.assertIs(overlapping, first)
                ads.authenticate.assert_not_called()
            with grant(ads):
                pass
        product.authenticate.assert_called_once_with()
        ads.authenticate.assert_called_once_with()

    def test_rejected_exchange_cannot_cause_immediate_second_exchange(self):
        first = MagicMock()
        first.authenticate.side_effect = schedule.RateLimitError("throttle")
        second = MagicMock()
        grant = schedule.SharedGrant()
        with patch.object(schedule.time, "monotonic", return_value=50.0) as clock:
            for api in (first, second):
                with self.assertRaises(schedule.RateLimitError), grant(api):
                    self.fail("unreachable")
            second.authenticate.assert_not_called()
            clock.return_value += 121
            with grant(second):
                pass
        second.authenticate.assert_called_once_with()

    def test_product_expiry_and_http_rejection_invalidate_the_shared_grant(self):
        from types import SimpleNamespace
        from lingxing_openapi_probe import OpenApi
        for status, body in ((401,b""),(200,b'{"code":2001005}')):
            probe = OpenApi(None,"fixture","fixture")
            api = MagicMock()
            grant = schedule.SharedGrant()
            with patch.object(schedule.time,"monotonic",return_value=30) as clock:
                with self.assertRaises(schedule.RateLimitError),grant(api):
                    probe.request(lambda: SimpleNamespace(status_code=status,content=body,is_success=status==200),
                                  success_code=0,declined="denied")
                with self.assertRaises(schedule.RateLimitError), grant(api):
                    self.fail("reused a rejected grant")
                clock.return_value = 151
                with grant(api):
                    pass
            self.assertEqual(api.authenticate.call_count,2)

    def test_provider_duplicate_authorization_triggers_cooldown(self):
        api = MagicMock()
        grant = schedule.SharedGrant()
        failure = schedule.collect.CaptureError("provider_2001005")
        with self.assertRaises(schedule.collect.CaptureError), grant(api):
            raise failure
        with self.assertRaises(schedule.RateLimitError), grant(api):
            self.fail("unreachable")
        self.assertEqual(schedule._failure(failure, "capture"), "rate_limit")
        api.authenticate.assert_called_once_with()


class Recovery(unittest.TestCase):
    def test_roundtrip_replays_complete_cursor_chain_only(self):
        active = lease()
        committed = []
        def stage(db, task, meta, raw):
            zipped = gzip.compress(raw)
            committed.append((meta["page"], dict(meta), zipped, hashlib.sha256(zipped).digest(), digest(raw)))
        with patch.object(schedule.Policy, "guard"), patch.object(schedule, "_stage", side_effect=stage), \
                patch.object(schedule.collect, "_fetch", side_effect=[receipt(1, 2, next_token="cursor"),
                                                                      receipt(2, 2)]) as fetch:
            fresh = schedule._receive(None, active, PRODUCT, POLICY)
            db = MagicMock()
            db.execute.return_value = committed
            restored = schedule._receive(db, replace(active, page=2, offset=2, total=2), PRODUCT, POLICY)
            self.assertEqual([p.body for p in fresh], [p.body for p in restored])
            self.assertTrue(all(p.meta["capture_state"] == "complete" for p in restored))
            self.assertEqual(fetch.call_count, 2)
            self.assertNotIn("next_token", committed[1][1]["request"])
            self.assertIn("cursor_sha256", committed[1][1]["request"])
            committed[1][1]["request"]["cursor_sha256"] = "changed"
            with self.assertRaises(queue.PageDrift):
                schedule._receive(db, replace(active, page=2, offset=2, total=2), PRODUCT, POLICY)

    def test_partial_checkpoint_never_continues_an_old_cursor(self):
        with patch.object(schedule.collect, "_fetch") as fetch, self.assertRaises(queue.PageDrift):
            schedule._receive(None, replace(lease(), page=1, offset=2, total=3), PRODUCT, POLICY)
        fetch.assert_not_called()

    def test_renew_and_reserve_on_every_attempt(self):
        stop = MagicMock()
        stop.is_set.return_value = False
        lane = schedule.Ads(None, CTX, POLICY, {"grant": schedule.SharedGrant()}, stop)
        lane.lease = lease()
        with patch.object(schedule.Policy, "guard"), patch.object(queue, "renew") as renew, \
                patch.object(schedule, "_authorize") as authorize, \
                patch.object(queue, "reserve", side_effect=[2, 0]) as reserve:
            lane.permit()
        self.assertEqual(authorize.call_count, 3)
        self.assertEqual(renew.call_count, 2)
        self.assertEqual(reserve.call_count, 2)
        self.assertLess(reserve.call_args.kwargs["store_limit"], 20)
        stop.wait.assert_called_once_with(2)

    def test_only_sp_supported_receipts_are_projected(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True,)
        with patch.object(queue, "renew"), patch.object(queue, "assert_owner"), \
                patch.object(schedule, "_cleanup") as cleanup, patch.object(queue, "finish", return_value="captured"), \
                patch.object(schedule.v6_ad_facts, "project") as project, patch.object(schedule, "ingest") as ingest:
            project.return_value = dict(status="projected", source_rows=1, projected_rows=1)
            for job in (PRODUCT, Job(13, 41, str(DAY), "77")):
                active = lease(job)
                ingest.return_value = dict(batch="fixture", scope=active.scope_id, state="captured", rows=1)
                self.assertEqual(schedule._complete(db, CTX, active, job, [object()])["status"], "captured")
            project.assert_called_once_with(db, "fixture")
            self.assertEqual(cleanup.call_count, 2)

    def test_projection_conflict_blocks_finish_and_keeps_inflight(self):
        db, active = MagicMock(), lease()
        db.execute.return_value.fetchone.return_value = (True,)
        with patch.object(queue, "renew"), patch.object(queue, "assert_owner"), \
                patch.object(schedule, "ingest", return_value=dict(batch="f", scope=active.scope_id,
                                                                   state="captured", rows=1)), \
                patch.object(schedule.v6_ad_facts, "project", return_value={"status": "conflict"}), \
                patch.object(schedule, "_cleanup") as cleanup, patch.object(queue, "finish") as finish, \
                patch.object(queue, "fail", return_value="failed"):
            self.assertEqual(schedule._complete(db, CTX, active, PRODUCT, [object()])["status"], "failed")
        cleanup.assert_not_called()
        finish.assert_not_called()

    def test_cleanup_fenced_by_run_and_raw_digest(self):
        db, active = MagicMock(), lease()
        db.execute.return_value.rowcount = 1
        with self.assertRaisesRegex(InvalidEvidence, "inflight_digest_mismatch"):
            schedule._cleanup(db, active, "f", 2)
        sql, args = db.execute.call_args.args
        self.assertIn("o.body_sha256=p.page_sha256", sql)
        self.assertEqual(args, (active.store_id, active.task_key, active.run_id, "f"))

    def test_recovery_denies_superseded_task_and_other_scope(self):
        db, active = MagicMock(), lease()
        db.execute.return_value.fetchone.side_effect = [
            (active.endpoint, active.scope_id, DAY, "intraday", NOW, "failed", "validation"), ("other",)]
        with patch.object(schedule, "_lock"), patch.object(schedule, "_now", return_value=NOW), \
                patch.object(schedule, "approved", return_value=JOBS), self.assertRaises(InvalidEvidence):
            schedule.recover(db, CTX, POLICY, active.task_key)
        self.assertTrue(all("UPDATE v6.sys_capture_checkpoint" not in c.args[0] for c in db.execute.call_args_list))
