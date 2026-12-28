"""Offline publication and read-only endpoint boundaries for the focus calendar."""
from contextlib import nullcontext
from datetime import datetime,timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock,patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

import v6_focus_calendar as calendar
import v6_focus as focus
from v6_metrics import PT,InvalidEvidence
from v6_release import manifest_hash
from v6_store import digest


PATH="/api/v2/sync/reviews"
PUB=datetime(2026,12,22,18,34,59,tzinfo=PT)
END=PUB.date()
DAY=timedelta(days=1)
SID=7
SHOP="GOTONOVO-US"
VERSION=focus.MIN_RELEASE+9
ARGS=dict(store_id=SHOP,release_id=str(VERSION))
PRODUCT_KEYS={"amount","spend","ad_sales_amount","order_items","volume","clicks",
              "ad_order_quantity","ads_sales_volume_quantity","acos","tacos","roas"}
DETAIL_KEYS={"products","before_published_at","after_published_at"}


def products():
    return [dict(dict.fromkeys(calendar.COLUMNS,0),parent_asin=p,child_asin=c,seller_skus=["private-a"],
                 amount=Decimal("9.00"),spend=Decimal("0.9999"),ad_sales_amount=Decimal("5.00"),
                 order_items=1,volume=2,clicks=None,ad_order_quantity=None,ads_sales_volume_quantity=None,
                 acos=Decimal("0.19998"),tacos=Decimal("0.11110"),roas=Decimal("5.00"))
            for p in sorted(focus.PARENTS) for c in sorted(focus.members(p))]


class CalendarAPI(TestCase):
    def setUp(self):
        app=FastAPI()
        app.include_router(calendar.router)
        self.client=self.enterContext(TestClient(app))
        self.db=MagicMock()
        self.db.info.dbname="ruiyi"
        self.db.execute.return_value.fetchall.return_value=[]
        steps={END-DAY*n:digest(str(n)) for n in range(371)}
        scope=focus.data_scope(SID)
        self.ctx=dict(store_id=SHOP,sid=SID,scope_id=scope,stage="preview",release_id=VERSION,
                      release_kind="focus",first=min(steps),last=END,batches=steps,published=PUB,
                      manifest_sha256=manifest_hash("preview",SHOP,scope,steps))
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enabled=self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(calendar,"bound",return_value=(SHOP,SID,"77")))
        self.head=self.enterContext(patch.object(calendar,"current",return_value=self.ctx))
        self.conn=self.enterContext(patch.object(calendar,"connect",return_value=nullcontext(self.db)))

    def test_only_the_canonical_pin_and_review_day_reach_the_read_transaction(self):
        for params in ([*ARGS.items(),("store_id",SHOP)],dict(ARGS,child_asin=next(iter(focus.CHILDREN))),
                       dict(ARGS,release_id="02"),dict(ARGS,store_id="other"),
                       [*ARGS.items(),("run_day",str(END)),("run_day",str(END))]):
            self.assertFalse(focus.permits(PATH,QueryParams(params)))
            self.assertIn(self.client.get(PATH,params=params).status_code,(403,422))
        self.assertEqual(self.client.post(PATH,params=ARGS).status_code,405)
        self.enabled.return_value=False
        self.assertFalse(focus.permits(PATH,QueryParams(ARGS)))
        self.assertEqual(self.client.get(PATH,params=ARGS).status_code,403)
        self.conn.assert_not_called()

    def test_five_dates_are_relative_to_publication_not_client_or_server_wall_time(self):
        self.assertTrue(focus.permits(PATH,QueryParams(ARGS)))
        response=self.client.get(PATH,params=ARGS)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers["cache-control"],"no-store")
        result=response.json()
        self.assertEqual([r["day"] for r in result["items"]],["2026-12-19","2026-12-14","2026-12-07","2026-11-22","2026-10-23"])
        self.assertEqual([r["status"] for r in result["items"]],["scheduled"]*5)
        self.assertEqual(result["run_days"],[])
        self.assertTrue(all(r["net"] is None and r["checked_at"] is None for r in result["items"]))
        self.assertTrue(all(DETAIL_KEYS.isdisjoint(r) for r in result["items"]))
        self.head.assert_called_once_with(self.db,SHOP,release_id=VERSION)
        self.assertIn("REPEATABLE READ READ ONLY",self.db.execute.call_args_list[0].args[0])
        self.ctx["published"]=PUB+timedelta(seconds=1)
        now=self.client.get(PATH,params=ARGS).json()
        self.assertEqual([r["status"] for r in now["items"]],["pending"]*5)
        self.assertTrue(all(DETAIL_KEYS.isdisjoint(r) for r in now["items"]))
        for bad in (END+DAY,END-365*DAY):
            self.assertEqual(self.client.get(PATH,params=dict(ARGS,run_day=str(bad))).status_code,422)

    def test_bad_evidence_and_unauthorized_versions_never_return_internal_fields(self):
        for code,expected in (("store_not_authorized",403),("focus_release_unavailable",409),("internal_query",503)):
            self.head.side_effect=InvalidEvidence(code)
            reply=self.client.get(PATH,params=ARGS)
            self.assertEqual(reply.status_code,expected)
            self.assertNotIn(code,reply.text)
        self.head.side_effect=None
        self.ctx["manifest_sha256"]=digest("wrong")
        self.assertEqual(self.client.get(PATH,params=ARGS).status_code,503)

    def test_decimal_percent_and_sku_count_are_projected_without_extra_ids(self):
        for key,old,new,before,after,unit in [
            ("acos",Decimal("0.3797"),Decimal("0.3642"),"37.9700","36.4200","%"),
            ("ad_cpc",Decimal("1.001"),Decimal("1.002"),"1.001","1.002","USD"),
            ("seller_skus",["private-a"],["private-b"],"1","1","msku"),
            ("roas",None,Decimal("1.20"),None,"1.20","number")]:
            result=calendar._field(key,old,new)
            self.assertEqual((result["before"],result["after"],result["unit"]),(before,after,unit))
            self.assertNotIn("private",str(result))

    def test_products_and_changed_fields_follow_the_same_asin_and_exact_publications(self):
        day=END-8*DAY
        old=products()
        child=old[0]["child_asin"]
        new=[dict(r) for r in old]
        new[0].update(spend=Decimal("1.0101"),acos=Decimal("0.20202"),tacos=Decimal("0.11223"),
                      roas=Decimal("4.95"),clicks=0,seller_skus=["private-b"])
        new.reverse()
        at=PUB+timedelta(minutes=5)
        self.ctx["published"]=at+timedelta(minutes=5)
        prior=dict(self.ctx,release_id=VERSION-1,published=PUB)
        record=(END,8,day,at,VERSION-1,VERSION,digest("prior"),self.ctx["batches"][day],
                {child:["acos","clicks","roas","seller_skus","spend","tacos"]},digest("raw"))
        self.db.execute.return_value.fetchall.return_value=[record]
        self.db.execute.return_value.fetchone.return_value=(True,)
        with patch.object(calendar.publication,"head",return_value=prior), \
             patch.object(calendar,"_rows",side_effect=[old,new]) as lookup:
            reply=self.client.get(PATH,params=ARGS)
        self.assertEqual(reply.status_code,200)
        self.assertEqual(lookup.call_count,2)
        self.assertNotIn("private-",reply.text)
        result=reply.json()["items"][1]
        self.assertEqual(result["status"],"revised")
        self.assertEqual(result["before_published_at"],PUB.isoformat())
        self.assertEqual(result["checked_at"],at.isoformat())
        self.assertEqual(result["after_published_at"],self.ctx["published"].isoformat())
        self.assertEqual(result["net"]["spend"],"0.0102")
        self.assertEqual([r["child_asin"] for r in result["products"]],sorted(focus.CHILDREN))
        changed,=result["changes"]
        self.assertEqual(changed["child_asin"],child)
        for entry in result["products"]:
            self.assertEqual(set(entry),{"child_asin","parent_asin","before","after"})
            self.assertIn(entry["child_asin"],focus.members(entry["parent_asin"]))
            for side in ("before","after"):
                self.assertEqual(set(entry[side]),PRODUCT_KEYS)
                self.assertTrue(all(v is None or type(v) is str for v in entry[side].values()))
            if entry["child_asin"]!=child:
                self.assertEqual(entry["before"],entry["after"])
                continue
            self.assertEqual(entry["before"]["clicks"],None)
            self.assertEqual(entry["after"]["clicks"],"0")
            self.assertEqual(entry["after"]["acos"],"20.20200")
            self.assertEqual(entry["after"]["tacos"],"11.22300")
            self.assertEqual(entry["after"]["roas"],"4.95")
            for f in changed["fields"]:
                if f["key"] in PRODUCT_KEYS:
                    for side in ("before","after"):
                        self.assertEqual(f[side],entry[side][f["key"]])

    def test_product_roster_or_ledger_drift_withholds_the_entire_node(self):
        day=END-8*DAY
        rows=products()
        bid=self.ctx["batches"][day]
        prior=dict(self.ctx,release_id=VERSION-1,published=PUB)
        self.ctx["published"]=PUB+timedelta(hours=1)
        record=(END,8,day,PUB+timedelta(minutes=10),VERSION-1,VERSION,bid,bid,{},digest("raw"))
        self.db.execute.return_value.fetchall.return_value=[record]
        def inspect(items):
            with patch.object(calendar.publication,"head",return_value=prior), \
                 patch.object(calendar,"_rows",return_value=items):
                return self.client.get(PATH,params=ARGS).json()["items"][1]
        baseline=inspect(rows)
        self.assertEqual(baseline["status"],"unchanged")
        self.assertEqual(len(baseline["products"]),28)
        self.assertTrue(all(r["before"]==r["after"] for r in baseline["products"]))
        for bad in (rows[:-1],rows[1:]+[rows[1]],rows[:-1]+[dict(rows[-1],child_asin="B0ZZZZZZZZ")],
                    *([dict(rows[0],**{k:None})]+rows[1:] for k in
                      ("amount","spend","ad_sales_amount","order_items","volume"))):
            item=inspect(bad)
            self.assertEqual(item["status"],"unverified")
            self.assertTrue(DETAIL_KEYS.isdisjoint(item))
        self.db.execute.return_value.fetchall.return_value=[
            (*record[:6],digest("other"),bid,{rows[0]["child_asin"]:["amount"]},digest("raw"))]
        self.db.execute.return_value.fetchone.return_value=(True,)
        item=inspect(rows)
        self.assertEqual(item["status"],"unverified")
        self.assertTrue(DETAIL_KEYS.isdisjoint(item))
