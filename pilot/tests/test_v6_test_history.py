"""Offline tests for the single-store history feeder. No session or credential is used."""
from datetime import date,timedelta
import unittest
from unittest.mock import MagicMock,patch

import v6_test_history as feeder
from v6_metrics import InvalidEvidence,PT,bounds


DAY = date(2026,11,1)
STEP = timedelta(days=1)
NOW = bounds(DAY)[0] + timedelta(hours=11,minutes=2)
START = feeder.FIRST + 89*STEP
CTX = dict(release_id=5,stage="preview",store_id="GOTONOVO-US",scope_id="a"*64,
           first=START,last=DAY,intraday=True,closed_through=DAY-STEP,
           batches={DAY-STEP*i:f"{i+1:064x}" for i in range(31)})
PLAN = dict(release_id=5,can_enqueue=True,missing_days=89,storage='ready',existing=[],
            blockers=[],candidate_day=str(START-STEP),plan_sha256='b'*64)


class HistoryFeeder(unittest.TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.info.dbname='ruiyi'
        self.db.info.host='/tmp'
        self.db.info.port=5432
        self.guard=self.enterContext(patch.object(feeder,'guard_writes'))
        self.current=self.enterContext(patch.object(feeder,'current',return_value=CTX))
        self.plan=self.enterContext(patch.object(feeder,'plan',return_value=PLAN))
        self.enqueue=self.enterContext(patch.object(feeder,'enqueue',return_value=dict(
            report_date=PLAN['candidate_day'],status='enqueued',phase='manual',published=False)))
        self.db.execute.return_value.fetchone.side_effect=[(True,), (NOW, NOW-timedelta(minutes=1)), (False,)]

    def run_plan(self, **changes):
        self.plan.return_value=dict(PLAN, **changes)
        return feeder.step(self.db)[0]

    def test_transient_cooldown_or_day_close_waits_without_enqueuing(self):
        for blockers in (['close_previous_day_first'],['endpoint_cooldown'],
                         ['endpoint_cooldown','close_previous_day_first']):
            self.db.execute.return_value.fetchone.side_effect=[(True,)]
            self.assertEqual(self.run_plan(blockers=blockers,can_enqueue=False),'remaining')
        self.guard.assert_not_called()
        self.enqueue.assert_not_called()

    def test_inflight_manual_waits_but_denial_failure_and_foreign_fences_hold(self):
        for flags, status, result in (
                (['existing_task','day_fenced','endpoint_cooldown'],'retry','remaining'),
                (['existing_task','close_previous_day_first'],'running','remaining'),
                (['existing_task'],'failed','hold'),
                (['existing_task','endpoint_paused'],'retry','hold'),
                (['day_fenced','endpoint_cooldown'],None,'hold'),
                (['mixed_release_stages','close_previous_day_first'],None,'hold')):
            self.db.execute.return_value.fetchone.side_effect=[(True,)]
            tasks=[dict(phase='manual',count=1,status=status)] if status else []
            self.assertEqual(self.run_plan(blockers=flags,existing=tasks,can_enqueue=False),result)
        self.enqueue.assert_not_called()

    def test_current_hour_must_be_collected_and_next_hour_kept_clear(self):
        first=bounds(DAY)[0]+timedelta(hours=1)
        second=first+timedelta(hours=1)
        self.assertEqual(first.astimezone(PT).hour,second.astimezone(PT).hour)
        for now, observed in ((second,first),(second-feeder.RESERVE,first),(first,second)):
            self.db.execute.return_value.fetchone.side_effect=[(True,),(now,observed)]
            self.assertEqual(self.run_plan(),'remaining')
        self.assertTrue(feeder._open_hour(second-feeder.RESERVE-timedelta(seconds=1),first))
        self.enqueue.assert_not_called()

    def test_reserves_due_and_outstanding_daily_and_period_checks(self):
        self.db.execute.return_value.fetchone.side_effect=[(True,),(NOW,NOW),(True,)]
        self.assertEqual(self.run_plan(),'remaining')
        sql,args=self.db.execute.call_args.args
        self.assertIn("phase='manual'",sql)
        self.assertIn("NOT EXISTS",sql)
        self.assertEqual(args[3],[task.task_key for task in feeder.planned(CTX,CTX,NOW)])
        self.assertEqual(len(args[3]),3)
        self.enqueue.assert_not_called()

    def test_single_adjacent_day_only_and_plan_must_match_current_head(self):
        for changes in (dict(candidate_day=str(START-2*STEP)),dict(missing_days=88),
                        dict(release_id=6),dict(can_enqueue=False),dict(storage='filesystem_reserve')):
            self.db.execute.return_value.fetchone.side_effect=[(True,)]
            with self.assertRaises(InvalidEvidence):
                self.run_plan(**changes)
        self.enqueue.assert_not_called()
        self.db.execute.return_value.fetchone.side_effect=[(True,),(NOW,NOW),(False,)]
        self.assertEqual(self.run_plan(),'queued')
        self.guard.assert_called_once_with(self.db)
        self.enqueue.assert_called_once_with(self.db,feeder.FIRST,release_id=5,plan_sha256=PLAN['plan_sha256'],
                                              policy=feeder.POLICY)

    def test_main_continues_after_a_transient_block_until_complete(self):
        reports=[('remaining',dict(PLAN,closed_first=str(START))),
                 ('complete',dict(PLAN,missing_days=0,closed_first=str(feeder.FIRST)))]
        with patch.object(feeder,'connect') as conn,patch.object(feeder,'step',side_effect=reports), \
                patch.object(feeder.time,'sleep') as wait,patch('builtins.print'):
            conn.return_value.__enter__.return_value.execute.return_value.fetchone.return_value=(True,)
            self.assertEqual(feeder.main(),0)
            wait.assert_called_once_with(18)
