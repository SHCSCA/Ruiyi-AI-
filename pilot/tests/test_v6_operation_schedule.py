"""Supplement is read-only to the provider and independent of money/timing counts."""
from contextlib import nullcontext
from datetime import datetime,timedelta,timezone
from unittest import TestCase
from unittest.mock import MagicMock,patch,call
from psycopg.pq import TransactionStatus

import v6_log_supplement as logs
from v6_metrics import InvalidEvidence,PT
from v6_ad_host import _operations
from v6_ad_pulse import _hour

NOW=datetime(2026,12,16,7,19,27,tzinfo=timezone.utc)
TODAY=NOW.astimezone(PT).date()
YESTERDAY=TODAY-timedelta(days=1)
OLDER=TODAY-timedelta(days=2)


class Scheduled(TestCase):
    def setUp(self):
        self.db=MagicMock(autocommit=True,closed=False)
        self.db.info.transaction_status=TransactionStatus.IDLE
        self.stamp=self.enterContext(patch.object(logs,"_stamp",return_value=NOW))
        self.enterContext(patch.object(logs,"snapshot",return_value=nullcontext()))
        self.service=self.enterContext(patch("v6_intraday_refresh._service"))
        self.enterContext(patch.object(logs,"_scope",return_value=("GOTONOVO-US",5,"333")))
        self.reserved=self.enterContext(patch("v6_history_worker._reserved",return_value=None))
        self.ctx=dict(release_kind="focus",intraday=True,last=TODAY,closed_through=YESTERDAY,
                      batches={TODAY:"tod",YESTERDAY:"yes",OLDER:"old",OLDER-timedelta(days=1):"frozen"})
        self.enterContext(patch.object(logs,"current",return_value=self.ctx))
        self.stored=self.enterContext(patch.object(logs,"_stored",return_value=dict(rows=0,events=[])))
        self.review=logs.review
        self.lookup=self.enterContext(patch.object(logs,"review",return_value={"source":"new"}))
        self.enterContext(patch.object(logs,"Reader",side_effect=AssertionError("no network")))

    def test_only_close_prior_and_observe_today_once_per_elapsed_hour(self):
        outcome,slot=logs.tick(self.db)
        self.assertEqual((outcome,slot),("archived",_hour(NOW)))
        self.assertEqual(self.lookup.call_args_list,[call(self.db,YESTERDAY,collect=True,intraday=False),
                                                     call(self.db,TODAY,collect=True,intraday=True)])
        self.stored.assert_called_once_with(self.db,("GOTONOVO-US",5,"333"),OLDER,intraday=False)
        self.assertEqual(logs.tick(self.db,slot),("idle",slot))
        self.assertEqual(self.lookup.call_count,2)
        self.lookup.return_value=dict(source="archive")
        self.assertEqual(logs.tick(self.db)[0],"preserved")

    def test_recover_only_a_missing_second_close_after_the_live_pass(self):
        self.stored.return_value=None
        self.lookup.side_effect=[dict(source="archive"),dict(source="unchanged"),dict(source="new")]
        self.assertEqual(logs.tick(self.db),("archived",_hour(NOW)))
        self.assertEqual(self.lookup.call_args_list,[call(self.db,YESTERDAY,collect=True,intraday=False),
            call(self.db,TODAY,collect=True,intraday=True),call(self.db,OLDER,collect=True,intraday=False)])
        self.assertEqual(logs.tick(self.db,_hour(NOW)),("idle",_hour(NOW)))
        self.assertEqual(self.lookup.call_count,3)

    def test_racing_verified_empty_close_is_rechecked_under_day_lock(self):
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.stored.side_effect=[None,dict(rows=0,events=[])]
        def simulate(db,day,**kwargs):
            return self.review(db,day,**kwargs) if day==OLDER else dict(source="archive")
        self.lookup.side_effect=simulate
        with patch.object(logs,"_guard",side_effect=AssertionError("unexpected request")):
            self.assertEqual(logs.tick(self.db),("preserved",_hour(NOW)))
        claims=[c.args for c in self.db.execute.call_args_list if "advisory" in c.args[0]]
        self.assertEqual(len(claims),2)
        self.assertIn("try_advisory_lock",claims[0][0])
        self.assertIn("advisory_unlock",claims[1][0])
        self.assertEqual(claims[0][1],claims[1][1])
        self.assertIn(str(OLDER),claims[0][1][0])
        self.assertEqual(self.stored.call_count,2)

    def test_second_close_still_requires_normal_guard_and_never_retries_live_pass(self):
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.stored.return_value=None
        def simulate(db,day,**kwargs):
            return self.review(db,day,**kwargs) if day==OLDER else dict(source="new")
        self.lookup.side_effect=simulate
        with patch.object(logs,"_guard",side_effect=InvalidEvidence("live_priority")) as guard:
            with self.assertRaisesRegex(InvalidEvidence,"live_priority"):
                logs.tick(self.db)
        guard.assert_called_once_with(self.db,("GOTONOVO-US",5,"333"),OLDER)
        self.assertEqual([c.args[1] for c in self.lookup.call_args_list],[YESTERDAY,TODAY,OLDER])

    def test_optional_gap_never_reopens_a_completed_live_window(self):
        self.stored.return_value=None
        for after in (NOW.replace(minute=50),NOW+timedelta(hours=1)):
            self.lookup.reset_mock()
            self.stamp.side_effect=[NOW,NOW,NOW,after]
            self.assertEqual(logs.tick(self.db),("archived",_hour(NOW)))
            self.assertEqual([c.args[1] for c in self.lookup.call_args_list],[YESTERDAY,TODAY])

    def test_busy_wrong_scope_or_hourly_work_never_collects(self):
        for minute in (0,9,50,59):
            self.stamp.return_value=NOW.replace(minute=minute)
            self.assertEqual(logs.tick(self.db),( "idle",None))
        self.stamp.return_value=NOW
        self.reserved.return_value="collector_busy"
        self.assertEqual(logs.tick(self.db),("deferred",None))
        self.reserved.return_value=None
        with patch.dict(self.ctx,intraday=False):
            self.assertEqual(logs.tick(self.db),("deferred",None))
        self.service.side_effect=InvalidEvidence("wrong_session")
        with self.assertRaises(InvalidEvidence):
            logs.tick(self.db)
        self.lookup.assert_not_called()

    def test_midnight_between_phases_does_not_start_a_stale_live_request(self):
        self.stamp.side_effect=[NOW,NOW,NOW+timedelta(hours=1)]
        self.assertEqual(logs.tick(self.db),("deferred",None))
        self.lookup.assert_called_once_with(self.db,YESTERDAY,collect=True,intraday=False)

    def test_provider_failure_waits_without_stopping_report_worker(self):
        self.lookup.side_effect=InvalidEvidence("do_not_log_this")
        with patch("v6_ad_pulse.clock",return_value=NOW):
            self.assertEqual(_operations(self.db,None),("unavailable",_hour(NOW)))
            self.assertEqual(_operations(self.db,_hour(NOW)),("idle",_hour(NOW)))
        self.assertEqual(self.lookup.call_count,1)
