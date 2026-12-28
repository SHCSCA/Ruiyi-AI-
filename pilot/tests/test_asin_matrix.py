import copy
import io
import json
import os
import sqlite3
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from w7_legacy_http import app
from asin_matrix import build, main
from asin_matrix_routes import ENV_FILE
from asin_profiles import PROFILE_DB_ENV
from assemble_reconciliation import PACIFIC
from lingxing_inventory_audit import build as build_inventory
from lingxing_profit_audit import SETTLEMENT_COMPONENTS
from operating_report_store import PublishedMatrix
from overview_evidence import DailyFact, OverviewEvidence
from rank_keyword_candidates import FILE_NAME
from reconcile_30d import ScopeError
from xiyou_rank_history import RANK_DB_ENV, write_snapshots
from xiyou_cache import ENV_KEYS as XIYOU_CACHE_ENV

from test_assemble_reconciliation import CHILD, PARENT, SID
from test_xiyou_rank_history import STAMP, daily_payload
import test_assemble_reconciliation as reconciliation_fixture
import test_lingxing_inventory_audit as inventory_fixture
import xiyou_rank_history

URL = "/api/v1/ads/parent-matrix"
DETAIL = f"/api/v1/asins/{CHILD.lower()}/detail"
PROFILE = f"/api/v1/asins/{CHILD.lower()}/profile"
REFRESH = f"/api/v1/asins/{CHILD.lower()}/refresh-ranks"


class MatrixEvidenceTest(unittest.TestCase):
    def setUp(self):
        fixture = inventory_fixture.InventoryAuditTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.spec, self.directory = fixture.spec, fixture.root
        self.spec["parent_categories"] = {PARENT: "花洒", "B0PARENT02": "水龙头"}
        self.inventory = build_inventory(self.spec, self.directory)
        self.profit = {
            "purpose": "lingxing_settlement_profit_audit", "sid": SID, "timezone": "America/Los_Angeles",
            "store_id": self.spec["store_id"], "inventory_date": self.spec["inventory_date"], "currency": "USD",
            "date_basis": "settlement_date", "order_status": "Disbursed", "source_rows": [{"msku": "private-fixture-MSKU"}],
            "source_sha256": {"stock": self.inventory["source_sha256"]["stock"]},
            "windows": [{"start_date": first, "end_date": last} for first, last in
                        (("2026-09-01", "2026-09-30"), ("2026-10-01", "2026-10-30"), ("2026-10-31", "2026-11-29"))],
            "children": {child: {"parent_asin": row["parent_asin"], "fba_available": str(row["fba_available"]),
                                "grossProfit": "17.1001", "profit_ready": True, "profit_blockers": []}
                         for child, row in self.inventory["children"].items()},
        }
        self.profit["children"]["B0CHILD002"]["grossProfit"] = "-3.0002"
        self.profit["children"]["B0CHILD003"].update(profit_ready=False, grossProfit="999999.1234",
                                                     profit_blockers=["missing_cgUnitPrice"])
        self.output = self.directory / "matrix.json"

    def test_command_and_api_show_native_settlement_period_and_hide_incomplete_amounts(self):
        paths = {name: self.directory / f"{name}.json" for name in ("scope", "inventory", "profit")}
        for name, data in (("scope", self.spec), ("inventory", self.inventory), ("profit", self.profit)):
            paths[name].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        args = [value for name, path in paths.items() for value in (f"--{name}", str(path))]
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([*args, "--output", str(self.output)]), 0)
        self.assertEqual(json.loads(out.getvalue())["profit_ready_children"], 5)
        with patch.dict(os.environ, {ENV_FILE: str(self.output)}, clear=True), TestClient(app) as client:
            report = client.get(URL)
            self.assertEqual(report.status_code, 200)
            self.assertEqual(report.headers["cache-control"], "no-store")
            payload = report.json()
            self.assertEqual((payload["settlement"]["start_date"], payload["sales_start_date"]),
                             ("2026-09-01", "2026-10-31"))
            family = client.get(URL, params={"search": CHILD.lower(), "category": "花洒"}).json()["parents"]
            parent, = family
            self.assertEqual((parent["parent_asin"], parent["settlement_gross_profit"], len(parent["children"])),
                             (PARENT, "14.0999", 2))
            incomplete = next(row for row in payload["parents"] if row["parent_asin"] == "B0PARENT02")
            self.assertIsNone(incomplete["settlement_gross_profit"])
            self.assertEqual(incomplete["children"][0]["profit_blockers"], ["missing_cgUnitPrice"])
            self.assertIsNone(incomplete["children"][0]["settlement_gross_profit"])
            self.assertEqual(incomplete["dos_days"], 2)
            self.assertEqual(client.get(URL, params={"store_id": "wrong-store"}).json()["status"], "store_unavailable")
            self.assertEqual(client.get(URL, params={"start_date":"2026-11-01", "end_date":"2026-11-29"}).json()["status"],
                             "range_unavailable")
        self.assertNotIn("999999.1234", report.text)
        self.assertNotIn("private-fixture-MSKU", report.text)

    def test_conflicting_separate_inventory_snapshot_withholds_profit_but_preserves_proven_dos(self):
        profit = copy.deepcopy(self.profit)
        profit["source_sha256"]["stock"] = "a" * 64
        matrix = build(self.spec, self.inventory, profit)
        child = matrix.parents[0].children[0]
        self.assertEqual((child.child_asin, child.dos_days, child.profit_ready), (CHILD, 15, False))
        self.assertIn("inventory_snapshot_mismatch", child.profit_blockers)
        self.assertIsNone(matrix.parents[0].settlement_gross_profit)
        invalid = copy.deepcopy(self.inventory)
        invalid["children"][CHILD]["parent_asin"] = "B0PARENT02"
        with self.assertRaisesRegex(ScopeError, "父子 ASIN"):
            build(self.spec, invalid, self.profit)

    def test_http_pending_and_invalid_money_never_get_exposed(self):
        with patch.dict(os.environ, {ENV_FILE: str(self.output)}, clear=True), TestClient(app) as client:
            self.assertEqual(client.get("/asin-matrix").status_code, 200)
            self.assertEqual(client.get(URL).json(), {"status": "awaiting_data", "parents": []})
            self.assertEqual(client.get(DETAIL).json(), {"status": "awaiting_data"})
            report = build(self.spec, self.inventory, self.profit).model_dump(mode="json")
            report["parents"][0]["children"][0]["profit_ready"] = False
            self.output.write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(client.get(URL).json(), {"status": "data_unavailable", "parents": []})

    def test_child_detail_uses_only_bound_keywords_and_exact_dates(self):
        words = ["matte black shower", "rain shower"]
        self.spec["rank_keywords"] = {CHILD: [" Matte Black Shower ", words[1]]}
        matrix = build(self.spec, self.inventory, self.profit)
        self.output.write_text(matrix.model_dump_json(), encoding="utf-8")
        rank_file = self.directory / "ranks.sqlite3"
        end = matrix.sales_end_date
        baseline = end - timedelta(days=7)
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        snapshot = {(end, "organic"): (14, "or", 4), (baseline, "organic"): (22, "or", 10),
                    (end, "advertising"): (17, "sp", 5), (baseline + timedelta(days=1), "advertising"): (42, "sp", None)}
        aba = {"returned": True, "aba_rank": 14, "weekly_search_volume": 303, "aba_week_start": "2026-11-15",
               "aba_week_end": "2026-11-21"}
        future_aba = {**aba, "aba_week_end": "2026-12-01"}
        env = {ENV_FILE: str(self.output), RANK_DB_ENV: str(rank_file)}
        with (patch.dict(os.environ, env, clear=True), TestClient(app) as client,
              patch("asin_matrix_routes.fresh_evidence", return_value={words[0]: aba, words[1]: future_aba}) as cache):
            self.assertEqual(client.get(DETAIL).json()["xiyou_top5_ranks"]["status"], "awaiting_snapshots")
            self.assertFalse(rank_file.exists())
            write_snapshots(rank_file, CHILD, words[0].upper(), snapshot, now)
            write_snapshots(rank_file, "B0CHILD002", words[1], snapshot, now)
            write_snapshots(rank_file, CHILD, "unbound term", snapshot, now)
            response = client.get(DETAIL, params={"store_id": matrix.store_id,
                                                 "start_date": matrix.sales_start_date, "end_date": end})
            self.assertEqual(response.headers["cache-control"], "no-store")
            result = response.json()
            self.assertEqual(result["profile"]["parent_asin"], PARENT)
            self.assertEqual(result["profile"]["settlement_gross_profit"], "17.1001")
            self.assertEqual(result["settlement"]["order_status"], "Disbursed")
            self.assertEqual(result["xiyou_top5_ranks"]["status"], "ready")
            first, second = result["xiyou_top5_ranks"]["items"]
            self.assertEqual([first["keyword"], second["keyword"]], words)
            self.assertEqual(first["organic"]["rank_delta_7d"], 8)
            self.assertEqual(first["organic"]["page_rank"], 4)
            self.assertEqual(first["advertising"]["missing_dates"], [baseline.isoformat()])
            self.assertIsNone(first["advertising"]["rank_delta_7d"])
            self.assertEqual(first["aba"]["weekly_search_volume"], 303)
            self.assertIsNone(second["organic"]["rank"])
            self.assertIsNone(second["aba"])
            cache.assert_called_with(matrix.store_id, [{"keyword": word} for word in words])
            cache.reset_mock()
            self.assertEqual(client.get(DETAIL, params={"store_id": "wrong-store"}).json(), {"status": "store_unavailable"})
            self.assertEqual(client.get(DETAIL, params={"start_date": date(2026, 11, 1), "end_date": end}).json()["status"],
                             "range_unavailable")
            self.assertEqual(client.get("/api/v1/asins/B0UNKNOWN0/detail").json(), {"status": "asin_unavailable"})
            self.assertEqual(client.get("/api/v1/asins/invalid/detail").status_code, 422)
            self.assertEqual(client.get("/api/v1/asins/B0CHILD002/detail").json()["xiyou_top5_ranks"]["status"],
                             "keywords_pending")
            cache.assert_not_called()
            self.assertNotIn("rank_keywords", client.get(URL).json()["parents"][0]["children"][0])

    def test_settlement_waterfall_preserves_source_amounts_and_keeps_unknowns(self):
        amounts = dict.fromkeys(SETTLEMENT_COMPONENTS)
        amounts.update(platform_income="100.0000", platform_expense="-33.0000", total_cost="-46.0000",
                       tax="0.0000", gross_profit_income="90.0000", settlement_ads_cost="-12.0000",
                       sales_refunds="-10.0000")
        self.profit["children"][CHILD]["settlement_components"] = amounts
        self.profit["children"]["B0CHILD002"]["settlement_components"] = {**amounts, "gross_profit_income": "0.0000"}
        self.profit["children"]["B0CHILD003"]["settlement_components"] = amounts
        matrix = build(self.spec, self.inventory, self.profit)
        self.output.write_text(matrix.model_dump_json(), encoding="utf-8")
        with patch.dict(os.environ, {ENV_FILE: str(self.output)}, clear=True), TestClient(app) as client:
            child = client.get(DETAIL).json()
            flow = child["profit_waterfall"]
            self.assertEqual((child["profile"]["settlement_gross_profit"], flow["gross_margin_pct"],
                              flow["unclassified_adjustment"]), ("17.1001", "19.00", "-3.8999"))
            self.assertEqual((flow["settlement_ads_cost"], flow["tax"], flow["sales_refunds"]),
                             ("-12.0000", "0.0000", "-10.0000"))
            self.assertIsNone(flow["platform_fee"])
            self.assertNotIn("settlement_breakdown", child["profile"])
            other = client.get("/api/v1/asins/B0CHILD002/detail").json()
            self.assertIsNone(other["profit_waterfall"]["gross_margin_pct"])
            blocked = client.get("/api/v1/asins/B0CHILD003/detail").json()
            self.assertIsNone(blocked["profile"]["settlement_gross_profit"])
            self.assertIsNone(blocked["profit_waterfall"]["unclassified_adjustment"])
            self.assertIsNone(blocked["profit_waterfall"]["gross_margin_pct"])
            self.assertNotIn("999999.1234", json.dumps(blocked))
            self.assertIsNone(client.get("/api/v1/asins/B0CHILD004/detail").json()["profit_waterfall"])
            self.assertNotIn("settlement_breakdown", client.get(URL).json()["parents"][0]["children"][0])

    def test_selected_matrix_uses_published_daily_amounts_and_listing_images(self):
        matrix = PublishedMatrix.model_validate(build(self.spec, self.inventory).model_dump())
        selector = {child.child_asin: parent.parent_asin for parent in matrix.parents for child in parent.children}
        day = matrix.sales_end_date
        matrix._overview = OverviewEvidence(
            purpose="lingxing_overview_daily", store_id=matrix.store_id, sales_start_date=matrix.sales_start_date,
            sales_end_date=day, parent_by_child=selector,
            facts={day: {asin: DailyFact(total_sales="10", spend="2", ad_sales="4", ad_orders=1, ad_units=1)
                         for asin in selector}},
        )
        thumbnail = "https://m.media-amazon.com/images/I/product.jpg"
        with (patch.dict(os.environ, {}, clear=True),
              patch("asin_matrix_routes.load_matrix", return_value=("ready", matrix)),
              patch("asin_matrix_routes.listing_images", return_value={CHILD: thumbnail}), TestClient(app) as client):
            values = client.get(URL, params={"start_date": str(day), "end_date": str(day), "search": CHILD}).json()
            parent, = values["parents"]
            child = next(item for item in parent["children"] if item["child_asin"] == CHILD)
            self.assertEqual((parent["thumbnail_url"], child["thumbnail_url"]), (thumbnail, thumbnail))
            self.assertEqual((parent["advertising"]["spend"], parent["advertising"]["acos_pct"]), ("4.0000", "50.00"))
            self.assertIsNone(child["advertising"]["direct_acos_pct"])
            uncovered = client.get(URL, params={"start_date": "2026-10-01", "end_date": str(day)}).json()
            self.assertEqual((uncovered["status"], uncovered["parents"]), ("range_unavailable", []))

    def test_private_candidate_pool_stays_in_scope_and_does_not_bind_or_refresh(self):
        matrix = PublishedMatrix.model_validate(build(self.spec, self.inventory).model_dump())
        matrix._lingxing_sid = SID
        profile = self.directory / "profiles.sqlite3"
        path = profile.with_name(FILE_NAME)
        day = matrix.sales_end_date.isoformat()
        items = {child.child_asin: {"parent_asin": parent.parent_asin, "shortlist": []}
                 for parent in matrix.parents for child in parent.children}
        items[CHILD]["shortlist"].append({"keyword":"rain shower","ad_orders":2,"clicks":7,"days":[day]})
        proof = {"purpose":"pilot_core_keyword_review","state":"awaiting_operator_review",
                 "store_id":matrix.store_id,"lingxing_sid":SID,"first_date":day,"last_date":day,"children":items}
        path.write_text(json.dumps(proof),encoding="utf-8")
        with (patch.dict(os.environ, {PROFILE_DB_ENV:str(profile)}, clear=True),
              patch("asin_matrix_routes.load_matrix",return_value=("ready",matrix)),
              patch("asin_matrix_routes.refresh_daily") as upstream, TestClient(app) as client):
            record = client.get(DETAIL).json()
            self.assertEqual(record["keyword_candidates"],{"first_date":day,"last_date":day,
                "items":[{"keyword":"rain shower","ad_orders":2,"clicks":7,"observed_days":1}]})
            self.assertEqual(record["profile"]["rank_keywords"],[])
            self.assertEqual(record["xiyou_top5_ranks"]["status"],"keywords_pending")
            self.assertIsNone(client.get("/api/v1/asins/B0CHILD002/detail").json()["keyword_candidates"])
            proof["children"]["B0CHILD002"]["parent_asin"] = "B0PARENT09"
            path.write_text(json.dumps(proof),encoding="utf-8")
            self.assertIsNone(client.get(DETAIL).json()["keyword_candidates"])
            self.assertFalse(profile.exists())
            upstream.assert_not_called()

    def test_core_keywords_require_no_duplicates_and_an_in_scope_child(self):
        for bindings, error in (({PARENT: ["rain"]}, "绑定到试点范围"),
                                ({CHILD: ["rain", " Rain "]}, "不重复"),
                                ({CHILD: ["rain", "shower", "faucet", "black", "white", "bath"]}, "at most 5")):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                build({**self.spec, "rank_keywords": bindings})

    def test_rank_refresh_uses_published_scope_and_preserves_baseline_and_quota_fallback(self):
        words = ["fixture faucet", "brushed faucet"]
        self.spec["rank_keywords"] = {CHILD: words}
        matrix = build(self.spec, self.inventory, self.profit)
        self.output.write_text(matrix.model_dump_json(), encoding="utf-8")
        rank_path = self.directory / "daily-ranks.sqlite3"
        day = matrix.sales_end_date
        baseline = day - timedelta(days=7)
        write_snapshots(rank_path, CHILD, words[0], {(baseline,"organic"): (30,"or",10)}, STAMP - timedelta(days=1))
        write_snapshots(rank_path, CHILD, words[1], {(day,"advertising"): (77,"sp",17)}, STAMP - timedelta(days=1))
        env = {ENV_FILE: str(self.output), RANK_DB_ENV: str(rank_path)}
        params = {"store_id":matrix.store_id, "start_date":matrix.sales_start_date, "end_date":day}
        with (patch.dict(os.environ, env, clear=True), TestClient(app) as client,
              patch("asin_matrix_routes.fresh_evidence", return_value={}),
              patch("xiyou_cache.cache_from_env") as backend,
              patch.object(xiyou_rank_history, "fetch_daily_ranks") as provider):
            def payload(token, asin, requested, end):
                self.assertEqual((token, asin, set(requested), end), ("fixture-token", CHILD, set(words), day))
                return xiyou_rank_history.parse_daily_ranks([daily_payload(words)], requested, end, STAMP.isoformat())

            result = {}
            def bulk(keys, model, fetch, *, force):
                self.assertFalse(force)
                self.assertTrue(all(key.startswith("daily:xydc:rank:") for key in keys))
                result.update({key: {"data": model.model_validate(value, strict=True).model_dump(mode="json"), "status": "OK"}
                               for key, value in fetch(list(keys)).items()})
                return result, 1

            provider.side_effect = payload
            backend.return_value.lookup_many.side_effect = bulk
            self.assertFalse(client.get(DETAIL).json()["xiyou_top5_ranks"]["refresh_available"])
            self.assertEqual(client.post(REFRESH, params=params).json()["status"], "PENDING_CONFIGURATION")
            self.assertEqual(client.post(REFRESH).status_code, 422)
            self.assertEqual(client.post(REFRESH, params={**params, "store_id": "wrong"}).status_code, 409)
            self.assertEqual(client.post(REFRESH, params=params, headers={"origin": "https://other.example"}).status_code, 403)
            self.assertEqual(client.post("/api/v1/asins/B0UNKNOWN0/refresh-ranks", params=params).status_code, 404)
            sibling = client.post("/api/v1/asins/B0CHILD002/refresh-ranks", params=params)
            self.assertEqual((sibling.status_code, sibling.json()["status"]), (409, "keywords_pending"))
            backend.assert_not_called()
            provider.assert_not_called()
            with patch.dict(os.environ, {"XYDC_MCP_TOKEN": "fixture-token", **dict.fromkeys(XIYOU_CACHE_ENV, "fixture")}):
                self.assertTrue(client.get(DETAIL).json()["xiyou_top5_ranks"]["refresh_available"])
                refreshed = client.post(REFRESH, params=params).json()
                self.assertEqual((refreshed["status"], refreshed["live_calls"], refreshed["refreshed_keywords"]), ("PARTIAL", 1, 1))
                first, second = refreshed["xiyou_top5_ranks"]["items"]
                self.assertEqual((first["organic"]["rank"], first["organic"]["rank_delta_7d"]), (18, 12))
                self.assertEqual(second["advertising"]["rank"], 77)
                backend.return_value.lookup_many.side_effect = None
                backend.return_value.lookup_many.return_value = (
                    {key: {**value, "status": "QUOTA_EXCEEDED", "source": "postgres"} for key, value in result.items()}, 0)
                blocked = client.post(REFRESH, params=params).json()
                self.assertEqual((blocked["status"], blocked["live_calls"]), ("QUOTA_EXCEEDED", 0))
                self.assertEqual(blocked["xiyou_top5_ranks"]["items"], refreshed["xiyou_top5_ranks"]["items"])
            provider.assert_called_once()

    def test_profile_edit_is_scoped_and_persists_across_evidence_replacement(self):
        self.spec["category_return_rates"] = {"shower": 6.5}
        matrix = build(self.spec, self.inventory, self.profit)
        self.output.write_text(matrix.model_dump_json(), encoding="utf-8")
        store = matrix.store_id
        path = self.directory / "profiles.sqlite3"
        with patch.dict(os.environ, {ENV_FILE: str(self.output), PROFILE_DB_ENV: str(path)}, clear=True), TestClient(app) as client:
            summary = client.get(DETAIL).json()["profile"]
            self.assertEqual((summary["variant_role"], summary["target_acos"], summary["return_reserve_source"]),
                             ("NORMAL", None, "category"))
            self.assertEqual(summary["effective_return_rate"], "6.50")
            self.assertIsNone(summary["return_reserve_amount"])
            target = {"target_acos": "25.00"}
            self.assertEqual(client.patch(PROFILE, json=target).status_code, 422)
            self.assertEqual(client.patch(PROFILE, params={"store_id": "wrong-store"}, json=target).status_code, 409)
            self.assertEqual(client.patch(PROFILE, params={"store_id": store, "start_date": "2026-11-01",
                                                          "end_date": "2026-11-29"}, json=target).status_code, 409)
            self.assertEqual(client.patch("/api/v1/asins/B0UNKNOWN0/profile", params={"store_id": store},
                                          json=target).status_code, 404)
            for headers in ({"origin": "https://other.example"}, {"sec-fetch-site": "cross-site"}):
                self.assertEqual(client.patch(PROFILE, params={"store_id": store}, json=target, headers=headers).status_code, 403)
            for body in ({}, {"return_reserve_rate": "100.01"}, {"target_acos": "1.001"},
                         {"target_acos": True}, {"variant_role": None}, {"grossProfit": 1}):
                self.assertEqual(client.patch(PROFILE, params={"store_id": store}, json=body).status_code, 422)
            self.assertFalse(path.exists())
            settings = {"variant_role": "HARVESTER", "target_acos": "25.30", "return_reserve_rate": "0"}
            response = client.patch(PROFILE, params={"store_id": store.lower()}, json=settings, headers={"origin": "http://testserver"})
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.json()["profile"]["effective_return_rate"], "0.00")
            self.assertEqual(response.json()["profile"]["return_reserve_source"], "override")
            edit = {"return_reserve_rate": None}
            response = client.patch(PROFILE, params={"store_id": store}, json=edit)
            self.assertEqual(response.json()["profile"]["effective_return_rate"], "6.50")
            self.assertEqual(response.json()["profile"]["variant_role"], "HARVESTER")
            self.assertEqual(response.json()["profile"]["target_acos"], "25.30")
            self.assertEqual(response.json()["parent"]["missing_child_reserve"], 2)
            self.assertEqual(self.output.read_text(encoding="utf-8"), matrix.model_dump_json())
            other = matrix.model_copy(update={"store_id": "OTHER", "category_return_rates": {}})
            self.output.write_text(other.model_dump_json(), encoding="utf-8")
            self.assertEqual(client.get(DETAIL).json()["profile"]["variant_role"], "NORMAL")
            self.assertEqual(client.get(DETAIL, params={"store_id": store}).json()["status"], "store_unavailable")
            changed = build({**self.spec, "category_return_rates": {"shower": 7}}, self.inventory, self.profit)
            self.output.write_text(changed.model_dump_json(), encoding="utf-8")
            profile = client.get(DETAIL).json()["profile"]
            self.assertEqual((profile["variant_role"], profile["target_acos"], profile["effective_return_rate"]),
                             ("HARVESTER", "25.30", "7.00"))
            self.assertEqual(profile["settlement_gross_profit"], summary["settlement_gross_profit"])
            family = client.get(URL, params={"search": CHILD}).json()["parents"][0]
            self.assertEqual(family["children"][0]["target_acos"], "25.30")
        with patch.dict(os.environ, {ENV_FILE: str(self.output)}, clear=True), TestClient(app) as client:
            self.assertFalse(client.get(DETAIL).json()["profile_editable"])
            self.assertEqual(client.patch(PROFILE, params={"store_id": store}, json=settings).status_code, 503)

    def test_rank_keywords_from_profile_override_published_defaults_after_legacy_migration(self):
        self.spec["rank_keywords"] = {CHILD: ["old shower keyword"]}
        matrix = build(self.spec,self.inventory,self.profit)
        self.output.write_text(matrix.model_dump_json(),encoding="utf-8")
        path = self.directory / "legacy-profiles.sqlite3"
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TABLE asin_profiles(
                store_id TEXT,child_asin TEXT,variant_role TEXT,target_acos_bp INTEGER,return_reserve_bp INTEGER,
                PRIMARY KEY (store_id,child_asin)) WITHOUT ROWID""")
            db.execute("INSERT INTO asin_profiles VALUES (?,?,?,?,?)",(matrix.store_id,CHILD,"HARVESTER",2530,None))
        params = {"store_id":matrix.store_id}
        new_words = ["rain shower head","black shower system"]
        with patch.dict(os.environ,{ENV_FILE:str(self.output),PROFILE_DB_ENV:str(path)},clear=True), TestClient(app) as client:
            self.assertEqual(client.get(DETAIL).json()["profile"]["rank_keywords"],["old shower keyword"])
            for words in (None, ["Rain Shower","rain shower "], ["x\ny"], [str(i) for i in range(6)]):
                self.assertEqual(client.patch(PROFILE,params=params,json={"rank_keywords":words}).status_code,422)
            saved = client.patch(PROFILE,params=params,json={"rank_keywords":[" Rain Shower Head ",new_words[1]]})
            self.assertEqual(saved.status_code,200)
            self.assertEqual(saved.json()["profile"]["rank_keywords"],new_words)
            self.assertEqual(saved.json()["profile"]["target_acos"],"25.30")
            self.assertEqual([item["keyword"] for item in saved.json()["xiyou_top5_ranks"]["items"]],new_words)
            with patch("asin_matrix_routes.refresh_daily",return_value={"status":"OK"}) as fetch:
                self.assertEqual(client.post(REFRESH,params=params).json()["status"],"OK")
                fetch.assert_called_once_with(CHILD,new_words,matrix.sales_end_date)
            cleared = client.patch(PROFILE,params=params,json={"rank_keywords":[]}).json()
            self.assertEqual(cleared["xiyou_top5_ranks"]["status"],"keywords_pending")
            self.assertEqual(client.get(DETAIL,params=params).json()["profile"]["rank_keywords"],[])
            self.assertEqual(self.output.read_text(encoding="utf-8"),matrix.model_dump_json())

    def test_native_ads_receipt_preserves_weighted_acos_and_incomplete_direct_sales(self):
        fixture = reconciliation_fixture.AssemblyTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.spec["parent_categories"] = {PARENT: "花洒"}
        fixture.spec["category_return_rates"] = {"shower": "6.50"}
        root = self.directory
        scope, stock, listing, brand, output = [root / name for name in (
            "scope.json", "ads-stock.json", "ads-listing.json", "ads-brand.csv", "ads-observed.csv")]
        scope.write_text(json.dumps(fixture.spec), encoding="utf-8")
        stock.write_text(json.dumps(fixture.payload(fixture.first, fixture.stock)), encoding="utf-8")
        listing.write_text(json.dumps(fixture.payload(fixture.first, fixture.listings)), encoding="utf-8")
        brand_fields = sorted(reconciliation_fixture.assembly.BRAND_FIELDS | {"direct_ad_sales","ad_clicks"})
        groups = [dict(row, direct_ad_sales="1.25" if row["child_asin"] == CHILD else "0",
                       ad_clicks="8" if row["child_asin"] == CHILD else "0") for row in fixture.brand_csv]
        brand.write_bytes(fixture.csv_text(groups, brand_fields).encode("utf-8-sig"))
        sd_missing = fixture.scope.days[1]
        for day, sources in fixture.inputs.items():
            sp_row = sources["sp_products"]["records"][0]
            sp_row["direct_ad_sales"] = "3.5000"
            sp_row["clicks"] = 11
            sources["sd_products"]["records"][0]["clicks"] = 3
            for brand_row in sources["sb_campaigns"]["records"]:
                brand_row["clicks"] = 8
            if day != sd_missing:
                sources["sd_products"]["records"][0]["direct_ad_sales"] = "0.5000"
            if day == fixture.scope.end:
                second = dict(sp_row, child_asin="B0CHILD002", spend="10.0000", ad_sales="5.0000",
                              ad_orders=4, ad_units=10, direct_ad_sales="2.5000", clicks=8)
                sources["sp_products"] = reconciliation_fixture.source([sp_row, second])
            day_file = root / f"lingxing-sources-{day}.json"
            day_file.write_text(json.dumps(fixture.payload(day, sources)), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as summary:
            self.assertEqual(reconciliation_fixture.assembly.main([
                "--scope", str(scope), "--captures", str(root), "--stock-capture", str(stock), "--listing-capture", str(listing),
                "--brand-allocation", str(brand), "--output", str(output), "--include-receipt",
            ]), 0)
        ads, receipt = output.read_bytes(), summary.getvalue().encode()
        matrix = build(self.spec, self.inventory, self.profit, ad_evidence=(ads, receipt))
        family = matrix.parents[0]
        overall = family.advertising
        self.assertEqual((overall.spend, overall.ad_sales, overall.acos_pct, overall.tacos_pct),
                         ("71.2800", "313.0400", "22.77", "11.86"))
        self.assertEqual((overall.ad_orders, overall.ad_units, overall.ad_order_value), (96, 224, "3.26"))
        self.assertEqual((overall.ad_clicks,overall.cpc,overall.cvr_pct),(436,"0.16","22.02"))
        first, second = (row.advertising for row in family.children)
        self.assertIsNone(first.direct_ad_sales)
        self.assertIsNone(first.direct_acos_pct)
        self.assertEqual((second.direct_ad_sales, second.direct_acos_pct, second.acos_pct), ("2.5000", "400.00", "200.00"))
        self.assertEqual((first.ad_clicks,first.cvr_pct,second.ad_clicks,second.cvr_pct),(428,"21.50",8,"50.00"))
        self.assertIsNone(matrix.parents[1].advertising.acos_pct)
        self.assertIsNone(matrix.parents[1].advertising.cvr_pct)
        receipt_file = root / "ads-receipt.json"
        receipt_file.write_bytes(receipt)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--scope", str(scope), "--ads", str(output), "--ads-receipt", str(receipt_file),
                                   "--output", str(self.output)]), 0)
        self.assertTrue(json.loads(out.getvalue())["ads_ready"])
        env = {ENV_FILE: str(self.output), PROFILE_DB_ENV: str(root / "ad-profiles.sqlite3")}
        with (patch.dict(os.environ, env, clear=True), TestClient(app) as client,
              patch("asin_matrix_routes.datetime") as clock):
            clock.now.return_value = datetime(2026, 12, 1, 12, tzinfo=PACIFIC)
            data = client.get(URL, params={"sort_by": "acos_desc"}).json()
            self.assertEqual(data["parents"][0]["parent_asin"], PARENT)
            self.assertEqual(data["advertising_provisional_dates"], ["2026-11-28", "2026-11-29"])
            original = client.get(DETAIL).json()
            self.assertEqual(original["advertising"], matrix.parents[0].children[0].advertising.model_dump())
            self.assertEqual(data["parents"][0]["return_reserve_amount"], "39.0784")
            result = client.patch(PROFILE, params={"store_id": fixture.spec["store_id"]},
                                  json={"return_reserve_rate": "2.50", "target_acos": "10.00"}).json()
            self.assertTrue(result["profile"]["over_target_acos"])
            self.assertEqual(result["profile"]["return_reserve_amount"], "7.5151")
            self.assertEqual(result["parent"]["return_reserve_amount"], "27.0543")
            self.assertEqual(result["parent"]["missing_child_reserve"], 0)
            refreshed = client.get(URL, params={"sort_by": "acos_desc"}).json()["parents"][0]
            self.assertEqual(refreshed["return_reserve_amount"], "27.0543")
            self.assertEqual(refreshed["advertising"], data["parents"][0]["advertising"])
            self.assertEqual(client.get(DETAIL).json()["profile"]["settlement_gross_profit"],
                             original["profile"]["settlement_gross_profit"])
        with self.assertRaisesRegex(ScopeError, "CSV 的指纹不一致"):
            build(self.spec, ad_evidence=(ads + b"\r\n", receipt))
