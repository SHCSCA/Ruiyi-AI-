"""Verify login, API JWT isolation and the effective permissions of real routes."""
from contextlib import closing
from datetime import timedelta
import os
from pathlib import Path
import secrets
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

import test_business_rules as fixture
from w7_legacy_http import app
from authctl import add_user, disable_user, initialize, reset_user
from daily_snapshot import previous_business_day
from lingxing_backfill_queue import DB_ENV as QUEUE_ENV, heartbeat
from pilot_auth import (COOKIE, DB_ENV, KEY_ENV, LOGIN, LOGOUT, MAX_FAILURES, ME, REQUIRED_ENV, TOKEN,
                        TOKEN_SECONDS, config_from_env, connect, start_session)

BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin":BASE}
TERM_API = "/api/v1/ads/search-terms"
RULES = "/api/v1/rules"
QUEUE = "/api/v1/sync/backfill"


class AuthTest(unittest.TestCase):
    def setUp(self):
        case = fixture.BusinessRulesTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.store = case.store
        self.db = case.bundle.with_name("accounts.sqlite3")
        self.key = case.bundle.with_name("auth.key")
        self.queue = case.bundle.with_name("queue.sqlite3")
        self.key.write_text(secrets.token_hex(32), encoding="ascii")
        initialize(self.db)
        self.password = secrets.token_urlsafe(24)
        for role in ("viewer","operator","admin"):
            add_user(self.db, role, role, self.password)
        os.environ.update({DB_ENV:str(self.db),KEY_ENV:str(self.key),REQUIRED_ENV:"1",QUEUE_ENV:str(self.queue)})
        self.client = self.enterContext(TestClient(app,base_url=BASE,client=("127.0.0.1",50100)))

    def login(self, role, *, path=TOKEN, password=None, headers=None):
        return self.client.post(path,json={"username":role,"password":password or self.password},headers=headers)

    def bearer(self, role):
        response = self.login(role)
        self.assertEqual(response.status_code,200)
        self.assertNotIn("set-cookie",response.headers)
        token = response.json()["data"]["access_token"]
        return {"Authorization":"Bearer " + token}

    def test_anonymous_routes_and_fail_closed_configuration(self):
        page = self.client.get("/overview?category=shower",follow_redirects=False)
        self.assertEqual(page.status_code,303)
        self.assertEqual(page.headers["location"],"/login?next=%2Foverview%3Fcategory%3Dshower")
        self.assertEqual(self.client.get(page.headers["location"]).status_code,200)
        for path in ("/api/v1/overview/summary-cards", "/api/v1/daily/export", "/api/daily", "/sample.csv",
                     "/pilot-scope.js", "/pilot-workspace.js", "/pilot-workspace.css"):
            denied = self.client.get(path)
            self.assertEqual((denied.status_code,denied.headers["cache-control"]),(401,"no-store"))
        with patch.dict(os.environ,{KEY_ENV:""}):
            self.assertEqual(self.client.get("/api/v1/stores").status_code,503)
            self.assertEqual(self.login("admin").status_code,503)
        malformed = self.login("viewer",password="credential-fixture"*30)
        self.assertEqual(malformed.status_code,422)
        self.assertNotIn("credential-fixture",malformed.text)

    def test_model_key_requires_https_admin_and_is_write_only(self):
        from model_key_store import KEY_DIRECTORY_ENV, stored_key

        key_dir = self.db.parent / "model-keys"
        key_dir.mkdir(mode=0o700)
        key = "sk-pilot-" + secrets.token_hex(12)
        path = RULES + "/model-key"
        body = {"provider":"deepseek", "key":key}
        admin = self.bearer("admin")
        operator = self.bearer("operator")
        self.assertEqual(self.client.put(path, headers=admin, json=body).status_code,403)
        with patch.dict(os.environ, {KEY_DIRECTORY_ENV:str(key_dir)}):
            with TestClient(app,base_url="https://pilot.example") as client:
                self.assertEqual(client.put(path,json=body).status_code,401)
                self.assertEqual(client.put(path,headers=operator,json=body).status_code,403)
                rejected = client.put(path,headers={**admin,"Origin":"https://elsewhere.test"},json=body)
                self.assertEqual(rejected.status_code,403)
                rejected = client.put(path,headers=admin,json={**body,"unexpected":"private"})
                self.assertEqual(rejected.status_code,400)
                self.assertNotIn(key,rejected.text)
                saved = client.put(path,headers=admin,json=body)
                self.assertEqual(saved.json()["status"],"saved")
                self.assertTrue(saved.json()["provider_key_configured"])
                self.assertNotIn(key,saved.text)
                cached = client.get(RULES,headers=admin)
                self.assertTrue(cached.json()["model_key_storage_ready"])
                self.assertNotIn(key,cached.text)
                self.assertEqual(stored_key("deepseek"),key)
                if os.name == "posix":
                    self.assertEqual((key_dir/"deepseek.key").stat().st_mode & 0o777,0o600)
                self.assertEqual(stored_key("openai"), "")

    def test_browser_samesite_logout_and_cookie_token_channel(self):
        self.assertEqual(self.login("viewer",path=LOGIN).status_code,403)
        self.assertEqual(self.login("viewer",path=LOGIN,headers={"Origin":"https://elsewhere.test"}).status_code,403)
        response = self.login("viewer",path=LOGIN,headers=ORIGIN)
        cookie = response.headers["set-cookie"]
        self.assertIn("HttpOnly",cookie)
        self.assertIn("SameSite=strict",cookie)
        self.assertNotIn("access_token",response.json()["data"])
        identity = self.client.get(ME).json()["data"]["user"]
        self.assertEqual(identity,{"user_id":"viewer","role":"viewer"})
        cookie_token = self.client.cookies.get(COOKIE)
        self.assertEqual(self.client.get(ME,headers={"Authorization":"Bearer " + cookie_token}).status_code,401)
        ask = {"query":"店铺汇总"}
        self.assertEqual(self.client.post("/api/v1/ai/mcp-chat",json=ask).status_code,403)
        self.assertEqual(self.client.post("/api/v1/ai/mcp-chat",json=ask,headers=ORIGIN).status_code,200)
        self.assertEqual(self.client.post(LOGOUT,headers=ORIGIN).status_code,200)
        self.assertEqual(self.client.get(ME,headers={"Cookie":f"{COOKIE}={cookie_token}"}).status_code,401)
        with TestClient(app,base_url="https://pilot.example") as https:
            response = https.post(LOGIN,json={"username":"viewer","password":self.password},
                                  headers={"Origin":"https://pilot.example"})
            self.assertIn("Secure",response.headers["set-cookie"])

    def test_roles_protect_operational_changes_and_allow_admin_enqueue(self):
        viewer = self.bearer("viewer")
        operator = self.bearer("operator")
        admin = self.bearer("admin")
        self.assertEqual(self.client.get(RULES,headers=viewer).status_code,200)
        self.assertFalse(self.client.get(QUEUE,headers=viewer).json()["can_enqueue"])
        for path in ("/api/import",TERM_API + "/import",TERM_API + "/enrich-xiyou",
                     TERM_API + "/mark-status","/api/v1/asins/B0CHILD001/refresh-ranks","/api/v1/daily/inspection",QUEUE):
            self.assertEqual(self.client.post(path,headers=viewer,json={}).status_code,403)
        self.assertEqual(self.client.patch("/api/v1/asins/B0CHILD001/profile",headers=viewer,json={}).status_code,403)
        self.assertEqual(self.client.post(QUEUE,headers=operator,json={}).status_code,403)
        self.assertEqual(self.client.put(RULES,headers=operator,json={}).status_code,403)
        self.assertEqual(self.client.post("/api/v1/ads/campaigns",headers=admin,json={}).status_code,403)
        sample = self.client.get("/sample-search-terms.csv",headers=viewer).content
        imported = self.client.post(TERM_API + "/import",params={"store_id":"DEMO","source":"sample"},
                                    headers={**operator,"Content-Type":"text/csv"},content=sample)
        self.assertEqual(imported.json()["rows"],7)
        response = self.client.get(RULES,headers=admin).json()
        response["rules"]["search_term_rules"]["aba_protect"] = 40000
        saved = self.client.put(RULES,params={"store_id":self.store},
                                headers={**admin,"If-Match":'"0"'},json=response["rules"])
        self.assertEqual((saved.status_code,saved.json().get("revision")),(200,1))
        heartbeat(self.queue,"ready")
        self.assertTrue(self.client.get(QUEUE,headers=admin).json()["can_enqueue"])
        day = previous_business_day() - timedelta(days=1)
        queued = self.client.post(QUEUE,headers=admin,json={"start_date":str(day),"end_date":str(day),"request_id":uuid4().hex})
        self.assertEqual((queued.status_code,queued.json().get("status")),(202,"accepted"))

    def test_tokens_expire_and_account_changes_revoke_every_session(self):
        current = self.bearer("operator")
        separate = self.bearer("operator")
        self.assertEqual(self.client.post(LOGOUT,headers=current).status_code,200)
        self.assertEqual(self.client.get(ME,headers=current).status_code,401)
        self.assertEqual(self.client.get(ME,headers=separate).status_code,200)
        expired, _ = start_session(config_from_env(),"operator",self.password,"api",now=int(time.time())-TOKEN_SECONDS-1)
        self.assertEqual(self.client.get(ME,headers={"Authorization":"Bearer " + expired}).status_code,401)
        updated = secrets.token_urlsafe(24)
        reset_user(self.db,"operator","viewer",updated)
        self.assertEqual(self.client.get(ME,headers=separate).status_code,401)
        new = self.login("operator",password=updated).json()["data"]["access_token"]
        auth = {"Authorization":"Bearer " + new}
        self.assertEqual(self.client.get(ME,headers=auth).json()["data"]["user"]["role"],"viewer")
        disable_user(self.db,"operator")
        self.assertEqual(self.client.get(ME,headers=auth).status_code,401)

    def test_failed_login_limits_and_plain_http_boundary(self):
        with closing(connect(self.db)) as db, db:
            db.execute("UPDATE pilot_user SET failures=? WHERE username='viewer'",(MAX_FAILURES-1,))
        self.assertEqual(self.login("viewer",password="the wrong fixture password").status_code,401)
        self.assertEqual(self.login("viewer").status_code,401)
        with closing(connect(self.db)) as db, db:
            db.execute("UPDATE pilot_user SET locked_until=1 WHERE username='viewer'")
        headers = self.bearer("viewer")
        with TestClient(app,base_url=BASE,client=("198.51.100.42",50100)) as outside:
            self.assertEqual(outside.get(ME,headers=headers).status_code,403)
