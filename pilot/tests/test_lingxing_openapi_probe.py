"""Contract coverage for the read-only probe without live OpenAPI credentials."""
import csv
import io
import json
import os
import re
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
