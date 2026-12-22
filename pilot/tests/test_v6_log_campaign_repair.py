"""Exercise the exact seven-day role repair with synthetic evidence and no network."""
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import timedelta, timezone
import gzip
import hashlib
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import v6_log_campaign_repair as repair
from v6_metrics import InvalidEvidence, PT, bounds
import v6_native_operations as native
from v6_store import canonical, digest, Page


span, review, queue, live = repair.span, repair.review, repair.queue, repair.live
FIRST, LAST, KW, TARGET = repair.FIRST, repair.LAST, repair.KEYWORDS, repair.TARGETS
SCOPE = STORE, SID, PROFILE = ("GOTONOVO-US", 42, "87654321")
D, S = timedelta(days=1), timedelta(seconds=1)
NOW = repair.START + 2*S
TODAY = NOW.astimezone(PT).date()
OLD = NOW - 30*timedelta(minutes=1)
CTX = dict(store_id=STORE, sid=SID, stage="preview", release_id=1000000113,
           first=TODAY-365*D, last=TODAY, closed_through=TODAY-D,
           scope_id=digest("scope"), published=NOW-40*timedelta(minutes=1))
JOBS = {j.operate_type:j for j in span.jobs(SID,PROFILE,FIRST,LAST)}
TASKS = {role:span.task(CTX,j) for role,j in JOBS.items()}
RUN = "00000000-0000-4000-8000-000000000001"
PIN = digest("synthetic")
REQ = repair.gaps.request(CTX,PROFILE,NOW,FIRST,LAST,seconds=95,cutoff_minute=51)


def record(i,*,role=KW,campaign=False,day=FIRST):
    name = "word-"+str(i)
    return dict(profile_id=int(PROFILE),campaign_id=100,object_id=1000+i,object_name=name,
                ad_group_id=None if campaign else 200,ad_group_name=None if campaign else "group",
                campaign_name="campaign",sponsored_type="sp",
                operate_type=repair.CAMPAIGN if campaign else role,
                operate_time=str(day)+" 10:31:42",function_name="history",
                change_type="create",operate_before=[],
                operate_after=[dict(code="NAME",value=name),dict(code="STATUS",value="CREATED")])


def envelope(rows,total):
    return canonical(dict(code=0,total=total,data=rows)).encode()


def pages(role,sections):
    job=JOBS[role]
    total=sum(map(len,sections))
    current=span._Progress()
    result=[]
    for no,rows in enumerate(sections,1):
        raw=envelope(rows,total)
        query=job.request(1000,no,current.count,None)
        notice=repair.collect._receipt(job,query,(NOW+no*S).isoformat(),current,
                                       repair.collect._safe_body(raw),raw,1000)
        result.append(Page.parse(notice,raw))
    for p in result:
        p.meta["capture_state"]=current.status
    return result


HEAD=[record(i,campaign=i<12) for i in range(1000)]
TAIL=[record(i,day=LAST) for i in range(1000,1465)]
PREFIX=repair.Prefix(PIN,Counter(digest(canonical(x)) for x in HEAD),OLD)


class WireProof(TestCase):
    def test_exact_prefix_multiset_reordering_and_second_page(self):
        wire=pages(KW,[list(reversed(HEAD)),TAIL])
        before=wire[0].body
        self.assertEqual(repair._fresh(JOBS[KW],wire,PREFIX),{"campaign":12,"group":1453})
        self.assertEqual(wire[0].body,before)
        self.assertEqual(wire[0].data[-1]["operate_type"],repair.CAMPAIGN)
        self.assertEqual(repair._fresh(JOBS[TARGET],pages(TARGET,[[]]),PREFIX),{"campaign":0,"group":0})
        self.assertEqual(repair._fresh(JOBS[TARGET],pages(TARGET,[[record(17,role=TARGET)]]),PREFIX),
                         {"campaign":0,"group":1})

    def test_time_budget_includes_final_response_margin(self):
        self.assertEqual(repair._time(repair.START),95)
        self.assertEqual(repair._time(repair.START.astimezone(PT)),95)
        self.assertEqual(repair._time(repair.END-40*S),5)
        for t in (repair.START-S,repair.END-39*S,repair.END,repair.START.replace(tzinfo=None)):
            with self.assertRaisesRegex(InvalidEvidence,"campaign_repair_expired"):
                repair._time(t)

    def test_action_or_credential_drift_and_malformed_campaign_rejected(self):
        good=record(13,campaign=True)
        self.assertEqual(repair._tier(JOBS[KW],good,NOW),"campaign")
        for wrong in (dict(ad_group_id=200),dict(ad_group_id=0),dict(ad_group_name="group"),
                      dict(object_id=100),dict(object_id=False),dict(profile_id=9),dict(sid=92),
                      dict(change_type="delete"),dict(sponsored_type="sd"),dict(currency_code="CAD"),
                      dict(operate_after=[dict(code="NAME",value="x")]),dict(operate_time="2026-11-09 00:00:00")):
            with self.subTest(fields=tuple(wrong)),self.assertRaises(InvalidEvidence):
                repair._tier(JOBS[KW],dict(good,**wrong),NOW)
        for field in ("ad_group_id","ad_group_name"):
            with self.assertRaises(InvalidEvidence):
                repair._tier(JOBS[KW],{k:v for k,v in good.items() if k!=field},NOW)
        for job,bad in ((JOBS[TARGET],good),(JOBS[KW],dict(record(14),ad_group_id=None))):
            with self.assertRaises(InvalidEvidence):
                repair._tier(job,bad,NOW)

    def test_no_stale_reuse_or_incomplete_suffix(self):
        wire=pages(KW,[HEAD,TAIL])
        with self.assertRaises(InvalidEvidence):
            repair._fresh(JOBS[KW],wire,replace(PREFIX,at=wire[0].observed))
        with self.assertRaises(InvalidEvidence):
            repair._fresh(JOBS[KW],wire[:1],PREFIX)
        wire[1].meta["request"]["offset"]=999
        with self.assertRaises(InvalidEvidence):
            repair._fresh(JOBS[KW],wire,PREFIX)

    def test_missing_or_substituted_occurrences_cannot_hide_behind_same_size(self):
        wire=pages(KW,[HEAD,TAIL])
        altered=PREFIX.occurrences.copy()
        altered[digest(canonical(HEAD[12]))]+=1
        altered[digest(canonical(HEAD[13]))]-=1
        self.assertEqual(altered.total(),1000)
        with self.assertRaisesRegex(InvalidEvidence,"campaign_prefix_changed"):
            repair._fresh(JOBS[KW],wire,replace(PREFIX,occurrences=altered))
        substitute=[*HEAD[:-1],dict(HEAD[-1],object_name="another keyword")]
        with self.assertRaisesRegex(InvalidEvidence,"campaign_prefix_changed"):
            repair._fresh(JOBS[KW],pages(KW,[substitute,TAIL]),PREFIX)

    def test_originals_read_requires_campaign_permission_and_real_campaign_wire_identity(self):
        row=record(2,campaign=True)
        job=JOBS[KW]
        key=digest("batch")
        day,fact=next(repair.facts._events(row,job.filters,key,1,1))
        self.assertEqual((fact["object_type"],fact["action_type"],fact["ad_group_id"]),
                         ("NEGATIVE_KEYWORD","NEGATIVE_ADD",""))
        r=span.ads.Batch(day,job.path,KW,"captured",key,digest("scope"),NOW,
                         repair.gaps.V3,"response",rows=1,first_received_at=NOW)
        db=MagicMock()
        def expose(raw,wide):
            db.execute.return_value=[(day,key,r.scope_id,KW,fact["event_id"],
                repair.facts._pacific(row["operate_time"]),NOW,"100","","NEGATIVE_KEYWORD","1002",
                *(fact[k] for k in ("action_type","execution_source","field_changed",
                                     "before_value","after_value","context_note","negative_match_type")),
                True,canonical(raw))]
            return list(native._originals(db,SCOPE,{(day,key):r},"100","200",wide))
        with self.assertRaises(InvalidEvidence):
            expose(row,False)
        with self.assertRaises(InvalidEvidence):
            expose(dict(row,operate_type=KW),True)
        entry,=expose(row,True)
        with self.assertRaises(InvalidEvidence):
            native._event(SCOPE,"100","200",False,entry)
        amount,item=native._event(SCOPE,"100","200",True,entry)
        self.assertIsNone(amount)
        self.assertIsNone(item["group_id"])
        self.assertIsNone(item["match_type"])
        self.assertTrue(item["campaign_negative"])
        self.assertEqual(item["object_id"],"1002")


class AtomicRepair(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.transaction.side_effect=self.transaction
        self.db.execute.side_effect=self.sql
        self.ready={name:digest("stored"+name) for name in repair._SIBLINGS}
        self.prior=dict(self.ready)
        self.reopened=False
        self.keyed={t.task_key:role for role,t in TASKS.items()}
        self.owned={}
        self.staged=Counter()
        self.requests=[]
        self.finished=[]
        self.failed=[]
        self.prev=OLD-2*S
        self.items=[SimpleNamespace(job=job,state="missing" if name in repair.PAIR else "captured")
                    for name,job in JOBS.items() for day in repair.DAYS]
        self.report=dict(plan_sha256=digest("plans"),storage="ready",unavailable_ids=[],
                         unapproved_variants={},total_scopes=49,eligible=14)
        self.enterContext(patch.object(repair.fill,"plan",return_value=(CTX,self.items,self.report)))
        self.enterContext(patch.object(repair.fill.v6_context,"current",return_value=CTX))
        self.enterContext(patch.object(repair.gaps,"connection",return_value=nullcontext((self.db,SCOPE))))
        self.enterContext(patch.object(repair.gaps,"_session",return_value=(CTX,PROFILE)))
        self.opts=self.enterContext(patch.object(repair.gaps,"connection_options",return_value={}))
        self.enterContext(patch.object(repair.gaps,"bound",return_value=SCOPE))
        self.enterContext(patch.object(span,"bound",return_value=SCOPE))
        self.enterContext(patch.object(live.Policy,"guard"))
        self.now=self.enterContext(patch.object(live,"_now",return_value=NOW))
        self.enterContext(patch.object(live,"_authorize"))
        self.lock=self.enterContext(patch.object(live,"_lock"))
        self.enqueue=self.enterContext(patch.object(queue,"enqueue",side_effect=lambda db,t:t.task_key))
        self.claim=self.enterContext(patch.object(queue,"claim",side_effect=self.take))
        self.enterContext(patch.object(queue,"renew"))
        self.enterContext(patch.object(queue,"reserve",return_value=0))
        self.enterContext(patch.object(queue,"assert_owner",side_effect=self.current))
        self.enterContext(patch.object(queue,"status",side_effect=self.state))
        self.enterContext(patch.object(queue,"fail",side_effect=self.hold))
        self.enterContext(patch.object(queue,"resume",side_effect=AssertionError("unexpected gate mutation")))
        self.enterContext(patch.object(live,"_stage",side_effect=self.stage))
        self.enterContext(patch.object(span,"complete",side_effect=self.complete))
        self.enterContext(patch.object(span.ads,"select_batches",side_effect=self.refs))
        self.enterContext(patch.object(repair.collect,"require_ad_host"))
        self.session=self.enterContext(patch.object(live,"api_session",side_effect=self.session_factory))
        self.api=MagicMock()
        self.api.authenticate.return_value="synthetic"
        self.api.clock.return_value=NOW.timestamp()
        self.api.request.side_effect=lambda send,**kw:send()
        self.crash_on=None
        self.original_diagnostic()

    def original_diagnostic(self):
        job=JOBS[KW]
        t=TASKS[KW]
        domain=digest(canonical([review._MARK,t.task_key,RUN]))
        sample=review.Review(t,RUN,domain,job,PIN)
        task=review._task(sample,TODAY)
        raw=envelope(HEAD,1465)
        meta,stats,ok=review._evaluate(sample,raw,OLD.isoformat(),REQ.policy)
        self.assertTrue(ok)
        blob=gzip.compress(raw,mtime=0)
        self.diagnostic=(task.task_key,TODAY,task.slot,"quarantine-run","failed","incomplete",1,1,1000,1465,
                         None,"intraday",OLD+S,True,1)
        self.page=(1,1000,1465,digest(raw),OLD,meta,blob,hashlib.sha256(blob).digest(),"quarantine-run")

    @contextmanager
    def transaction(self):
        before=(self.reopened,self.ready.copy(),self.finished.copy())
        try:
            yield
        except BaseException:
            self.reopened,self.ready,self.finished=before
            raise

    def sql(self,q,args=()):
        cursor=MagicMock()
        if q.startswith(review._ORIGINAL):
            self.assertFalse(self.reopened)
            cursor.fetchall.return_value=[(RUN,self.prev-S,self.prev,2)]
        elif q==review._SEEN:
            cursor.fetchall.return_value=[self.diagnostic]
        elif q==review._PAGE:
            self.assertEqual(args,(STORE,self.diagnostic[0]))
            cursor.fetchall.return_value=[self.page]
        elif q==repair._REOPEN:
            self.assertEqual(args,(STORE,TASKS[KW].task_key,RUN))
            self.assertFalse(self.reopened)
            self.reopened=True
            cursor.rowcount=1
        elif "SELECT q.task_key FROM v6.sys_capture_checkpoint" in q:
            return [(TASKS[KW].task_key,)]
        elif "SELECT EXISTS" in q:
            cursor.fetchone.return_value=(False,)
        elif "SELECT NOT EXISTS" in q or "pg_try_advisory_xact_lock" in q:
            cursor.fetchone.return_value=(True,)
        elif not q.startswith("SET "):
            self.fail("unverified SQL")
        return cursor

    def state(self,db,store,key):
        role=self.keyed[key]
        if role in self.ready:
            return dict(status="captured",batch_id=self.ready[role],reason=None)
        if role==KW and not self.reopened:
            return dict(status="failed",reason="validation",batch_id=None)
        return None

    def refs(self,*args):
        out={}
        for name,job in JOBS.items():
            for day in repair.DAYS:
                ref=span.ads.Batch(day,job.path,name)
                if name in self.ready:
                    ref=replace(ref,state="captured",batch_id=self.ready[name],source="response",
                                contract_version=repair.gaps.V3,scope_id=live._scope(job),
                                first_received_at=NOW,received_at=NOW)
                out[day,job.path,name]=ref
        return out

    def take(self,db,worker,**kw):
        role=self.keyed[kw["task_key"]]
        t=TASKS[role]
        self.assertIn(role,repair.PAIR)
        self.assertTrue(self.reopened)
        self.assertNotIn(role,self.owned)
        self.assertEqual((kw["store_id"],kw["endpoint"],kw["scope_id"],kw["phase"]),
                         (STORE,t.endpoint,t.scope_id,"manual"))
        lease=queue.Lease(STORE,t.endpoint,t.scope_id,FIRST,"manual",t.slot,role,NOW+300*S,
                          3 if role==KW else 1,RUN if role==KW else "new-target-run",0,0,None)
        self.owned[role]=lease
        return lease

    def session_factory(self,**options):
        def post(url,**kw):
            self.assertEqual(url,repair.collect.API_ORIGIN+JOBS[KW].path)
            q=kw["json"]
            role,offset=q["operate_type"],q["offset"]
            self.assertIn(role,repair.PAIR)
            options["permit"]()
            self.requests.append((role,offset))
            self.assertEqual(q,JOBS[role].request(1000,1 if not offset else 2,offset,None))
            if role==KW:
                content=envelope(HEAD if not offset else TAIL,1465)
            else:
                content=envelope([record(1700,role=TARGET)],1)
            return SimpleNamespace(content=content,status_code=200)
        self.api.transport.post.side_effect=post
        return nullcontext(self.api)

    def stage(self,db,lease,meta,raw):
        role=self.keyed[lease.task_key]
        self.assertEqual(meta["sha256"],digest(raw))
        self.assertEqual(meta["request"]["operate_type"],role)
        self.staged[role]+=1

    def current(self,db,lease):
        role=self.keyed[lease.task_key]
        n=1465 if role==KW else 1
        return replace(lease,page=self.staged[role],offset=n,total=n)

    def complete(self,db,ctx,lease,job,rows):
        name=job.operate_type
        self.assertEqual(self.staged,Counter({KW:2,TARGET:1}))
        self.assertIn(name,repair.PAIR)
        self.finished.append(name)
        self.ready[name]=digest(name)
        if self.crash_on==name:
            raise InvalidEvidence("invalid_span_projection")
        return dict(status="captured",rows=lease.total)

    def hold(self,db,lease,reason,**kw):
        self.assertEqual((reason,kw["max_attempts"]),("incomplete",1))
        self.failed.append(self.keyed[lease.task_key])
        return "failed"

    def test_real_reader_uses_two_pages_and_one_target_then_commits_together(self):
        plan=repair.execute()
        self.assertEqual(plan["requests"] if "requests" in plan else 0,0)
        self.session.assert_not_called()
        self.opts.assert_not_called()
        self.lock.assert_not_called()
        result=repair.execute(pin=plan["plan_sha256"])
        self.assertEqual((result["status"],result["requests"]),("finished",3))
        self.assertEqual(self.requests,[(KW,0),(KW,1000),(TARGET,0)])
        self.assertEqual(result["completed"][KW]["levels"],dict(campaign=12,group=1453))
        self.assertEqual(self.failed,[])
        self.assertEqual(self.finished,[KW,TARGET])
        self.assertEqual(set(self.ready),set(span.ROLES))
        self.assertEqual({k:self.ready[k] for k in self.prior},self.prior)
        self.api.authenticate.assert_called_once()
        self.assertNotIn("word-",canonical(result))

    def test_last_role_failure_rolls_back_and_holds_both_runs(self):
        pin=repair.execute()["plan_sha256"]
        self.crash_on=TARGET
        with self.assertRaisesRegex(InvalidEvidence,"invalid_span_projection"):
            repair.execute(pin=pin)
        self.assertEqual(self.finished,[])
        self.assertEqual(self.ready,self.prior)
        self.assertCountEqual(self.failed,repair.PAIR)

    def test_rejected_claim_preserves_original_run(self):
        pin=repair.execute()["plan_sha256"]
        self.claim.side_effect=lambda *a,**k:None
        result=repair.execute(pin=pin)
        self.assertEqual(result["status"],"withheld")
        self.assertFalse(self.reopened)
        self.session.assert_not_called()

    def test_wrong_pin_or_changed_prefix_or_late_start_cannot_issue_request(self):
        with self.assertRaisesRegex(InvalidEvidence,"replan_required"):
            repair.execute(pin=digest("other"))
        self.now.return_value=repair.END
        with self.assertRaisesRegex(InvalidEvidence,"campaign_repair_expired"):
            repair.execute(pin=PIN)
        self.now.return_value=NOW
        self.page=(*self.page[:7],b"changed",self.page[-1])
        with self.assertRaisesRegex(InvalidEvidence,"identity_page_corrupt"):
            repair.execute()
        self.session.assert_not_called()
        self.enqueue.assert_not_called()
        self.claim.assert_not_called()
