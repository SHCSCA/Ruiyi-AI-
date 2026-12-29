"""Channel and latest-configuration rules; private integration reads never use the service database."""
from datetime import date,timedelta
from dataclasses import replace
from decimal import Decimal
import csv,io,json,os
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase,skipUnless
from unittest.mock import Mock

from fastapi import HTTPException
from starlette.datastructures import QueryParams
from w3_identity import Access
from w4_access import scope
from w4_ads_scope import Session
from w4_ads_settings import directory,_filters,Configuration
from w5_runtime import head
import w9_ads_read as read


def actor(pairs,epoch):
    return Access(SimpleNamespace(username="test"),frozenset({"ads:read","matrix:read","overview:read","terms:read"}),
          1,"CUSTOM_ASIN",frozenset(p for p,c in pairs),False,tuple(pairs),epoch)


def query(db,ctx,access,start,end,**values):
    q=QueryParams(dict(start_date=str(start),end_date=str(end),**values))
    s=Session(db,ctx,access,q,directory=True)
    s.path="/api/v2/ads/campaigns"
    return s


class Rules(TestCase):
    def test_archived_latest_and_range_fallback(self):
        today=date(2026,1,31)
        old=today-timedelta(days=4)
        db=Mock()
        db.execute.return_value=[(old,"7","before","ENABLED","AUTO",12,None,None,{},{}),
                                 (today,"7",None,None,None,None,None,None,None,None)]
        ctx=dict(store_id="fixture",sid=5,marketplace="US",release_id=1)
        s=SimpleNamespace(db=db,ctx=ctx,dates=[old,today],window=7,clean=lambda x:x)
        header=Configuration(s,today,{"7"},lookback=True).header("7")
        self.assertEqual((header["name"],header["observed_day"]),("before",old))
        self.assertEqual(db.execute.call_args.args[1]["first"],old)
        latest=read.apply_header(header,dict(name="archived",status="ARCHIVED",daily_budget=Decimal("15"),
                                   observed_day=today,method="MANUAL_KW"))
        self.assertTrue(_filters({"status":"ARCHIVED"},latest))
        self.assertFalse(_filters({"status":"PAUSED"},latest))
        self.assertEqual((latest["name"],latest["daily_budget"],latest["method"]),("archived",15,"MANUAL_KW"))

    def test_brand_cannot_enter_child_or_foreign_family(self):
        row=dict(ad_type="SB",parents=["p1"],asins=[])
        s=SimpleNamespace(q={},access=actor([("p1","a"),("p2","b")],1),selected={"a"})
        self.assertTrue(read._selected(s,row))
        s.q={"child_asin":"a"}
        self.assertFalse(read._selected(s,row))
        s.q={}
        mixed=dict(row,parents=["p1","p2"])
        self.assertFalse(read._selected(s,mixed))
        s.selected={"a","b"}
        self.assertTrue(read._selected(s,mixed))
        s.selected={"b"}
        self.assertFalse(read._selected(s,row))
        self.assertTrue(_filters({"ad_type":"BRAND"},row))
        self.assertFalse(_filters({"ad_type":"SD"},row))

    def test_sd_is_attributed_to_exact_child_and_group(self):
        today=date(2026,12,20)
        db=Mock()
        s=SimpleNamespace(q={"child_asin":"a","ad_type":"SD"},db=db,selected={"a"},window=7,dates=[today],
           ctx=dict(store_id="fixture",sid=5,marketplace="US",release_id=1,catalog_id="v"))
        parent=dict(ad_type="SD",campaign_id="8",group_id="",asins=["a","b"],name="Display",observed_day=today)
        group=dict(parent,group_id="9",name="Display group")
        s.w9_directory={("SD","8",""):parent,("SD","8","9"):group}
        db.execute.side_effect=[[("SD","8","9",today,"a",120,6,Decimal("2.1"),1,10),
                                 ("SD","8","9",today,"b",222,7,Decimal("5.6"),1,22)],[]]
        item,=read.extra(s)
        self.assertEqual((item["asins"],item["spend"],item["orders"]),(["a"],Decimal("2.1"),1))
        self.assertEqual(item["groups"][0]["asins"],["a"])
        self.assertEqual(item["groups"][0]["acos"],21)

    def test_partial_cannot_read_whole_portfolio_or_infer_hidden_spend(self):
        db=Mock()
        user=actor([("p1","a")],1)
        ctx=dict(store_id="fixture",catalog_id="v")
        d=date(2026,12,9)
        db.execute.return_value.fetchall.side_effect=[[("SB",Decimal("3.25"),True)],
                     [(k,[d]) for k in read.TYPES],[]]
        ref=read.reference(db,ctx,user,user.parents,d,d,{})
        self.assertEqual(ref["brand_spend"],Decimal("3.25"))
        self.assertIsNone(ref["sp_spend"])
        self.assertIsNone(ref["sd_spend"])
        self.assertIsNone(ref["portfolio_spend"])
        self.assertIsNone(read.reference(db,ctx,user,user.parents,d,d,{}))
        self.assertEqual(db.execute.call_count,3)

    def test_missing_permission_foreign_parent_or_child_cannot_read_whole_campaigns(self):
        user=actor([("p1","a")],1)
        denied=replace(user,permissions=frozenset({"overview:read"}))
        d=date(2026,12,9)
        db=Mock()
        for access,parents,q in ((denied,{"p1"},{}),(user,{"p2"},{}),(user,{"p1"},{"child_asin":"a"}),
                (user,{"p1"},{"q":"a"}),(user,{"p1"},{"alert":"over_acos"}),(user,{"p1"},{"min_spend":"2"})):
            self.assertIsNone(read.reference(db,{"catalog_id":"v"},access,parents,d,d,q))
        db.execute.assert_not_called()
        request=SimpleNamespace(state=SimpleNamespace(access=denied),query_params=QueryParams(),
                                url=SimpleNamespace(path="/api/v2/ads/campaigns"))
        with self.assertRaises(HTTPException) as failure:
            scope(request,"ads:read")
        self.assertEqual(failure.exception.status_code,403)

    def portfolio(self,sp,observed,missing=(),incomplete_sp=False):
        user=replace(actor([(str(i),str(i*10)) for i in range(4)],1),mode="ALL_PILOT")
        ctx=dict(store_id="fixture",catalog_id="v")
        d=date(2026,12,9)
        db=Mock()
        db.execute.return_value.fetchall.side_effect=[observed,[(k,[d]) for k in read.TYPES if k not in missing]]
        db.execute.return_value.fetchone.return_value=(None,None) if incomplete_sp else (Decimal(sp),[d])
        ref=read.reference(db,ctx,user,user.parents,d,d,{})
        self.assertIn("w5.ad_portfolio_day",db.execute.call_args.args[0])
        return ref

    def test_sd_only_sp_only_brand_plus_sp_and_verified_no_spend(self):
        for sp,observed,expected in (
            ("0",[("SD",Decimal("12.34"),True)],(0,0,Decimal("12.34"),Decimal("12.34"))),
            ("7",[],(7,0,0,7)),
            ("7",[("SB",Decimal("3.4"),True),("SBV",Decimal("1.6"),True)],(7,5,0,12)),
            ("0",[],(0,0,0,0)),
        ):
            with self.subTest(expected=expected):
                ref=self.portfolio(sp,observed)
                self.assertEqual(tuple(ref[k] for k in ("sp_spend","brand_spend","sd_spend","portfolio_spend")),
                                 expected)
                self.assertEqual(ref["coverage_days"],1)

    def test_incomplete_evidence_and_unassigned_campaign_never_create_false_total(self):
        partial=self.portfolio("7",[],missing={"SD"})
        self.assertIsNone(partial["sd_spend"])
        self.assertIsNone(partial["portfolio_spend"])
        self.assertEqual(partial["sp_spend"],7)
        self.assertEqual(partial["coverage_days"],0)
        partial=self.portfolio("0",[("SD",2,True)],incomplete_sp=True)
        self.assertIsNone(partial["sp_spend"])
        self.assertEqual(partial["sd_spend"],2)
        self.assertIsNone(partial["portfolio_spend"])
        unassigned=self.portfolio("7",[("SB",1,False)])
        self.assertTrue(unassigned["unassigned"])
        self.assertIsNone(unassigned["portfolio_spend"])

    def test_non_overlapping_coverage_cannot_be_summed(self):
        first=date(2026,12,9)
        last=first+timedelta(days=1)
        db=Mock()
        db.execute.return_value.fetchall.side_effect=[
            [("SD",Decimal("2.20"),True),("SBV",Decimal("1.40"),True)],
            [("SB",[first]),("SBV",[first]),("SD",[last]),("SP",[first,last])]]
        db.execute.return_value.fetchone.return_value=(Decimal("4.50"),[first,last])
        user=replace(actor([(str(i),str(i*10)) for i in range(4)],1),mode="ALL_PILOT")
        result=read.reference(db,dict(store_id="fixture",catalog_id="v"),user,user.parents,first,last,{})
        self.assertEqual(result["coverage"],{"sp":2,"brand":1,"sd":1})
        self.assertEqual(result["coverage_days"],0)
        self.assertIsNone(result["portfolio_spend"])

    def test_fallback_sp_catalog_reads_physical_release_during_a_hot_update(self):
        db=Mock()
        user=actor([("p1","a")],1)
        ctx=dict(store_id="fixture",base_id=1500000042,release_id=1500000047)
        db.execute.return_value.fetchone.return_value=(1,)
        self.assertEqual(read.types(db,ctx,user),["SP"])
        self.assertEqual(db.execute.call_args.args[1],("fixture",ctx["base_id"]))


@skipUnless(os.getenv("W6_ISOLATED")=="1","requires W9 private Unix-only PG18 snapshot")
class Pinned(TestCase):
    def setUp(self):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        from w3_identity import STORE
        dsn=os.environ["RUIYI_W5_DSN"]
        options=conninfo_to_dict(dsn)
        self.assertEqual((options["port"],options["dbname"],options["user"]),("58917","ruiyi","ruiyi_web_reader"))
        self.assertTrue(Path(options["host"]).resolve(strict=True).is_relative_to("/dev/shm"))
        self.assertFalse(options.get("hostaddr") or options.get("service"))
        db=self.db=self.enterContext(psycopg.connect(dsn))
        self.assertEqual(db.execute("""SELECT current_setting('port'),current_user,current_setting('transaction_read_only'),
                inet_server_addr() IS NULL,current_setting('listen_addresses')=''""").fetchone(),
                ("58917","ruiyi_web_reader","on",True,True))
        db.execute("SELECT set_config('w5.store',%s,true),set_config('w5.all_parents','1',true)",(STORE,))
        version,=db.execute("SELECT scope_version FROM w5.publish_manifest WHERE head AND store_id=%s",(STORE,)).fetchone()
        self.pairs=db.execute("SELECT parent_asin,child_asin FROM w5.sys_scope_rule WHERE active AND scope_version=%s",
                              (version,)).fetchall()
        self.assertEqual(len(self.pairs),28)
        self.full=actor(self.pairs,version)
        self.ctx=head(db,self.full)
        self.end=self.ctx["last"]

    def test_published_paused_group_status_and_cross_views(self):
        q=query(self.db,self.ctx,self.full,self.end-timedelta(days=365),self.end-timedelta(days=1),
                status="PAUSED",ad_type="SP",page_size="100")
        result=json.loads(directory(q).body)
        self.assertGreater(result["total"],0)
        book=read.directory(q)
        tested=0
        for item in result["items"]:
            self.assertEqual(item["status"],"PAUSED")
            c=item["campaign_id"]
            if ("SP",c,"") not in book:
                continue
            cfg=book["SP",c,""]
            self.assertEqual((item["name"],item["method"]),(cfg["name"],cfg["method"]))
            self.assertEqual(Decimal(item["daily_budget"]),cfg["daily_budget"])
            for g in item["groups"]:
                key=("SP",c,g["group_id"])
                if key in book:
                    self.assertEqual(g["status"],book[key]["status"])
                    self.assertEqual(g["name"],book[key]["name"])
            tested+=int(item["has_activity"])
        self.assertGreater(tested,0)
        from w8_ads import names
        c=next(i for i in result["items"] if i["has_activity"] and ("SP",i["id"],"") in book)
        g=next(g for g in c["groups"] if g["has_activity"])
        key=c["id"],g["id"]
        s=Session(self.db,self.ctx,self.full,q.q,campaign_id=key[0],group_id=key[1])
        self.assertEqual(names(s)[key],dict(campaign_name=c["name"],group_name=g["name"]))
        entities=query(self.db,self.ctx,self.full,q.dates[0],q.dates[-1],kind="campaign",q=c["id"])
        self.assertEqual(json.loads(directory(entities,entity=True).body)["items"][0]["name"],c["name"])

    def test_brand_channel_csv_and_cross_parent_403(self):
        d=self.end
        first=d-timedelta(days=6)
        s=query(self.db,self.ctx,self.full,first,d,ad_type="BRAND")
        result=json.loads(directory(s).body)
        self.assertEqual(set(read.types(self.db,self.ctx,self.full)),set(read.TYPES))
        self.assertTrue(all(r["ad_type"] in read.BRANDS and not r["asins"] and not r["groups"] for r in result["items"]))
        item=next(i for i in result["items"] if i["spend"] and Decimal(i["spend"])>0)
        q=query(self.db,self.ctx,self.full,first,d,ad_type="BRAND",export="csv",query_id=result["query_id"])
        rows=list(csv.DictReader(io.StringIO(directory(q).body.decode("utf-8-sig"))))
        self.assertTrue(rows and all(r["广告类型"] in read.BRANDS and r["归因窗（天）"]=="14" for r in rows))
        blocked=[p for p in self.pairs if p[0] not in item["parents"]]
        self.assertTrue(blocked)
        restricted=actor(blocked,self.ctx["scope_version"])
        ctx=head(self.db,restricted)
        scoped=query(self.db,ctx,restricted,first,d,ad_type="BRAND")
        key=item["campaign_id"]
        self.assertNotIn((item["ad_type"],key,""),read.directory(scoped))
        with self.assertRaises(HTTPException) as fail:
            read.timeline(scoped,key,item["ad_type"])
        self.assertEqual(fail.exception.status_code,403)
        self.assertEqual(self.db.execute("""SELECT count(*) FROM w5.ad_channel_day
                 WHERE catalog_id=%s AND campaign_id=%s""",(ctx["catalog_id"],key)).fetchone(),(0,))

    def test_pilot_reference_and_no_child_allocation(self):
        end=self.end
        first=end-timedelta(days=6)
        ctx=self.ctx
        ref=read.reference(self.db,ctx,self.full,self.full.parents,first,end,{})
        src=self.db.execute("""SELECT sum(spend) FROM w5.ad_channel_day WHERE catalog_id=%s AND
            ad_type IN ('SB','SBV') AND pacific_date BETWEEN %s AND %s""",
            (ctx["catalog_id"],first,end)).fetchone()[0]
        if ref is not None:
            self.assertEqual(ref["brand_spend"],src)
            self.assertIsNone(ref["sp_spend"])
            self.assertIsNone(ref["portfolio_spend"])
        else:
            self.assertIsNone(src)
        full=replace(self.full,mode="ALL_PILOT")
        ctx=head(self.db,full)
        summary=read.reference(self.db,ctx,full,full.parents,first,end,{})
        sp,n=self.db.execute("""SELECT sum(spend),count(*) FROM w5.ad_portfolio_day
             WHERE catalog_id=%s AND pacific_date BETWEEN %s AND %s""",
             (ctx["catalog_id"],first,end)).fetchone()
        self.assertEqual(n,28)
        display=self.db.execute("""SELECT coalesce(sum(spend),0) FROM w5.ad_channel_day
             WHERE catalog_id=%s AND ad_type='SD' AND pacific_date BETWEEN %s AND %s""",
             (ctx["catalog_id"],first,end)).fetchone()[0]
        self.assertEqual(summary["coverage_days"],7)
        self.assertEqual((summary["sp_spend"],summary["brand_spend"],summary["sd_spend"]),(sp,src or 0,display))
        self.assertEqual(summary["portfolio_spend"],sp+(src or 0)+display)
        p,c=self.pairs[0]
        s=query(self.db,ctx,full,end,end,ad_type="BRAND",child_asin=c,parent_asin=p)
        self.assertEqual(json.loads(directory(s).body)["total"],0)
        self.assertIsNone(read.reference(self.db,ctx,full,{p},end,end,{"child_asin":c}))
