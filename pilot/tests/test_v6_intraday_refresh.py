"""Queue boundaries with an explicit PG clock. Never connect to a provider."""
from contextlib import nullcontext
from datetime import date,datetime,timedelta,timezone
from unittest import TestCase
from unittest.mock import MagicMock,patch
from psycopg.pq import TransactionStatus

import v6_intraday_refresh as auto
from v6_metrics import PT,InvalidEvidence,PERFORMANCE,bounds
from v6_local_close import validate_lease
from v6_release import product_scope
import v6_ad_host as host


NOW=datetime.fromisoformat("2026-12-15T21:08:25-08:00").astimezone(timezone.utc)
DAY=NOW.astimezone(PT).date()
SCOPE=("GOTONOVO-US",44,"9001")
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],scope_id=product_scope(SCOPE[1]),stage="preview",
         release_id=552,intraday=True,last=DAY,batches={DAY:"chosen"})
PIN={k:dict(capture_id=k,last_seen=NOW-timedelta(minutes=5)) for k in ("sp","brand")}
PROOF=dict(status="mismatch",day=DAY,different_channels=["SP","SB","SBV"],reports=PIN,
           product_at=NOW-timedelta(minutes=7))


class TestHours(TestCase):
    def test_cutoff_and_distinct_dst_hours(self):
        for day,hours in ((date(2026,3,8),23),(date(2026,11,1),25)):
            lo,hi=bounds(day)
            keys=set()
            for i in range(hours):
                start=lo+timedelta(hours=i)
                self.assertIsNone(auto._slot(start+timedelta(seconds=29)))
                self.assertIsNone(auto._slot(start+timedelta(minutes=57)))
                now=start+timedelta(minutes=8)
                slot=auto._slot(now.astimezone(PT))
                self.assertEqual(slot,start+timedelta(seconds=1))
                task=auto.queue.Task(SCOPE[0],PERFORMANCE,CTX["scope_id"],day,"intraday",slot)
                validate_lease(task,day)
                keys.add(task.task_key)
                for interval in (3600,30):
                    regular,=auto.queue.plan(SCOPE[0],PERFORMANCE,CTX["scope_id"],now,
                                             history_days=0,interval_seconds=interval)
                    self.assertNotEqual(task.task_key,regular.task_key)
            self.assertEqual(len(keys),hours)
            self.assertEqual(start+timedelta(hours=1),hi)

    def test_off_host_or_missing_session_lock_refuses_even_a_matching_account(self):
        db=MagicMock()
        db.info.user=auto.LOGIN
        db.info.dbname=auto.DATABASE
        with patch.object(auto,"os") as env:
            env.name="nt"
            with self.assertRaisesRegex(InvalidEvidence,"not_hosted_reports_session"):
                auto._service(db)
            db.execute.assert_not_called()
            env.name="posix"
            db.execute.return_value.fetchone.return_value=(False,)
            with self.assertRaisesRegex(InvalidEvidence,"not_hosted_reports_session"):
                auto._service(db)

    def test_followup_errors_never_rollback_completed_ad_jobs_or_log_credentials(self):
        db=MagicMock(closed=False)
        with patch.object(auto,"tick",side_effect=RuntimeError("do not report me")):
            self.assertEqual(host._refresh(db,"last"),("unavailable","last"))
            db.closed=True
            with self.assertRaises(RuntimeError):
                host._refresh(db,"last")


class Refresh(TestCase):
    def setUp(self):
        self.db=MagicMock(autocommit=True)
        self.db.info.transaction_status=TransactionStatus.IDLE
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.clock=self.enterContext(patch.object(auto,"_clock",return_value=NOW))
        self.enterContext(patch.object(auto,"_service"))
        self.enterContext(patch.object(auto,"_scope",return_value=SCOPE))
        self.enterContext(patch.object(auto,"current",return_value=CTX))
        self.enterContext(patch.object(auto,"snapshot",return_value=nullcontext()))
        self.audit=self.enterContext(patch.object(auto.check,"inspect_today",return_value=PROOF))
        self.send=self.enterContext(patch.object(auto.queue,"enqueue",side_effect=lambda db,t:t.task_key))
        self.guard=self.enterContext(patch.object(auto.queue,"guard_writes"))
        self.capacity=self.enterContext(patch.object(auto,"_capacity"))
        self.seal=self.enterContext(patch.object(auto.check,"_seal",side_effect=lambda db,k,*a:PIN[k]))
        self.state=(False,)*5
        self.row=("intraday","pending",auto._slot(NOW),auto._slot(NOW),0)
        def query(sql,params=None):
            record=MagicMock()
            if "sys_capture_gate" in sql:
                result=self.state
            elif "SELECT phase,status" in sql:
                result=self.row
            else:
                result=(True,)
            record.fetchone.return_value=result
            return record
        self.db.execute.side_effect=query

    def test_single_task_per_hour_and_version_after_restart(self):
        status,mark=auto.tick(self.db)
        self.assertEqual(status,"queued")
        self.assertEqual(auto.tick(self.db,mark),("unchanged",mark))
        self.audit.assert_called_once()
        self.assertEqual(self.seal.call_count,2)
        self.guard.assert_called_once()
        self.send.assert_called_once()
        task=self.send.call_args.args[1]
        self.assertEqual((task.store_id,task.endpoint,task.report_date,task.phase,task.slot),
                         (SCOPE[0],PERFORMANCE,DAY,"intraday",auto._slot(NOW)))
        self.state=(False,True,False,False,False)
        self.assertEqual(auto.tick(self.db),("already_requested",mark))
        self.send.assert_called_once()

    def test_later_or_inflight_work_and_cooldowns_do_not_create_requests(self):
        for i,stop in enumerate(("paused","already_requested","busy","superseded","superseded")):
            self.state=tuple(k==i for k in range(5))
            self.assertEqual(auto.tick(self.db)[0],stop)
        self.capacity.assert_not_called()
        self.send.assert_not_called()

    def test_same_release_new_report_is_rechecked(self):
        for status,reason in (("matched",None),("mismatch","report_not_newer")):
            self.audit.return_value=dict(PROOF,status=status,reason=reason)
            with patch.object(auto,"_regular",return_value=False):
                result,remembered=auto.tick(self.db)
            with patch.object(auto,"_same_reports",side_effect=[True,False]):
                self.audit.return_value=PROOF
                self.assertEqual(auto.tick(self.db,remembered)[0],"unchanged")
                self.assertEqual(auto.tick(self.db,remembered)[0],"queued")

    def test_pair_identity_and_tied_stamp(self):
        stamp=PIN["sp"]["last_seen"]
        self.db.execute.side_effect=None
        self.db.execute.return_value.fetchall.side_effect=[
            [("sp",stamp)],[("brand",stamp)],[("sp",stamp)],[("other",stamp)],
            [("sp",stamp),("duplicate",stamp)],[]]
        for result in (True,False,False,False):
            self.assertEqual(auto._same_reports(self.db,SCOPE,DAY,PIN),result)

    def test_only_routine_batch_may_trigger_even_if_ad_report_arrived_first(self):
        self.audit.return_value=dict(PROOF,reason="report_not_newer")
        with patch.object(auto,"_regular",return_value=False):
            self.assertEqual(auto.tick(self.db)[0],"still_different")
        with patch.object(auto,"_regular",side_effect=[True,False]):
            self.assertEqual(auto.tick(self.db)[0],"changed")
        self.send.assert_not_called()
        with patch.object(auto,"_regular",return_value=True):
            self.assertEqual(auto.tick(self.db)[0],"queued")
        self.send.assert_called_once()

    def test_wait_on_incomplete_stale_or_freshly_rechecked_product(self):
        for status,reason,expected in (("matched",None,"matched"),("waiting","incomplete_reports","waiting"),
                ("waiting","hour_changed","waiting")):
            self.audit.return_value=dict(PROOF,status=status,reason=reason)
            self.assertEqual(auto.tick(self.db)[0],expected)
        self.clock.return_value=NOW.replace(minute=59)
        self.audit.reset_mock()
        self.assertEqual(auto.tick(self.db)[0],"waiting")
        self.audit.assert_not_called()
        self.send.assert_not_called()

    def test_scope_release_or_ad_batch_change_aborts_without_request(self):
        with patch.object(auto,"current",side_effect=[CTX,dict(CTX,release_id=553)]):
            self.assertEqual(auto.tick(self.db)[0],"changed")
        self.seal.side_effect=lambda *a:dict(PIN["sp"],capture_id="different")
        self.assertEqual(auto.tick(self.db)[0],"changed")
        for altered in (dict(CTX,stage="verified"),dict(CTX,intraday=False),dict(CTX,sid=41)):
            with self.assertRaises(InvalidEvidence):
                auto._submit(self.db,altered,SCOPE,NOW,PROOF)
        self.send.assert_not_called()

    def test_after_enqueue_rollover_or_corrupt_readback_aborts_transaction(self):
        self.clock.side_effect=[NOW,NOW,NOW+timedelta(hours=1)]
        with self.assertRaisesRegex(InvalidEvidence,"refresh_hour_changed"):
            auto.tick(self.db)
        self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)
        self.clock.side_effect=None
        self.row=None
        with self.assertRaisesRegex(InvalidEvidence,"invalid_refresh_readback"):
            auto.tick(self.db)

    def test_late_clock_or_queued_elsewhere_never_reports_success(self):
        self.clock.side_effect=[NOW,NOW+timedelta(hours=1)]
        self.assertEqual(auto.tick(self.db)[0],"changed")
        self.send.assert_not_called()
        self.clock.side_effect=None
        self.send.side_effect=None
        self.send.return_value="pending-manual"
        self.assertEqual(auto.tick(self.db)[0],"busy")

    def test_non_idle_connection_or_database_below_reserve_is_not_used(self):
        self.db.info.transaction_status=TransactionStatus.INTRANS
        with self.assertRaises(InvalidEvidence):
            auto.tick(self.db)
        self.db.info.transaction_status=TransactionStatus.IDLE
        self.capacity.side_effect=InvalidEvidence("recheck_capacity")
        with self.assertRaisesRegex(InvalidEvidence,"recheck_capacity"):
            auto.tick(self.db)
        self.send.assert_not_called()
