"""Verify one ordinary log request and archive on a rollback-only PostgreSQL fixture."""
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from unittest import TestCase,skipUnless
from unittest.mock import patch
import os

import v6_lingxing_read as wire
import v6_log_supplement as ops
import v6_execution_routes as ex
from v6_store import connect,canonical
from v6_metrics import PT,InvalidEvidence
from test_v6_execution_routes import SCOPE,source


DSN=os.getenv("RUIYI_V6_INTEGRATION_DSN")


@skipUnless(DSN,"requires a disposable PG")
class SupplementPG(TestCase):
    def setUp(self):
        db=self.db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,"^test_[a-z0-9_]+$")
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("select to_regnamespace('lx_source')").fetchone()[0])
        db.execute(Path(wire.__file__).with_name("v6_lingxing_pg.sql").read_text('utf-8'))
        db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                  VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
        self.now=ops._stamp(db)
        self.day=self.now.astimezone(PT).date()-timedelta(days=2)
        self.row=source(id=555,from_source="网页操作",old_logs=["状态 : 手动"],new_logs=["状态 : 暂停"],
                        local_time=f"{self.day} 09:21:00")
        self.enterContext(patch.object(ops,"snapshot",return_value=nullcontext()))
        self.enterContext(patch.object(wire,"bound",return_value=SCOPE))
        self.enterContext(patch.object(ops,"_guard",return_value=(self.day+timedelta(days=2),"fixture")))
        self.reader=self.enterContext(patch.object(ops,"_Bounded"))
        self.enterContext(patch.object(wire,"Reader",side_effect=AssertionError("no network")))

    def response(self,items):
        body=dict(success=True,code=1,data=items,recordsFiltered=len(items))
        self.reader.return_value.fetch.return_value=canonical(dict(success=True,code=1,data=body)).encode(),body

    def run_log(self):
        return ops._review(self.db,SCOPE,self.day,True)

    def primary_bid(self,day,row):
        query=wire.request(wire.LOG,SCOPE[2],day,day,operate_type=["bid"])
        filters={k:v for k,v in query.items() if k!="page"}
        body=dict(code=1,success=True,recordsFiltered=1,data=[row])
        original=canonical(dict(code=1,success=True,data=body)).encode()
        records=wire.business(body,wire.LOG,SCOPE[0],SCOPE[2],day,day)
        packet=(original,self.now,query,records)
        wire.store_pages(self.db,SCOPE,wire.LOG,day,day,(filters,[packet],1))

    def stats(self):
        return self.db.execute("""select (select count(*) from lx_source.receipt),
                (select count(*) from lx_source.ad_capture),(select count(*) from lx_source.ad_page),
                (select count(*) from lx_source.ad_row)""").fetchone()

    def test_exact_replay_never_merges_into_legacy_budget_ledger(self):
        self.assertIsNone(ops._review(self.db,SCOPE,self.day,False))
        self.reader.assert_not_called()
        self.response([self.row])
        result=self.run_log()
        self.assertEqual((result["source"],result["rows"],result["pages"]),("new",1,1))
        self.assertEqual(self.stats(),(1,1,1,1))
        self.assertEqual(self.run_log(),dict(result,source="archive"))
        self.reader.return_value.fetch.assert_called_once()
        self.assertFalse(self.db.execute(ex._CAPTURES,(*SCOPE,[result["capture"]])).fetchall())
        self.db.execute("update lx_source.ad_row set raw_payload=jsonb_set(raw_payload,'{code}','\"FAIL\"'::jsonb)")
        with self.assertRaises(InvalidEvidence):
            self.run_log()
        self.reader.return_value.fetch.assert_called_once()

    def test_empty_is_stable_and_distinct_from_missing(self):
        self.response([])
        result=self.run_log()
        self.assertEqual(self.stats(),(1,1,1,0))
        self.assertEqual(result["events"],[])
        self.assertEqual(self.run_log()["source"],"archive")
        self.reader.return_value.fetch.assert_called_once()

    def test_invalid_page_or_rollback_leaves_no_business_data(self):
        self.response([dict(self.row,store_country="CA")])
        with self.assertRaises(InvalidEvidence):
            self.run_log()
        self.assertEqual(self.stats(),(0,0,0,0))
        self.response([self.row])
        with patch.object(ops,"_stored",side_effect=[None,None,InvalidEvidence("readback")]):
            with self.assertRaises(InvalidEvidence):
                self.run_log()
        self.assertEqual(self.stats(),(0,0,0,0))

    def test_intraday_same_hour_and_then_close_never_double_count(self):
        import v6_operation_view as view
        from datetime import datetime,timezone
        stamp=datetime.combine(self.day,datetime.min.time(),PT).astimezone(timezone.utc)+timedelta(hours=12)
        self.response([self.row])
        def save_at_simulated_instant(*args,**kwargs):
            result=wire.store_pages(*args,**kwargs)
            self.db.execute("UPDATE lx_source.ad_capture SET reviewed_at=last_seen WHERE capture_id=%s",
                            (result["capture_id"],))
            return result
        with patch.object(ops,"_guard",return_value=(self.day,"live")),patch.object(ops,"_stamp",return_value=stamp),\
                patch.object(ops,"store_pages",side_effect=save_at_simulated_instant):
            self.assertEqual(ops._review(self.db,SCOPE,self.day,True,intraday=True)["source"],"new")
            self.assertEqual(ops._review(self.db,SCOPE,self.day,True,intraday=True)["source"],"archive")
        self.assertEqual(self.reader.return_value.fetch.call_count,1)
        self.assertEqual(view._dates(self.db,SCOPE,self.day,self.day),[(self.day,1,True)])
        with patch.object(ops,"_guard",return_value=(self.day,"live")),patch.object(ops,"_stamp",return_value=stamp+timedelta(hours=1)):
            self.assertEqual(ops._review(self.db,SCOPE,self.day,True,intraday=True)["source"],"unchanged")
        self.assertEqual(self.stats(),(1,1,1,1))
        for events in ([],[dict(self.row,adGroupId="99")],[dict(self.row,code="FAIL")]):
            self.response(events)
            with self.assertRaisesRegex(InvalidEvidence,"changed_prior_operation"):
                self.run_log()
        self.response([self.row,dict(self.row,id=556)])
        result=self.run_log()
        self.assertEqual(result["source"],"new")
        self.assertEqual(self.stats(),(2,2,2,3))
        self.assertEqual(view._dates(self.db,SCOPE,self.day,self.day),[(self.day,2,False)])
        base=dict(items=[],start_date=self.day,end_date=self.day,ad_type=None,campaign_id=None,group_id=None)
        data=view._operations(self.db,SCOPE,base)
        self.assertEqual((data["total"],data["intraday_days"]),(2,[]))

    def test_event_occurring_in_both_sources_is_marked_and_conflicts_are_not_silent(self):
        import v6_operation_view as view
        row=dict(self.row,adGroupId="501",targetId="502",operate_object="auto_target",
                 targeting_text="auto",old_logs=["竞价 : 广告组默认竞价","状态 : 启用"],
                 new_logs=["竞价 : 1.50","状态 : 暂停"])
        self.response([row,dict(row,id="561",adGroupId="111")])
        self.run_log()
        self.primary_bid(self.day,row)
        ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],release_id=5,stage="preview",
                 first=self.day,last=self.day,published=self.now-timedelta(hours=1))
        with patch.object(view,"bound",return_value=SCOPE),patch.object(ex,"bound",return_value=SCOPE), \
                patch.object(ex,"DATABASE",self.db.info.dbname):
            base=ex.read(self.db,ctx,self.day,self.day,"SB","230","501",SCOPE[2])
            main,=base["items"]
            r=view.attach(self.db,ctx,base,SCOPE[2])
            self.assertEqual(r["operations"]["total"],1)
            item,=r["operations"]["items"]
            self.assertTrue(item["shared_event"])
            self.assertEqual(set(item["categories"]),{"state","bid"})
            self.assertNotIn("user_name",str(r))
            self.assertNotIn("Private_Name",str(r))
            self.assertNotIn("raw_payload",str(r))
            with self.assertRaises(InvalidEvidence):
                view.attach(self.db,ctx,base,"other")
            bad=dict(base,items=[dict(main,group_id="22")])
            self.assertEqual(view.attach(self.db,ctx,bad,None)["operations_error"],"invalid_operation_receipt")
            with patch.object(view,"_MAX_SCAN",1):
                self.assertEqual(view.attach(self.db,ctx,base,None)["operations_error"],"range_too_large")

    def test_only_the_authorized_group_can_affect_counts_in_a_shared_campaign(self):
        import v6_operation_view as view
        owned=dict(self.row,adGroupId="501",targetId="502",operate_object="auto_target",sponsored_type="sp",
                   targeting_text="auto",old_logs=["竞价 : 1"],new_logs=["竞价 : 2"])
        other=dict(owned,id=560,adGroupId="602")
        campaign=dict(self.row,id=561,sponsored_type="sp",old_logs=["每日预算 : 919"],new_logs=["每日预算 : 977"])
        mixed=dict(owned,id=562,old_logs=["搜索结果顶部（首页） : 40"],new_logs=["搜索结果顶部（首页） : 81"])
        self.response([owned,other,campaign,mixed])
        self.run_log()
        self.primary_bid(self.day,owned)
        self.primary_bid(self.day,other)
        query=wire.request(wire.LOG,SCOPE[2],self.day,self.day,operate_type=["budget"],
                           module_name=["TimingTactics"],campaign_id=["230"])
        filters={k:v for k,v in query.items() if k!="page"}
        body=dict(code=1,success=True,recordsFiltered=1,data=[dict(campaign,from_source="分时策略")])
        original=canonical(dict(code=1,success=True,data=body)).encode()
        records=wire.business(body,wire.LOG,SCOPE[0],SCOPE[2],self.day,self.day)
        wire.store_pages(self.db,SCOPE,wire.LOG,self.day,self.day,(filters,[(original,self.now,query,records)],1))
        ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],release_id=5,stage="preview",first=self.day,last=self.day,
                 published=self.now-timedelta(hours=1))
        with patch.object(view,"bound",return_value=SCOPE),patch.object(ex,"bound",return_value=SCOPE), \
                patch.object(ex,"DATABASE",self.db.info.dbname):
            profile=SCOPE[2]
            base=ex.read(self.db,ctx,self.day,self.day,"SP","230","501",profile,campaign_access=False)
            self.assertEqual(base["status"],"ready")
            self.assertEqual((base["total"],base["unique_events"]),(1,1))
            self.assertEqual([(r['kind'],r['group_id']) for r in base["items"]],[("bid","501")])
            supplement=view.attach(self.db,ctx,base,profile)["operations"]
            self.assertEqual(supplement["total"],1)
            item,=supplement['items']
            self.assertEqual(item['group_id'],"501")
            self.assertIs(item["shared_event"],True)
            wide=ex.read(self.db,ctx,self.day,self.day,"SP","230","501",profile)
            self.assertEqual(wide["total"],2)
            self.assertEqual({x["kind"] for x in wide["items"]},{"bid","budget"})

    def test_hidden_primary_conflicts_across_group_and_pacific_midnight(self):
        import v6_operation_view as view
        ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],release_id=5,stage="preview",
                 first=self.day,last=self.day,published=self.now-timedelta(hours=1))
        def scoped(group):
            base=ex.read(self.db,ctx,self.day,self.day,"SB","230",group,SCOPE[2])
            return view.attach(self.db,ctx,base,SCOPE[2])
        row=dict(self.row,adGroupId="501",targetId="502",operate_object="auto_target",
                 targeting_text="auto",old_logs=["竞价 : 1.00"],new_logs=["竞价 : 1.50"],
                 local_time=f"{self.day} 00:00:00")
        midnight=dict(row,id="561",adGroupId="601")
        self.response([row,midnight])
        self.run_log()
        with patch.object(view,"bound",return_value=SCOPE),patch.object(ex,"bound",return_value=SCOPE), \
                patch.object(ex,"DATABASE",self.db.info.dbname):
            no_primary=scoped("501")
            self.assertEqual(no_primary["reason"],"missing_execution_receipts")
            self.assertFalse(no_primary["operations"]["items"][0]["shared_event"])
            self.primary_bid(self.day,dict(row,adGroupId="599"))
            hidden=scoped("501")
            self.assertEqual((hidden["status"],hidden["items"]),("ready",[]))
            self.assertEqual(hidden["operations_error"],"invalid_operation_receipt")
            self.assertNotIn("operations",hidden)
            self.assertEqual(scoped("601")["operations"]["total"],1)
            prior=self.day-timedelta(days=1)
            self.primary_bid(prior,dict(midnight,local_time=f"{prior} 23:59:59"))
            conflict=scoped("601")
            self.assertEqual(conflict["operations_error"],"invalid_operation_receipt")
            self.assertNotIn("operations",conflict)
            # A visible primary observation must also see its older variant,
            # even though the release, group query and day all exclude it.
            self.primary_bid(self.day,midnight)
            invalid=scoped("601")
            self.assertEqual(invalid["reason"],"invalid_execution_receipt")
            self.assertEqual(invalid["operations_error"],"invalid_operation_receipt")
            self.assertNotIn("operations",invalid)
            all_dates=ex.read(self.db,ctx)
            self.assertIsNone(all_dates["start_date"])
            self.assertEqual(all_dates["reason"],"invalid_execution_receipt")
