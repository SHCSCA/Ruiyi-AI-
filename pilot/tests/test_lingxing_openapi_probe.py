"""Contract coverage for the read-only probe without live OpenAPI credentials."""
import csv
import io
import json
import os
import re
import ssl
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lingxing_openapi_probe as probe
from core import daily_report, import_csv


DAY = "2026-11-29"
APP_ID = "0123456789abcdef"
TIMESTAMP = 1795852800
TOKEN = "fake-token"
SIGN = "SJniaLZkvhX4JZjWdBy6e+KSafKzNezNSVdl1hAzk4M3ciLgYakkxZHNnCfqFj7U"
ROW = {
    "ad_id": 7, "campaign_id": 5, "ad_group_id": 6, "asin": "B0TEST1234",
    "report_date": DAY, "impressions": 100, "clicks": 4, "cost": "1.0001",
    "orders": 1, "units": 3, "sales": "18.4321", "orders_7d": 1,
}


class OpenApiProbeTest(unittest.TestCase):
    def setUp(self):
        # Model the collecting host using the existing offline HTTP fixtures.
        self.enterContext(patch("lingxing_openapi_probe.WINDOWS_CLIENT",False))
    def client(self, handler, **options):
        client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
        self.addCleanup(client.close)
        return probe.OpenApi(client, APP_ID, "example-app-secret", clock=lambda: TIMESTAMP, **options)

    def provider(self, replies):
        def handler(request):
            self.assertEqual(request.url.host, "openapi.lingxing.com")
            if request.url.path == probe.TOKEN_PATH:
                self.assertTrue(request.headers["Content-Type"].startswith("multipart/form-data;"))
                self.assertIn(b'name="appId"', request.content)
                self.assertIn(b'name="appSecret"', request.content)
                return httpx.Response(200, json={"code": "200", "data": {"access_token": TOKEN}})
            self.assertEqual(request.url.path, probe.REPORT_PATH)
            self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)
            self.assertEqual(request.headers["X-API-VERSION"], "2")
            self.assertEqual(set(request.url.params), {"app_key", "timestamp", "sign"})
            body = json.loads(request.content)
            self.assertEqual((body["sid"], body["report_date"], body["show_detail"]), (42, DAY, 1))
            signature = probe.signature({**body, "app_key": APP_ID,
                                         "access_token": TOKEN, "timestamp": TIMESTAMP}, APP_ID)
            self.assertEqual(request.url.params["sign"], signature)
            cursor, response = next(replies)
            self.assertEqual(body.get("next_token"), cursor)
            if cursor is None:
                self.assertEqual(signature, SIGN)
            return httpx.Response(200, json=response)
        return handler

    def test_cursor_auth_signature_and_pilot_round_trip(self):
        replies = iter([
            (None, {"code": 0, "total": 2, "next_token": "opaque-cursor", "data": [ROW]}),
            ("opaque-cursor", {"code": 0, "total": 2, "data": [
                dict(ROW, ad_id=8, orders=None, units=2, cost="2.0003")]})
        ])
        rows = self.client(self.provider(replies)).product_rows(42, DAY)
        groups, coverage = probe.report_groups(rows, DAY)
        self.assertEqual(len(groups), 1)
        self.assertEqual(coverage["orders_7d"], 2)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "daily.csv"
            probe.write_private_csv(out, "OPENAPI-CHECK", groups)
            record = next(csv.DictReader(io.StringIO(out.read_text(encoding="utf-8-sig"))))
            self.assertEqual((record["spend"], record["ad_orders"], record["ad_units"]),
                             ("3.0004", "", "5"))
            sqlite = Path(tmp) / "pilot.sqlite3"
            self.assertEqual(import_csv(sqlite, out.read_bytes(), "OPENAPI-CHECK")["inserted"], 1)
            self.assertEqual(import_csv(sqlite, out.read_bytes(), "OPENAPI-CHECK")["unchanged"], 1)
            total = daily_report(sqlite, "OPENAPI-CHECK", DAY)["totals"]
            self.assertEqual((total["spend_raw"], total["ad_orders"], total["ad_units"]),
                             ("3.0004", None, 5))
            with self.assertRaises(FileExistsError):
                probe.write_private_csv(out, "OPENAPI-CHECK", {})
            self.assertEqual(next(csv.DictReader(io.StringIO(out.read_text(encoding="utf-8-sig")))), record)

    def test_us_store_mode_uses_documented_get_and_private_sid_output(self):
        secret = "example-app-secret"
        requests = []

        def handler(request):
            requests.append(request.method)
            self.assertEqual(request.url.host, "openapi.lingxing.com")
            if request.url.path == probe.TOKEN_PATH:
                self.assertIn(secret.encode(), request.content)
                return httpx.Response(200, json={"code":200,"data":{"access_token":TOKEN}})
            self.assertEqual((request.method,request.url.path),("GET",probe.SELLER_LIST_PATH))
            self.assertEqual(request.content,b"")
            self.assertEqual(request.headers["Authorization"],"Bearer "+TOKEN)
            self.assertEqual(set(request.url.params),{"app_key","timestamp","sign"})
            expected = probe.signature({"app_key":APP_ID,"timestamp":int(request.url.params["timestamp"]),
                                        "access_token":TOKEN},APP_ID)
            self.assertEqual(request.url.params["sign"],expected)
            return httpx.Response(200,json={"code":0,"total":0,"data":[
                {"sid":31,"country":"美国","status":1,"has_ads_setting":1,"name":"US fixture","seller_id":"private"},
                {"sid":32,"country":"United States","status":2,"has_ads_setting":1,"name":"Inactive fixture"},
                {"sid":33,"country":"加拿大","status":1,"has_ads_setting":1,"name":"CA fixture"},
            ]})

        transport = httpx.Client(transport=httpx.MockTransport(handler),follow_redirects=False)
        with (tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,dict(zip(probe.OPENAPI_ENV_KEYS,(APP_ID,secret))),clear=True),
              patch.object(probe.httpx,"Client",return_value=transport), redirect_stdout(io.StringIO()) as out):
            path = Path(tmp)/"us-stores.json"
            self.assertEqual(probe.main(["--list-us-stores","--output",str(path)]),0)
            self.assertEqual(json.loads(out.getvalue()),{"status":"verified","us_stores":2,"active_ad_stores":1,
                                                          "private_output_written":True})
            record = json.loads(path.read_bytes())
            self.assertEqual(record["stores"][0],{"sid":31,"name":"US fixture","marketplace":"US",
                                                  "status":1,"advertising_authorized":True})
            self.assertEqual([row["sid"] for row in record["stores"]],[31,32])
        self.assertEqual(requests,["POST","GET"])

    def test_us_store_discovery_does_not_require_a_configured_sid(self):
        with (patch.dict(os.environ,{},clear=True),patch.object(probe.httpx,"Client") as transport,
              redirect_stdout(io.StringIO()) as out):
            self.assertEqual(probe.main(["--list-us-stores"]),2)
        self.assertEqual(json.loads(out.getvalue())["missing"],list(probe.OPENAPI_ENV_KEYS[:2]))
        transport.assert_not_called()
        row = {"sid":31,"country":"美国","status":1,"has_ads_setting":1,"name":"US fixture"}
        with self.assertRaisesRegex(probe.ProbeError,"SID"):
            probe.us_sellers([row,row])

    def test_incomplete_and_repeated_cursor_fail(self):
        scenarios = [
            ([(None, {"code": 0, "total": 2, "data": [ROW]})], "明细行数不完整"),
            ([(None, {"code": 0, "total": 3, "next_token": "same", "data": [ROW]}),
              ("same", {"code": 0, "total": 3, "next_token": "same", "data": [dict(ROW, ad_id=8)]})],
             "重复游标"),
        ]
        for replies, error in scenarios:
            with self.subTest(error=error), self.assertRaisesRegex(probe.ProbeError, error):
                self.client(self.provider(iter(replies))).product_rows(42, DAY)

    def test_retry_only_provider_rate_limit(self):
        responses = iter([(None, {"code": probe.RATE_LIMIT, "message": TOKEN}),
                          (None, {"code": 0, "total": 0, "data": []})])
        sleeps = []
        rows = self.client(self.provider(responses), sleep=sleeps.append).product_rows(42, DAY)
        self.assertEqual((rows, sleeps), ([], [5]))
        denied = iter([(None, {"code": 3000001, "message": TOKEN})])
        with self.assertRaises(probe.ProbeError) as failure:
            self.client(self.provider(denied), sleep=sleeps.append).product_rows(42, DAY)
        self.assertNotIn(TOKEN, str(failure.exception))
        self.assertEqual(sleeps, [5])

    def test_product_performance_rate_limit_code_is_route_specific(self):
        attempts, sleeps = [], []

        def handler(request):
            attempts.append(request.url.path)
            if len(attempts) == 1 or request.url.path == probe.FBA_PATH:
                return httpx.Response(200, json={"code": 103, "message": "请勿频繁请求"})
            return httpx.Response(200, json={"code": 0, "data": {"total": 0, "list": []}})

        api = self.client(handler, sleep=sleeps.append)
        self.assertEqual(api.offset_rows(TOKEN, probe.PRODUCT_PERFORMANCE_PATH, {"sid": "42"}), [])
        with self.assertRaisesRegex(probe.ProbeError, "103"):
            api.offset_rows(TOKEN, probe.FBA_PATH, {"sid": "42"})
        self.assertEqual(attempts, [probe.PRODUCT_PERFORMANCE_PATH, probe.PRODUCT_PERFORMANCE_PATH, probe.FBA_PATH])
        self.assertEqual(sleeps, [5])

    def test_transient_auth_and_ad_failures_retry_with_fresh_signatures(self):
        replies = iter([
            httpx.ConnectTimeout("fixture timeout"),
            httpx.Response(200, json={"code": 200, "data": {"access_token": TOKEN}}),
            httpx.ReadTimeout("fixture timeout"),
            httpx.Response(503, content=b"fixture gateway body"),
            httpx.Response(200, json={"code": 0, "total": 1, "data": [ROW]}),
        ])
        routes, timestamps, signatures, sleeps = [], [], [], []

        def handler(request):
            routes.append(request.url.path)
            if request.url.path == probe.REPORT_PATH:
                self.assertEqual(json.loads(request.content)["report_date"], DAY)
                timestamps.append(int(request.url.params["timestamp"]))
                signatures.append(request.url.params["sign"])
            reply = next(replies)
            if isinstance(reply, httpx.RequestError):
                raise reply
            return reply

        api = self.client(handler, sleep=sleeps.append)
        api.clock = iter(range(TIMESTAMP, TIMESTAMP + 3)).__next__
        self.assertEqual(api.product_rows(42, DAY), [ROW])
        self.assertEqual(routes, [probe.TOKEN_PATH] * 2 + [probe.REPORT_PATH] * 3)
        self.assertEqual(timestamps, list(range(TIMESTAMP, TIMESTAMP + 3)))
        self.assertEqual(len(set(signatures)), 3)
        self.assertEqual(sleeps, [1, 1, 3])
        self.assertEqual((api.request_stats["http_attempts"], api.request_stats["transient_failures"],
                          api.request_stats["backoff_seconds"]), (5, 3, 5))

    def test_inventory_retry_budget_and_permanent_http_rejection(self):
        cases = ((503, probe.TransientRequestError, 3, [1, 3]), (403, probe.ProbeError, 1, []))
        for status, error_type, tries, expected_delays in cases:
            calls, sleeps = [], []

            def handler(request):
                calls.append((request.url.path, json.loads(request.content)))
                return httpx.Response(status, content=b"private-provider-error-body")

            with self.subTest(status=status), self.assertRaises(error_type) as failed:
                self.client(handler, sleep=sleeps.append).offset_rows(TOKEN, probe.FBA_PATH, {"sid": "42"})
            self.assertEqual(calls, [(probe.FBA_PATH, {"sid": "42", "offset": 0, "length": 100})] * tries)
            self.assertEqual(sleeps, expected_delays)
            self.assertNotIn("private-provider-error-body", str(failed.exception))

    def test_certificate_error_is_reported_without_retrying(self):
        sleeps = []

        def handler(request):
            raise httpx.ConnectError("private-response-detail", request=request) from ssl.SSLCertVerificationError()

        api = self.client(handler, sleep=sleeps.append)
        with self.assertRaisesRegex(probe.ProbeError, "证书校验失败"):
            api.authenticate()
        self.assertEqual((api.request_stats["http_attempts"], sleeps), (1, []))

    def test_format_scope_and_coverage_are_checked(self):
        for response in ([dict(ROW, report_date="2026-11-30")], [ROW, ROW],
                         [dict(ROW, units=None)], [dict(ROW, cost="1.11111")]):
            with self.subTest(response=response), self.assertRaises(probe.ProbeError):
                probe.report_groups(response, DAY)
        self.assertEqual(probe.money(Decimal("1E-4"), "cost"), Decimal("0.0001"))

    def test_missing_configuration_has_no_network_side_effects(self):
        with (patch.dict(os.environ, {}, clear=True),
              patch.object(probe.httpx, "Client") as transport, redirect_stdout(io.StringIO()) as out):
            status = probe.main(["--date", "2000-01-01"])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(out.getvalue())["status"], "pending_configuration")
        transport.assert_not_called()
