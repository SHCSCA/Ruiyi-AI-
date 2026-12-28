import io
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import postgres_bootstrap as pg


class TestPostgresBootstrap(unittest.TestCase):
    def test_rejects_non_test_names_before_opening_connection(self):
        invalid = ("postgres", "template1", "production", "ruiyi", "test", "test_",
                   "x_test_archive", "test_a=1", "test_未来", "test_" + "x" * 59)
        with patch.object(pg, "_psql") as runner:
            for name in invalid:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    pg.bootstrap(name)
            runner.assert_not_called()
        for name in ("team_test", "test_team", pg.DEFAULT_DATABASE):
            self.assertEqual(pg.validate_test_database(name), name)

    def test_existing_test_database_requires_no_maintenance_access(self):
        with patch.object(pg, "_psql", return_value={pg.VERIFIED}) as runner:
            report = pg.bootstrap("test_existing")
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(runner.call_args.args[:2], ("test_existing", pg.VERIFY_TABLE))
        self.assertFalse(report["created"])
        self.assertTrue(report["schema_verified"] and report["rollback_verified"])

    def test_explicit_ruiyi_database_never_falls_back_to_creation(self):
        with patch.object(pg, "_psql", return_value={pg.VERIFIED}) as runner:
            self.assertFalse(pg.bootstrap("ruiyi", existing_only=True)["created"])
            self.assertEqual(runner.call_args.args[:2], ("ruiyi", pg.VERIFY_TABLE))
        with patch.object(pg, "_psql", side_effect=pg.ConnectionFailure) as runner:
            with self.assertRaises(pg.ConnectionFailure):
                pg.bootstrap("ruiyi", existing_only=True)
            self.assertEqual(runner.call_count, 1)
        with self.assertRaises(ValueError):
            pg.bootstrap("production", existing_only=True)

    def test_missing_database_and_concurrent_creation(self):
        for marker in (pg.CREATED, pg.REUSED):
            with self.subTest(marker=marker), patch.object(
                pg, "_psql", side_effect=[pg.ConnectionFailure(), {marker}, {pg.VERIFIED}]
            ) as runner:
                report = pg.bootstrap()
                self.assertEqual(report["created"], marker == pg.CREATED)
                self.assertEqual([c.args[0] for c in runner.call_args_list],
                                 [pg.DEFAULT_DATABASE, "postgres", pg.DEFAULT_DATABASE])
                self.assertEqual(runner.call_args_list[1].args[2], {"target_db": pg.DEFAULT_DATABASE})

    def test_requires_positive_verification(self):
        with patch.object(pg, "_psql", return_value=set()), self.assertRaises(pg.BootstrapError):
            pg.bootstrap()
        with patch.object(pg, "_psql", side_effect=pg.BootstrapError("failure")) as runner:
            with self.assertRaises(pg.BootstrapError):
                pg.bootstrap()
            self.assertEqual(runner.call_count, 1)

    def test_external_errors_do_not_expose_connection_information(self):
        result = subprocess.CompletedProcess([], 2, "", "secret from a supplied connection setting")
        with patch.object(subprocess, "run", return_value=result) as run:
            with self.assertRaises(pg.ConnectionFailure) as failure:
                pg._psql("test_x", pg.VERIFY_TABLE, {"probe_id": "p"})
        self.assertNotIn("secret", str(failure.exception))
        args = run.call_args.args[0]
        self.assertIn("-X", args)
        self.assertIn("--no-password", args)
        self.assertIn("--dbname=test_x", args)
        self.assertIn("--set=expected_db=test_x", args)

    def test_target_env_and_cli_precedence(self):
        with patch.dict(os.environ, {"RUIYI_TEST_DATABASE": "test_env", "PGDATABASE": "production"}):
            for argv, expected, existing_only in (
                ([], "test_env", False),
                (["--database", "test_cli"], "test_cli", False),
                (["--database", "ruiyi", "--existing-only"], "ruiyi", True),
            ):
                with patch.object(sys, "argv", ["bootstrap", *argv]), redirect_stdout(io.StringIO()):
                    with patch.object(pg, "bootstrap", return_value={}) as run:
                        self.assertEqual(pg.main(), 0)
                        run.assert_called_once_with(expected, existing_only=existing_only)


@unittest.skipUnless(os.environ.get("RUIYI_PG_INTEGRATION") == "1",
                     "set RUIYI_PG_INTEGRATION=1 for an isolated local cluster")
class TestIsolatedPostgres(unittest.TestCase):
    def test_create_concurrently_verify_rollback_and_reuse(self):
        for program in ("pg_ctl", "initdb", "psql"):
            self.assertIsNotNone(shutil.which(program), f"{program} is required in PATH")
        with tempfile.TemporaryDirectory(prefix="ruiyi_pg_") as folder:
            data = str(Path(folder) / "cluster")
            log = str(Path(folder) / "postgres.log")
            with socket.socket() as port_probe:
                port_probe.bind(("127.0.0.1", 0))
                port = port_probe.getsockname()[1]
            temporary_password = secrets.token_urlsafe(32)
            env = {"PATH": os.environ["PATH"], "LC_ALL": "C", "PGHOST": "127.0.0.1",
                   "PGPORT": str(port), "PGUSER": "pilot_test_admin", "PGDATABASE": "production",
                   "PGPASSWORD": temporary_password}
            with patch.dict(os.environ, env, clear=True):
                with tempfile.NamedTemporaryFile(mode="w", dir=folder) as pwfile:
                    pwfile.write(temporary_password + "\n")
                    pwfile.flush()
                    subprocess.run(["initdb", "-D", data, "-U", env["PGUSER"], "--auth=scram-sha-256",
                                    f"--pwfile={pwfile.name}", "--no-locale", "--encoding=UTF8"],
                                   check=True, capture_output=True)
                subprocess.run(["pg_ctl", "-D", data, "-l", log, "-o",
                                f"-c unix_socket_directories='' -h 127.0.0.1 -p {port}", "-w", "start"],
                               check=True, capture_output=True)
                try:
                    with ThreadPoolExecutor(max_workers=2) as executor:
                        reports = list(executor.map(pg.bootstrap, [pg.DEFAULT_DATABASE] * 2))
                    self.assertEqual(sorted(r["created"] for r in reports), [False, True])
                    pg._psql(pg.DEFAULT_DATABASE, """
                        INSERT INTO public.pilot_ads_daily VALUES
                            ('fixture', '2000-01-02', 'SP', 'c','g','a',2,1,2.3456,0,0,0);
                    """, {})
                    self.assertFalse(pg.bootstrap()["created"])
                    rows = pg._psql(pg.DEFAULT_DATABASE,
                                    "SELECT store_id || ':' || spend FROM public.pilot_ads_daily;", {})
                    self.assertEqual(rows, {"fixture:2.3456"})
                    with self.assertRaises(pg.BootstrapError):
                        pg._psql("postgres", pg.VERIFY_TABLE,
                                 {"probe_id": "p", "expected_db": pg.DEFAULT_DATABASE})
                    maintenance = pg._psql("postgres",
                                           "SELECT to_regclass('public.pilot_ads_daily') IS NULL;", {})
                    self.assertEqual(maintenance, {"t"})
                finally:
                    subprocess.run(["pg_ctl", "-D", data, "-m", "fast", "-w", "stop"],
                                   check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()
