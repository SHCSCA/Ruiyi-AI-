"""No provider access. Real queue identities, PT slots, worker orchestration and grant."""
from contextlib import nullcontext
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import MagicMock, patch

import test_v6_preview_history as harness
import v6_preview_history as history
import v6_preview_rechecks as rolling
from v6_metrics import PT, InvalidEvidence, bounds
from v6_product_history import _task as manual
from v6_reconcile import DAILY_COMPARISON, DAILY_FIELDS

DAY = timedelta(days=1)
NOW = datetime(2026,12,14,0,5,tzinfo=PT)


def preview(now=NOW):
    day=now.date()
    return dict(store_id="fixture",scope_id="f"*64,sid=3,stage="preview",intraday=True,
                first=day-70*DAY,last=day,closed_through=day-DAY,published=now-timedelta(seconds=1),
                release_id=40,batches={day-i*DAY:f"day-{i}" for i in range(71)})


def receipt(t,ctx):
    proof=dict(fields=list(DAILY_FIELDS),comparison_version=DAILY_COMPARISON,rows=1,
               placeholder_rows=dict(left=0,right=0),independent_responses=True,
               differences=[],difference_count=0)
    return (t.task_key,t.phase,t.report_date,t.slot,"checked",ctx["batches"][t.report_date],
            40,39,ctx["published"],"prior",proof)


class Selection(TestCase):
    def setUp(self):
        self.db=MagicMock(autocommit=True)
        self.ctx=preview()
        self.saved=self.db.execute.return_value.fetchall
        self.saved.return_value=[]
        self.task=rolling.schedule(self.db,self.ctx,NOW,60).task

    def test_no_live_close_future_or_manual_key(self):
        task=self.task
        self.assertEqual((task.phase,task.report_date),("rolling14",NOW.date()-2*DAY))
        self.assertLess(manual(self.ctx,task.report_date).slot,task.slot)
        self.assertNotEqual(task.task_key,manual(self.ctx,task.report_date).task_key)
        self.saved.return_value=[receipt(task,self.ctx)]
        other=rolling.schedule(self.db,self.ctx,NOW,14)
        self.assertEqual((other.checked,other.remaining,other.task.report_date),(1,12,NOW.date()-3*DAY))
        self.saved.return_value.append(receipt(other.task,self.ctx))
        self.assertEqual(rolling.schedule(self.db,self.ctx,NOW,60),rolling.Schedule(None,2,57))
        self.assertEqual(rolling.schedule(self.db,self.ctx,NOW,14),rolling.Schedule(None,2,11))

    def test_dst_and_cutoff_at_14_15_and_60_days(self):
        for month,day in ((3,8),(11,1)):
            midnight=datetime(2026,month,day,tzinfo=PT)
            start,end=bounds(midnight.date())
            now=(end-timedelta(seconds=5)).astimezone(PT)
            ctx=preview(now)
            with patch.object(rolling,"_completed",return_value={}) as seen:
                plan=rolling.schedule(self.db,ctx,now,60)
            tasks=seen.call_args.args[-1]
            self.assertEqual(plan.remaining,59)
            self.assertEqual([t.report_date for t in tasks],[now.date()-i*DAY for i in range(2,61)])
            self.assertEqual([t.phase for t in tasks],["rolling14"]*13+["rolling60"]*46)
            self.assertEqual(tasks[13].slot,start+timedelta(hours=1))
            self.assertEqual(tasks[-1].slot,start+timedelta(hours=22))
            self.assertTrue(all(start<=t.slot<end for t in tasks))

    def test_only_already_published_days_and_previous_day_closed(self):
        short=dict(self.ctx,batches={NOW.date()-2*DAY:"one"})
        self.assertEqual(rolling.schedule(self.db,short,NOW,60).remaining,1)
        for ctx,n in ((dict(self.ctx,closed_through=NOW.date()-2*DAY),60),
                      (dict(self.ctx,stage="verified"),14),(self.ctx,15)):
            with self.assertRaises(InvalidEvidence):
                rolling.schedule(self.db,ctx,NOW,n)

    def test_checked_label_cannot_hide_wrong_task_or_proof(self):
        good=receipt(self.task,self.ctx)
        for index,value in ((1,"manual"),(4,"captured"),(5,"unknown"),(6,41),(8,NOW),
                            (10,dict(good[-1],independent_responses=False)),
                            (10,dict(good[-1],fields=list(DAILY_FIELDS[:12]))),
                            (10,dict(good[-1],difference_count=1)),(10,None)):
            self.saved.return_value=[good[:index]+(value,)+good[index+1:]]
            with self.subTest(index=index),self.assertRaisesRegex(InvalidEvidence,"unproven_rolling_checkpoint"):
                rolling.schedule(self.db,self.ctx,NOW,14)

    def test_exactly_one_new_reference_and_proven_parent(self):
        day=self.task.report_date
        before=dict(self.ctx,release_id=39,batches={**self.ctx["batches"],day:"prior"})
        self.saved.return_value=[receipt(self.task,self.ctx)]
        outcome=dict(stage="preview",phase="rolling14",release=40,new_batch=self.ctx["batches"][day])
        rolling.verify(self.db,before,self.ctx,self.task,outcome)
        for ctx in (dict(self.ctx,batches={**self.ctx["batches"],NOW.date():"late"}),
                    dict(self.ctx,scope_id="wrong"),dict(self.ctx,first=day),dict(self.ctx,intraday=False)):
            with self.assertRaisesRegex(InvalidEvidence,"rolling_manifest_mismatch"):
                rolling.verify(self.db,before,ctx,self.task,outcome)
        with self.assertRaisesRegex(InvalidEvidence,"rolling_publication_mismatch"):
            rolling.verify(self.db,dict(before,release_id=37),self.ctx,self.task,outcome)

    def test_second_lane_busy_releases_first_lock(self):
        self.db.execute.reset_mock()
        cursor=MagicMock()
        cursor.fetchone.side_effect=[(True,),(False,),(True,)]
        self.db.execute.return_value=cursor
        with self.assertRaisesRegex(InvalidEvidence,"publication_busy"):
            with rolling.pinned(self.db,self.ctx):
                self.fail()
        calls=self.db.execute.call_args_list
        self.assertIn("pg_advisory_unlock",calls[-1].args[0])
        self.assertEqual(calls[0].args[1],calls[-1].args[1])

    def test_conflicting_fence_or_changed_release_prevents_insertion(self):
        db=self.db
        with patch.object(rolling,"current") as current,patch.object(rolling.queue,"enqueue") as write, \
             patch.object(rolling.queue,"guard_writes"):
            current.return_value=dict(self.ctx,release_id=41)
            db.execute.return_value.fetchone.side_effect=[(NOW,),(NOW,),(True,)]
            with self.assertRaisesRegex(InvalidEvidence,"rolling_plan_changed"):
                rolling.enqueue(db,self.ctx,self.task,14,MagicMock())
            current.return_value=self.ctx
            with self.assertRaisesRegex(InvalidEvidence,"rolling_publication_conflict"):
                rolling.enqueue(db,self.ctx,self.task,14,MagicMock())
            write.assert_not_called()


class Orchestration(TestCase):
    def setUp(self):
        self.h=h=harness.RolloverTest()
        self.addCleanup(h.doCleanups)
        h.setUp()
        h.args.recheck_days=14
        h.args.max_days=2
        self.task=rolling.schedule(h.db,preview(),NOW,14).task
        self.first=rolling.Schedule(self.task,0,13)
        self.pending=rolling.Schedule(None,2,11)
        self.schedules=self.enterContext(patch.object(rolling,"schedule"))
        self.schedules.return_value=self.first
        self.lock=self.enterContext(patch.object(rolling,"pinned",return_value=nullcontext()))
        self.submit=self.enterContext(patch.object(rolling,"enqueue",
            return_value=dict(task=self.task.task_key,report_date=str(self.task.report_date))))
        self.verify=self.enterContext(patch.object(rolling,"verify"))

    def test_same_grant_and_bound_for_rolling_then_adjacent(self):
        h=self.h
        self.schedules.side_effect=[self.first,self.pending]
        h.advance.side_effect=[h.live,dict(h.live,status="unchanged")]
        h.plan.side_effect=[h.report(8,2,stale=True),h.report(10,2),h.report(11,2)]
        before,revised,added=h.version(10,2),h.version(11,2),h.version(12,1)
        h.current.side_effect=[before,revised,revised,added,added]
        h.enqueue.return_value=dict(report_date=str(added["first"]),task="adjacent")
        self.assertEqual(h.invoke(),0)
        self.verify.assert_called_once()
        self.assertEqual([c.kwargs["task"] for c in h.run_once.call_args_list],
                         [self.task.task_key,"adjacent"])
        h.api.authenticate.assert_called_once()
        self.assertEqual(h.emit.call_args.kwargs,dict(state="end",release=12,added=1,
                                                    first=str(added["first"]),rechecked=1))

    def test_rolling_only_after_year_complete_never_creates_a_manual_task(self):
        h=self.h
        h.args.max_days=1
        h.plan.side_effect=[h.report(8,0,stale=True),h.report(10,0)]
        self.assertEqual(h.invoke(),0)
        self.lock.assert_called_once()
        h.enqueue.assert_not_called()
        self.assertEqual(h.emit.call_args.kwargs["added"],0)

    def test_worker_failure_stops_both_paths(self):
        h=self.h
        h.run_once.side_effect=None
        h.run_once.return_value=dict(status="retry",task=self.task.task_key,reason="pagination_drift")
        self.assertEqual(h.invoke(),2)
        h.enqueue.assert_not_called()
        self.verify.assert_not_called()
        self.assertTrue(h.emit.call_args.kwargs["review_required"])

    def test_dry_run_does_not_claim_or_open_transport(self):
        h=self.h
        h.args.action="plan"
        h.plan.side_effect=[h.report(8,2)]
        self.assertEqual(h.invoke(),0)
        self.assertEqual(h.emit.call_args.kwargs["next"],str(self.task.report_date))
        for operation in (self.submit,self.lock,h._lock,h.enqueue,h.run_once,h.api.authenticate):
            operation.assert_not_called()
