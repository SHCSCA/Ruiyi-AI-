"""Verify that daily actions link to the exact scoped evidence and queue."""
import unittest
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import test_business_rules as fixture
from search_terms import replace_lingxing_days

ACTION = "/api/v1/overview/action-center"


class OverviewActionsTest(unittest.TestCase):
    def setUp(self):
        self.case = fixture.BusinessRulesTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.client = self.case.client
        self.store = self.case.store
        self.window = {"store_id": self.store, "start_date": self.case.matrix.sales_start_date.isoformat(),
                       "end_date": self.case.matrix.sales_end_date.isoformat()}
        self.terms_db = Path(self.case.env["RUIYI_SEARCH_TERM_DB"])

    def test_coverage_and_stock_and_acos_actions_across_published_scope(self):
        self.assertIn("经营风险与优先待办", self.client.get("/overview").text)
        initial = self.client.get(ACTION)
        self.assertEqual(initial.headers["cache-control"], "no-store")
        self.assertEqual(initial.json()["coverage"]["search_terms"],
                         {"status": "awaiting_data", "observed_days": 0, "verified_days": 0, "window_days": 30})
        self.assertFalse(self.terms_db.exists())
        for override, status in (({"store_id":"DEMO"}, "store_unavailable"),
                                 ({"start_date":"2026-11-01"}, "range_unavailable")):
            self.assertEqual(self.client.get(ACTION, params={**self.window, **override}).json()["status"], status)
        self.assertEqual(self.client.get(ACTION, params={"start_date": "2026-11-01"}).status_code, 422)
        self.assertEqual(self.client.get(ACTION, params={"category":"wrong"}).status_code, 422)

        rules = self.client.get(fixture.RULES).json()["rules"]
        rules["inventory_dos_alerts"].update(crit_days=10, warn_days=20)
        self.assertEqual(self.client.put(fixture.RULES, params={"store_id":self.store}, json=rules).status_code, 200)
        child = fixture.evidence.CHILD
        changed = self.client.patch(f"/api/v1/asins/{child}/profile", params={"store_id":self.store},
                                    json={"target_acos":"25.00"})
        self.assertEqual(changed.status_code, 200)
        data = self.client.get(ACTION, params=self.window).json()
        self.assertEqual([row["type"] for row in data["items"]], ["LOW_STOCK_CRIT", "LOW_STOCK_WARN", "OVER_ACOS"])
        critical, warning, acos = data["items"]
        self.assertEqual((critical["child_asin"], critical["evidence"]["dos_days"], critical["evidence"]["threshold_days"]),
                         ("B0CHILD004", 2, 10))
        self.assertEqual((warning["evidence"]["snapshot_date"], warning["evidence"]["dos_days"]), ("2026-11-30",15))
        self.assertEqual((acos["evidence"]["acos_pct"], acos["evidence"]["target_acos"], acos["evidence"]["spend"]),
                         ("40.00", "25.00", "10.0000"))
        self.assertEqual(acos["evidence"]["target_source"], "override")
        href = urlsplit(acos["target_url"])
        self.assertEqual(href.path, "/asin-matrix")
        self.assertEqual(parse_qs(href.query), {key:[value] for key,value in {**self.window,"search":child,"detail":child}.items()})
        self.assertIn(child, acos["diagnosis_prompt"])
        self.assertIn("归因回补", acos["diagnosis_prompt"])
        scoped = self.client.get(ACTION, params={**self.window,"category":"shower"}).json()
        self.assertEqual([row["type"] for row in scoped["items"]], ["LOW_STOCK_WARN","OVER_ACOS"])

    def test_search_task_counts_match_review_queue_and_verified_empty_days(self):
        url = fixture.TERMS
        sample = fixture.SAMPLE.read_bytes().replace(b"DEMO,", self.store.encode() + b",")
        imported = self.client.post(url + "/import", params={"store_id":self.store}, content=sample,
                                    headers={"content-type":"text/csv"})
        self.assertEqual(imported.status_code, 200)
        empty_day = (self.case.matrix.sales_end_date - timedelta(days=1)).isoformat()
        for _ in range(2):
            replace_lingxing_days(self.terms_db, self.store.upper(), fixture.evidence.SID, {empty_day: {}})
        cached = {"shower head": {"aba_rank":24800, "weekly_search_volume":11200}}
        with (patch("overview_routes.fresh_evidence", return_value=cached),
              patch("search_terms_routes.fresh_evidence", return_value=cached),
              patch("search_terms_routes.enrich_words") as upstream):
            result = self.client.get(ACTION, params={**self.window,"category":"shower"}).json()
            self.assertEqual(result["coverage"]["search_terms"],
                             {"status":"partial","observed_days":2,"verified_days":1,"window_days":30})
            queue, = [row for row in result["items"] if row["type"] == "PENDING_SEARCH_TERMS"]
            self.assertEqual(queue["evidence"]["pending_count"], 2)
            self.assertEqual(queue["evidence"]["rule_counts"], {"WASTE":1,"PROTECTED":1,"ACCIDENTAL":0,"SCALE":0})
            self.assertIn("只读", queue["diagnosis_prompt"])
            query = urlsplit(queue["target_url"]).query
            terms = self.client.get(url + "?" + query).json()["items"]
            self.assertEqual({row["keyword"] for row in terms}, {"outdoor shower hose","shower head"})
            marked = {"store_id":self.store,"term_ids":[row["term_id"] for row in terms],"ops_status":"REVIEWED"}
            self.assertEqual(self.client.post(url + "/mark-status", json=marked).status_code, 200)
            verified = self.client.get(ACTION, params={**self.window,"category":"shower"}).json()
            self.assertNotIn("PENDING_SEARCH_TERMS", [row["type"] for row in verified["items"]])
            self.assertEqual(self.client.get(url + "?" + query).json()["total"], 0)
            upstream.assert_not_called()
