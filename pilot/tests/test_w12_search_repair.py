"""Only originally unverified, completed US dates are eligible for the one-time fill."""
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from unittest import TestCase

from v6_metrics import InvalidEvidence
import w12_search_repair as repair


class History(TestCase):
    def test_known_dates_and_limits(self):
        now=datetime(2026,12,29,10,32,tzinfo=timezone.utc)
        ctx=dict(first=repair.FIRST,last=now.date(),closed_through=now.date()-timedelta(days=1))
        req=repair.request(ctx,"123",now)
        self.assertEqual((req.policy.ads,req.policy.ad_budget,req.policy.endpoint_budget),((6,10),12,6))
        self.assertLessEqual(req.policy.max_db_mib,19982)
        self.assertGreater(req.policy.min_free_mib,4628)
        with self.assertRaises(InvalidEvidence):
            repair.request(ctx,"123",now+timedelta(days=1))

    def test_no_replay_on_unverified_ticket_or_recovered_gap(self):
        keys=repair.expected()
        def item(d,i,t,state):
            return SimpleNamespace(key=SimpleNamespace(report_date=d),job=SimpleNamespace(endpoint_id=i,
                                   target_type=t),state=state)
        jobs=[item(*k,"missing") for k in keys]
        jobs.extend(item(repair.FIRST+timedelta(days=d),i,t,"captured") for d,i,t in (
            (6,10,"keyword"),(6,10,"target"),(12,6,""),(12,10,"target"),(12,10,"keyword")))
        plan=dict(storage="ready",eligible=49,unavailable_ids=[],unapproved_variants={})
        self.assertEqual(repair.review(jobs,plan),{"6":17,"10":32})
        jobs[0].state="captured"
        self.assertEqual(sum(repair.review(jobs,dict(plan,eligible=48)).values()),48)
        for state in ("conflict","resume","partial","failed","waiting"):
            jobs[0].state=state
            with self.assertRaises(InvalidEvidence):
                repair.review(jobs,plan)
