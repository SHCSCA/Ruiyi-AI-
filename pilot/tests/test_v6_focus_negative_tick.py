from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch
from v6_metrics import InvalidEvidence
import v6_focus_negative_tick as tick

T=datetime(2026,12,21,7,22,42,tzinfo=timezone.utc)
PLAN=dict(status="planned",jobs=22,retained=8,eligible=15,selected=15,day="2026-12-20",
          release_id=1000000112,plan_sha256="a"*64)


class Ticker(TestCase):
    def setUp(self):
        self.call=self.enterContext(patch.object(tick,"execute"))
        self.clock=self.enterContext(patch.object(tick,"_clock",return_value=T))

    def test_bound_before_history_and_never_on_schedule_drift(self):
        for stamp in (T.replace(second=35),T.replace(minute=6),T.replace(minute=23),
                      T.replace(minute=26),T.replace(minute=13)):
            self.clock.return_value=stamp
            with self.assertRaises(InvalidEvidence):tick.tick()
        self.call.assert_not_called()
        self.call.return_value=PLAN
        self.clock.side_effect=[T,T+timedelta(seconds=24)]
        with self.assertRaises(InvalidEvidence):tick.tick()
        self.call.assert_called_once_with("active",10,135)

    def test_no_authentication_for_complete_day(self):
        self.call.return_value=dict(PLAN,jobs=0,retained=30)
        self.assertEqual(tick.tick()["retained"],30)
        self.assertEqual(self.call.call_count,1)

    def test_campaign_scoped_plan_pinned(self):
        self.call.side_effect=[PLAN,dict(status="partial",remaining=12)]
        self.assertEqual(tick.tick()["remaining"],12)
        self.call.assert_called_with("active",10,135,pin=PLAN["plan_sha256"])

    def test_no_call_on_partial_roster(self):
        self.call.return_value=dict(PLAN,selected=14)
        with self.assertRaises(InvalidEvidence):tick.tick()
        self.assertEqual(self.call.call_count,1)
