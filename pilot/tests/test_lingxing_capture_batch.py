"""Exercise both batch modes through the OpenAPI transport and private evidence."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from w7_legacy_http import app
import lingxing_capture_batch as batch
import lingxing_openapi_probe as api
from lingxing_sync_log import DIR_ENV

APP_ID = "0123456789abcdef"
CONFIG = dict(zip(api.OPENAPI_ENV_KEYS, (APP_ID, "mock-app-secret", "42")))
END = date(2026, 11, 29)


class BatchTest(unittest.TestCase):
    def setUp(self):
        # Model the collecting host using the existing offline HTTP fixtures.
        self.enterContext(patch("lingxing_openapi_probe.WINDOWS_CLIENT",False))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.calls, self.sleeps = [], []
        self.limited_date = self.changed_date = self.budget = None

    def provider(self, request):
        route = request.url.path
        if route == api.TOKEN_PATH:
            self.calls.append((route, {}))
            return httpx.Response(200, json={"code": 200, "data": {"access_token": "mock-token"}})
        body = json.loads(request.content)
        self.calls.append((route, body))
        self.assertEqual(request.headers["Authorization"], "Bearer mock-token")
        if route == api.PRODUCT_PERFORMANCE_PATH:
            self.assertEqual(body["summary_field"], "asin")
            self.assertIs(body["is_recently_enum"], False)
            return httpx.Response(200, json={"code": 0, "data": {"total": 0, "list": []}})
        if route == api.REPORT_PATH and body["report_date"] == self.limited_date:
            return httpx.Response(429, content=b"mock response body")
        rows = []
        if route == api.SP_CAMPAIGN_SETTINGS_PATH and self.budget is not None:
            rows.append({"campaign_id": 3, "profile_id": 5, "daily_budget": self.budget})
        if route == api.SP_SEARCH_PATH and body["report_date"] == self.changed_date:
            rows.append({"report_date": self.changed_date, "query": "mock term", "campaign_id": 1,
                         "ad_group_id": 2, "clicks": 3, "cost": "1.2500", "sales": "20.00",
                         "orders": 1, "units": 4})
        return httpx.Response(200, json={"code": 0, "total": len(rows), "data": rows})

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.provider), follow_redirects=False)

    def run_batch(self, directory, schedule, *, prior=None):
        with self.client() as transport:
            openapi = api.OpenApi(transport, APP_ID, CONFIG["LINGXING_OPENAPI_APP_SECRET"], sleep=self.sleeps.append)
            return batch.run_batch(openapi, 42, schedule, directory, prior=prior)

    def cli(self, days, *extra):
        args = ["--days", str(days), "--end-date", str(END), "--output-dir", str(self.output), *extra]
        client = self.client()
        self.addCleanup(client.close)
        with (patch.dict(os.environ, CONFIG, clear=True),
              patch.object(batch.httpx, "Client", return_value=client),
              redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr):
            result = batch.main(args)
        output = stdout.getvalue() or stderr.getvalue()
        return result, json.loads(output)

    def test_exhausted_http_limit_keeps_complete_days_and_resume_reuses_them(self):
        schedule = batch.plan(END, 14)
        first, second, *_ = schedule
        self.limited_date = str(second)
        failed = self.run_batch(self.output, schedule)
        self.assertEqual((failed["status"], failed["completed_days"]), ("incomplete", 1))
        self.assertEqual(failed["requests"], {"http_attempts": 5 + len(batch.ROLLING_SOURCES), "http_429": 4,
                                              "provider_rate_limits": 0, "transient_failures": 0, "backoff_seconds": 65})
        self.assertEqual(self.sleeps, [5, 15, 45])
        self.assertEqual(failed["days"][str(second)]["stage"], "capture")
        self.assertIn("sp_products", failed["days"][str(second)]["failed_sources"])
        self.assertEqual({body.get("report_date") for _, body in self.calls}, {None, str(first), str(second)})
        first_file = batch.evidence_path(self.output, first)
        original = first_file.read_bytes()
        self.assertFalse(batch.evidence_path(self.output, second).exists())

        self.limited_date = None
        self.calls.clear()
        resumed = self.run_batch(self.output, schedule)
        self.assertEqual((resumed["status"], resumed["completed_days"], resumed["reused_days"]), ("complete", 14, 1))
        self.assertEqual(resumed["requests"]["http_attempts"],
                         1 + 13 * len(batch.ROLLING_SOURCES) + len(batch.AD_SNAPSHOTS))
        self.assertEqual(sum(route == api.TOKEN_PATH for route, _ in self.calls), 1)
        self.assertNotIn(str(first), {body.get("report_date") for _, body in self.calls})
        self.assertEqual(len(list(self.output.glob("lingxing-sources-*.json"))), 14)
        self.assertEqual(first_file.read_bytes(), original)

    def test_exhausted_inventory_gateway_error_keeps_reports_pending(self):
        provider = self.provider

        def handler(request):
            if request.url.path == api.FBA_PATH:
                self.calls.append((request.url.path, json.loads(request.content)))
                return httpx.Response(503, content=b"private-provider-error-body")
            return provider(request)

        schedule = {END: ("fba_inventory", "sp_products")}
        with patch.object(self, "provider", side_effect=handler):
            result = self.run_batch(self.output, schedule)
        self.assertEqual((result["status"], result["completed_days"]), ("incomplete", 0))
        self.assertEqual([route for route, _ in self.calls], [api.TOKEN_PATH] + [api.FBA_PATH] * 3)
        self.assertEqual(result["requests"]["transient_failures"], 3)
        self.assertEqual(result["days"][str(END)]["failed_sources"],
                         {"fba_inventory": "领星网关暂时无法响应，HTTP 503"})
        self.assertFalse(batch.evidence_path(self.output, END).exists())

    def test_comparison_repulls_full_period_and_detects_only_changed_day(self):
        schedule = batch.plan(END, 14)
        previous = self.output / "previous"
        previous.mkdir()
        self.run_batch(previous, schedule)
        self.calls.clear()
        self.changed_date = str(END)
        code, result = self.cli(14, "--compare-dir", str(previous))
        self.assertEqual((code, result["completed_days"], result["reused_days"], result["changed_days"]),
                         (0, 14, 0, 1))
        report = batch.read_json(self.output / result["manifest"])
        self.assertEqual(report["comparison"]["compared_days"], 14)
        self.assertEqual(report["comparison"]["days"][str(END)], "changed")
        self.assertEqual(report["comparison"]["days"][min(schedule).isoformat()], "same")
        self.assertEqual(len(self.calls), 1 + 14 * len(batch.ROLLING_SOURCES) + len(batch.AD_SNAPSHOTS))

    def test_current_campaign_budget_changes_do_not_change_historical_fingerprints(self):
        schedule = batch.plan(END, 14)
        previous = self.output / "previous"
        previous.mkdir()
        self.budget = "10"
        self.run_batch(previous, schedule)
        self.budget = "20"
        code, result = self.cli(14, "--compare-dir", str(previous))
        self.assertEqual((code, result["completed_days"], result["changed_days"]), (0, 14, 0))
        old = batch.read_json(batch.evidence_path(previous, END))["sources"]["sp_campaign_settings"]
        new = batch.read_json(batch.evidence_path(self.output, END))["sources"]["sp_campaign_settings"]
        self.assertEqual((old["records"][0]["daily_budget"], new["records"][0]["daily_budget"]), ("10", "20"))

    def test_monitor_uses_latest_batch_attempt_and_distinguishes_captures_from_snapshots(self):
        statuses = self.output / "status"
        statuses.mkdir()
        schedule = list(batch.plan(END, 14))
        self.limited_date = str(schedule[1])
        with patch.object(batch, "OpenApi", side_effect=lambda *args: api.OpenApi(*args, sleep=self.sleeps.append)):
            code, _ = self.cli(14, "--status-dir", str(statuses))
        self.assertEqual(code, 1)
        # This scenario exercises a capture-only install, including on a host with a real annual index.
        env = {DIR_ENV: str(statuses), "RUIYI_ANNUAL_INDEX": str(self.output / "missing.sqlite")}
        with patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            returned = client.get("/api/v1/sync/status")
        state = returned.json()["lingxing"]
        self.assertIsNone(state["snapshot_days"])
        self.assertEqual(state["status"], "capture_history")
        failure, = state["tasks"]
        self.assertEqual((failure["status"], failure["completed_days"], failure["failure_date"], failure["failure_stage"]),
                         ("incomplete", 1, str(schedule[1]), "capture"))
        self.assertEqual(failure["pending_dates"], list(map(str, schedule[1:])))
        self.assertNotIn("sid", failure)
        self.assertNotIn("reason", failure)

        self.limited_date = None
        self.assertEqual(self.cli(14, "--status-dir", str(statuses))[0], 0)
        with patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            latest, = client.get("/api/v1/sync/status").json()["lingxing"]["tasks"]
        self.assertEqual((latest["status"], latest["completed_days"], latest["reused_days"], latest["pending_dates"]),
                         ("complete", 14, 1, []))

        latest_file = max(statuses.iterdir())
        latest_file.write_text('{"reason":"untrusted-record-text"}', encoding="utf-8")
        with patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            corrupted = client.get("/api/v1/sync/status")
        self.assertEqual(corrupted.json()["lingxing"]["tasks"],
                         [{"kind": "rolling_14d_capture", "status": "record_unavailable"}])
        self.assertNotIn("untrusted-record-text", corrupted.text)

    def test_connection_check_records_only_transport_summary_for_the_monitor(self):
        def handler(request):
            self.assertEqual((request.method,str(request.url)),("HEAD",api.API_ORIGIN+"/"))
            self.assertNotIn("Authorization",request.headers)
            self.assertEqual(request.content,b"")
            if self.limited_date:
                raise httpx.ConnectTimeout("private-transport-error",request=request)
            return httpx.Response(403,content=b"private-provider-response")

        env = {DIR_ENV: str(self.output), "RUIYI_ANNUAL_INDEX": str(self.output / "missing.sqlite")}
        with patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            for status,code,exit_code in (("connect_timeout",None,1),("reachable",403,0)):
                self.limited_date = code is None
                transport = httpx.Client(transport=httpx.MockTransport(handler),follow_redirects=False)
                with patch.object(api.httpx,"Client",return_value=transport), redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(api.main(["--check-connection"]),exit_code)
                expected = json.loads(out.getvalue())
                result = client.get("/api/v1/sync/status")
                actual = result.json()["lingxing"]
                self.assertEqual(actual["connection"],expected)
                self.assertEqual((actual["connection"]["status"],actual["connection"]["http_status"]),(status,code))
                self.assertEqual((actual["status"],actual["tasks"]),("awaiting_capture",[]))
                self.assertNotIn("private-",out.getvalue()+result.text)
            newest = max(self.output.iterdir())
            newest.write_text('{"reason":"private-untrusted-state"}',encoding="utf-8")
            broken = client.get("/api/v1/sync/status")
            self.assertEqual(broken.json()["lingxing"]["connection"]["status"],"record_unavailable")
            self.assertNotIn("private-untrusted-state",broken.text)

    def test_thirty_day_cli_writes_compatible_daily_files_and_one_snapshot(self):
        code, result = self.cli(30)
        self.assertEqual((code, result["status"], result["completed_days"]), (0, "complete", 30))
        self.assertEqual(len(list(self.output.glob("lingxing-sources-*.json"))), 30)
        report = batch.read_json(self.output / result["manifest"])
        first = min(report["days"])
        self.assertEqual(set(report["days"][first]["source_rows"]), set(batch.RECONCILIATION_SOURCES))
        last = batch.read_json(batch.evidence_path(self.output, END))
        self.assertEqual(set(last["sources"]), {*batch.RECONCILIATION_SOURCES, *batch.CURRENT_SNAPSHOTS})
        self.assertEqual(sum(route == api.LISTING_PATH for route, _ in self.calls), 1)
        self.assertEqual(sum(route == api.FBA_PATH for route, _ in self.calls), 1)
        self.assertEqual(sum(route == api.TOKEN_PATH for route, _ in self.calls), 1)
        self.calls.clear()
        code, reused = self.cli(30)
        self.assertEqual((code, reused["reused_days"], reused["requests"]["http_attempts"]), (0, 30, 0))
        self.assertFalse(self.calls)
        self.assertNotEqual(reused["manifest"], result["manifest"])

    def test_mixed_store_evidence_and_missing_credentials_avoid_network(self):
        path = batch.evidence_path(self.output, END)
        path.write_text(json.dumps({"purpose": "source_probe", "marketplace": "US", "currency": "USD",
                                    "timezone": "America/Los_Angeles", "report_date": str(END),
                                    "sid": 99, "sources": {}}), encoding="utf-8")
        code, result = self.cli(14)
        self.assertEqual(code, 1)
        self.assertIn("sid", result["reason"])
        self.assertFalse(self.calls)
        self.assertFalse(list(self.output.glob("lingxing-run-*.json")))
        with (patch.dict(os.environ, {}, clear=True), patch.object(batch.httpx, "Client") as transport,
              redirect_stdout(io.StringIO()) as stdout):
            code = batch.main(["--days", "14", "--end-date", str(END), "--output-dir", str(self.output)])
        self.assertEqual((code, json.loads(stdout.getvalue())["status"]), (2, "pending_configuration"))
        transport.assert_not_called()
