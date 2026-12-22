"""Synthetic daily receipts only. No store, upstream request or runtime credentials."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_v6_campaigns as ad
import v6_campaigns as campaigns
from v6_campaigns import snapshots
import v6_mcp_product_routes as routes
from v6_metrics import InvalidEvidence, PERFORMANCE, bounds
from v6_store import canonical, digest


SHOP = "GOTONOVO-US"
PROFILE = ad.P
CHILD, SIBLING, PARENT = ad.CHILD, ad.OTHER, ad.PARENT
FIRST, LAST = ad.A, ad.B
DAY = timedelta(days=1)
CTX = dict(store_id=SHOP,sid=47,scope_id="products",release_id=81,stage="preview",
           first=FIRST,last=LAST,published=bounds(FIRST)[1]+timedelta(minutes=15))
PARAMS = dict(store_id=SHOP,start_date=str(FIRST),end_date=str(LAST),release_id=81,child_asin=CHILD)
PATH = "/api/v2/ads/product-performance-evidence"


def seal(day, n, *, live=False, version="v1"):
    stamp = bounds(day)[0 if live else 1]+timedelta(seconds=45)
    return dict(capture_id=digest(str(day)+version),first_seen=stamp,last_seen=stamp,
                row_count=n,active_rows=n,manifest_sha256=digest("manifest"+version+str(day)))


def pending(day,*entities,live=False):
    # Deliberately reuse stamp and ID to ensure the status itself is pinned.
    return dict(seal(day,len(entities),live=live),pending=True,entities=list(entities),active_rows=0)


def identity(ad_id="1",child=CHILD,cid="81",gid="82",name="Campaign"):
    return ("SP",cid,gid,ad_id,child,"sku-not-for-lookup",name,"Group","enabled")


def partial(day,*rows):
    return dict(seal(day,len(rows),live=True),partial=True,rows=list(rows))


def conversion(ad_id="1",**extra):
    return (*identity(ad_id,**extra),0,0,D(0),*(None,)*6)


def priced(ad_id="2",*,cost="3.60",sales="12",orders=1,units=2,**extra):
    return (*identity(ad_id,**extra),60,5,D(cost),D(sales),orders,units,D("0.72"),D("29.99"),D("3.33"))


def fact(day,ordinal=2,child=CHILD,cid="81",gid="82",*,metrics=None,cname="A",gname="Group"):
    if metrics is None:
        metrics=(60,5,D("3.60"),1,D("12"),2,D("0.72"),D("29.99"),D("3.33"))
    return (seal(day,1)["capture_id"],1,ordinal,child,cid,gid,cname,gname,*metrics)


class ProductEvidence(unittest.TestCase):
    def setUp(self):
        self.ctx=dict(CTX,batches={FIRST:digest("source-one"),LAST:digest("source-two")})
        self.product_costs={}
        self.received_at={FIRST:bounds(FIRST)[0],LAST:bounds(LAST)[0]}
        self.verified=True
        self.members=[(FIRST,CHILD,PARENT),(LAST,CHILD,"A123456780")]
        self.selected={FIRST:seal(FIRST,3),LAST:seal(LAST,2)}
        self.facts=[fact(FIRST),fact(FIRST,3,SIBLING),fact(FIRST,4,None),fact(LAST)]
        self.ads=[]
        self.labels=[]
        self.db=MagicMock()
        self.db.info.dbname="ruiyi"
        self.queries=[]
        def execute(sql,args=None):
            self.queries.append((sql,args))
            if "SET TRANSACTION" in sql:
                return None
            if "JOIN v6.dwd_product_performance_daily" in sql:
                return [(d,child,parent,self.ctx["batches"][d],self.product_costs.get((d,child),D("3.60")),
                         self.received_at[d],self.verified) for d,child,parent in self.members]
            if "JOIN lx_source.product_day_item" in sql:
                selected=set(zip(*args[:2]))
                return [r for r in self.facts if (r[0],r[3]) in selected]
            if "r->'asin',page_no" in sql:
                return self.ads
            if "r->>'state',page_no" in sql:
                return self.labels
            self.fail("Unexpected query")
        self.db.execute.side_effect=execute
        def mocked(name,value,obj=routes):
            return self.enterContext(patch.object(obj,name,return_value=value))
        self.connect=mocked("connect",nullcontext(self.db))
        self.binding=mocked("bound",(SHOP,47,PROFILE))
        mocked("current",self.ctx)
        self.inventory=mocked("_selected",self.selected)
        self.snapshots=mocked("snapshots",{},campaigns)
        app=FastAPI()
        app.include_router(routes.router)
        self.client=TestClient(app)

    def request(self, **changes):
        params={**PARAMS,**changes}
        return self.client.get(PATH,params={k:v for k,v in params.items() if v is not None})

    def read(self,**changes):
        reply=self.request(**changes)
        self.assertEqual(reply.status_code,200,reply.text[:200])
        self.assertEqual(reply.headers["cache-control"],"no-store")
        return reply.json()

    def configs(self, day=FIRST):
        seen=bounds(day)[0]+timedelta(hours=6)
        self.snapshots.return_value={(PROFILE,i,""):replace(ad.source(i),received_at=seen) for i in (48,49,50)}
        self.ads=[("71","72",CHILD,1,1),("73","74",SIBLING,1,2)]
        self.labels=[(48,"71","","Budget campaign","enabled",1,1),
                     (49,"71","72","Negative term test","paused",1,2)]

    def test_only_selected_pairs_and_default_metric_basis(self):
        data=self.read()
        item,=data["items"]
        self.assertEqual((data["covered_days"],data["matched_days"],data["total"]),(2,2,1))
        self.assertEqual((data["ad_type"],data["status"],data["attribution"]),("SP","ready","provider_default"))
        self.assertTrue(data["after_release"])
        self.assertEqual([r["after_release"] for r in data["days"]],[False,True])
        self.assertEqual([r["source_rows"] for r in data["days"]],[1,1])
        self.assertEqual((item["source_rows"],item["observed_days"],item["campaign_id"]),(2,2,"81"))
        self.assertEqual(item["metrics"]["cost"],"7.20")
        self.assertEqual(D(item["metrics"]["acos"]),D("30"))
        self.assertEqual(item["metrics"]["basis"],"ratio_of_sums")
        self.assertNotIn(PROFILE,str(data))
        self.assertNotIn(SIBLING,str(data))
        self.assertNotIn(self.selected[FIRST]["capture_id"],str(data))
        self.assertIn("REPEATABLE READ READ ONLY",self.queries[0][0])
        sql,args=self.queries[2]
        self.assertIn("USING(capture_id,child_asin)",sql)
        self.assertIn("i.child_asin IS NOT NULL",sql)
        self.assertIn("i.ad_type='SP'",sql)
        self.assertEqual(args[1],[CHILD,CHILD])
        self.assertNotIn("dwd_ad_product_daily",sql)
        self.assertEqual(self.snapshots.call_args.kwargs["endpoint_ids"],{48,49,50})
        group=self.read(level="groups",campaign_id="81",evidence_id=data["evidence_id"])
        row,=group["items"]
        self.assertEqual(row["ad_group_id"],"82")
        self.assertNotIn("days",row)
        detail=self.read(level="groups",campaign_id="81",detail_id=row["id"],evidence_id=data["evidence_id"])
        self.assertEqual([d["metrics"]["acos"] for d in detail["items"][0]["days"]],["29.99","29.99"])
        self.assertEqual(self.request(level="groups",campaign_id="81",detail_id=item["id"],
                                      evidence_id=data["evidence_id"]).status_code,404)

    def test_sp_check_uses_all_campaigns_once_before_page_filters_and_details(self):
        self.facts=[fact(FIRST),fact(FIRST,3,cid="83",gid="84"),fact(LAST)]
        self.product_costs[FIRST,CHILD]=D("7.201")
        card=self.read(page_size=1)
        pin=card["evidence_id"]
        day,other=[r["spend_check"] for r in card["days"]]
        self.assertEqual(day,dict(scope="product",status="different",product_cost="7.201",
            report_cost="7.20",difference="0.001",children=1,compared_children=1,different_children=1,
            product_received_at=self.received_at[FIRST].astimezone(routes.PT).isoformat(timespec='seconds')))
        self.assertEqual(other["status"],"matched")
        for params in [dict(page=2),dict(campaign_id="83"),dict(level="groups",campaign_id="81"),
                       dict(level="groups",campaign_id="90",ad_group_id="99")]:
            data=self.read(page_size=1,evidence_id=pin,**params)
            self.assertEqual([d["spend_check"] for d in data["days"]],[day,other])
        detail=self.read(page_size=1,evidence_id=pin,detail_id=card["items"][0]["id"])
        self.assertNotIn("spend_check",detail["items"][0]["days"][0])
        self.product_costs[FIRST,CHILD]=D("7.20")
        self.assertEqual(self.request(page_size=1,evidence_id=pin).status_code,409)

    def test_sp_check_counts_differences_that_cancel_and_pins_each_child(self):
        self.members=[(FIRST,CHILD,PARENT),(FIRST,SIBLING,PARENT)]
        opts=dict(child_asin=None,parent_asin=PARENT)
        self.facts=[fact(FIRST,metrics=(1,1,D("1"),0,D("0"),0,None,None,None)),
                    fact(FIRST,3,SIBLING,metrics=(1,1,D("3"),0,D("0"),0,None,None,None))]
        self.product_costs={(FIRST,CHILD):D("3"),(FIRST,SIBLING):D("1")}
        card=self.read(**opts)
        day=card["days"][0]["spend_check"]
        self.assertEqual((day["status"],day["children"],day["different_children"],D(day["difference"])),
                         ("different",2,2,D(0)))
        # Same order, campaign, group and amount, with the two child IDs swapped.
        self.facts=[(*r[:3],child,*r[4:]) for r,child in zip(self.facts,[SIBLING,CHILD])]
        self.assertEqual(self.request(**opts,evidence_id=card["evidence_id"]).status_code,409)
        self.assertEqual(self.read(**opts)["days"][0]["spend_check"]["status"],"matched")
        self.facts.pop()
        partial=self.read(**opts)["days"][0]["spend_check"]
        self.assertEqual((partial["status"],partial["compared_children"],partial["report_cost"],
                          partial["difference"]),("incomplete",1,None,None))

    def test_missing_pending_no_child_no_ad_and_true_zero_sp_are_distinct(self):
        def check():
            return self.read()["days"][0]["spend_check"]
        self.product_costs[FIRST,CHILD]=D(0)
        self.facts=[]
        self.assertEqual((check()["status"],check()["report_cost"]),("no_match",None))
        self.facts=[fact(FIRST,metrics=(1,0,D(0),0,D(0),0,None,None,None))]
        self.assertEqual((check()["status"],D(check()["difference"])),("matched",D(0)))
        self.product_costs[FIRST,CHILD]=None
        self.assertEqual((check()["status"],check()["difference"]),("incomplete",None))
        self.members=[]
        self.assertEqual((check()["children"],check()["product_received_at"]),(0,None))
        self.selected.pop(FIRST)
        self.assertEqual(check()["status"],"missing")
        self.selected[FIRST]=pending(FIRST,identity())
        self.assertEqual((check()["status"],check()["difference"]),("pending",None))

    def test_unverified_or_post_release_product_price_is_rejected(self):
        self.verified=False
        self.assertEqual(self.request().status_code,503)
        self.verified=True
        self.received_at[LAST]=self.ctx["published"]+timedelta(seconds=3)
        self.assertEqual(self.request().status_code,503)

    def test_parent_cross_day_assignment_does_not_leak_and_sku_rows_sum_once(self):
        self.members=[(FIRST,CHILD,PARENT),(FIRST,SIBLING,PARENT)]
        data=self.read(child_asin=None,parent_asin=PARENT,category="shower")
        row,=data["items"]
        self.assertEqual([d["source_rows"] for d in data["days"]],[2,0])
        self.assertEqual(data["days"][-1]["status"],"no_record")
        self.assertEqual(row["metrics"]["cost"],"7.20")
        self.assertEqual(row["observed_days"],1)
        sql,args=self.queries[1]
        self.assertIn("p.parent_asin=%s",sql)
        self.assertIn("p.batch_id IS NOT NULL",sql)
        self.assertIn("v6.dim_parent_categories",sql)
        self.assertEqual(args[-2:],("shower",PARENT))
        self.members=[(FIRST,CHILD,None)]
        self.facts=[fact(FIRST),fact(FIRST,3)]
        data=self.read(unassigned=True)
        self.assertEqual(data["items"][0]["metrics"]["cost"],"7.20")
        self.assertIn("p.parent_asin IS NULL",self.queries[-2][0])
        self.members=[]
        self.assertEqual(self.read()["items"],[])

    def test_zero_null_and_sentinel(self):
        self.facts=[fact(FIRST,metrics=(10,2,D("3.12"),0,D("0"),0,None,D("99999999"),D(0)))]
        row,=self.read()["items"]
        self.assertEqual(row["metrics"]["acos"],"99999999")
        self.assertIsNone(row["metrics"]["cpc"])
        self.assertEqual(row["metrics"]["basis"],"source")
        self.facts.append(fact(LAST,metrics=(None,None,None,None,D(0),0,None,None,None)))
        row,=self.read()["items"]
        self.assertIsNone(row["metrics"]["cost"])
        self.assertIsNone(row["metrics"]["impressions"])
        self.assertIsNone(row["metrics"]["acos"])
        self.assertIsNone(row["metrics"]["roas"])
        self.assertEqual(row["metrics"]["units"],0)
        self.facts=[fact(FIRST,metrics=(0,0,D(0),0,D(0),0,None,None,None))]
        row,=self.read()["items"]
        self.assertFalse(row["configuration_only"])
        self.assertEqual(row["metrics"]["cost"],"0")
        self.assertEqual(row["source_rows"],1)

    def test_only_configured_rows_keep_empty_dates_distinct(self):
        self.configs()
        self.selected.clear()
        data=self.read()
        row,=data["items"]
        self.assertEqual((row["campaign_id"],row["state"],row["configuration_day"]),("71","enabled",str(FIRST)))
        self.assertTrue(row["configuration_only"])
        self.assertIsNone(row["metrics"])
        self.assertEqual(data["status"],"unavailable")
        self.assertEqual(data["covered_days"],0)
        self.assertTrue(all(d["source_rows"] is None and d["received_at"] is None for d in data["days"]))
        self.assertFalse(any("product_day_item" in query for query,_ in self.queries))
        self.selected[FIRST]=seal(FIRST,0)
        self.selected[LAST]=seal(LAST,2,live=True)
        data=self.read(level="groups",campaign_id="71")
        row,=data["items"]
        self.assertEqual((row["group_name"],row["state"]),("Negative term test","paused"))
        self.assertEqual([d["status"] for d in data["days"]],["empty","intraday"])
        self.assertEqual([d["source_rows"] for d in data["days"]],[0,0])
        self.assertEqual(data["intraday_days"],1)
        self.assertEqual(data["status"],"partial")
        self.configs(LAST+DAY)
        self.assertEqual(self.read(campaign_id="71")["items"],[])

    def test_partial_keeps_known_spend_and_scopes_missing_conversions_by_group(self):
        self.selected.clear()
        self.selected[LAST]=partial(LAST,conversion(),conversion("2"),conversion("3",gid="84"),
            conversion("4",child=None),conversion("5",child=SIBLING),priced("6",gid="83",sales="17.25"))
        data=self.read()
        self.assertEqual((data["partial_days"],data["pending_days"],data["intraday_days"]),(1,0,1))
        self.assertEqual((data["status"],data["covered_days"],data["closed_days"]),("partial",1,0))
        a,b=data["days"]
        self.assertEqual((a["status"],a["partial_report"],a["conversion_pending_rows"]),("missing",False,0))
        self.assertEqual((b["status"],b["partial_report"],b["conversion_pending_rows"]),("intraday",True,3))
        self.assertEqual((b["source_rows"],b["spend_check"]["status"],b["spend_check"]["report_cost"]),
                         (4,"matched","3.60"))
        item,=data["items"]
        self.assertEqual((item["observed_days"],item["source_rows"],item["pending_rows"]),(1,4,0))
        self.assertEqual((item["conversion_pending_days"],item["conversion_pending_rows"]),(1,3))
        self.assertEqual(item["metrics"],dict(impressions=60,clicks=5,cost="3.60",orders=None,
            sales=None,units=None,cpc="0.72",acos=None,roas=None,basis="ratio_of_sums"))
        pin=dict(evidence_id=data["evidence_id"])
        daily=self.read(**pin,detail_id=item["id"])["items"][0]["days"]
        self.assertEqual(daily[1]["metrics"],item["metrics"])
        self.assertEqual(daily[1]["conversion_pending_rows"],3)
        for group,count,missing in (("82",2,2),("83",1,0),("84",1,1)):
            args=dict(**pin,level="groups",campaign_id="81",ad_group_id=group)
            section=self.read(**args)
            self.assertEqual(section["days"][1]["conversion_pending_rows"],missing)
            self.assertEqual(section["days"][1]["spend_check"],b["spend_check"])
            row,=section["items"]
            self.assertFalse(row["configuration_only"])
            self.assertEqual((row["source_rows"],row["conversion_pending_rows"]),(count,missing))
            card=self.read(**args,detail_id=row["id"])["items"][0]["days"][1]
            self.assertEqual((card["partial_report"],card["conversion_pending_rows"]),(True,missing))
            self.assertEqual(card["metrics"],row["metrics"])
            m=row["metrics"]
            if missing:
                self.assertEqual(m,dict(impressions=0,clicks=0,cost="0",orders=None,sales=None,units=None,
                    cpc=None,acos=None,roas=None,basis="source" if count==1 else "ratio_of_sums"))
            else:
                self.assertEqual((m["sales"],m["orders"],m["units"],m["acos"]),("17.25",1,2,"29.99"))
        self.assertFalse(any("product_day_item" in query for query,_ in self.queries))

    def test_partial_across_days_preserves_zero_spend_and_only_known_columns(self):
        self.product_costs[LAST,CHILD]=D(0)
        self.selected[LAST]=partial(LAST,conversion(),priced(child=SIBLING))
        data=self.read()
        row,=data["items"]
        self.assertEqual((row["source_rows"],row["conversion_pending_rows"],row["pending_days"]),(2,1,0))
        self.assertEqual(row["metrics"],dict(impressions=60,clicks=5,cost="3.60",orders=None,sales=None,
                                             units=None,cpc="0.72",acos=None,roas=None,basis="ratio_of_sums"))
        day=data["days"][1]
        self.assertEqual((day["spend_check"]["status"],day["spend_check"]["report_cost"]),("matched","0"))
        self.assertEqual([args[0] for sql,args in self.queries if "product_day_item" in sql],
                         [[self.selected[FIRST]["capture_id"]]])
        self.selected[FIRST]=pending(FIRST,identity())
        held=self.read()
        row,=held["items"]
        self.assertEqual((row["pending_rows"],row["conversion_pending_days"],row["metrics"]["basis"]),(1,1,"source"))
        self.assertEqual((held["partial_days"],held["pending_days"]),(1,1))
        self.members=[(FIRST,CHILD,PARENT)]
        moved=self.read(parent_asin=PARENT)
        self.assertEqual(moved["days"][1]["conversion_pending_rows"],0)
        self.assertEqual(moved["days"][1]["spend_check"]["status"],"no_match")
        self.assertIsNone(moved["items"][0]["metrics"])

    def test_partial_pin_includes_out_of_scope_values_and_receipt_kind(self):
        self.selected.clear()
        self.selected[LAST]=partial(LAST,conversion(),priced(cid="91"),priced("3",child=None))
        first=self.read(page_size=1)
        pin=dict(evidence_id=first["evidence_id"],page_size=1,page=2)
        self.assertEqual(self.read(**pin)["items"][0]["campaign_id"],"81")
        self.selected[LAST]["rows"][2]=priced("3",child=None,cost="0")
        self.assertEqual(self.request(**pin).status_code,409)
        self.selected[LAST]=seal(LAST,3,live=True)
        self.assertEqual(self.request(**pin).status_code,409)

    def test_partial_projected_sp_rows_do_not_turn_zero_ratios_into_conversions(self):
        from test_v6_mcp_product import row as sample
        from v6_mcp_product import _line
        for day in (FIRST,LAST):
            def project(i,child,**values):
                return _line((SHOP,CTX["sid"],PROFILE),day,
                    sample(i,asin=child,profile_id=PROFILE,**values),allow_partial=True)
            self.product_costs[day,CHILD]=D(0)
            traffic=dict(impressions=0,clicks="0",spends="0.00",sales=None,orders=None,
                         ad_units=None,cpc="0",acos=0,roas="0.00")
            self.selected[day]=partial(day,project(1,CHILD,**traffic),project(2,CHILD,**traffic),
                                      project(3,None))
        data=self.read()
        row,=data["items"]
        self.assertEqual((row["conversion_pending_days"],row["conversion_pending_rows"]),(2,4))
        self.assertEqual((data["partial_days"],data["intraday_days"],data["closed_days"]),(2,2,0))
        self.assertTrue(all(c["spend_check"]["status"]=="matched" for c in data["days"]))
        self.assertEqual(row["metrics"],dict(impressions=0,clicks=0,cost="0",orders=None,sales=None,
                                             units=None,cpc=None,acos=None,roas=None,basis="ratio_of_sums"))

    def test_partial_rejects_incomplete_projection_and_out_of_day_capture(self):
        good=partial(LAST,conversion(),priced())
        nulls=(None,)*6
        for bad in (dict(good,row_count=3),dict(good,partial="yes"),dict(good,pending=True),
                    dict(good,first_seen=bounds(LAST)[1],last_seen=bounds(LAST)[1]),
                    partial(LAST,conversion(),conversion("2")),partial(LAST,priced(),priced("3")),
                    partial(LAST,conversion("2"),priced()),partial(LAST,conversion(),priced(units=None)),
                    partial(LAST,conversion()[:-1],priced()),partial(LAST,("SD",*conversion()[1:]),priced()),
                    partial(LAST,(*identity(),0,0,False,*nulls),priced()),
                    partial(LAST,(*identity(),0,None,None,*nulls),priced()),
                    partial(LAST,(*identity(),1,0,0,*nulls),priced()),
                    partial(LAST,(*identity(),0,0,0,*nulls[:-1],0),priced())):
            self.selected[LAST]=bad
            with self.subTest(bad=bad):
                self.assertEqual(self.request().status_code,503)

    def test_pending_is_identity_only_and_never_reads_performance_facts(self):
        self.selected.clear()
        self.selected[LAST]=pending(LAST,identity(),identity("2"),identity("3",SIBLING),
                                    identity("4",None),identity("5",gid="83"),live=True)
        self.configs()
        data=self.read()
        self.assertEqual([d["status"] for d in data["days"]],["missing","pending"])
        self.assertEqual([d["source_rows"] for d in data["days"]],[None,3])
        self.assertEqual((data["status"],data["pending_days"],data["intraday_days"]),("partial",1,0))
        self.assertEqual((data["closed_days"],data["covered_days"],data["matched_days"]),(0,1,1))
        self.assertEqual(data["observed_at"],data["days"][1]["received_at"])
        self.assertFalse(data["days"][1]["after_release"])
        adrow,config=data["items"]
        self.assertFalse(adrow["configuration_only"])
        self.assertTrue(config["configuration_only"])
        self.assertEqual((adrow["source_rows"],adrow["pending_rows"],adrow["pending_days"]),(3,3,1))
        self.assertEqual((config["source_rows"],config["pending_rows"],config["pending_days"]),(0,0,0))
        self.assertTrue(all(item["metrics"] is None for item in data["items"]))
        self.assertNotIn("sku-not-for-lookup",str(data))
        self.assertNotIn(SIBLING,str(data))
        opts=dict(level="groups",campaign_id="81",ad_group_id="82",evidence_id=data["evidence_id"])
        group,=self.read(**opts)["items"]
        self.assertEqual((group["observed_days"],group["pending_days"],group["pending_rows"]),(1,1,2))
        events=self.read(**opts,detail_id=group["id"])["items"][0]["days"]
        self.assertEqual(events[1]["source_rows"],2)
        self.assertTrue(all(d["metrics"] is None for d in events))
        self.assertEqual(self.read(campaign_id="99")["days"][1]["source_rows"],0)
        self.assertFalse(any("product_day_item" in sql for sql,_ in self.queries))

    def test_confirmed_subtotal_and_basis_exclude_pending_rows(self):
        self.selected[LAST]=pending(LAST,identity(),identity("2"))
        data=self.read()
        self.assertEqual([d["status"] for d in data["days"]],["ready","pending"])
        self.assertEqual((data["closed_days"],data["covered_days"],data["pending_days"]),(1,2,1))
        self.assertEqual(data["matched_days"],2)
        adrow,=data["items"]
        self.assertEqual((adrow["observed_days"],adrow["source_rows"],adrow["pending_rows"]),(2,3,2))
        self.assertEqual(adrow["metrics"]["basis"],"source")
        self.assertEqual(adrow["metrics"]["acos"],"29.99")
        self.assertEqual(adrow["metrics"]["cost"],"3.60")
        q=dict(evidence_id=data["evidence_id"],detail_id=adrow["id"])
        days=self.read(**q)["items"][0]["days"]
        self.assertEqual(days[0]["metrics"],adrow["metrics"])
        self.assertIsNone(days[1]["metrics"])
        self.assertTrue(days[1]["after_release"])
        for sql,args in self.queries:
            if "product_day_item" in sql:
                self.assertEqual(args[0],[self.selected[FIRST]["capture_id"]])
        self.selected[LAST]=seal(LAST,2)
        self.assertEqual(self.request(**q).status_code,409)
        self.selected[LAST]=pending(LAST,identity(),identity("2"),identity("3"))
        self.facts=[fact(FIRST,metrics=(0,0,D(0),0,D(0),0,None,None,None))]
        observed,=self.read()["items"]
        self.assertEqual(observed["metrics"]["cost"],"0")
        self.assertEqual(observed["metrics"]["orders"],0)
        self.facts.append(fact(FIRST,3))
        self.assertEqual(self.read()["items"][0]["metrics"]["basis"],"ratio_of_sums")

    def test_pending_rejects_duplicates_bad_scope_malformed_and_cross_day_moves(self):
        self.members=[(FIRST,CHILD,PARENT)]
        self.selected.clear()
        self.selected[LAST]=pending(LAST,identity())
        d=self.read(parent_asin=PARENT)
        self.assertEqual((d["total"],d["matched_days"],d["pending_days"]),(0,0,1))
        self.assertEqual(d["days"][1]["source_rows"],0)
        self.selected[FIRST]=pending(FIRST,identity(name="access_token=hidden"))
        first=self.read()
        self.assertIsNone(first["items"][0]["campaign_name"])
        self.selected[FIRST]["entities"][0]=identity(name="changed")
        self.assertEqual(self.request(evidence_id=first["evidence_id"]).status_code,409)
        for malformed in (pending(FIRST,identity(),identity()),pending(FIRST,identity(child="bad")),
                          pending(FIRST,identity()+tuple([0]*9)),pending(FIRST,("SD",*identity()[1:])),
                          dict(pending(FIRST,identity()),row_count=4),dict(pending(FIRST,identity()),pending="yes")):
            self.selected[FIRST]=malformed
            self.assertEqual(self.request().status_code,503)
        self.binding.return_value=(SHOP,49,PROFILE)
        self.assertEqual(self.request().status_code,403)
        self.assertFalse(any("product_day_item" in sql for sql,_ in self.queries))

    def test_page_and_detail_scope_are_pinned(self):
        self.configs()
        opts=dict(page_size=1)
        data=self.read(**opts)
        self.assertEqual((data["total"],data["has_more"]),(2,True))
        row,=data["items"]
        self.assertFalse(row["configuration_only"])
        pin={**opts,"page":2,"evidence_id":data["evidence_id"]}
        item,=self.read(**pin)["items"]
        self.assertTrue(item["configuration_only"])
        self.assertEqual(self.request(**pin,detail_id=row["id"]).status_code,404)
        tab,=self.read(**pin,detail_id=item["id"])["items"]
        self.assertEqual([d["status"] for d in tab["days"]],["no_record","no_record"])
        self.assertTrue(all(d["metrics"] is None for d in tab["days"]))
        for mismatch in (dict(category="unclassified"),dict(page_size=2)):
            self.assertEqual(self.request(**{**pin,**mismatch}).status_code,409)
        self.labels[0]=(48,"71","","Renamed","enabled",1,1)
        self.assertEqual(self.request(**pin).status_code,409)
        self.configs()
        self.members.pop()
        self.assertEqual(self.request(**pin).status_code,409)
        self.members.append((LAST,CHILD,"A123456780"))
        self.selected[LAST]=seal(LAST,2,version="v2")
        self.assertEqual(self.request(**pin).status_code,409)

    def test_all_dates_validated_and_inconsistent_evidence_rejected(self):
        self.ctx["first"]=LAST-timedelta(days=364)
        self.assertEqual(len(self.read(start_date=str(self.ctx["first"]))["days"]),365)
        for params in (dict(child_asin=None),dict(child_asin=""),dict(child_asin="bad"),
                       dict(start_date=str(LAST-timedelta(days=365))),dict(ad_type="SD"),dict(window=7),
                       dict(page=2),dict(detail_id="0"*64),dict(level="child"),dict(campaign_id="0"),
                       dict(child_asin=[CHILD,SIBLING]),dict(parent_asin=PARENT,unassigned=True),
                       dict(ad_group_id="1"),dict(release_id="081"),dict(evidence_id="abc")):
            self.assertEqual(self.request(**params).status_code,422,params)
        self.assertEqual(self.request(store_id="other").status_code,403)
        self.assertEqual(self.request(profile_id="1").status_code,403)
        self.facts=[fact(FIRST,cname=PROFILE,gname="access_token=test")]
        row,=self.read(level="groups")["items"]
        self.assertIsNone(row["campaign_name"])
        self.assertIsNone(row["group_name"])
        self.facts.append(fact(FIRST))
        self.assertEqual(self.request().status_code,503)
        self.facts.clear()
        self.selected[LAST]=self.selected[FIRST]
        self.assertEqual(self.request().status_code,503)

    def test_new_config_selector_can_never_expand_the_channel_scope(self):
        fake=MagicMock()
        fake.execute.return_value.fetchall.return_value=[]
        snapshots(fake,self.ctx,campaigns.Options(ad_type="SP"),endpoint_ids={48,49,50,54})
        self.assertCountEqual(fake.execute.call_args.args[1][2],[campaigns.PATHS[i] for i in [48,49,50]])
        fake.reset_mock()
        self.assertEqual(snapshots(fake,self.ctx,campaigns.Options(ad_type="SP"),endpoint_ids={54}),{})
        fake.execute.assert_not_called()
        for invalid in ([48],{0},{True},{"/arbitrary"}):
            with self.assertRaises(InvalidEvidence):
                snapshots(fake,self.ctx,campaigns.Options(),endpoint_ids=invalid)


class PendingInventory(unittest.TestCase):
    def test_provisional_keys_cannot_replace_sealed_receipts(self):
        entry=seal(FIRST,1)
        key=(str(FIRST),entry["capture_id"],entry["manifest_sha256"],1,entry["last_seen"].isoformat())
        self.assertEqual(routes._receipt_keys({FIRST:entry}),[key])
        held=pending(FIRST,identity(name="Gold 水龙头"))
        self.assertEqual(routes._receipt_keys({FIRST:held}),
                         [(*key,"pending",digest(canonical(held["entities"])))])
        live=partial(FIRST,conversion(),priced())
        marked,=routes._receipt_keys({FIRST:live})
        self.assertEqual(marked[5:],("partial",live["first_seen"].isoformat(),digest(canonical(live["rows"]))))

    def test_shared_archive_replays_the_correct_channel_and_supersedes_identity_only(self):
        import v6_brand_routes as brands
        import v6_partial_brand as archive
        from test_v6_unreported_conversions import collect,mixed,SCOPE,DAY as day,NOW
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(True,)
        ctx=dict(CTX,store_id=SCOPE[0],sid=SCOPE[1],first=day,last=day)
        for layout,endpoint in ((archive.PRODUCT,routes),(archive.BRAND,brands)):
            pages,_=collect(layout.source,mixed(layout.source))
            body,attrs=archive._pack(SCOPE,day,pages,layout)
            sha=digest(body)
            key=digest(canonical([SCOPE[0],"lingxing-mcp",layout.tool,sha,attrs]))
            with self.subTest(layout=layout.kind), patch.object(layout.source,"selected",return_value={}), \
                 patch.object(archive,"bound",return_value=SCOPE), \
                 patch.object(archive,"_latest",return_value=[(key,NOW,NOW,body,sha,attrs)]) as latest, \
                 patch("v6_pending_metrics._inventory",side_effect=AssertionError("Day already covered")):
                result=endpoint._selected(db,ctx,SCOPE[2],day,day)
                latest.assert_called_once_with(db,SCOPE[0],day,day,{},layout)
                self.assertTrue(result[day]["partial"])
                self.assertEqual(result[day]["rows"],pages[0][-1])
                with patch.object(db,"execute",side_effect=AssertionError("No sealed fact query")):
                    if endpoint is routes:
                        child=pages[0][-1][0][4]
                        facts,costs=routes._facts(db,SCOPE[0],SCOPE[2],result,
                                                 routes._inventory(result,[day]),{(day,child):PARENT})
                        self.assertEqual([r[-1] for r in costs[day,child]],[D(0),D("0.37")])
                        metrics=[r[-1] for r in facts]
                    else:
                        entries=brands._campaign_days(db,SCOPE[0],SCOPE[2],result,[day])[day]
                        metrics=[entries[k]["metrics"] for k in ("1","2")]
                    self.assertEqual([m["sales"] for m in metrics],[None,D("7.81")])
                    self.assertEqual([m["orders"] for m in metrics],[None,1])
                    self.assertEqual([m["cost"] for m in metrics],[D(0),D("0.37")])
                sealed={day:seal(day,0)}
                layout.source.selected.return_value=sealed
                self.assertIs(endpoint._selected(db,ctx,SCOPE[2],day,day),sealed)
                latest.assert_called_once()

    def test_pending_source_never_replaces_a_seal_or_enters_search_term_fallback(self):
        import v6_mcp_product as product
        import v6_partial_brand as archive
        import v6_pending_metrics as evidence
        import v6_product_terms as terms
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(True,)
        official={FIRST:seal(FIRST,1)}
        mixed={FIRST:pending(FIRST,identity()),LAST:pending(LAST,identity())}
        with patch.object(product,"selected",return_value=official), \
             patch.object(archive,"bound",return_value=(SHOP,CTX["sid"],PROFILE)), \
             patch.object(archive,"_latest",return_value=[]) as latest, \
             patch.object(evidence,"bound",return_value=(SHOP,CTX["sid"],PROFILE)), \
             patch.object(evidence,"_inventory",return_value=mixed) as inspect:
            selected=routes._selected(db,CTX,PROFILE,FIRST,LAST)
            latest.assert_called_once_with(db,SHOP,FIRST,LAST,official,archive.PRODUCT)
            self.assertIs(selected[FIRST],official[FIRST])
            self.assertIs(selected[LAST],mixed[LAST])
            self.assertEqual(set(official),{FIRST})
            self.assertEqual(inspect.call_args.args[-2:],(official,False))
            refs={LAST:SimpleNamespace(state="missing")}
            self.assertEqual(terms._fallback(db,CTX,PROFILE,refs),{})
            inspect.assert_called_once()
            with self.assertRaises(InvalidEvidence):
                routes._selected(db,CTX,"9999",FIRST,LAST)
            inspect.assert_called_once()


@unittest.skipUnless(os.environ.get("RUIYI_V6_INTEGRATION_DSN"), "isolated PostgreSQL only")
class ProjectionSQL(unittest.TestCase):
    def test_sealed_item_membership_and_configuration(self):
        # The product receipt uses the real table and validator. Business
        # assignments and configuration snapshots are synthetic inline rows.
        import test_v6_mcp_product as sample
        source = sample.Source("test_empty_receipt")
        self.addCleanup(source.doCleanups)
        source.setUp()
        source.save([sample.row(1,asin=CHILD),sample.row(2,asin=CHILD),
                     sample.row(3,asin=SIBLING),sample.row(4,asin=None)])
        db,day = source.db,source.day
        ctx = dict(source.ctx,release_id=41,scope_id="scope",published=source.now-timedelta(seconds=5),
                   batches={day:"bound"})
        at=ctx["published"].isoformat()
        shop,sid,profile = sample.SCOPE
        span = dict(store_id=shop,report_date=str(day),scope_id=ctx["scope_id"],batch_id="bound")
        def member(child,parent):
            return dict(span,child_asin=child,parent_asin=parent,sid=sid,source_scope="asin",currency_code="USD",
                        ads_sp_cost="2.46" if child==CHILD else "1.23",captured_at=at)
        perf = [member(CHILD,PARENT),member(SIBLING,None),dict(member(CHILD,None),batch_id="previous")]
        sources = {(profile,n,""):replace(ad.source(n,profile),received_at=source.now) for n in (48,49,50)}
        config = []
        for n,payload in ((48,dict(name="C")), (49,dict(name="G",ad_group_id="12")),
                          (50,dict(asin=CHILD,ad_group_id="12"))):
            config.append(dict(batch_id=sources[profile,n,""].batch,page_no=1,row_no=1,
                               raw_payload=dict(payload,campaign_id="101",state="enabled",profile_id=profile)))
        tables = [
            ("v6.sys_release_day","store_id text,report_date date,scope_id text,batch_id text,release_id bigint",
             [dict(span,release_id=41)]),
            ("v6.dwd_product_performance_daily","store_id text,report_date date,scope_id text,batch_id text,"
             "child_asin text,parent_asin text,sid bigint,source_scope text,currency_code text,"
             "ads_sp_cost numeric,captured_at timestamptz",perf),
            ("v6.sys_batch","store_id text,scope_id text,batch_id text,sid bigint,state text,currency text,"
             "endpoint text,issues jsonb,expected_rows int,received_rows int,"
             "first_day date,last_day date,received_at timestamptz,verified_at timestamptz",
             [dict(span,sid=sid,state='checked',currency='USD',first_day=str(day),last_day=str(day),
                   endpoint=PERFORMANCE,issues=dict(blocking=[]),expected_rows=2,received_rows=2,
                   received_at=at,verified_at=at)]),
            ("v6.ods_record","batch_id text,page_no int,row_no int,raw_payload jsonb",config)]
        class Fixture:
            def execute(self,sql,args=None):
                prefix,params=[],[]
                for i,(table,fields,rows) in enumerate(tables):
                    if table in sql:
                        sql=sql.replace(table,f"fixture{i}")
                        prefix.append(f"fixture{i} AS (SELECT * FROM jsonb_to_recordset(%s::jsonb) t({fields}))")
                        params.append(canonical(rows))
                if not prefix:
                    return db.execute(sql,args)
                sql=sql.strip()
                if sql.startswith("WITH "):
                    sql=", "+sql[5:]
                return db.execute("WITH "+", ".join(prefix)+" "+sql,(*params,*args))
        def scoped(**kwargs):
            return routes._read(Fixture(),ctx,[day],"campaigns",campaigns.Options(**kwargs),1,20,None,None)
        with patch.object(routes,"bound",return_value=sample.SCOPE), patch.object(
                campaigns,"snapshots",return_value=sources):
            product=scoped(child_asin=CHILD)
            self.assertEqual(product["matched_days"],1)
            self.assertEqual(product["days"][0]["source_rows"],2)
            self.assertEqual(product["items"][0]["metrics"]["cost"],D("2.46"))
            self.assertEqual(product["days"][0]["spend_check"]["status"],"matched")
            self.assertEqual(product["days"][0]["spend_check"]["difference"],D(0))
            self.assertIsNone(product["items"][0]["metrics"]["acos"])
            self.assertTrue(product["items"][1]["configuration_only"])
            self.assertEqual(product["items"][1]["campaign_name"],"C")
            self.assertEqual(scoped(parent_asin=PARENT)["days"][0]["source_rows"],2)
            self.assertEqual(scoped(child_asin=CHILD,unassigned=True)["items"],[])
            self.assertEqual(scoped(child_asin=SIBLING,unassigned=True)["items"][0]["metrics"]["acos"],D(99999999))
            perf[0]["ads_sp_cost"]="2.50"
            changed=scoped(child_asin=CHILD)["days"][0]["spend_check"]
            self.assertEqual((changed["status"],changed["difference"]),("different",D("0.04")))
            perf[0]["ads_sp_cost"]=None
            self.assertEqual(scoped(child_asin=CHILD)["days"][0]["spend_check"]["status"],"incomplete")
            perf[0]["captured_at"]=(source.now+timedelta(minutes=1)).isoformat()
            with self.assertRaises(InvalidEvidence):
                scoped(child_asin=CHILD)
