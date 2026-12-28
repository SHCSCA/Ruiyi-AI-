"""Strict ad recovery never changes a published product receipt or existing ad report."""
from datetime import date,timedelta
from decimal import Decimal
from pathlib import Path
from unittest import TestCase,skipUnless
from unittest.mock import patch,MagicMock

import v6_report_gaps as gaps
import v6_gap_schema
from v6_metrics import PT,InvalidEvidence,bounds
from v6_store import connect
from test_v6_mcp_product import SCOPE,DSN,make,row,reader
from test_v6_mcp_brand import payload,sample

DAY=date(2026,11,1)
AT=bounds(DAY+timedelta(days=3))[0]
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],release_id=12,stage="preview",
         first=DAY-timedelta(days=361),last=DAY+timedelta(days=2),
         closed_through=DAY+timedelta(days=1),batches={DAY:"old"})

class Gates(TestCase):
    def test_transient_failure_reopens_reader_and_rechecks_for_another_writers_commit(self):
        with patch.object(gaps,"_scope",return_value=SCOPE),patch.object(gaps,"current",return_value=CTX), \
             patch.object(gaps,"_stamp",return_value=AT),patch.object(gaps.time,"sleep") as sleep, \
             patch.object(gaps,"_term_day",side_effect=[InvalidEvidence("mcp_connection_failed"),
                                                        {"status":"preserved"}]) as run:
            reports=list(gaps.run(MagicMock(closed=False),DAY,DAY,["terms"],write=True))
            self.assertEqual([r["status"] for r in reports],["retry","preserved"])
            sleep.assert_called_once_with(30)
            self.assertIsNot(run.call_args_list[0].args[-1],run.call_args_list[1].args[-1])

    def test_only_network_errors_retry_and_backoff_is_bounded(self):
        for reason,delays in (("mcp_connection_failed",[30,90]),("mcp_query_rejected",[]),
                              ("product_total_mismatch",[]),("business_day_changed",[])):
            with patch.object(gaps,"_scope",return_value=SCOPE),patch.object(gaps,"current",return_value=CTX), \
                 patch.object(gaps,"_stamp",return_value=AT),patch.object(gaps.time,"sleep") as sleep, \
                 patch.object(gaps,"recover",side_effect=InvalidEvidence(reason)) as recover:
                reports=list(gaps.run(MagicMock(closed=False),DAY,DAY,["sp","brand"],write=True))
                self.assertEqual([x.args[0] for x in sleep.call_args_list],delays)
                self.assertEqual(recover.call_count,len(delays)+1)
                self.assertEqual(reports[-1]["status"],"held")
                self.assertTrue(all(r["feed"]=="sp" for r in reports))

    def test_cross_check_requires_matching_day_scope_and_totals(self):
        import json
        for key,base,channel in (("sp",make([row()]),"sp"),("brand",payload([sample()]),"sbv")):
            doc=json.loads(base[0])
            sample_row=doc["data"]["data"][1]
            sample_row.update(ad_group_id="12",sponsored_type=channel)
            head=doc["data"]["data"][0]
            values=gaps.sp._values(head)
            def control():
                return gaps._confirm(SCOPE,DAY,key,reader((json.dumps(doc).encode(),None)),values)
            tool,params,_,fields=control()
            self.assertEqual(params["profile_ids"],[SCOPE[2]])
            self.assertEqual(fields,["impressions","clicks","spends","sales","orders","ad_units"])
            for k in fields:
                with patch.dict(head,{k:99}),self.assertRaises(InvalidEvidence):
                    control()
            for bad in ({"profile_id":"11"},{"store_name":"other"},{"report_date":"1999-10-10"},
                        {"sponsored_type":"sd"},{"currency_code":"EUR"}):
                with patch.dict(sample_row,bad),self.assertRaises(InvalidEvidence):
                    control()
            for change in ({"profile_ids":["11"]},{"page":2},{"with_ring":False},{"extra":"x"}):
                with self.assertRaises(InvalidEvidence):
                    gaps.verify_filter(tool,{**params,**change},SCOPE[2])

    def test_date_identity_and_bounded_ranges(self):
        self.assertEqual(gaps._validate(CTX,SCOPE,"sp",DAY,AT),DAY+timedelta(days=3))
        for instant in (AT-timedelta(seconds=1),AT+timedelta(days=364)):
            with self.assertRaises(InvalidEvidence):
                gaps._validate(CTX,SCOPE,"sp",DAY,instant)
        for changed in (dict(stage="verified"),dict(store_id="bad"),dict(sid=99),dict(batches={})):
            with self.assertRaises(InvalidEvidence):
                gaps._validate({**CTX,**changed},SCOPE,"sp",DAY,AT)
        for count,keys in [(7,["sp"]),(-1,["sp"]),(1,["sp","sp"]),(0,["other"])]:
            with self.assertRaises(InvalidEvidence):
                list(gaps.run(None,DAY,DAY+timedelta(days=count),keys))

    def test_read_before_request_and_skip_all_states_except_missing(self):
        db=MagicMock(autocommit=True)
        db.execute.return_value.fetchone.return_value=(True,)
        api=MagicMock()
        with patch.object(gaps,"current",return_value=CTX),patch.object(gaps,"_scope",return_value=SCOPE), \
              patch.object(gaps,"_stamp",return_value=AT),patch.object(gaps,"ad_days") as status:
            for state in ("invalid","partial","pending","ready","empty","intraday","unavailable"):
                status.return_value={DAY:dict(state=state)}
                self.assertEqual(gaps.recover(db,DAY,"sp",api,write=True)["existing"],state)
            status.return_value={DAY:dict(state="missing")}
            with self.assertRaisesRegex(InvalidEvidence,"history_near_capacity"):
                gaps.recover(db,DAY,"sp",api,write=True)
        api.fetch.assert_not_called()

    def test_control_cost_needs_both_brand_parts(self):
        for amount in (None,Decimal(-1),Decimal("NaN")):
            with patch.object(gaps,"_products",return_value=(AT,dict(shared_ads_sb_cost=amount,shared_ads_sbv_cost=Decimal(1)))):
                with self.assertRaisesRegex(InvalidEvidence,"missing_product_cost"):
                    gaps._control(None,CTX,"brand",DAY)

@skipUnless(DSN,"Requires isolated PG")
class OneDay(TestCase):
    def setUp(self):
        db=self.db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,"^test_[a-z0-9_]+$")
        self.enterContext(db.transaction(force_rollback=True))
        db.execute(Path(gaps.sp.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
        db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                   VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
        gaps.sp.install(db)
        gaps.brand.install(db)
        v6_gap_schema.install(db)
        self.day=db.execute("select clock_timestamp()").fetchone()[0].astimezone(PT).date()-timedelta(days=5)
        ctx=dict(CTX,first=self.day,last=self.day,closed_through=self.day,batches={self.day:"old"})
        self.enterContext(patch.object(gaps,"current",return_value=ctx))
        self.enterContext(patch.object(gaps,"_scope",return_value=SCOPE))
        self.enterContext(patch.object(gaps.sp,"bound",return_value=SCOPE))
        self.enterContext(patch("v6_partial_brand.bound",return_value=SCOPE))
        self.enterContext(patch("v6_pending_metrics.bound",return_value=SCOPE))
        self.enterContext(patch.object(gaps,"_products",return_value=(AT,dict(ads_sp_cost=Decimal("1.23"),
                             shared_ads_sb_cost=Decimal("0.00"),shared_ads_sbv_cost=Decimal("2.50")))))

    def test_two_ledgers_idempotent_at_real_receipt_time(self):
        for key,source in (("sp",make([row()])),("brand",payload([sample()]))):
            api=reader(source)
            self.assertEqual(gaps.recover(self.db,self.day,key,api)["status"],"missing")
            api.fetch.assert_not_called()
            self.assertEqual(gaps.recover(self.db,self.day,key,api,write=True)["status"],"committed")
            self.assertEqual(gaps.recover(self.db,self.day,key,api,write=True)["existing"],"ready")
            self.assertEqual(api.fetch.call_count,1)

    def test_wrong_total_and_lost_proof_cannot_commit(self):
        state=gaps.recover(self.db,self.day,"sp",reader(make([row(1),row(2)])),write=True)
        self.assertEqual(state["status"],"different_spend")
        with patch.object(gaps,"_verify",side_effect=InvalidEvidence("bad")),self.assertRaises(InvalidEvidence):
            gaps.recover(self.db,self.day,"sp",reader(make([row()])),write=True)
        for name in ("batch","item","page"):
            self.assertEqual(self.db.execute("select count(*) from lx_source.product_day_"+name).fetchone(),(0,))

    def test_different_spend_requires_separate_agreeing_header_in_same_transaction(self):
        detail=make([row(),row(2,campaign_id="820")])
        args=(self.db,self.day,"sp")
        with self.assertRaisesRegex(InvalidEvidence,"independent_daily_totals_differ"):
            gaps.recover(*args,reader(detail,make([row()])),write=True,cross_check=True)
        with patch.object(gaps,"receipt",side_effect=RuntimeError),self.assertRaises(RuntimeError):
            gaps.recover(*args,reader(detail,detail),write=True,cross_check=True)
        self.assertEqual(self.db.execute("select count(*) from lx_source.product_day_batch").fetchone(),(0,))
        result=gaps.recover(*args,reader(detail,detail),write=True,cross_check=True)
        self.assertEqual(result["spend_delta"],"-1.23")
        self.assertEqual(self.db.execute("""select count(*) from lx_source.receipt r
              join lx_source.product_day_batch b on b.capture_id=r.attrs->>'capture'
              where b.recovered and r.attrs->>'kind'='daily_spend_check'""").fetchone(),(1,))
