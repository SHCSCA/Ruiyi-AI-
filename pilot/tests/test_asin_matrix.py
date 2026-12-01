import copy
import io
import json
import os
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app
from asin_matrix import build, main
from asin_matrix_routes import ENV_FILE
from assemble_reconciliation import PACIFIC
from lingxing_inventory_audit import build as build_inventory
from reconcile_30d import ScopeError

from test_assemble_reconciliation import CHILD, PARENT, SID
import test_assemble_reconciliation as reconciliation_fixture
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

    def test_native_ads_receipt_preserves_weighted_acos_and_incomplete_direct_sales(self):
        fixture = reconciliation_fixture.AssemblyTest()
        fixture.setUp()
        root = self.directory
        scope, stock, listing, brand, output = [root / name for name in (
            "scope.json", "ads-stock.json", "ads-listing.json", "ads-brand.csv", "ads-observed.csv")]
        scope.write_text(json.dumps(fixture.spec), encoding="utf-8")
        stock.write_text(json.dumps(fixture.payload(fixture.first, fixture.stock)), encoding="utf-8")
        listing.write_text(json.dumps(fixture.payload(fixture.first, fixture.listings)), encoding="utf-8")
        brand_fields = sorted(reconciliation_fixture.assembly.BRAND_FIELDS | {"direct_ad_sales"})
        groups = [dict(row, direct_ad_sales="1.25" if row["child_asin"] == CHILD else "0") for row in fixture.brand_csv]
        brand.write_bytes(fixture.csv_text(groups, brand_fields).encode("utf-8-sig"))
        sd_missing = fixture.scope.days[1]
        for day, sources in fixture.inputs.items():
            sp_row = sources["sp_products"]["records"][0]
            sp_row["direct_ad_sales"] = "3.5000"
            if day != sd_missing:
                sources["sd_products"]["records"][0]["direct_ad_sales"] = "0.5000"
            if day == fixture.scope.end:
                second = dict(sp_row, child_asin="B0CHILD002", spend="10.0000", ad_sales="5.0000",
                              ad_orders=4, ad_units=10, direct_ad_sales="2.5000")
                sources["sp_products"] = reconciliation_fixture.source([sp_row, second])
            day_file = root / f"lingxing-sources-{day}.json"
            day_file.write_text(json.dumps(fixture.payload(day, sources)), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as summary:
            self.assertEqual(reconciliation_fixture.assembly.main([
                "--scope", str(scope), "--captures", str(root), "--stock-capture", str(stock), "--listing-capture", str(listing),
                "--brand-allocation", str(brand), "--output", str(output), "--include-receipt",
            ]), 0)
        ads, receipt = output.read_bytes(), summary.getvalue().encode()
        matrix = build(self.spec, self.inventory, self.profit, ad_evidence=(ads, receipt))
        family = matrix.parents[0]
        overall = family.advertising
        self.assertEqual((overall.spend, overall.ad_sales, overall.acos_pct, overall.tacos_pct),
                         ("71.2800", "313.0400", "22.77", "11.86"))
        self.assertEqual((overall.ad_orders, overall.ad_units, overall.ad_order_value), (96, 224, "3.26"))
        first, second = (row.advertising for row in family.children)
        self.assertIsNone(first.direct_ad_sales)
        self.assertIsNone(first.direct_acos_pct)
        self.assertEqual((second.direct_ad_sales, second.direct_acos_pct, second.acos_pct), ("2.5000", "400.00", "200.00"))
        self.assertIsNone(matrix.parents[1].advertising.acos_pct)
        receipt_file = root / "ads-receipt.json"
        receipt_file.write_bytes(receipt)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--scope", str(scope), "--ads", str(output), "--ads-receipt", str(receipt_file),
                                   "--output", str(self.output)]), 0)
        self.assertTrue(json.loads(out.getvalue())["ads_ready"])
        with (patch.dict(os.environ, {ENV_FILE: str(self.output)}, clear=True), TestClient(app) as client,
              patch("asin_matrix_routes.datetime") as clock):
            clock.now.return_value = datetime(2026, 12, 1, 12, tzinfo=PACIFIC)
            data = client.get(URL, params={"sort_by": "acos_desc"}).json()
            self.assertEqual(data["parents"][0]["parent_asin"], PARENT)
            self.assertEqual(data["advertising_provisional_dates"], ["2026-11-28", "2026-11-29"])
        with self.assertRaisesRegex(ScopeError, "CSV 的指纹不一致"):
            build(self.spec, ad_evidence=(ads + b"\r\n", receipt))
