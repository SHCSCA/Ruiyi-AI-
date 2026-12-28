"""Offline checks for revision-bound period controls. No PostgreSQL or transport."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, timedelta
import unittest
from unittest.mock import MagicMock, patch

import v6_periods as controls
import v6_queue as queue
import v6_schedule as scheduler
from v6_metrics import InvalidEvidence, PERFORMANCE, bounds
from v6_store import digest


TODAY = date(2026, 11, 1)
DAY = timedelta(days=1)
LAST = TODAY - DAY
START = bounds(TODAY)[0]
NOW = START + timedelta(hours=10)
CTX = dict(store_id="fixture", sid=7, scope_id=digest("scope"), stage="preview")


def release(number=1, *, change=None, stage="preview"):
    batches = {TODAY-i*DAY: digest(str(i)) for i in range(41)}
    if change is not None:
        batches[TODAY-change*DAY] = digest(f"revision-{number}")
    return dict(first=TODAY-40*DAY, closed_through=LAST, last=TODAY, batches=batches,
                stage=stage, release_id=number, published=NOW-timedelta(seconds=5), intraday=True)


def owned(task):
    return queue.Lease(**vars(task), lease_id="owner", lease_until=NOW+DAY,
                       attempt=1, run_id="run", page=0, offset=0, total=None)


class PeriodKeys(unittest.TestCase):
    def test_only_changed_window_is_rescheduled(self):
        jobs = controls.planned(CTX,release(),NOW)
        self.assertEqual([t.phase for t in jobs], ["manual","period7_preview","period30_preview"])
        self.assertEqual(jobs[0],controls.task(CTX,LAST,1))
        for age, changed in ((None,()),(0,()),(1,(7,30)),(7,(7,30)),(8,(30,)),(30,(30,)),(31,())):
            with self.subTest(age=age):
                after = release(2,change=age)
                after["batches"] = dict(reversed(list(after["batches"].items())))
                new = controls.planned(CTX,after,NOW)
                self.assertEqual(tuple(n for n,a,b in zip(controls.SLOTS,jobs,new)
                                       if a.task_key != b.task_key), changed)
                for a,b in zip(jobs,new):
                    self.assertEqual(a.slot,b.slot)
                    self.assertEqual(a.task_key == b.task_key,a.scope_id == b.scope_id)
                    self.assertRegex(b.task_key, "^[a-f0-9]{64}$")
                    self.assertRegex(b.scope_id, "^[a-f0-9]{64}$")
                    self.assertNotEqual(b.scope_id,CTX["scope_id"])
        verified = controls.planned(dict(CTX,stage="verified"),release(stage="verified"),NOW)
        self.assertTrue(all(a.task_key != b.task_key for a,b in zip(jobs,verified)))
        self.assertIsNone(controls.control_length(CTX,verified[1]))
        self.assertIsNone(controls.control_length(CTX,replace(jobs[2],slot=NOW)))
        for kwargs in (dict(endpoint="/other"),dict(report_date=LAST-DAY)):
            with self.assertRaisesRegex(ValueError,"invalid_product_control"):
                replace(jobs[1],**kwargs)

    def test_missing_duplicate_or_invalid_batch_cannot_be_scheduled(self):
        for value in (None, "", "bad", release()["batches"][LAST]):
            broken = release()
            broken["batches"][LAST-DAY] = value
            with self.assertRaisesRegex(InvalidEvidence,"invalid_control_manifest"):
                controls.planned(CTX,broken,NOW)
        with self.assertRaises(InvalidEvidence):
            controls.planned(CTX,release(stage="verified"),NOW)

    def test_lane_isolated_by_store_endpoint_and_stage(self):
        with patch.object(queue,"claim",return_value=None) as claim:
            self.assertIsNone(controls.due(MagicMock(),CTX))
        lanes = [call.kwargs for call in claim.call_args_list]
        self.assertEqual({kw["phase"] for kw in lanes}, {"manual","period7_preview","period30_preview"})
        self.assertTrue(all(kw["endpoint"] == PERFORMANCE and kw["store_id"] == CTX["store_id"]
                            for kw in lanes))
        self.assertEqual({kw["scope_id"] for kw in lanes if kw["phase"]=="manual"},
                         {controls.domain(CTX,n) for n in (1,7,30)})

    def test_stale_or_unbound_lease_is_retired_without_connecting(self):
        for length in (7,30):
            for original in (None,release()):
                db = MagicMock()
                active = owned(controls.task(CTX,LAST,length,release=original))
                with patch.object(controls,"head",return_value=release(2,change=2)), \
                        patch.object(controls,"api_session") as api, \
                        patch.object(queue,"fail",return_value="failed") as fail:
                    result = controls.run(db,CTX,active,length,connector=None,egress=None)
                self.assertEqual((result["status"],result["reason"]),("failed","superseded"))
                fail.assert_called_once_with(db,active,"superseded",max_attempts=1)
                api.assert_not_called()
                db.execute.assert_not_called()

    def test_live_roll_forward_pins_the_head_when_the_request_starts(self):
        active = owned(controls.task(CTX,LAST,7,release=release()))
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (7,)
        latest = release(9,change=0)
        page = MagicMock(extracted=False,observed=NOW)
        batch = dict(batch=digest("period"),state="checked",scope=CTX["scope_id"],
                     first=str(LAST-6*DAY),last=str(LAST))
        with patch.object(controls,"head",return_value=latest), patch.object(queue,"renew"), \
                patch.object(controls,"api_session",return_value=nullcontext(MagicMock())), \
                patch.object(controls,"stream",return_value=[page]), \
                patch.object(controls,"ingest",return_value=batch), \
                patch.object(controls,"compare_period",return_value={"outcome":"matched"}) as compare, \
                patch.object(controls,"_finish",return_value="checked") as finish:
            result = controls.run(db,CTX,active,7,connector=None,egress=None)
        self.assertEqual(result["release"],9)
        compare.assert_called_once_with(db,CTX["store_id"],batch["batch"],stage="preview",release_id=9)
        self.assertEqual(finish.call_args.args[4],latest)
        with self.assertRaisesRegex(InvalidEvidence,"invalid_control_lease"):
            controls._finish(db,CTX,active,7,release(10,change=4),batch["batch"],{})


class PeriodScheduler(unittest.TestCase):
    def test_only_due_and_changed_controls_are_enqueued(self):
        class EndOfFixture(Exception):
            pass

        times = [START+timedelta(minutes=36),START+timedelta(minutes=40),NOW,NOW,NOW,NOW]
        heads = [release(),release(2,change=4),release(3,change=4),release(4,change=0),
                 release(5,change=8),release(6,change=8)]
        # Apply revisions cumulatively. Pass 4 is live-only and pass 6 is a restart-equivalent head.
        for i in (3,4,5):
            heads[i]["batches"][TODAY-4*DAY] = heads[2]["batches"][TODAY-4*DAY]
        heads[5]["batches"] = heads[4]["batches"].copy()
        event = MagicMock()
        event.wait.side_effect = [None]*(len(heads)-1) + [EndOfFixture]
        db = MagicMock()
        with patch.object(scheduler,"_lock"), patch.object(scheduler.Policy,"guard"), \
                patch.object(scheduler,"Event",return_value=event), patch.object(scheduler,"_emit"), \
                patch.object(scheduler,"_now",side_effect=[t for t in times for _ in range(2)]), \
                patch.object(scheduler,"_release",side_effect=heads), \
                patch.object(scheduler,"schedule",return_value=({},[],[],{"ad_authorization":"not_requested"})), \
                patch.object(scheduler,"product_once",return_value={"status":"idle"}), \
                patch.object(controls,"due",return_value=None), patch.object(queue,"retire"), \
                patch.object(queue,"enqueue_many") as enqueue, self.assertRaises(EndOfFixture):
            scheduler._drive(db,CTX,scheduler.Policy(),{},None)
        self.assertEqual([[t.phase for t in c.args[1]] for c in enqueue.call_args_list],
                         [["manual"],["period7_preview"],["period7_preview","period30_preview"],
                          ["period30_preview"]])

    def test_recover_refuses_an_obsolete_manifest_and_old_manual_lane(self):
        current = release(2,change=5)
        for prior in (None,release(),current):
            t = controls.task(CTX,LAST,7,release=prior)
            db = MagicMock()
            db.execute.return_value.fetchone.side_effect = [
                (t.endpoint,t.scope_id,LAST,t.phase,t.slot,"failed","network"),(t.task_key,)]
            db.execute.return_value.rowcount = 1
            with patch.object(scheduler,"_lock"), patch.object(scheduler,"_now",return_value=NOW), \
                    patch.object(scheduler,"_release",return_value=current):
                if prior is current:
                    outcome = scheduler.recover(db,CTX,scheduler.Policy(),t.task_key)
                    self.assertEqual(outcome["status"],"requeued")
                else:
                    with self.assertRaisesRegex(InvalidEvidence,"obsolete_recovery_task"):
                        scheduler.recover(db,CTX,scheduler.Policy(),t.task_key)
                    self.assertEqual(db.execute.call_count,2)

    def test_auth_recovery_only_clears_gate_and_never_requeues_legacy_controls(self):
        t = controls.task(CTX,LAST,30)
        db = MagicMock()
        db.execute.return_value.fetchone.side_effect = [
            (t.endpoint,t.scope_id,LAST,t.phase,t.slot,"retry","auth"),(t.task_key,)]
        with patch.object(scheduler,"_lock"), patch.object(scheduler,"_now",return_value=NOW), \
                patch.object(queue,"resume",return_value=1) as resume:
            outcome = scheduler.recover(db,CTX,scheduler.Policy(),t.task_key,resume_auth=True)
        self.assertEqual(outcome["status"],"endpoint_resumed")
        resume.assert_called_once_with(db,CTX["store_id"],PERFORMANCE)
        self.assertEqual(db.execute.call_count,2)
