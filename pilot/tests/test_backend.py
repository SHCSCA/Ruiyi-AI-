import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from w7_legacy_http import SAMPLE, app
from core import PostgresTestDatabase, StorageError, daily_report, import_csv, select_database


class BackendTests(unittest.TestCase):
    def test_only_explicit_postgres_selects_server(self):
        path = Path("local.sqlite")
        with patch.dict(os.environ, {"PGDATABASE": "unrelated"}, clear=True):
            self.assertEqual(select_database(path), path)
            os.environ["RUIYI_PILOT_BACKEND"] = "postgresql"
            with self.assertRaises(StorageError):
                select_database(path)
            del os.environ["PGDATABASE"]
            self.assertEqual(select_database(path).name, "ruiyi_ads_test")
            os.environ.update(RUIYI_TEST_DATABASE="test_week_1", PGDATABASE="test_week_1")
            self.assertEqual(select_database(path).name, "test_week_1")
            os.environ.update(RUIYI_TEST_DATABASE="unrelated", PGDATABASE="unrelated")
            with self.assertRaises(StorageError):
                select_database(path)
            os.environ["RUIYI_PILOT_BACKEND"] = "typo"
            with self.assertRaises(StorageError):
                select_database(path)

    def driver(self, server_db):
        class DriverError(Exception):
            pass
        driver = MagicMock()
        driver.Error = DriverError
        conn = driver.connect.return_value.__enter__.return_value
        conn.execute.return_value.fetchone.return_value = (server_db,)
        self.enterContext(patch.dict(sys.modules, psycopg=driver))
        return driver, conn

    def test_manual_ruiyi_database_requires_opt_in_and_matching_config(self):
        env = {
            "RUIYI_PILOT_BACKEND": "postgresql",
            "RUIYI_TEST_DATABASE": "ruiyi",
            "PGDATABASE": "ruiyi",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(StorageError):
                select_database(Path("unused"))
            os.environ["RUIYI_PILOT_USE_EXISTING_DATABASE"] = "1"
            self.assertEqual(select_database(Path("unused")).name, "ruiyi")
            os.environ["PGDATABASE"] = "unrelated"
            with self.assertRaises(StorageError):
                select_database(Path("unused"))

    def test_wrong_db_rejects_read_and_write_before_access(self):
        _, conn = self.driver("unexpected")
        target = PostgresTestDatabase("test_backend")
        for operation in (lambda: daily_report(target, "DEMO", "2026-11-29"),
                          lambda: import_csv(target, SAMPLE.read_bytes(), "DEMO")):
            conn.execute.reset_mock()
            with self.assertRaises(StorageError):
                operation()
            conn.execute.assert_called_once_with("SELECT pg_catalog.current_database()")

    def test_postgres_currency_conversion_and_shared_report(self):
        target = PostgresTestDatabase("test_backend")
        _, conn = self.driver(target.name)
        guard = MagicMock()
        guard.fetchone.return_value = (target.name,)
        no_match = MagicMock()
        no_match.fetchone.return_value = None
        sample = SAMPLE.read_bytes().replace(b"36.00,", b"0.0049,")
        conn.execute.side_effect = [guard, None, None, None, no_match, None, no_match, None]
        self.assertEqual(import_csv(target, sample, "DEMO")["inserted"], 2)
        inserts = [call.args for call in conn.execute.call_args_list if "INSERT INTO" in call.args[0]]
        self.assertEqual(inserts[0][1][8], Decimal("0.0049"))
        self.assertIn("public.pilot_ads_daily", inserts[0][0])
        self.assertNotIn("CREATE TABLE", " ".join(call.args[0] for call in conn.execute.call_args_list))
        conn.execute.side_effect = [guard, None, [
            ("SP", "c1", "g1", "child", 10, 2, Decimal("0.0049"), None, 4, Decimal("0.0100")),
        ]]
        totals = daily_report(target, "DEMO", "2026-11-29")["totals"]
        self.assertEqual((totals["spend_raw"], totals["acos"], totals["ad_orders"], totals["cvr"]),
                         ("0.0049", 49.0, None, None))

    def test_connection_failure_returns_sanitized_http_error(self):
        driver, _ = self.driver("unused")
        driver.connect.side_effect = driver.Error("private-diagnostics")
        with patch.dict(os.environ, {"RUIYI_PILOT_BACKEND": "postgresql"}, clear=True):
            with TestClient(app) as client:
                result = client.get("/api/daily", params={"store_id": "DEMO", "report_date": "2026-11-29"})
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("private-diagnostics", result.text)
