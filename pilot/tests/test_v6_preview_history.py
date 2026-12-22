"""The restored preview must stay off the observer's credential and rollover windows."""
import unittest
from datetime import date,datetime,timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock,call,patch

import v6_preview_history as history
from v6_metrics import InvalidEvidence,PT
from v6_product_history import _calendar

class ExpansionTest(unittest.TestCase):
    def test_no_regrant_until_current_hour_observed_and_settled(self):
        now=datetime(2026,12,13,23,4,tzinfo=PT)
        for value in (None,"2026-12-13T23:00:00","2026-12-13T22:58:29-08:00",
                      "2026-12-13T23:01:01-08:00","2026-12-13T23:05:00-08:00"):
            self.assertFalse(history.open_window(now,value))
        self.assertTrue(history.open_window(now,"2026-12-13T23:00:55-08:00"))
        self.assertFalse(history.open_window(now.replace(minute=54),"2026-12-13T23:00:01-08:00"))
        self.assertFalse(history.open_window(now.replace(minute=3),"2026-12-13T23:00:00-08:00"))

    def test_fall_back_is_a_different_hour(self):
        now=datetime(2026,11,1,1,14,tzinfo=PT,fold=1)
        self.assertFalse(history.open_window(now,"2026-11-01T01:01:05-07:00"))
        self.assertTrue(history.open_window(now,"2026-11-01T01:01:05-08:00"))

    def test_only_one_added_day_and_no_change_in_earlier_versions(self):
        day=date(2026,10,12)
        first=day+timedelta(days=1)
        before=dict(first=first,last=first,release_id=3,batches={first:"a"})
        after=dict(first=day,last=first,release_id=5,batches={first:"a",day:"b"})
        history.assert_unchanged(before,after,day)
        for attrs in ({"release_id":3},{"batches":{first:"z",day:"b"}},{"first":first},
                      {"batches":{first:"a",day:"b",day-timedelta(days=1):"n"}}):
            with self.assertRaises(InvalidEvidence):
                history.assert_unchanged(before,dict(after,**attrs),day)

    def test_unfinished_or_blocked_tasks_do_not_restart(self):
        db=MagicMock()
        for state in ((True,False),(False,True),(True,True)):
            db.execute.return_value.fetchone.return_value=state
            with self.assertRaisesRegex(InvalidEvidence,"conflicting_task_or_gate"):
                history.check_queue(db,dict(store_id="test"))
        db.execute.return_value.fetchone.return_value=(False,False)
        history.check_queue(db,dict(store_id="test"))

    def test_preview_guard_before_work(self):
        a,b=MagicMock(),MagicMock()
        a.info.dbname="test_a"
        b.info.dbname="test_b"
        for db in (a,b):
            db.info.host="/same/socket"
            db.info.port=55582
        with patch.dict(history.os.environ,RUIYI_V6_STAGE="preview"):
            with self.assertRaisesRegex(InvalidEvidence,"separate_local_clusters"):
                history.baseline(a,b,initial=4,manifest="f"*64)
        with patch.dict(history.os.environ,RUIYI_V6_STAGE="verified"):
            with self.assertRaisesRegex(InvalidEvidence,"isolated_previews"):
                history.baseline(a,b,initial=4,manifest="f"*64)

class RolloverTest(unittest.TestCase):
    """Offline orchestration. Keep the real PT calendar, window and grant policy."""
    def setUp(self):
        self.db,self.src,self.policy,self.emit=MagicMock(),MagicMock(),MagicMock(),MagicMock()
        self.now=datetime(2026,12,14,0,5,tzinfo=PT)
        self.yesterday=self.now.date()-timedelta(days=1)
        self.args=SimpleNamespace(first=date(2026,9,30),release_id=8,manifest="f"*64,
                                  action="run",relay_stdin=True,connector="relay",hours=1,max_days=2)
        self.enterContext(patch.dict(history.os.environ,RUIYI_LX_EGRESS="fixture"))
        self.enterContext(patch.object(history.sys,"stdin",StringIO("{}")))
        self.enterContext(patch.object(history.time,"sleep"))
        paths=self.enterContext(patch.object(history,"Path"))
        dest=paths.return_value.resolve.return_value
        dest.parent=dest
        dest.stat.return_value.st_dev=2
        paths.cwd.return_value.stat.return_value.st_dev=1
        for name in ("storage","baseline","plan","_lock","advance","clock","current","enqueue","run_once"):
            setattr(self,name,self.enterContext(patch.object(history,name)))
        self.db.execute.return_value.fetchone.return_value=(False,False)
        self.baseline.return_value=dict(release_id=8,store_id="fixture")
        self.clock.return_value=self.now
        self.live=dict(status="replayed",release=10,source_release=24,
                       observed="2026-12-14T00:01:00-08:00")
        self.advance.side_effect=[self.live]
        self.before=self.version(10,1)
        self.after=self.version(11,0)
        self.current.side_effect=[self.before,self.after,self.after]
        self.plan.side_effect=[self.report(8,1,stale=True),self.report(10,1)]
        self.enqueue.return_value=dict(report_date=str(self.args.first),task="adjacent")
        self.api=MagicMock()
        self.api.authenticate.return_value="synthetic"
        self.run_once.side_effect=self.worker

    def version(self,release,missing):
        first=self.args.first+timedelta(days=missing)
        days=(self.now.date()-first).days
        return dict(first=first,last=self.now.date(),store_id="fixture",release_id=release,
                    batches={first+timedelta(days=i):str(first+timedelta(days=i)) for i in range(days+1)})

    def report(self,release,missing,*,stale=False):
        ctx=dict(first=self.args.first+timedelta(days=missing),
                 closed_through=self.yesterday-timedelta(days=int(stale)))
        p,day,blockers=_calendar(self.args.first,ctx,self.now.date())
        return dict(**p,release_id=release,blockers=blockers,
                    can_enqueue=bool(day and not blockers),plan_sha256="a"*64)

    def worker(self,db,actual,*,task,grant,**kwargs):
        try:
            with grant(self.api) as token:
                self.assertEqual(token,"synthetic")
        except InvalidEvidence:
            return dict(status="retry",task=task,reason="validation",failed_at="auth")
        return dict(status="checked",task=task)

    def invoke(self):
        return history.run(self.db,self.src,self.args,self.policy,emit=self.emit)

    def test_readonly_plan_waiting_for_close_is_not_executable(self):
        self.args.action="plan"
        self.assertEqual(self.invoke(),2)
        plan=self.emit.call_args.kwargs
        self.assertEqual(plan["readiness"],"waiting_for_close")
        self.assertEqual(plan["blockers"],["close_previous_day_first"])
        self.assertIsNone(plan["next"])
        for action in (self._lock,self.advance,self.enqueue,self.run_once,self.api.authenticate):
            action.assert_not_called()

    def test_wait_for_close_then_live_then_replan_on_the_new_release(self):
        self.advance.side_effect=[
            dict(status="waiting_for_observer",source_release=22),
            dict(status="replayed",release=9,source_release=23,observed=None),self.live]
        self.assertEqual(self.invoke(),0)
        self.assertEqual(self.advance.call_args_list,
                         [call(self.src,self.db,expected_release=n) for n in (8,8,9)])
        self.enqueue.assert_called_once_with(self.db,self.args.first,release_id=10,
                                              plan_sha256="a"*64,policy=self.policy)
        self.api.authenticate.assert_called_once_with()
        self.assertEqual(self.emit.call_args.kwargs["release"],11)

    def test_no_bypass_for_other_blockers_or_missing_explicit_relay(self):
        for reason in ("storage","existing_task","automatic_window","mixed_release_stages","day_fenced"):
            p=self.report(8,1,stale=True)
            p["blockers"].append(reason)
            self.plan.side_effect=[p]
            with self.subTest(reason=reason),self.assertRaisesRegex(InvalidEvidence,"blocked_history_plan"):
                self.invoke()
        self.args.relay_stdin=False
        self.plan.side_effect=[self.report(8,1,stale=True)]
        with self.assertRaisesRegex(InvalidEvidence,"explicit_relay_required"):
            self.invoke()
        self.advance.assert_not_called()
        self.enqueue.assert_not_called()

    def test_second_plan_must_be_fully_eligible_and_pinned(self):
        for p in (self.report(10,1,stale=True),self.report(11,1)):
            self.enterContext(patch.object(history.sys,"stdin",StringIO("{}")))
            self.plan.side_effect=[self.report(8,1,stale=True),p]
            self.advance.side_effect=[self.live]
            self.current.side_effect=[self.before]
            with self.assertRaisesRegex(InvalidEvidence,"blocked_history_plan"):
                self.invoke()
        self.enqueue.assert_not_called()
        self.api.authenticate.assert_not_called()

    def test_conflict_during_rollover_is_not_retried(self):
        self.advance.side_effect=InvalidEvidence("preview_clock_mismatch")
        with self.assertRaisesRegex(InvalidEvidence,"preview_clock_mismatch"):
            self.invoke()
        self.advance.assert_called_once()
        self.enqueue.assert_not_called()

    def test_enqueue_crossing_boundary_aborts_before_commit(self):
        self.clock.side_effect=[self.now,self.now,self.now.replace(minute=54)]
        with self.assertRaisesRegex(InvalidEvidence,"observer_window_closed"):
            self.invoke()
        self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)
        self.run_once.assert_not_called()
        self.api.authenticate.assert_not_called()

    def test_slow_relay_cannot_start_authorization_in_closed_window(self):
        self.clock.side_effect=[self.now]*3+[self.now.replace(minute=54)]
        self.assertEqual(self.invoke(),2)
        self.run_once.assert_called_once()
        self.api.authenticate.assert_not_called()
        self.assertEqual(self.emit.call_args.kwargs["reason"],"observer_window_closed")
        self.assertTrue(self.emit.call_args.kwargs["review_required"])

    def test_each_task_rechecks_the_window_without_an_extra_grant(self):
        self.plan.side_effect=[self.report(8,2,stale=True),self.report(10,2),self.report(11,1)]
        self.advance.side_effect=[self.live,dict(self.live,status="unchanged")]
        first,middle,last=self.version(10,2),self.version(11,1),self.version(12,0)
        self.current.side_effect=[first,middle,middle,last,last]
        self.enqueue.side_effect=[dict(report_date=str(day),task=str(day))
                                  for day in (middle["first"],last["first"])]
        self.assertEqual(self.invoke(),0)
        self.assertEqual(self.run_once.call_count,2)
        self.api.authenticate.assert_called_once_with()


if __name__=="__main__":
    unittest.main()
