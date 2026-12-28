"""One original per SP role, different PT event days, no network."""
from collections import Counter
from dataclasses import replace
from datetime import date,timedelta
import gzip
import hashlib
import os
from unittest import TestCase
from unittest.mock import MagicMock,patch

from v6_metrics import PT,InvalidEvidence,bounds
from v6_store import canonical,digest
import v6_log_span as span


D=timedelta(days=1)
FIRST=date(2026,10,31)
LAST=FIRST+6*D
TODAY=LAST+5*D
NOW=bounds(TODAY)[0]+timedelta(hours=4)
STORE,SID,PROFILE="GOTONOVO-US",42,"7654321"
CTX=dict(store_id=STORE,sid=SID,stage="preview",first=TODAY-365*D,last=TODAY,published=NOW)
JOBS=span.jobs(SID,PROFILE,FIRST,LAST)
JOB=JOBS[0]
POLICY=span.live.Policy(PROFILE,(1,),hourly=())
BID=digest("original")
queue=span.queue


def row(day,job=JOB,**overrides):
    role=job.operate_type
    code="BUDGET_AMOUNT" if role=="campaigns" else "BID_AMOUNT"
    value=dict(profile_id=int(PROFILE),campaign_id=11,ad_group_id=None if role=="campaigns" else 12,
               object_id=11 if role=="campaigns" else 12 if role=="adGroups" else 13,
               operate_type=role,sponsored_type="sp",operate_time=str(day)+" 08:11:12",function_name="WebPage",
               change_type="update",operate_before=[dict(code=code,value="2.00")],
               operate_after=[dict(code=code,value="2.50")])
    if role=="campaigns":
        value["operate_after"].append(dict(code="PLACEMENT_TOP",value="20"))
    if role.startswith("negative"):
        value.update(change_type="create",operate_before=[],operate_after=[dict(code="NAME",value="black")])
    return dict(value,**overrides)


def body(rows,total=None,**extra):
    return canonical(dict(code=0,total=len(rows) if total is None else total,data=rows,**extra)).encode()


def lease(job=JOB,**changes):
    task=span.task(CTX,job)
    return replace(queue.Lease(task.store_id,task.endpoint,task.scope_id,task.report_date,task.phase,
        task.slot,"lease",NOW+timedelta(minutes=5),1,"run",0,0,None),**changes)


class MultiDay(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.side_effect=self.query
        self.enterContext(patch.object(span,"bound",return_value=(STORE,SID,PROFILE)))
        self.enterContext(patch.object(span.live,"_authorize"))
        self.enterContext(patch.object(span.live,"_now",return_value=NOW))
        self.enterContext(patch.object(span.live.Policy,"guard"))
        self.fetch=self.enterContext(patch.object(span.collect,"_fetch"))
        self.staged=[]
        self.stage=self.enterContext(patch.object(span.live,"_stage",
            side_effect=lambda db,l,m,raw:self.staged.append((dict(m),raw))))
        self.existing=False
        self.rows={}
        self.saved=[]
        self.bad=False

    def query(self,sql,args):
        cursor=MagicMock()
        if "SELECT EXISTS" in sql:
            cursor.fetchone.return_value=(self.existing,)
        elif "FROM v6.sys_batch b JOIN v6.ods_response" in sql:
            cursor.fetchall.return_value=self.saved
        elif "FULL JOIN actual" in sql:
            cursor.fetchone.return_value=(self.saved[args[3]-1][9],int(self.bad))
        elif "SELECT event_date_pst" in sql:
            return list(self.rows.items())
        else:
            self.fail("unexpected query")
        return cursor

    def receive(self,bodies,job=JOB,**opts):
        self.fetch.side_effect=[(blob,(NOW-timedelta(seconds=len(bodies)-i)).isoformat())
                                for i,blob in enumerate(bodies)]
        return span.receive(self.db,CTX,opts.get("lease",lease(job)),job,opts.get("policy",POLICY),
                            MagicMock(),"test-token")

    def test_only_explicit_history_campaign_no_action_is_preserved(self):
        note=row(FIRST,change_type=None,function_name="history",operate_before=[],operate_after=[])
        pages=self.receive([body([note,row(LAST)])])
        info=span.inspect_batch(pages,SID,version=span.V3_VERSION)
        self.assertEqual(info[4],"captured")
        self.assertEqual(info[5]["sp_history_no_action"],1)
        self.assertIsNone(pages[0].data[0]["change_type"])
        [(day,event)]=span.facts._events(note,JOB.filters,BID,1,1)
        self.assertEqual((day,event["action_type"],event["context_note"]),(FIRST,"OTHER","sp_history_no_action"))
        self.assertFalse(any(event[k] for k in ("field_changed","before_value","after_value","negative_match_type")))
        for change in (dict(operate_after=[dict(code="STATUS",value="ENABLED")]),
                       dict(function_name="WebPage"),dict(object_id=19),dict(ad_group_id=12),
                       dict(operate_before=None)):
            with self.subTest(change=change),self.assertRaises(InvalidEvidence):
                self.receive([body([note,dict(note,**change)])])
        del note["change_type"]
        with self.assertRaises(InvalidEvidence):
            self.receive([body([note])])

    def test_portfolio_empty_is_an_observation_not_a_zero_or_a_budget_change(self):
        note=row(FIRST,change_type=None,function_name="history",operate_before=[],operate_after=[])
        update=row(LAST,operate_before=[dict(code="PORTFOLIO_ID",value="151")],
                   operate_after=[dict(code="PORTFOLIO_ID",value="")])
        pages=self.receive([body([note,update])])
        issues=span.inspect_batch(pages,SID,version=span.V3_VERSION)[5]
        self.assertEqual((issues["sp_history_no_action"],issues["sp_portfolio_after_empty"]),(1,1))
        [(day,ev)]=span.facts._events(update,JOB.filters,BID,1,2)
        self.assertEqual((ev["action_type"],ev["after_value"],ev["after_numeric"]),("OTHER","",None))
        for code,value in (("PORTFOLIO_ID"," "),("BUDGET_AMOUNT",""),("STATUS","")):
            extra=dict(update,operate_before=[dict(code=code,value="147")],
                       operate_after=[dict(code=code,value=value)])
            with self.assertRaises(InvalidEvidence):
                self.receive([body([note,update,extra])])

    def test_missing_adgroup_status_does_not_invent_a_toggle_or_drop_the_bid(self):
        job=next(j for j in JOBS if j.operate_type=="adGroups")
        rec=row(FIRST,job,operate_before=[dict(code="STATUS",value="enabled"),
                        dict(code="DEFAULT_BID_AMOUNT",value="1.16")],
                operate_after=[dict(code="STATUS",value=""),dict(code="DEFAULT_BID_AMOUNT",value="0.50")])
        pages=self.receive([body([rec])],job)
        self.assertEqual(span.inspect_batch(pages,SID,version=span.V3_VERSION)[5]["sp_group_status_unreported"],1)
        status,bid=[x for _,x in span.facts._events(rec,job.filters,BID,1,1)]
        self.assertEqual((status["action_type"],status["context_note"]),("OTHER","status_not_returned"))
        self.assertEqual((bid["action_type"],bid["before_value"],bid["after_value"]),("BID_CHANGE","1.16","0.50"))
        for bad in (dict(object_id=55),dict(function_name="history"),
                    dict(operate_after=rec["operate_after"][:1]),
                    dict(operate_after=[rec["operate_after"][0],dict(code="DEFAULT_BID_AMOUNT",value="")] )):
            with self.assertRaises(InvalidEvidence):
                self.receive([body([dict(rec,**bad)])],job)

    def prepare(self,pages):
        scope=dict(span.live.scope_of(JOB.path,JOB.filters),profile_id=PROFILE)
        for p in pages:
            m=p.meta
            zipped=gzip.compress(p.body)
            self.saved.append((FIRST,LAST,len(pages),scope,"response",m["page"],m["request"],
                 digest(canonical(m["request"])),p.observed,len(p.data),m["total"],digest(p.body),zipped,
                 hashlib.sha256(zipped).digest()))
        count=sum(len(p.data) for p in pages)
        status="captured" if count else "empty"
        self.rows=Counter(span.facts._pacific(r["operate_time"]).date() for p in pages for r in p.data)
        info=dict(first=str(FIRST),last=str(LAST),state=status,rows=count,scope=span.live._scope(JOB),
                  endpoint=span.ads.LOG,batch=BID)
        self.ingest=self.enterContext(patch.object(span,"ingest",return_value=info))
        self.project=self.enterContext(patch.object(span.facts,"project",return_value=dict(status="projected",
                   source_rows=count,projected_rows=count*2)))
        self.clean=self.enterContext(patch.object(span.live,"_cleanup"))
        self.update=self.enterContext(patch.object(queue,"_update"))
        self.enterContext(patch.object(queue,"renew"))
        self.enterContext(patch.object(queue,"assert_owner",
                                 return_value=lease(page=len(pages),offset=count,total=count)))
        self.refs={(d,JOB.path,JOB.operate_type):span.ads.Batch(d,JOB.path,JOB.operate_type,state=status,
                   scope_id=info["scope"],batch_id=BID,source="response",
                   contract_version=span.VERSION+"+"+span.V3_VERSION,first_received_at=pages[0].observed,
                   received_at=pages[-1].observed,rows=count) for d in span.days(FIRST,LAST)}
        self.picker=self.enterContext(patch.object(span.ads,"select_batches",return_value=self.refs))

    def test_exact_seven_scopes_unique_role_and_date_keys(self):
        self.assertEqual(len(JOBS),7)
        self.assertEqual({j.operate_type for j in JOBS},set(span.ROLES))
        self.assertEqual(len({span.task(CTX,j).task_key for j in JOBS}),7)
        for job in JOBS:
            self.assertEqual((job.first,job.last,job.endpoint_id,job.sponsored_type),(FIRST,LAST,1,"sp"))
            normal=span.Job(1,SID,str(FIRST),PROFILE,sponsored_type="sp",operate_type=job.operate_type)
            self.assertEqual(span.live._scope(job),span.live._scope(normal))
            self.assertNotEqual(span.task(CTX,job).scope_id,span.live._scope(job))
            self.assertEqual(job.request(1000,2,123,None),dict(sid=SID,sponsored_type="sp",log_source="all",
                 operate_type=job.operate_type,start_date=str(FIRST),end_date=str(LAST),length=1000,offset=123))
        task=span.task(CTX,JOB)
        self.assertEqual((task.phase,task.report_date,task.slot),("manual",FIRST,bounds(LAST)[1]))
        self.assertNotEqual(task.task_key,span.task(CTX,replace(JOB,end_date=str(LAST-D))).task_key)
        for bad in (FIRST,FIRST-D,LAST+D):
            with self.assertRaises(InvalidEvidence):
                span.jobs(SID,PROFILE,FIRST,bad)
        for bad in (dict(operate_type="portfolios"),dict(sponsored_type="sb"),dict(endpoint_id=3)):
            with self.assertRaises(ValueError):
                replace(JOB,**bad)

    def test_one_offset_chain_for_all_days_and_one_batch_for_multiple_fields(self):
        blobs=[body([row(FIRST)],2),body([row(LAST)],2)]
        pages=self.receive(blobs)
        self.assertEqual([c.args[3]["offset"] for c in self.fetch.call_args_list],[0,1])
        self.assertEqual([p.body for p in pages],blobs)
        self.assertEqual([p.meta["capture_state"] for p in pages],["complete","complete"])
        self.prepare(pages)
        result=span.complete(self.db,CTX,lease(),JOB,pages)
        self.assertEqual((result["status"],result["scope"],result["rows"]),("captured","span",2))
        self.assertEqual(result["event_days"],[str(FIRST),str(LAST)])
        self.assertEqual(len(result["days_without_events"]),5)
        self.assertIsNone(result["rows_by_day"][str(FIRST+D)])
        self.assertEqual(result["independent_empty_days"],[])
        self.ingest.assert_called_once_with(self.db,STORE,SID,pages,version=span.V3_VERSION)
        self.project.assert_called_once_with(self.db,BID)
        self.picker.assert_called_once_with(self.db,CTX,FIRST,LAST,PROFILE,[JOB.path])
        self.clean.assert_called_once()
        self.update.assert_called_once()

    def test_empty_span_never_becomes_seven_independent_empty_queries(self):
        pages=self.receive([body([])])
        self.prepare(pages)
        result=span.complete(self.db,CTX,lease(),JOB,pages)
        self.assertEqual((result["status"],result["rows"],result["event_days"]),("empty",0,[]))
        self.assertEqual(result["independent_empty_days"],[])
        self.assertEqual(result["days_without_events"],result["days"])
        self.assertTrue(all(v is None for v in result["rows_by_day"].values()))
        self.project.assert_not_called()

    def test_all_roles_and_pacific_offset_boundaries(self):
        for job in JOBS:
            self.assertEqual(len(self.receive([body([row(FIRST,job)])],job)),1)
        observed=[row(FIRST,operate_time=t) for t in ("2026-11-01T01:05:00-07:00",
                  "2026-11-01T01:05:00-08:00","2026-11-07T07:59:59Z")]
        _,daily=span._pages(JOB,self.receive([body(observed)]))
        self.assertEqual(daily,{FIRST+D:2,LAST:1})
        for bad in ("2026-11-01 01:05:00","2026-11-07T08:00:00Z","2026-10-31T06:59:59Z"):
            with self.assertRaises(InvalidEvidence):
                self.receive([body([row(FIRST,operate_time=bad)])])

    def test_failed_or_foreign_scope_and_unstable_pages_not_accepted(self):
        for change in (dict(sid=777),dict(profile_id=778),dict(profileId=991),dict(sponsored_type="sd"),
                       dict(operate_type="keywords"),dict(report_date=str(LAST)),dict(currency_code="EUR")):
            with self.assertRaises(InvalidEvidence):
                self.receive([body([row(FIRST,**change)])])
        for extra in (dict(profile_id=991),dict(sid=999),dict(end_date=str(FIRST)),dict(success=False),
                      dict(operate_type="targets"),dict(error_details="partial")):
            with self.assertRaises(InvalidEvidence):
                self.receive([body([],**extra)])
        self.stage.assert_not_called()
        for blobs in ([body([row(FIRST)],2),body([row(LAST)],3)],
                      [body([row(FIRST)],2),body([row(FIRST)],2)],[body([],2)]):
            with self.assertRaises(span.collect.CaptureError):
                self.receive(blobs)

    def test_original_field_type_corruption_scope_injection_and_lease_guard(self):
        with self.assertRaises(InvalidEvidence):
            self.receive([body([row(FIRST,campaign_id="wrong")])])
        self.fetch.reset_mock()
        with self.assertRaises(InvalidEvidence):
            self.receive([],lease=lease(JOBS[1]))
        with self.assertRaises(InvalidEvidence):
            self.receive([],policy=replace(POLICY,ads=(1,3)))
        self.existing=True
        with self.assertRaisesRegex(InvalidEvidence,"already_observed"):
            self.receive([])
        self.fetch.assert_not_called()

    def test_restore_checks_every_offset_without_transport(self):
        pages=self.receive([body([row(FIRST)],2),body([row(LAST)],2)])
        saved=lease(page=2,offset=2,total=2)
        self.fetch.reset_mock()
        with patch.object(span.live,"_restore",return_value=iter(self.staged)):
            self.assertEqual(span.receive(self.db,CTX,saved,JOB,POLICY),pages)
        self.staged[1][0]["request"]["offset"]=0
        with patch.object(span.live,"_restore",return_value=iter(self.staged)),self.assertRaises(queue.PageDrift):
            span.receive(self.db,CTX,saved,JOB,POLICY)
        self.fetch.assert_not_called()
        self.assertEqual(self.stage.call_count,2)

    def test_missing_date_wrong_projection_or_edited_page_never_finishes(self):
        pages=self.receive([body([row(FIRST)])])
        self.prepare(pages)
        key=(FIRST+D,JOB.path,JOB.operate_type)
        ref=self.refs[key]
        self.refs[key]=replace(ref,batch_id=digest("different"))
        with self.assertRaisesRegex(InvalidEvidence,"invalid_span_selection"):
            span.complete(self.db,CTX,lease(),JOB,pages)
        self.refs[key]=ref
        self.rows={LAST:1}
        with self.assertRaisesRegex(InvalidEvidence,"invalid_span_projection"):
            span.complete(self.db,CTX,lease(),JOB,pages)
        self.rows={FIRST:1}
        self.bad=True
        with self.assertRaisesRegex(InvalidEvidence,"row_readback_mismatch"):
            span.complete(self.db,CTX,lease(),JOB,pages)
        self.existing=True
        with self.assertRaisesRegex(InvalidEvidence,"already_observed"):
            span.complete(self.db,CTX,lease(),JOB,pages)
        self.clean.assert_not_called()
        self.update.assert_not_called()


class SpanPostgres(TestCase):
    def test_seven_originals_cover_same_dates_without_daily_copies(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires fresh, local disposable PostgreSQL")
        from test_v6_focus_schema import _target
        from v6_store import connect,install
        import v6_ad_field_census as census
        import v6_worker
        name=_target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),(name,None))
            install(db,STORE,SID)
            queue.install(db)
            v6_worker.install(db)
            census.install(db)
            now=span.live._now(db)
            today=now.astimezone(PT).date()
            first,last=today-8*D,today-5*D
            ctx=dict(CTX,first=today-365*D,last=today)
            with patch.object(span,"bound",return_value=(STORE,SID,PROFILE)), \
                 patch.object(span.live,"_authorize"),patch.object(span.live.Policy,"guard"):
                for job in span.jobs(SID,PROFILE,first,last):
                    key=queue.enqueue(db,span.task(ctx,job))
                    owned=queue.claim(db,"test",store_id=STORE,task_key=key)
                    entries=[row(first,job),row(last,job)] if job.operate_type=="campaigns" else []
                    with patch.object(span.collect,"_fetch",return_value=(body(entries),now.isoformat())):
                        pages=span.receive(db,ctx,owned,job,POLICY,MagicMock(),"test-token")
                    result=span.complete(db,ctx,owned,job,pages)
                    self.assertEqual(result["rows"],len(entries))
                    self.assertEqual(result["independent_empty_days"],[])
            refs=span.ads.select_batches(db,{**ctx,"published":span.live._now(db)},first,last,PROFILE,[JOB.path])
            self.assertEqual(len(refs),4*7)
            self.assertEqual(len({r.batch_id for r in refs.values()}),7)
            self.assertEqual(db.execute("SELECT count(*) FROM v6.ods_response").fetchone(),(7,))
            self.assertEqual(db.execute("SELECT count(*) FROM v6.ods_record").fetchone(),(2,))
            self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_product_inflight").fetchone(),(0,))
