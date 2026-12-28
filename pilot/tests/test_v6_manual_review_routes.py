"""PC review API, including the real app mount and auth/scope middleware.

Account lookup, PostgreSQL and the review store are fakes. No external I/O.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.errors import UndefinedTable

import pilot_auth
import v6_app
import v6_focus as focus
import v6_manual_review_routes as routes
from v6_metrics import InvalidEvidence


BASE = "https://pc.example.test"
ROOT = "/api/v2/product-review"
JOB, TOKEN = "a1"*32, "b2"*32
STATUS = ROOT + "/" + JOB
CONFIRM, CANCEL = STATUS + "/confirm", STATUS + "/cancel"
RELEASE = focus.MIN_RELEASE + 80
PARENT = sorted(focus.PARENTS)[0]
CHILD = sorted(focus.members(PARENT))[0]
NOW = datetime(2026, 12, 22, 6, 1, tzinfo=timezone.utc)  # Dec 21 in PT
TODAY = date(2026, 12, 21)
YESTERDAY = TODAY - timedelta(days=1)
FIRST = TODAY - timedelta(days=365)
CREATE = dict(release_id=RELEASE, parent_asin=PARENT, start_date=str(FIRST), end_date=str(YESTERDAY))
REQUESTS = (("POST", ROOT, CREATE), ("GET", STATUS, None), ("POST", CONFIRM, {"token": TOKEN}),
            ("POST", CANCEL, {}))


class ManualReviewAPI(unittest.TestCase):
    def setUp(self):
        # Mount the original PC router before selecting the four-parent data scope.
        # The W3/W6 applications exercise their own signed gateway in separate PG fixtures.
        app = FastAPI()
        app.middleware("http")(pilot_auth.authentication)
        v6_app.mount(app, lambda: None)
        self.enterContext(patch.dict(os.environ, {
            routes.ENV: routes.DEPLOYMENT, "RUIYI_STORAGE_BACKEND": "v6_pg",
            "RUIYI_V6_BUSINESS_SCOPE": focus.SCOPE, "RUIYI_V6_FOCUS_RELEASE": "1",
        }))
        self.account = pilot_auth.Principal("admin.test", "admin", "c"*48)
        self.enterContext(patch.object(pilot_auth, "request_principal", side_effect=lambda _: self.account))
        self.connect = self.enterContext(patch.object(routes, "connect"))
        self.db = self.connect.return_value.__enter__.return_value
        self.db.info.dbname, self.db.info.user = routes.DATABASE, routes.LOGIN
        self.db.execute.return_value.fetchone.return_value = (NOW,)
        self.ctx = dict(store_id="GOTONOVO-US", stage="preview", release_kind="focus", release_id=RELEASE,
                        sid=1, scope_id=focus.data_scope(1), first=FIRST-timedelta(days=10),
                        last=TODAY, closed_through=YESTERDAY)
        self.current = self.enterContext(patch.object(routes, "current", return_value=self.ctx))
        self.store = SimpleNamespace(
            create=Mock(return_value={"job_id": JOB, "status": "queued"}),
            get=Mock(return_value={"job_id": JOB, "status": "preview", "token": TOKEN,
                                   "spend": Decimal("15.30"), "at": NOW}),
            confirm=Mock(return_value={"job_id": JOB, "status": "confirmed"}),
            cancel=Mock(return_value={"job_id": JOB, "status": "cancelled"}))
        self.enterContext(patch.dict(sys.modules, {"v6_manual_review_store": self.store}))
        self.client = self.enterContext(TestClient(app, base_url=BASE))

    def request(self, method, path, body):
        return self.client.request(method, path, headers={"Origin": BASE}, json=body)

    def test_parent_and_single_child_requests_only_in_current_release(self):
        r = self.request("POST", ROOT, CREATE)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"job_id": JOB, "status": "queued"})
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.current.assert_called_once_with(self.db)
        self.store.create.assert_called_once_with(self.db, self.ctx, "admin.test", parent=PARENT,
                                                 child=None, first=FIRST, last=YESTERDAY)
        for n in (1, 2):
            day = TODAY - timedelta(days=n)
            payload = dict(CREATE, parent_asin=None, child_asin=CHILD, start_date=str(day), end_date=str(day))
            self.assertEqual(self.request("POST", ROOT, payload).status_code, 200)
            self.store.create.assert_called_with(self.db, self.ctx, "admin.test", parent=None,
                                                 child=CHILD, first=day, last=day)
        self.store.confirm.assert_not_called()

    def test_get_confirm_and_cancel_bind_server_side_username_and_token(self):
        result = self.client.get(STATUS)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json(), dict(job_id=JOB, status="preview", token=TOKEN,
                                             spend="15.30", at="2026-12-21T22:01:00-08:00"))
        self.store.get.assert_called_once_with(self.db, self.ctx, "admin.test", JOB)
        self.db.execute.assert_called_once_with("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        self.assertEqual(self.request("POST", CONFIRM, {"token": TOKEN}).json()["status"], "confirmed")
        self.store.confirm.assert_called_once_with(self.db, self.ctx, "admin.test", JOB, TOKEN)
        self.assertEqual(self.request("POST", CANCEL, {}).json()["status"], "cancelled")
        self.store.cancel.assert_called_once_with(self.db, self.ctx, "admin.test", JOB)

    def test_access_and_same_origin_are_required_even_without_outer_middleware(self):
        plain = FastAPI()
        plain.include_router(routes.router)
        with TestClient(plain, base_url=BASE) as client:
            for method, path, body in REQUESTS:
                self.assertEqual(client.request(method, path, json=body).status_code, 401)
        for role in (None, "viewer", "operator"):
            self.account = pilot_auth.Principal("user.test", role, "c"*48) if role else None
            for req in REQUESTS:
                self.assertEqual(self.request(*req).status_code, 403 if role else 401)
        self.account = pilot_auth.Principal("", "admin", "c"*48)
        self.assertEqual(self.client.get(STATUS).status_code, 403)
        self.connect.assert_not_called()

    def test_bearer_does_not_waive_the_post_origin_or_accept_ambiguous_origins(self):
        for method, path, body in REQUESTS:
            if method != "POST":
                continue
            for extras in ([], [("Origin", "https://external.test")],
                           [("Origin", BASE), ("Origin", "https://external.test")],
                           [("Origin", BASE), ("Sec-Fetch-Site", "cross-site")]):
                headers = [("Authorization", "Bearer test"), *extras]
                self.assertEqual(self.client.post(path, headers=headers, json=body).status_code, 403)
        self.connect.assert_not_called()

    def test_other_lanes_or_databases_cannot_use_the_gateway(self):
        for name in ("RUIYI_V6_FOCUS_RELEASE", "RUIYI_V6_BUSINESS_SCOPE", routes.ENV):
            with patch.dict(os.environ, {name: ""}):
                for req in REQUESTS:
                    self.assertEqual(self.request(*req).status_code, 403)
        self.connect.assert_not_called()
        for key, value in (("dbname", "other"), ("user", "collector")):
            with patch.object(self.db.info, key, value):
                self.assertEqual(self.client.get(STATUS).status_code, 403)
        for key, value in (("stage", "verified"), ("store_id", "different"),
                           ("release_kind", "legacy"), ("scope_id", "e"*64)):
            with patch.dict(self.ctx, {key: value}):
                self.assertEqual(self.client.get(STATUS).status_code, 403)
        self.store.get.assert_not_called()

    def test_invalid_scope_versions_dates_and_hidden_filters(self):
        for bad in (dict(parent_asin=None), dict(child_asin=CHILD), dict(parent_asin=CHILD),
                    dict(parent_asin=None, child_asin=PARENT), dict(parent_asin="ALL"),
                    dict(parent_asin=[]), dict(parent_asin="B000000000"), dict(release_id=True),
                    dict(release_id=str(RELEASE)), dict(release_id=564), dict(release_id=RELEASE-1),
                    dict(store_id="OTHER"), dict(username="other"), dict(token=TOKEN), dict(force=True),
                    dict(start_date="20261201"), dict(start_date="2026-12-21"), dict(end_date="2026-02-30"),
                    dict(start_date=str(FIRST-timedelta(days=1))), dict(end_date=str(TODAY)),
                    dict(start_date=None), dict(start_date="2026-12-18", end_date="2026-12-17")):
            with self.subTest(bad=bad):
                r = self.request("POST", ROOT, {**CREATE, **bad})
                self.assertIn(r.status_code, (403, 409, 422))
                self.assertNotIn(TOKEN, r.text)
        self.assertEqual(self.request("POST", ROOT, dict(CREATE, release_id=RELEASE-1)).status_code, 409)
        with patch.dict(self.ctx, {"closed_through": YESTERDAY-timedelta(days=1)}):
            self.assertEqual(self.request("POST", ROOT, CREATE).status_code, 422)
        with patch.dict(self.ctx, {"first": FIRST+timedelta(days=1)}):
            self.assertEqual(self.request("POST", ROOT, CREATE).status_code, 422)
        self.store.create.assert_not_called()

    def test_path_query_and_payload_never_override_verified_inputs(self):
        for method, path, body in REQUESTS:
            self.assertEqual(self.request(method, path+"?release_id="+str(RELEASE), body).status_code, 403)
        for bad in (JOB.upper(), JOB[:-1], JOB+"0", "!"*64):
            for method, path, body in REQUESTS[1:]:
                self.assertEqual(self.request(method, path.replace(JOB, bad), body).status_code, 403)
            self.assertEqual(self.request("POST", CONFIRM, {"token": bad}).status_code, 422)
        self.assertEqual(self.request("GET", STATUS, {"token": TOKEN}).status_code, 422)
        self.assertEqual(self.request("POST", CANCEL, {"token": TOKEN}).status_code, 422)
        for bad in ({}, {"token": None}, {"token": TOKEN, "child_asin": CHILD}, {"token": [TOKEN]}):
            self.assertEqual(self.request("POST", CONFIRM, bad).status_code, 422)
        self.connect.assert_not_called()

    def test_duplicate_json_keys_oversized_and_invalid_bodies(self):
        headers = {"Origin": BASE, "Content-Type": "application/json"}
        for body in ('{"token":"'+TOKEN+'","token":"'+TOKEN+'"}', "null", "[]", "{", b"\xff"):
            r = self.client.post(CONFIRM, headers=headers, content=body)
            self.assertEqual(r.status_code, 422)
            self.assertNotIn(TOKEN, r.text)
        self.assertEqual(self.client.post(CANCEL, headers=headers, content=" "*4096+"{}").status_code, 413)
        self.assertEqual(self.client.post(CANCEL, headers={"Origin": BASE}, content="{}").status_code, 415)
        self.connect.assert_not_called()

    def test_uninstalled_queue_and_business_errors_do_not_leak_details(self):
        for reason, code in (("manual_review_missing", 404), ("manual_review_changed", 409),
                             ("manual_review_expired", 409), ("manual_review_busy", 409),
                             ("manual_review_not_ready", 409), ("private-field", 503)):
            self.store.get.side_effect = InvalidEvidence(reason)
            result = self.client.get(STATUS)
            self.assertEqual(result.status_code, code)
            self.assertNotIn(reason, result.text)
        self.store.create.side_effect = UndefinedTable("private-field")
        result = self.request("POST", ROOT, CREATE)
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("private-field", result.text)
        self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0], UndefinedTable)
        with patch.dict(sys.modules, {"v6_manual_review_store": None}):
            self.assertEqual(self.client.get(STATUS).status_code, 503)
            self.assertEqual(self.client.get("/api/v2/sync/refresh").status_code, 403)

    def test_auth_verbs_are_narrow_even_when_checked_in_isolation(self):
        for path in (ROOT, STATUS, CONFIRM, CANCEL, STATUS+"/reset", ROOT+"/other"):
            for method in ("POST", "GET", "DELETE", "PATCH", "HEAD"):
                expected = any((method, path) == req[:2] for req in REQUESTS)
                self.assertEqual(pilot_auth.permitted(method, path, "admin"), expected)
                self.assertFalse(pilot_auth.permitted(method, path, "operator"))
        with patch.object(pilot_auth.v6_auth, "requested", return_value=False):
            self.assertFalse(pilot_auth.permitted("POST", ROOT, "admin"))
            self.assertFalse(pilot_auth.permitted("GET", STATUS, "admin"))

    def test_active_lookup_uses_the_current_admin_in_a_read_only_snapshot(self):
        preview = {"job_id": JOB, "state": "preview", "token": TOKEN}
        def active(db, ctx, username, asin):
            self.assertIs(db, self.db)
            self.assertIs(ctx, self.ctx)
            return preview if username == "admin.test" and asin == CHILD else {"state": "none"}
        self.store.active = Mock(side_effect=active)
        for asin, expected in ((PARENT, {"state": "none"}), (CHILD, preview)):
            result = self.client.get(ROOT + "/active/" + asin)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.headers["cache-control"], "no-store")
            self.assertEqual(result.json(), expected)
            self.store.active.assert_called_once_with(self.db, self.ctx, "admin.test", asin)
            self.db.execute.assert_called_once_with("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            self.store.active.reset_mock()
            self.db.execute.reset_mock()
        self.account = pilot_auth.Principal("second.admin", "admin", "d"*48)
        other = self.client.get(ROOT + "/active/" + CHILD)
        self.assertEqual(other.json(), {"state": "none"})
        self.store.active.assert_called_once_with(self.db, self.ctx, "second.admin", CHILD)
        for method in (self.store.create, self.store.get, self.store.confirm, self.store.cancel):
            method.assert_not_called()

    def test_active_lookup_rejects_overrides_foreign_products_and_other_roles(self):
        prefix = ROOT + "/active/"
        path = prefix + CHILD
        self.store.active = Mock(return_value={"state": "none"})
        for suffix in ("", "ALL", CHILD.lower(), CHILD[:-1], CHILD+"X", "B000000000",
                       CHILD+"/", CHILD+"/confirm", CHILD+"/cancel", JOB):
            with self.subTest(suffix=suffix):
                self.assertFalse(pilot_auth.permitted("GET", prefix + suffix, "admin"))
                self.assertFalse(focus.permits(prefix + suffix, {}))
                self.assertEqual(self.client.get(prefix + suffix).status_code, 403)
        for asin in focus.PARENTS | focus.CHILDREN:
            self.assertTrue(focus.permits(prefix + asin, {}))
            self.assertTrue(pilot_auth.permitted("GET", prefix + asin, "admin"))
        for query in ("username=second.admin", "asin="+PARENT, "job_id="+JOB,
                      "token="+TOKEN, "release_id="+str(RELEASE), "force=1&force=0"):
            self.assertEqual(self.client.get(path+"?"+query).status_code, 403)
        for payload in (b"{}", b"null", b" ", b"admin.test"):
            self.assertEqual(self.client.request("GET", path, content=payload).status_code, 422)
        for method in ("HEAD", "POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(self.client.request(method, path, headers={"Origin": BASE}).status_code, 403)
        for headers in ({"Origin":"https://external.test"}, {"Sec-Fetch-Site":"cross-site"}):
            self.assertEqual(self.client.get(path, headers=headers).status_code, 403)
        with patch.dict(os.environ, {"RUIYI_V6_FOCUS_RELEASE": ""}):
            self.assertEqual(self.client.get(path).status_code, 403)
        with patch.object(pilot_auth.v6_auth, "requested", return_value=False):
            self.assertFalse(pilot_auth.permitted("GET", path, "admin"))
        for role in (None, "operator", "viewer"):
            self.account = pilot_auth.Principal("other.user", role, "e"*48) if role else None
            self.assertEqual(self.client.get(path).status_code, 403 if role else 401)
        self.store.active.assert_not_called()
        self.connect.assert_not_called()
