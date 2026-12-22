"""Historical probes are finite, account-bound and disjoint from the rolling days."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch,MagicMock

import v6_focus_ad_gaps as worker
from v6_metrics import PT,InvalidEvidence


class Requests(TestCase):
    def setUp(self):
        self.clock=datetime(2026,12,21,4,28,tzinfo=timezone.utc)
        self.today=self.clock.astimezone(PT).date()
        self.ctx=dict(first=self.today-timedelta(days=380),last=self.today)
        self.args=[self.ctx,"123",self.clock,self.today-timedelta(days=14),self.today-timedelta(days=3),(4,41,21),24,180]

    def test_selection_and_calendar(self):
        req=worker.request(*self.args)
        self.assertEqual((req.policy.ads,len(req.dates(self.clock)),req.max_jobs),((4,21,41),12,24))
        self.assertEqual(req.policy.min_free_mib,4500)
        self.assertEqual(req.policy.max_db_mib,worker.HISTORY_LIMIT_MIB)
        self.assertEqual(req.policy.storage_path,"/data")
        for index,bad in [(3,self.today-timedelta(days=63)),(4,self.today-timedelta(days=2)),
                          (5,(53,)),(5,(41,41)),(5,(48,)),(5,(True,)),(6,101),(7,1201),
                          (0,dict(self.ctx,last=self.today-timedelta(days=1)))]:
            values=self.args.copy()
            values[index]=bad
            with self.subTest(index=index,bad=bad),self.assertRaises(InvalidEvidence):
                worker.request(*values)

    def test_fixed_window_never_changes_selection_or_capacity(self):
        first,last=self.today-timedelta(days=363),self.today-timedelta(days=44)
        slices=list(worker.ranges(first,last))
        self.assertEqual(len(slices),10)
        self.assertEqual(slices[0][0],first)
        self.assertEqual(slices[-1][-1],last)
        self.assertTrue(all((b-a).days==31 for a,b in slices))
        self.assertTrue(all(x[1]+timedelta(days=1)==y[0] for x,y in zip(slices,slices[1:])))
        with patch.object(worker,"execute",return_value={}) as run:
            with self.assertRaises(InvalidEvidence):worker.window(first,last)
            with self.assertRaises(InvalidEvidence):worker.window(*slices[0],pin="not a plan")
            run.assert_not_called()
            worker.window(*slices[0],pin="a"*64)
            run.assert_called_once_with(*slices[0],(4,21,41),limit=96,seconds=740,plan_sha256="a"*64)
            self.assertEqual(worker.main(["--fill",str(first),str(last)]),2)
            self.assertEqual(worker.main(["--plan",str(first),str(last),"a"*64]),2)

    def test_account_check_before_transport_and_plan_is_read_only(self):
        db=MagicMock()
        session=self.enterContext(patch.object(worker,"_session",return_value=(self.ctx,"123")))
        self.enterContext(patch.dict(worker.environ,RUIYI_FOCUS_OPENAPI="relay"))
        now=self.enterContext(patch.object(worker.live,"_now",return_value=self.clock))
        self.enterContext(patch.object(worker,"connection",return_value=nullcontext((db,("shop",1,"123")))))
        run=self.enterContext(patch.object(worker.backfill,"_execute",return_value=({"read_only":True},0)))
        args=self.args[3:6]
        self.assertTrue(worker.execute(*args)["read_only"])
        self.assertEqual(run.call_args.args[2].action,"plan")
        run.reset_mock()
        for minute in (0,6,22,25,57):
            now.return_value=self.clock.replace(minute=minute)
            with self.assertRaises(InvalidEvidence):
                worker.execute(*args,plan_sha256="a"*64)
        now.return_value=self.clock
        session.return_value=self.ctx,"999"
        with self.assertRaises(InvalidEvidence):
            worker.execute(*args,plan_sha256="a"*64)
        run.assert_not_called()
