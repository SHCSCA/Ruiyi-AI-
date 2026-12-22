"""Exercise the full seven-role plan frontier without a network or live database."""
from copy import deepcopy
from dataclasses import replace
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
import runpy
from unittest import TestCase
from unittest.mock import MagicMock,patch

from test_v6_focus_log_gaps import FIRST,LAST,REQ,CTX,NOW,PROFILE,SID
from v6_log_span_worker import eligibility,fill,span
import v6_log_span_worker as worker
from v6_metrics import InvalidEvidence


class Plan(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.return_value=[]
        self.enterContext(patch("v6_log_span_worker._now",return_value=NOW))
        self.queue=self.enterContext(patch("v6_log_span_worker.queue.status",return_value=None))
        self.items=[]
        for day in REQ.dates(NOW):
            for j in span.jobs(SID,PROFILE,FIRST,LAST):
                job=fill.Job(1,SID,str(day),PROFILE,sponsored_type="sp",operate_type=j.operate_type)
                self.items.append(fill.Item(job,fill.task(CTX,job),"missing"))
        self.meta=dict(unavailable_ids=[],unapproved_variants={},storage="ready",total_scopes=49,plan_sha256="b"*64)

    def plan(self):
        return eligibility(self.db,CTX,REQ,self.items,self.meta)

    def test_dates_are_covered_once_by_seven_real_requests(self):
        todo,summary=self.plan()
        self.assertEqual((len(todo),summary["tasks"],summary["date_count"]),(7,7,7))
        self.assertEqual({x.job.operate_type for x in todo},set(span.ROLES))
        self.assertNotEqual(summary["plan_sha256"],self.meta["plan_sha256"])
        for i in todo:
            self.assertEqual((i.job.first,i.job.last),(FIRST,LAST))
            self.assertEqual(i.key,span.task(CTX,i.job))

    def test_no_partial_or_duplicate_source_can_start_a_new_window(self):
        original=self.items[0]
        for grade in ("captured","empty","review_day","review_receipt","waiting","resume"):
            self.items[0]=replace(original,state=grade)
            with self.assertRaises(InvalidEvidence):self.plan()
        self.items[0]=self.items[1]
        with self.assertRaises(InvalidEvidence):self.plan()
        self.items[0]=original
        self.db.execute.return_value=[("unrelated",)]
        with self.assertRaises(InvalidEvidence):self.plan()
        self.db.execute.return_value=[]
        self.meta["storage"]="insufficient"
        with self.assertRaises(InvalidEvidence):self.plan()

    def test_complete_staged_response_can_resume_but_an_unfinished_one_cannot(self):
        normal=self.plan()[1]["plan_sha256"]
        self.queue.return_value=dict(status="retry",attempt=1,page=1,offset=10,total=10,batch_id=None,
                                     paused=False,not_before=NOW,lease_until=None,gate_until=None)
        todo,plan=self.plan()
        self.assertNotEqual(normal,plan["plan_sha256"])
        self.assertEqual({item.state for item in todo},{"resume"})
        for edit in (dict(total=11),dict(status="failed"),dict(paused=True),
                     dict(lease_until=NOW+timedelta(seconds=1)),dict(gate_until=NOW+timedelta(seconds=1))):
            with patch.dict(self.queue.return_value,edit),self.assertRaises(InvalidEvidence):self.plan()

    def test_held_windows_cannot_be_reopened_by_default_worker_or_shifted_dates(self):
        for start,role in [(date(2026,11,2),"negativeKeywords"),(date(2026,10,26),"campaigns")]:
            end=start+timedelta(days=6)
            job=next(j for j in span.jobs(SID,PROFILE,start,end) if j.operate_type==role)
            key=span.task(CTX,job).task_key
            for shift in (-1,0,1):
                req=replace(REQ,first=start+timedelta(days=shift),last=end+timedelta(days=shift))
                self.db.execute.return_value=[(key,)]
                with self.assertRaisesRegex(InvalidEvidence,"prior_span_requires_review"):
                    worker.guard_history(self.db,CTX,req)
                statement,args=self.db.execute.call_args.args
                self.assertIn("q.last_error='validation'",statement)
                self.assertIn("p.run_id<>q.run_id",statement)
                self.assertIn("i.run_id<>q.run_id",statement)
                self.assertTrue(args[2]<=start<=args[3] and span.task(CTX,job).slot>args[4])
            worker.guard_history(self.db,CTX,req,retry_key=key)
            with self.assertRaises(InvalidEvidence):
                worker.guard_history(self.db,CTX,req,retry_key="other")

    def test_worker_reports_seventh_page_ambiguous_time_without_response_text(self):
        from types import SimpleNamespace
        start,end=date(2026,10,26),date(2026,11,1)
        job=span.jobs(SID,PROFILE,start,end)[0]
        task=span.task(CTX,job)
        owned=SimpleNamespace(page=0,attempt=1,store_id=task.store_id,task_key=task.task_key)
        self.queue.return_value=dict(status="running",attempt=1,page=6)
        lane=worker.WindowLane(self.db,CTX,REQ.policy,dict(grant=None),None)
        lane.lease=owned
        def receive():
            span._operation(job,dict(profile_id=PROFILE,operate_type="campaigns",sponsored_type="sp",
                            operate_time="2026-11-01 01:00:00",object_name="private"),NOW)
        def captured(item):
            try:
                lane.receive()
            except InvalidEvidence:
                return dict(status="failed",reason="validation")
        with patch.object(lane,"receive_impl",side_effect=receive),patch.object(fill.Lane,"capture",side_effect=captured):
            result=lane.capture(fill.Item(job,task,"missing"))
        self.assertEqual(result["diagnostic"],dict(role="campaigns",phase="operation",
                        code="ambiguous_pacific_time",page=7))
        self.assertNotIn("private",str(result))

    def test_reviewed_fold_cannot_claim_campaign_or_other_holds(self):
        first,last=date(2026,10,26),date(2026,11,1)
        req=replace(REQ,first=first,last=last)
        roles=span.jobs(SID,PROFILE,first,last)
        campaign=next(j for j in roles if j.operate_type=="campaigns")
        held=span.task(CTX,campaign)
        items=[]
        for day in req.dates(NOW):
            for j in roles:
                job=fill.Job(1,SID,str(day),PROFILE,sponsored_type="sp",operate_type=j.operate_type)
                items.append(fill.Item(job,fill.task(CTX,job),"missing"))
        old=dict(status="failed",attempt=2,page=8,offset=7719,total=7719,batch_id=None,
                 reason="validation",paused=False,lease_until=None,gate_until=None)
        self.queue.side_effect=lambda db,store,key:old if key==held.task_key else None
        self.db.execute.side_effect=lambda sql,_:[(held.task_key,)] if "last_error" in sql else []
        def plan():
            return eligibility(self.db,CTX,req,items,self.meta,review_fold=True)
        with self.assertRaisesRegex(InvalidEvidence,"prior_span_requires_review"):
            eligibility(self.db,CTX,req,items,self.meta)
        with self.assertRaisesRegex(InvalidEvidence,"invalid_review_window"):
            worker._verified_fold(self.db,CTX,REQ)
        with patch.object(worker,"_verified_fold",return_value=(held,"f"*64)) as check:
            todo,result=plan()
            self.assertEqual({i.job.operate_type for i in todo},set(span.ROLES)-{"campaigns"})
            self.assertEqual(result["tasks"],6)
            self.assertEqual(result["withheld_roles"],["campaigns"])
            self.assertFalse(result["window_complete"])
            check.return_value=(held,"a"*64)
            self.assertNotEqual(plan()[1]["plan_sha256"],result["plan_sha256"])
            for edit in (dict(page=7),dict(attempt=1),dict(total=7700),dict(reason="network"),
                         dict(lease_until=NOW),dict(paused=True),dict(batch_id="unexpected")):
                with patch.dict(old,edit),self.assertRaises(InvalidEvidence):
                    plan()
            self.db.execute.side_effect=lambda sql,_:[(held.task_key,),("unrelated",)]
            with self.assertRaisesRegex(InvalidEvidence,"prior_span_requires_review"):
                plan()


class Calendar(TestCase):
    def test_only_verified_window_schedules_can_start(self):
        script=runpy.run_path(str(Path(__file__).resolve().parents[1]/"ops"/"v6-ads-host"/"queue_log_spans.py"))
        day=date(2026,12,21)
        now=datetime(2026,12,21,6,10,tzinfo=timezone.utc)
        first,last=date(2025,12,27),date(2026,11,29)
        data=dict(status="plan",publication=False,first=str(first),last=str(last),run_day=str(day),windows=[])
        all_days=[]
        for start,end,tick,seconds,cutoff in script["windows"](first,last,day):
            data["windows"].append(dict(first=str(start),last=str(end),utc=tick.isoformat(),
                seconds=seconds,cutoff=cutoff,publication=False,status="planned",tasks=7,roles=7,
                date_count=(end-start).days+1,plan_sha256="1"*64))
            all_days.extend(start+timedelta(days=i) for i in range((end-start).days+1))
            self.assertGreaterEqual((cutoff-tick.minute)*60-tick.second,seconds+35)
        self.assertEqual(len(set(all_days)),338)
        self.assertEqual(len(all_days),338)
        jobs=script["prepare"](data,now)
        self.assertEqual(len(jobs),49)
        for i,(unit,tick,command) in enumerate(jobs):
            self.assertIn("--fill",command)
            self.assertFalse(tick.hour==8 and tick.minute==13)
            if i:self.assertGreater((tick-jobs[i-1][1]).total_seconds(),data["windows"][i-1]["seconds"]+52)
        for change in (dict(tasks=5),dict(publication=True),dict(plan_sha256=""),dict(status="failed"),
                       dict(seconds=301),dict(utc="2026-12-21T12:00:00+00:00")):
            bad=deepcopy(data)
            bad["windows"][0].update(change)
            with self.assertRaises(ValueError):script["prepare"](bad,now)
