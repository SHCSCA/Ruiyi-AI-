"""One PG matrix scope for pages, whole-family search, alerts and CSV exports."""
from contextlib import nullcontext
import csv
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import asin_matrix_routes as routes
import business_rules
import v6_profiles as pg
import v6_read as read
from v6_metrics import InvalidEvidence

STORE = "MATRIX-US"
A, B, C = "B000000001", "B000000002", "B000000003"
P, Q = "P000000001", "P000000002"
FIRST = date(2026, 10, 2)
LAST = FIRST + timedelta(days=2)
CTX = dict(store_id=STORE, scope_id="scope", first=FIRST, last=LAST, release_id=41, stage="preview")
DSN = os.environ.get("RUIYI_V6_INTEGRATION_DSN")
PATH = "/api/v1/ads/parent-matrix"


def fixture():
    return dict(group_key="parent:"+P, parent_asin=P, child_asin=A,
                title="NEW", child_count=1, assignment="assigned", parent_asins=[P],
                seller_skus=["NEW-SKU"], small_image_url=None, captured_at=None, source_updated_at=None,
                observed_days=3, expected_days=3, assignment_history=[
                    dict(parent_asin=P, start_date=str(FIRST), end_date=str(LAST))],
                values=dict(amount=Decimal(30), spend=Decimal(6), ad_sales_amount=Decimal(12),
                            ad_order_quantity=1, ads_sales_volume_quantity=1, clicks=2,
                            ad_direct_sales_amount=None),
                display=dict(acos=50,tacos=20,roas=2),
                sources=dict.fromkeys(("acos","tacos","roas"),"ratio_of_sums"))


def csv_rows(content):
    return list(csv.DictReader(StringIO(content.decode("utf-8-sig"))))


class MatrixSelection(unittest.TestCase):
    def test_alert_and_row_use_the_same_published_acos(self):
        from asin_profiles import profile_view
        saved=pg.Profile(target_acos=Decimal("30.00"))
        row=fixture()
        row["values"].update(spend=Decimal("30.0040"),ad_sales_amount=Decimal("100"))
        with patch.dict(os.environ,RUIYI_STORAGE_BACKEND="v6_pg"):
            for rate,source,expected in [(None,"not_returned",None),("29.00","lingxing",False),
                                        ("30.00","ratio_of_sums",False),("30.01","lingxing",True),
                                        ("30.01","ratio_of_sums",True),("30.01","not_returned",None)]:
                row["display"]["acos"]=rate
                row["sources"]["acos"]=source
                child=pg._child(row,{},{})
                self.assertIs(profile_view(child,saved,None)["over_target_acos"],expected)
            row["values"]["ad_sales_amount"]=Decimal(0)
            row["display"]["acos"]="100.00"
            row["sources"]["acos"]="lingxing"
            child=pg._child(row,{},{})
            self.assertIsNone(profile_view(child,saved,None)["over_target_acos"])
            self.assertEqual(Decimal(child.advertising.acos_pct),100)

    def test_renamed_title_and_alerts_keep_historical_match_for_export(self):
        self.enterContext(patch.dict(os.environ, RUIYI_STORAGE_BACKEND="v6_pg"))
        db = MagicMock()
        self.enterContext(patch.object(pg,"_connection",side_effect=lambda:nullcontext(db)))
        self.enterContext(patch.object(pg,"current",return_value=CTX))
        self.enterContext(patch.object(pg,"_profiles",return_value={A:(pg.Profile(target_acos="20"), 1)}))
        self.enterContext(patch.object(pg,"_categories",return_value={P:("shower",1)}))
        self.enterContext(patch.object(pg,"_rules",return_value=business_rules.RulesState(business_rules.defaults({}))))
        self.enterContext(patch.object(routes, "current_rules",side_effect=AssertionError("second snapshot")))
        def listing(connection,store,scope,release,start,end,**kwargs):
            self.assertIs(connection,db)
            self.assertEqual((store,scope,release,start,end),(STORE,"scope",41,FIRST,LAST))
            if kwargs["level"]=="parent":
                self.assertEqual((kwargs["category"],kwargs["search"],kwargs["sort"],kwargs["descending"]),
                                 ("shower","OLD","spend",True))
            else:
                self.assertEqual(kwargs["parent_asin"],[P])
                self.assertNotIn("search",kwargs)
            return dict(total=1,items=[fixture()])
        self.enterContext(patch.object(pg,"products",side_effect=listing))
        app=FastAPI()
        app.include_router(routes.router)
        with TestClient(app) as client:
            params=dict(store_id=STORE.lower(),release_id=41,start_date=str(FIRST),end_date=str(LAST),
                        category="花洒",search="OLD",sort_by="spend_desc")
            for alert in ("ALL","OVER_ACOS"):
                query=dict(params,alert_filter=alert)
                page=client.get(PATH,params=dict(query,page=1,page_size=1)).json()
                self.assertEqual(page["total"],1)
                self.assertEqual(page["parents"][0]["children"][0]["title"],"NEW")
                rows=csv_rows(client.get(PATH,params=dict(query,export="csv")).content)
                self.assertEqual([(r["归属键"],r["子 ASIN"]) for r in rows],[("parent:"+P,A)])
                self.assertEqual(rows[0]["本行计入日期（美西）"],f"{FIRST} 至 {LAST}")
                self.assertEqual(rows[0]["店铺"],STORE)
                self.assertEqual(rows[0]["计入天数"],"3")
                self.assertEqual(rows[0]["查询天数"],"3")
            self.assertEqual(db.transaction.call_count,4)

    def test_over_500_parents_have_one_order_and_fixed_count(self):
        rows=[dict(group_key=f"parent:P{i:09d}") for i in range(501)]
        with patch.object(pg,"products",side_effect=[
                dict(total=501,items=rows[:500]),dict(total=501,items=rows[500:])]) as sql:
            result=list(pg._all(None,CTX,FIRST,LAST,"parent",sort="acos",descending=True,
                                category="unclassified",search="OLD"))
        self.assertEqual(result,rows)
        for i,call in enumerate(sql.call_args_list,1):
            self.assertEqual(call.kwargs,dict(level="parent",stage="preview",page=i,
                             page_size=500,sort="acos",descending=True,category="unclassified",search="OLD"))
        for bad,reason in ((dict(total=500,items=[]),"unstable_product_count"),
                           (dict(total=501,items=rows[:1]),"unstable_product_page"),
                           (dict(total=501,items=[]),"incomplete_product_page")):
            with patch.object(pg,"products",side_effect=[dict(total=501,items=rows[:500]),bad]):
                with self.assertRaisesRegex(InvalidEvidence,reason):
                    list(pg._all(None,CTX,FIRST,LAST,"parent"))


@unittest.skipUnless(DSN,"isolated PG required")
class MatrixPostgres(unittest.TestCase):
    def test_ties_old_name_unassigned_and_move_across_page_boundaries(self):
        import v6_store
        import v6_release
        import v6_queue
        from v6_reconcile import compare_repeated_day
        from test_v6_store import SID, item, page
        self.enterContext(patch.dict(os.environ,RUIYI_STORAGE_BACKEND="v6_pg",
                                     RUIYI_V6_STORE=STORE,RUIYI_V6_STAGE="preview"))
        db=self.enterContext(v6_store.connect(DSN))
        self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
        self.enterContext(db.transaction(force_rollback=True))
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        v6_store.install(db,STORE,SID)
        v6_queue.install(db)
        v6_release.install(db)
        pg.install(db)
        now=db.execute("SELECT clock_timestamp()").fetchone()[0]
        start=now.date()-timedelta(days=8)
        days=[start+timedelta(days=i) for i in range(3)]
        def product(child,parent,title):
            return dict(item(child),parent_asins=[] if not parent else [dict(sid=SID,parent_asin=parent)],
                        item_name=title, amount="10",spend="2",ads_sp_cost="2",ad_sales_amount="4",
                        acos="0.5",tacos="0.2",roas=2)
        batches={}
        for i,day in enumerate(days):
            rows=[product(A,P,"OLD" if i==0 else "NEW"),product(B,(P,Q,None)[i],"moving"),
                  product(C,None,"unassigned")]
            ids=[v6_store.ingest(db,STORE,SID,[page(rows,day=str(day),
                  at=(now-timedelta(seconds=seconds)).isoformat())])["batch"] for seconds in (45,20)]
            self.assertEqual(compare_repeated_day(db,STORE,*ids)["outcome"],"matched")
            batches[day]=ids[0]
        version=v6_release.append(db,STORE,v6_release.product_scope(SID),batches)
        db.execute("""INSERT INTO v6.dim_parent_categories
                    (store_id,parent_asin,category,revision,updated_by,updated_at)
                    VALUES (%s,%s,'shower',1,'fixture',now())""",(STORE,P))
        db.execute("""INSERT INTO v6.dim_asin_profiles (store_id,child_asin,target_acos)
                    VALUES (%s,%s,20)""",(STORE,A))
        # A rollback fixture owns this snapshot. Never open a second read connection.
        self.enterContext(patch.object(pg,"_connection",side_effect=lambda:nullcontext(db)))
        token=read._READ_CONNECTION.set(db)
        self.addCleanup(read._READ_CONNECTION.reset,token)
        def result(n=None,**kwargs):
            args=dict(store_id=STORE,start_date=str(days[0]),end_date=str(days[-1]),category="ALL",
                      search="",sort_by="spend_desc",release_id=version["release_id"],page=n,page_size=1)
            response=routes.parent_matrix(**{**args,**kwargs})
            return csv_rows(response.body) if kwargs.get("export") else json.loads(response.body)
        def check(expected,**kwargs):
            actual=[]
            for n,key in enumerate(expected,1):
                data=result(n,**kwargs)
                self.assertEqual(data["total"],len(expected))
                parent,=data["parents"]
                self.assertEqual(parent["group_key"],key)
                actual.extend((key,c["child_asin"]) for c in parent["children"])
            self.assertEqual(result(len(expected)+1,**kwargs)["parents"],[])
            rows=result(export="csv",**kwargs)
            self.assertEqual([(r["归属键"],r["子 ASIN"]) for r in rows],actual)
            return rows
        p,q,u,v="parent:"+P,"parent:"+Q,"unassigned:"+B,"unassigned:"+C
        rows=check([p,v,q,u])
        self.assertEqual(sum(Decimal(r["销售额"]) for r in rows),90)
        moved=[r for r in rows if r["子 ASIN"]==B]
        self.assertEqual([r["本行计入日期（美西）"] for r in moved],list(map(str,days)))
        self.assertTrue(all(r["计入天数"]=="1" and r["查询天数"]=="3" for r in moved))
        self.assertIn("父体待核",moved[-1]["归属说明"])
        self.assertEqual(len(check([p],search="old")),2)
        check([p],category="shower",alert_filter="OVER_ACOS")
        check([v,q,u],category="unclassified")
        check([p,q,u,v],sort_by="acos_desc")
        check([p,q,u,v],sort_by="dos_asc")
        check([],stage="MATURE")
        # The parent overview omits members but agrees with expanded data for the same version.
        short=result(1,summary_only=True,search="old",sort_by="sales_desc")
        self.assertTrue(short["summary_only"])
        self.assertEqual(short["parents"][0]["children"],[])
        self.assertEqual(short["parents"][0]["child_count"],2)
        full=result(1,family_key=p,summary_only=True,search="old",sort_by="sales_desc")
        self.assertFalse(full["summary_only"])
        self.assertEqual(short["parents"][0]["advertising"],full["parents"][0]["advertising"])
        self.assertEqual(len(full["parents"][0]["children"]),2)
        # The automatically opened family uses precisely the same dated rows,
        # settings and historical SKU/title selection as a separate expansion.
        inline=result(1,first_family=True,summary_only=True,search="old",sort_by="sales_desc")
        self.assertTrue(inline["summary_only"])
        self.assertEqual(inline["parents"],full["parents"])
        for page,key in enumerate((p,v,q,u),1):
            ready=result(page,first_family=True,summary_only=True)
            self.assertEqual(ready["parents"],result(1,family_key=key)["parents"])
        top=result(1,page_size=4,first_family=True,summary_only=True)
        self.assertEqual([r["group_key"] for r in top["parents"]],[p,v,q,u])
        self.assertEqual([len(r["children"]) for r in top["parents"]],[2,0,0,0])
        self.assertEqual(top["parents"][1:],result(1,page_size=4,summary_only=True)["parents"][1:])
        self.assertEqual(result(5,summary_only=True,first_family=True)["parents"],[])
        self.assertEqual(result(1,view="child",summary_only=True,acos_min=Decimal(50),
                                spend_min=Decimal(6),roas_max=Decimal(2))["total"],3)
        self.assertEqual(result(1,view="child",spend_min=Decimal("6.01"))["total"],0)
        self.assertEqual(result(1,view="child",unassigned=True)["total"],2)
        flat=result(view="child",export="csv",sort_by="tacos_desc")
        self.assertEqual(len(flat),3)
        self.assertEqual(sum(Decimal(r["销售额"]) for r in flat),90)
        move,=[r for r in flat if r["子 ASIN"]==B]
        self.assertIn("跨父体",move["归属说明"])
        self.assertTrue(all(v in move["归属说明"] for v in (P,Q,"父体待核")))
        self.assertEqual(move["父体 ACOS%"],"")
        for item in flat:
            for name in ("ACOS%","TACOS%","ROAS"):
                if item[name]:
                    self.assertRegex(item[name],r"^-?[0-9]+\.[0-9]{2}$")

        # The same pinned matrix population must drive an ad query. An
        # orphan ad has an ASIN, but no matching release row on any day.
        import v6_campaigns as ads
        from v6_ad_routes import Batch
        from v6_metrics import bounds
        profile="8877"
        orphan="B000000004"
        ctx=dict(version,store_id=STORE,sid=SID,scope_id=v6_release.product_scope(SID))
        times=tuple(bounds(d)[0]+timedelta(hours=11) for d in days)
        snapshot=ads.Snapshot(50,"",profile,"fixture",{},times[-1],"fixture","response",
                              "captured",3,3,page_times=times)
        sources={(profile,50,""):snapshot}
        refs={}
        for day in days:
            db.execute("SELECT v6.ensure_month('dwd_ad_product_daily',%s)",(day,))
            bid=v6_store.digest("sp-"+str(day))
            refs[day,ads.PRODUCT,""]=Batch(day,ads.PRODUCT,"","captured",bid,"fixture")
            for child,sku,cost in ((B,"one","0.70"),(B,"two","1.30"),(orphan,"unknown","9.00")):
                db.execute("""INSERT INTO v6.dwd_ad_product_daily
                    (store_id,sid,batch_id,scope_id,report_date,source_report,ad_type,profile_id,
                     campaign_id,ad_group_id,ad_id,child_asin,seller_sku,cost,raw_payload,captured_at)
                    VALUES (%s,%s,%s,'fixture',%s,'SP_PRODUCT_AD','SP',%s,
                            '21','22','23',%s,%s,%s,'{}',%s)""",
                    (STORE,SID,bid,day,profile,child,sku,cost,now))
        with patch.object(ads,"select_batches",return_value=refs):
            for filters,expected in (
                    (dict(child_asin=B),dict(zip(days,(P,Q,None)))),
                    (dict(child_asin=B,parent_asin=P),{days[0]:P}),
                    (dict(child_asin=B,category="unclassified"),{days[1]:Q,days[2]:None}),
                    (dict(child_asin=B,unassigned=True),{days[2]:None}),
                    (dict(child_asin=orphan),{})):
                options=ads.Options(profile_id=profile,**filters)
                parents=ads._parents(db,ctx,sources,days[0],days[-1],options)
                self.assertEqual(parents,{(d,B):p for d,p in expected.items()})
                sales,_,_=ads._report_rows(db,ctx,[profile],options,days[0],days[-1])
                self.assertEqual({(day,r[5]) for r in sales for day in r[6]},set(expected.items()))
                self.assertEqual(sum(r[7] for r in sales),len(expected)*2)
                self.assertEqual(sum(r[10] for r in sales),len(expected)*2)
