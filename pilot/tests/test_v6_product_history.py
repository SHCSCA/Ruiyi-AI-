"""Synthetic product history scheduling. No real database, API, secrets or clock."""
from datetime import date, timedelta
import unittest
from unittest.mock import MagicMock, patch

import v6_product_history as h

DAY = timedelta(days=1)
TODAY = date(2026, 12, 14)
NOW = h.bounds(TODAY)[0] + timedelta(hours=2)
PRIOR = TODAY - 60 * DAY
FIRST = date(2026, 1, 1)
SCOPE = {"test": True}
CTX = dict(stage="preview", store_id="synthetic", sid=7, scope_id=h.digest(h.canonical(SCOPE)))
RELEASE = dict(first=PRIOR, last=TODAY-DAY, closed_through=TODAY-DAY, intraday=False,
               published=NOW-DAY/2, release_id=180,
               batches={PRIOR+i*DAY: h.digest(str(i)) for i in range(60)})
TASK = h._task(CTX, PRIOR-DAY)


class History(unittest.TestCase):
    def test_calendar_nothing_to_do_and_adjacent_only(self):
        for start in (PRIOR, TODAY-DAY):
            self.assertIsNone(h._calendar(start, RELEASE, TODAY)[1])
        for start in (FIRST, date.min):
            report, candidate, blocked = h._calendar(start, RELEASE, TODAY)
            self.assertEqual(candidate, PRIOR-DAY)
            self.assertEqual(report["missing_days"], (PRIOR-start).days)
            self.assertFalse(blocked)
        for start in (TODAY, TODAY+DAY, NOW):
            with self.assertRaises(h.InvalidEvidence):
                h._calendar(start, RELEASE, TODAY)

    def test_short_release_and_missing_close_are_blocked(self):
        data = dict(RELEASE, first=PRIOR+DAY, closed_through=TODAY-2*DAY)
        self.assertEqual(h._calendar(FIRST, data, TODAY)[2], ["close_previous_day_first", "automatic_window"])

    def test_manual_key_is_stable_across_dst_and_separate_from_close(self):
        for day in (date(2026, 3, 8), date(2026, 11, 1)):
            manual = h._task(CTX, day)
            self.assertEqual(manual, h._task(CTX, day))
            self.assertEqual(manual.phase, "manual")
            self.assertGreater(manual.slot, h.bounds(day)[1])
            self.assertEqual(manual.slot.astimezone(h.PT).date(), day+DAY)

    def test_release_sources_exclude_intraday_and_refuse_late_verification(self):
        rel = dict(RELEASE, last=TODAY, intraday=True, published=NOW,
                   batches={**RELEASE["batches"], TODAY:h.digest("today")})
        db = MagicMock()
        rows = [(day, bid, "extracted" if day == PRIOR else "response", NOW, NOW, SCOPE)
                for day,bid in rel["batches"].items()]
        db.execute.return_value = rows
        self.assertEqual(h._inventory(db, CTX, rel, NOW), dict(response=59, extracted=1, legacy=0))
        with self.assertRaises(h.InvalidEvidence):
            h._inventory(db, dict(CTX, stage="verified"), rel, NOW)
        rows[0] = (*rows[0][:4], NOW+DAY, SCOPE)
        with self.assertRaises(h.InvalidEvidence):
            h._inventory(db, CTX, rel, NOW)
        db.execute.return_value = rows[1:]
        with self.assertRaises(h.InvalidEvidence):
            h._inventory(db, CTX, rel, NOW)

    def test_all_slots_fence_gate_and_retry_block_duplicate(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True, True, True)
        for state in ("pending", "running", "retry", "failed", "checked", "captured"):
            db.execute.return_value.fetchall.return_value = [("rolling60", state, 1)]
            items, flags = h._queue_state(db, TASK)
            self.assertEqual(items[0]["status"], state)
            self.assertEqual(flags, ["existing_task","day_fenced","endpoint_paused","endpoint_cooldown"])

    def test_readonly_plan_binds_target_version_date_limits_and_stage(self):
        db = MagicMock()
        with patch.object(h, "binding", return_value=CTX), patch.object(h, "head", return_value=RELEASE), \
                patch.object(h, "_clock", return_value=NOW), patch.object(h, "_store", return_value=False) as mixed, \
                patch.object(h, "_inventory", return_value={"response":60}), \
                patch.object(h, "_queue_state", return_value=([], [])), \
                patch.object(h.Policy, "guard") as guard, patch.object(h.queue, "enqueue") as insert:
            report = h.plan(db, FIRST)
            self.assertTrue(report["can_enqueue"])
            self.assertEqual(report["candidate_day"], str(PRIOR-DAY))
            for other in (h.plan(db, FIRST-DAY), h.plan(db, FIRST, h.Policy(min_free_mib=4096))):
                self.assertNotEqual(report["plan_sha256"], other["plan_sha256"])
            mixed.return_value = True
            self.assertIn("mixed_release_stages", h.plan(db,FIRST)["blockers"])
            guard.side_effect = h.StorageGuard("filesystem_reserve")
            self.assertFalse(h.plan(db,FIRST)["can_enqueue"])
            with self.assertRaisesRegex(h.InvalidEvidence, "release_changed"):
                h._inspect(db, CTX, FIRST, h.Policy(), expected=179)
            self.assertIn("READ ONLY", db.execute.call_args_list[0].args[0])
            insert.assert_not_called()

    def test_confirmation_and_concurrent_writer(self):
        with self.assertRaises(h.InvalidEvidence):
            h.enqueue(None, FIRST, release_id=None, plan_sha256=None)
        db = MagicMock()
        def execute(sql, args=()):
            row = MagicMock()
            row.fetchone.return_value = ("read committed",) if sql.startswith("SHOW") else (True,)
            row.fetchall.return_value = [("manual","pending",TASK.slot,TASK.slot,0,None,None,TASK.task_key)]
            return row
        db.execute.side_effect = execute
        stamp = h.digest("reviewed")
        report = dict(plan_sha256=stamp, can_enqueue=True, as_of_day=str(TODAY))
        with patch.object(h, "binding", return_value=CTX), patch.object(h, "_clock", return_value=NOW) as clock, \
                patch.object(h, "_inspect", return_value=(report, TASK)), \
                patch.object(h, "_queue_state", return_value=([], ["endpoint_paused"])) as checks, \
                patch.object(h.queue, "enqueue", return_value=TASK.task_key) as put:
            def submit(sha=stamp):
                return h.enqueue(db, FIRST, release_id=180, plan_sha256=sha)
            with self.assertRaisesRegex(h.InvalidEvidence, "replan"):
                submit(h.digest("wrong"))
            with self.assertRaisesRegex(h.InvalidEvidence, "queue_changed"):
                submit()
            put.assert_not_called()
            checks.return_value = ([], [])
            self.assertEqual(submit()["task"], TASK.task_key)
            put.assert_called_once_with(db, TASK)
            clock.return_value = NOW+DAY
            with self.assertRaisesRegex(h.InvalidEvidence, "business_day_changed"):
                submit()
            self.assertIs(db.transaction.return_value.__exit__.call_args.args[0], h.InvalidEvidence)
