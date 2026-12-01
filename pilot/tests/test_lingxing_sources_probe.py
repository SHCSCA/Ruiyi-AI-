"""Exercise each approved LingXing source independently against its documented shape."""
import io
import json
import os
import sys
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


DAY = "2026-11-29"
SID = 42
PARENT = "B0PARENT01"
CHILD = "B0CHILD001"
APP = "0123456789abcdef"


class SourcesProbeTest(unittest.TestCase):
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
            return httpx.Response(200, json={"code": 0, "total": 1, "data": rows})

        report = probe.collect(self.api(handler), SID, DAY, probe.SOURCE_NAMES, clock=self.clock)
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
        self.assertEqual(result["sd_products"]["attribution_window_coverage"]["units_14d"], 1)
        self.assertEqual(result["sb_campaigns"]["spend_grain"], "campaign_only")
        self.assertNotIn("spend", result["sb_purchases"]["records"][0])
        self.assertEqual(result["sb_purchases"]["missing_campaign_rows"], 1)
        self.assertEqual(result["sb_purchases"]["child_spend_mapping"], "pending_provider_reconciliation")
        term = result["sp_search_targets"]["records"][0]
        self.assertEqual((term["target_type"], term["ad_orders"], term["ad_units"]), ("target", None, 3))
        self.assertNotIn("child_asin", term)
        self.assertEqual(result["sp_search_keywords"]["missing_order_rows"], 1)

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

    def test_missing_openapi_configuration_short_circuits_all_sources(self):
        with (patch.dict(os.environ, {}, clear=True), patch.object(probe.httpx, "Client") as transport,
              redirect_stdout(io.StringIO()) as out):
            self.assertEqual(probe.main(["--date", "2000-01-01"]), 2)
        self.assertEqual(json.loads(out.getvalue())["status"], "pending_configuration")
        transport.assert_not_called()
