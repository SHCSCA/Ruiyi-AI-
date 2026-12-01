"""Search-term workflow and protected export tests through the actual API."""
import csv
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app
from search_terms_routes import API

DAY = "2026-11-29"
SCOPE = {"store_id": "DEMO", "start_date": DAY, "end_date": DAY}


class SearchTermsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.storage = Path(self.temp.name) / "private-search.sqlite3"
        env = patch.dict(os.environ, {"RUIYI_SEARCH_TERM_DB": str(self.storage)})
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.sample = self.client.get("/sample-search-terms.csv").content

    def ingest(self, body, store_id, source):
        return self.client.post(API + "/import", params={"store_id": store_id, "source": source},
                                content=body, headers={"content-type": "text/csv"})

    def search(self, **filters):
        response = self.client.get(API, params={**SCOPE, **filters})
        self.assertEqual(response.status_code, 200, response.text)
        return {row["keyword"]: row for row in response.json()["items"]}

    def test_sample_filters_priorities_marks_and_protected_export(self):
        page = self.client.get("/search-terms")
        self.assertEqual(page.status_code, 200)
        self.assertIn("西柚查词", page.text)
        for _ in range(2):
            result = self.ingest(self.sample, "DEMO", "sample")
            self.assertEqual(result.json()["rows"], 7)
        rows = self.search()
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows["shower head"]["rule_category"], "PROTECTED")
        self.assertEqual(rows["outdoor shower hose"]["reason"], "negative_root")
        self.assertTrue(rows["brass kitchen tap bulk"]["b2b_bulk_flag"])
        self.assertEqual(rows["matte black waterfall tub faucet"]["rule_category"], "SCALE")
        self.assertEqual(rows["bathtub filler spout"]["rule_category"], "NORMAL")
        self.assertIsNone(rows["bathtub filler spout"]["ad_orders"])
        self.assertTrue(rows["tub channel mounting parts"]["aba_review_pending"])
        self.assertEqual(set(self.search(category="shower", match_type="EXACT", rule_cat="PROTECTED")), {"shower head"})
        self.assertEqual(len(self.search(page_size=2, page=2)), 2)
        items = [{field: row[field] for field in ("term_id", "keyword", "target_asin")}
                 for row in rows.values()]
        enrich = self.client.post(API + "/enrich-xiyou", json={**SCOPE, "items": items}).json()
        self.assertEqual((enrich["protected_count"], enrich["live_calls"]), (1, 0))
        marks = self.client.post(API + "/mark-status", json={"store_id": "DEMO", "ops_status": "TO_NEGATE",
                                                            "term_ids": [i["term_id"] for i in items]})
        self.assertEqual(marks.json()["updated"], 7)
        self.assertEqual(self.search()["shower head"]["ops_status"], "TO_NEGATE")
        csv_response = self.client.get(API + "/export", params={**SCOPE, "view": "negative"})
        export = list(csv.DictReader(io.StringIO(csv_response.content.decode("utf-8-sig"))))
        self.assertEqual({row["keyword"] for row in export}, {"outdoor shower hose", "bathroom filler extension"})

    def test_unconfirmed_real_keyword_stays_out_of_export_and_enrich_is_scoped(self):
        body = self.sample.replace(b"DEMO,", b"STORE01,")
        self.assertEqual(self.ingest(body, "STORE01", "upload").status_code, 200)
        self.assertEqual(self.ingest(body, "STORE02", "upload").status_code, 422)
        scope = {**SCOPE, "store_id": "STORE01"}
        row = self.search(**scope)["shower head"]
        self.assertTrue(row["aba_review_pending"])
        wanted = {field: row[field] for field in ("term_id", "keyword", "target_asin")}
        with patch("search_terms_routes.enrich_words") as lookup:
            invalid = self.client.post(API + "/enrich-xiyou", json={**scope, "items": [{**wanted, "keyword": "other"}]})
            self.assertEqual(invalid.status_code, 422)
            lookup.assert_not_called()
            lookup.return_value = ({"shower head": {"status": "OK", "source": "live", "cache_hit": False,
                                    "data": {"aba_rank": 50000, "weekly_search_volume": 12000}}}, 1)
            result = self.client.post(API + "/enrich-xiyou", json={**scope, "items": [wanted, wanted]})
            self.assertEqual((result.json()["protected_count"], result.json()["live_calls"]), (1, 1))
        self.assertEqual(self.client.post(API + "/mark-status", json={"store_id": "STORE02", "ops_status": "REVIEWED",
                        "term_ids": [row["term_id"]]}).status_code, 422)
        blocked = self.client.post(API + "/mark-status", headers={"sec-fetch-site": "cross-site"},
                     json={"store_id": "STORE01", "term_ids": [row["term_id"]], "ops_status": "REVIEWED"})
        self.assertEqual(blocked.status_code, 403)

    def test_combines_days_without_treating_unknown_orders_as_zero(self):
        data = self.sample.decode()
        lines = data.splitlines()
        only = lines[1].replace("DEMO,", "STORE01,", 1)
        later = only.replace("2026-11-29", "2026-11-30").replace(",35,0,0,", ",35,,4,")
        body = "\n".join((lines[0], only, later, "")).encode()
        self.assertEqual(self.ingest(body, "STORE01", "upload").status_code, 200)
        result = self.search(store_id="STORE01", end_date="2026-11-30")["shower head"]
        self.assertEqual((result["clicks"], result["ad_orders"], result["ad_units"], result["reason"]),
                         (70, None, 4, "unknown_orders"))
