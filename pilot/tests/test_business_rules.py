"""Verify that saved pilot rules drive matrix, search review and CSV export."""
import json
import os
import secrets
import sqlite3
from contextlib import closing
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import test_asin_matrix as evidence
from w7_legacy_http import app
from asin_matrix import Advertising, build
from asin_matrix_routes import ENV_FILE
from asin_profiles import PROFILE_DB_ENV
from business_rules import SCHEMA, SELECT
from lingxing_profit_audit import SETTLEMENT_COMPONENTS

RULES = "/api/v1/rules"
TERMS = "/api/v1/ads/search-terms"
SAMPLE = Path(__file__).resolve().parents[1] / "sample-search-terms.csv"


class BusinessRulesTest(unittest.TestCase):
    def setUp(self):
        fixture = evidence.MatrixEvidenceTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.spec["category_return_rates"] = {"shower": "6.50"}
        fixture.spec["lifecycle_stages"] = {evidence.CHILD: "NEW"}
        for child in (evidence.CHILD, "B0CHILD002"):
            fixture.profit["children"][child]["settlement_components"] = {
                **dict.fromkeys(SETTLEMENT_COMPONENTS), "gross_profit_income": "100.0000",
            }
        self.matrix = build(fixture.spec, fixture.inventory, fixture.profit)
        family = self.matrix.parents[0]
        for row, spend in zip(family.children, ("10.0000", "6.0000")):
            row.advertising = Advertising(total_sales="100.0000", spend=spend, ad_sales="25.0000", ad_orders=5,
                                          ad_units=5, acos_pct="40.00" if spend == "10.0000" else "24.00",
                                          tacos_pct="10.00" if spend == "10.0000" else "6.00", ad_order_value="5.00")
        self.bundle = fixture.output
        self.bundle.write_text(self.matrix.model_dump_json(), encoding="utf-8")
        self.settings = fixture.directory / "ops.sqlite3"
        self.store = self.matrix.store_id
        self.env = {ENV_FILE: str(self.bundle), PROFILE_DB_ENV: str(self.settings),
                    "RUIYI_SEARCH_TERM_DB": str(fixture.directory / "terms.sqlite3")}
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ, self.env, clear=True))

    def test_rules_and_store_selector_follow_manual_parent_categories(self):
        from asin_profiles import CategoryChange, save_categories
        def categories():
            rules = self.client.get(RULES).json()
            store = self.client.get("/api/v1/stores").json()["data"]["stores"][0]
            self.assertEqual(rules["active_categories"], store["categories"])
            self.assertFalse(rules["settlement_available"])
            return rules["active_categories"]
        from asin_matrix import active_categories
        self.assertEqual(categories(), active_categories(self.matrix))
        ids = [p.parent_asin for p in self.matrix.parents]
        save_categories(self.settings, self.store, CategoryChange(parent_asins=ids, category="faucet"))
        self.assertEqual(categories(), ["faucet"])
        save_categories(self.settings, self.store, CategoryChange(parent_asins=ids, category="tub"))
        self.assertEqual(categories(), ["tub"])

    def test_rules_are_atomic_validate_full_payload_and_reject_stale_saves(self):
        self.assertEqual(self.client.get("/rules").status_code, 200)
        initial = self.client.get(RULES)
        self.assertEqual(initial.headers["cache-control"], "no-store")
        self.assertEqual(initial.json()["revision"], 0)
        values = initial.json()["rules"]
        self.assertEqual(values["category_return_rates"], {"shower": "6.50", "faucet": None, "tub": None})
        self.assertFalse(self.settings.exists())
        params = {"store_id": self.store}
        self.assertEqual(self.client.put(RULES, params={"store_id":"DEMO"}, json=values).status_code, 409)
        self.assertEqual(self.client.put(RULES, params=params, json=values, headers={"origin":"https://elsewhere.example"}).status_code, 403)
        invalid = deepcopy(values)
        invalid["inventory_dos_alerts"]["crit_days"] = invalid["inventory_dos_alerts"]["warn_days"]
        self.assertEqual(self.client.put(RULES, params=params, json=invalid).status_code, 422)
        incomplete = deepcopy(values)
        del incomplete["search_term_rules"]["negative_roots"]
        self.assertEqual(self.client.put(RULES, params=params, json=incomplete).status_code, 422)
        self.assertFalse(self.settings.exists())
        values["search_term_rules"]["negative_roots"] = [" Outdoor ", "VINYL", "outdoor"]
        saved = self.client.put(RULES, params=params, json=values, headers={"if-match":'"0"'}).json()
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["rules"]["search_term_rules"]["negative_roots"], ["outdoor", "vinyl"])
        self.assertEqual(self.client.put(RULES, params=params, json=invalid).status_code, 422)
        values["profit_targets"]["min_margin"] = "-5.00"
        response = self.client.put(RULES, params=params, json=values, headers={"if-match":'"0"'})
        self.assertEqual((response.status_code, response.json()["status"]), (412, "version_conflict"))
        self.assertEqual(self.client.get(RULES).json(), saved)
        self.bundle.write_text(self.matrix.model_copy(update={"store_id": "OTHER"}).model_dump_json(), encoding="utf-8")
        self.assertEqual(self.client.get(RULES).json()["revision"], 0)
        self.assertEqual(self.client.get(RULES, params=params).json()["status"], "store_unavailable")

    def test_legacy_json_defaults_without_writing_and_preserves_new_preference_on_old_put(self):
        legacy = self.client.get(RULES).json()["rules"]
        del legacy["ai_model_config"]
        legacy["search_term_rules"]["click_waste"] = 48
        stored = json.dumps(legacy)
        timestamp = "2026-12-01T01:00:00+00:00"
        with closing(sqlite3.connect(self.settings)) as db, db:
            db.execute(SCHEMA)
            db.execute("INSERT INTO cfg_business_rules VALUES (?, 'US', ?, 7, ?)", (self.store, stored, timestamp))
        params = {"store_id": self.store}
        first = self.client.get(RULES, params=params).json()
        self.assertEqual((first["revision"], first["updated_at"]), (7, timestamp))
        self.assertEqual(first["rules"], {**legacy, "ai_model_config": {"provider": "deepseek"}})
        with closing(sqlite3.connect(self.settings)) as db:
            self.assertEqual(db.execute(SELECT, (self.store,)).fetchone(), (stored, 7, timestamp))

        migrated = self.client.put(RULES, params=params, headers={"If-Match": '"7"'}, json=legacy).json()
        self.assertEqual((migrated["revision"], migrated["rules"]["ai_model_config"]), (8, {"provider": "deepseek"}))
        with closing(sqlite3.connect(self.settings)) as db:
            self.assertEqual(json.loads(db.execute(SELECT, (self.store,)).fetchone()[0])["ai_model_config"], {"provider": "deepseek"})
        values = first["rules"]
        for version, name in [(8, "openai"), (9, "rules")]:
            values["ai_model_config"]["provider"] = name
            saved = self.client.put(RULES, params=params, headers={"If-Match": f'"{version}"'}, json=values)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["ai_runtime"]["model_provider"], name)
            self.assertEqual(self.client.get(RULES).json(), saved.json())
        legacy["inventory_dos_alerts"]["warn_days"] += 1
        self.assertEqual(self.client.put(RULES, params=params, headers={"If-Match": '"7"'}, json=legacy).status_code, 412)
        latest = self.client.put(RULES, params=params, headers={"If-Match": '"10"'}, json=legacy).json()
        self.assertEqual((latest["rules"]["ai_model_config"], latest["revision"]), ({"provider": "rules"}, 11))
        with closing(sqlite3.connect(self.settings)) as db:
            self.assertEqual(json.loads(db.execute(SELECT, (self.store,)).fetchone()[0]), latest["rules"])

    def test_secrets_and_invalid_providers_are_rejected_without_echo_or_mutation(self):
        canary = secrets.token_hex(24)
        params = {"store_id": self.store}
        values = self.client.get(RULES).json()["rules"]
        os.environ["DEEPSEEK_API_KEY"] = canary
        for group in [None, {"provider": canary}, {"provider": "deepseek", "api_key": canary},
                      {"provider": "deepseek", "base_url": canary}]:
            result = self.client.put(RULES, params=params, json={**values, "ai_model_config": group})
            self.assertEqual(result.status_code, 422)
            self.assertNotIn(canary, result.text)
        result = self.client.put(RULES, params=params, json={**values, "RUIYI_DEEPSEEK_API_KEY": canary})
        self.assertEqual(result.status_code, 422)
        self.assertNotIn(canary, result.text)
        result = self.client.get(RULES, params={"api_key": canary})
        self.assertEqual(result.status_code, 422)
        self.assertNotIn(canary, result.text)
        self.assertFalse(self.settings.exists())
        result = self.client.put(RULES, params=params, json=values)
        self.assertTrue(result.json()["ai_runtime"]["provider_key_configured"])
        self.assertNotIn(canary, result.text)
        with closing(sqlite3.connect(self.settings)) as db:
            stored, revision, _ = db.execute(SELECT, (self.store,)).fetchone()
            self.assertEqual((json.loads(stored)["ai_model_config"], revision), ({"provider": "deepseek"}, 1))
            self.assertNotIn(canary, stored)

    def test_rule_revision_applies_to_matrix_enrichment_and_export(self):
        client, child, family_url = self.client, evidence.CHILD, evidence.URL
        family_params = {"search": evidence.PARENT}
        report_params = {"store_id": self.store, "start_date": "2026-11-29", "end_date": "2026-11-29"}
        scope_terms = SAMPLE.read_bytes().replace(b"DEMO,", self.store.encode() + b",")
        upload = client.post(TERMS + "/import", params={"store_id":self.store}, content=scope_terms,
                             headers={"content-type":"text/csv"})
        self.assertEqual(upload.status_code, 200)
        initial = client.get(family_url, params=family_params).json()["parents"][0]
        self.assertEqual((initial["dos_alert"], initial["return_reserve_amount"], initial["below_profit_floor"]),
                         ("critical", "13.0000", True))
        self.assertFalse(initial["over_target_acos"])
        self.assertIsNone(initial["children"][0]["effective_target_acos"])
        self.assertEqual(initial["children"][1]["effective_target_acos"], "35.00")

        aba = {"shower head": {"aba_rank": 24800, "weekly_search_volume": 11200}}
        with patch("search_terms_routes.fresh_evidence", return_value=aba):
            query = client.get(TERMS, params={**report_params, "search": "shower head"}).json()["items"]
            term, = query
            self.assertEqual(term["rule_category"], "PROTECTED")
            marker = client.post(TERMS + "/mark-status", json={"store_id":self.store, "term_ids":[term["term_id"]],
                                                              "ops_status":"TO_NEGATE"})
            self.assertEqual(marker.status_code, 200)
            self.assertNotIn("shower head", client.get(TERMS + "/export", params={**report_params,"view":"negative"}).text)
            values = client.get(RULES).json()["rules"]
            values["category_return_rates"]["shower"] = "8.00"
            values["search_term_rules"]["aba_protect"] = 20000
            values["inventory_dos_alerts"].update(warn_days=16, crit_days=15)
            values["profit_targets"].update(min_margin="7.00", mature_target_acos="20.00")
            self.assertEqual(client.put(RULES, params={"store_id":self.store}, json=values).status_code, 200)
            self.assertIn("shower head", client.get(TERMS + "/export", params={**report_params,"view":"negative"}).text)
            with patch("search_terms_routes.enrich_words", return_value=(
                {"shower head": {"status":"OK", "source":"redis", "cache_hit":True, "data":aba["shower head"]}}, 0
            )):
                refreshed = client.post(TERMS + "/enrich-xiyou", json={**report_params, "items":[
                    {key:term[key] for key in ("term_id", "keyword", "target_asin")}
                ]}).json()["items"]
                self.assertEqual(refreshed[0]["rule_category"], "WASTE")

        filtered = client.get(family_url, params={**family_params, "stage":"NEW", "alert_filter":"OVER_ACOS"}).json()["parents"]
        family, = filtered
        self.assertEqual((family["dos_alert"], family["return_reserve_amount"], family["below_profit_floor"]),
                         ("warning", "16.0000", False))
        self.assertEqual(family["settlement_gross_profit"], initial["settlement_gross_profit"])
        self.assertEqual(client.get(family_url, params={**family_params, "alert_filter":"LOW_MARGIN"}).json()["parents"], [])
        patch_url = "/api/v1/asins/B0CHILD002/profile"
        saved = client.patch(patch_url, params={"store_id":self.store},
                             json={"target_acos":"27.50", "return_reserve_rate":"0"}).json()
        self.assertFalse(saved["profile"]["over_target_acos"])
        self.assertEqual(saved["profile"]["target_acos_source"], "override")
        self.assertEqual(saved["parent"]["return_reserve_amount"], "8.0000")
        self.assertEqual(client.get(family_url, params={**family_params, "alert_filter":"OVER_ACOS"}).json()["parents"], [])
        self.assertNotIn("negative_roots", json.dumps(family))
