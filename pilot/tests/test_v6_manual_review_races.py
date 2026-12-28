"""Expiry, publication rollover and queue isolation. No provider communication."""
from contextlib import nullcontext
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import MagicMock, patch

from psycopg import DataError, IntegrityError

import v6_manual_review_worker as worker
import v6_manual_review_store as store
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical, digest


NOW=datetime(2026,12,21,18,14,tzinfo=PT)
TODAY=NOW.date()
DAY=TODAY-timedelta(days=18)
SCOPE=("GOTONOVO-US",42,"912")
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],last=TODAY,release_id=1000000132,
         scope_id=digest("scope"),batches={DAY:digest("stable"),TODAY:digest("old tail")})
JOB=dict(job_id=digest("job"),store_id=SCOPE[0],sid=SCOPE[1],scope_id=CTX["scope_id"],
         username="admin",created_at=NOW-timedelta(hours=1),expires_at=NOW+timedelta(hours=24),
         first_day=DAY,last_day=DAY,parent_asin=None,child_asin="B0QA000016",
         base_release_id=CTX["release_id"],state="running")
CONFIRMED=dict(JOB,state="confirmed",token=digest("sealed preview"))


class WorkerRaces(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.enterContext(patch.object(worker,"_guard",return_value=nullcontext()))
        self.enterContext(patch.object(worker.job,"bound",return_value=SCOPE))
        self.enterContext(patch.object(worker.cap,"_capacity"))
        self.head=self.enterContext(patch.object(worker.pub,"head",return_value=CTX))
        self.clock=self.enterContext(patch.object(store,"_time",return_value=NOW))
        self.load=self.enterContext(patch.object(store,"_load",return_value=CONFIRMED))

    def test_read_the_new_head_after_both_locks(self):
        fresh=dict(CTX,release_id=CTX["release_id"]+1,
                   batches={**CTX["batches"],TODAY:digest("new tail")})
        locks=[]
        def acquire(sql,params):
            self.assertIn("pg_try_advisory_xact_lock",sql)
            locks.append(params[0])
            cursor=MagicMock()
            cursor.fetchone.return_value=(True,)
            return cursor
        self.db.execute.side_effect=acquire
        def latest(db,ctx):
            self.assertEqual(locks,["v6:preview-daemon:"+SCOPE[0],worker.pub.LOCK])
            return fresh
        self.head.side_effect=latest
        with patch.object(worker,"_publish",return_value=123) as publish:
            self.assertEqual(worker._round(self.db,SCOPE,CTX,CONFIRMED),dict(status="applied",release_id=123))
            publish.assert_called_once_with(self.db,SCOPE,fresh,CONFIRMED)
            self.load.assert_called_once_with(self.db,fresh,"admin",JOB["job_id"],lock=True)

    def test_busy_lock_cannot_start_a_publish_or_reuse_an_earlier_head(self):
        self.db.execute.return_value.fetchone.side_effect=[(True,),(False,)]
        with self.assertRaisesRegex(InvalidEvidence,"manual_review_busy"):
            worker._round(self.db,SCOPE,CTX,CONFIRMED)
        self.head.assert_not_called()
        self.load.assert_not_called()

    def test_old_tail_waits_after_midnight_until_the_first_new_release(self):
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.clock.return_value=NOW+timedelta(hours=7)
        with patch.object(store,"validate_approval") as approve, self.assertRaisesRegex(
                worker.job._Deferred,"awaiting_focus_release"):
            worker._round(self.db,SCOPE,CTX,CONFIRMED)
        approve.assert_not_called()

    def test_rollover_and_expiry_during_projection_abort_before_creating_manifest(self):
        for later,error in ((NOW+timedelta(hours=6),worker.job._Deferred),
                            (JOB["expires_at"],InvalidEvidence)):
            with self.subTest(later=later):
                self.clock.side_effect=[NOW,later]
                with patch.object(store,"validate_approval",return_value=[(DAY,"before","sha","new",{},NOW)]), \
                     patch.object(worker,"_project"),patch.object(worker,"_new_manifest") as insert, \
                     self.assertRaises(error):
                    worker._publish(self.db,SCOPE,CTX,CONFIRMED)
                insert.assert_not_called()

    def running(self):
        self.enterContext(patch.object(worker.cap,"_clock",return_value=NOW))
        self.load.return_value=JOB
        self.window=self.enterContext(patch.object(worker.job,"_Round")).return_value
        self.window._clock.return_value=NOW
        self.enterContext(patch.object(worker.primary,"session",return_value=nullcontext()))
        self.reader=self.enterContext(patch.object(worker.primary,"current_primary")).return_value
        self.save=self.enterContext(patch.object(worker,"_save_day"))
        self.db.execute.return_value.fetchone.return_value=("running",True,True)

    def test_expired_before_rpc_or_during_scheduler_wait(self):
        self.running()
        self.clock.return_value=JOB["expires_at"]
        with self.assertRaisesRegex(InvalidEvidence,"manual_review_expired"):
            worker._round(self.db,SCOPE,CTX,JOB)
        self.clock.return_value=NOW
        self.db.execute.return_value.fetchone.return_value=("running",False,True)
        with self.assertRaisesRegex(InvalidEvidence,"manual_review_expired"):
            worker._round(self.db,SCOPE,CTX,JOB)
        self.reader.read_manual.assert_not_called()
        self.save.assert_not_called()

    def test_never_request_the_day_that_aged_out_of_the_year(self):
        self.running()
        day=TODAY-timedelta(days=366)
        item=dict(JOB,first_day=day,last_day=day)
        with self.assertRaisesRegex(InvalidEvidence,"manual_review_window"):
            worker._round(self.db,SCOPE,CTX,item)
        self.reader.read_manual.assert_not_called()
        self.save.assert_not_called()

    def test_check_expiry_and_revocation_before_every_transport_retry(self):
        self.running()
        def retry(sid,day,guard,**selection):
            guard()
            self.fail("stopped retry reached provider")
        self.reader.read_manual.side_effect=retry
        for last,error,reason in ((("running",False,True),InvalidEvidence,"manual_review_expired"),
                                  (("running",True,False),InvalidEvidence,"admin_required"),
                                  (("cancelled",True,True),worker.job._Deferred,"manual_review_stopped")):
            self.db.execute.return_value.fetchone.side_effect=[("running",True,True),last]
            with self.subTest(last=last),self.assertRaisesRegex(error,reason):
                worker._round(self.db,SCOPE,CTX,JOB)
        self.save.assert_not_called()

    def test_expiry_or_cancel_between_response_and_row_lock_leaves_no_day(self):
        self.running()
        self.reader.read_manual.return_value=({},b"not-replayed")
        self.clock.side_effect=[NOW,JOB["expires_at"]]
        with self.assertRaisesRegex(InvalidEvidence,"manual_review_expired"):
            worker._round(self.db,SCOPE,CTX,JOB)
        self.clock.side_effect=None
        self.load.side_effect=[JOB,dict(JOB,state="cancelled")]
        self.assertEqual(worker._round(self.db,SCOPE,CTX,JOB),{"status":"cancelled"})
        self.save.assert_not_called()

    def test_deterministic_row_error_is_scoped_and_transient_deferral_preserves_job(self):
        self.enterContext(patch.object(worker.cap,"_service"))
        self.enterContext(patch.object(worker.cap,"_context",return_value=CTX))
        self.enterContext(patch.object(worker,"_next",return_value=JOB))
        fail=self.enterContext(patch.object(worker,"_fail",return_value="failed"))
        for exc in (DataError("hidden values"),IntegrityError("hidden values")):
            with self.subTest(type=type(exc)),patch.object(worker,"_round",side_effect=exc):
                self.assertEqual(worker.run(self.db),dict(status="failed",reason="verification_failed"))
                fail.assert_called_once_with(self.db,JOB["job_id"],"verification_failed")
                fail.reset_mock()
        for exc in (worker.job._Deferred("awaiting_focus_release"),InvalidEvidence("manual_review_busy")):
            with patch.object(worker,"_round",side_effect=exc):
                self.assertEqual(worker.run(self.db),dict(status="deferred"))
                fail.assert_not_called()

    def test_bad_queue_row_rollback_does_not_hold_the_next_job(self):
        other=dict(JOB,job_id=digest("second"))
        bad=JOB["job_id"]
        self.db.execute.return_value.fetchone.side_effect=[
            (bad,"admin","queued"),(1,),("failed",),
            (other["job_id"],"admin","running"),(1,)]
        self.load.side_effect=[InvalidEvidence("bad_row"),other]
        self.assertIsNone(worker._next(self.db,CTX))
        self.assertIs(worker._next(self.db,CTX),other)
        status_writes=[c.args[1] for c in self.db.execute.call_args_list
                       if "RETURNING state" in c.args[0]]
        self.assertEqual(status_writes,[("verification_failed",bad)])

    def test_expiry_during_preview_signing_stops_the_transition(self):
        self.clock.return_value=JOB["expires_at"]
        with patch.object(store,"_dates",return_value=[]),patch.object(store,"signature"), \
                self.assertRaisesRegex(InvalidEvidence,"manual_review_expired"):
            worker._seal(self.db,JOB)
        self.db.execute.assert_not_called()


class IsolatedRaces(TestCase):
    def test_confirmed_review_survives_a_new_hourly_head_and_updates_only_its_own_child(self):
        # The fixture will run only in an empty local test_* database. No
        # patching of the real manifest, approval, job DML or product views.
        import test_v6_manual_review_worker as fixture
        case=fixture.ManualRound()
        self.addCleanup(case.doCleanups)
        case.setUp()
        db,ctx,scope,day=case.db,case.ctx,case.scope,case.day
        child=fixture.demo.PAIRS[0][1]
        selection=dict(parent=None,child=child)
        key=store.create(db,ctx,"admin",first=day,last=day,**selection)["job_id"]
        item=worker._next(db,ctx)
        params=worker.api.manual_query(scope[1],day,**selection)
        row=next(x for x in fixture.wire.document()["data"]["list"] if x["asins"][0]["asin"]==child)
        row["sids"]=[scope[1]]
        for name in ("asins","parent_asins","price_list"):
            for x in row[name]:
                if "sid" in x:x["sid"]=scope[1]
        raw=canonical(dict(code=0,data=dict(list=[row],total=1))).encode()
        worker._save_day(db,scope,ctx,item,day,store._time(db),params,raw)
        worker._seal(db,item)
        preview=store.get(db,ctx,"admin",key)
        store.confirm(db,ctx,"admin",key,preview["token"])
        ready=worker._next(db,ctx)
        fresh={**ctx["batches"],ctx["last"]:digest("next hour")}
        newer=worker._new_manifest(db,ctx,fresh)
        with patch.object(worker.job,"bound",return_value=scope),patch.object(worker.cap,"_capacity"):
            result=worker._round(db,scope,ctx,ready)
        self.assertEqual(result["status"],"applied")
        after=worker.pub.head(db,ctx)
        self.assertGreater(after["release_id"],newer)
        self.assertEqual([d for d,k in fresh.items() if after["batches"][d]!=k],[day])
        self.assertEqual(set(worker.compare(worker._rows(db,ctx,day),worker._rows(db,after,day))),{child})
        self.assertEqual(store.get(db,after,"admin",key)["state"],"applied")
        db.execute("SET CONSTRAINTS ALL IMMEDIATE")
