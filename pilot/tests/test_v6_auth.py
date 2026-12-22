"""Fail-closed account paths and optional rollback-only PostgreSQL verification."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import jwt

import authctl
import pilot_auth as auth
import v6_auth as pg
import v6_legacy as legacy


DSN = os.getenv("RUIYI_V6_INTEGRATION_DSN") or os.getenv("RUIYI_WAREHOUSE_INTEGRATION_DSN")
BASE = "https://pilot.example"
SYNTHETIC_DSN = "opaque-auth-fixture"


class AuthFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = self.root / "pilot-signing"
        self.key.write_text(secrets.token_hex(32), encoding="ascii")
        self.old = self.root / "unused.sqlite3"
        self.username = "acct-" + uuid4().hex
        self.password = secrets.token_urlsafe(24)
        self.enterContext(patch.dict(os.environ, {
            pg.BACKEND_ENV: pg.BACKEND, pg.DSN_ENV: SYNTHETIC_DSN,
            auth.DB_ENV: str(self.old), auth.KEY_ENV: "", auth.REQUIRED_ENV: "0",
            "CREDENTIALS_DIRECTORY": str(self.root), "RUIYI_V6_STORE": "",
        }))
        sqlite = self.enterContext(patch("sqlite3.connect", side_effect=AssertionError("SQLite reached")))
        self.addCleanup(sqlite.assert_not_called)
        app = FastAPI()
        app.middleware("http")(auth.authentication)
        app.include_router(auth.router)
        self.client = self.enterContext(TestClient(app, base_url=BASE))

    def login(self, path=auth.TOKEN, password=None):
        return self.client.post(path, json={"username": self.username, "password": password or self.password},
                                headers={"Origin": BASE})

    def cli_error(self, *args):
        error = io.StringIO()
        with redirect_stderr(error), self.assertRaises(SystemExit) as raised:
            authctl.main(list(args))
        self.assertEqual(raised.exception.code, 2)
        self.assertNotIn(SYNTHETIC_DSN, error.getvalue())
        self.assertNotIn(self.password, error.getvalue())


class AuthConfigTests(AuthFixture):
    def test_mandatory_and_no_fallback_to_old_file(self):
        self.assertTrue(auth.configured())
        config = auth.config_from_env()
        self.assertIsNone(config.path)
        self.assertNotIn("key=", repr(config))
        with self.assertRaises(auth.ConfigUnavailable):
            auth.connect(self.old)
        with patch.object(pg, "_open") as connect:
            self.assertEqual(self.client.get(auth.ME).status_code, 401)
            for env in ({pg.DSN_ENV: ""}, {auth.KEY_ENV: str(self.root / "missing")},
                        {pg.BACKEND_ENV: "v6_pgg"}, {pg.DSN_ENV: "", auth.DB_ENV: "", auth.KEY_ENV: ""}):
                with patch.dict(os.environ, env):
                    self.assertEqual(self.client.get(auth.ME).status_code, 503)
                    self.assertEqual(self.login().status_code, 503)
            self.cli_error("--db", str(self.old), "init")
            with patch.dict(os.environ, {pg.BACKEND_ENV: ""}):
                self.cli_error("init")
                self.cli_error("--db", str(self.old), "migrate", "--batch-id", "a"*64,
                               "--store-id", "fixture", "--sid", "1")
            connect.assert_not_called()
        self.assertFalse(self.old.exists())

    def test_database_failures_hidden_and_sqlite_unreachable(self):
        with patch.object(pg, "_open", side_effect=RuntimeError(SYNTHETIC_DSN + self.password)):
            response = self.login()
            self.assertEqual(response.status_code, 503)
            self.assertNotIn(SYNTHETIC_DSN, response.text)
            self.assertNotIn(self.password, response.text)
            self.cli_error("disable", self.username)
            self.cli_error("init")

    def test_old_tokens_rejected_before_pg_session_lookup(self):
        now = int(time.time())
        config = auth.config_from_env()
        claims = {"iss": auth.ISSUER, "aud": auth.AUDIENCE, "sub": self.username,
                  "jti": secrets.token_hex(24), "kind": "api", "iat": now, "nbf": now, "exp": now + 300}
        token = jwt.encode(claims, config.key, algorithm=auth.ALGORITHM)
        with patch.object(pg, "_open") as connect:
            response = self.client.get(auth.ME, headers={"Authorization": "Bearer " + token})
            self.assertEqual(response.status_code, 401)
            connect.assert_not_called()


@unittest.skipUnless(DSN, "requires isolated PostgreSQL test DSN")
class PostgresAuthTests(AuthFixture):
    def setUp(self):
        super().setUp()
        import v6_store

        self.db = db = v6_store.connect(DSN)
        self.addCleanup(db.close)
        self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
        self.enterContext(db.transaction(force_rollback=True))
        self.store = "auth-" + uuid4().hex
        self.sid = int.from_bytes(os.urandom(6), "big") + 1
        v6_store.install(db, self.store, self.sid)
        pg.install(db)
        pg.install(db)
        self.enterContext(patch.object(pg, "_open", side_effect=lambda: nullcontext(db)))

    def snapshot(self, *, iterations=auth.PASSWORD_ROUNDS, role="operator"):
        descriptor = {"pk": ["username"], "columns": {col: "TEXT" for col in legacy.ACCOUNT},
                      "password_algorithm": "pbkdf2_sha256", "iterations": iterations}
        salt = secrets.token_bytes(16)
        record = dict(username=self.username, role=role, salt=salt,
                      password_hash=auth.password_hash(self.password, salt), active=1, failures=2, locked_until=0)
        entries = [record, dict(record, username=self.username + "-off", active=0, failures=6,
                                locked_until=2100000000)]
        items = [legacy.convert(row, ["username"], self.store, self.sid, "pilot_user") for row in entries]
        source = legacy.Source(pg.ORIGIN, "sqlite", descriptor, len(items), lambda: items)
        excluded = legacy.Source("auth/accounts.sqlite3#pilot_session", "sqlite", {},
                                 3, disposition="excluded_sessions")
        return legacy.migrate(self.db, [source, excluded], self.store, self.sid)["batch_id"]

    def get_row(self, suffix=""):
        return self.db.execute("""SELECT role,active,failures,locked_until,password_hash FROM v6.sys_accounts
                                  WHERE username=%s""", (self.username + suffix,)).fetchone()

    def count_sessions(self):
        return self.db.execute("SELECT count(*) FROM v6.sys_account_sessions WHERE username=%s",
                               (self.username,)).fetchone()[0]

    def test_only_pinned_batch_once_no_account_rollback(self):
        batch = self.snapshot()
        args = ["migrate", "--batch-id", batch, "--store-id", self.store, "--sid", str(self.sid)]
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(authctl.main(["init"]), 0)
            self.assertEqual(authctl.main(args), 0)
        self.assertNotIn(self.username, output.getvalue())
        self.assertEqual(self.get_row()[:4], ("operator", True, 2, 0))
        self.assertEqual(self.get_row("-off")[:4], ("operator", False, 6, 2100000000))
        self.assertEqual(self.count_sessions(), 0)
        self.assertEqual(self.login().status_code, 200)
        new_password = secrets.token_urlsafe(24)
        authctl.reset_user(None, self.username, "viewer", new_password)
        authctl.disable_user(None, self.username)
        saved = self.get_row()
        self.assertEqual(pg.migrate(batch, self.store, self.sid), {"added": 0, "replayed": True, "total": 2})
        self.assertEqual(saved, self.get_row())
        self.assertFalse(saved[1])
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.login(password=new_password).status_code, 401)
        self.assertEqual(self.count_sessions(), 0)
        other = self.snapshot(role="admin")
        with self.assertRaises(pg.AccountError):
            pg.migrate(other, self.store, self.sid)
        self.assertEqual(saved, self.get_row())

    def test_existing_disabled_account_preserved_and_replay_no_resurrection(self):
        authctl.add_user(None, self.username, "viewer", secrets.token_urlsafe(24))
        authctl.disable_user(None, self.username)
        original = self.get_row()
        batch = self.snapshot()
        self.assertEqual(pg.migrate(batch, self.store, self.sid)["added"], 1)
        self.assertEqual(original, self.get_row())
        authctl.reset_user(None, self.username, "viewer", self.password)
        self.assertFalse(self.get_row()[1])
        self.db.execute("DELETE FROM v6.sys_accounts WHERE username=%s", (self.username,))
        self.assertTrue(pg.migrate(batch, self.store, self.sid)["replayed"])
        self.assertIsNone(self.get_row())

    def test_bad_scope_algorithm_and_modified_evidence_rejected(self):
        batch = self.snapshot()
        for args in ((batch, self.store, self.sid + 1), (batch, self.store + "-other", self.sid),
                     (self.snapshot(iterations=1), self.store, self.sid),
                     (self.snapshot(role="invalid"), self.store, self.sid)):
            with self.assertRaises(pg.AccountError):
                pg.migrate(*args)
        self.db.execute("""UPDATE v6.legacy_account SET role='admin' WHERE username=%s AND
                           source_id IN (SELECT source_id FROM v6.legacy_manifest WHERE batch_id=%s)""",
                        (self.username, batch))
        with self.assertRaises(pg.AccountError):
            pg.migrate(batch, self.store, self.sid)
        self.assertIsNone(self.get_row())
        self.assertIsNone(self.db.execute("SELECT 1 FROM v6.sys_account_seed WHERE batch_id=%s", (batch,)).fetchone())

    def test_api_browser_role_revocation_and_digest_only(self):
        with patch("authctl.private_password", return_value=self.password), redirect_stdout(io.StringIO()):
            self.assertEqual(authctl.main(["add", self.username, "--role", "operator"]), 0)
        browser = self.login(auth.LOGIN)
        self.assertEqual(browser.status_code, 200)
        self.assertTrue(browser.cookies.get(auth.COOKIE))
        api = self.login()
        self.assertEqual(api.status_code, 200)
        token = api.json()["data"]["access_token"]
        headers = {"Authorization": "Bearer " + token}
        self.assertEqual(self.count_sessions(), 2)
        principal = auth.principal(auth.config_from_env(), token, "api")
        self.assertEqual(principal.role, "operator")
        self.assertIsNone(auth.principal(auth.config_from_env(), token, "browser"))
        self.assertEqual(self.db.execute("""SELECT session_id FROM v6.sys_account_sessions
                            WHERE username=%s AND kind='api'""", (self.username,)).fetchone(),
                         (pg.session_digest(principal.session_id),))
        self.db.execute("UPDATE v6.sys_accounts SET role='viewer' WHERE username=%s", (self.username,))
        self.assertEqual(self.client.get(auth.ME, headers=headers).json()["data"]["user"]["role"], "viewer")
        self.assertEqual(self.client.post(auth.LOGOUT, headers={"Origin": BASE}).status_code, 200)
        self.assertEqual(self.client.get(auth.ME).status_code, 401)
        self.assertEqual(self.client.get(auth.ME, headers=headers).status_code, 200)
        self.assertEqual(self.count_sessions(), 1)
        authctl.reset_user(None, self.username, None, self.password)
        self.assertEqual(self.get_row()[0], "viewer")
        self.assertEqual(self.count_sessions(), 0)
        self.assertEqual(self.client.get(auth.ME, headers=headers).status_code, 401)
        self.assertEqual(self.login().status_code, 200)
        self.assertEqual(self.login(auth.LOGIN).status_code, 200)
        authctl.disable_user(None, self.username)
        self.assertEqual(self.count_sessions(), 0)
        self.assertEqual(self.client.get(auth.ME).status_code, 401)

    def test_failure_counter_lock_and_expiry(self):
        config = auth.config_from_env()
        authctl.add_user(None, self.username, "viewer", self.password)
        now = int(time.time()) - auth.LOCK_SECONDS
        for _ in range(auth.MAX_FAILURES):
            self.assertIsNone(auth.start_session(config, self.username, "wrong", "api", now=now))
        self.assertEqual(self.get_row()[2:4], (auth.MAX_FAILURES, now + auth.LOCK_SECONDS))
        self.assertIsNone(auth.start_session(config, self.username, self.password, "api",
                                             now=now + auth.LOCK_SECONDS - 1))
        token, _ = auth.start_session(config, self.username, self.password, "api", now=now + auth.LOCK_SECONDS)
        self.assertEqual(self.get_row()[2:4], (0, 0))
        self.db.execute("UPDATE v6.sys_account_sessions SET expires_epoch=0 WHERE username=%s", (self.username,))
        self.assertIsNone(auth.principal(config, token, "api"))
        self.assertEqual(self.login().status_code, 200)
        self.assertEqual(self.count_sessions(), 1)


if __name__ == "__main__":
    unittest.main()
