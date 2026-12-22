"""Synthetic historical advertising jobs. No real authorization, transport, files or PG."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import date, timedelta
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import v6_ad_backfill as bf
from lx_collect_routes import Job
from v6_metrics import InvalidEvidence, bounds
from v6_store import canonical

DAY = date(2026, 11, 1)
START, CLOSE = bounds(DAY)
NOW = CLOSE + timedelta(minutes=15)
CTX = dict(store_id="synthetic-store", sid=32, stage="preview")
PROFILE = "123456789"
POLICY = bf.live.Policy(PROFILE, (6,), max_db_mib=5120, storage_path="/fixture")
REQ = bf.Request(DAY, DAY, POLICY)
JOB = Job(6, CTX["sid"], str(DAY), PROFILE)
SCOPE = bf.live._scope(JOB)
KEY = bf.task(CTX, JOB)
ITEM = bf.Item(JOB, KEY, "missing")


def lease(**changes):
    fields = dict(vars(KEY), task_key=KEY.task_key, page=0, offset=0, total=None)
    fields.update(changes)
    return SimpleNamespace(**fields)


def payload(profile=PROFILE, day=DAY):
    row = dict(profile_id=profile, campaign_id="1", ad_group_id="2", ad_id="3", report_date=str(day))
    return canonical(dict(code=0, data=[row], total=1)).encode()


class HistoricalPlan(unittest.TestCase):
    def test_no_settings_bulk_dsp_or_future_report(self):
        for i in (47, 48, 51, 53, 64, 39, 66):
            with self.subTest(i=i), self.assertRaises(InvalidEvidence):
                replace(REQ, policy=replace(POLICY, ads=(i,)))
        with self.assertRaisesRegex(InvalidEvidence, "history_requires_closed_day"):
            REQ.dates(CLOSE - timedelta(seconds=1))
        self.assertEqual(REQ.dates(CLOSE), [DAY])
        with self.assertRaisesRegex(InvalidEvidence, "invalid_backfill_dates"):
            replace(REQ, first=DAY - timedelta(days=60))

    def test_isolated_identity_distinguishes_stage_variant_and_hourly_group(self):
        self.assertEqual(KEY.slot, CLOSE)
        self.assertEqual((CLOSE - START).total_seconds(), 25 * 3600)
        self.assertEqual(KEY.phase, "manual")
        self.assertNotEqual(KEY.scope_id, SCOPE)
        self.assertNotEqual(KEY.task_key, bf.task({**CTX, "stage": "verified"}, JOB).task_key)
        jobs = [Job(10, CTX["sid"], str(DAY), PROFILE, target_type=k) for k in ("keyword", "target")]
        self.assertNotEqual(bf.task(CTX, jobs[0]).task_key, bf.task(CTX, jobs[1]).task_key)
        hours = [Job(29, CTX["sid"], str(DAY), PROFILE, campaign_ids=(i,)) for i in (4, 5)]
        self.assertNotEqual(bf.task(CTX, hours[0]).scope_id, bf.task(CTX, hours[1]).scope_id)
        self.assertEqual(hours[0].filters["agg_dimension"], "all_ad_target_placement")
        with self.assertRaisesRegex(InvalidEvidence, "hourly_lookback_limit"):
            replace(REQ, policy=replace(POLICY, ads=(29,))).dates(NOW + timedelta(days=61))

    def test_regulated_profile_is_checked_before_contract_or_receipts(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (False,)
        with patch.object(bf.v6_context, "binding", return_value=CTX), patch.object(bf.live, "approved") as modes:
            with self.assertRaisesRegex(InvalidEvidence, "ad_profile_not_authorized"):
                bf.plan(db, REQ)
            modes.assert_not_called()
        self.assertIn("READ ONLY", db.execute.call_args_list[0].args[0])
        self.assertIn("advertising_authorized IS TRUE", db.execute.call_args_list[-1].args[0])

    def test_plan_never_takes_scheduler_lock_or_connects_to_provider(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True,)
        with patch.object(bf.v6_context, "binding", return_value=CTX), patch.object(bf.live, "_now", return_value=NOW), \
                patch.object(bf.live, "approved", return_value={SCOPE: JOB}), \
                patch.object(bf, "_items", return_value=[ITEM]), patch.object(bf.live.Policy, "guard"), \
                patch.object(bf.live, "_lock") as lock, patch.object(bf.live, "_connection") as wire, \
                patch.object(bf.queue, "enqueue") as enqueue:
            report, rc = bf._execute(db, REQ, SimpleNamespace(action="plan"))
        self.assertEqual((report["eligible"], rc), (1, 0))
        self.assertTrue(report["read_only"])
        self.assertNotIn(PROFILE, canonical(report))
        self.assertNotIn(CTX["store_id"], canonical(report))
        lock.assert_not_called()
        wire.assert_not_called()
        enqueue.assert_not_called()

    def test_review_digest_covers_limits_scope_and_per_day_status(self):
        def stamp(request=REQ, ctx=CTX, item=ITEM):
            return bf._report(ctx, request, {SCOPE: JOB}, [item])["plan_sha256"]
        original = stamp()
        self.assertNotEqual(original, stamp(replace(REQ, max_requests=10)))
        self.assertNotEqual(original, stamp(ctx={**CTX, "stage": "verified"}))
        self.assertNotEqual(original, stamp(item=replace(ITEM, state="captured")))
        self.assertEqual(original, stamp())

    def test_partial_target_authorization_never_invents_other_variant(self):
        job = Job(10, CTX["sid"], str(DAY), PROFILE, target_type="keyword")
        req = replace(REQ, policy=replace(POLICY, ads=(10, 13)))
        report = bf._report(CTX, req, {bf.live._scope(job): job}, [])
        self.assertEqual(report["unapproved_variants"], {"10": ["target"]})
        self.assertEqual(report["unavailable_ids"], [13])
        self.assertTrue(report["endpoints"]["10"]["show_detail"])
        self.assertFalse(report["endpoints"]["13"]["show_detail"])

    def test_coverage_respects_empty_incomplete_and_intraday(self):
        self.assertEqual(bf._state(DAY, "captured", "response", START, NOW), "intraday_only")
        self.assertEqual(bf._state(DAY, "empty", "response", CLOSE, NOW), "empty")
        self.assertEqual(bf._state(DAY, "captured", "extracted", CLOSE, NOW), "extracted_only")
        self.assertEqual(bf._state(DAY, "unprojected", "response", CLOSE, NOW), "unprojected")
        self.assertEqual(bf._status("missing", ("captured", False, False)), "conflict")
        self.assertEqual(bf._status("missing", ("retry", True, True)), "paused")
        self.assertEqual(bf._status("missing", ("running", False, False)), "waiting")
        self.assertEqual(bf._status("missing", ("retry", True, False)), "resume")
        self.assertNotIn("empty", bf.DUE)
        self.assertNotIn("unprojected", bf.DUE)

    def test_autoscheduler_pending_work_not_duplicated(self):
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [(SCOPE, DAY)]
        with patch.object(bf, "_coverage", return_value={}):
            items = bf._items(db, CTX, REQ, {SCOPE: JOB}, NOW)
        self.assertEqual(items, [replace(ITEM, state="scheduled")])

    def test_lock_precedes_preflight_and_stale_digest_forbids_any_transport(self):
        args = SimpleNamespace(action="run", plan_sha256="a" * 64)
        with patch.object(bf.v6_context, "binding", return_value=CTX), \
                patch.object(bf.live, "_lock", side_effect=InvalidEvidence("another_scheduler_active")), \
                patch.object(bf, "plan") as plan, patch.object(bf.live, "_connection") as wire:
            with self.assertRaisesRegex(InvalidEvidence, "another_scheduler_active"):
                bf._execute(MagicMock(), REQ, args)
            plan.assert_not_called()
            wire.assert_not_called()
        report = bf._report(CTX, REQ, {SCOPE: JOB}, [ITEM])
        with patch.object(bf.v6_context, "binding", return_value=CTX), patch.object(bf.live, "_lock"), \
                patch.object(bf, "plan", return_value=(CTX, [ITEM], report)), \
                patch.object(bf.live, "_connection") as wire, self.assertRaisesRegex(InvalidEvidence, "replan_required"):
            bf._execute(MagicMock(), REQ, args)
        wire.assert_not_called()

    def test_parser_never_prints_unknown_private_arguments(self):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output), patch.object(bf, "connect") as db:
            self.assertEqual(bf.main(["plan", "--unexpected", "private_input_here"]), 1)
        self.assertNotIn("private_input_here", output.getvalue())
        db.assert_not_called()


class HistoricalCapture(unittest.TestCase):
    def test_raw_receipt_replay_and_profile_rejection(self):
        raw, db = payload(), MagicMock()
        with patch.object(bf.live.Policy, "guard"), patch.object(bf.live, "_stage") as stage, \
                patch.object(bf.collect, "_fetch", return_value=(raw, NOW.isoformat())) as fetch:
            page, = bf._receive(db, CTX, lease(), JOB, POLICY, MagicMock(), "test-only")
            self.assertEqual(page.meta["report_date"], str(DAY))
            self.assertEqual(page.observed, NOW)
            stage.assert_called_once()
            staged = dict(page.meta)
            staged.pop("capture_state")
            with patch.object(bf.live, "_restore", return_value=iter([(staged, raw)])):
                restored, = bf._receive(db, CTX, lease(page=1, offset=1, total=1), JOB, POLICY)
            self.assertEqual(restored.meta, page.meta)
            fetch.assert_called_once()
            fetch.return_value = (payload("999"), NOW.isoformat())
            with self.assertRaisesRegex(bf.collect.CaptureError, "profile_mismatch"):
                bf._receive(db, CTX, lease(), JOB, POLICY)
            stage.assert_called_once()

    def test_incomplete_checkpoint_is_never_followed(self):
        with patch.object(bf.collect, "_fetch") as fetch, self.assertRaises(bf.queue.PageDrift):
            bf._receive(MagicMock(), CTX, lease(page=1, offset=1, total=2), JOB, POLICY)
        fetch.assert_not_called()

    def test_real_post_limit_applies_also_to_retry_callbacks(self):
        budget = bf.Budget(replace(REQ, max_requests=1))
        lane = bf.Lane(MagicMock(), CTX, POLICY, {"grant": MagicMock()}, budget)
        lane.lease = lease()
        with patch.object(bf.live, "_authorize"), patch.object(bf.live.Policy, "guard"), \
                patch.object(bf.queue, "renew"), patch.object(bf.queue, "reserve", return_value=0) as permit:
            lane.permit()
            with self.assertRaises(bf.LimitReached):
                lane.permit()
        permit.assert_called_once()
        self.assertEqual(budget.used, 1)

    def test_auth_resume_must_refer_to_paused_manual_task_with_matching_reason(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = ("retry", "network")
        paused = replace(ITEM, state="paused")
        with patch.object(bf.v6_context, "binding", return_value=CTX), patch.object(bf.live, "_authorize"), \
                patch.object(bf.queue, "resume", return_value=1) as resume:
            with self.assertRaisesRegex(InvalidEvidence, "endpoint_not_paused"):
                bf._recover(db, paused, True)
            resume.assert_not_called()
            db.execute.return_value.fetchone.return_value = ("retry", "auth")
            self.assertEqual(bf._recover(db, paused, True)["status"], "endpoint_resumed")
            resume.assert_called_once_with(db, CTX["store_id"], JOB.path)

    def test_registration_revoked_since_plan_prevents_recovery_and_claim(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (False,)
        lane = bf.Lane(db, CTX, POLICY, {"grant": MagicMock()}, bf.Budget(REQ))
        with patch.object(bf.v6_context, "binding", return_value=CTX), patch.object(bf.live.Policy, "guard"), \
                patch.object(bf.queue, "resume") as resume, patch.object(bf.queue, "claim") as claim:
            with self.assertRaises(bf.live.AdAuthorizationDenied):
                bf._recover(db, replace(ITEM, state="paused"), True)
            with self.assertRaises(bf.live.AdAuthorizationDenied):
                lane.capture(ITEM)
            resume.assert_not_called()
            claim.assert_not_called()

    def test_manual_plan_must_match_authorized_worker_before_enqueue(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True,)
        lane = bf.Lane(db, CTX, POLICY, {"grant": MagicMock()}, bf.Budget(REQ))
        with patch.object(bf.live.Policy, "guard"), patch.object(bf.queue, "enqueue") as enqueue:
            for other in (replace(JOB, profile_id="88"), Job(13, CTX["sid"], str(DAY), PROFILE)):
                with self.assertRaisesRegex(InvalidEvidence, "unapproved_task"):
                    lane.capture(bf.Item(other, bf.task(CTX, other), "missing"))
            enqueue.assert_not_called()

    def test_revoked_after_quota_wait_cannot_spend_a_business_request(self):
        budget = bf.Budget(REQ)
        lane = bf.Lane(MagicMock(), CTX, POLICY, {"grant": MagicMock()}, budget)
        lane.lease = lease()
        with patch.object(bf.live, "ad_authorized", side_effect=[True, False]), \
                patch.object(bf.live.Policy, "guard"), patch.object(bf.queue, "renew"), \
                patch.object(bf.queue, "reserve", return_value=0), self.assertRaises(bf.live.AdAuthorizationDenied):
            lane.permit()
        self.assertEqual(budget.used, 0)

    def test_expired_deadline_and_disk_guard_stop_before_claim(self):
        budget = bf.Budget(REQ)
        lane = bf.Lane(MagicMock(), CTX, POLICY, {"grant": MagicMock()}, budget)
        with patch.object(bf.queue, "claim") as claim:
            with patch.object(bf.time, "monotonic", return_value=budget.deadline), self.assertRaises(bf.LimitReached):
                lane.capture(ITEM)
            with patch.object(bf.live.Policy, "guard", side_effect=bf.live.StorageGuard("disk")), \
                    self.assertRaises(bf.live.StorageGuard):
                lane.capture(ITEM)
            claim.assert_not_called()

    def test_projection_readback_must_select_the_just_captured_batch(self):
        db = MagicMock()
        info = dict(batch="actual", state="captured", rows=1, endpoint=JOB.path, scope=SCOPE,
                    first=str(DAY), last=str(DAY))
        projection = dict(status="projected", source_rows=1, projected_rows=1)
        owned = lease(page=1, offset=1, total=1)
        pages = [SimpleNamespace(data=[{}])]
        with patch.object(bf.queue, "renew"), patch.object(bf.queue, "assert_owner", return_value=owned), \
                patch.object(bf, "_authorize"), patch.object(bf, "ingest", return_value=info), \
                patch.object(bf.live.v6_ad_facts, "project", return_value=projection), \
                patch.object(bf, "_coverage", return_value={(DAY, SCOPE): "conflict"}) as coverage, \
                patch.object(bf.queue, "fail") as fail, patch.object(bf.queue, "_update") as update, \
                patch.object(bf.live, "_cleanup") as cleanup:
            self.assertEqual(bf._complete(db, CTX, owned, JOB, pages)["status"], "failed")
            self.assertEqual(coverage.call_args.kwargs["expected"], "actual")
            fail.assert_called_once()
            cleanup.assert_not_called()
            update.assert_not_called()
