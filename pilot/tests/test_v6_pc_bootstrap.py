"""The PC shell may embed its authenticated, release-bound public read scope once."""
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timezone
import json
import os
import re
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import pilot_auth as auth
import v5_workspace as workspace
import v6_context
import v6_data_routes as data
import v6_pc_assets as assets
import v6_store


BOOT = re.compile(r'<script type="application/json" id="pilotBootData">(.*?)</script>', re.S)
CLOCK = datetime(2026, 12, 15, 7, 59, 59, 873000, tzinfo=timezone.utc)
SHOP = "GOTONOVO-US"


class Bootstrap(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, RUIYI_V6_PC_FAST="1"))
        self.enterContext(patch.object(v6_context, "enabled", return_value=True))
        self.enabled = self.enterContext(patch.object(auth, "configured", return_value=True))
        self.principal = self.enterContext(patch.object(auth, "request_principal",
            return_value=auth.Principal("boot-viewer", "viewer", "private-session-id")))
        self.ctx = dict(store_id=SHOP, first=date(2025, 12, 15), last=date(2026, 12, 14),
                        closed_through=date(2026, 12, 13), stage="preview", release_id=91,
                        sid=137, scope_id="private-scope", batches={"day": "private-batch"})
        self.trace = []
        self.cats = ["faucet", "shower"]
        self.db = MagicMock()

        @contextmanager
        def transaction():
            self.trace.append("begin")
            yield
            self.trace.append("end")

        def bound(db):
            self.assertIs(db, self.db)
            self.trace.append("current")
            return self.ctx

        def execute(sql, args=None):
            if "SET TRANSACTION" in sql:
                self.assertIn("REPEATABLE READ", sql)
                self.assertIn("READ ONLY", sql)
                self.trace.append("snapshot")
                return None
            self.assertIn("clock_timestamp()", sql)
            self.assertIn("v6.dim_parent_categories", sql)
            self.assertEqual(args, (SHOP,))
            self.trace.append("store")
            return SimpleNamespace(fetchone=lambda: (CLOCK, self.cats))

        self.db.transaction.side_effect = transaction
        self.db.execute.side_effect = execute
        self.conn = self.enterContext(patch.object(v6_store, "connect", return_value=nullcontext(self.db)))
        self.current = self.enterContext(patch.object(v6_context, "current", side_effect=bound))
        self.api_conn = self.enterContext(patch.object(data, "connect", return_value=nullcontext(self.db)))
        self.api_current = self.enterContext(patch.object(data, "current", return_value=self.ctx))
        app = FastAPI()
        app.middleware("http")(auth.authentication)
        app.add_middleware(assets.CompressPublicCode)
        app.include_router(auth.router)
        app.include_router(data.router)
        app.include_router(workspace.router)
        app.add_api_route("/pc-static/{name}", assets.asset, methods=["GET"])
        self.client = self.enterContext(TestClient(app, base_url="https://testserver"))

    def page(self, query=""):
        reply = self.client.get("/workbench" + query)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.headers["cache-control"], "no-store")
        self.assertNotIn("etag", reply.headers)
        return reply.text

    def test_one_snapshot_same_public_contract_and_pacific_clock(self):
        page = self.page("?store_id=other&release_id=88&stage=verified&role=admin&view=asin-matrix")
        self.assertEqual(self.trace, ["begin", "snapshot", "current", "store", "end"])
        self.conn.assert_called_once_with()
        self.current.assert_called_once_with(self.db)
        self.api_conn.assert_not_called()
        self.api_current.assert_not_called()
        raw, = BOOT.findall(page)
        item = json.loads(raw)
        self.assertEqual(set(item), {"version", "scope", "user"})
        self.assertEqual(item["version"], 1)
        for secret in ("private-session-id", "private-batch", "private-scope"):
            self.assertNotIn(secret, page)
        self.assertNotIn("sid", item["scope"])
        self.assertEqual(item["user"], {"user_id": "boot-viewer", "role": "viewer"})
        self.assertEqual(item["user"], self.client.get(auth.ME).json()["data"]["user"])
        self.assertEqual(item["scope"], self.client.get("/api/v1/stores?release_id=91").json()["data"])
        self.assertEqual(item["scope"]["server_time"], "2026-12-14T23:59:59-08:00")
        self.assertEqual(item["scope"]["today"], "2026-12-14")
        self.assertEqual(item["scope"]["periods"]["7d"]["end_date"], "2026-12-13")
        self.assertEqual(item["scope"]["stores"][0]["store_id"], SHOP)
        self.assertEqual(item["scope"]["stores"][0]["categories"], self.cats)
        self.assertEqual(item["scope"]["release_id"], 91)
        for key, value in {"v6-stage": "preview", "v6-release": "91", "v6-store": SHOP,
                           "server-time": item["scope"]["server_time"],
                           "pilot-today": "2026-12-14", "pilot-closed": "2026-12-13"}.items():
            self.assertIn(f'data-{key}="{value}"', page)
        self.assertLess(page.index('id="pilotBootData"'), page.index("</head>"))

    def test_only_exact_focus_pin_selects_the_first_authenticated_read(self):
        pin=1000000130
        self.current.side_effect=None
        self.current.return_value=dict(self.ctx,release_id=pin,release_kind="focus")
        with patch("v6_focus.independent",return_value=True),patch.object(data,"store_data",
                return_value=dict(release_id=pin,today="2026-12-14",server_time="2026-12-14T23:59:59-08:00")):
            page=self.page("?release_id=1000000130&store_id=untrusted&role=admin&view=overview")
            self.current.assert_called_once_with(self.db,release_id=pin)
            value=json.loads(BOOT.findall(page)[0])
            self.assertEqual(value["scope"]["release_id"],pin)
            self.assertEqual(value["user"]["role"],"viewer")
            self.assertIn('data-v6-release="1000000130" data-v6-pinned="1"',page)
            with patch.dict(os.environ,RUIYI_V6_PC_FAST="0"):
                self.assertIn('data-v6-pinned="1"',self.page("?release_id=1000000130"))

    def test_invalid_or_missing_pinned_release_never_falls_back_to_latest(self):
        from v6_metrics import InvalidEvidence
        with patch("v6_focus.independent",return_value=True):
            for bad in ("","001000000130","1","1000000000","2000000000",
                        "1000000130&release_id=1000000131","-1000000130","1.00000013e9"):
                reply=self.client.get("/workbench?release_id="+bad)
                self.assertEqual(reply.status_code,422)
                self.assertNotIn("pilotBootData",reply.text)
            self.current.assert_not_called()
            self.current.side_effect=InvalidEvidence("focus_release_unavailable")
            reply=self.client.get("/workbench?release_id=1999999999")
            self.assertEqual(reply.status_code,404)
            self.assertIn("查看最新版本",reply.text)
            self.assertNotIn("pilotBootData",reply.text)
            self.current.side_effect=None
            self.current.return_value=dict(self.ctx,release_kind="focus",release_id=1000000134)
            reply=self.client.get("/workbench?release_id=1000000130")
            self.assertEqual(reply.status_code,409)
            self.assertNotIn("pilotBootData",reply.text)

    def test_unauthenticated_redirect_and_legacy_fallback_do_not_embed_user(self):
        self.principal.return_value = None
        reply = self.client.get("/workbench", follow_redirects=False)
        self.assertEqual(reply.status_code, 303)
        self.assertTrue(reply.headers["location"].startswith("/login?"))
        self.assertEqual(reply.headers["cache-control"], "no-store")
        self.conn.assert_not_called()
        self.enabled.return_value = False
        self.assertNotIn("pilotBootData", self.page("?user_id=boot-admin&role=admin"))
        self.assertNotIn(b"pilotBootData", workspace.workbench().body)
        self.enabled.return_value = True
        self.principal.return_value = auth.Principal("boot-admin", "admin", "hidden")
        with patch.dict(os.environ, RUIYI_V6_PC_FAST="0"):
            html = self.page()
            self.assertNotIn("pilotBootData", html)
            self.assertIn('src="/v5-workbench.js"', html)
        self.db.execute.assert_not_called()

    def test_malformed_identity_or_other_deployment_never_enters_fast_scope(self):
        for user, role in (("BAD", "viewer"), ("bad<script>", "admin"), ("user", "owner"),
                           (None, "operator"), ("user", ["viewer"])):
            self.principal.return_value = SimpleNamespace(username=user, role=role)
            self.assertNotIn("pilotBootData", self.page())
        self.principal.return_value = auth.Principal("boot-test", "operator", "unused")
        for change in (dict(stage="verified"), dict(store_id="OTHER"), dict(release_id=True),
                       dict(release_id=-1), dict(release_id=2**53)):
            with patch.dict(self.ctx, change):
                page = self.page()
                self.assertNotIn("pilotBootData", page)
                self.assertNotIn("data-v6-store=", page)
        self.assertNotIn("store", self.trace)

    def test_script_escaping_and_account_switch_do_not_pollute_immutable_assets(self):
        extra = '</script><script id="fixtureTag">"</script><!--&>\u2028\u2029测试'
        self.cats.append(extra)
        first = self.page()
        raw, = BOOT.findall(first)
        self.assertNotIn('id="fixtureTag"', first)
        self.assertNotRegex(raw, "[<>&\u2028\u2029]")
        self.assertEqual(json.loads(raw)["scope"]["stores"][0]["categories"][-1], extra)
        self.principal.return_value = auth.Principal("boot-admin", "admin", "other-private-id")
        self.ctx["release_id"] = 92
        self.cats.clear()
        second = self.page()
        raw, = BOOT.findall(second)
        user = json.loads(raw)
        self.assertEqual(user["user"], {"role": "admin", "user_id": "boot-admin"})
        self.assertEqual(user["scope"]["release_id"], 92)
        self.assertNotIn("boot-viewer", second)
        self.assertNotIn("other-private-id", second)
        bundles = re.compile(r'(/pc-static/[0-9a-f]{64}\.(?:css|js))')
        files = set(bundles.findall(second))
        self.assertEqual(len(files), 2)
        self.assertEqual(files, set(bundles.findall(first)))
        for src in files:
            reply = self.client.get(src)
            self.assertEqual(reply.status_code, 200)
            self.assertIn("immutable", reply.headers["cache-control"])
            for secret in ("boot-viewer", "boot-admin", "private-session-id", "fixtureTag"):
                self.assertNotIn(secret, reply.text)
