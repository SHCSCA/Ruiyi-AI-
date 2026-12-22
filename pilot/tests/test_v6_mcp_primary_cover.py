"""No external requests or user data. Exercise the real three-day MCP scheduler."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import date,datetime,timedelta,timezone
import os
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,call,patch

from psycopg.pq import TransactionStatus

from lx_collect_routes import Job
from v6_ad_routes import Batch,PRODUCT,QUERY,select_batches
from v6_deployment import DATABASE,DEPLOYMENT,ENV,REPORT_LIMIT_MIB
import v6_focus as focus
import v6_mcp_primary_cover as primary
import v6_recent_terms as reports
from v6_lingxing_read import TERM,AD_PRODUCT,CAMPAIGN
from v6_metrics import InvalidEvidence,PT,bounds
from v6_store import digest,canonical,scope_of


FLAG="RUIYI_MCP_PRIMARY_COVER"
SCOPE=("GOTONOVO-US",70,"987654321")
TODAY=date(2026,12,20)
ONE=timedelta(days=1)
NOW=bounds(TODAY)[0]+timedelta(hours=7,minutes=37)
STAMP=NOW-timedelta(minutes=30)
PUBLISHED=NOW-timedelta(minutes=12)
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",scope_id=focus.data_scope(SCOPE[1]),
         release_kind="focus",release_id=focus.MIN_RELEASE+1,first=TODAY-2*ONE,last=TODAY,
         batches={d:digest(str(d)) for d in (TODAY,TODAY-ONE,TODAY-2*ONE)},published=PUBLISHED)


def ref(day,kind="",at=STAMP,*,empty=False):
    job=Job(10 if kind else 6,SCOPE[1],str(day),SCOPE[2],target_type=kind)
    proof=dict(scope_of(job.path,job.filters),profile_id=SCOPE[2])
    return Batch(day,job.path,kind,"empty" if empty else "captured",batch_id=digest(job.key+str(day)),
                 scope_id=digest(canonical(proof)),received_at=at,first_received_at=at,
                 contract_version=primary._VERSION,source="response",rows=0 if empty else 5,
                 reason="intraday_as_of_release" if day==TODAY else None)


class Evidence:
    def __init__(self):
        self.autocommit=True
        self.info=SimpleNamespace(dbname=DATABASE,user=primary.LOGIN,transaction_status=TransactionStatus.IDLE)
        self.closed=False
        self.local=True
        self.size=1000
        self.now=NOW
        self.end=NOW
        self.bad=set()
        self.reads=[]
        self.measures=[]

    def transaction(self):
        return nullcontext()

    def execute(self,sql,args=None):
        self.reads.append(sql)
        if sql=="SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY":
            return
        if sql==primary._HOST:
            assert args==(DATABASE,primary.LOGIN)
            row=self.local,self.now,self.size
        elif sql=="SELECT clock_timestamp()":
            row=self.end,
        else:
            assert sql.startswith("\n    SELECT count(*)=")
            assert (args["store"],args["sid"],args["profile"])==SCOPE
            assert "d.batch_id=%(batch)s" in sql and "d.scope_id=%(scope)s" in sql
            assert "d.report_date=%(day)s" in sql and "d.ad_type='SP'" in sql
            for k in ("impressions","clicks","cost","orders","sales","units"):
                assert f"d.{k}=(d.raw_payload->>'{k}')::numeric" in sql
            assert "sales_7d" not in sql
            self.measures.append(args)
            row=args["variant"] not in self.bad,
        return SimpleNamespace(fetchone=lambda:row)


class PrimaryCover(TestCase):
    def setUp(self):
        self.db=Evidence()
        self.flags=self.enterContext(patch.dict(os.environ,{ENV:DEPLOYMENT,FLAG:"1"}))
        self.scope=self.enterContext(patch.object(primary,"_scope",return_value=SCOPE))
        self.head=self.enterContext(patch.object(primary,"head",return_value=CTX))
        self.sources={(d,PRODUCT,""):ref(d,empty=d==TODAY-ONE) for d in CTX["batches"]}
        self.sources.update({(d,QUERY,k):ref(d,k,empty=k=="target") for d in CTX["batches"]
                             for k in ("keyword","target")})
        def selection(db,ctx,first,last,profile,endpoints):
            self.assertEqual((db,ctx,profile),(self.db,CTX,SCOPE[2]))
            self.assertEqual(first,last)
            return {k:v for k,v in self.sources.items() if k[0]==first and k[1] in endpoints}
        self.select=self.enterContext(patch.object(primary.ads,"select_batches",side_effect=selection))
        self.jobs=[]
        def job(feed):
            def run(db,*,age):
                self.assertIs(db,self.db)
                self.jobs.append((feed,age))
                return {"status":"committed"}
            return run
        self.term=self.enterContext(patch.object(reports,"tick",side_effect=job(TERM)))
        self.product=self.enterContext(patch("v6_mcp_product.tick",side_effect=job(AD_PRODUCT)))
        self.brand=self.enterContext(patch("v6_mcp_brand.tick",side_effect=job(CAMPAIGN)))
        self.pause=Mock()

    def run_reports(self,gate=None):
        return reports.cycle_result(self.db,pause=self.pause,before_job=gate)

    def test_only_sp_product_is_equivalent_with_the_current_mixed_term_request(self):
        flags={k:os.getenv(k) for k in ("RUIYI_V6_BUSINESS_SCOPE","RUIYI_V6_FOCUS_RELEASE")}
        gate=Mock(return_value=None)
        cycle=self.run_reports(gate)
        self.assertEqual(cycle.states,("committed","openapi","committed")*3)
        self.assertTrue(cycle.allow_operations)
        self.assertEqual((cycle.delay,gate.call_count,self.pause.call_count),(90,10,6))
        self.assertEqual(self.jobs,[(t,i) for i in range(3) for t in (TERM,CAMPAIGN)])
        self.assertEqual(self.select.call_count,3)
        self.assertEqual([r["rows"] for r in self.db.measures],[5,0,5])
        self.assertEqual(flags,{k:os.getenv(k) for k in flags})
        self.assertFalse(primary.covered(self.db,CAMPAIGN,0))
        self.assertFalse(primary.covered(self.db,TERM,0))

    def test_disable_immediately_restores_every_original_job_and_makes_no_preflight_query(self):
        for setting in ("","0","true"):
            self.flags[FLAG]=setting
            self.assertEqual(self.run_reports().states,("committed",)*9)
        self.assertFalse(self.db.reads)
        self.select.assert_not_called()

    def test_missing_optional_package_keeps_the_legacy_collector(self):
        with patch.dict(sys.modules,{"v6_mcp_primary_cover":None}):
            self.assertEqual(self.run_reports().states,("committed",)*9)
        self.assertFalse(self.db.reads)

    def test_real_batch_selector_rejects_incomplete_page_identity_and_projection(self):
        job=Job(6,SCOPE[1],str(TODAY),SCOPE[2])
        req=job.request(1000,1,0,None)
        spec=dict(scope_of(PRODUCT,req),profile_id=SCOPE[2])
        key=digest(canonical(spec))
        bid=digest("approved")
        original=self.db.execute
        proof=[(bid,4,True)]
        pages=[(bid,1,req,4,4,STAMP)]
        def execute(sql,args=None):
            if "FROM v6.sys_batch" in sql:
                self.assertEqual(args,(*SCOPE[:2],[PRODUCT],TODAY,TODAY,PUBLISHED,PUBLISHED))
                return [(bid,PRODUCT,key,spec,SCOPE[1],"USD",primary._VERSION,STAMP,
                         "response","captured",True,4,4,1,False,TODAY,TODAY)]
            if "FROM v6.ods_response" in sql:
                return pages
            if "WITH picked AS" in sql:
                return proof
            return original(sql,args)
        self.db.execute=execute
        self.select.side_effect=select_batches
        self.assertTrue(primary.covered(self.db,AD_PRODUCT,0))
        proof[0]=bid,4,False
        self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))
        proof[0]=bid,3,True
        self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))
        proof[0]=bid,4,True
        req["report_date"]=str(TODAY-ONE)
        self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))
        pages.clear()
        self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))
        self.assertEqual(len(self.db.measures),1)

    def test_current_utc_hour_after_fall_back_and_fresh_second_close_are_distinct(self):
        self.sources[TODAY,PRODUCT,""]=ref(TODAY,at=STAMP-timedelta(hours=1))
        self.sources[TODAY-2*ONE,PRODUCT,""]=ref(TODAY-2*ONE,at=STAMP-ONE)
        cycle=self.run_reports()
        self.assertEqual(cycle.states,("committed",)*4+("openapi",)+("committed",)*4)
        self.assertEqual(self.product.call_args_list,[call(self.db,age=0),call(self.db,age=2)])
        early=datetime(2026,11,1,8,7,tzinfo=timezone.utc)
        late=early+timedelta(hours=1)
        self.assertEqual(early.astimezone(PT).hour,late.astimezone(PT).hour)
        self.assertNotEqual(primary._slot(early),primary._slot(late))

    def test_ambiguous_or_unpublished_rows_never_reuse_or_claim_a_commit(self):
        key=TODAY,PRODUCT,""
        row=self.sources[key]
        for change in (dict(state="conflict"),dict(state="unprojected"),dict(state="intraday_only"),
                       dict(source="extracted"),dict(rows=0),dict(scope_id=digest("foreign")),
                       dict(variant="keyword"),dict(day=TODAY-ONE),dict(reason=None),
                       dict(first_received_at=STAMP-ONE),dict(received_at=PUBLISHED+timedelta(seconds=1)),
                       dict(contract_version="not-v3"),dict(batch_id="invalid")):
            with self.subTest(change=change):
                self.sources[key]=replace(row,**change)
                self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))
        self.sources[key]=row
        self.db.bad={""}
        self.assertEqual(self.run_reports().states,("committed",)*9)

    def test_full_sp_keyword_and_target_pair_required_even_if_one_is_empty(self):
        def ready():
            return primary._verified_sp(self.db,CTX,SCOPE,NOW,TODAY,10)
        self.assertTrue(ready())
        self.assertEqual([p["variant"] for p in self.db.measures],["keyword","target"])
        key=(TODAY,QUERY,"target")
        row=self.sources.pop(key)
        self.assertFalse(ready())
        for change in (dict(state="missing"),dict(source="extracted"),dict(contract_version="older"),
                       dict(first_received_at=STAMP-ONE),dict(batch_id=self.sources[TODAY,QUERY,"keyword"].batch_id),
                       dict(scope_id=self.sources[TODAY,QUERY,"keyword"].scope_id)):
            self.sources[key]=replace(row,**change)
            self.assertFalse(ready())
        self.sources[key]=row
        self.db.bad={"target"}
        self.assertFalse(ready())
        # Even a completely valid SP pair does not authorize skipping SB/SD.
        self.db.bad.clear()
        self.assertTrue(ready())
        self.assertFalse(primary.covered(self.db,TERM,0))

    def test_unavailable_proof_does_not_override_429_capacity_or_collector_failures(self):
        self.select.side_effect=InvalidEvidence("unsupported_snapshot")
        self.product.side_effect=[{"status":"failed"},InvalidEvidence("mcp_rate_limited")]
        result=self.run_reports()
        self.assertEqual(result.states,("committed","failed","committed","committed","rate_limited"))
        self.assertFalse(result.allow_operations)
        self.assertEqual(result.delay,300)
        self.product.reset_mock()
        result=self.run_reports(Mock(side_effect=[None,"capacity"]))
        self.product.assert_not_called()
        self.assertEqual(result.states,("committed","capacity"))
        self.assertFalse(result.allow_operations)

    def test_deployment_binding_and_hour_rollover_are_not_eligibility(self):
        for age in (-1,3,None,False):
            self.assertFalse(primary.covered(self.db,AD_PRODUCT,age))
        self.flags[ENV]="not-the-host"
        self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))
        self.flags[ENV]=DEPLOYMENT
        self.db.local=False
        self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))
        self.db.local=True
        self.db.size=REPORT_LIMIT_MIB*1024**2
        self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))
        self.db.size=1000
        for change in (dict(sid=100),dict(stage="verified"),dict(last=TODAY-ONE),dict(scope_id=digest("old")),
                       dict(release_kind="legacy"),dict(batches={})):
            self.head.return_value={**CTX,**change}
            self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))
        self.select.assert_not_called()
        self.head.return_value=CTX
        self.db.end=NOW+timedelta(hours=1)
        self.assertFalse(primary.covered(self.db,AD_PRODUCT,0))

    def test_first_upstream_limit_stops_before_any_more_preflights_or_tasks(self):
        self.term.side_effect=InvalidEvidence("mcp_rate_limited")
        result=self.run_reports()
        self.assertEqual(result.states,("rate_limited",))
        self.assertFalse(result.allow_operations)
        self.product.assert_not_called()
        self.brand.assert_not_called()
        self.select.assert_not_called()
        self.pause.assert_not_called()
