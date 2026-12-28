"""Single-day full-store comparisons. All channel splits and receipts are synthetic."""
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import v6_ad_cost_check as costs
from v6_metrics import PERFORMANCE, InvalidEvidence, bounds
from v6_release import product_scope
from v6_store import digest, scope_of
import test_v6_brand_routes as brand
import test_v6_mcp_product_routes as sp
from test_v6_store import DSN, SID, page


PATH="/api/v2/ads/store-cost-check"
DAY=date(2026,12,15)
AT=bounds(DAY)[0]+timedelta(hours=4)
BATCH=digest("pinned-day")
STORE=sp.SHOP
ARGS=dict(store_id=STORE,release_id=537,day=str(DAY))
SCOPE=scope_of(PERFORMANCE,page([],day=str(DAY)).meta["request"])
CTX=dict(store_id=STORE,sid=SID,scope_id=product_scope(SID),stage="preview",release_id=537,
         first=DAY,last=DAY,batches={DAY:BATCH},published=AT+timedelta(minutes=1))


class CostCheck(unittest.TestCase):
    def setUp(self):
        self.ctx=CTX.copy()
        self.product=[BATCH,AT,AT+timedelta(seconds=5),SCOPE,3,3,2,2,True,
                      D("920.36"),D("26.87"),D("61.67"),D("0.00")]
        self.sp={DAY:sp.seal(DAY,3,live=True)}
        self.brands={DAY:sp.seal(DAY,3,live=True)}
        self.ads=[3,3,3,D("1141.47")]
        self.campaigns=[brand.row(DAY,"1",cost="100.00",asins=[]),
                        brand.row(DAY,"2",kind="SBV",cost="48.79",ordinal=3),
                        brand.row(DAY,"3",kind="UNKNOWN",cost="0",ordinal=4)]
        self.db=MagicMock()
        self.db.info.dbname=costs.DATABASE
        self.queries=[]
        def execute(sql,params=None):
            self.queries.append((sql,params))
            if "SET TRANSACTION" in sql:
                return
            if "v6.dwd_product_performance_daily" in sql:
                return SimpleNamespace(fetchone=lambda:self.product)
            if "lx_source.product_day_item" in sql:
                return SimpleNamespace(fetchone=lambda:self.ads)
            if "lx_source.brand_day_item" in sql:
                return self.campaigns
            self.fail("Unexpected query")
        self.db.execute.side_effect=execute
        self.conn=self.enterContext(patch.object(costs,"connect",return_value=nullcontext(self.db)))
        self.ctx_read=self.enterContext(patch.object(costs,"current",return_value=self.ctx))
        self.binding=self.enterContext(patch.object(costs,"bound",return_value=(STORE,SID,sp.PROFILE)))
        self.selected=self.enterContext(patch.object(costs.sp,"_selected",return_value=self.sp))
        self.brand_read=self.enterContext(patch.object(costs.brand,"_selected",return_value=self.brands))
        app=FastAPI()
        app.include_router(costs.router)
        self.client=self.enterContext(TestClient(app))

    def request(self,**changes):
        params={**ARGS,**changes}
        return self.client.get(PATH,params={k:v for k,v in params.items() if v is not None})

    def read(self,**changes):
        reply=self.request(**changes)
        self.assertEqual(reply.status_code,200,reply.text[:150])
        self.assertEqual(reply.headers["cache-control"],"no-store")
        return reply.json()

    def test_day_scope_amounts_and_times(self):
        data=self.read()
        self.assertEqual(set(data),{"store_id","release_id","stage","day","timezone","currency","scope",
                                    "product_received_at","channels"})
        self.assertEqual((data["day"],data["release_id"],data["scope"],data["stage"]),
                         (str(DAY),537,"store","preview"))
        self.assertEqual(data["product_received_at"],"2026-12-15T04:00:00-08:00")
        self.assertEqual([r["channel"] for r in data["channels"]],["SP","SB","SBV","SD"])
        self.assertEqual([(r["product_cost"],r["report_cost"],r["difference"],r["status"])
                          for r in data["channels"]],[("920.36","1141.47","-221.11","different"),
                          ("26.87","100.00","-73.13","different"),("61.67","48.79","12.88","different"),
                          ("0.00",None,None,"unavailable")])
        self.assertEqual([r["report_received_at"] for r in data["channels"]],
                         ["2026-12-15T00:00:45-08:00"]*3+[None])
        for secret in (BATCH,"profile_id","campaign_id","ad_id",self.sp[DAY]["capture_id"]):
            self.assertNotIn(secret,str(data))
        self.db.transaction.assert_called_once()
        self.assertIn("REPEATABLE READ READ ONLY",self.queries[0][0])
        self.ctx_read.assert_called_once_with(self.db,STORE,release_id=537)
        for select in (self.selected,self.brand_read):
            select.assert_called_once_with(self.db,self.ctx,sp.PROFILE,DAY,DAY)
        sql,scope=self.queries[1]
        self.assertEqual((scope["release"],scope["day"],scope["batch"]),(537,DAY,BATCH))
        for required in ("v6.sys_release_day","v6.ods_record","count(DISTINCT d.child_asin)",
                         "d.captured_at=b.received_at","_lx_ref_v1"):
            self.assertIn(required,sql)
        self.assertNotIn("seller_skus",sql)
        self.assertNotIn("child_asin",self.queries[2][0])
        self.assertEqual(self.queries[2][1],(STORE,self.sp[DAY]["capture_id"]))

    def test_exact_zero_missing_null_and_unclassified_cost(self):
        self.product[9:]=[D("0.00"),D("100.0001"),D("48.79"),None]
        self.ads[-1]=D(0)
        ad,sb,sbv,sd=self.read()["channels"]
        self.assertEqual((ad["status"],ad["report_cost"],ad["difference"]),("matched","0","0.00"))
        self.assertEqual((sb["status"],sb["difference"]),("different","0.0001"))
        self.assertEqual(sbv["status"],"matched")
        self.assertIsNone(sd["product_cost"])
        self.campaigns[-1]=brand.row(DAY,"3",kind="MIXED",cost="0.01",ordinal=4)
        for row in self.read()["channels"][1:3]:
            self.assertEqual((row["status"],row["report_cost"],row["difference"]),("unsplit",None,None))
        self.campaigns[-1]=brand.row(DAY,"3",kind="UNKNOWN",cost=None,ordinal=4)
        self.assertEqual(self.read()["channels"][1]["status"],"unsplit")
        self.campaigns=self.campaigns[:1]
        self.brands[DAY]=sp.seal(DAY,1)
        self.product[9]=None
        ad,sb,sbv,_=self.read()["channels"]
        self.assertEqual((ad["status"],ad["report_cost"],ad["difference"]),("unavailable","0",None))
        self.assertEqual(sbv["status"],"empty")
        self.assertEqual(sb["report_received_at"],sbv["report_received_at"])
        self.assertEqual(sb["report_received_at"],"2026-12-16T00:00:45-08:00")

    def test_independent_reports_missing_empty_pending_partial_and_later_receipts(self):
        self.sp.clear()
        self.brands.clear()
        for row in self.read()["channels"][:3]:
            self.assertEqual((row["status"],row["report_received_at"]),("missing",None))
        self.sp[DAY]=sp.pending(DAY,sp.identity())
        self.brands[DAY]=sp.pending(DAY,brand.entity())
        for row in self.read()["channels"][:3]:
            self.assertEqual((row["status"],row["difference"],row["report_cost"]),("pending",None,None))
            self.assertIsNotNone(row["report_received_at"])
        self.sp[DAY]=sp.partial(DAY,sp.conversion(),sp.priced(child=None,cost="920.36"))
        self.brands[DAY]=brand.partial(DAY,brand.exposure(),brand.priced("82"))
        ad,sb,sbv,_=self.read()["channels"]
        self.assertEqual((ad["status"],ad["report_cost"],ad["difference"]),("partial","920.36",None))
        for row in (sb,sbv):
            self.assertEqual((row["status"],row["report_cost"],row["difference"]),("partial",None,None))
        self.assertFalse(any("_day_item" in sql for sql,args in self.queries))
        self.sp[DAY]=sp.seal(DAY,0)
        self.brands[DAY]=sp.seal(DAY,0)
        self.campaigns=[]
        self.assertTrue(all(r["status"]=="empty" and r["report_cost"] is None
                            for r in self.read()["channels"][:3]))

    def test_bad_batch_time_scope_and_duplicate_ledger_rows_fail_closed(self):
        original=self.product.copy()
        for index,value in [(0,"old"),(1,bounds(DAY)[0]-timedelta(seconds=1)),(1,AT+timedelta(hours=3)),
                            (2,AT+timedelta(days=1)),(3,{}),(4,7),(5,4),(7,1),(8,False),(9,D("NaN"))]:
            self.product=original.copy()
            self.product[index]=value
            self.assertEqual(self.request().status_code,503)
        self.product=original
        self.ads[1]=2
        self.assertEqual(self.request().status_code,503)
        self.ads[1]=3
        self.campaigns.pop()
        self.assertEqual(self.request().status_code,503)
        self.sp[DAY]=sp.partial(DAY,sp.conversion(),sp.conversion("2"))
        self.assertEqual(self.request().status_code,503)

    def test_input_and_pinned_store_checks(self):
        for change in (dict(day=None),dict(store_id=None),dict(release_id=None),dict(channel="SP"),
                       dict(day=[str(DAY)]*2),dict(release_id="0537"),dict(day="20261215"),dict(sid=SID)):
            self.assertEqual(self.request(**change).status_code,422)
        self.assertEqual(self.request(store_id="other").status_code,403)
        self.conn.assert_not_called()
        self.assertEqual(self.request(day=str(DAY-timedelta(days=1))).status_code,422)
        for change in (dict(stage="verified"),dict(sid=1),dict(release_id=9)):
            with patch.dict(self.ctx,change):
                self.assertEqual(self.request().status_code,403)
        self.db.info.dbname="wrong"
        self.assertEqual(self.request().status_code,503)
        self.selected.assert_not_called()


@unittest.skipUnless(DSN,"isolated PostgreSQL only")
class CostQuery(unittest.TestCase):
    def test_original_and_referenced_product_payloads_match_one_published_day(self):
        from test_v6_source_reference import report_rows
        from v6_store import _product_reference, connect, ingest, install
        from v6_reconcile import compare_repeated_day
        from v6_release import append, install as release_install
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r'^(test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$')
            install(db,STORE,SID)
            release_install(db)
            now=db.execute("SELECT clock_timestamp()").fetchone()[0]-timedelta(minutes=1)
            day=now.date()-timedelta(days=5)
            def one(age):
                sample=list(report_rows())
                sample[0].update(shared_ads_sb_cost="0.23",shared_ads_sbv_cost="0.37",
                                 ads_sd_cost="1.00",spend="5.20")
                return ingest(db,STORE,SID,[page(sample,day=str(day),
                    at=(now+timedelta(seconds=age)).isoformat())])["batch"]
            batch,other=one(1),one(4)
            self.assertEqual(compare_repeated_day(db,STORE,batch,other)["outcome"],"matched")
            ctx=append(db,STORE,product_scope(SID),{day:batch})
            ctx.update(store_id=STORE,sid=SID,scope_id=product_scope(SID))
            original=costs._products(db,ctx,day)
            self.assertEqual(list(original[1].values()),[D("4.60"),D("0.23"),D("0.37"),D("1")])
            db.execute(f"UPDATE v6.dwd_product_performance_daily SET raw_payload={_product_reference('raw_payload')} "
                       "WHERE batch_id=%s AND NOT (raw_payload ? '_lx_ref_v1')",(batch,))
            self.assertEqual(costs._products(db,ctx,day),original)
            db.execute("UPDATE v6.dwd_product_performance_daily SET ads_sp_cost=11 WHERE batch_id=%s",(batch,))
            with self.assertRaises(InvalidEvidence):
                costs._products(db,ctx,day)
