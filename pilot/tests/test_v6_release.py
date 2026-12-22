"""PG publication fences, immutable controls, joinable refresh and failure behavior."""
from contextlib import nullcontext
from datetime import date, timedelta
import os
import unittest
from unittest.mock import MagicMock, patch

import httpx
from test_v6_store import DSN, STORE, SID, item, page
from v6_metrics import PT, PERFORMANCE, InvalidEvidence
from v6_store import connect, install, ingest
from v6_reconcile import compare_repeated_day
from v6_release import product_scope, append, head, manifest_hash, install as install_release
import v6_context
import v6_queue as queue
import v6_transport as transport
import v6_worker as worker


class Transport(unittest.TestCase):
    def test_reject_unexpected_routes_before_network(self):
        with transport.ReadTransport() as instance:
            for method,url in [("GET","https://openapi.lingxing.com"+PERFORMANCE),
                               ("POST","http://openapi.lingxing.com"+PERFORMANCE),
                               ("POST","https://openapi.lingxing.com/not-a-read"),
                               ("POST","https://invalid.example"+PERFORMANCE)]:
                with self.assertRaisesRegex(InvalidEvidence,"unexpected_network_destination"):
                    instance.handle_request(httpx.Request(method,url))

    def test_no_implicit_network_fallback(self):
        for mode,settings in [("direct",{}), ("relay",None), ("unknown",None)]:
            with self.assertRaisesRegex(InvalidEvidence,"missing_explicit_connector"):
                with transport.api_session(mode,"127.0.0.1",SID,relay=settings):
                    self.fail()
        with patch.dict(os.environ,{k:"" for k in transport.OPENAPI_ENV_KEYS}):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_api_account"):
                with transport.api_session("direct","127.0.0.1",SID):
                    self.fail()

    def test_failed_lease_never_combines_offsets(self):
        lease=MagicMock(page=1,total=12,offset=4)
        with self.assertRaises(queue.PageDrift):
            worker.resume_or_capture(None,lease,None,None,SID)
        self.assertEqual(worker.failure_code(TimeoutError(),"capture"),"network")
        self.assertEqual(worker.failure_code(queue.PageDrift(),"write"),"pagination_drift")
        self.assertEqual(worker.failure_code(InvalidEvidence("duplicate_product"),"capture"),"pagination_drift")

    def test_manifest_independent_of_dict_order_and_bound_to_stage(self):
        values={date(2026,1,1):"A",date(2026,1,2):"B"}
        stamp=manifest_hash("preview",STORE,"key",values)
        self.assertEqual(stamp,manifest_hash("preview",STORE,"key",dict(reversed(list(values.items())))))
        self.assertNotEqual(stamp,manifest_hash("verified",STORE,"key",values))


@unittest.skipUnless(DSN,"requires isolated PG")
class Publish(unittest.TestCase):
    def setUp(self):
        self.db=db=connect(DSN)
        self.addCleanup(db.close)
        self.enterContext(db.transaction(force_rollback=True))
        self.enterContext(patch.dict(os.environ,{"RUIYI_STORAGE_BACKEND":"v6_pg",
                          "RUIYI_V6_STORE":STORE,"RUIYI_V6_STAGE":"preview"}))
        install(db,STORE,SID)
        queue.install(db)
        install_release(db)
        worker.install(db)
        self.ctx=v6_context.binding(db)
        self.scope=product_scope(SID)
        self.now=db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT)
        self.current=self.now.date()
        self.day=self.current-timedelta(days=2)

    def batch(self,day,age,value):
        observed=self.now-timedelta(seconds=age)
        row={**item("B123456789"),"amount":value}
        return ingest(self.db,STORE,SID,[page([row],day=str(day),at=observed.isoformat())])["batch"]

    def verified(self,day,age=100,amount="7.00"):
        left=self.batch(day,age+1,amount)
        right=self.batch(day,age,amount)
        self.assertEqual(compare_repeated_day(self.db,STORE,left,right)["outcome"],"matched")
        return right

    def publish(self,day,key):
        return append(self.db,STORE,self.scope,{day:key})

    def test_control_cannot_be_borrowed_for_newer_capture(self):
        old=self.verified(self.day)
        first=self.publish(self.day,old)
        new=self.batch(self.day,80,"8")
        self.assertEqual(compare_repeated_day(self.db,STORE,old,new)["outcome"],"different")
        with self.assertRaisesRegex(InvalidEvidence,"missing_exact_control"):
            self.publish(self.day,new)
        self.assertEqual(head(self.db,STORE,self.scope),first)
        with self.assertRaisesRegex(InvalidEvidence,"unowned_publication"):
            append(self.db,STORE,self.scope,{self.day:new},stage="verified")

    def test_newer_failed_recheck_prevents_reusing_a_stale_pass(self):
        old=self.verified(self.day)
        other=self.batch(self.day,80,"9")
        self.assertEqual(compare_repeated_day(self.db,STORE,old,other)["outcome"],"different")
        with self.assertRaisesRegex(InvalidEvidence,"missing_exact_control"):
            self.publish(self.day,old)
        self.assertIsNone(head(self.db,STORE,self.scope))

    def test_immutable_revisions_and_date_gaps(self):
        old=self.verified(self.day)
        first=self.publish(self.day,old)
        new=self.verified(self.day,80,"9")
        last=self.publish(self.day,new)
        self.assertEqual(self.publish(self.day,new),last)
        self.assertEqual(v6_context.current(self.db,release_id=first["release_id"])["batches"],{self.day:old})
        self.assertEqual(v6_context.current(self.db)["batches"],{self.day:new})
        self.assertEqual(self.db.execute("""SELECT difference_count,changes->0->>'field',cause
            FROM v6.sys_revision WHERE release_id=%s""",(last["release_id"],)).fetchone(),
            (1,"amount","upstream_change_unconfirmed"))
        with self.assertRaisesRegex(InvalidEvidence,"stale_batch"):
            self.publish(self.day,old)
        with self.assertRaisesRegex(InvalidEvidence,"nonconsecutive_days"):
            self.publish(self.current,new)
        with self.assertRaisesRegex(InvalidEvidence,"store_not_authorized"):
            v6_context.current(self.db,"Other")
        self.db.execute("UPDATE v6.sys_release SET manifest_sha256=repeat('b',64) WHERE release_id=%s",
                        (last["release_id"],))
        with self.assertRaisesRegex(InvalidEvidence,"invalid_manifest"):
            v6_context.current(self.db)

    def test_join_and_failure_preserve_previous_capture(self):
        previous=self.publish(self.day,self.verified(self.day))
        key=worker.request_refresh(self.db,self.ctx)
        self.assertEqual(key,worker.request_refresh(self.db,self.ctx))
        before=worker.readback(self.db,self.ctx,key)
        with patch.object(worker,"api_session",side_effect=TimeoutError()):
            result=worker.run_once(self.db,self.ctx,task=key,connector="relay",egress="unused")
        self.assertEqual(result["status"],"retry")
        self.assertEqual(result["reason"],"network")
        self.assertEqual(before["last_success"],result["last_success"])
        self.assertEqual(result["release"],previous["release_id"])

    def test_successful_close_control_and_repeat_do_not_duplicate(self):
        yesterday=self.current-timedelta(days=1)
        job,=queue.plan(STORE,PERFORMANCE,self.scope,self.now,include_today=False,history_days=1)
        key=queue.enqueue(self.db,job)
        def provide(*args,**kwargs):
            now=self.db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT)
            yield page([item("B123456789")],day=str(yesterday),at=now.isoformat())
        with patch.object(worker,"api_session",return_value=nullcontext(MagicMock())), \
                patch.object(worker,"stream",side_effect=provide):
            result=worker.run_once(self.db,self.ctx,task=key,connector="relay",egress="unused")
            self.assertEqual(result["status"],"checked",result)
            self.assertEqual(result["last_closed"],str(yesterday))
            self.assertEqual(result["new_batch"],result["visible_batch"])
            self.assertEqual(self.db.execute("SELECT count(*) FROM v6.sys_product_inflight").fetchone()[0],0)
            again=worker.run_once(self.db,self.ctx,task=key,connector="relay",egress="unused")
            self.assertTrue(again["reused"])
            self.assertEqual(again["release"],result["release"])
