"""Only synthetic queue and synthetic SDK; the normal lane executes end to end."""
from contextlib import contextmanager,nullcontext,redirect_stdout
from dataclasses import replace
from datetime import date,timedelta
import gzip
import hashlib
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

import v6_log_span_retry as retry
from v6_metrics import InvalidEvidence,bounds
from v6_store import canonical,digest


gaps,span,queue,fill,live=retry.gaps,retry.span,retry.queue,retry.fill,retry.live
STORE,SID,PROFILE=SCOPE=("GOTONOVO-US",42,"7234")
D=timedelta(days=1)
FIRST,LAST=date(2026,11,2),date(2026,11,8)
DAY=date(2026,12,20)
NOW=bounds(DAY)[0]+timedelta(hours=3,minutes=1)
CTX=dict(store_id=STORE,sid=SID,scope_id=digest("scope"),stage="preview",release_id=1123,
         first=DAY-365*D,last=DAY,published=NOW-timedelta(minutes=3),closed_through=DAY-D)
ROLE="negativeKeywords"
RUN="2ca28604-9d15-407f-a718-e623550eef30"
JOBS={j.operate_type:j for j in span.jobs(SID,PROFILE,FIRST,LAST)}
KEYS={role:span.task(CTX,job) for role,job in JOBS.items()}
TASK=KEYS[ROLE]
DONE=set(span.ROLES[:5])
RECEIPT=digest("validated batch")
SECOND=timedelta(seconds=1)


def prefix(job,rows,total,step=1000):
    result=[]
    progress=span._Progress()
    for offset in range(0,len(rows),step):
        data=rows[offset:offset+step]
        stamp=NOW-2*D-timedelta(minutes=2)+len(result)*3*SECOND
        request=job.request(1000,len(result)+1,offset,None)
        payload=dict(code=0,total=total,data=data)
        raw=canonical(payload).encode()
        blob=gzip.compress(raw,mtime=0)
        meta=retry.collect._receipt(job,request,stamp.isoformat(),progress,payload,raw,1000)
        result.append((len(result)+1,progress.count,total,digest(raw),stamp+SECOND,meta,blob,
                       hashlib.sha256(blob).digest()))
    return result


class Retry(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.info.transaction_status=retry.TransactionStatus.IDLE
        self.db.transaction.side_effect=self.tx
        self.db.execute.side_effect=self.query
        self.zero=True
        self.overlap=self.history=False
        self.status="failed"
        self.attempt=1
        self.run=RUN
        self.items=[]
        for day in gaps.backfill.days(FIRST,LAST):
            for job in gaps._jobs(1,SID,PROFILE,day):
                task=fill.task(CTX,job)
                self.items.append(fill.Item(job,task,"captured" if job.operate_type in DONE else "missing"))
        self.report=dict(storage="ready",total_scopes=49,unavailable_ids=[],unapproved_variants={},
                         plan_sha256=digest("preflight"))
        self.enterContext(patch.object(gaps,"connection",return_value=nullcontext((self.db,SCOPE))))
        self.enterContext(patch.object(gaps,"_session",return_value=(CTX,PROFILE)))
        self.enterContext(patch.object(span,"bound",return_value=SCOPE))
        self.enterContext(patch.object(live,"_now",return_value=NOW))
        self.enterContext(patch.object(retry.worker,"_now",return_value=NOW))
        self.enterContext(patch.object(live,"_authorize"))
        self.enterContext(patch.object(live.Policy,"guard"))
        self.lock=self.enterContext(patch.object(live,"_lock"))
        self.enterContext(patch.object(fill,"plan",return_value=(CTX,self.items,self.report)))
        self.options=self.enterContext(patch.object(gaps,"connection_options",return_value={}))
        self.enterContext(patch.object(queue,"status",side_effect=self.get_status))
        self.enqueue=self.enterContext(patch.object(queue,"enqueue",return_value=TASK.task_key))
        self.claim=self.enterContext(patch.object(queue,"claim",side_effect=self.take))
        self.enterContext(patch.object(queue,"renew"))
        self.reserve=self.enterContext(patch.object(queue,"reserve",return_value=0))
        self.failed_call=self.enterContext(patch.object(queue,"fail",side_effect=self.failed))
        self.stage=self.enterContext(patch.object(live,"_stage"))
        self.finish=self.enterContext(patch.object(retry.worker.WindowLane,"complete_impl",side_effect=self.finalize))
        self.enterContext(patch.object(retry.collect,"require_ad_host"))
        self.session=self.enterContext(patch.object(live,"api_session",side_effect=self.open_session))
        self.api=MagicMock()
        self.api.authenticate.return_value="synthetic"
        self.api.clock.return_value=NOW.timestamp()
        self.api.request.side_effect=lambda send,**kw:send()
        self.payload=dict(code=0,total=1,data=[dict(profile_id=int(PROFILE),campaign_id=11,ad_group_id=12,
              object_id=13,sponsored_type="sp",operate_type=ROLE,operate_time=str(FIRST)+" 04:18:25",
              function_name="WebPage",change_type="create",operate_before=[],
              operate_after=[dict(code="NAME",value="private campaign keyword")])])

    @contextmanager
    def tx(self):
        before=self.status,self.attempt
        level=self.db.info.transaction_status
        self.db.info.transaction_status=retry.TransactionStatus.INTRANS
        try:
            yield
        except BaseException:
            self.status,self.attempt=before
            raise
        finally:
            self.db.info.transaction_status=level

    def query(self,sql,args=()):
        c=MagicMock()
        if "SELECT q.task_key FROM v6.sys_capture_checkpoint" in sql:
            return [(TASK.task_key,)]
        if sql.startswith(retry.partial._FAILED):
            c.fetchall.return_value=[(RUN,NOW-2*D,len(self.prior),self.prior[-1][1],self.prior[-1][2])] \
                if self.status=="failed" and self.attempt==1 else []
        elif sql==retry.partial._PAGES:
            self.assertEqual(args,(STORE,TASK.task_key,RUN))
            return self.prior
        elif "SELECT used_at FROM v6.sys_capture_request" in sql:
            return [(p[4]-2*SECOND,) for p in self.prior]+[(NOW-2*D-SECOND,)]
        elif sql==retry.partial._RESTART:
            self.assertEqual((self.status,self.run),("failed",RUN))
            self.assertEqual(args[2],RUN)
            self.assertEqual(args[4:],(1,1,2))
            self.status,self.run="retry","new-run"
            c.fetchone.return_value=(self.run,)
        elif sql.startswith(retry._ZERO):
            self.assertEqual(args,(STORE,TASK.task_key,TASK.endpoint,TASK.scope_id,FIRST,TASK.slot))
            c.fetchall.return_value=[(self.run,NOW-2*D,NOW-D,1)] if self.zero and self.attempt==1 else []
        elif sql==retry._REOPEN:
            self.assertEqual(self.status,"failed")
            self.assertEqual(args[:3],(STORE,TASK.task_key,RUN))
            self.status="retry"
            c.rowcount=1
        elif "SELECT EXISTS" in sql:
            c.fetchone.return_value=(self.history if "v6.sys_batch" in sql else self.overlap,)
        elif "SELECT task_key FROM v6.sys_capture_checkpoint" in sql:
            return [(TASK.task_key,)]
        elif not sql.startswith("SET TRANSACTION"):
            self.fail_test("unexpected SQL")
        return c

    def fail_test(self,message):
        raise AssertionError(message)

    def get_status(self,db,shop,key):
        if key==TASK.task_key:
            prior=hasattr(self,"prior") and self.status=="failed" and self.attempt==1
            return dict(status=self.status,batch_id=RECEIPT if self.status=="captured" else None,
                        attempt=self.attempt,page=int(prior),offset=int(prior),total=2 if prior else None,
                        lease_until=None,not_before=NOW-D,
                        paused=False,gate_until=None,reason=None if self.status=="captured" else "validation")
        if key in {KEYS[r].task_key for r in DONE}:
            return dict(status="captured",batch_id=digest(key),attempt=1,page=1,offset=3,total=3)
        return None

    def take(self,db,worker,**kwargs):
        self.assertEqual((self.status,self.attempt),("retry",1))
        self.assertEqual(kwargs["task_key"],TASK.task_key)
        self.status,self.attempt="running",2
        return queue.Lease(STORE,TASK.endpoint,TASK.scope_id,FIRST,TASK.phase,TASK.slot,
                           "new",NOW+D,2,self.run,0,0,None)

    def open_session(self,**options):
        def post(url,**kwargs):
            self.assertEqual(kwargs["json"],JOBS[ROLE].request(1000,1,0,None))
            options["permit"]()
            return SimpleNamespace(content=canonical(self.payload).encode(),status_code=200)
        self.api.transport.post.side_effect=post
        return nullcontext(self.api)

    def failed(self,db,lease,reason,**kw):
        self.status="failed"
        return self.status

    def finalize(self,db,ctx,lease,job,pages):
        self.assertEqual((job,lease.attempt,lease.run_id),(JOBS[ROLE],2,"new-run" if hasattr(self,"prior") else RUN))
        self.status="captured"
        return dict(status="captured",scope="span",rows=len(pages[0].data),event_days=[str(FIRST)])

    def run_retry(self,pin=None):
        return retry.execute(FIRST,LAST,ROLE,120,5,pin=pin)

    def test_single_pinned_attempt_uses_live_lane_and_only_failed_role(self):
        plan=self.run_retry()
        self.assertEqual((plan["status"],plan["other_roles_retained"],plan["tasks"]),("planned",5,1))
        self.options.assert_not_called()
        self.lock.assert_not_called()
        self.enqueue.assert_not_called()
        result=self.run_retry(plan["plan_sha256"])
        self.assertEqual((result["status"],result["role"],result["requests"]),("finished",ROLE,1))
        self.assertEqual((self.status,self.attempt),("captured",2))
        self.enqueue.assert_called_once_with(self.db,TASK)
        self.lock.assert_called_once()
        self.claim.assert_called_once()
        self.reserve.assert_called_once()
        self.stage.assert_called_once()
        self.finish.assert_called_once()
        self.assertNotIn(RUN,canonical(result))
        self.assertNotIn("private",canonical(result))
        with self.assertRaisesRegex(InvalidEvidence,"unavailable_retry_task"):
            self.run_retry(plan["plan_sha256"])
        self.api.transport.post.assert_called_once()

    def test_rejected_claim_rolls_back_reopen(self):
        pin=self.run_retry()["plan_sha256"]
        self.claim.side_effect=lambda *a,**k:None
        self.assertEqual(self.run_retry(pin)["status"],"withheld")
        self.assertEqual((self.status,self.attempt),("failed",1))
        self.session.assert_not_called()

    def test_zero_proof_wrong_gate_mismatch_or_prior_data_cannot_start(self):
        for part in ("q.attempt=1","q.phase='manual'","q.last_error='validation'","q.status='failed'",
                     "q.expected_rows IS NULL","q.next_offset=0","q.page_no=0","q.last_batch IS NULL",
                     "v6.sys_capture_fence","v6.sys_capture_page","v6.sys_product_inflight","v6.sys_capture_gate"):
            self.assertIn(part,retry._ZERO)
        self.assertNotIn("run_id=",retry._REOPEN.split("WHERE")[0])
        for key,value in (("zero",False),("history",True),("overlap",True),("attempt",2)):
            with patch.object(self,key,value),self.assertRaises(InvalidEvidence):
                self.run_retry()
        with patch.object(live,"_now",return_value=NOW.replace(minute=6)),self.assertRaises(InvalidEvidence):
            self.run_retry(digest("invalid"))
        self.session.assert_not_called()
        self.claim.assert_not_called()

    def test_changed_run_stale_pin_or_partial_sibling_proof_are_rejected(self):
        pin=self.run_retry()["plan_sha256"]
        with patch.object(self,"run","other-run"),self.assertRaisesRegex(InvalidEvidence,"replan_required"):
            self.run_retry(pin)
        self.items[0]=replace(self.items[0],state="review_receipt")
        with self.assertRaisesRegex(InvalidEvidence,"unverified_window_batch"):
            self.run_retry(pin)
        self.claim.assert_not_called()
        self.options.assert_not_called()

    def test_operation_failure_carries_phase_and_code_only(self):
        self.payload["data"][0]["operate_time"]="2026-11-01 01:30:00"
        result=self.run_retry(self.run_retry()["plan_sha256"])
        self.assertEqual((result["phase"],result["reason"]),("operation","ambiguous_pacific_time"))
        self.assertEqual(result["diagnostic"],dict(phase="operation",code="ambiguous_pacific_time",page=1,role=ROLE))
        self.assertNotIn("private",canonical(result))
        self.stage.assert_not_called()
        self.failed_call.assert_called_once()
        with self.assertRaises(InvalidEvidence):
            self.run_retry()
        self.api.transport.post.assert_called_once()

    def test_fetch_and_pagination_are_distinct(self):
        def invalid(send,**opts):
            send()
            raise retry.collect.ProbeError("private response")
        self.payload["code"]=3001008
        self.api.request.side_effect=invalid
        result=self.run_retry(self.run_retry()["plan_sha256"])
        self.assertEqual((result["phase"],result["reason"]),("fetch","provider_3001008"))
        self.assertNotIn("private",canonical(result))
        self.stage.assert_not_called()

    def test_pagination_typing_and_diagnostics(self):
        self.payload["total"]=None
        result=self.run_retry(self.run_retry()["plan_sha256"])
        self.assertEqual((result["phase"],result["reason"]),("pagination","invalid_total"))
        self.assertNotIn("private",canonical(result))
        self.assertEqual(retry._reason(RuntimeError("private")),"unavailable")
        self.assertEqual(retry._reason(InvalidEvidence("provider_1234567890")),"unavailable")

    def prep_partial(self):
        self.prior=prefix(JOBS[ROLE],self.payload["data"],2)
        self.payload=dict(self.payload,total=2,data=[dict(self.payload["data"][0],object_id=15),
                                                   self.payload["data"][0]])
        return self.run_retry()

    def test_partial_restart_from_first_offset_previous_row_can_change_position(self):
        plan=self.prep_partial()
        self.assertTrue(plan["restart_from_first_page"])
        self.assertEqual((plan["prior_pages"],plan["prior_rows"],plan["expected_rows"]),(1,1,2))
        original=self.prior[0][6]
        result=self.run_retry(plan["plan_sha256"])
        self.assertEqual((result["status"],result["rows"],result["requests"]),("finished",2,1))
        self.assertEqual(self.prior[0][6],original)
        self.assertEqual(self.stage.call_args.args[1].run_id,"new-run")
        self.assertEqual(self.stage.call_args.args[2]["request"]["offset"],0)
        self.finish.assert_called_once()

    def test_disappearing_prefix_occurrence_prevents_publication(self):
        plan=self.prep_partial()
        self.payload["data"][1]=dict(self.payload["data"][1],object_id=111)
        result=self.run_retry(plan["plan_sha256"])
        self.assertEqual((result["status"],result["reason"]),("withheld","partial_events_missing"))
        self.assertEqual(result["phase"],"prefix")
        self.finish.assert_not_called()
        self.failed_call.assert_called_once()

    def test_total_drift_and_changed_archive_prevent_restart_or_commit(self):
        plan=self.prep_partial()
        self.prior[0]=(*self.prior[0][:-1],b"bad")
        with self.assertRaisesRegex(InvalidEvidence,"invalid_partial_digest"):
            self.run_retry(plan["plan_sha256"])
        self.api.transport.post.assert_not_called()
        self.prior=prefix(JOBS[ROLE],[self.payload["data"][1]],2)
        self.payload=dict(self.payload,total=1,data=self.payload["data"][1:])
        result=self.run_retry(plan["plan_sha256"])
        self.assertEqual(result["reason"],"partial_totals_changed")
        self.finish.assert_not_called()

    def test_partial_retry_ambiguous_pt_rejected_no_time_inference(self):
        plan=self.prep_partial()
        self.payload["data"][0]=dict(self.payload["data"][0],operate_time="2026-11-01 01:20:00")
        result=self.run_retry(plan["plan_sha256"])
        self.assertEqual(result["reason"],"ambiguous_pacific_time")
        self.stage.assert_not_called()
        self.finish.assert_not_called()

    def test_fixed_command_shape(self):
        args=["--plan",str(FIRST),str(LAST),ROLE,"120","5"]
        with redirect_stdout(StringIO()),patch.object(retry,"execute",return_value={"status":"planned"}) as run:
            for bad in [args[:3]+["portfolios"]+args[4:],args+["extra"],["--retry",*args[1:]],
                        args[:-1]+["secret"],args[:-2]+["-1","20"]]:
                self.assertEqual(retry.main(bad),2)
            run.assert_not_called()
            self.assertEqual(retry.main(args),0)
            run.assert_called_once_with(FIRST,LAST,ROLE,120,5,pin=None)


class PartialReview(TestCase):
    @classmethod
    def setUpClass(cls):
        start,end=date(2026,10,26),date(2026,11,1)
        cls.job=span.jobs(SID,PROFILE,start,end)[0]
        cls.task=span.task(CTX,cls.job)
        cls.req=gaps.request(CTX,PROFILE,NOW,start,end,seconds=180,cutoff_minute=5)
        cls.rows=[dict(profile_id=int(PROFILE),campaign_id=10000+i,ad_group_id=None,object_id=10000+i,
                       sponsored_type="sp",operate_type="campaigns",operate_time=str(start+i%7*D)+" 11:00:00",
                       function_name="WebPage",change_type="update",operate_before=[dict(code="BUDGET_AMOUNT",value="1.00")],
                       operate_after=[dict(code="BUDGET_AMOUNT",value="2.00")]) for i in range(6000)]
        cls.rows[1].update(function_name="history",change_type=None,operate_before=[],operate_after=[])
        cls.originals=prefix(cls.job,cls.rows,7719)

    def setUp(self):
        self.db=MagicMock()
        self.db.execute.side_effect=self.query
        self.staged=list(self.originals)

    def query(self,sql,args):
        if sql.startswith(retry.partial._FAILED):
            result=MagicMock()
            result.fetchall.return_value=[(RUN,NOW-2*D,6,6000,7719)]
            return result
        if sql==retry.partial._PAGES:
            return self.staged
        if "SELECT used_at FROM v6.sys_capture_request" in sql:
            return [(r[4]-2*SECOND,) for r in self.staged]+[(NOW-2*D-SECOND,)]
        self.fail("unexpected write or read")

    def inspect(self):
        return retry.partial.inspect(self.db,self.task,self.job,self.req,lock=True)

    def test_all_six_prior_pages_have_a_stable_witness_including_history_notes(self):
        result=self.inspect()
        self.assertEqual((result.run,result.pages,result.rows,result.total,result.events.total()),
                         (RUN,6,6000,7719,6000))
        self.assertEqual(len({day for day,_ in result.events}),7)
        self.assertRegex(result.signature,"^[0-9a-f]{64}$")

    def test_missing_or_reordered_page_corrupt_header_and_bad_total_are_refused(self):
        for idx,value in ((0,2),(1,998),(2,7718),(3,digest("foreign")),(5,{}),(7,b"wrong")):
            r=self.originals[0]
            self.staged[0]=(*r[:idx],value,*r[idx+1:])
            with self.subTest(idx=idx),self.assertRaises(InvalidEvidence):
                self.inspect()

    def test_old_duplicate_multiplicity_is_preserved_before_finalization(self):
        from collections import Counter
        day=self.job.first
        event=digest(canonical(self.rows[0]))
        old=retry.partial.Prefix(RUN,NOW-2*D,1,2,3,RECEIPT,Counter({(day,event):2}))
        lease=queue.Lease(STORE,self.task.endpoint,self.task.scope_id,day,"manual",self.task.slot,
                        "id",NOW+D,2,"new",0,0,None)
        with patch.object(retry.partial,"_read",return_value=old):
            pages=[SimpleNamespace(data=self.rows[:3],observed=NOW)]
            with self.assertRaisesRegex(InvalidEvidence,"partial_events_missing"):
                retry.partial.verify(self.db,self.job,lease,self.req.policy,pages,old)
            pages[0].data=[self.rows[0],self.rows[1],self.rows[0]]
            retry.partial.verify(self.db,self.job,lease,self.req.policy,pages,old)

    def test_original_page_row_and_field_ordinals_must_replay_exactly(self):
        pages=[SimpleNamespace(data=self.rows[:1],observed=NOW)]
        with patch.object(span.facts,"_events",return_value=[
                (self.job.first,dict(event_id=digest(canonical(self.rows[0]))+":1:1:2",object_type="CAMPAIGN"))]):
            with self.assertRaisesRegex(InvalidEvidence,"partial_projection_invalid"):
                retry.partial._events(self.job,pages)
