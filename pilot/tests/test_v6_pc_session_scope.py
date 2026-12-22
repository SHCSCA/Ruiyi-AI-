"""In-process PC sign-in with one browser cookie jar and no database or network."""
from http.cookiejar import CookieJar
import os
import secrets
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import jwt

import pilot_auth as auth
import v6_auth as pg


DEV = "ruiyi_pilot_session_pc_development"
HOSTED = "ruiyi_pilot_session_pc_hosted"


class PCSessionScope(unittest.TestCase):
    def setUp(self):
        # Intentionally share the signing key to check isolation even after cookie renaming.
        self.config = auth.AuthConfig(None, secrets.token_bytes(32))
        self.enterContext(patch.dict(os.environ, {pg.BACKEND_ENV: pg.BACKEND, "RUIYI_V6_PC_FAST": "1"}))
        self.enterContext(patch.object(auth, "config_from_env", return_value=self.config))
        self.enterContext(patch.object(pg, "_open", side_effect=AssertionError("database reached")))
        self.sessions = {}
        self.password = secrets.token_urlsafe(24)
        self.start = self.enterContext(patch.object(pg, "start_session", side_effect=self.start_session))
        self.lookup = self.enterContext(patch.object(pg, "current_role", side_effect=self.current_role))
        self.revoke = self.enterContext(patch.object(pg, "logout", side_effect=self.logout))
        self.jar = CookieJar()
        self.dev = self.client(18765, "development")
        self.hosted = self.client(18766, "hosted")
        self.plain = self.client(8765)

    def client(self, port, scope=None):
        app = FastAPI()
        app.middleware("http")(auth.authentication)
        app.include_router(auth.router)
        if scope is not None:
            app.state.pc_session_scope = scope
        client = self.enterContext(TestClient(app, base_url=f"http://127.0.0.1:{port}",
                                              client=("127.0.0.1", 50100)))
        client.cookies = self.jar
        return client

    def start_session(self, name, password, kind, now, end):
        if password != self.password:
            return None
        sid = secrets.token_hex(24)
        self.sessions[sid] = (name, kind, end)
        return sid

    def current_role(self, name, sid, kind, now):
        row = self.sessions.get(sid)
        return "viewer" if row and row[:2] == (name, kind) and row[2] > now else None

    def logout(self, name, sid):
        self.assertEqual(self.sessions.pop(sid)[0], name)

    def post(self, client, path, name=None):
        body = {"username": name, "password": self.password} if name else None
        return client.post(path, json=body, headers={"Origin": str(client.base_url).rstrip("/")})

    def login(self, client, username, cookie):
        reply = self.post(client, auth.LOGIN, username)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(list(reply.cookies), [cookie])
        self.assertIn("HttpOnly", reply.headers["set-cookie"])
        self.assertIn("SameSite=strict", reply.headers["set-cookie"])
        self.assertNotIn("access_token", reply.json()["data"])
        return reply.cookies[cookie]

    def user(self, client, **kwargs):
        response = client.get(auth.ME, **kwargs)
        self.assertEqual(response.status_code, 200)
        return response.json()["data"]["user"]["user_id"]

    def test_both_pc_logins_and_logouts_leave_other_sessions_intact(self):
        self.login(self.plain, "original", auth.COOKIE)
        self.assertEqual(self.dev.get(auth.ME).status_code, 401)
        self.assertEqual(self.hosted.get(auth.ME).status_code, 401)
        dev = self.login(self.dev, "developer", DEV)
        self.assertEqual(self.hosted.get(auth.ME).status_code, 401)
        self.login(self.hosted, "host-user", HOSTED)
        self.assertEqual(set(self.dev.cookies), {auth.COOKIE, DEV, HOSTED})
        self.assertEqual(self.user(self.dev), "developer")
        self.assertEqual(self.user(self.hosted), "host-user")
        self.assertEqual(self.user(self.plain), "original")
        self.assertEqual(self.post(self.dev, auth.LOGOUT).status_code, 200)
        self.assertEqual(set(self.dev.cookies), {auth.COOKIE, HOSTED})
        self.assertEqual(self.dev.get(auth.ME, headers={"Cookie": f"{DEV}={dev}"}).status_code, 401)
        self.assertEqual(self.user(self.hosted), "host-user")
        self.login(self.dev, "developer", DEV)
        self.assertEqual(self.post(self.hosted, auth.LOGOUT).status_code, 200)
        self.assertEqual(set(self.hosted.cookies), {auth.COOKIE, DEV})
        self.assertEqual(self.hosted.get(auth.ME).status_code, 401)
        self.assertEqual(self.user(self.dev), "developer")
        self.assertEqual(self.user(self.plain), "original")
        self.assertEqual(self.revoke.call_count, 2)

    def test_same_account_sign_out_revokes_only_that_entry(self):
        self.login(self.dev, "same-user", DEV)
        self.login(self.hosted, "same-user", HOSTED)
        self.assertEqual(len(self.sessions), 2)
        self.assertEqual(self.post(self.hosted, auth.LOGOUT).status_code, 200)
        self.assertEqual(len(self.sessions), 1)
        self.assertEqual(self.user(self.dev), "same-user")
        self.assertEqual(self.hosted.get(auth.ME).status_code, 401)

    def test_no_invalid_signature_cross_scope_or_legacy_fallback(self):
        plain = self.login(self.plain, "original", auth.COOKIE)
        dev = self.login(self.dev, "developer", DEV)
        hosted = self.login(self.hosted, "host-user", HOSTED)
        claims = jwt.decode(hosted, self.config.key, algorithms=[auth.ALGORITHM], audience=auth.AUDIENCE)
        wrong = jwt.encode(claims, secrets.token_bytes(32), algorithm=auth.ALGORITHM)
        for client, cookie, token in ((self.hosted, HOSTED, dev), (self.dev, DEV, hosted),
                                      (self.hosted, HOSTED, plain), (self.plain, auth.COOKIE, dev),
                                      (self.hosted, HOSTED, wrong)):
            with self.subTest(cookie=cookie):
                headers = {"Cookie": f"{cookie}={token}"}
                self.assertEqual(client.get(auth.ME, headers=headers).status_code, 401)
        self.lookup.assert_not_called()
        self.revoke.assert_not_called()

    def test_scope_is_fixed_by_app_not_origin_port_query_or_headers(self):
        self.login(self.dev, "developer", DEV)
        self.login(self.hosted, "host-user", HOSTED)
        headers = {"Host": "127.0.0.1:18766", "Origin": "http://127.0.0.1:18766",
                   "X-PC-Session-Scope": "hosted", "X-Forwarded-Port": "18766"}
        self.assertEqual(self.user(self.dev, headers=headers, params={"pc_session_scope": "hosted"}), "developer")
        self.assertEqual(self.hosted.post(auth.LOGOUT, headers={"Origin": "http://127.0.0.1:18765"}).status_code, 403)
        self.revoke.assert_not_called()
        self.login(self.plain, "original", auth.COOKIE)
        unknown = self.client(18767, "other")
        self.assertEqual(unknown.get(auth.ME).status_code, 503)
        self.start.reset_mock()
        self.assertEqual(self.post(unknown, auth.LOGIN, "tester").status_code, 503)
        self.start.assert_not_called()

    def test_bearer_keeps_precedence_and_does_not_inherit_pc_scope(self):
        dev = self.login(self.dev, "developer", DEV)
        reply = self.post(self.dev, auth.TOKEN, "api-user")
        self.assertEqual(reply.status_code, 200)
        self.assertNotIn("set-cookie", reply.headers)
        token = reply.json()["data"]["access_token"]
        claims = jwt.decode(token, self.config.key, algorithms=[auth.ALGORITHM], audience=auth.AUDIENCE)
        self.assertNotIn("pc_scope", claims)
        for client in (self.dev, self.plain, self.hosted):
            self.assertEqual(self.user(client, headers={"Authorization": "Bearer " + token}), "api-user")
        for invalid in ("invalid", dev):
            self.assertEqual(self.dev.get(auth.ME, headers={"Authorization": "Bearer " + invalid}).status_code, 401)
        self.assertEqual(self.dev.get(auth.ME, headers={"Cookie": f"{DEV}={token}"}).status_code, 401)
        self.assertEqual(self.user(self.dev), "developer")
