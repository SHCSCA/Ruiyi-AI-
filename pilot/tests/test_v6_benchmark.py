"""No connection or data writes. Exercise the same fixture contracts and failure gates as the CLI."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import io
import os
import unittest
from unittest.mock import MagicMock, patch

import v6_benchmark as bench
from v6_metrics import ADDITIVE, PT, validate_product
from v6_store import inspect_batch


TODAY = date(2026, 3, 10)
OBSERVED = datetime(2026, 3, 11, 12, tzinfo=PT)
SPAN = bench.Window("fixture", 1, "s", 15, "preview", "sha", TODAY, TODAY)
IDENTITY = ("1", "2", "3", "sample")


def fake_db(*rows):
    db = MagicMock()
    db.info.dbname = bench.DB
    db.info.server_version = 180001
    db.execute.return_value.fetchone.side_effect = rows
    return db


class Boundaries(unittest.TestCase):
    def test_no_service_dsn_fallback_or_unconfirmed_seed(self):
        with patch.dict(os.environ, {"RUIYI_V6_DSN": "not_a_dsn"}, clear=True):
            with self.assertRaisesRegex(bench.Rejected, "benchmark_dsn_required"):
                bench.Target.parse(bench.DB)
        for name in ("postgres", "production", "test", "db_test;foo", "test_"+"x"*60):
            with self.assertRaisesRegex(bench.Rejected, "test_database_required"):
                bench.Target.parse(name)
        with self.assertRaisesRegex(bench.Rejected, "confirmation_required"):
            bench.seed(bench.Target(bench.DB, "unused"), False)

    def test_seed_requires_matching_local_empty_database(self):
        for dsn in ("host=localhost dbname=wrong_test", "host=example.org dbname="+bench.DB,
                    "host=localhost hostaddr=192.0.2.7 dbname="+bench.DB, "dbname="+bench.DB):
            with patch.dict(os.environ, {"RUIYI_V6_BENCHMARK_DSN": dsn}, clear=True):
                with self.assertRaises(bench.Rejected):
                    bench.Target.parse(bench.DB, seed=True)
        for state, occupied in [((bench.DB, False, False), False), ((bench.DB, True, True), False),
                                ((bench.DB, False, True), True), (("prod", False, True), False)]:
            with self.assertRaises(bench.Rejected):
                bench.check_target(fake_db(state, (occupied,)), bench.DB, True)
        bench.check_target(fake_db((bench.DB, False, True), (False,)), bench.DB, True)

    @unittest.skipUnless(os.name=="posix","Unix domain socket")
    def test_private_socket_only_and_no_override(self):
        import socket,tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder, socket.socket(socket.AF_UNIX) as listener:
            path=Path(folder)/".s.PGSQL.5436"
            listener.bind(str(path))
            path.chmod(0o700)
            dsn=f"host={folder} port=5436 dbname={bench.DB}"
            with patch.dict(os.environ,{"RUIYI_V6_BENCHMARK_DSN":dsn},clear=True):
                bench.Target.parse(bench.DB,seed=True)
                db=fake_db((bench.DB,False,None),(True,),(False,))
                db.info.host,db.info.port=folder,5436
                bench.check_target(db,bench.DB,True)
                with patch.dict(os.environ,{"PGHOSTADDR":"192.0.2.3"}),self.assertRaises(bench.Rejected):
                    bench.Target.parse(bench.DB,seed=True)
                path.chmod(0o770)
                with self.assertRaises(bench.Rejected):
                    bench.Target.parse(bench.DB,seed=True)

    def test_read_only_check_repeated_for_each_session(self):
        db = fake_db((bench.DB, True, False))
        with patch.object(bench.v6_store, "connect") as connect:
            connect.return_value.__enter__.return_value = db
            with bench.Target(bench.DB, "unused").connection():
                pass
        self.assertEqual(db.execute.call_args_list[0].args[0], "SET default_transaction_read_only=on")
        with self.assertRaisesRegex(bench.Rejected, "read_mode"):
            bench.check_target(fake_db((bench.DB, False, True)), bench.DB, False)
        db.info.server_version = 170000
        with self.assertRaisesRegex(bench.Rejected, "wrong_server"):
            bench.check_target(db, bench.DB, False)

    def test_cli_never_prints_raw_exceptions_or_mutates_lane(self):
        with patch.object(bench.Target, "parse", return_value=bench.Target(bench.DB, "unused")), \
             patch.object(bench, "benchmark", side_effect=RuntimeError("do not print")), \
             patch.dict(os.environ, {"RUIYI_V6_STORE": "original"}), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(bench.main(["run", "--database", bench.DB]), 2)
            self.assertNotIn("do not print", out.getvalue())
            self.assertEqual(os.environ["RUIYI_V6_STORE"], "original")


class Fixtures(unittest.TestCase):
    def test_generated_directory_size_controls_and_ties(self):
        items = [bench.product(i) for i in range(bench.CHILDREN)]
        ids = [validate_product(row, bench.SID, "USD") for row in items]
        self.assertEqual((len({i.parent for i in ids}), len({i.child for i in ids})), (500, 2000))
        self.assertTrue(any(len(i.skus) > 1 for i in ids))
        self.assertLess(len({r["amount"] for r in items}), len(items))
        self.assertEqual([items[0][k] for k in ("amount", "spend", "acos", "tacos", "roas")], [0, 2, 1, 1, 0])
        for i in (0, 1, 100):
            self.assertTrue(all(bench.product(i, 30)[k] == items[i][k]*30 for k in ADDITIVE))

    def test_synthetic_sp_pages_match_normal_capture_gate(self):
        days = [TODAY-timedelta(days=1), TODAY]
        for endpoint, request, rows in (*bench.reports(TODAY), *bench.logs(days)):
            with self.subTest(endpoint=endpoint, variant=request.get("operate_type")):
                pages = list(bench.pages(endpoint, request, rows, OBSERVED))
                _, _, _, n, state, reasons = inspect_batch(pages, bench.SID)
                self.assertEqual(n, len(rows))
                self.assertEqual(state, "captured" if rows else "empty", reasons)
                if not rows:
                    continue
                if endpoint == bench.facts.LOG:
                    self.assertEqual(len(list(bench.facts._events(rows[0], request, "batch", 1, 1))), 1)
                else:
                    self.assertEqual(bench.facts._report(rows[0], endpoint, request)[0], TODAY)


class Results(unittest.TestCase):
    def test_nearest_rank_includes_errors_and_exact_boundary(self):
        samples = [bench.Sample(n*10**6) for n in range(1, 101)]
        result = bench.stats(samples, 95)
        self.assertEqual((result["p50_ms"], result["p95_ms"], result["max_ms"]), (50, 95, 100))
        self.assertTrue(result["within_limit"])
        self.assertFalse(bench.stats(samples, 94)["within_limit"])
        samples[-1] = bench.Sample(10**9, "missing_ad_coverage")
        self.assertFalse(bench.stats(samples, 95)["within_limit"])

    def test_independent_key_order_totals_and_amount_validation(self):
        db = MagicMock()
        db.execute.return_value = [("C2", "P2", Decimal("10.10"), 1),
                                   ("C1", None, Decimal("0"), 1),
                                   ("C3", "P1", Decimal("10.10"), 1)]
        expected = bench.expected_pages(db, SPAN)["parent"]
        self.assertEqual([row[0] for row in expected], ["parent:P1", "parent:P2", "unassigned:C1"])
        meta = dict(store="fixture", scope_id="s", release_id=15, stage="preview", manifest_sha256="sha",
                    start=str(TODAY), end=str(TODAY))
        data = dict(meta=meta, page=1, page_size=bench.PAGE, total=3, level="parent",
                    items=[dict(group_key=k, values=dict(amount=n), row_count=c) for k, n, c in expected])
        bench.check_directory(SPAN, "parent", 1, data, expected)
        data["items"][1]["values"]["amount"] = Decimal("10.11")
        with self.assertRaisesRegex(bench.Rejected, "amount_mismatch"):
            bench.check_directory(SPAN, "parent", 1, data, expected)
        data["items"][1] = data["items"][0]
        with self.assertRaisesRegex(bench.Rejected, "page_mismatch"):
            bench.check_directory(SPAN, "parent", 1, data, expected)

    def test_partial_or_empty_evidence_cannot_pass(self):
        out = dict(store_id="fixture", release_id=15, stage="preview", profile_id="1",
                   campaign_id="2", ad_group_id="3", start_date=str(TODAY), end_date=str(TODAY),
                   evidence_id="sha", status="partial", total=0,
                   coverage=[dict(day=str(TODAY), available=1, required=2)])
        with self.assertRaisesRegex(bench.Rejected, "missing_ad_coverage"):
            bench.check_ad(SPAN, "timeline", IDENTITY, out)
        out.update(status="ready", coverage=[dict(day=str(TODAY), available=2, required=2)])
        with self.assertRaisesRegex(bench.Rejected, "no_operations"):
            bench.check_ad(SPAN, "timeline", IDENTITY, out)
        out["total"] = 1
        bench.check_ad(SPAN, "timeline", IDENTITY, out)


if __name__ == "__main__":
    unittest.main()
