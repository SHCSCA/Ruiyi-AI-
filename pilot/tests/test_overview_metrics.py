"""Verify provenance, period alignment, null coverage and weighted overview metrics."""
import csv
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import test_assemble_reconciliation as assembly_fixture
import test_business_rules as matrix_fixture
from assemble_reconciliation import PACIFIC
from overview_evidence import DATA_ENV, DailyFact, OverviewEvidence, build
from reconcile_30d import AD_CLICKS, ScopeError

CARDS = "/api/v1/overview/summary-cards"
TREND = "/api/v1/overview/trend"
CATEGORIES = "/api/v1/overview/category-contribution"
CHILD = assembly_fixture.CHILD


class OverviewEvidenceTest(unittest.TestCase):
    def test_reports_are_built_from_fingerprinted_probes_and_reconciled_native_profit(self):
        case = assembly_fixture.AssemblyTest()
        case.setUp()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            stock = root / "stock.json"
            listing = root / "listing.json"
            brands = root / "brands.csv"
            scope_file = root / "scope.json"
            ads_csv = root / "ads.csv"
            receipt = root / "receipt.json"
            scope_file.write_text(json.dumps(case.spec), encoding="utf-8")
            stock.write_text(json.dumps(case.payload(case.first, case.stock)), encoding="utf-8")
            listing.write_text(json.dumps(case.payload(case.first, case.listings)), encoding="utf-8")
            for row in case.brand_csv:
                row[AD_CLICKS] = "8" if row["child_asin"] == CHILD else "0"
            with brands.open("w", newline="", encoding="utf-8-sig") as stream:
                out = csv.DictWriter(stream, fieldnames=sorted(assembly_fixture.assembly.BRAND_FIELDS | {AD_CLICKS}))
                out.writeheader()
                out.writerows(case.brand_csv)
            for day, sources in case.inputs.items():
                for row in sources["sb_campaigns"]["records"]:
                    row["clicks"] = 8
                for row in sources["sp_products"]["records"]:
                    row["clicks"] = 11
                for row in sources["sd_products"]["records"]:
                    row["clicks"] = 3
                sources["product_performance"] = assembly_fixture.source([
                    {"child_asin": CHILD, "total_orders": 3, "total_units": 8, "ad_orders": 1}],
                    collected_to="2026-11-30T14:15:00-08:00")
                (root / f"lingxing-sources-{day}.json").write_text(json.dumps(case.payload(day, sources)), encoding="utf-8")
            with redirect_stdout(io.StringIO()) as summary:
                code = assembly_fixture.assembly.main(["--scope",str(scope_file),"--captures",str(root),
                      "--stock-capture",str(stock),"--listing-capture",str(listing),"--brand-allocation",str(brands),
                      "--output",str(ads_csv),"--include-receipt"])
            self.assertEqual(code,0)
            receipt.write_text(summary.getvalue(),encoding="utf-8")
            profit = {"purpose":"lingxing_settlement_profit_audit", "date_basis":"settlement_date", "currency":"USD",
                      "store_id":case.scope.store, "sid":assembly_fixture.SID, "timezone":PACIFIC.key,
                      "inventory_date":str(case.scope.inventory_date), "order_status":"Disbursed",
                      "windows":[{"start_date":str(case.first),"end_date":str(case.scope.end),"report_rows":1}],
                      "children":{child:{"parent_asin":parent,"profit_ready":child == CHILD,
                                        "grossProfit":"-1.2500" if child == CHILD else None,
                                        "settlement_components":{"gross_profit_income":"42.5000"} if child == CHILD else None}
                                  for child,parent in case.scope.parent_by_child.items()},
                      "source_rows":[{"settlement_date":str(case.scope.end),"child_asin":CHILD,"msku":"fixture-MSKU",
                                      "grossProfit":"-1.2500","grossProfitIncome":"42.5000","deferred_status":None}]}
            data = build(case.spec, [(ads_csv,receipt)], root, profit)
            self.assertEqual(data.last_sync.isoformat(), "2026-11-30T14:15:00-08:00")
            self.assertEqual(data.facts[case.first][CHILD], DailyFact(total_sales="10.0201",spend="3.2510",ad_sales="18.0110",
                                                                     total_orders=3,total_units=8,gross_profit="0.0000",
                                                                     gross_profit_income="0.0000",natural_orders=2,ad_orders=5,
                                                                     ad_units=11,ad_clicks=22))
            self.assertEqual(data.facts[case.scope.end][CHILD].gross_profit, "-1.2500")
            self.assertEqual(data.facts[case.scope.end][CHILD].gross_profit_income, "42.5000")
            self.assertIsNone(data.facts[case.first]["B0CHILD002"].total_orders)
            self.assertIsNone(data.facts[case.first]["B0CHILD002"].gross_profit)
            profit["children"][CHILD]["settlement_components"]["gross_profit_income"] = "44.0000"
            with self.assertRaisesRegex(ScopeError,"毛利润收入"):
                build(case.spec, profit=profit)
            with self.assertRaisesRegex(ScopeError,"区间重叠"):
                build(case.spec, [(ads_csv,receipt),(ads_csv,receipt)])
            with (root / f"lingxing-sources-{case.first}.json").open("a",encoding="utf-8") as stream:
                stream.write("\n")
            with self.assertRaisesRegex(ScopeError,"指纹不同"):
                build(case.spec, [(ads_csv,receipt)], root)


class OverviewMetricsTest(unittest.TestCase):
    def test_global_store_ranges_and_overview_use_same_pacific_calendar(self):
        self.path.write_text(self.evidence.model_dump_json(),encoding="utf-8")
        today = datetime(2026,12,1,12,tzinfo=PACIFIC)
        with patch("pilot_scope.datetime") as scope_clock, patch("overview_metrics.datetime") as overview_clock:
            scope_clock.now.return_value = overview_clock.now.return_value = today
            response = self.client.get("/api/v1/stores")
            self.assertEqual(response.headers["cache-control"], "no-store")
            data = response.json()["data"]
            self.assertFalse(data["multi_store_enabled"])
            self.assertEqual(data["timezone"], PACIFIC.key)
            self.assertEqual(data["stores"][0]["store_id"], self.case.store)
            self.assertEqual(data["periods"]["7d"], {"start_date":"2026-11-24", "end_date":"2026-11-30"})
            self.assertEqual(data["periods"]["30d"], {"start_date":"2026-11-01", "end_date":"2026-11-30"})
            self.assertEqual(data["periods"]["this_month"], {"start_date":"2026-12-01", "end_date":"2026-12-01"})
            self.assertEqual(data["periods"]["last_month"], {"start_date":"2026-11-01", "end_date":"2026-11-30"})
            summary = self.client.get(CARDS, params={"date_preset":"7d", "category":"shower"}).json()
            self.assertEqual({key:summary[key] for key in ("start_date","end_date")}, data["periods"]["7d"])
            self.assertEqual(summary["status"], "ready")
            self.assertNotEqual(summary["end_date"], str(self.last))
            for preset in ("today","this_month"):
                pending = self.client.get(CARDS, params={"date_preset":preset}).json()
                self.assertEqual(pending["status"], "awaiting_realtime")
                self.assertTrue(pending["realtime_pending"])
            year = self.client.get(CARDS, params={"date_preset":"this_year"}).json()
            self.assertEqual((year["start_date"],year["end_date"],year["requested_end_date"]),
                             ("2026-01-01","2026-11-30","2026-12-01"))
            self.assertTrue(year["realtime_pending"])
            invalid = self.client.get(CARDS, params={"date_preset":"custom","start_date":"2025-12-01","end_date":"2026-12-01"})
            self.assertEqual(invalid.status_code, 422)
            self.case.bundle.unlink()
            empty = self.client.get("/api/v1/stores").json()["data"]
            self.assertEqual((empty["status"],empty["stores"]), ("awaiting_data",[]))
            self.assertEqual(empty["periods"], data["periods"])

    def setUp(self):
        self.case = matrix_fixture.BusinessRulesTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.client = self.case.client
        self.first = self.case.matrix.sales_end_date - timedelta(days=2)
        self.last = self.case.matrix.sales_end_date
        self.params = {"date_preset":"custom", "start_date":str(self.first), "end_date":str(self.last), "category":"shower"}
        facts = {}
        for offset,pairs in enumerate((((100,10,20),(50,5,30)),((65,9,8),(35,1,2)),((0,0,0),(0,0,0)))):
            day = self.first + timedelta(days=offset)
            facts[day] = {child:DailyFact(total_sales=str(sale),spend=str(spend),ad_sales=str(ad),
                                          total_orders=None if offset==2 and child==CHILD else 2,
                                          total_units=3,gross_profit="2.0000")
                          for child,(sale,spend,ad) in zip((CHILD,"B0CHILD002"),pairs)}
            facts[day - timedelta(days=3)] = {child:DailyFact(total_sales="50",spend="5",ad_sales="20",
                                                           total_orders=1,total_units=2,gross_profit="1.0000")
                                               for child in (CHILD,"B0CHILD002")}
        matrix = self.case.matrix
        self.evidence = OverviewEvidence(purpose="lingxing_overview_daily",store_id=matrix.store_id,
                            sales_start_date=matrix.sales_start_date,sales_end_date=matrix.sales_end_date,
                            parent_by_child={child.child_asin:parent.parent_asin for parent in matrix.parents for child in parent.children},
                            last_sync="2026-11-30T22:15:00Z",settlement_status="Disbursed",facts=facts)
        self.path = self.case.bundle.with_name("overview.json")
        self.enterContext(patch.dict(os.environ,{DATA_ENV:str(self.path)}))
        clock = self.enterContext(patch("overview_metrics.datetime"))
        clock.now.return_value = datetime(2026,12,1,12,tzinfo=PACIFIC)

    def test_period_facts_keep_missing_volume_distinct_from_zero_and_weighted_ratios(self):
        self.assertEqual(self.client.get(CARDS,params=self.params).json()["status"],"awaiting_evidence")
        self.path.write_text(self.evidence.model_dump_json(),encoding="utf-8")
        patch_url = f"/api/v1/asins/{CHILD}/profile"
        self.assertEqual(self.client.patch(patch_url,params={"store_id":self.case.store},
                                          json={"return_reserve_rate":"10.00"}).status_code,200)
        response = self.client.get(CARDS,params=self.params)
        self.assertEqual(response.headers["cache-control"],"no-store")
        data = response.json()
        cards = {item["metric"]:item for item in data["cards"]}
        self.assertEqual(len(cards),9)
        self.assertEqual((data["start_date"],data["previous_start_date"],data["last_sync_pst"]),
                         ("2026-11-27","2026-11-24","2026-11-30T14:15:00-08:00"))
        self.assertEqual((cards["volume"]["value"], cards["volume"]["covered_days"]), (None,2))
        self.assertEqual((cards["volume"]["observed_value"], cards["volume"]["observed_days"], cards["volume"]["change_pct"]),
                         (8, 2, None))
        self.assertEqual((cards["sales"]["value"], cards["sales"]["previous"], cards["sales"]["change_pct"]),
                         ("250.0000","300.0000","-16.67"))
        self.assertEqual((cards["acos"]["value"],cards["acos"]["change_points"],cards["tacos"]["value"]),("41.67","16.67","10.00"))
        self.assertEqual((cards["roas"]["value"],cards["roas"]["previous"],cards["roas"]["change_pct"],
                          cards["roas"]["change_points"],cards["roas"]["covered_days"]),("2.40","4.00","-40.00",None,2))
        self.assertEqual((cards["roas"]["observed_value"], cards["roas"]["observed_days"]), ("2.40", 3))
        self.assertEqual((cards["reserve"]["value"],cards["profit"]["value"]),("22.0250","12.0000"))
        units = self.client.get(CARDS,params={**self.params,"metric_mode":"units"}).json()["cards"]
        self.assertEqual(units[0]["value"],18)
        self.assertEqual(self.client.get(CARDS,params={"date_preset":"today"}).json()["status"],"awaiting_realtime")

    def test_partial_ad_ratios_only_use_days_with_both_inputs(self):
        child = self.evidence.facts[self.last][CHILD]
        self.evidence.facts[self.last][CHILD] = child.model_copy(update={"spend": "300.0000", "ad_sales": None})
        self.path.write_text(self.evidence.model_dump_json(), encoding="utf-8")
        result = self.client.get(CARDS, params=self.params).json()["cards"]
        cards = {card["metric"]: card for card in result}
        for key, observed in (("acos", "41.67"), ("roas", "2.40")):
            self.assertEqual((cards[key]["value"], cards[key]["observed_value"], cards[key]["observed_days"], cards[key]["change_pct"]),
                             (None, observed, 2, None))
        self.assertEqual((cards["spend"]["value"], cards["spend"]["observed_days"]), ("325.0000", 3))

    def test_trend_preserves_gaps_aligns_previous_dates_and_checks_scope(self):
        self.path.write_text(self.evidence.model_dump_json(),encoding="utf-8")
        params = {**self.params,"metrics":"acos,sales","compare_mode":"time"}
        data = self.client.get(TREND,params=params).json()
        self.assertEqual(list(data["series"]),["acos"])
        self.assertEqual(data["series"]["acos"],{"current":["30.00","100.00",None],"previous":["25.00"]*3})
        roas = self.client.get(TREND,params={**params,"metrics":"roas"}).json()
        self.assertEqual(roas["series"]["roas"],{"current":["3.33","1.00",None],"previous":["4.00"]*3})
        self.assertEqual(data["previous_labels"],["2026-11-24","2026-11-25","2026-11-26"])
        self.assertEqual((data["has_provisional_tail"],data["provisional_start_index"]),(True,1))
        self.assertEqual(self.client.get(TREND,params={**params,"metrics":"invalid"}).status_code,422)
        self.assertEqual(self.client.get(TREND,params={**params,"compare_mode":"metric",
                         "metrics":"acos,sales,spend,volume,profit"}).status_code,422)
        self.assertEqual(self.client.get("/overview-metrics.js").status_code,200)
        mismatch=self.evidence.model_copy(update={"store_id":"WRONG"})
        self.path.write_text(mismatch.model_dump_json(),encoding="utf-8")
        self.assertEqual(self.client.get(CARDS,params=self.params).json()["status"],"evidence_scope_mismatch")

    def add_category_facts(self):
        for offset in range(3):
            day = self.first + timedelta(days=offset)
            rows = self.evidence.facts[day]
            rows[CHILD].gross_profit_income = "40"
            rows["B0CHILD002"].gross_profit_income = "20"
            rows["B0CHILD003"] = DailyFact(total_sales="50", spend="10", gross_profit="-5", gross_profit_income="50")
            rows["B0CHILD004"] = DailyFact(total_sales="50", spend="10", gross_profit="1")
            rows["B0CHILD005"] = DailyFact(total_sales="10", spend="1")
            rows["B0CHILD006"] = DailyFact(total_sales="10", spend="1")
        self.path.write_text(self.evidence.model_dump_json(),encoding="utf-8")

    def test_category_shares_include_unassigned_sales_and_native_margin_uses_native_income(self):
        self.add_category_facts()
        response = self.client.get(CATEGORIES,params=self.params)
        self.assertEqual(response.headers["cache-control"],"no-store")
        data = response.json()
        shower, faucet, tub = data["categories"]
        self.assertEqual([row["category"] for row in data["categories"]],["shower","faucet","tub"])
        self.assertEqual((data["total_sales"], data["unclassified"]["sales_share_pct"]),("610.0000","9.84"))
        self.assertEqual((shower["sales"],shower["sales_share_pct"],shower["spend"],shower["tacos"]),
                         ("250.0000","40.98","25.0000","10.00"))
        self.assertEqual((shower["reserve"],shower["settlement_gross_profit"],shower["settlement_margin_pct"]),
                         ("16.2500","12.0000","6.67"))
        self.assertEqual((faucet["sales_share_pct"],faucet["settlement_gross_profit"],faucet["settlement_margin_pct"]),
                         ("49.18","-12.0000",None))
        self.assertEqual((tub["child_count"],tub["sales"]),(0,None))
        filtered = self.client.get("/api/v1/ads/parent-matrix",params={"category":"shower"}).json()["parents"]
        self.assertEqual([row["parent_asin"] for row in filtered],[assembly_fixture.PARENT])

        self.evidence.facts[self.last]["B0CHILD006"].total_sales = None
        self.path.write_text(self.evidence.model_dump_json(),encoding="utf-8")
        missing = self.client.get(CATEGORIES,params=self.params).json()
        self.assertIsNone(missing["total_sales"])
        self.assertEqual(missing["categories"][0]["sales"],"250.0000")
        self.assertIsNone(missing["categories"][0]["sales_share_pct"])

        parent = next(family for family in self.case.matrix.parents if family.parent_asin == "B0PARENT03")
        parent.category = "浴缸龙头"
        self.case.bundle.write_text(self.case.matrix.model_dump_json(),encoding="utf-8")
        for offset in range(3):
            rows = self.evidence.facts[self.first+timedelta(days=offset)]
            for child in ("B0CHILD005","B0CHILD006"):
                rows[child].total_sales = "0"
        self.path.write_text(self.evidence.model_dump_json(),encoding="utf-8")
        covered = self.client.get(CATEGORIES,params=self.params).json()
        self.assertIsNone(covered["unclassified"])
        self.assertEqual((covered["categories"][2]["sales"],covered["categories"][2]["sales_share_pct"]),
                         ("0.0000","0.00"))
