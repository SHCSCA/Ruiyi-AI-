"""Synthetic V6.3 window, identity and disclosure checks. No live credentials."""
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_v6_campaigns as ad
import test_v6_mcp_terms as fixtures
from test_v6_mcp_terms import FIRST, LAST, SCOPE, METRICS, receipt, term
from v6_ad_routes import Batch
import v6_campaigns as campaigns
import v6_mcp_terms as m
import v6_product_terms as p

A = "B000000001"
B = "B000000002"
PARENT = "A123456789"
CTX = dict(fixtures.CTX, first=FIRST, last=LAST, scope_id="fixture")
PATH = "/api/v2/ads/product-terms"
DEFAULT = dict(fixtures.PARAMS, child_asin=A, ad_type="SP")


def product_days(state="captured"):
    return {(d,p.PRODUCT,""): Batch(d,p.PRODUCT,"",s,str(d),"product")
            for d,s in ((FIRST,state),(LAST,"missing"))}


def listing(shared=True):
    return [(1, *term(), [FIRST], ["BROAD"], shared)]


def calculator(n):
    return (20*n, 3*n, METRICS[2]*n, 2*n, METRICS[4]*n, 4*n, None, None, None)


class ProductTerms(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(m.router)
        self.client = TestClient(app)
        self.sql = []
        self.scope = product_days()
        self.links = [(FIRST,"90","91",[A,B],[A])]
        self.listing = listing()
        aggregate = (*term()[:4],2,2,FIRST,LAST,"Campaign","Group",*calculator(2))
        self.db = fixtures.database([receipt(), receipt(LAST)],
                daily=[(None,*aggregate),(FIRST,*term()),(LAST,*term(day=LAST))],
                targets=[("keyword","waterfall","broad","1",1,2,*METRICS)])
        prior = self.db.execute.side_effect
        def query(sql, args=None):
            if "v6.dwd_ad_product_daily" in sql:
                self.sql.append((sql,args))
                return iter(self.links)
            if "FROM aggregated WHERE" in sql:
                self.sql.append((sql,args))
                result = MagicMock()
                result.fetchall.return_value = self.listing
                return result
            return prior(sql,args)
        self.db.execute.side_effect = query
        self.connect = self.enterContext(patch.object(m, "connect",return_value=nullcontext(self.db)))
        self.enterContext(patch.object(m, "current",return_value=CTX))
        self.select = self.enterContext(patch.object(p, "select_batches",return_value=self.scope))
        self.mcp_products = self.enterContext(patch("v6_mcp_product.selected",return_value={}))

    def get(self, **changes):
        return self.client.get(PATH,params={**DEFAULT, **changes})

    def test_peer_first_request_keeps_cutoff_but_issues_new_evidence(self):
        from datetime import datetime,timezone
        stamp=datetime(2026,12,14,18,3,12,345678,tzinfo=timezone.utc)
        q=dict(search="  Tea Cup  ",search_mode="exact",targeted_as_of=stamp.isoformat())
        prior=self.db.execute.side_effect
        def clock(sql,args=None):
            if sql=="SELECT transaction_timestamp()":
                return MagicMock(fetchone=lambda:(stamp+timedelta(seconds=4),))
            return prior(sql,args)
        self.db.execute.side_effect=clock
        with patch.object(p.focus,"independent",return_value=True),patch.object(m,"read",return_value={}) as read:
            resp=self.get(**q)
            self.assertEqual(resp.status_code,200,resp.text)
            self.assertEqual(read.call_args.kwargs["through"],stamp)
            self.assertEqual(read.call_args.kwargs["search"],q["search"])
            self.assertIsNone(read.call_args.kwargs["evidence_id"])
            for edit in (dict(search_mode="contains"),dict(search=""),dict(page=2),
                         dict(spend_min="0"),dict(match_type="EXACT"),
                         dict(targeted_as_of=(stamp+timedelta(days=1)).isoformat())):
                self.assertEqual(self.get(**dict(q,**edit)).status_code,422)
            self.assertEqual(read.call_count,1)

    def test_sp_closed_day_link_shared_scope_and_drill(self):
        result = self.get()
        self.assertEqual(result.status_code,200)
        data = result.json()
        self.assertEqual([d["product_status"] for d in data["days"]],["captured","missing"])
        self.assertEqual(data["status"],"partial")
        self.assertEqual(data["covered_days"],2)
        self.assertEqual(data["product"],dict(channel="SP",child_asin=A,parent_asin=None,category="ALL",
            unassigned=False,covered_days=1,matched_days=1,available_days=1,
            supported=True,metrics_basis="group_on_linked_days"))
        item, = data["items"]
        self.assertEqual((item["product_count"],item["child_asins"],item["shared"]),(2,[A],True))
        self.assertNotIn(B,str(data))
        self.assertNotIn(SCOPE[2],str(data))
        self.assertEqual(item["linked_dates"],[str(FIRST)])
        self.assertEqual(item["metrics"]["cost"],"3.60")
        self.assertEqual(item["query"]," Raw Query ")
        detail = self.get(term_id=item["term_id"],evidence_id=data["evidence_id"],detail_date=str(LAST)).json()
        self.assertEqual(detail["term"],item)
        self.assertEqual([d["linked"] for d in detail["items"]],[True,False])
        self.assertEqual([d["child_asins"] for d in detail["items"]],[[A],[]])
        self.assertEqual(detail["items"][1]["metrics"]["cost"],"3.60")
        self.assertEqual(detail["target_total"],1)
        self.assertEqual(detail["targets"][0]["row"],2)
        self.assertEqual(detail["daily_basis"],"whole_group")
        self.assertEqual(self.sql[-1][1]["list_start"],0)

    def test_unsupported_missing_empty_and_filtered_do_not_widen(self):
        for change in (dict(ad_type="SB"),dict(ad_type="SD")):
            data = self.get(**change).json()
            self.assertEqual(data["items"],[])
            self.assertFalse(data["product"]["supported"])
            self.assertEqual(data["product"]["covered_days"],0)
        self.select.assert_not_called()
        for state in ("empty","unprojected","intraday_only","conflict","missing"):
            self.select.return_value = product_days(state)
            data = self.get().json()
            self.assertEqual(data["items"],[])
            self.assertEqual(data["product"]["covered_days"],int(state=="empty"))
            self.assertEqual(data["days"][0]["product_status"],state)
        self.assertEqual(self.sql,[])
        self.links = []
        self.select.return_value = product_days()
        data = self.get().json()
        self.assertEqual(data["product"]["matched_days"],0)
        self.assertEqual(data["items"],[])
        self.assertEqual(len(self.sql),1)

    def test_linked_day_amount_must_match_even_when_row_count_and_dates_agree(self):
        data=self.get().json()
        item,=data["items"]
        args=dict(term_id=item["term_id"],evidence_id=data["evidence_id"])
        for index,value in ((2,Decimal("9.98")),(2,None),(7,Decimal("3.60"))):
            values=list(METRICS)
            values[index]=value
            self.listing=[(1,*term(metrics=values),[FIRST],["BROAD"],True)]
            with self.subTest(index=index,value=value):
                self.assertEqual(self.get(**args).status_code,503)
        self.listing=listing()
        detail=self.get(**args).json()
        self.assertEqual(detail["term"]["metrics"]["cost"],"3.60")
        self.assertEqual([r["linked"] for r in detail["items"]],[True,False])
        self.assertEqual([r["metrics"]["cost"] for r in detail["items"]],["3.60","3.60"])

    def test_product_filters_never_leak_to_unscoped_route(self):
        for update in (dict(child_asin=""),dict(child_asin="invalid"),dict(child_asin=[A,B]),
                       dict(unassigned=True,parent_asin=PARENT),dict(extra=True),dict(match_type="xyz"),
                       dict(traffic="unknown"),dict(include_partial="1"),dict(include_partial="yes"),
                       dict(include_partial=["true","false"]),dict(traffic=["ALL","CLICKS_NO_ORDERS"]),
                       dict(orders_min="1.1"),dict(acos_min="-1"),dict(spend_min=5,spend_max=1)):
            self.assertEqual(self.get(**update).status_code,422)
        self.assertEqual(self.client.get(PATH,params=fixtures.PARAMS).status_code,422)
        self.assertEqual(self.client.get(fixtures.PATH,params=DEFAULT).status_code,422)
        self.assertEqual(self.get(store_id="other").status_code,403)
        self.connect.assert_not_called()
        self.assertEqual(self.get(profile_id="987").status_code,403)
        self.assertEqual(self.get(group_id="91").status_code,422)
        self.assertEqual(self.get(start_date=str(FIRST-timedelta(days=1))).status_code,422)
        self.assertEqual(self.get(page=2).status_code,422)

    def test_inactive_native_ads_never_expand_to_another_source_or_whole_group(self):
        self.select.return_value={(d,p.PRODUCT,""):Batch(d,p.PRODUCT,"","captured",str(d),"product")
                                  for d in (FIRST,LAST)}
        self.links=[]
        data=self.get(campaign_id="90",group_id="91").json()
        self.assertEqual((data["status"],data["total"],data["items"]),("empty",0,[]))
        self.assertEqual((data["product"]["covered_days"],data["product"]["matched_days"],
                          data["product"]["available_days"]),(2,0,0))
        self.assertTrue(all(d["product_source"]=="openapi" and d["product_status"]=="captured"
                            and not d["product_matched"] for d in data["days"]))
        self.mcp_products.assert_not_called()
        self.assertEqual(len(self.sql),1)
        query=self.sql[0][0]
        self.assertIn("d.impressions>0 OR d.clicks>0 OR d.cost>0",query)
        self.assertIn("HAVING bool_and(d.child_asin IS NOT NULL AND d.child_asin ~ '^[A-Z0-9]{10}$')",query)
        self.assertFalse(any(c.args[0] in (m._LIST,m._DAILY,m._TARGETS) for c in self.db.execute.call_args_list))

        # A previously inactive second ASIN is no longer counted in the
        # shared group. The amount comes solely from the term report.
        self.links=[(FIRST,"90","91",[A],[A])]
        self.listing=listing(False)
        stale=self.get(campaign_id="90",group_id="91",evidence_id=data["evidence_id"])
        self.assertEqual(stale.status_code,409)
        fresh=self.get(campaign_id="90",group_id="91").json()
        item,=fresh["items"]
        self.assertEqual((item["product_count"],item["shared"],item["metrics"]["cost"]),(1,False,"3.60"))
        self.mcp_products.assert_not_called()

    def test_pin_covers_options_membership_and_product_proof(self):
        data = self.get().json()
        item, = data["items"]
        opts = dict(term_id=item["term_id"],evidence_id=data["evidence_id"])
        for update in (dict(search_mode="exact"),dict(match_type="EXACT"),dict(orders_min=0),
                       dict(traffic="CLICKS_NO_ORDERS"),dict(include_partial=True),
                       dict(parent_asin=PARENT),dict(category="shower"),dict(shared="SINGLE")):
            self.assertEqual(self.get(**opts,**update).status_code,409)
        self.links = [(FIRST,"90","91",[A],[A])]
        self.assertEqual(self.get(**opts).status_code,409)
        self.links = [(FIRST,"90","91",[A,B],[A])]
        self.select.return_value = product_days("conflict")
        self.assertEqual(self.get(**opts).status_code,409)
        self.select.return_value = product_days()
        self.listing = [(0,None)]
        self.assertEqual(self.get(**opts).status_code,404)

    def test_dated_parent_category_group_and_target_filters_precede_paging(self):
        result = self.get(parent_asin=PARENT,category="shower",campaign_id="90",group_id="91",
            shared="SHARED",search_mode="exact",search=" Raw Query ",match_type="BROAD",
            spend_max="3.60",acos_min="6.05",orders_min="1",clicks_max="3",include_partial=True)
        self.assertEqual(result.status_code,200)
        (links,scope),(sql,args) = self.sql
        self.assertIn("p.batch_id IS NOT NULL", links)
        self.assertIn("p.report_date=r.report_date",links)
        self.assertIn("r.release_id=%s",links)
        self.assertIn("p.parent_asin=%s",links)
        self.assertIn("p.child_asin=%s",links)
        self.assertIn("d.ad_group_id=%s",links)
        self.assertIn("v6.dim_parent_categories", links)
        self.assertIn(PARENT,scope)
        self.assertNotIn(PARENT,links)
        self.assertIn("i.ad_type='SP'",sql)
        self.assertIn("l.day=d.report_day",sql)
        self.assertIn("l.campaign=i.campaign_id AND l.grp=i.group_id",sql)
        self.assertLess(sql.index("cost <= %(spend_max)s"),sql.index("LIMIT"))
        self.assertIn("source_rows=1 THEN acos",sql)
        self.assertIn("sales>0",sql)
        self.assertIn("ANY(kinds)",sql)
        self.assertIn('i.query_raw COLLATE "C"=%(search)s',sql)
        self.assertNotIn(" Raw Query ",sql)
        self.assertEqual(args["spend_max"],Decimal("3.60"))
        self.assertEqual(args["days"],[FIRST])
        self.assertEqual(args["multi"],[True])
        self.assertEqual(args["representatives"],[A])

    def test_incomplete_product_period_blocks_numeric_filters_even_at_zero(self):
        prior=self.get().json()
        same=self.get(traffic="ALL",include_partial=False).json()
        self.assertEqual(prior["evidence_id"],same["evidence_id"])
        item,=prior["items"]
        for filters in (dict(search_mode="exact",search=item["query"]),dict(shared="SHARED"),dict(match_type="BROAD")):
            data=self.get(**filters).json()
            self.assertEqual((data["status"],data["total"]),("partial",1))
            self.assertFalse(data.get("metric_filter_blocked"))
        self.sql.clear()
        for filters in [dict(traffic="CLICKS_NO_ORDERS")]+[
                {f"{metric}_{side}":0} for metric in ("orders","clicks","spend","acos") for side in ("min","max")]:
            with self.subTest(filters=filters):
                data=self.get(**filters).json()
                self.assertEqual((data["status"],data["total"],data["items"],data["has_more"]),("partial",0,[],False))
                self.assertTrue(data["metric_filter_blocked"])
                self.assertEqual(data["product"]["covered_days"],1)
                pin=data["evidence_id"]
                page=self.get(**filters,page=2,evidence_id=pin).json()
                self.assertEqual((page["metric_filter_blocked"],page["total"]),(True,0))
                self.assertEqual(self.get(**filters,term_id=item["term_id"],evidence_id=pin).status_code,404)
                self.assertEqual(self.get(**filters,page=2,evidence_id=pin,include_partial=True).status_code,409)
        self.assertFalse(any("FROM aggregated WHERE" in sql for sql,_ in self.sql))

    def test_complete_unlinked_dates_count_for_coverage_not_term_amounts(self):
        self.select.return_value={(d,p.PRODUCT,""):Batch(d,p.PRODUCT,"",state,str(d),"product")
                                  for d,state in ((FIRST,"captured"),(LAST,"empty"))}
        filters=dict(clicks_min=3,orders_max=2)
        data=self.get(**filters).json()
        item,=data["items"]
        self.assertEqual((data["status"],data["product"]["covered_days"],data["product"]["matched_days"]),
                         ("ready",2,1))
        self.assertEqual(item["linked_dates"],[str(FIRST)])
        self.assertFalse(data.get("metric_filter_blocked"))
        args=dict(term_id=item["term_id"],evidence_id=data["evidence_id"])
        detail=self.get(**filters,**args).json()
        self.assertEqual(detail["term"]["metrics"]["orders"],2)
        self.assertEqual([d["linked"] for d in detail["items"]],[True,False])
        self.assertEqual(self.get(**args).status_code,409)
        self.listing=[(0,None)]
        self.assertEqual(self.get(**filters,**args).status_code,404)

    def test_intraday_and_missing_term_reports_do_not_qualify_as_complete(self):
        self.select.return_value={(d,p.PRODUCT,""):Batch(d,p.PRODUCT,"","captured",str(d),"product")
                                  for d in (FIRST,LAST)}
        prior=self.db.execute.side_effect
        def execute(sql,args=None):
            if sql==m._BATCHES:
                return iter(receipts)
            return prior(sql,args)
        self.db.execute.side_effect=execute
        for receipts in ([],[receipt()],[receipt(),receipt(LAST,intraday=True,shift=1)],
                         [receipt(),receipt(LAST,0,intraday=True,shift=1)]):
            for traffic in ("ALL","CLICKS_NO_ORDERS"):
                data=self.get(traffic=traffic,spend_min=0).json()
                self.assertEqual(data["status"],"partial" if receipts else "unavailable")
                self.assertTrue(data["metric_filter_blocked"])
                self.assertEqual(data["total"],0)
            opted=self.get(spend_min=0,include_partial=True).json()
            self.assertFalse(opted.get("metric_filter_blocked"))
            self.assertEqual(opted["total"],int(bool(receipts)))
        receipts=[receipt(),receipt(LAST,0)]
        self.assertEqual(self.get(spend_min=0).json()["total"],1)
        self.select.return_value[LAST,p.PRODUCT,""]=Batch(LAST,p.PRODUCT,"","captured",
                                                           str(LAST),"product",reason="intraday_as_of_release")
        self.assertTrue(self.get(spend_min=0).json()["metric_filter_blocked"])

    def test_broken_relation_and_mixed_selection_fail_closed(self):
        for invalid in ([*self.links,*self.links],[(FIRST,"90","91",[A],[B])],
                        [(LAST,"90","91",[A,B],[A])],[(FIRST,"90","91",[A,B],[B])]):
            self.links = invalid
            self.assertEqual(self.get().status_code,503)
        self.links = [(FIRST,"90","91",[A,B],[A])]
        self.listing = listing(False)
        self.assertEqual(self.get().status_code,503)

    def test_parent_scope_can_choose_only_eligible_children(self):
        self.links = [(FIRST,"90","91",[A,B,"B000000003"],[A,B])]
        data = self.client.get(PATH,params={**fixtures.PARAMS,"parent_asin":PARENT}).json()
        row, = data["items"]
        self.assertEqual(row["child_asins"],[A,B])
        self.assertEqual(row["product_count"],3)
        self.assertTrue(row["shared"])
        self.assertEqual(row["metrics"]["cost"],"3.60")
        self.assertNotIn("B000000003",str(data))
        self.links = [(FIRST,"90","91",[A],[A])]
        self.listing = listing(False)
        data = self.get(unassigned=True).json()
        self.assertTrue(data["product"]["unassigned"])
        self.assertIn("p.parent_asin IS NULL",self.sql[-2][0])
        self.assertFalse(data["items"][0]["shared"])

    def test_whole_year_cannot_select_a_non_product_day_or_unknown_group(self):
        first = LAST - timedelta(days=364)
        self.select.return_value = {
            (d,p.PRODUCT,""): Batch(d,p.PRODUCT,"","missing")
            for d in (first+timedelta(days=i) for i in range(365))
        }
        self.select.return_value.update(product_days())
        with patch.object(m,"current",return_value=dict(CTX,first=first)):
            data = self.get(start_date=str(first)).json()
            self.assertEqual(len(data["days"]),365)
            self.assertEqual(data["expected_days"],365)
            self.assertEqual(data["covered_days"],2)
            self.assertEqual(data["product"]["matched_days"],1)
            self.assertEqual(data["product"]["available_days"],1)
            self.assertEqual(self.sql[-1][1]["days"],[FIRST])
            self.assertEqual(self.sql[-1][1]["campaigns"],["90"])
            self.assertEqual(self.sql[-1][1]["groups"],["91"])
            self.assertEqual(self.get(start_date=str(first-timedelta(days=1))).status_code,422)
            self.listing = [(1,*term(group="92"),[FIRST],["BROAD"],True)]
            self.assertEqual(self.get(start_date=str(first)).status_code,503)
            self.listing = [(1,*term(day=LAST),[LAST],["BROAD"],True)]
            self.assertEqual(self.get(start_date=str(first)).status_code,503)

    def test_same_group_different_children_over_time_is_not_exclusive(self):
        row = (*term()[:4],2,2,FIRST,LAST,"Campaign","Group",*calculator(2),
               [FIRST,LAST],["BROAD","PHRASE"], True)
        links = {(FIRST,"90","91"):([A],[A]),(LAST,"90","91"):([B],[B])}
        item = p._decorate(row,"test",SCOPE[2],links)
        self.assertTrue(item["shared"])
        self.assertEqual(item["child_asins"],[A,B])
        self.assertEqual(item["product_count"],2)
        self.assertEqual(item["linked_dates"],[str(FIRST),str(LAST)])


class CampaignFilters(unittest.TestCase):
    def test_summary_skips_only_counts_not_membership_order_coverage_or_search(self):
        ctx = dict(store_id=fixtures.SHOP, sid=1, scope_id="test", published=ad.STAMP,
                   stage="preview", first=ad.A, last=ad.B, release_id=12)
        counts = [*ad.COUNTS, (ad.P,"SP",51,"",ad.C,"11",10,True)]
        sources = {**ad.SOURCES, (ad.P,51,""):ad.source(51)}
        mocks = dict(current=ctx, snapshots=sources, _negative_refs={},
                     _profiles=[ad.P], _entities=ad.SETTINGS, _parents={},
                     _report_rows=(ad.SALES,ad.EVENTS,[ad.receipt(ad.A),ad.receipt(ad.B)]),
                     _combined_counts=counts)
        calls = {name:self.enterContext(patch.object(campaigns,name,return_value=value))
                 for name,value in mocks.items()}
        def query(level="campaigns", **kwargs):
            opts = campaigns.Options(**{**dict(child_asin=ad.CHILD, page_size=1), **kwargs})
            return campaigns.directory(None,level,opts)
        for args in ({},dict(page=2),dict(state="PAUSED"),dict(group_name="精准",spend_min=0)):
            full = query(**args)
            n = calls["_combined_counts"].call_count
            quick = query(summary_only=True,**args)
            self.assertEqual(calls["_combined_counts"].call_count,n)
            self.assertTrue(quick["meta"]["summary_only"])
            full["meta"]["summary_only"] = True
            for item in full["items"]:
                item.update(ad_group_count=None,settings_counts=None)
            self.assertEqual(full,quick)
        for args in (dict(search="keyword"),dict(level="groups"),dict(child_asin=None)):
            n = calls["_combined_counts"].call_count
            data = query(summary_only=True,**args)
            self.assertFalse(data["meta"]["summary_only"])
            self.assertEqual(calls["_combined_counts"].call_count,n+1)
            if args.get("search"):
                self.assertEqual(data["total"],1)
                self.assertEqual(data["items"][0]["settings_counts"],{"51":10})

    def test_campaign_filters_include_all_matched_values_before_page(self):
        data = ad.directory(entities=ad.SETTINGS, ad_type="ALL", page_size=1,
                state="PAUSED", budget_type="DAILY", campaign_name="卫浴", group_name="精准",
                portfolio_name="组合", budget_min=Decimal("12.10"), budget_max=Decimal("12.10"),
                spend_state="POSITIVE", orders_min=2, orders_max=2, coverage_status="COMPLETE")
        item, = data["items"]
        self.assertEqual(data["total"],1)
        self.assertEqual(item["ad_type"],"SP")
        self.assertEqual(item["metrics"]["spend"],Decimal("4.73"))
        self.assertEqual(item["metrics"]["orders"],2)
        self.assertEqual(ad.directory(child_asin=ad.CHILD, group_name="广泛")["total"],0)
        self.assertEqual(ad.directory(child_asin=ad.CHILD, group_name="精准")["total"],1)
        self.assertEqual(ad.directory("groups",state="PAUSED")["total"],0)

    def test_partial_only_on_opt_in_never_marked_complete_or_missing_as_zero(self):
        args = dict(reports=[ad.receipt(ad.A)], sales=ad.SALES[:1], coverage_status="PARTIAL")
        self.assertEqual(ad.directory(**args,spend_min=0)["total"],0)
        data = ad.directory(**args,spend_min=0,metric_scope="observed")
        row, = data["items"]
        self.assertIsNone(row["metrics"])
        self.assertEqual(row["observed_metrics"]["spend"], Decimal("1.21"))
        self.assertEqual(row["coverage_status"],"PARTIAL")
        self.assertEqual(ad.directory(reports=[],spend_state="ZERO")["total"],0)
        self.assertEqual(ad.directory(sales=[],orders_max=0)["total"],0)
        self.assertEqual(ad.directory(sales=[],coverage_status="NO_MATCH")["total"],1)

    def test_limits_use_decimal_thresholds_and_protect_zero_sales(self):
        bounds = campaigns._parse_bounds(acos_min="33.333333333333333333",orders_max="0")
        opts = campaigns.Options(**bounds)
        self.assertTrue(campaigns._performance_matches(opts,dict(spend=Decimal("1"),ad_sales=3,orders=0)))
        self.assertFalse(campaigns._performance_matches(opts,dict(spend=Decimal("1"),ad_sales=0,orders=0)))
        self.assertFalse(campaigns._performance_matches(opts,dict(spend=Decimal("1"),ad_sales=3,orders=None)))
        for options in (dict(spend_min="NaN"),dict(orders_max="1.1"),dict(budget_min="2",budget_max="1")):
            with self.assertRaises(m.HTTPException):
                campaigns._parse_bounds(**options)

    def test_prefilter_includes_report_only_campaign_and_all_linked_groups(self):
        opts = campaigns.Options(child_asin=ad.CHILD)
        rows = [*ad.SALES,(ad.P,"101","81",ad.CHILD,"sku",ad.PARENT,[ad.B],1,50,1,2,0,0,0)]
        selected = campaigns._linked_campaigns(opts,ad.A,ad.B,ad.SOURCES,ad.SETTINGS,rows,{})
        # The SB creative was observed on 12/08, outside the selected 12/06–07.
        self.assertEqual(selected,{(ad.P,"SP",ad.C),(ad.P,"SP","101")})
        db = MagicMock()
        campaigns._target_counts(db,ad.SOURCES,opts,selected)
        sql, params = db.execute.call_args.args
        self.assertIn("raw_payload->>'campaign_id'=ANY",sql)
        self.assertIn(sorted([ad.C,"101"]),params)
        self.assertIsNone(campaigns._linked_campaigns(campaigns.Options(),ad.A,ad.B,{},[],[],{}))
        self.assertEqual(campaigns._combined_counts(db,{},ad.SOURCES,opts,{},set()),[])


if __name__=="__main__":
    unittest.main()
