"""Metadata-only SP range inventory. No PostgreSQL, OS job or transport."""
from contextlib import nullcontext,redirect_stdout
from dataclasses import replace,astuple
from datetime import date,datetime,timedelta,timezone
from io import StringIO,BytesIO
from types import SimpleNamespace
import json
from unittest import TestCase
from unittest.mock import patch

import v6_log_window_inventory as inv
from v6_metrics import InvalidEvidence
from v6_store import canonical,digest,scope_of


SCOPE=("GOTONOVO-US",32,"12345678901987654321")
DAY=timedelta(days=1)
NOW=datetime(2026,12,21,10,12,tzinfo=timezone.utc)
FIRST=date(2026,10,26)
WINDOW=inv.Window(FIRST,FIRST+6*DAY,NOW-timedelta(hours=2),152,59)
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",release_kind="focus",release_id=1000000117,
         first=date(2025,12,16),last=NOW.date(),closed_through=NOW.date()-DAY,published=NOW-timedelta(minutes=10))


def plan():
    return dict(status="plan",publication=False,first=str(FIRST),last=str(WINDOW.last),run_day=str(NOW.date()),
                windows=[dict(status="planned",roles=7,tasks=7,date_count=7,first=str(FIRST),last=str(WINDOW.last),
                              utc=WINDOW.planned.isoformat(),seconds=152,cutoff=59,publication=False,
                              plan_sha256=digest("removed before inspection"))])


class Inventory(TestCase):
    def setUp(self):
        self.headers=[]
        self.pages=[]
        self.queues=[]
        self.calls=[]
        self.gate=None
        self.bytes=9000*inv.MIB
        self.free=12000*inv.MIB
        self.info=SimpleNamespace(user=inv.LOGIN)
        self.autocommit=True
        self.jobs=inv.span.jobs(SCOPE[1],SCOPE[2],FIRST,WINDOW.last)
        self.current=self.enterContext(patch.object(inv,"current",return_value=CTX))
        self.enterContext(patch.object(inv.gaps,"bound",return_value=SCOPE))
        self.enterContext(patch.object(inv.gaps,"_dictionary",return_value={inv.gaps.V3:{}}))
        self.auth=self.enterContext(patch.object(inv.live,"_authorize"))
        self.enterContext(patch.object(inv.shutil,"disk_usage",side_effect=lambda _:SimpleNamespace(free=self.free)))
        self.enterContext(patch.object(inv.queue,"claim",side_effect=AssertionError("must not claim")))
        self.enterContext(patch.object(inv.queue,"enqueue",side_effect=AssertionError("must not enqueue")))

    def transaction(self):
        return nullcontext()

    def execute(self,sql,args=None):
        self.calls.append(sql)
        if sql.startswith("SET TRANSACTION"):
            self.assertIn("READ ONLY",sql)
            return
        if sql==inv._HOST:
            r=(True,self.bytes,NOW)
        elif sql==inv._BATCHES:
            self.assertEqual((args["store"],args["sid"],args["profile"]),SCOPE)
            self.assertEqual(args["endpoint"],inv.ads.LOG)
            return self.headers
        elif sql==inv._PAGES:
            return [p for p in self.pages if p[0] in args[0]]
        elif sql==inv._CHECKPOINTS:
            return [astuple(row) for row in self.queues]
        else:
            self.assertEqual(sql,inv._GATE)
            self.assertEqual(args,(SCOPE[0],inv.ads.LOG))
            r=self.gate
        return SimpleNamespace(fetchone=lambda:r)

    def check(self,job,**changes):
        t=inv.span.task(CTX,job)
        q=inv.Checkpoint(t.task_key,t.report_date,t.scope_id,t.slot,"failed",1,"validation",None,
                         0,0,None,NOW,None,False,0,0,0,None,None,0,None,False)
        self.queues.append(replace(q,**changes))
        return self.queues[-1]

    def saved(self,job,*,version=inv.gaps.V3,at=NOW-timedelta(hours=1),empty=False):
        pin=digest(job.key)
        raw=job.request(1000,1,0,None)
        scope=dict(scope_of(job.path,raw),profile_id=job.profile_id)
        n=0 if empty else 51
        self.headers.append((pin,job.path,digest(canonical(scope)),scope,job.sid,"USD",version,at,
                             "response","empty" if not n else "captured",True,n,n,1,False,FIRST,WINDOW.last,at))
        self.pages.append((pin,1,raw,n,n,at))
        self.check(job,status="captured",batch=pin,page=1,total=n,offset=n,reason=None)

    def read(self,windows=None):
        return inv.inventory(self,SCOPE,windows or [WINDOW])

    def test_complete_window_counts_seven_days_not_seven_operations(self):
        for n,job in enumerate(self.jobs):
            self.saved(job,empty=n%2==0)
        out=self.read()
        self.assertEqual((out["complete_days"],out["published_days"],out["states"]),(7,7,{"complete":1}))
        self.assertEqual(out["role_states"],{"retained":7})
        week,=out["windows"]
        self.assertNotIn("inspect",week)
        self.assertEqual(len(week["complete_days"]),7)
        self.assertNotIn(SCOPE[2],str(out))
        self.assertNotIn(self.queues[0].key,str(out))
        self.assertNotIn(self.queues[0].batch,str(out))
        self.assertEqual(self.calls.count(inv._CHECKPOINTS),1)
        self.assertEqual(self.calls.count(inv._BATCHES),1)

    def test_after_release_originals_and_mixed_versions_do_not_turn_into_published_days(self):
        for job in self.jobs:
            self.saved(job,at=NOW)
        result=self.read()
        self.assertEqual((result["complete_days"],result["published_days"]),(7,0))
        a=list(self.headers[-1]);a[6]=inv.gaps.V2
        self.headers[-1]=tuple(a)
        result=self.read()
        self.assertEqual(result["complete_days"],0)
        self.assertNotIn("inspect",result["windows"][0])

    def test_stop_at_7719_row_prefix_and_do_not_advertise_page_seven_resume(self):
        for job in self.jobs:
            if job.operate_type=="campaigns":
                self.check(job,page=6,total=7719,offset=6000,staged=6,valid=True,size=510123)
            else:
                self.saved(job)
        out=self.read()
        week,=out["windows"]
        self.assertEqual(week["status"],"held")
        self.assertEqual(out["role_states"],dict(retained=6,failed_hold=1))
        item,=week["issues"]
        self.assertEqual((item["role"],item["staged_pages"],item["staged_offset"],item["expected"]),
                         ("campaigns",6,6000,7719))
        self.assertNotIn("inspect",week)
        self.assertNotIn("--fill",str(out))

    def test_repeated_invalid_identity_and_old_inflight_runs_stay_on_hold(self):
        for job in self.jobs:
            if job.operate_type=="negativeKeywords":
                self.check(job,attempt=2,reason="validation")
            elif job.operate_type=="campaigns":
                self.check(job,status="retry",old_pages=6,old_runs=1,prior_trace=True,
                           prior_offset=6000,prior_total=7719,reason="network")
            else:
                self.saved(job)
        week,=self.read()["windows"]
        self.assertEqual(set(week["holds"]),{"failed_hold","prior_run_hold"})
        self.assertEqual(week["roles"]["retained"],[r for r in inv.span.ROLES if r not in ("campaigns","negativeKeywords")])
        self.assertEqual(week["roles"]["failed_hold"],["negativeKeywords"])
        self.assertEqual(week["issues"][0]["prior_expected"],7719)
        self.assertNotIn("inspect",week)

    def test_fresh_plan_only_for_exact_missing_or_complete_replay_when_safe(self):
        for j in self.jobs[:-2]:
            self.saved(j)
        self.check(self.jobs[-2],status="retry",page=2,total=1500,offset=1500,staged=2,valid=True,reason="network")
        week,=self.read()["windows"]
        self.assertEqual(week["status"],"replan")
        self.assertEqual(week["minimum_requests"],1)
        self.assertEqual(week["inspect"],"python -B v6_log_span_worker.py --plan 2026-10-26 2026-11-01 152 59")
        self.queues[-1]=replace(self.queues[-1],offset=1000)
        self.assertEqual(self.read()["windows"][0]["holds"],["partial_hold"])
        self.queues[-1]=replace(self.queues[-1],offset=1500,lease_until=NOW+DAY)
        self.assertEqual(self.read()["windows"][0]["holds"],["waiting"])

    def test_failed_and_unverified_originals_cannot_be_requeried_by_moving_the_dates(self):
        self.saved(self.jobs[0])
        self.pages.clear()
        self.assertEqual(self.read()["windows"][0]["status"],"held")
        self.queues.clear()
        self.assertIn("existing_hold",self.read()["windows"][0]["holds"])
        self.headers.clear()
        other, *_=inv.span.jobs(SCOPE[1],SCOPE[2],FIRST-DAY,FIRST+DAY)
        self.check(other)
        self.assertIn("other_window_hold",self.read()["windows"][0]["holds"])

    def test_capacity_gate_pending_release_and_future_original_plan_never_generate_retries(self):
        self.assertEqual(self.read([replace(WINDOW,planned=NOW+DAY)])["windows"][0]["status"],"planned_future")
        self.assertEqual(self.read([replace(WINDOW,planned=NOW)])["windows"][0]["status"],"in_slot")
        self.bytes=inv.HISTORY_LIMIT_MIB*inv.MIB
        self.free=(inv.DATA_RESERVE_MIB-1)*inv.MIB
        self.gate=(True,NOW)
        self.current.return_value=dict(CTX,last=NOW.date()-DAY)
        result=self.read()
        self.assertEqual(result["holds"],["database_limit","data_reserve","paused","publication_pending"])
        self.assertNotIn("inspect",result["windows"][0])
        self.assertTrue(result["read_only"])
        self.assertFalse(result["publication"])

    def test_invalid_documents_are_withheld_before_connect_and_no_execution_command_exists(self):
        self.assertEqual(inv.parse(plan()),[WINDOW])
        with patch.object(inv.gaps,"connection",side_effect=AssertionError("must not connect")) as conn:
            self.assertEqual(inv.main(["--fill"]),2)
            for edit in (dict(publication=True),dict(status="finished"),dict(windows=[]),
                         dict(windows=plan()["windows"]*2),dict(first="bad")):
                with patch.object(inv.sys,"stdin",SimpleNamespace(buffer=BytesIO(canonical({**plan(),**edit}).encode()))),\
                        redirect_stdout(StringIO()) as output:
                    self.assertEqual(inv.main([]),3)
                    self.assertEqual(json.loads(output.getvalue())["status"],"withheld")
            conn.assert_not_called()
