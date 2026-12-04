"""Check the capture-to-CSV-to-reconciliation path with 30 complete fixture days."""
import copy
import csv
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import assemble_reconciliation as assembly
from reconcile_30d import AD_CLICKS, PERIOD_FIELDS, Scope, ScopeError, main as reconcile_main, make_report, read_report


PARENT = "B0PARENT01"
CHILD = "B0CHILD001"
SID = 42
SPEC = {
    "lingxing_sid": SID, "store_id": "US-VALIDATION", "end_date": "2026-11-29",
    "inventory_date": "2026-11-30",
    "parents": {
        PARENT: [CHILD, "B0CHILD002"], "B0PARENT02": ["B0CHILD003", "B0CHILD004"],
        "B0PARENT03": ["B0CHILD005", "B0CHILD006"],
    },
}


def source(rows, **extra):
    return {"status": "records_returned" if rows else "empty_source",
            "source_rows": len(rows), "records": rows, **extra}


class AssemblyTest(unittest.TestCase):
    def setUp(self):
        self.spec = copy.deepcopy(SPEC)
        self.scope = Scope.from_json(self.spec)
        self.first = self.scope.start
        self.inputs = {}
        self.brand_csv = [{"sid": str(SID), "report_date": str(self.first), "child_asin": child,
                           "currency": "USD", "spend": "0", "ad_sales": "0", "ad_orders": "0", "ad_units": "0"}
                          for child in self.scope.parent_by_child]
        self.brand_csv[0].update(spend="1.2500", ad_sales="8.0100", ad_orders="2", ad_units="4")
        campaign = dict(report_date=str(self.first), spend="1.2500", ad_sales="8.0100", ad_orders=2, ad_units=4)
        for day in self.scope.days:
            ad = {"report_date": str(day), "campaign_id": "80", "ad_group_id": "41", "child_asin": CHILD,
                  "ad_type": "SP", "spend": "2.0001", "ad_sales": "9.0001", "ad_orders": 1, "ad_units": 3}
            sd = dict(ad, ad_type="SD", spend="0.0009", ad_sales="1.0009", ad_orders=2, ad_units=4)
            self.inputs[day] = {
                "sales_amount": source([{"child_asin": child, "value": "10.0201"}
                                        for child in self.scope.parent_by_child]),
                "sp_products": source([ad]), "sd_products": source([sd]),
                "sb_campaigns": source([campaign] if day == self.first else []), "sb_purchases": source([]),
            }
        self.listings = {"listing": source([{"child_asin": child, "parent_asin": parent}
                                         for child, parent in self.scope.parent_by_child.items()])}
        self.stock = {"fba_inventory": source([{"child_asin": child, "scope": "selected_store",
                                             "afn_fulfillable_quantity": 3, "seller_sku": "one"}
                                            for child in self.scope.parent_by_child],
                    stock_time_basis="current_query_interval",
                    collected_from="2026-11-30T11:30:00-08:00",
                    collected_to="2026-11-30T11:30:03-08:00")}

    @staticmethod
    def csv_text(rows, fields):
        out = io.StringIO(newline="")
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
        return out.getvalue()

    def brand(self):
        return assembly.read_brand(io.StringIO(self.csv_text(self.brand_csv, sorted(assembly.BRAND_FIELDS))),
                                   self.scope, SID)

    def assemble(self, zeros=None, brand=None):
        return assembly.assemble(self.scope, self.inputs, self.stock, self.listings,
                                 set() if zeros is None else zeros, self.brand() if brand is None else brand)

    def payload(self, date, source_data):
        return {"purpose": "source_probe", "marketplace": "US", "currency": "USD",
                "timezone": assembly.TZ, "sid": SID, "report_date": str(date), "sources": source_data}

    def test_sums_only_resolved_attribution_and_matches_reconciliation_schema(self):
        rows, zeros, days = self.assemble()
        self.assertEqual((len(rows), zeros, days), (186, 0, 1))
        first = rows[0]
        self.assertEqual((str(first["spend"]), str(first["ad_sales"]), str(first["ad_orders"]),
                          str(first["ad_units"]), str(first["total_sales"])),
                         ("3.2510", "18.0110", "5", "11", "10.0201"))
        self.assertEqual(sum(r["fba_available"] != "" for r in rows), 6)
        evidence = self.csv_text(rows, assembly.OUTPUT_FIELDS).encode()
        report = make_report(json.dumps(self.spec).encode(), evidence, evidence)
        self.assertEqual((report["status"], report["check_count"]), ("passed", 18))

    def test_requires_brand_allocation_and_both_raw_evidence_sources(self):
        with self.assertRaisesRegex(ScopeError, "缺少领星确认的 SB/SBV"):
            self.assemble(brand={})
        del self.inputs[self.first]["sb_purchases"]
        with self.assertRaisesRegex(ScopeError, "sb_purchases"):
            self.assemble()

    def test_optional_clicks_require_complete_ad_sources_and_native_brand_bounds(self):
        sources = self.inputs[self.first]
        sources["sb_campaigns"]["records"][0]["clicks"] = 8
        sources["sp_products"]["records"][0]["clicks"] = 11
        sources["sd_products"]["records"][0]["clicks"] = 3
        brand = self.brand()
        first = brand[(self.first, CHILD)]
        first[AD_CLICKS] = Decimal(8)
        rows, _, _ = self.assemble(brand=brand)
        self.assertEqual(rows[0][AD_CLICKS],Decimal(22))
        self.assertIsNone(rows[1][AD_CLICKS])
        first[AD_CLICKS] = Decimal(9)
        with self.assertRaisesRegex(ScopeError,"分摊点击超过"):
            self.assemble(brand=brand)
        legacy_fields = tuple(field for field in assembly.OUTPUT_FIELDS if field != AD_CLICKS)
        legacy = self.csv_text([{field:value for field,value in row.items() if field != AD_CLICKS}
                                for row in rows],legacy_fields)
        imported, _ = read_report(io.StringIO(legacy),self.scope,"旧版 CSV",include_clicks=True)
        self.assertIsNone(imported[(self.first,CHILD)][AD_CLICKS])

    def test_zero_brand_with_different_decimal_format_needs_no_allocation(self):
        self.inputs[self.first]["sb_campaigns"]["records"][0].update(
            spend="0.000", ad_sales="0.00000", ad_orders=0, ad_units=0)
        self.assertEqual(self.assemble(brand={})[2], 0)

    def test_does_not_invent_missing_sales_or_ad_orders(self):
        report = self.inputs[self.first]["sales_amount"]
        report["records"] = [r for r in report["records"] if r["child_asin"] != CHILD]
        with self.assertRaisesRegex(ScopeError, "总销售额尚未返回"):
            self.assemble()
        self.spec["confirmed_zero_sales"] = {str(self.first): {CHILD: "Verified zero in source report"}}
        zeros = assembly.confirmed_zero_days(self.spec, self.scope)
        self.assertEqual(self.assemble(zeros=zeros)[1], 1)
        self.inputs[self.first]["sp_products"]["records"][0]["ad_orders"] = None
        with self.assertRaisesRegex(ScopeError, "缺少 ad_orders"):
            self.assemble(zeros=zeros)

    def test_keeps_scope_inventory_date_and_shared_warehouse_checks(self):
        listing = self.listings["listing"]["records"][0]
        listing["parent_asin"] = "B0PARENT02"
        with self.assertRaisesRegex(ScopeError, "父体"):
            self.assemble()
        listing["parent_asin"] = PARENT
        stock = self.stock["fba_inventory"]
        stock["collected_to"] = "2026-12-01T11:30:03-08:00"
        with self.assertRaisesRegex(ScopeError, "快照日"):
            self.assemble()
        stock["collected_to"] = "2026-11-30T11:30:03-08:00"
        stock["records"][0]["scope"] = "shared_pool_pending"
        with self.assertRaisesRegex(ScopeError, "共享库存"):
            self.assemble()
        with self.assertRaisesRegex(ScopeError, "sid"):
            assembly.source_scope(dict(self.payload(self.first, {}), sid=8), SID, self.first)

    def test_cli_prepares_observed_file_and_rejects_a_missing_capture_before_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scope, listing, stock, brand, observed = (
                root / name for name in ("scope.json", "list.json", "stock.json", "brand.csv", "out.csv")
            )
            scope.write_text(json.dumps(self.spec), encoding="utf-8")
            listing.write_text(json.dumps(self.payload(self.first, self.listings)), encoding="utf-8")
            stock.write_text(json.dumps(self.payload(self.first, self.stock)), encoding="utf-8")
            brand.write_text(self.csv_text(self.brand_csv, sorted(assembly.BRAND_FIELDS)), encoding="utf-8")
            args = ["--scope", str(scope), "--captures", folder, "--stock-capture", str(stock),
                    "--listing-capture", str(listing), "--brand-allocation", str(brand), "--output", str(observed)]
            for day in self.scope.days[1:]:
                (root / f"lingxing-sources-{day}.json").write_text(
                    json.dumps(self.payload(day, self.inputs[day])), encoding="utf-8")
            with redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(assembly.main(args), 2)
            self.assertIn(str(self.first), stderr.getvalue())
            self.assertFalse(observed.exists())
            (root / f"lingxing-sources-{self.first}.json").write_text(
                json.dumps(self.payload(self.first, self.inputs[self.first])), encoding="utf-8")
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(assembly.main([*args, "--include-receipt"]), 0)
            summary = json.loads(out.getvalue())
            receipt = summary["receipt"]
            self.assertEqual(summary["row_count"], 186)
            self.assertTrue(observed.is_file())
            self.assertEqual(receipt["source_sha256"]["stock"], hashlib.sha256(stock.read_bytes()).hexdigest())
            self.assertEqual(len(receipt["source_sha256"]["days"]), 30)
            self.assertEqual(receipt["observed_sha256"], hashlib.sha256(observed.read_bytes()).hexdigest())

            baseline_csv = root / "period.csv"
            baseline_rows = []
            for child, parent in self.scope.parent_by_child.items():
                baseline_rows.append({"store_id": self.scope.store, "sid": str(SID), "currency": "USD",
                                      "start_date": str(self.first), "end_date": str(self.scope.end),
                                      "inventory_date": str(self.scope.inventory_date), "parent_asin": parent,
                                      "child_asin": child, "total_sales": "300.6030", "fba_available": "3",
                                      "spend": "61.28" if child == CHILD else "0",
                                      "ad_sales": "308.04" if child == CHILD else "0",
                                      "ad_orders": "92" if child == CHILD else "0",
                                      "ad_units": "214" if child == CHILD else "0"})
            baseline_csv.write_bytes(self.csv_text(baseline_rows, sorted(PERIOD_FIELDS)).encode("utf-8-sig"))
            receipt_path = root / "receipt.json"
            receipt_path.write_text(out.getvalue(), encoding="utf-8")
            output_path = root / "report.json"
            reconcile_args = ["--scope", str(scope), "--baseline", str(baseline_csv), "--baseline-grain", "period",
                              "--observed", str(observed), "--observed-receipt", str(receipt_path)]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(reconcile_main([*reconcile_args, "--baseline-inventory-at", "2026-11-30T19:30:01+00:00",
                                                "--output", str(output_path)]), 0)
            result = json.loads(output_path.read_bytes())
            self.assertEqual((result["status"], result["check_count"]), ("passed", 18))
            self.assertEqual(result["evidence"]["inventory_alignment"], "within_observed_collection_interval")
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(reconcile_main([*reconcile_args, "--baseline-inventory-at", "2026-11-30T19:30:04+00:00"]), 2)
            self.assertIn("超出实际 FBA 采集区间", err.getvalue())
            observed.write_bytes(observed.read_bytes() + b"\r\n")
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(reconcile_main(reconcile_args), 2)
            self.assertIn("CSV 的指纹不一致", err.getvalue())
