"""Release-pinned product allocations and independent Sponsored Brands evidence."""
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal as D
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import v6_brand_routes as routes
from v6_metrics import InvalidEvidence, bounds
from v6_store import canonical, digest
from test_v6_mcp_product_routes import SHOP, PROFILE, CHILD, SIBLING, PARENT, FIRST, LAST, DAY, CTX, PARAMS, seal, pending


PATH = "/api/v2/ads/brand-allocation"
FIELDS = tuple(routes._FIELDS)


def row(day,cid="81",kind="SB",asins=None,cost="3.60",sales="12.00",units=None,ordinal=2,**extra):
    label=extra.get("name","Campaign "+cid)
    field=extra.get("types",["VIDEO" if kind=="SBV" else "PRODUCT_COLLECTION"])
    return (seal(day,1)["capture_id"],1,ordinal,cid,label,extra.get("state","enabled"),kind,
            field,[CHILD] if asins is None else asins,extra.get("templates",2),
            120,3,None if cost is None else D(cost),0,None if sales is None else D(sales),units,
            D("1.20"),D("99999999" if sales=="0" else "30.05"),D("3.33"))


def product(day,asins=None,selected=("2.03","1.00","9.15","10"),store=("5.60","8.00","15.00","1.50")):
    return (day,digest(str(day)),bounds(day)[0]+timedelta(seconds=20),4,[CHILD] if asins is None else asins,
            *(D(v) if v is not None else None for v in (*store,*selected)))


def entity(cid="81",kind="SB",**extra):
    return row(FIRST,cid=cid,kind=kind,**extra)[3:10]


def partial(day,*rows):
    return dict(seal(day,len(rows),live=True),partial=True,rows=list(rows))


def exposure(cid="81",**extra):
    return (*entity(cid,**extra),0,*(None,)*8)


def conversion(cid="81",**extra):
    return (*entity(cid,**extra),0,0,D(0),*(None,)*6)


def priced(cid="81",*,cost="3.60",sales="12",units=None,orders=1,**extra):
    return (*entity(cid,**extra),120,3,D(cost),D(sales),orders,units,D("1.20"),D("30.05"),D("3.33"))


class BrandEvidence(unittest.TestCase):
    def setUp(self):
        self.ctx=dict(CTX,closed_through=LAST)
        self.products=[product(FIRST),product(LAST)]
        self.selected={FIRST:seal(FIRST,4),LAST:seal(LAST,2)}
        self.rows=[row(FIRST,asins=[CHILD,SIBLING,CHILD]),row(FIRST,"82",asins=[],cost="2",sales="3",ordinal=3),
                   row(FIRST,"83","SBV",asins=[SIBLING],cost="8",sales="1.50",ordinal=4),
                   row(FIRST,"84","UNKNOWN",asins=[],cost="0",sales="0",ordinal=5),
                   row(LAST,cost="7.00",sales="20.00",state="paused",templates=1,units=3),
                   row(LAST,"83","SBV",asins=[],cost="7",sales="1",ordinal=3)]
        self.db=MagicMock()
        self.db.info.dbname="ruiyi"
        self.queries=[]
        def execute(sql,args=None):
            self.queries.append((sql,args))
            if "REPEATABLE READ READ ONLY" in sql:
                return None
            if "v6.dwd_product_performance_daily" in sql:
                return self.products
            if "FROM lx_source.brand_day_item" in sql:
                return [r for r in self.rows if r[0] in args[1]]
            self.fail("Unexpected DB statement")
        self.db.execute.side_effect=execute
        def mock(name,value):
            return self.enterContext(patch.object(routes,name,return_value=value))
        self.conn=mock("connect",nullcontext(self.db))
        self.inventory=mock("_selected",self.selected)
        self.held=mock("_held_reviews",{})
        mock("current",self.ctx)
        self.source=mock("bound",(SHOP,self.ctx["sid"],PROFILE))
        self.release=mock("_release",SimpleNamespace(sid=self.ctx["sid"],
            batches={d:digest(str(d)) for d in (FIRST,LAST)}))
        app=FastAPI()
        app.include_router(routes.router)
        self.client=TestClient(app)

    def request(self,**kwargs):
        params={**PARAMS,**kwargs}
        return self.client.get(PATH,params={k:v for k,v in params.items() if v is not None})

    def read(self,**kwargs):
        r=self.request(**kwargs)
        self.assertEqual(r.status_code,200,r.text[:256])
        self.assertEqual(r.headers["cache-control"],"no-store")
        return r.json()

    def test_creative_is_only_a_link_never_a_divisor(self):
        d=self.read()
        self.assertEqual(d["allocation"]["shared_ads_sb_cost"],"4.06")
        self.assertEqual(d["allocation_days"],2)
        self.assertEqual(d["source"],"lingxing-mcp")
        self.assertTrue(d["independent_snapshot"])
        self.assertTrue(d["after_release"])
        self.assertEqual([r["after_release"] for r in d["days"]],[False,True])
        self.assertEqual(d["matched_days"],2)
        self.assertEqual(d["covered_days"],2)
        self.assertEqual(d["status"],"ready")
        self.assertEqual(d["total"],1)
        item,=d["items"]
        self.assertEqual((item["scope"],item["campaign_id"]),("campaign","81"))
        self.assertEqual((item["shared"],item["product_count"],item["matched_product_count"]),(True,2,1))
        self.assertEqual(item["source_rows"],2)
        self.assertEqual((item["state"],item["template_count"]),("paused",1))
        self.assertEqual(item["metrics"]["cost"],"10.60")
        self.assertEqual(item["metrics"]["sales"],"32.00")
        self.assertIsNone(item["metrics"]["units"])
        self.assertEqual(item["metrics"]["basis"],"ratio_of_sums")
        self.assertNotIn("days",item)
        self.assertNotIn(PROFILE,str(d))
        self.assertNotIn(SIBLING,str(d))
        self.assertNotIn(self.selected[FIRST]["capture_id"],str(d))
        self.assertNotIn("Campaign 82",str(d))
        a,b=[day["store_comparison"] for day in d["days"]]
        self.assertEqual(a["scope"],"store")
        self.assertEqual(a["campaign"]["shared_ads_sb_cost"],"5.60")
        self.assertEqual(a["unsplit_campaigns"],1)
        self.assertEqual(a["blocked_fields"],[])
        self.assertTrue(all(D(v)==0 for v in a["difference"].values()))
        self.assertEqual(b["difference"]["shared_ads_sb_cost"],"-1.40")
        self.assertEqual(d["store_comparison"]["difference"]["shared_ads_sbv_cost"],"1.00")
        detail=self.read(evidence_id=d["evidence_id"],detail_id=item["id"])
        row_days=detail["items"][0]["days"]
        self.assertEqual([c["source_rows"] for c in row_days],[1,1])
        self.assertEqual([c["shared"] for c in row_days],[True,False])
        self.assertEqual([c["template_count"] for c in row_days],[2,1])
        self.assertEqual(row_days[0]["metrics"]["acos"],"30.05")
        self.assertEqual(row_days[0]["metrics"]["basis"],"source")
        self.assertIn("READ ONLY",self.queries[0][0])
        self.assertIn("r.release_id=%s",self.queries[1][0])
        self.assertIn("p.child_asin=%s",self.queries[1][0])
        self.assertNotIn("ad_product_daily",str(self.queries))

    def test_parent_moves_and_no_reassigning_a_day_by_sku_or_campaign(self):
        self.products=[product(FIRST,[CHILD,SIBLING]),product(LAST,[],(None,)*4)]
        d=self.read(child_asin=None,parent_asin=PARENT,category="shower")
        self.assertEqual((d["matched_days"],d["allocation_days"]),(1,1))
        self.assertEqual(d["allocation"]["shared_ads_sb_cost"],"2.03")
        self.assertIsNone(d["days"][-1]["allocation"])
        self.assertEqual(d["days"][-1]["product_count"],0)
        self.assertEqual(d["days"][-1]["status"],"no_record")
        self.assertEqual(d["days"][-1]["source_rows"],0)
        self.assertEqual(d["total"],2)
        item=next(i for i in d["items"] if i["campaign_id"]=="81")
        self.assertEqual(item["matched_product_count"],2)
        self.assertEqual(item["metrics"]["cost"],"3.60")
        self.assertEqual(item["observed_days"],1)
        query,args=self.queries[1]
        self.assertIn("v6.dim_parent_categories",query)
        self.assertIn("p.parent_asin=%s",query)
        self.assertIn("shower",args)
        self.assertIn(PARENT,args)
        self.assertNotIn(CHILD,args)
        self.products=[product(FIRST),product(LAST)]
        self.read(unassigned=True)
        self.assertIn("p.parent_asin IS NULL",self.queries[-2][0])

    def test_unsplit_unknown_zero_null_and_missing_are_per_measure(self):
        self.rows[3]=row(FIRST,"84","MIXED",cost="8",sales="0",ordinal=5)
        day=self.read()["days"][0]["store_comparison"]
        self.assertIsNone(day["difference"]["shared_ads_sb_cost"])
        self.assertIsNone(day["difference"]["shared_ads_sbv_cost"])
        self.assertEqual(D(day["difference"]["shared_ads_sbv_sales"]),0)
        self.assertEqual(set(day["blocked_fields"]),set(FIELDS[:2]))
        self.rows[3]=row(FIRST,"84","UNKNOWN",cost="0",sales=None,ordinal=5)
        self.products[0]=product(FIRST,selected=("0","1",None,"2"))
        d=self.read()
        day=d["days"][0]["store_comparison"]
        self.assertIsNone(day["difference"]["shared_ads_sb_sales"])
        self.assertIsNone(d["store_comparison"]["difference"]["shared_ads_sb_sales"])
        self.assertEqual(D(day["difference"]["shared_ads_sb_cost"]),0)
        self.assertEqual(d["days"][0]["allocation"]["shared_ads_sb_cost"],"0")
        self.assertIsNone(d["allocation"]["shared_ads_sb_sales"])
        self.assertNotIn("shared_ads_sb_cost",day["blocked_fields"])

    def test_disputed_evidence_stays_out_of_totals_and_invalidates_pagination(self):
        del self.selected[FIRST]
        before=self.read()
        self.held.return_value={FIRST:dict(day=FIRST,different_count=7,campaign_count=154)}
        after=self.read()
        self.assertNotEqual(before["evidence_id"],after["evidence_id"])
        self.assertEqual(after["days"][0]["held_review"]["different_count"],7)
        self.assertEqual(after["days"][0]["status"],"missing")
        self.assertIsNone(after["days"][0]["store_comparison"]["campaign"])
        self.assertIsNone(after["store_comparison"])
        self.assertNotIn("held_review",after["days"][1])
        for key in ("allocation","covered_days","closed_days","total","status"):
            self.assertEqual(before[key],after[key])
        self.assertEqual(self.request(evidence_id=before["evidence_id"]).status_code,409)

    def test_missing_empty_and_intraday_do_not_erase_allocation(self):
        self.selected.clear()
        d=self.read()
        self.assertEqual(d["status"],"unavailable")
        self.assertEqual(d["allocation_days"],2)
        self.assertEqual(d["allocation"]["shared_ads_sb_cost"],"4.06")
        self.assertIsNone(d["store_comparison"])
        self.assertIsNone(d["days"][0]["store_comparison"]["campaign"])
        self.assertTrue(all(day["source_rows"] is None for day in d["days"]))
        self.assertFalse(any("brand_day_item" in q for q,_ in self.queries))
        self.selected.update({FIRST:seal(FIRST,0),LAST:seal(LAST,1,live=True)})
        self.rows=[row(LAST,cost="3",sales="0")]
        d=self.read()
        self.assertIsNone(d["store_comparison"])
        self.assertEqual([x["status"] for x in d["days"]],["empty","intraday"])
        self.assertEqual([x["source_rows"] for x in d["days"]],[0,1])
        self.assertEqual(d["items"][0]["metrics"]["acos"],"99999999")
        self.assertIsNone(d["items"][0]["metrics"]["units"])
        self.assertEqual((d["intraday_days"],d["closed_days"],d["status"]),(1,1,"partial"))
        detail=self.read(evidence_id=d["evidence_id"],detail_id=d["items"][0]["id"])
        date_row=detail["items"][0]["days"][0]
        self.assertEqual(date_row["source_rows"],0)
        self.assertIsNone(date_row["metrics"])
        self.assertIsNone(date_row["shared"])

    def test_pending_does_not_replace_the_product_allocation_or_invent_a_comparison(self):
        self.selected.clear()
        self.selected[FIRST]=pending(FIRST,entity(asins=[CHILD,SIBLING,CHILD]),entity("82",asins=[]))
        self.selected[LAST]=pending(LAST,entity(asins=[CHILD],state="paused",templates=3),live=True)
        d=self.read()
        self.assertEqual((d["status"],d["matched_days"],d["pending_days"]),("partial",2,2))
        self.assertEqual((d["covered_days"],d["closed_days"],d["intraday_days"]),(2,0,0))
        self.assertIsNone(d["store_comparison"])
        self.assertEqual(d["allocation_days"],2)
        self.assertEqual(d["allocation"]["shared_ads_sb_cost"],"4.06")
        item,=d["items"]
        self.assertEqual((item["source_rows"],item["observed_days"],item["pending_rows"],item["pending_days"]),(2,2,2,2))
        self.assertEqual((item["template_count"],item["state"]),(3,"paused"))
        self.assertEqual((item["product_count"],item["matched_product_count"],item["shared"]),(2,1,True))
        self.assertEqual((item["first_observed"],item["last_observed"]),(str(FIRST),str(LAST)))
        self.assertIsNone(item["metrics"])
        self.assertEqual(d["observed_at"],d["days"][1]["received_at"])
        for day in d["days"]:
            self.assertEqual((day["status"],day["source_rows"]),("pending",1))
            self.assertIsNotNone(day["received_at"])
            self.assertEqual(day["allocation"]["shared_ads_sbv_sales"],"10")
            self.assertIsNotNone(day["store_comparison"]["product"])
            self.assertIsNone(day["store_comparison"]["campaign"])
            self.assertIsNone(day["store_comparison"]["difference"])
        detail=self.read(detail_id=item["id"],evidence_id=d["evidence_id"])
        days=detail["items"][0]["days"]
        self.assertTrue(all(day["metrics"] is None and day["status"]=="pending" for day in days))
        self.assertEqual([d["shared"] for d in days],[True,False])
        self.assertFalse(any("brand_day_item" in sql for sql,_ in self.queries))
        self.assertNotIn(SIBLING,str(d))

    def test_confirmed_metrics_are_independent_of_newer_pending_identity(self):
        self.selected[LAST]=pending(LAST,entity(kind="SBV",state="paused"),entity("83",asins=[]))
        d=self.read()
        self.assertEqual((d["matched_days"],d["pending_days"],d["closed_days"]),(2,1,1))
        item,=d["items"]
        self.assertEqual((item["kind"],item["state"],item["source_rows"]),("MIXED","paused",2))
        self.assertEqual((item["pending_rows"],item["pending_days"]),(1,1))
        self.assertEqual(item["metrics"]["basis"],"source")
        self.assertEqual(item["metrics"]["cost"],"3.60")
        self.assertEqual(item["metrics"]["acos"],"30.05")
        self.assertIsNone(item["metrics"]["units"])
        self.assertIsNone(d["store_comparison"])
        self.assertTrue(d["after_release"])
        self.assertEqual([day["after_release"] for day in d["days"]],[False,True])
        q=dict(detail_id=item["id"],evidence_id=d["evidence_id"])
        detail=self.read(**q)["items"][0]["days"]
        self.assertEqual(detail[0]["metrics"],item["metrics"])
        self.assertIsNone(detail[1]["metrics"])
        for sql,args in self.queries:
            if "brand_day_item" in sql:
                self.assertEqual(args[1],[self.selected[FIRST]["capture_id"]])
        self.selected[LAST]=seal(LAST,2)
        self.assertEqual(self.request(**q).status_code,409)
        self.rows[0]=row(FIRST,cost="0",sales="0")
        self.selected[LAST]=pending(LAST,entity())
        self.assertEqual(self.read()["items"][0]["metrics"]["cost"],"0")

    def test_pending_requires_same_day_creative_and_unique_campaign(self):
        self.selected.clear()
        self.selected[FIRST]=pending(FIRST,entity(asins=[SIBLING]),entity("82",asins=[]))
        self.selected[LAST]=pending(LAST,entity(asins=[CHILD]))
        self.products[1]=product(LAST,[],(None,)*4)
        d=self.read()
        self.assertEqual(d["items"],[])
        self.assertEqual(d["matched_days"],0)
        self.assertEqual(d["pending_days"],2)
        self.assertEqual([a["source_rows"] for a in d["days"]],[0,0])
        self.selected[FIRST]["entities"][0]=entity()
        self.assertEqual(self.request(evidence_id=d["evidence_id"]).status_code,409)
        for broken in (pending(FIRST,entity(),entity()),pending(FIRST,entity(asins=["bad"])),
                       pending(FIRST,entity(kind="SP")),pending(FIRST,entity(templates=-1)),
                       pending(FIRST,entity()+tuple([0]*9)),dict(pending(FIRST,entity()),row_count=2)):
            self.selected[FIRST]=broken
            self.assertEqual(self.request().status_code,503)
        self.assertFalse(any("brand_day_item" in sql for sql,_ in self.queries))

    def test_partial_traffic_zeros_are_distinct_from_exposure_only_and_final_zero(self):
        self.selected.clear()
        self.selected[LAST]=partial(LAST,conversion(),exposure("82"),priced("83",sales="0",orders=0),
                                    conversion("84",asins=[SIBLING]),exposure("85",asins=[]))
        data=self.read()
        self.assertEqual((data["status"],data["partial_days"],data["pending_days"]),("partial",1,0))
        self.assertIsNone(data["store_comparison"])
        absent,live=data["days"]
        self.assertEqual((absent["partial_report"],absent["conversion_pending_rows"]),(False,0))
        self.assertEqual((live["status"],live["source_rows"],live["conversion_pending_rows"],
                          live["exposure_only_rows"]),("intraday",3,1,1))
        self.assertEqual(live["allocation"]["shared_ads_sb_cost"],"2.03")
        self.assertIsNone(live["store_comparison"]["campaign"])
        self.assertIsNone(live["store_comparison"]["difference"])
        self.assertEqual({r["campaign_id"] for r in data["items"]},{"81","82","83"})
        for item in data["items"]:
            cid=item["campaign_id"]
            expected=int(cid=="81")
            waiting=int(cid=="82")
            self.assertEqual((item["conversion_pending_days"],item["conversion_pending_rows"]),(expected,expected))
            self.assertEqual((item["pending_days"],item["exposure_only_days"]),(waiting,waiting))
            detail=self.read(evidence_id=data["evidence_id"],detail_id=item["id"])["items"][0]
            earlier,day=detail["days"]
            self.assertEqual(earlier["conversion_pending_rows"],0)
            self.assertEqual((day["status"],day["partial_report"]),("intraday",True))
            self.assertEqual((day["conversion_pending_rows"],day["exposure_only_rows"]),(expected,waiting))
            self.assertEqual(item["metrics"],day["metrics"])
            if cid=="81":
                self.assertEqual(item["metrics"],dict(impressions=0,clicks=0,cost="0",sales=None,
                    orders=None,units=None,cpc=None,acos=None,roas=None,basis="source"))
            elif cid=="82":
                self.assertIsNone(item["metrics"])
            else:
                self.assertEqual((item["metrics"]["sales"],item["metrics"]["orders"]),("0",0))
        self.assertFalse(any("brand_day_item" in sql for sql,args in self.queries))
        self.selected[LAST]["rows"][3]=exposure("84",asins=[SIBLING])
        self.assertEqual(self.request(evidence_id=data["evidence_id"]).status_code,409)

    def test_partial_conversions_suppress_only_incomplete_measures_across_days(self):
        self.selected[LAST]=partial(LAST,conversion(),priced("82",asins=[]))
        data=self.read()
        item,=data["items"]
        self.assertEqual((item["pending_days"],item["conversion_pending_days"],item["source_rows"]),(0,1,2))
        self.assertEqual(item["metrics"],dict(impressions=120,clicks=3,cost="3.60",orders=None,
            sales=None,units=None,cpc="1.20",acos=None,roas=None,basis="ratio_of_sums"))
        self.assertEqual(data["days"][0]["store_comparison"]["campaign"]["shared_ads_sb_cost"],"5.60")
        self.assertIsNone(data["days"][1]["store_comparison"]["campaign"])
        self.assertIsNone(data["store_comparison"])
        self.selected[FIRST]=partial(FIRST,exposure(),priced("82",asins=[]))
        item,=self.read()["items"]
        self.assertEqual((item["pending_rows"],item["conversion_pending_rows"],item["exposure_only_days"]),(1,1,1))
        self.assertEqual((item["metrics"]["cost"],item["metrics"]["basis"]),("0","source"))
        self.products[1]=product(LAST,asins=[])
        apart=self.read()
        self.assertEqual((apart["days"][1]["source_rows"],apart["days"][1]["conversion_pending_rows"]),(0,0))
        self.assertIsNone(apart["items"][0]["metrics"])

    def test_partial_brand_projection_with_null_ratios_still_proves_zero_spend(self):
        from test_v6_mcp_brand import sample
        from v6_mcp_brand import _project
        def project(i,**values):
            return _project((SHOP,CTX["sid"],PROFILE),LAST,
                sample(i,creative_asins=[CHILD],profile_id=PROFILE,**values),allow_partial=True)
        self.selected.clear()
        self.selected[LAST]=partial(LAST,project(1,impressions=0,clicks=0,spends="0.00",
            sales=None,orders=None,ad_units=None,cpc=None,acos=None,roas=None),project(2))
        data=self.read()
        day=data["days"][1]
        self.assertEqual((day["partial_report"],day["conversion_pending_rows"],day["exposure_only_rows"]),
                         (True,1,0))
        full,traffic=data["items"]
        self.assertEqual((full["metrics"]["orders"],full["metrics"]["sales"]),(1,"20"))
        self.assertEqual(traffic["metrics"]["cost"],"0")
        self.assertIsNone(traffic["metrics"]["sales"])
        self.assertIsNone(day["store_comparison"]["campaign"])

    def test_partial_reports_keep_zero_exposure_distinct_from_priced_zero(self):
        self.selected.clear()
        empty=exposure("1",asins=[CHILD,SIBLING,CHILD])
        # 151 identity rows with zero impressions and three measured campaigns.
        # The 150 unrelated identities and one priced sibling do not qualify.
        other=[exposure(str(i),asins=[]) for i in range(2,152)]
        zero=(*entity("152"),0,0,D("0.00"),D("0.00"),0,0,None,None,None)
        self.selected[LAST]=partial(LAST,empty,*other,zero,
            priced("153",orders=2,sales="32.10"),priced("154",asins=[SIBLING]))
        data=self.read()
        self.assertEqual((data["status"],data["partial_days"],data["pending_days"]),("partial",1,0))
        self.assertEqual((data["intraday_days"],data["covered_days"],data["closed_days"]),(1,1,0))
        self.assertEqual(data["total"],3)
        self.assertEqual(data["matched_days"],1)
        missing,day=data["days"]
        self.assertEqual((missing["partial_report"],missing["exposure_only_rows"]),(False,0))
        self.assertEqual(day["status"],"intraday")
        self.assertTrue(day["partial_report"])
        self.assertEqual((day["exposure_only_rows"],day["source_rows"]),(1,3))
        self.assertIsNone(day["store_comparison"]["campaign"])
        self.assertIsNone(day["store_comparison"]["difference"])
        self.assertIsNone(data["store_comparison"])
        self.assertEqual(day["allocation"]["shared_ads_sb_cost"],"2.03")
        self.assertEqual(day["store_comparison"]["product"]["shared_ads_sb_cost"],"5.60")
        full,real_zero,only=data["items"]
        self.assertEqual((full["campaign_id"],full["metrics"]["sales"],full["metrics"]["orders"]),
                         ("153","32.10",2))
        self.assertIsNone(full["metrics"]["units"])
        self.assertEqual(real_zero["metrics"]["cost"],"0.00")
        self.assertEqual(real_zero["metrics"]["impressions"],0)
        self.assertEqual((only["source_rows"],only["observed_days"],only["matched_product_count"]),(1,1,1))
        self.assertIsNone(only["metrics"])
        for item,k in [(full,0),(real_zero,0),(only,1)]:
            self.assertEqual((item["pending_days"],item["pending_rows"],item["exposure_only_days"]),(k,k,k))
            current=self.read(evidence_id=data["evidence_id"],detail_id=item["id"])
            old,selected=current["items"][0]["days"]
            self.assertEqual((old["status"],old["partial_report"],old["exposure_only_rows"]),("missing",False,0))
            self.assertEqual((selected["status"],selected["source_rows"]),("intraday",1))
            self.assertEqual((selected["partial_report"],selected["exposure_only_rows"]),(True,k))
            self.assertEqual(selected["metrics"],item["metrics"])
        self.assertFalse(any("brand_day_item" in sql for sql,_ in self.queries))

    def test_mixed_days_preserve_source_ratio_and_do_not_expand_association(self):
        self.selected[LAST]=partial(LAST,exposure(),priced("82",asins=[SIBLING]))
        data=self.read()
        self.assertEqual([d["partial_report"] for d in data["days"]],[False,True])
        self.assertEqual([d["exposure_only_rows"] for d in data["days"]],[0,1])
        self.assertEqual((data["closed_days"],data["matched_days"],data["intraday_days"]),(1,2,1))
        row,=data["items"]
        self.assertEqual(row["pending_rows"],1)
        self.assertEqual(row["exposure_only_days"],1)
        self.assertEqual(row["metrics"]["cost"],"3.60")
        self.assertEqual(row["metrics"]["acos"],"30.05")
        self.assertEqual(row["metrics"]["basis"],"source")
        self.assertTrue(data["days"][0]["store_comparison"]["campaign"])
        self.assertTrue(all(a[1]==[self.selected[FIRST]["capture_id"]] for s,a in self.queries
                            if "brand_day_item" in s))
        self.products[1]=product(LAST,[],(None,)*4)
        apart=self.read()
        self.assertEqual(apart["days"][1]["exposure_only_rows"],0)
        self.assertEqual(apart["days"][1]["source_rows"],0)
        self.assertEqual(apart["items"][0]["pending_days"],0)
        self.assertEqual(apart["partial_days"],1)
        self.assertEqual(apart["allocation_days"],1)
        self.products[1]=product(LAST)
        self.selected[FIRST]=pending(FIRST,entity())
        waiting=self.read()
        self.assertEqual((waiting["partial_days"],waiting["pending_days"],waiting["intraday_days"]),(1,1,1))
        row,=waiting["items"]
        self.assertEqual((row["pending_rows"],row["pending_days"],row["exposure_only_days"]),(2,2,1))
        self.assertIsNone(row["metrics"])

    def test_partial_pin_covers_unseen_campaigns_and_raw_measure_changes(self):
        self.selected.clear()
        rows=[exposure("1"),priced("2"),priced("3",asins=[])]
        self.selected[LAST]=partial(LAST,*rows)
        data=self.read(page_size=1)
        q=dict(page_size=1,evidence_id=data["evidence_id"],page=2)
        self.assertEqual(self.read(**q)["items"][0]["campaign_id"],"1")
        for change in [priced("3",asins=[],sales="100"),priced("3",asins=[SIBLING]),
                       priced("3",asins=[],templates=9)]:
            self.selected[LAST]=partial(LAST,*rows[:2],change)
            self.assertEqual(self.request(**q).status_code,409)
        self.selected[LAST]=pending(LAST,entity("1"),entity("2"),entity("3"),live=True)
        self.assertEqual(self.request(**q).status_code,409)

    def test_partial_rejects_invalid_shape_or_timing(self):
        good=partial(LAST,exposure(),priced("90"))
        nulls=(None,)*8
        for bad in (dict(good,first_seen=bounds(LAST)[1],last_seen=bounds(LAST)[1]),
                    dict(good,partial="true"),dict(good,row_count=1),
                    dict(good,pending=True,entities=[entity(),entity("90")]),
                    partial(LAST,exposure()),partial(LAST,priced("90")),
                    partial(LAST,exposure(),conversion("90")),partial(LAST,conversion(),conversion("90")),
                    partial(LAST,priced("90"),(*entity(),0,False,0,*(None,)*6)),
                    partial(LAST,priced("90"),(*entity(),0,0,0,*(None,)*5,0)),
                    partial(LAST,exposure(),priced()),
                    partial(LAST,exposure(),priced("90")[:15]),
                    partial(LAST,exposure(),priced("90",orders=-1)),
                    partial(LAST,priced("90"),(*entity(),False,*nulls)),
                    partial(LAST,priced("90"),(*entity(),2,*nulls)),
                    partial(LAST,priced("90"),(*entity(),0,None,D(0),*nulls[2:]))):
            with self.subTest(bad=bad):
                self.selected[LAST]=bad
                self.assertEqual(self.request().status_code,503)

    def test_paging_pin_keeps_same_release_assignment_and_capture(self):
        self.rows[1]=row(FIRST,"82","SBV",units=0,ordinal=3,cost="15")
        self.rows[4]=row(LAST,"81","SBV",units=0,state="paused")
        d=self.read(page_size=1)
        self.assertEqual(d["total"],2)
        self.assertEqual(d["items"][0]["campaign_id"],"82")
        self.assertTrue(d["has_more"])
        q=dict(page_size=1,page=2,evidence_id=d["evidence_id"])
        item,=self.read(**q)["items"]
        self.assertEqual(item["kind"],"MIXED")
        self.assertEqual(set(item["creative_types"]),{"PRODUCT_COLLECTION","VIDEO"})
        self.assertEqual(self.request(**q,detail_id=d["items"][0]["id"]).status_code,404)
        self.assertEqual(self.request(**q,category="unclassified").status_code,409)
        self.products[0]=product(FIRST,[],(None,)*4)
        self.assertEqual(self.request(**q).status_code,409)
        self.products[0]=product(FIRST)
        self.selected[LAST]=seal(LAST,2,version="v2")
        for i in (4,5):
            self.rows[i]=(self.selected[LAST]["capture_id"],*self.rows[i][1:])
        self.assertEqual(self.request(**q).status_code,409)

    def test_reject_malformed_and_unbound_requests(self):
        for invalid in [dict(child_asin=None),dict(child_asin="bad"),dict(child_asin=[CHILD,SIBLING]),
                        dict(parent_asin=PARENT,unassigned=True),dict(ad_type="SP"),dict(profile_id=PROFILE),
                        dict(page=2),dict(detail_id="a"*64),dict(detail_id="x"),dict(window=7),
                        dict(release_id="081"),dict(start_date=str(LAST-365*DAY))]:
            self.assertEqual(self.request(**invalid).status_code,422)
        self.assertEqual(self.request(store_id="not-my-shop").status_code,403)
        self.conn.assert_not_called()
        self.source.return_value=(SHOP,1,PROFILE)
        self.assertEqual(self.request().status_code,403)
        self.source.return_value=(SHOP,self.ctx["sid"],PROFILE)
        self.rows[0]=row(FIRST,name="access_token=do-not-display")
        self.rows[4]=row(LAST,name=PROFILE)
        self.assertIsNone(self.read()["items"][0]["campaign_name"])
        self.rows[1]=row(FIRST,"81",ordinal=3)
        self.assertEqual(self.request().status_code,503)
        self.rows.pop()
        self.assertEqual(self.request().status_code,503)
        self.rows[1]=row(FIRST,"82",ordinal=3)
        self.assertEqual(self.request().status_code,503)
        self.inventory.side_effect=InvalidEvidence("private content")
        self.assertNotIn("private content",self.request().text)
        self.release.return_value.batches[FIRST]="changed"
        self.assertEqual(self.request().status_code,503)

    def test_one_year_product_data_with_no_campaign_receipts(self):
        self.selected.clear()
        self.ctx["first"]=start=LAST-364*DAY
        self.products=[product(start+DAY*n) for n in range(365)]
        self.release.return_value.batches={row[0]:row[1] for row in self.products}
        d=self.read(start_date=str(start))
        self.assertEqual((d["expected_days"],d["allocation_days"],d["covered_days"]),(365,365,0))
        self.assertEqual(d["allocation"]["shared_ads_sb_cost"],"740.95")



class BrandPendingInventory(unittest.TestCase):
    def test_only_brand_pending_source_selected_and_checked_empty_has_priority(self):
        import v6_mcp_brand as brand
        import v6_partial_brand as archive
        import v6_pending_metrics as evidence
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(True,)
        official={LAST:seal(LAST,0)}
        mixed={FIRST:pending(FIRST,entity()),LAST:pending(LAST,entity())}
        with patch.object(brand,"selected",return_value=official), \
             patch.object(archive,"bound",return_value=(SHOP,CTX["sid"],PROFILE)), \
             patch.object(archive,"_latest",return_value=[]) as latest, \
             patch.object(evidence,"bound",return_value=(SHOP,CTX["sid"],PROFILE)), \
             patch.object(evidence,"_inventory",return_value=mixed) as inspect:
            selected=routes._selected(db,CTX,PROFILE,FIRST,LAST)
            latest.assert_called_once_with(db,SHOP,FIRST,LAST,official,archive.BRAND)
            self.assertIs(selected[LAST],official[LAST])
            self.assertIs(selected[FIRST],mixed[FIRST])
            self.assertEqual(set(official),{LAST})
            self.assertEqual(inspect.call_args.args[-2:],(official,True))
            with self.assertRaises(InvalidEvidence):
                routes._selected(db,dict(CTX,sid=999),PROFILE,FIRST,LAST)
            inspect.assert_called_once()
            latest.assert_called_once()

    def test_real_partial_replay_replaces_pending_but_never_a_sealed_day(self):
        import v6_mcp_brand as brand
        import v6_partial_brand as archive
        import v6_pending_metrics as evidence
        from test_v6_partial_brand_capture import collect, opening, SCOPE, NOW, DAY as day
        pages,_=collect(opening())
        body,attrs=archive._pack(SCOPE,day,pages)
        sha=digest(body)
        key=digest(canonical([SCOPE[0],"lingxing-mcp",brand.CAMPAIGN,sha,attrs]))
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(True,)
        earlier=day-DAY
        ctx=dict(CTX,store_id=SCOPE[0],sid=SCOPE[1],first=earlier,last=day)
        outstanding={d:pending(d,entity(),live=True) for d in (earlier,day)}
        sealed={day:seal(day,0)}
        with patch.object(brand,"selected",side_effect=[{},{},sealed]), \
             patch.object(archive,"bound",return_value=SCOPE), \
             patch.object(archive,"_latest",side_effect=[[],[(key,NOW,NOW,body,sha,attrs)],[]]) as latest, \
             patch.object(evidence,"bound",return_value=SCOPE), \
             patch.object(evidence,"_inventory",return_value=outstanding) as inspect:
            def read():
                return routes._selected(db,ctx,SCOPE[2],earlier,day)
            initial=read()
            self.assertTrue(initial[day]["pending"])
            mixed=read()
            self.assertTrue(mixed[day]["partial"])
            self.assertIs(mixed[earlier],outstanding[earlier])
            self.assertEqual(inspect.call_args.args[-2:],({day:mixed[day]},True))
            with patch.object(db,"execute",side_effect=AssertionError("No formal rows to read")):
                rows=routes._campaign_days(db,SCOPE[0],SCOPE[2],mixed,[earlier,day])[day]
            self.assertEqual((len(rows),sum(r["metrics"] is None for r in rows.values())),(154,151))
            self.assertEqual([rows[str(i)]["metrics"]["impressions"] for i in (1,2,3)],[4,3,1])
            self.assertEqual(rows["1"]["metrics"]["cost"],0)
            self.assertIsNone(rows["1"]["metrics"]["units"])
            final=read()
            latest.assert_called_with(db,SCOPE[0],earlier,day,sealed,archive.BRAND)
            self.assertIs(final[day],sealed[day])
            self.assertEqual(set(sealed),{day})
            self.assertEqual(len({digest(canonical(routes._brand_keys(data)))
                                  for data in (initial,mixed,final)}),3)


@unittest.skipUnless(os.environ.get("RUIYI_V6_INTEGRATION_DSN"), "isolated PostgreSQL only")
class BrandProjectionSQL(unittest.TestCase):
    def test_daily_membership_and_profile_totals_use_different_populations(self):
        import test_v6_mcp_brand as sample
        source=sample.SealedBrand("test_brand_and_sp_remain_separate_and_corruption_refuses_replay")
        self.addCleanup(source.doCleanups)
        source.setUp()
        db,day,at=source.db,source.day,source.at
        shop,sid,profile=sample.SCOPE
        receipts=[sample.sample(1,creative_asins=[CHILD,SIBLING]),
                  sample.sample(2,creative_asins=[],ad_group_creative_type=["PRODUCT_COLLECTION"])]
        pages,totals=sample.report(sample.payload(receipts),day=day,at=at)
        sample.product._write(db,sample.SCOPE,day,pages,totals,brand=True)
        ctx=dict(source.ctx,release_id=84,scope_id="product",closed_through=day-DAY,published=at)
        span=dict(store_id=shop,scope_id=ctx["scope_id"],report_date=str(day),batch_id="bound")
        def member(asin,parent,sb,sbv):
            return dict(span,sid=sid,child_asin=asin,parent_asin=parent,
                        source_scope="asin",currency_code="USD",captured_at=at.isoformat(),
                        shared_ads_sb_cost=sb,shared_ads_sbv_cost=sbv,shared_ads_sb_sales="10",
                        shared_ads_sbv_sales="10")
        products=[member(CHILD,PARENT,"1.75","0.50"),member(SIBLING,None,"0.75","2.00"),
                  dict(member(CHILD,None,"2000","2200"),batch_id="old")]
        tables=[
            ("v6.sys_release_day","store_id text,scope_id text,report_date date,batch_id text,release_id bigint",
             [dict(span,release_id=ctx["release_id"])]),
            ("v6.dwd_product_performance_daily","store_id text,scope_id text,report_date date,batch_id text,"
             "child_asin text,parent_asin text,sid bigint,source_scope text,currency_code text,captured_at timestamptz,"
             "shared_ads_sb_cost numeric,shared_ads_sbv_cost numeric,shared_ads_sb_sales numeric,shared_ads_sbv_sales numeric",products),
            ("v6.dim_parent_categories","store_id text,parent_asin text,category text",
             [dict(store_id=shop,parent_asin=PARENT,category="shower")]),
            ("v6.sys_batch","store_id text,scope_id text,batch_id text,received_at timestamptz,verified_at timestamptz",
             [dict(store_id=shop,scope_id="product",batch_id="bound",received_at=at.isoformat(),verified_at=at.isoformat())])]
        class Fixture:
            def execute(self,sql,args=None):
                if "v6.sys_release_day" not in sql:
                    return db.execute(sql,args)
                prefix,params=[],[]
                for i,(table,columns,rows) in enumerate(tables):
                    sql=sql.replace(table,f"input{i}")
                    prefix.append(f"input{i} AS (SELECT * FROM jsonb_to_recordset(%s::jsonb) r({columns}))")
                    params.append(canonical(rows))
                sql=sql.replace("WITH facts AS","WITH "+", ".join(prefix)+", facts AS")
                return db.execute(sql,(*params,*args))
        def read(**kwargs):
            return routes._read(Fixture(),ctx,[day],routes.Options(**kwargs),1,20,None,None)
        release=SimpleNamespace(sid=sid,batches={day:"bound"})
        with patch.object(routes,"_release",return_value=release),patch.object(routes,"bound",return_value=sample.SCOPE):
            d=read(parent_asin=PARENT,category="shower")
            self.assertEqual(d["allocation"]["shared_ads_sb_cost"],D("1.75"))
            self.assertEqual(d["allocation"]["shared_ads_sbv_cost"],D("0.50"))
            self.assertEqual(d["items"][0]["product_count"],2)
            self.assertEqual(d["items"][0]["matched_product_count"],1)
            self.assertEqual(d["items"][0]["metrics"]["cost"],D("2.50"))
            self.assertTrue(all(x==0 for x in d["days"][0]["store_comparison"]["difference"].values()))
            self.assertIsNone(read(child_asin=CHILD,unassigned=True)["allocation"])
            self.assertEqual(read(child_asin=SIBLING,unassigned=True)["allocation"]["shared_ads_sb_cost"],D("0.75"))
            products[1]["shared_ads_sb_sales"]=None
            d=read(child_asin=CHILD)
            self.assertEqual(d["allocation"]["shared_ads_sb_sales"],D("10"))
            self.assertIsNone(d["days"][0]["store_comparison"]["difference"]["shared_ads_sb_sales"])
            # More than one date in the same publication. The prior date
            # must not affect the selected child's totals or today's store.
            prior = day-DAY
            rels,headers=tables[0][2],tables[3][2]
            rels.append(dict(rels[0],report_date=str(prior),batch_id="prior"))
            headers.append(dict(headers[0],batch_id="prior",received_at=(at-DAY).isoformat(),
                                verified_at=(at-DAY).isoformat()))
            products.append(dict(member(CHILD,PARENT,"12.50","8.40"),report_date=str(prior),
                                 captured_at=(at-DAY).isoformat(),batch_id="prior"))
            release.batches[prior]="prior"
            span_ctx=dict(ctx,first=prior)
            def values(dates):
                return routes._product_days(Fixture(),span_ctx,routes.Options(child_asin=CHILD),dates)
            current=values([day])
            self.assertEqual(list(current),[day])
            pair=values([prior,day])
            self.assertEqual(pair[day],current[day])
            self.assertEqual(pair[day]["store"]["shared_ads_sb_cost"],D("2.50"))
            self.assertEqual(pair[prior]["allocation"]["shared_ads_sb_cost"],D("12.50"))
            self.assertEqual(pair[prior]["store"]["shared_ads_sbv_cost"],D("8.40"))
            products[-1]["captured_at"]=at.isoformat()
            with self.assertRaises(InvalidEvidence):
                values([prior,day])
            self.assertEqual(current,values([day]))
            headers[0]["verified_at"]=(at+timedelta(seconds=1)).isoformat()
            with self.assertRaises(InvalidEvidence):
                values([day])
