"""No upstream requests. The optional PG case uses a rollback-only fixture."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, timedelta
import gzip
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import httpx

from test_v6_store import SID, item, page
import test_v6_local_close as rollover
from v6_metrics import ADDITIVE, PT, InvalidEvidence, bounds
import v6_queue as queue
import v6_worker as worker

ENV={"RUIYI_V6_RECENT_DAYS":"3"}
DAY=date(2026,11,1)
START, MIDNIGHT=bounds(DAY)
NOW=MIDNIGHT-timedelta(seconds=1)
CTX=rollover.CTX


def lease(age=1):
    task=rollover.task(DAY,age)
    return queue.Lease(**vars(task),lease_id="lease",lease_until=MIDNIGHT+timedelta(seconds=90),
                       attempt=1,run_id="run1",page=0,offset=0,total=None)


def sample(rows,age=1):
    return page(rows,day=str(DAY-timedelta(days=age)),at=NOW.isoformat())


def placeholder():
    return {**item("-"),**dict.fromkeys(ADDITIVE,0)}


class WorkerRollover(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,ENV))
        self.db=MagicMock()
        self.db.execute.return_value.fetchone.return_value=(NOW,)
        self.lease=lease(2)
        self.claim=self.enterContext(patch.object(queue,"claim",return_value=self.lease))
        self.owner=self.enterContext(patch.object(queue,"assert_owner"))
        self.renew=self.enterContext(patch.object(queue,"renew"))
        self.reserve=self.enterContext(patch.object(queue,"reserve",return_value=0))
        self.failure=self.enterContext(patch.object(queue,"fail"))
        self.enterContext(patch("v6_local_close.validate_schedule"))
        self.api=MagicMock()

        def session(*args,permit,**kwargs):
            self.permit=permit
            return nullcontext(self.api)
        self.session=self.enterContext(patch.object(worker,"api_session",side_effect=session))
        self.readback=self.enterContext(patch.object(worker,"readback",return_value={"status":"fixture"}))
        self.save=self.enterContext(patch.object(worker,"ingest",return_value={
            "state":"checked","scope":CTX["scope_id"],"batch":"new"}))
        self.publish=self.enterContext(patch.object(worker,"append"))
        self.network=self.enterContext(patch.object(worker,"stream",side_effect=AssertionError("unexpected request")))

    def execute(self):
        return worker.run_once(self.db,CTX,connector="relay",egress="test")

    def staged(self,rows,age):
        src=sample(rows,age)
        saved=replace(lease(age),page=1,total=len(rows),offset=len(rows))
        self.claim.return_value=saved
        self.db.execute.return_value.fetchall.return_value=[(src.meta,gzip.compress(src.body))]
        return saved

    def test_complete_zero_and_placeholder_retries_reset_instead_of_publishing(self):
        for age in (0,1,2):
            for rows in ([],[placeholder()]):
                with self.subTest(age=age,n=len(rows)):
                    old=self.staged(rows,age)
                    self.assertEqual(self.execute()["failed_at"],"capture")
                    self.failure.assert_called_once_with(self.db,old,"incomplete",restart_pages=True)
                    self.failure.reset_mock()
        self.network.assert_not_called()
        self.save.assert_not_called()
        self.publish.assert_not_called()
        self.assertFalse(any("DELETE" in call.args[0] for call in self.db.execute.call_args_list))

    def test_actual_product_with_zero_metrics_resumes_the_valid_checkpoint(self):
        valid={**item("B123456789"),**dict.fromkeys(ADDITIVE,0)}
        old=self.staged([placeholder(),valid],2)
        self.execute()
        self.network.assert_not_called()
        self.assertEqual(self.save.call_args.args[-1][0].data[1],valid)
        self.publish.assert_called_once_with(self.db,CTX["store_id"],CTX["scope_id"],
                                             {old.report_date:"new"},lease=old,stage="preview")
        self.failure.assert_not_called()

    def test_old_mode_keeps_its_complete_checkpoint_semantics(self):
        with patch.dict(os.environ,RUIYI_V6_RECENT_DAYS=""):
            for rows in ([],[placeholder()]):
                saved=self.staged(rows,0)
                restored=worker.resume_or_capture(self.db,saved,self.api,"",SID)
                self.assertEqual(restored[0].data,rows)
            self.network.assert_not_called()

    def test_stale_slot_never_reaches_a_transport(self):
        self.db.execute.return_value.fetchone.return_value=(MIDNIGHT,)
        self.execute()
        self.session.assert_not_called()
        self.failure.assert_called_once_with(self.db,self.lease,"day_closed",max_attempts=1)
        self.publish.assert_not_called()

    def test_retry_after_midnight_may_not_send_a_second_page(self):
        calls=[]
        def send(*args):
            self.permit()
            calls.append(1)
            self.db.execute.return_value.fetchone.return_value=(MIDNIGHT,)
            self.permit()
            calls.append(2)
        self.network.side_effect=send
        self.execute()
        self.assertEqual(calls,[1])
        self.reserve.assert_called_once()
        self.failure.assert_called_once_with(self.db,self.lease,"day_closed",max_attempts=1)
        self.save.assert_not_called()
        self.publish.assert_not_called()

    def test_midnight_during_connector_prevents_authentication(self):
        def open_relay(*args,**kwargs):
            self.db.execute.return_value.fetchone.return_value=(MIDNIGHT,)
            return nullcontext(self.api)
        self.session.side_effect=open_relay
        self.execute()
        self.api.authenticate.assert_not_called()
        self.failure.assert_called_once_with(self.db,self.lease,"day_closed",max_attempts=1)

    def test_late_response_cannot_enter_fact_tables(self):
        def receive(*args):
            self.db.execute.return_value.fetchone.return_value=(MIDNIGHT,)
            return [sample([item("B123456789")],2)]
        with patch.object(worker,"resume_or_capture",side_effect=receive):
            self.execute()
        self.save.assert_not_called()
        self.publish.assert_not_called()
        self.failure.assert_called_once_with(self.db,self.lease,"day_closed",max_attempts=1)

    def test_publish_date_change_must_not_leave_a_stale_retry(self):
        self.publish.side_effect=InvalidEvidence("date_changed_before_commit")
        with patch.object(worker,"resume_or_capture",return_value=[sample([item("B123456789")],2)]):
            self.execute()
        self.failure.assert_called_once_with(self.db,self.lease,"day_closed",max_attempts=1)
        self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)

    def test_timeout_cannot_keep_an_expired_manual_slot_retrying(self):
        def timeout(*args):
            self.db.execute.return_value.fetchone.return_value=(MIDNIGHT,)
            raise TimeoutError()
        with patch.object(worker,"resume_or_capture",side_effect=timeout):
            self.execute()
        self.failure.assert_called_once_with(self.db,self.lease,"day_closed",max_attempts=1)
        self.save.assert_not_called()

    def test_rollover_does_not_suppress_endpoint_rate_cooldown(self):
        def limited(*args):
            self.db.execute.return_value.fetchone.return_value=(MIDNIGHT,)
            raise worker.RateLimitError("limited")
        with patch.object(worker,"resume_or_capture",side_effect=limited):
            self.execute()
        self.failure.assert_called_once_with(self.db,self.lease,"rate_limit")
        self.publish.assert_not_called()

    def test_request_budget_lock_crosses_midnight(self):
        def after_wait(*args,**kwargs):
            self.db.execute.return_value.fetchone.return_value=(MIDNIGHT,)
            return 0
        self.reserve.side_effect=after_wait
        def send(*args):
            self.permit()
            self.fail("post must be blocked after the lock wait")
        self.network.side_effect=send
        self.execute()
        self.failure.assert_called_once_with(self.db,self.lease,"day_closed",max_attempts=1)
        self.publish.assert_not_called()

    def test_token_retry_uses_the_same_clock_and_cleans_up_hook(self):
        sent=[]
        def exchange(request):
            sent.append(request.url.path)
            self.db.execute.return_value.fetchone.return_value=(MIDNIGHT,)
            return httpx.Response(429)
        with httpx.Client(transport=httpx.MockTransport(exchange)) as client:
            def authenticate():
                for _ in range(2):
                    client.post("https://example.invalid"+worker.TOKEN_PATH)
            self.api=SimpleNamespace(transport=client,authenticate=authenticate)
            self.assertEqual(self.execute()["failed_at"],"auth")
            self.assertEqual(sent,[worker.TOKEN_PATH])
            self.assertEqual(client.event_hooks["request"],[])
        self.failure.assert_called_once_with(self.db,self.lease,"day_closed",max_attempts=1)
        self.reserve.assert_not_called()
        self.publish.assert_not_called()

    def test_midnight_during_final_cleanup_rolls_back_new_release(self):
        def execute(sql,*args):
            if "DELETE FROM v6.sys_product_inflight" in sql:
                self.db.execute.return_value.fetchone.return_value=(MIDNIGHT,)
            return self.db.execute.return_value
        self.db.execute.side_effect=execute
        with patch.object(worker,"resume_or_capture",return_value=[sample([item("B123456789")],2)]):
            self.assertEqual(self.execute()["failed_at"],"publish")
        self.publish.assert_called_once()
        self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)
        self.failure.assert_called_once_with(self.db,self.lease,"day_closed",max_attempts=1)


class RetryCursor(unittest.TestCase):
    def test_reset_has_its_own_run_and_preserves_other_retry_types(self):
        db=MagicMock()
        for reset in (True,False):
            with patch.object(queue,"_owner"),patch.object(queue,"_update") as update:
                self.assertEqual(queue.fail(db,lease(),"incomplete",restart_pages=reset),"retry")
                changed=update.call_args.args[2]
                self.assertEqual("run_id=gen_random_uuid()" in changed,reset)
                self.assertEqual("page_no=0,next_offset=0,expected_rows=NULL" in changed,reset)
                self.assertEqual(update.call_args.args[3],("retry","incomplete",5))
        for reason,task in (("auth",lease()),("incomplete",replace(lease(),endpoint="/other"))):
            with self.assertRaisesRegex(ValueError,"invalid_page_restart"):
                queue.fail(db,task,reason,restart_pages=True)


class EmptyFirstCapture(rollover._LocalFixture):
    def test_empty_then_placeholder_then_success_one_new_release_and_three_receipts(self):
        db=self.db
        worker.install(db)
        task=rollover.task(self.today)
        key=queue.enqueue(db,task)
        bodies=[]
        def fetch(*args):
            self.assertEqual(args[3:5],(self.today,self.today))
            rows=([],[placeholder()],[item("B123456789")])[len(bodies)]
            at=db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT)
            p=page(rows,day=str(self.today),at=at.isoformat())
            bodies.append(p.body)
            yield p
        def run():
            return worker.run_once(db,CTX,task=key,connector="relay",egress="unused")
        with patch.object(worker,"api_session",return_value=nullcontext(MagicMock())), \
                patch.object(worker,"stream",side_effect=fetch):
            for _ in range(2):
                result=run()
                self.assertEqual((result["status"],result["reason"]),("retry","incomplete"))
                self.assertEqual(result["release"],self.before["release_id"])
                self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_batch").fetchone(),(3,))
                checkpoint=db.execute("""UPDATE v6.sys_capture_checkpoint
                      SET not_before=clock_timestamp()-interval '1 second' WHERE store_id=%s AND task_key=%s
                      RETURNING page_no,next_offset,expected_rows""",(task.store_id,key)).fetchone()
                self.assertEqual(checkpoint,(0,0,None))
            result=run()
            self.assertEqual(result["status"],"checked")
            self.assertEqual(result["last_closed"],str(self.yesterday))
            self.assertTrue(run()["reused"])
        self.assertEqual(len(bodies),3)
        self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_release").fetchone(),(2,))
        self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_batch").fetchone(),(4,))
        self.assertEqual(db.execute("SELECT count(DISTINCT run_id) FROM v6.sys_capture_page").fetchone(),(3,))
        retained=db.execute("SELECT body_gzip FROM v6.sys_product_inflight WHERE task_key=%s",(key,))
        self.assertCountEqual([gzip.decompress(r[0]) for r in retained],bodies[:2])
