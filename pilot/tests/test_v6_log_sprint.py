"""Synthetic approved calendar, actual capture loop, no network or host changes."""
from contextlib import nullcontext,redirect_stdout
from datetime import timedelta
from io import StringIO
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

import v6_log_sprint as sprint
from v6_metrics import InvalidEvidence
from v6_store import canonical,digest


fill,gaps,span,live,queue=sprint.fill,sprint.gaps,sprint.span,sprint.live,sprint.queue
STORE,SID,PROFILE=SCOPE=("GOTONOVO-US",42,"9981")
DAY=sprint.RUN_DAY
D=timedelta(days=1)
NOW=sprint.HOUR+timedelta(minutes=19,seconds=3)
CTX=dict(store_id=STORE,sid=SID,stage="preview",scope_id=digest("scope"),release_id=44,
         first=DAY-365*D,last=DAY,closed_through=DAY-D,published=NOW-timedelta(minutes=40))
LIMITS=sprint.Limits(19,49,1760,18,10)
ORIGINAL=runpy.run_path(str(Path(__file__).resolve().parents[1]/"ops"/"v6-ads-host"/"queue_log_spans.py"))
WEEKS=list(ORIGINAL["windows"](sprint.FIRST,sprint.LAST,DAY))


def make_document(pins=None):
    rows=[]
    for first,last,tick,seconds,stop in WEEKS:
        rows.append(dict(first=str(first),last=str(last),utc=tick.isoformat(),status="planned",
                         plan_sha256=pins.get(first,digest(str(first))) if pins else digest(str(first)),
                         date_count=(last-first).days+1,roles=7,tasks=7,publication=False,seconds=seconds,cutoff=stop))
    return dict(status="plan",publication=False,run_day=str(DAY),first=str(sprint.FIRST),
                last=str(sprint.LAST),windows=rows)


def wire(doc):
    return canonical(doc).encode()


class Calendar(TestCase):
    def test_strict_manifest_identity_and_boundaries(self):
        doc=make_document()
        with patch.object(sprint,"MANIFEST",digest(wire(doc))):
            windows=sprint.load(wire(doc))
            self.assertEqual(len(windows),49)
            self.assertEqual((windows[0].last,windows[-1].first),(sprint.LAST,sprint.FIRST))
            self.assertTrue(all(b.last+D==a.first for a,b in zip(windows,windows[1:])))
            self.assertEqual(sum((w.last-w.first).days+1 for w in windows),338)
            for key,value in (("tasks",6),("plan_sha256",digest("tamper")),("first","2026-11-22")):
                with patch.dict(doc["windows"][0],{key:value}),self.assertRaises(InvalidEvidence):
                    sprint.load(wire(doc))
            doc["windows"].pop()
            with self.assertRaises(InvalidEvidence):
                sprint.load(wire(doc))

    def test_hard_utc_slot_and_bounded_request_ceilings(self):
        for options in [(16,49,600),(17,50,1800),(17,49,1801),(19,49,1766),
                        (17,49,120,19,8),(17,49,120,18,11),(17,49,120,5,6),(17,49,True)]:
            with self.subTest(options=options),self.assertRaises(InvalidEvidence):
                sprint.Limits(*options)
        for stamp in (NOW-D,NOW+D,NOW.replace(minute=18),NOW.replace(minute=48,second=25),
                      NOW.replace(minute=49)):
            with self.assertRaises(InvalidEvidence):
                LIMITS.room(stamp)
        self.assertEqual(LIMITS.room(NOW),1760)
        self.assertEqual(LIMITS.room(NOW.replace(minute=47,second=0)),85)
        req=gaps.request(CTX,PROFILE,NOW,*WEEKS[0][:2],seconds=182,cutoff_minute=42)
        budget=sprint.Budget(req,LIMITS,sprint.time.monotonic()+1740)
        self.assertEqual(budget.maximum,300)
        budget.enter(req)
        self.assertEqual(budget.limit,147)
        budget.used=271
        budget.enter(req)
        self.assertEqual(budget.limit,300)
        budget.used=300
        with self.assertRaises(fill.LimitReached):
            budget.enter(req)

    def test_cli_arguments_and_failure_text_never_logged(self):
        out=StringIO()
        doc=wire(make_document())
        params=["--plan","19","49","1760","18","10"]
        with patch.object(sprint.sys,"stdin",SimpleNamespace(buffer=__import__("io").BytesIO(doc))), \
             patch.object(sprint,"execute",side_effect=RuntimeError("sensitive value")) as run,redirect_stdout(out):
            for args in (params[:-1],params+["secret"],["--run",*params[1:]],["--plan","01","02","90"]):
                self.assertEqual(sprint.main(args),2)
            run.assert_not_called()
            self.assertEqual(sprint.main(params),3)
            self.assertNotIn("sensitive value",out.getvalue())


class Run(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.side_effect=self.query
        self.jobs={}
        self.saved={}
        self.gated=False
        self.incoming=False
        self.enterContext(patch.object(live,"_now",return_value=NOW))
        self.enterContext(patch.object(sprint.worker,"_now",return_value=NOW))
        self.enterContext(patch.object(live.Policy,"guard"))
        self.enterContext(patch.object(live,"_authorize"))
        self.enterContext(patch.object(gaps,"bound",return_value=SCOPE))
        self.enterContext(patch.object(span,"bound",return_value=SCOPE))
        self.enterContext(patch.object(gaps,"_session",return_value=(CTX,PROFILE)))
        self.enterContext(patch.object(gaps,"connection",return_value=nullcontext((self.db,SCOPE))))
        self.options=self.enterContext(patch.object(gaps,"connection_options",return_value={}))
        self.lock=self.enterContext(patch.object(live,"_lock"))
        self.enterContext(patch.object(queue,"status",side_effect=lambda db,store,key:self.saved.get(key)))
        self.preflight=self.enterContext(patch.object(fill,"plan",side_effect=self.plan))
        self.enterContext(patch.object(span.ads,"select_batches",side_effect=self.batches))
        self.enqueue=self.enterContext(patch.object(queue,"enqueue",side_effect=self.add))
        self.claim=self.enterContext(patch.object(queue,"claim",side_effect=self.take))
        self.enterContext(patch.object(queue,"renew"))
        self.reserve=self.enterContext(patch.object(queue,"reserve",return_value=0))
        self.stage=self.enterContext(patch.object(live,"_stage"))
        self.finish=self.enterContext(patch.object(sprint.worker.WindowLane,"complete_impl",side_effect=self.commit))
        self.enterContext(patch.object(span.collect,"require_ad_host"))
        self.api=MagicMock()
        self.api.clock.return_value=NOW.timestamp()
        self.api.authenticate.return_value="synthetic-token"
        self.api.request.side_effect=lambda send,**kw:send()
        self.session=self.enterContext(patch.object(live,"api_session",side_effect=self.open_session))
        self.calls=[]
        pins={}
        for first,last,_,secs,end in WEEKS[:2]:
            req=gaps.request(CTX,PROFILE,NOW,first,last,seconds=secs,cutoff_minute=end)
            _,items,report=self.plan(self.db,req)
            _,meta=sprint.worker.eligibility(self.db,CTX,req,items,report)
            pins[first]=meta["plan_sha256"]
        self.doc=wire(make_document(pins))
        self.enterContext(patch.object(sprint,"MANIFEST",digest(self.doc)))
        for first,last,*_ in WEEKS[2:]:
            for job in span.jobs(SID,PROFILE,first,last):
                self.mark(job,"captured")

    def mark(self,job,status):
        task=span.task(CTX,job)
        self.saved[task.task_key]=dict(status=status,batch_id=digest(task.task_key) if status=="captured" else None,
                                       attempt=1,page=1,offset=0,total=0,reason=None)

    def query(self,query,args=()):
        if "SELECT task_key,status,last_batch" in query:
            return [(k,v["status"],v["batch_id"]) for k,v in self.saved.items()]
        if "SELECT EXISTS" in query:
            return SimpleNamespace(fetchone=lambda:(self.incoming if "sys_batch" in query else self.gated,))
        if "sys_capture_checkpoint" in query:
            return []
        self.fail("unexpected database operation")

    def plan(self,db,req):
        items=[]
        for job in span.jobs(SID,PROFILE,req.first,req.last):
            saved=self.saved.get(span.task(CTX,job).task_key)
            for day in req.dates(NOW):
                d=fill.Job(1,SID,str(day),PROFILE,sponsored_type="sp",operate_type=job.operate_type)
                items.append(fill.Item(d,fill.task(CTX,d),"empty" if saved else "missing"))
        report=dict(eligible=len(items),unavailable_ids=[],unapproved_variants={},storage="ready",
                    total_scopes=len(items),plan_sha256=digest(str(req.first)))
        return CTX,items,report

    def batches(self,db,ctx,first,last,profile,endpoints):
        results={}
        for job in span.jobs(SID,PROFILE,first,last):
            key=span.task(CTX,job).task_key
            for d in fill.days(first,last):
                results[d,job.path,job.operate_type]=span.ads.Batch(d,job.path,job.operate_type,state="empty",
                  batch_id=digest(key),scope_id=live._scope(job),source="response",contract_version=gaps.V3)
        return results

    def add(self,db,t):
        self.assertNotIn(t.task_key,self.saved)
        self.jobs[t.task_key]=t
        return t.task_key

    def take(self,db,name,**kw):
        t=self.jobs[kw["task_key"]]
        return queue.Lease(STORE,t.endpoint,t.scope_id,t.report_date,t.phase,t.slot,"lease",NOW+D,1,"run",0,0,None)

    def open_session(self,**opts):
        def send(url,**kw):
            opts["permit"]()
            self.calls.append(kw["json"])
            return SimpleNamespace(content=canonical(dict(code=0,total=0,data=[])).encode(),status_code=200)
        self.api.transport.post.side_effect=send
        return nullcontext(self.api)

    def commit(self,db,ctx,lease,job,pages):
        self.mark(job,"captured")
        return dict(status="empty",rows=0)

    def execute(self,pin=None):
        return sprint.execute(self.doc,19,49,1760,18,10,pin=pin)

    def test_two_windows_one_grant_one_connection_and_real_post_permits(self):
        plan=self.execute()
        self.assertEqual((plan["tasks"],plan["stored"],plan["eligible"]),(14,47,2))
        self.options.assert_not_called()
        self.lock.assert_not_called()
        self.session.assert_not_called()
        result=self.execute(plan["plan_sha256"])
        self.assertEqual((result["status"],result["completed_roles"],result["requests"]),("finished",14,14))
        self.lock.assert_called_once()
        self.options.assert_called_once()
        self.session.assert_called_once()
        self.api.authenticate.assert_called_once()
        self.assertEqual(self.reserve.call_count,14)
        self.assertEqual(self.finish.call_count,14)
        self.assertTrue(all(c.kwargs["store_limit"]==18 and c.kwargs["endpoint_limit"]==10
                            for c in self.reserve.call_args_list))
        self.assertTrue(all(c.args[0]>=1.1 for c in self.api.sleep.call_args_list))
        self.assertEqual(len({(q["operate_type"],q["start_date"],q["end_date"]) for q in self.calls}),14)
        self.assertTrue(all(q["sponsored_type"]=="sp" and q["log_source"]=="all" for q in self.calls))
        self.assertGreaterEqual(self.preflight.call_count,6)
        self.assertNotIn("synthetic-token",canonical(result))

    def test_prior_validated_roles_kept_and_held_window_skipped(self):
        self.mark(span.jobs(SID,PROFILE,*WEEKS[0][:2])[0],"captured")
        self.mark(span.jobs(SID,PROFILE,*WEEKS[1][:2])[-1],"failed")
        plan=self.execute()
        self.assertEqual((plan["tasks"],plan["held"]),(6,1))
        result=self.execute(plan["plan_sha256"])
        self.assertEqual(result["completed_roles"],6)
        self.assertNotIn("campaigns",{q["operate_type"] for q in self.calls})
        self.assertEqual({q["start_date"] for q in self.calls},{str(WEEKS[0][0])})

    def test_invalid_pin_changed_state_clock_gate_and_lock_fail_before_session(self):
        plan=self.execute()
        pin=plan["plan_sha256"]
        with self.assertRaisesRegex(InvalidEvidence,"replan_required"):
            self.execute(digest("changed"))
        self.gated=True
        with self.assertRaisesRegex(InvalidEvidence,"request_gate"):
            self.execute(pin)
        self.gated=False
        with patch.object(live,"_now",return_value=NOW-timedelta(minutes=3)),self.assertRaises(InvalidEvidence):
            self.execute(pin)
        self.lock.side_effect=InvalidEvidence("another_scheduler_active")
        with self.assertRaisesRegex(InvalidEvidence,"another_scheduler_active"):
            self.execute(pin)
        self.lock.side_effect=None
        self.mark(span.jobs(SID,PROFILE,*WEEKS[0][:2])[0],"failed")
        with self.assertRaisesRegex(InvalidEvidence,"replan_required"):
            self.execute(pin)
        self.session.assert_not_called()
        self.enqueue.assert_not_called()

    def test_intervening_original_cannot_be_recaptured(self):
        pin=self.execute()["plan_sha256"]
        self.incoming=True
        result=self.execute(pin)
        self.assertEqual((result["status"],result["completed_roles"],result["requests"]),("partial",0,0))
        self.enqueue.assert_not_called()

    def test_foreign_batch_for_previously_captured_role_excludes_window(self):
        self.mark(span.jobs(SID,PROFILE,*WEEKS[0][:2])[0],"captured")
        span.ads.select_batches.side_effect=lambda *args:{}
        plan=self.execute()
        self.assertEqual((plan["eligible"],plan["held"],plan["tasks"]),(1,1,7))

    def test_no_stale_pin_or_failed_call_can_roll_to_a_different_window(self):
        pin=self.execute()["plan_sha256"]
        with patch.object(sprint.SprintLane,"capture",return_value={"status":"retry","reason":"rate_limit"}) as cap:
            result=self.execute(pin)
        self.assertEqual(result["reason"],"rate_limit")
        self.assertEqual(cap.call_count,1)

    def test_window_limit_never_extends_the_current_window_or_the_global_limit(self):
        pin=self.execute()["plan_sha256"]
        original=sprint.SprintLane.capture
        def capture(lane,item):
            if item.job.first==WEEKS[0][0]:
                lane.stop.deadline=0
                return {"status":"retry","reason":"budget"}
            return original(lane,item)
        with patch.object(sprint.SprintLane,"capture",capture):
            result=self.execute(pin)
        self.assertEqual((result["completed_roles"],result["remaining"]),(7,7))
        self.assertEqual(result["failures"][0]["reason"],"window_budget")
        self.assertEqual({q["start_date"] for q in self.calls},{str(WEEKS[1][0])})
        with patch.object(sprint.Budget,"exhausted",return_value=True), \
             patch.object(sprint.SprintLane,"capture",return_value={"status":"retry","reason":"budget"}):
            result=self.execute(self.execute()["plan_sha256"])
        self.assertEqual((result["completed_roles"],result["reason"]),(0,"budget"))

    def test_write_timeout_keeps_completed_checkpoint_for_original_offline_resume(self):
        first,last,_,seconds,cutoff=WEEKS[0]
        job=span.jobs(SID,PROFILE,first,last)[0]
        key=span.task(CTX,job)
        old=dict(status="retry",reason="incomplete",attempt=1,page=9,offset=8209,total=8209,
                 batch_id=None,not_before=NOW-D,lease_until=None,paused=False,gate_until=None)
        self.saved[key.task_key]=old.copy()
        report=self.execute()
        self.assertEqual((report["held"],report["tasks"]),(1,7))
        result=self.execute(report["plan_sha256"])
        self.assertEqual(result["completed_roles"],7)
        self.assertEqual({q["start_date"] for q in self.calls},{str(WEEKS[1][0])})
        self.assertEqual(self.saved[key.task_key],old)
        self.assertNotIn(key.task_key,self.jobs)
        # Only the ordinary worker with a new authorization pin can replay
        # this role. An incomplete cursor cannot be treated as complete.
        req=gaps.request(CTX,PROFILE,NOW,first,last,seconds=seconds,cutoff_minute=cutoff)
        _,items,plan=self.plan(self.db,req)
        items=[fill.Item(i.job,i.key,"missing") for i in items]
        ready,meta=sprint.worker.eligibility(self.db,CTX,req,items,plan)
        self.assertEqual((ready[0].key,ready[0].state),(key,"resume"))
        self.assertNotEqual(meta["plan_sha256"],sprint.load(self.doc)[0].pin)
        self.saved[key.task_key]["offset"]=8000
        with self.assertRaisesRegex(InvalidEvidence,"unavailable_window_task"):
            sprint.worker.eligibility(self.db,CTX,req,items,plan)
