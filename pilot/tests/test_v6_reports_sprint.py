"""Exercise the fixed sprint policy and real plan/pin loop with no PG or HTTP."""
from contextlib import nullcontext
from datetime import date, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, call, patch

import v6_reports_sprint as sprint
from v6_metrics import InvalidEvidence


PIN = "a"*64
SECOND = timedelta(seconds=1)
GAPS = sprint.gaps
BACKFILL = sprint.backfill


class FixedWindows(TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.ctx = dict(store_id="GOTONOVO-US",sid=37,first=date(2025,12,21),last=date(2026,12,21))
        self.connection = self.enterContext(patch.object(GAPS,"connection",
            return_value=nullcontext((self.db,("GOTONOVO-US",37,"123")))))
        self.session = self.enterContext(patch.object(GAPS,"_session",return_value=(self.ctx,"123")))
        self.start = sprint._WINDOWS[9][2].astimezone(timezone.utc)
        self.now = self.enterContext(patch.object(GAPS.live,"_now",return_value=self.start))
        self.options = self.enterContext(patch.object(GAPS,"connection_options",return_value={}))
        self.enterContext(patch.dict(sprint.os.environ,RUIYI_FOCUS_OPENAPI="direct"))
        self.enterContext(patch.object(BACKFILL.v6_context,"binding",return_value=self.ctx))
        self.enterContext(patch.object(BACKFILL.live,"windows_ad_capture",return_value=False))
        self.lock = self.enterContext(patch.object(BACKFILL.live,"_lock"))
        self.report = dict(status="plan",storage="ready",plan_sha256=PIN,
                           unavailable_ids=[],unapproved_variants={},read_only=True)
        self.items = [SimpleNamespace(state=s) for s in ("captured","missing","empty","resume")]
        self.plan = self.enterContext(patch.object(BACKFILL,"plan",return_value=(self.ctx,self.items,self.report)))
        self.lane = self.enterContext(patch.object(BACKFILL,"Lane"))
        self.lane.return_value.capture.return_value = {"status":"captured"}

    def test_dates_channels_and_storage_are_the_existing_policy(self):
        ranges=[]
        for batch, seconds in ((9,383),(10,365)):
            req=sprint.request(self.ctx,"123",self.start,batch)
            ranges.append((str(req.first),str(req.last)))
            self.assertEqual((req.max_seconds,req.max_requests,req.max_jobs),(seconds,288,96))
            self.assertEqual((req.policy.ads,req.policy.hourly),((4,21,41),()))
            self.assertEqual((req.policy.ad_budget,req.policy.endpoint_budget),(18,10))
            self.assertEqual((req.policy.storage_path,req.policy.min_free_mib,req.policy.max_db_mib),
                             ("/data",GAPS.DATA_RESERVE_MIB,GAPS.HISTORY_LIMIT_MIB))
            self.assertEqual(len(req.dates(self.start)),32)
        self.assertEqual(ranges,[("2026-09-04","2026-10-05"),("2026-10-06","2026-11-06")])

    def test_distinct_one_off_beijing_slots_and_slow_replan(self):
        for batch,(_,_,start,end,seconds) in sprint._WINDOWS.items():
            latest=end-(seconds+sprint._MARGIN)*SECOND
            for valid in (start,latest):
                sprint.check_slot(valid.astimezone(timezone.utc),batch)
            for invalid in (start-SECOND,latest+SECOND,start+timedelta(days=1),start.replace(tzinfo=None)):
                with self.assertRaises(InvalidEvidence):
                    sprint.check_slot(invalid,batch)
            self.now.side_effect=[start,latest+SECOND]
            with self.assertRaisesRegex(InvalidEvidence,"outside_history_slot"):
                sprint.execute(batch,pin=PIN)
        self.options.assert_not_called()
        self.lane.assert_not_called()

    def test_plain_plan_does_not_connect_to_provider_and_rejects_stale_pin(self):
        self.now.return_value=self.start-timedelta(minutes=12)
        planned=sprint.execute(9)
        self.assertTrue(planned["read_only"])
        self.lock.assert_not_called()
        self.now.return_value=self.start
        with self.assertRaisesRegex(InvalidEvidence,"replan_required"):
            sprint.execute(9,pin="b"*64)
        self.lock.assert_called_once_with(self.db,self.ctx)
        self.options.assert_not_called()
        self.lane.assert_not_called()

    def test_fill_keeps_queue_lock_and_skips_existing_including_empty(self):
        result=sprint.execute(9,pin=PIN)
        self.assertEqual((result["returncode"],result["attempted"],result["remaining"]),(0,2,0))
        self.assertFalse(result["publication"])
        self.lock.assert_called_once_with(self.db,self.ctx)
        self.assertEqual(self.lane.return_value.capture.call_args_list,
                         [call(self.items[1]),call(self.items[3])])
        self.lane.return_value.close.assert_called_once_with()
        self.assertEqual(self.lane.call_args.args[2].ad_budget,18)

    def test_existing_limits_fail_closed(self):
        for bad in (0,8,11,True,9.0):
            with self.assertRaises(InvalidEvidence):
                sprint.execute(bad,pin=PIN)
        with self.assertRaises(InvalidEvidence):
            sprint.execute(9,pin="x")
        self.connection.assert_not_called()
        self.session.return_value=self.ctx,"456"
        with self.assertRaisesRegex(InvalidEvidence,"invalid_history_binding"):
            sprint.execute(9,pin=PIN)
        self.session.return_value=self.ctx,"123"
        self.report["storage"]="database_limit"
        self.assertEqual(sprint.execute(9,pin=PIN)["returncode"],3)
        self.options.assert_not_called()
        self.lane.assert_not_called()

    def test_request_limits_are_not_restartable_or_cross_batch_options(self):
        for argv in (["--plan","09"],["--plan","11"],["--fill","9"],["--fill","10",PIN,"11"],
                     ["--plan","9",PIN],["--recover","9",PIN],["--plan","2026-12-18"]):
            self.assertEqual(sprint.main(argv),2)
        self.connection.assert_not_called()
