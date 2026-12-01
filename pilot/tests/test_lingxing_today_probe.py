"""Exercise today's observation scope, snapshots, and partial responses."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import assemble_reconciliation as assembly
import lingxing_openapi_probe as api
import lingxing_today_cache as cache
import lingxing_today_probe as today
from app import app
from asin_matrix import build
from operating_report_store import PublishedMatrix

CHILD = "B0CHILD001"
APP = "0123456789abcdef"
EPOCH = datetime(2026, 12, 1, 3, 59, 0, tzinfo=timezone.utc)


class TodayTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.units = 3
        self.profile = 90
        self.status = 200
        self.sleeps = []

    def provider(self, req):
        route = req.url.path
        self.calls.append(route)
        if route == api.TOKEN_PATH:
            return httpx.Response(200, json={"code": 200, "data": {"access_token": "today-token"}})
        body = json.loads(req.content)
        self.assertEqual(req.headers["Authorization"], "Bearer today-token")
        if route == api.ASIN_HOUR_PATH:
            if self.status != 200:
                return httpx.Response(self.status, json={"message": "private response"})
            self.assertEqual(body, {"sids": "42", "date_start": "2026-11-30", "date_end": "2026-11-30",
                                    "summary_field": "asin", "summary_field_value": CHILD})
            rows = [{"r_date": "02", "amount": "10.020", "volume": self.units, "order_items": 1},
                    {"r_date": "23", "amount": "0", "volume": 0, "order_items": 0}]
            total = {**rows[0], "r_date": "-1"}
            return httpx.Response(200, json={"code": 0, "data": {"list": rows, "total": total, "currency_icon": "$"}})
        self.assertEqual(route, api.SP_TARGET_HOUR_PATH)
        self.assertEqual(body, {"report_date": "2026-11-30", "campaign_ids": [11], "agg_dimension": "both_ad_target"})
        rows = [{"hour": 1, "campaign_id": 11, "profile_id": self.profile, "report_date": "2026-11-30",
                 "group_id": 12, "ad_id": 15, "targeting_id": 17, "asin": CHILD, "impressions": 30, "clicks": 2,
                 "cost": "0.50", "sales": "20.00", "orders": None, "units": 5}]
        return httpx.Response(200, json={"code": 0, "data": rows, "total": len(rows), "next_token": None})

    def snapshot(self, *, previous=None, offset=0, children=None, campaigns=None):
        step = iter(range(10))
        clock = lambda: EPOCH + timedelta(seconds=offset + next(step))
        with httpx.Client(transport=httpx.MockTransport(self.provider)) as client:
            transport = api.OpenApi(client, APP, "today-fixture", sleep=self.sleeps.append)
            return today.run(transport, 42, children or [CHILD], campaigns if campaigns is not None else {11: 90},
                             previous, clock)

    def test_repeated_observations_keep_hours_without_claiming_warehouse_eligibility(self):
        first = self.snapshot()
        previous = json.loads(json.dumps(first, default=today.decimal_json))
        self.assertEqual(first["report_date"], "2026-11-30")
        self.assertTrue(first["is_realtime"])
        self.assertFalse(first["history_eligible"])
        self.assertEqual(first["sources"]["sales"][CHILD]["latest_active_hour"], 2)
        self.assertEqual(first["sources"]["sales"][CHILD]["provider_total"]["total_orders"], 1)
        self.assertEqual(first["sources"]["sp"]["records"][0]["ad_units"], 5)
        self.assertIsNone(first["sources"]["sp"]["records"][0]["ad_orders"])
        self.units = 4
        second = self.snapshot(previous=previous, offset=300)
        self.assertEqual(second["comparison"], {"observation_interval_seconds": 300,
                                                "sales": {CHILD: "changed"}, "sp": "same"})
        with self.assertRaises(assembly.ScopeError):
            assembly.source_scope(second, 42)

    def test_shifted_profile_and_exhausted_limits_do_not_conflate_missing_with_empty(self):
        self.profile = 91
        outside = self.snapshot()
        self.assertEqual(outside["status"], "partially_observed")
        self.assertIn("超出", outside["sources"]["sp"]["reason"])
        self.status = 429
        self.calls.clear()
        limited = self.snapshot(children=[CHILD, "B0CHILD002"])
        self.assertEqual((limited["status"], limited["sources"]["sp"]["status"]),
                         ("partially_observed", "skipped"))
        self.assertEqual(self.calls, [api.TOKEN_PATH] + [api.ASIN_HOUR_PATH] * 4)
        self.assertEqual(self.sleeps, [5, 15, 45])

    def test_campaign_or_prior_scope_mismatch_is_rejected_before_requests(self):
        previous = self.snapshot()
        self.calls.clear()
        with self.assertRaisesRegex(assembly.ScopeError, "范围不一致"):
            self.snapshot(previous=previous, campaigns={11: 91})
        with self.assertRaisesRegex(assembly.ScopeError, "活动配置"):
            today.authorized_campaigns({"sp_campaign_settings": {"status": "empty_source", "source_rows": 0,
                                                                "records": []}}, [11])
        self.assertFalse(self.calls)

    def test_cli_honors_missing_configuration_without_network_or_output(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            args = ["--scope", str(base / "unknown.json"), "--listing-capture", str(base / "unknown-listing.json"),
                    "--output", str(base / "today.json")]
            with (patch.dict(os.environ, {}, clear=True), patch.object(today.httpx, "Client") as client,
                  redirect_stdout(io.StringIO()) as stdout):
                self.assertEqual(today.main(args), 2)
            self.assertEqual(json.loads(stdout.getvalue())["status"], "pending_configuration")
            client.assert_not_called()
            self.assertFalse((base / "today.json").exists())


@unittest.skipUnless(os.environ.get(cache.REDIS_ENV),"requires isolated Redis")
class TodayCacheTest(unittest.TestCase):
    def test_requested_hours_use_the_verified_scope_and_expire_after_five_minutes(self):
        children = tuple(f"B0CHILD{index:03d}" for index in range(1,7))
        spec = {"store_id":"FIXTURE-TODAY","lingxing_sid":42,"end_date":"2026-11-29",
                "parent_categories":{"B0PARENT01":"花洒"},"parents":{
            "B0PARENT01":list(children[:2]),"B0PARENT02":list(children[2:4]),"B0PARENT03":list(children[4:]),
        }}
        matrix = PublishedMatrix.model_validate(build(spec).model_dump())
        matrix._lingxing_sid = 42
        matrix._publication_sha256 = uuid4().hex
        day = EPOCH.astimezone(api.PACIFIC).date()
        key = cache.observation_key(matrix,day)
        listing = {"purpose":"source_probe","marketplace":"US","currency":"USD","timezone":api.PACIFIC.key,
                   "sid":42,"sources":{"sp_campaign_settings":{"status":"records_returned","source_rows":1,
                      "records":[{"campaign_id":11,"profile_id":90}]}}}
        calls = []

        def provider(req):
            route = req.url.path
            calls.append(route)
            if route == api.TOKEN_PATH:
                return httpx.Response(200,json={"code":200,"data":{"access_token":"fixture-secret"}})
            body = json.loads(req.content)
            if route == api.ASIN_HOUR_PATH:
                self.assertIn(body["summary_field_value"],children)
                self.assertEqual((body["sids"],body["date_start"]),("42",str(day)))
                row = {"r_date":2,"amount":"10.0250","volume":3,"order_items":1}
                if body["summary_field_value"] == children[-1]:
                    row["amount"] = None
                return httpx.Response(200,json={"code":0,"data":{"currency_icon":"$",
                    "list":[row,{"r_date":23,"amount":"0","volume":0,"order_items":0}],
                    "total":{**row,"r_date":-1}}})
            self.assertEqual(route,api.SP_TARGET_HOUR_PATH)
            row = {"hour":2,"campaign_id":11,"profile_id":90,"report_date":str(day),"group_id":12,
                   "ad_id":16,"targeting_id":17,"asin":CHILD,"impressions":30,"clicks":2,
                   "cost":"0.50","sales":"20","orders":None,"units":5}
            return httpx.Response(200,json={"code":0,"data":[row],"total":1})

        with cache.redis_client(os.environ) as redis:
            self.assertEqual(cache.refresh(redis,matrix,(APP,"example",42),listing,[11],clock=lambda:EPOCH),"waiting")
            self.assertFalse(calls)
            with (TestClient(app) as client,
                  patch("overview_today.scoped_matrix",return_value=("ready",matrix)),
                  patch("overview_today.datetime") as now):
                now.now.return_value = EPOCH
                now.fromisoformat = datetime.fromisoformat
                first = client.get("/api/v1/overview/today")
                self.assertEqual(first.json()["status"],"refreshing")
                self.assertEqual(first.headers["cache-control"],"no-store")
                self.assertEqual(redis.get(cache.PENDING_KEY),key)
                self.assertEqual(redis.get(key+":requested"),"1")
                transport = httpx.Client(transport=httpx.MockTransport(provider))
                with patch.object(cache.httpx,"Client",return_value=transport):
                    self.assertEqual(cache.refresh(redis,matrix,(APP,"example",42),listing,[11],clock=lambda:EPOCH),"observed")
                response = client.get("/api/v1/overview/today")
                report = response.json()
                self.assertEqual((report["status"],report["provisional"],report["expires_in_seconds"]),("ready",True,300))
                self.assertEqual(report["sales"],{"total_sales":None,"total_orders":6,"total_units":18})
                self.assertEqual([row["hour"] for row in report["hours"]],[2])
                self.assertEqual(report["sp"]["totals"]["spend"],"0.5000")
                self.assertIsNone(report["sp"]["totals"]["ad_orders"])
                filtered = client.get("/api/v1/overview/today?category=shower").json()
                self.assertEqual(filtered["sales"],{"total_sales":"20.0500","total_orders":2,"total_units":6})
                self.assertEqual(filtered["child_count"],2)
                self.assertNotIn("fixture-secret", response.text)
                self.assertEqual(calls,[api.TOKEN_PATH,*[api.ASIN_HOUR_PATH]*len(children),api.SP_TARGET_HOUR_PATH])
                self.assertIn(redis.ttl(key),{299,300})
                now.now.return_value += timedelta(seconds=300)
                self.assertEqual(client.get("/api/v1/overview/today").json()["status"],"refreshing")
                now.now.return_value += timedelta(hours=5)
                self.assertEqual(client.get("/api/v1/overview/today").json()["status"],"refreshing")
                self.assertNotEqual(redis.get(cache.PENDING_KEY),key)
