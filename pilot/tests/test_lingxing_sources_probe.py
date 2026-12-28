"""Exercise each approved LingXing source independently against its documented shape."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lingxing_openapi_probe as sp
import lingxing_sources_probe as probe
from lingxing_sync_log import DIR_ENV, latest_status


DAY = "2026-11-29"
SID = 42
PARENT = "B0PARENT01"
CHILD = "B0CHILD001"
APP = "0123456789abcdef"


class SourcesProbeTest(unittest.TestCase):
    def setUp(self):
        # Model the collecting host using the existing offline HTTP fixtures.
        self.enterContext(patch("lingxing_openapi_probe.WINDOWS_CLIENT",False))
    def api(self, handler):
        transport = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
        self.addCleanup(transport.close)
        return sp.OpenApi(transport, APP, "fixture", clock=lambda: 1795852800)

    def clock(self):
        return datetime(2026, 12, 1, tzinfo=timezone.utc)

    def test_expected_paths_one_token_and_source_specific_attribution(self):
        calls = []

        def handler(req):
            path = req.url.path
            if path == sp.TOKEN_PATH:
                calls.append((path, None))
                return httpx.Response(200, json={"code": 200, "data": {"access_token": "fixture-token"}})
            params = json.loads(req.content)
            calls.append((path, params))
            cursor = path in sp.AD_REPORT_PATHS
            self.assertEqual(req.headers.get("X-API-VERSION"), "2" if cursor else None)
            self.assertEqual(req.headers["Authorization"], "Bearer fixture-token")
            self.assertNotIn("access_token", req.url.params)
            self.assertEqual(str(params["sid"]), str(SID))
            if path == sp.LISTING_PATH:
                return httpx.Response(200, json={"code": 0, "total": 1,
                    "data": [{"sid": SID, "asin": CHILD, "parent_asin": PARENT, "seller_sku": "SKU"}]})
            if path == sp.SALES_PATH:
                self.assertEqual(params["asin_type"], 1)
                self.assertEqual(params["event_date"], DAY)
                value = {1: "12.3401", 2: 5, 3: 2}[params["type"]]
                rows = [{"sid": SID, "asin": CHILD, "r_date": DAY, "currency_code": "USD",
                         "map_value": value}] if params["offset"] == 0 else []
                return httpx.Response(200, json={"code": 0, "data": rows})
            if path == sp.FBA_PATH:
                self.assertEqual(params["is_parant_asin_merge"], "0")
                self.assertEqual(params["is_hide_zero_stock"], "0")
                self.assertEqual(params["fulfillment_channel_type"], "FBA")
                rows = [
                    {"sid": SID, "asin": CHILD, "name": "US", "afn_fulfillable_quantity": 0},
                    {"sid": 0, "asin": CHILD, "name": "Shared", "afn_fulfillable_quantity": 20},
                ]
                return httpx.Response(200, json={"code": 0, "total": 2, "data": rows})
            self.assertEqual(params["report_date"], DAY)
            if path == sp.SB_CAMPAIGN_PATH:
                self.assertNotIn("show_detail", params)
                rows = [{"campaign_id": 19, "report_date": DAY, "cost": "8.00", "sales": "20.00",
                         "orders": 1, "units": 3}]
            elif path == sp.SB_PURCHASED_PATH:
                rows = [{"campaign_id": "", "report_date": DAY, "asin": CHILD,
                         "sales14d": "20.00", "orders14d": 1, "units_sold14d": 3}]
            elif path == sp.SP_SEARCH_PATH:
                self.assertEqual(params["show_detail"], 1)
                self.assertIn(params["target_type"], ("keyword", "target"))
                rows = [{"campaign_id": 19, "ad_group_id": 55, "target_id": 3, "report_date": DAY,
                         "query": "fixture query", "match_type": "exact", "clicks": 4, "cost": "5.00",
                         "sales": "20.00", "orders": None, "units": 3}]
            else:
                self.assertEqual(params["show_detail"], 1)
                rows = [{"ad_id": 7, "campaign_id": 19, "ad_group_id": 8, "asin": CHILD,
                         "report_date": DAY, "impressions": 10, "clicks": 2, "cost": "8.0001",
                         "orders": 1, "units": 3, "sales": "20.00",
                         "orders_7d": 1, "orders_14d": 1, "units_14d": 3, "sales_14d": "20.00"}]
                if path == sp.REPORT_PATH:
                    rows[0]["same_sales"] = "15.1042"
            return httpx.Response(200, json={"code": 0, "total": 1, "data": rows})

        sources = ("listing", *probe.SALES_TYPES, "fba_inventory", "sp_products", "sd_products",
                   "sb_campaigns", "sb_purchases", *probe.SEARCH_TYPES)
        report = probe.collect(self.api(handler), SID, DAY, sources, clock=self.clock)
        self.assertEqual(report["status"], "collected")
        result = report["sources"]
        self.assertEqual([route for route, _ in calls].count(sp.TOKEN_PATH), 1)
        self.assertEqual([p["offset"] for route, p in calls if route == sp.SALES_PATH], [0, 1] * 3)
        self.assertEqual(result["listing"]["records"][0]["parent_asin"], PARENT)
        self.assertEqual(result["sales_amount"]["records"][0]["value"], Decimal("12.3401"))
        self.assertEqual(result["sales_units"]["records"][0]["value"], 5)
        self.assertEqual(result["sales_orders"]["records"][0]["value"], 2)
        self.assertEqual(result["fba_inventory"]["shared_pool_rows"], 1)
        self.assertEqual(result["fba_inventory"]["records"][0]["afn_fulfillable_quantity"], 0)
        self.assertEqual(result["sd_products"]["records"][0]["ad_type"], "SD")
        self.assertEqual(result["sp_products"]["records"][0]["direct_ad_sales"], Decimal("15.1042"))
        self.assertIsNone(result["sd_products"]["records"][0]["direct_ad_sales"])
        self.assertEqual(result["sd_products"]["missing_direct_sales_groups"], 1)
        self.assertEqual(result["sd_products"]["attribution_window_coverage"]["units_14d"], 1)
        self.assertEqual(result["sb_campaigns"]["spend_grain"], "campaign_only")
        self.assertNotIn("spend", result["sb_purchases"]["records"][0])
        self.assertEqual(result["sb_purchases"]["missing_campaign_rows"], 1)
        self.assertEqual(result["sb_purchases"]["child_spend_mapping"], "pending_provider_reconciliation")
        term = result["sp_search_targets"]["records"][0]
        self.assertEqual((term["target_type"], term["ad_orders"], term["ad_units"]), ("target", None, 3))
        self.assertNotIn("child_asin", term)
        self.assertEqual(result["sp_search_keywords"]["missing_order_rows"], 1)

    def test_campaign_windows_budget_snapshots_and_creative_identity_match(self):
        profile = 9007199254740993
        campaign = {"profile_id": profile, "campaign_id": 20, "report_date": DAY, "impressions": 40,
                    "clicks": 5, "cost": "3.2100", "sales": "16.00", "orders": 1, "units": 4}
        creative_id = {"profile_id": profile, "campaign_id": 20, "ad_group_id": 7, "ad_creative_id": 50}
        settings = {"profile_id": profile, "campaign_id": 20, "name": "fixture", "state": "enabled"}
        calls = []

        def handler(req):
            path = req.url.path
            if path == sp.TOKEN_PATH:
                return httpx.Response(200, json={"code": 200, "data": {"access_token": "fixture-token"}})
            params = json.loads(req.content)
            calls.append((path, params))
            self.assertEqual(params["sid"], SID)
            self.assertEqual(req.headers.get("X-API-VERSION"), "2" if path in sp.AD_V2_PATHS else None)
            if path == sp.SP_CAMPAIGN_PATH:
                self.assertEqual(params.get("show_detail"), 1)
                rows = [dict(campaign, orders_7d=1, units_7d=4, sales_7d="16.00")]
            elif path == sp.SD_CAMPAIGN_PATH:
                self.assertEqual(params.get("show_detail"), 1)
                rows = [dict(campaign, orders=None, orders_14d=None, units_14d=4, sales_14d="16.00")]
            elif path == sp.SP_CAMPAIGN_SETTINGS_PATH:
                self.assertNotIn("report_date", params)
                self.assertNotIn("state", params)
                rows = [dict(settings, daily_budget="15.00")]
            elif path == sp.SD_CAMPAIGN_SETTINGS_PATH:
                rows = [dict(settings, budget_type="lifetime", budget="200.00")]
            elif path == sp.SB_CAMPAIGN_SETTINGS_PATH:
                rows = [dict(settings, budget_type="DAILY", budget="10.50")]
            elif path == sp.SB_CREATIVE_REPORT_PATH:
                self.assertEqual(params["report_date"], DAY)
                if params["offset"] == 0:
                    rows = [{**campaign, **creative_id}]
                else:
                    self.assertEqual(params["offset"], 1)
                    rows = [{**campaign, **dict(creative_id, ad_group_id=8), "units": None},
                            {**campaign, **dict(creative_id, ad_creative_id=51)}]
                return httpx.Response(200, json={"code": 0, "total": 3, "data": rows})
            else:
                self.assertEqual(path, sp.SB_CREATIVE_SETTINGS_PATH)
                self.assertNotIn("report_date", params)
                if "next_token" not in params:
                    rows = [dict(creative_id, creative={"type": "VIDEO"}, creative_type="PRODUCT_COLLECTION")]
                    return httpx.Response(200, json={"code": 0, "total": 2, "data": rows, "next_token": "second"})
                self.assertEqual(params["next_token"], "second")
                rows = [dict(creative_id, ad_creative_id=51, creative_type="VIDEO")]
                return httpx.Response(200, json={"code": 0, "total": 2, "data": rows})
            return httpx.Response(200, json={"code": 0, "total": 1, "data": rows})

        sources = (*probe.CAMPAIGN_TYPES, probe.CREATIVE_DAILY, *probe.AD_SNAPSHOTS)
        report = probe.collect(self.api(handler), SID, DAY, sources, clock=self.clock)["sources"]
        sp_row = report["sp_campaigns"]["records"][0]
        self.assertEqual((sp_row["profile_id"], sp_row["ad_orders"], sp_row["ad_units"]), (profile, 1, 4))
        self.assertEqual(sp_row["orders_7d"], 1)
        self.assertIsNone(report["sd_campaigns"]["records"][0]["ad_orders"])
        self.assertEqual(report["sd_campaigns"]["attribution_window_coverage"]["orders_14d"], 0)
        self.assertEqual(report["sd_campaigns"]["attribution_window_coverage"]["units_14d"], 1)
        self.assertEqual(report["sp_campaign_settings"]["budget_time_basis"], "current_query_interval")
        self.assertEqual(report["sp_campaign_settings"]["records"][0]["daily_budget"], Decimal("15.00"))
        sd_budget = report["sd_campaign_settings"]["records"][0]
        self.assertEqual((sd_budget["budget"], sd_budget["daily_budget"]), (Decimal("200.00"), None))
        self.assertEqual(report["sb_campaign_settings"]["records"][0]["daily_budget"], Decimal("10.50"))
        self.assertEqual(report["sb_creative_daily"]["missing_unit_rows"], 1)
        self.assertEqual(report["sb_creative_daily"]["current_creative_match_counts"],
                         {"SB": 0, "SBV": 1, "unknown_type": 1, "unmatched": 1})
        self.assertEqual(report["sb_creative_settings"]["unclassified_creative_rows"], 1)
        self.assertEqual(len(calls), len(sources) + 2)

    def test_zero_creative_ids_remain_unmatched_even_with_video_settings(self):
        key = dict(profile_id=42, campaign_id=20, ad_group_id=7, ad_creative_id=0)
        row = dict(key, report_date=DAY, impressions=20, clicks=1, cost="0.50", sales="0")
        daily, details = probe.daily_ad_rows([row, dict(row, clicks=2)], DAY, "SB/SBV")
        settings, configured = probe.creative_settings_rows([dict(key, creative={"type": "VIDEO"})])
        self.assertEqual([item["ad_creative_id"] for item in daily], [None, None])
        self.assertEqual((details["missing_creative_id_rows"], configured["missing_creative_id_rows"]), (2, 1))
        self.assertEqual(probe.creative_coverage(daily, settings),
                         {"SB": 0, "SBV": 0, "unknown_type": 0, "unmatched": 2})
        collection, _ = probe.creative_settings_rows([
            dict(key, ad_creative_id=51, creative={"type":"MANUAL_COLLECTION"})])
        self.assertEqual((collection[0]["creative_type"],collection[0]["ad_type"]),("MANUAL_COLLECTION","SB"))

    def test_distinguishes_denied_routes_from_empty_reports_and_blocks_other_routes(self):
        def handler(req):
            if req.url.path == sp.TOKEN_PATH:
                return httpx.Response(200, json={"code": 200, "data": {"access_token": "fixture-token"}})
            if req.url.path == sp.LISTING_PATH:
                return httpx.Response(403, json={"message": "private error"})
            self.assertEqual(req.url.path, sp.FBA_PATH)
            return httpx.Response(200, json={"code": 0, "total": 0, "data": []})

        api = self.api(handler)
        report = probe.collect(api, SID, DAY, ["listing", "fba_inventory"], clock=self.clock)
        self.assertEqual(report["status"], "partially_collected")
        self.assertEqual(report["sources"]["listing"]["reason"], "领星请求返回 HTTP 403")
        self.assertEqual(report["sources"]["fba_inventory"]["status"], "empty_source")
        with self.assertRaisesRegex(sp.ProbeError, "不支持"):
            api.report_page("fixture-token", "/irrelevant-write-endpoint", {})

    def test_sources_do_not_accept_mixed_mapping_scope_dates_or_pagination(self):
        listing = {"sid": SID, "asin": CHILD, "parent_asin": PARENT, "seller_sku": "SKU"}
        with self.assertRaisesRegex(sp.ProbeError, "多个父 ASIN"):
            probe.listing_rows([listing, dict(listing, parent_asin="B0PARENT02")], SID)
        with self.assertRaisesRegex(sp.ProbeError, "其他店铺"):
            probe.sales_rows([{"sid": 12, "r_date": DAY}], SID, DAY, "sales_amount")

        def handler(req):
            return httpx.Response(200, json={"code": 0, "total": 2, "data": [listing]})

        with self.assertRaisesRegex(sp.ProbeError, "重复返回"):
            self.api(handler).offset_rows("fixture-token", sp.LISTING_PATH, {"sid": str(SID)})

    def test_product_performance_uses_total_traffic_and_keeps_scope(self):
        row = {"sids": [42], "asins": [{"asin": CHILD, "sid": "42"}], "currency_code": "USD",
               "volume": 3, "order_items": 2, "amount": "15.20", "sessions": 1, "sessions_total": 8,
               "page_views": 2, "page_views_total": 13, "volume_cvr": "0.3750", "b2b_order_items": 1,
               "ad_order_quantity": 1, "ads_sales_volume_quantity": 2, "clicks": 4,
               "ad_sales_amount": "8.00", "spend": "1.52", "tacos": "0.1000",
               "shared_ads_sb_cost": "1.20", "shared_ads_sbv_sales": "2.25"}
        followup = {**row, "asins": [{"asin": "B0CHILD002", "sid": "42"}],
                    "sessions_total": 0, "page_views_total": None, "ad_order_quantity": 3}

        def handler(req):
            self.assertEqual(req.url.path, sp.PRODUCT_PERFORMANCE_PATH)
            params = json.loads(req.content)
            self.assertEqual((params["sid"], params["start_date"], params["end_date"]), ("42", DAY, DAY))
            self.assertEqual((params["search_field"], params["search_value"], params["stat_scope"]),
                             ("asin", ["B0CHILD001", "B0CHILD002"], "ALL"))
            page = {0: row, 1: followup}[params["offset"]]
            return httpx.Response(200, json={"code": 0, "data": {"total": 2, "list": [page]}})

        report = probe.capture(self.api(handler), "fixture-token", SID, DAY, probe.PRODUCT_PERFORMANCE,
                               product_asins=("B0CHILD001", "B0CHILD002"))
        first, second = report["records"]
        self.assertEqual((first["sessions"], first["page_views"], first["unit_session_percentage"]),
                         (8, 13, Decimal("37.5000")))
        self.assertEqual((first["total_orders"], first["total_units"], first["shared_ads_sb_cost"]),
                         (2, 3, Decimal("1.20")))
        self.assertEqual((first["ad_orders"],first["ad_units"],first["ad_clicks"],first["ad_sales"]),
                         (1,2,4,Decimal("8.00")))
        self.assertEqual((first["natural_orders_derived"], first["natural_order_percentage"], first["tacos_percentage"]),
                         (1, Decimal("50.0000"), Decimal("10.0000")))
        self.assertIsNone(second["unit_session_percentage"])
        self.assertIsNone(second["natural_order_percentage"])
        self.assertEqual((report["missing_page_views_rows"], report["zero_sessions_rows"]), (1, 1))
        with self.assertRaisesRegex(sp.ProbeError, "单店铺"):
            probe.product_performance_rows([dict(row, sids=[42, 43])], SID)

    def test_missing_openapi_configuration_short_circuits_all_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            with (patch.dict(os.environ, {DIR_ENV: folder}, clear=True), patch.object(probe.httpx, "Client") as transport,
                  redirect_stdout(io.StringIO()) as out):
                self.assertEqual(probe.main(["--date", "2000-01-01"]), 2)
            events, connection = latest_status(folder)
            event, = events
            self.assertEqual(connection["status"],"not_checked")
        self.assertEqual(event["status"], "pending_configuration")
        self.assertEqual(event["sources_requested"], len(probe.SOURCE_NAMES))
        self.assertIsNone(event["sources_completed"])
        self.assertEqual(json.loads(out.getvalue())["status"], "pending_configuration")
        transport.assert_not_called()
