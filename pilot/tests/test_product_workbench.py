"""Product scope, review isolation, and shared campaign budgets at their original grain."""
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Record
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asin_profiles import CategoryChange, parent_categories, save_categories
from campaign_evidence import Campaign, CampaignSnapshot
from pilot_auth import permitted
from product_campaigns import product_tree
from search_terms import FIELDS, change_marks, import_terms
from term_attribution import attributed_rows, in_view


P1, P2 = "B0000000P1", "B0000000P2"
A, B, C, OUT = ("B00000000" + c for c in "ABCX")


def matrix():
    return Record(parents=[
        Record(parent_asin=P1, category="faucet", children=[Record(child_asin=A), Record(child_asin=B)]),
        Record(parent_asin=P2, category="shower", children=[Record(child_asin=C)])])


class ProductWorkbenchTest(unittest.TestCase):
    def test_live_directory_can_load_actions_and_call_its_own_api(self):
        from unittest.mock import patch
        import product_workbench_routes as routes
        from v5_workspace import render_ads_review

        with patch.object(routes, "scoped_matrix", return_value=("scope_empty", None)):
            html = routes.directory().body.decode()
        self.assertIn("script-src 'self' 'unsafe-inline'; connect-src 'self';", html)
        self.assertIn('<script src="/product-operations.js">', html)
        self.assertNotIn("connect-src 'self'", render_ads_review())

    def test_directory_does_not_load_details_and_a_product_only_returns_its_own_rows(self):
        import product_workbench_routes as routes
        from unittest.mock import patch
        catalog = {"families":[{"id":P1}],"products":[{"id":A,"family":P1},{"id":B,"family":P1}],"images":[]}
        window = {"start":"2026-01-01","end":"2026-01-01","complete":True}
        mat = matrix()
        mat.store_id, mat.lingxing_sid, mat.category_return_rates = "GOTONOVO-US", 6508, {}
        for parent in mat.parents:
            for child in parent.children:
                child.rank_keywords = []
        def row(key, owners):
            return {"id":key,"word":key,"owners":owners,"outside":False,"cost":1,"sales":0,"orders":0,"units":0,"clicks":2}
        rows = [row("a",[A]), row("shared",[A,B]), row("b",[B])]
        ads = [{"groups":[{"parts":{},"related":[child]}]} for child in (A, B)]
        version = (Path("test-index"), 1, 2, 3)
        with (patch.object(routes, "catalog_window", return_value=(version,window,date(2026,1,1))),
              patch.object(routes.annual,"metadata",return_value={"catalog":catalog}),
              patch.object(routes.annual,"source",return_value=version),
              patch.object(routes,"scoped_matrix",return_value=("ready",mat)) as matrix_read,
              patch.object(routes.annual,"catalog_period",return_value=(rows,ads)) as query,
              patch.object(routes,"fresh_evidence",return_value={}), patch.object(routes,"review_keys",return_value=["a","b"]),
              patch.object(routes,"rank_records",return_value={})):
            shell = routes.directory().body.decode()
            self.assertIn('"deferred": true', shell)
            query.assert_not_called()
            matrix_read.assert_not_called()
            answer = routes.product_activity(A, date(2026,1,1), date(2026,1,1))
            self.assertEqual([r["id"] for r in answer["terms"]], ["a","shared"])
            self.assertEqual(answer["campaigns"], ads[:1])
            self.assertEqual(answer["marks"], ["a"])
            self.assertEqual(set(answer["core"]), {A})

    def test_category_batch_reset_and_write_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "profiles.sqlite3"
            self.assertEqual(parent_categories(db, "PILOT"), {})
            save_categories(db, "PILOT", CategoryChange(parent_asins=[P1,P2], category="shower"))
            self.assertEqual(parent_categories(db, "PILOT"), {P1:"shower",P2:"shower"})
            self.assertEqual(parent_categories(db, "OTHER"), {})
            save_categories(db, "PILOT", CategoryChange(parent_asins=[P1], category=None))
            self.assertEqual(parent_categories(db, "PILOT"), {P2:"shower"})
        for role, allowed in (("admin",True), ("operator",True), ("viewer",False)):
            for method, path in (("PATCH","/ads/parent-categories"), ("PATCH",f"/asins/{A}/profile"),
                                 ("POST", f"/asins/{A}/refresh-ranks"), ("POST","/ads/search-terms/mark-status")):
                self.assertEqual(permitted(method,"/api/v1" + path,role), allowed)

    def test_ownership_is_daily_and_each_dollar_and_review_stays_in_one_bucket(self):
        memberships = [[A], [A,B], [A,C], [A,OUT], [OUT], [A]]
        days = [f"2026-11-{i:02d}" for i in range(1,7)]
        proof = {day:{"SP:12:34":[None if i == 5 else "7", members]}
                 for i,(day,members) in enumerate(zip(days,memberships))}
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "terms.sqlite3"
            payload = "\n".join([",".join(FIELDS)] + [
                ",".join({"store_id":"PILOT","report_date":day,"campaign_id":"12","ad_group_id":"34",
                          "target_asin":"","category":"","match_type":"EXACT","keyword":"fixture",
                          "clicks":"9","ad_orders":"1","ad_units":"2","spend":"10","ad_sales":"20"}[f] for f in FIELDS)
                for day in days]).encode()
            import_terms(db,payload,"PILOT")
            def read():
                return attributed_rows(db,"PILOT",days[0],days[-1],matrix(),proof)
            items = read()
            self.assertEqual(sum(r["spend"] for r in items), 60 * 10000)
            self.assertEqual(sum(r["ad_orders"] for r in items), 6)
            self.assertEqual(sum(in_view(r,"all",P1,None) for r in items), 2)
            self.assertEqual(sum(in_view(r,"shared",None,None) for r in items), 3)
            self.assertEqual(sum(in_view(r,"outside",None,None) for r in items), 1)
            only, = (r for r in items if in_view(r,"all",None,A))
            change_marks(db,"PILOT",[only["term_id"]],"REVIEWED",allowed={r["term_id"] for r in items})
            self.assertEqual([r["target_asin"] for r in read() if r["ops_status"]=="REVIEWED"], [A])

    def test_campaign_shared_budget_and_product_filters(self):
        day = date(2026,11,1)
        when = "2026-11-01T12:00:00-08:00"
        snap = CampaignSnapshot(observed_from=when,observed_to=when,name="Fixture",state="ENABLED",
                                budget_type="daily",budget="20",daily_budget="20",portfolio_id="77",targeting_type="MANUAL")
        report = Record(campaigns=[Campaign(ad_type="SP",profile_id=7,campaign_id=12,snapshot=snap,
                                            days={},budget_days={},brand_spend_days={})])
        facts = [(day,"SP","12","34",c,P1,Decimal(cost),Decimal(sales),1,1)
                 for c,cost,sales in [(A,"3","10"),(B,"7","40")]]
        proof = {str(day):{"SP:12:34":["7",[A,B,OUT]]}}
        params = dict(parent_asin=None,child_asin=None,category="ALL",product="",ad_type="ALL",status="ALL",
                      search="",portfolio="",targeting="",end=day)
        def tree(**filters):
            return product_tree(facts,proof,matrix(),report,{A:["SKU-A"]},**{**params,**filters})["items"]
        parent, = tree()
        self.assertEqual((parent["spend"],parent["acos_pct"],parent["roas"]),("10.0000","20.00","5.00"))
        self.assertNotIn("yesterday_budget",parent)
        parent, = tree(product="sku-a", search="FIX", portfolio="77",targeting="MANUAL",status="ENABLED")
        child, = parent["children"]
        self.assertEqual(child["child_asin"],A)
        campaign, = child["campaigns"]
        self.assertEqual((campaign["product_count"],campaign["settings"]["daily_budget"]),(3,"20"))
        self.assertEqual(tree(category="shower"),[])
        self.assertEqual(tree(ad_type="SB"),[])
        self.assertEqual(tree(status="PAUSED"),[])
