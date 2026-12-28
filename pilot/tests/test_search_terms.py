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
from w7_legacy_http import app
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
        self.assertIn("西柚批量查词", page.text)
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

    def test_negative_preview_download_recomputes_marks_and_aba_evidence(self):
        self.assertEqual(self.ingest(self.sample, "DEMO", "sample").status_code, 200)
        ids = [row["term_id"] for row in self.search().values()]
        self.client.post(API + "/mark-status", json={"store_id": "DEMO", "ops_status": "TO_NEGATE", "term_ids": ids})
        result = self.client.get(API + "/negative-preview", params=SCOPE)
        self.assertEqual(result.headers["cache-control"], "no-store")
        preview = result.json()
        self.assertTrue(preview["demo"])
        self.assertEqual((preview["ready_count"], preview["withheld_count"]), (2, 5))
        self.assertEqual(preview["withheld_by_reason"], {"rule_changed": 3, "aba_protected": 1, "aba_pending": 1})
        params = {**SCOPE, "view": "negative-handoff", "revision": preview["revision"]}
        download = self.client.get(API + "/export", params=params)
        self.assertEqual(download.headers["cache-control"], "no-store")
        self.assertIn("negative-keywords-demo-", download.headers["content-disposition"])
        self.assertTrue(download.content.startswith(bytes((239, 187, 191))))
        exported = list(csv.DictReader(io.StringIO(download.content.decode("utf-8-sig"))))
        self.assertEqual({row["Keyword text"] for row in exported}, {"outdoor shower hose", "bathroom filler extension"})
        self.assertEqual({row["Match type"] for row in exported}, {"Negative exact"})
        filler = next(row for row in exported if row["Keyword text"] == "bathroom filler extension")
        self.assertEqual((filler["Campaign ID"], filler["Ad Group ID"], filler["aba_rank"]), ("SAMPLE-2", "G2", "88000"))
        with patch("search_terms_routes.fresh_evidence", return_value={}):
            self.assertEqual(self.client.get(API + "/export", params=params).status_code, 409)
            newer = self.client.get(API + "/negative-preview", params=SCOPE).json()
            self.assertEqual(newer["ready_count"], 1)
        self.assertEqual(self.client.get(API + "/export", params={**params, "category": "faucet"}).status_code, 409)
        self.client.post(API + "/mark-status", json={"store_id": "DEMO", "ops_status": "UNMARKED", "term_ids": ids})
        self.assertEqual(self.client.get(API + "/export", params=params).status_code, 409)
        empty = self.client.get(API + "/negative-preview", params=SCOPE).json()
        self.assertEqual((empty["ready_count"], empty["withheld_count"]), (0, 0))
        self.assertEqual(self.client.get(API + "/export", params={**params, "revision": empty["revision"]}).status_code, 409)

    def test_negative_handoff_uses_ad_group_scope_across_source_matches_and_preserves_ids(self):
        campaign, group = "90071992547409931234", "90071992547409939876"
        scope = {**SCOPE, "store_id": "STORE01"}
        source = [
            (campaign, group, "B0DEMO0001", "shower", "EXACT", "Outdoor   hose", 0),
            (campaign, group, "B0DEMO0002", "faucet", "BROAD", "outdoor hose", 0),
            (campaign, group, "B0DEMO0001", "shower", "EXACT", "shower filler", 0),
            (campaign, group, "B0DEMO0002", "faucet", "BROAD", "shower filler", 2),
            (campaign, group, "B0DEMO0001", "shower", "EXACT", "B012345678", 0),
            (campaign, group, "", "shower", "EXACT", "plastic hose", 0),
            (campaign, group, "B0DEMO0001", "shower", "EXACT", "plastic/a", 0),
            ("manual-campaign", group, "B0DEMO0001", "shower", "EXACT", "cheap hose", 0),
        ]
        doc = io.StringIO(newline="")
        writer = csv.writer(doc)
        writer.writerow(self.sample.decode().splitlines()[0].split(","))
        for camp, ad_group, asin, category, match, phrase, orders in source:
            writer.writerow(("STORE01", DAY, camp, ad_group, asin, category, match, phrase, 35, orders, orders, "10.00", "0"))
        self.assertEqual(self.ingest(doc.getvalue().encode(), "STORE01", "upload").status_code, 200)
        all_rows = self.client.get(API, params=scope).json()["items"]
        self.client.post(API + "/mark-status", json={"store_id": "STORE01", "ops_status": "TO_NEGATE",
                                                   "term_ids": [row["term_id"] for row in all_rows]})
        knowledge = {"shower filler": {"aba_rank": 88000}, "B012345678": {"aba_rank": 88000}}
        with patch("search_terms_routes.fresh_evidence", return_value=knowledge):
            current = self.client.get(API + "/negative-preview", params=scope).json()
            self.assertEqual((current["ready_count"], current["source_term_count"]), (1, 2))
            self.assertEqual(set(current["items"][0]["target_asins"]), {"B0DEMO0001", "B0DEMO0002"})
            self.assertEqual(current["items"][0]["keyword"].lower(), "outdoor hose")
            narrowed = {**scope, "category": "shower", "match_type": "EXACT"}
            result = self.client.get(API + "/negative-preview", params=narrowed).json()
            self.assertEqual(result["ready_count"], 1)
            self.assertEqual(result["withheld_by_reason"], {"conflicting_group_evidence": 1, "product_target": 1,
                                                            "unconfirmed_child": 1, "keyword_format": 1,
                                                            "unconfirmed_ad_group": 1})
            exported = self.client.get(API + "/export", params={**narrowed, "view": "negative-handoff",
                                                                 "revision": result["revision"]})
        exported, = csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig")))
        self.assertEqual((exported["Campaign ID"], exported["Ad Group ID"]), (campaign, group))
        self.assertEqual((exported["store_id"], exported["start_date"], exported["end_date"]), ("STORE01", DAY, DAY))
