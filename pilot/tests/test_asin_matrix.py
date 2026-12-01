import copy
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app
from asin_matrix import build, main
from asin_matrix_routes import ENV_FILE
from lingxing_inventory_audit import build as build_inventory
from reconcile_30d import ScopeError

from test_assemble_reconciliation import CHILD, PARENT, SID
import test_lingxing_inventory_audit as inventory_fixture

URL = "/api/v1/ads/parent-matrix"


class MatrixEvidenceTest(unittest.TestCase):
    def setUp(self):
        fixture = inventory_fixture.InventoryAuditTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.spec, self.directory = fixture.spec, fixture.root
        self.spec["parent_categories"] = {PARENT: "花洒", "B0PARENT02": "水龙头"}
        self.inventory = build_inventory(self.spec, self.directory)
        self.profit = {
            "purpose": "lingxing_settlement_profit_audit", "sid": SID, "timezone": "America/Los_Angeles",
            "store_id": self.spec["store_id"], "inventory_date": self.spec["inventory_date"], "currency": "USD",
            "date_basis": "settlement_date", "order_status": "Disbursed", "source_rows": [{"msku": "private-fixture-MSKU"}],
            "source_sha256": {"stock": self.inventory["source_sha256"]["stock"]},
            "windows": [{"start_date": first, "end_date": last} for first, last in
                        (("2026-09-01", "2026-09-30"), ("2026-10-01", "2026-10-30"), ("2026-10-31", "2026-11-29"))],
            "children": {child: {"parent_asin": row["parent_asin"], "fba_available": str(row["fba_available"]),
                                "grossProfit": "17.1001", "profit_ready": True, "profit_blockers": []}
                         for child, row in self.inventory["children"].items()},
        }
        self.profit["children"]["B0CHILD002"]["grossProfit"] = "-3.0002"
        self.profit["children"]["B0CHILD003"].update(profit_ready=False, grossProfit="999999.1234",
                                                     profit_blockers=["missing_cgUnitPrice"])
        self.output = self.directory / "matrix.json"

    def test_command_and_api_show_native_settlement_period_and_hide_incomplete_amounts(self):
        paths = {name: self.directory / f"{name}.json" for name in ("scope", "inventory", "profit")}
        for name, data in (("scope", self.spec), ("inventory", self.inventory), ("profit", self.profit)):
            paths[name].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        args = [value for name, path in paths.items() for value in (f"--{name}", str(path))]
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([*args, "--output", str(self.output)]), 0)
        self.assertEqual(json.loads(out.getvalue())["profit_ready_children"], 5)
        with patch.dict(os.environ, {ENV_FILE: str(self.output)}, clear=True), TestClient(app) as client:
            report = client.get(URL)
            self.assertEqual(report.status_code, 200)
            self.assertEqual(report.headers["cache-control"], "no-store")
            payload = report.json()
            self.assertEqual((payload["settlement"]["start_date"], payload["sales_start_date"]),
                             ("2026-09-01", "2026-10-31"))
            family = client.get(URL, params={"search": CHILD.lower(), "category": "花洒"}).json()["parents"]
            parent, = family
            self.assertEqual((parent["parent_asin"], parent["settlement_gross_profit"], len(parent["children"])),
                             (PARENT, "14.0999", 2))
            incomplete = next(row for row in payload["parents"] if row["parent_asin"] == "B0PARENT02")
            self.assertIsNone(incomplete["settlement_gross_profit"])
            self.assertEqual(incomplete["children"][0]["profit_blockers"], ["missing_cgUnitPrice"])
            self.assertIsNone(incomplete["children"][0]["settlement_gross_profit"])
            self.assertEqual(incomplete["dos_days"], 2)
            self.assertEqual(client.get(URL, params={"store_id": "wrong-store"}).json()["status"], "store_unavailable")
            self.assertEqual(client.get(URL, params={"start_date":"2026-11-01", "end_date":"2026-11-29"}).json()["status"],
                             "range_unavailable")
        self.assertNotIn("999999.1234", report.text)
        self.assertNotIn("private-fixture-MSKU", report.text)

    def test_conflicting_separate_inventory_snapshot_withholds_profit_but_preserves_proven_dos(self):
        profit = copy.deepcopy(self.profit)
        profit["source_sha256"]["stock"] = "a" * 64
        matrix = build(self.spec, self.inventory, profit)
        child = matrix.parents[0].children[0]
        self.assertEqual((child.child_asin, child.dos_days, child.profit_ready), (CHILD, 15, False))
        self.assertIn("inventory_snapshot_mismatch", child.profit_blockers)
        self.assertIsNone(matrix.parents[0].settlement_gross_profit)
        invalid = copy.deepcopy(self.inventory)
        invalid["children"][CHILD]["parent_asin"] = "B0PARENT02"
        with self.assertRaisesRegex(ScopeError, "父子 ASIN"):
            build(self.spec, invalid, self.profit)

    def test_http_pending_and_invalid_money_never_get_exposed(self):
        with patch.dict(os.environ, {ENV_FILE: str(self.output)}, clear=True), TestClient(app) as client:
            self.assertEqual(client.get("/asin-matrix").status_code, 200)
            self.assertEqual(client.get(URL).json(), {"status": "awaiting_data", "parents": []})
            report = build(self.spec, self.inventory, self.profit).model_dump(mode="json")
            report["parents"][0]["children"][0]["profit_ready"] = False
            self.output.write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(client.get(URL).json(), {"status": "data_unavailable", "parents": []})
