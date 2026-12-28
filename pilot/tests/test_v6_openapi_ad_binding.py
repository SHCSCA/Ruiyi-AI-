"""Synthetic, independent receipt challenge and owner boundary for SP products."""
from datetime import date, timedelta
import gzip
import hashlib
import os
from types import SimpleNamespace
from unittest import TestCase,skipUnless
from unittest.mock import MagicMock,patch

from psycopg.errors import CheckViolation

from test_v6_ad_facts import report,LARGE,STORE,SID
import v6_openapi_ad_binding as binding
from v6_metrics import InvalidEvidence,PT,bounds
from v6_store import canonical,digest

PROFILE=str(LARGE)
SCOPE=STORE,SID,PROFILE
DAY=date(2026,12,6)
NOW=bounds(DAY)[1]+timedelta(minutes=43)
PRIOR=NOW-timedelta(hours=1)
VER= binding.VERSION+"+"+binding.V3_VERSION
JOB,TASK=binding._job(SCOPE,NOW)
PROOF=digest("proof")
FIXTURE=digest("fixture")


def request_page(rows=1,*,offset=0,total=None,token=None,extra=None,**attributes):
    values=[dict(report(JOB.path),**{"ad_id":offset+i+1,**attributes}) for i in range(rows)]
    d=dict(code=0,data=values,total=rows if total is None else total)
    if token:d["next_token"]=token
    return canonical({**d,**(extra or {})}).encode()


def query(raw,at=NOW,progress=None):
    return binding._page(JOB,progress or binding.live.collect._Progress(),raw,
                         at.astimezone(PT).isoformat(timespec="microseconds"))


class Binding(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.closed=False
        self.control=[(PRIOR,)]
        self.owner=True
        self.granted=True
        self.write=None
        self.db.execute.side_effect=self.execute
        self.enterContext(patch.object(binding,"_session",return_value=(dict(store_id=STORE,sid=SID),PROFILE)))
        self.enterContext(patch.object(binding,"bound",return_value=SCOPE))
        self.enterContext(patch.object(binding.live,"_now",return_value=NOW+timedelta(seconds=9)))
        self.enterContext(patch.object(binding.live.Policy,"guard"))
        self.enterContext(patch.object(binding.live,"ad_authorized",return_value=True))
        self.enterContext(patch.object(binding,"backfill_state",return_value="captured"))
        self.enterContext(patch.object(binding,"verify_pages"))
        self.page=query(request_page())
        binding._complete_pages(JOB,TASK,[self.page],NOW)
        self.batch=digest(canonical([STORE,JOB.path,TASK.scope_id,VER,
            [[self.page.meta["request"],self.page.observed.isoformat(),self.page.meta["sha256"],1,"complete"]]]))
        self.header=[self.scope(),NOW,NOW,1,1,NOW,NOW-timedelta(minutes=1),1]
        compressed=gzip.compress(self.page.body)
        self.receipt=[1,self.page.meta["request"],digest(canonical(self.page.meta["request"])),NOW,1,1,
                       self.page.meta["sha256"],compressed,hashlib.sha256(compressed).digest(),1]
        self.calls=[]

    def scope(self):
        return dict(binding.live.scope_of(JOB.path,JOB.filters),profile_id=PROFILE)

    def execute(self,sql,args=None):
        self.calls.append(sql)
        if sql.startswith("SET TRANSACTION"):return
        if "current_user::regrole=c.relowner" in sql:
            return SimpleNamespace(fetchone=lambda:(self.owner,))
        if "has_column_privilege" in sql:
            return SimpleNamespace(fetchone=lambda:(self.granted,))
        if "pg_try_advisory_lock" in sql or "pg_advisory_unlock" in sql:
            return SimpleNamespace(fetchone=lambda:(True,))
        if sql.startswith(binding._PENDING):
            self.assertEqual(args,(*SCOPE,JOB.path))
            return SimpleNamespace(fetchall=lambda:self.control)
        if "FROM v6.sys_contract" in sql:
            spec=binding.endpoint_contract(6,binding.V3_VERSION)
            return SimpleNamespace(fetchone=lambda:(JOB.path,spec,digest(canonical(spec))))
        if sql==binding._EVIDENCE:
            self.assertEqual(args,(STORE,SID,self.batch,JOB.path,TASK.scope_id,DAY,VER,TASK.task_key,TASK.slot))
            return SimpleNamespace(fetchall=lambda:[self.header])
        if sql==binding._RECEIPTS:
            self.assertEqual(args,(self.batch,TASK.task_key))
            return [self.receipt]
        if sql==binding._UPDATE:
            self.assertIn(binding._PENDING+" FOR UPDATE OF d",self.calls)
            self.assertEqual(args,(PROFILE,STORE,SID,PRIOR,PROFILE,JOB.path))
            if self.write is not None:raise self.write
            return SimpleNamespace(fetchall=lambda:[(STORE,SID,True,[PROFILE])])
        raise AssertionError("unexpected call")

    def test_request_exact_day_full_pages_and_nonempty_contract(self):
        self.assertEqual(self.page.meta["request"],dict(sid=SID,show_detail=1,report_date=str(DAY),length=1000))
        progress=binding.live.collect._Progress()
        first=query(request_page(total=2,token="cursor-a"),progress=progress)
        with self.assertRaises(InvalidEvidence):
            binding._complete_pages(JOB,TASK,[first],NOW)
        second=query(request_page(total=2,offset=1),progress=progress)
        self.assertEqual(binding._complete_pages(JOB,TASK,[first,second],NOW),2)
        self.assertNotIn("cursor-a",str(second.meta))
        with self.assertRaises(InvalidEvidence):
            binding._complete_pages(JOB,TASK,[first,second],NOW-timedelta(seconds=1))
        with self.assertRaises(InvalidEvidence):
            binding._complete_pages(JOB,TASK,[query(request_page(),bounds(DAY)[0])],NOW)

    def test_empty_foreign_mixed_and_wrong_business_dates_rejected(self):
        for body in (request_page(0),request_page(sid=SID+1),request_page(profileId="23"),
                     request_page(currency_code="CAD"),request_page(extra={"sid":"511"}),
                     request_page(extra={"success":False}),request_page(report_date="2026-12-05"),
                     request_page(extra={"profile_id":999}),request_page(profile_id=999)):
            with self.assertRaises((InvalidEvidence,binding.live.collect.CaptureError)):
                query(body)
        progress=binding.live.collect._Progress()
        query(request_page(total=2,token="opaque"),progress=progress)
        with self.assertRaises(binding.live.collect.CaptureError):
            query(request_page(offset=1,total=2,profile_id=12),progress=progress)

    def test_read_only_replay_and_owner_replay_after_lock(self):
        proof=binding.verify(self.db,self.batch)
        self.assertEqual(proof["status"],"eligible")
        self.assertFalse(any("UPDATE" in q for q in self.calls))
        self.assertNotIn(PROFILE,str(proof))
        self.assertNotIn("future_key",str(proof))
        out=binding.initialize(self.db,self.batch,proof["evidence_id"])
        self.assertEqual(out["status"],"registered")
        self.assertEqual(self.calls.count(binding._EVIDENCE),2)
        self.assertEqual(self.calls.count(binding._UPDATE),1)
        self.control=[]
        with self.assertRaisesRegex(InvalidEvidence,"not_pending"):
            binding.initialize(self.db,self.batch,proof["evidence_id"])
        self.assertEqual(self.calls.count(binding._UPDATE),1)

    def test_not_owner_no_grant_wrong_digest_and_rejecting_trigger(self):
        proof=binding.verify(self.db,self.batch)
        self.owner=False
        with self.assertRaisesRegex(InvalidEvidence,"owner_required"):
            binding.initialize(self.db,self.batch,proof["evidence_id"])
        self.owner=True
        with self.assertRaisesRegex(InvalidEvidence,"proof_changed"):
            binding.initialize(self.db,self.batch,PROOF)
        self.assertNotIn(binding._UPDATE,self.calls)
        self.write=CheckViolation("denied by private trigger")
        with self.assertRaisesRegex(InvalidEvidence,"ad_registration_write_rejected"):
            binding.initialize(self.db,self.batch,proof["evidence_id"])
        for sql in (binding._PENDING,binding._UPDATE):
            for clause in ("status=1","advertising_authorized IS NULL","profile_ids='{}'","g.paused"):
                self.assertIn(clause,sql)
        self.assertFalse(any("ALTER" in q or "DISABLE" in q for q in self.calls))

    def test_ods_damage_binding_drift_and_wrong_times_never_initialize(self):
        proof=binding.verify(self.db,self.batch)
        for field,bad in [(0,2),(2,digest("changed")),(4,7),(5,2),(6,FIXTURE),(8,b"bad"),(9,0)]:
            old=self.receipt[field]
            self.receipt[field]=bad
            with self.assertRaises(InvalidEvidence):
                binding.initialize(self.db,self.batch,proof["evidence_id"])
            self.receipt[field]=old
        for field,bad in [(0,dict(self.scope(),profile_id="313")),(2,PRIOR),(4,2),(6,PRIOR),(7,0)]:
            old=self.header[field]
            self.header[field]=bad
            with self.assertRaises(InvalidEvidence):
                binding.verify(self.db,self.batch)
            self.header[field]=old
        self.assertNotIn(binding._UPDATE,self.calls)

    def test_ineligible_collector_or_closed_receipt_stops_before_transport(self):
        api=MagicMock()
        self.granted=False
        with self.assertRaisesRegex(InvalidEvidence,"separate_ad_collector_required"):
            binding.capture(self.db,api)
        self.granted=True
        self.control=[]
        with self.assertRaisesRegex(InvalidEvidence,"not_pending"):
            binding.capture(self.db,api)
        self.control=[(PRIOR,)]
        with patch.object(binding.queue,"status",return_value=None):
            with self.assertRaisesRegex(InvalidEvidence,"closed_ad_receipt_exists"):
                binding.capture(self.db,api)
        api.authenticate.assert_not_called()
        api.transport.post.assert_not_called()

    def test_synthetic_two_page_challenge_writes_only_evidence_without_granting_access(self):
        api=MagicMock()
        api.request.side_effect=lambda send,**kwargs:send()
        api.clock.return_value=NOW.timestamp()+10
        api.transport.post.side_effect=[
            SimpleNamespace(content=request_page(total=2,token="page-next")),
            SimpleNamespace(content=request_page(offset=1,total=2))]
        self.enterContext(patch.object(binding.live.collect,"require_ad_host"))
        self.enterContext(patch.object(binding.live,"_now",return_value=NOW+timedelta(seconds=10)))
        self.enterContext(patch.object(binding,"backfill_state",return_value="missing"))
        self.enterContext(patch.object(binding.queue,"status",return_value=None))
        self.enterContext(patch.object(binding.queue,"enqueue",return_value=TASK.task_key))
        self.enterContext(patch.object(binding.queue,"claim",return_value=SimpleNamespace(task_key=TASK.task_key,page=0)))
        self.enterContext(patch.object(binding.queue,"renew"))
        self.enterContext(patch.object(binding.queue,"assert_owner"))
        permits=self.enterContext(patch.object(binding.queue,"reserve",return_value=0))
        inserts=self.enterContext(patch.object(binding,"ingest",
             return_value=dict(batch=self.batch,scope=TASK.scope_id,rows=2,state="captured")))
        self.enterContext(patch.object(binding.facts,"project",return_value=dict(status="projected",
                                projected_rows=2,source_rows=2)))
        checks=self.enterContext(patch.object(binding.queue,"checkpoint"))
        done=self.enterContext(patch.object(binding.queue,"finish",return_value="captured"))
        self.enterContext(patch.object(binding,"_verify",return_value=dict(status="eligible",rows=2)))
        result=binding.capture(self.db,api,token="fixture")
        self.assertEqual(result,dict(status="eligible",rows=2))
        self.assertEqual(permits.call_count,2)
        self.assertNotIn("next_token",api.transport.post.call_args_list[0].kwargs["json"])
        self.assertEqual(api.transport.post.call_args_list[1].kwargs["json"]["next_token"],"page-next")
        self.assertEqual([p.meta["capture_state"] for p in inserts.call_args.args[-1]],["complete","complete"])
        self.assertEqual([c.kwargs["offset"] for c in checks.call_args_list],[1,2])
        done.assert_called_once()
        self.assertNotIn(binding._UPDATE,self.calls)
        api.authenticate.assert_not_called()



@skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"isolated local test_* database only")
class BindingPostgres(TestCase):
    def test_verified_capture_then_blocking_trigger_and_once_only_owner_update(self):
        from test_v6_focus_schema import _target
        from v6_store import connect,install,register_dictionary
        dsn=os.environ["RUIYI_V6_INTEGRATION_DSN"]
        name=_target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('lx_source')").fetchone(),(name,None))
            install(db,STORE,SID)
            binding.queue.install(db)
            register_dictionary(db,binding.V3_VERSION)
            db.execute("""CREATE SCHEMA lx_source;
                 CREATE TABLE lx_source.binding(store_id text,sid bigint,profile_id text,marketplace text,
                         timezone text,registration_basis text);
                 CREATE TABLE v6.deployment_binding(store_id text,sid bigint,database_name text,deployment text,stage text)""")
            db.execute("""INSERT INTO lx_source.binding VALUES (%s,%s,%s,'US','America/Los_Angeles',
                          'campaign_receipt_and_scoped_mcp_read')""",SCOPE)
            db.execute("""INSERT INTO v6.deployment_binding VALUES(%s,%s,current_database(),'gotonovo-us-test','preview')""",
                       SCOPE[:2])
            db.execute("UPDATE v6.dim_stores SET updated_at=clock_timestamp()-interval '1 hour' WHERE store_id=%s",(STORE,))

            # This fixture already owns a rollback transaction. Do not issue
            # a second top-level SET TRANSACTION or connect to another host.
            class Savepoint:
                def __getattr__(self,key):
                    return getattr(db,key)
                def execute(self,sql,params=None):
                    if sql.startswith("SET TRANSACTION"):
                        return
                    return db.execute(sql,params)
            wrapper=Savepoint()
            self.enterContext(patch.object(binding,"_session",return_value=(dict(store_id=STORE,sid=SID),PROFILE)))
            self.enterContext(patch.object(binding,"bound",return_value=SCOPE))
            self.enterContext(patch.object(binding.live.Policy,"guard"))
            self.enterContext(patch.object(binding.live.collect,"require_ad_host"))
            api=MagicMock()
            api.request.side_effect=lambda send,**kwargs:send()
            api.clock.side_effect=lambda:binding.live._now(db).timestamp()
            previous=binding.live._now(db).astimezone(PT).date()-timedelta(days=1)
            api.transport.post.return_value.content=request_page(report_date=str(previous))
            for granted,profiles in ((False,[]),(None,["111"]),(True,[PROFILE])):
                db.execute("UPDATE v6.dim_stores SET advertising_authorized=%s,profile_ids=%s WHERE store_id=%s",
                           (granted,profiles,STORE))
                with self.assertRaisesRegex(InvalidEvidence,"not_pending"):
                    binding._capture(db,SCOPE,api,"fixture")
            api.transport.post.assert_not_called()
            db.execute("UPDATE v6.dim_stores SET advertising_authorized=NULL,profile_ids='{}' WHERE store_id=%s",(STORE,))
            active=binding._capture(db,SCOPE,api,"fixture")
            key=active["batch_id"]
            self.assertEqual(binding.verify(wrapper,key),active)
            self.assertEqual(binding._capture(wrapper,SCOPE,api,"fixture"),active)
            self.assertEqual(api.transport.post.call_count,1)
            self.assertEqual(db.execute("SELECT count(*) FROM v6.dwd_ad_product_daily WHERE batch_id=%s",
                                        (key,)).fetchone(),(1,))
            with db.transaction(force_rollback=True):
                db.execute("""CREATE FUNCTION v6.deny_binding() RETURNS trigger LANGUAGE plpgsql AS
                    $$ BEGIN RAISE EXCEPTION 'synthetic rejection'; END $$;
                    CREATE TRIGGER deny BEFORE UPDATE ON v6.dim_stores FOR EACH ROW EXECUTE FUNCTION v6.deny_binding()""")
                with self.assertRaisesRegex(InvalidEvidence,"write_rejected"):
                    binding.initialize(wrapper,key,active["evidence_id"])
                self.assertEqual(db.execute("SELECT advertising_authorized,profile_ids FROM v6.dim_stores").fetchone(),
                                 (None,[]))
                self.assertEqual(db.execute("SELECT tgenabled FROM pg_trigger WHERE tgname='deny'").fetchone(),("O",))
            new=binding.initialize(wrapper,key,active["evidence_id"])
            self.assertEqual(new["status"],"registered")
            self.assertEqual(db.execute("SELECT advertising_authorized,profile_ids FROM v6.dim_stores").fetchone(),
                             (True,[PROFILE]))
            with self.assertRaisesRegex(InvalidEvidence,"not_pending"):
                binding.initialize(wrapper,key,active["evidence_id"])
