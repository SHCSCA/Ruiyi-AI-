import csv
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
import hashlib
import io
import json
import shutil
import stat
import sys
import unittest

import test_verify_lingxing_rolling as fixture
from assemble_reconciliation import OUTPUT_FIELDS
from lingxing_capture_batch import evidence_path
from lingxing_sources_probe import SOURCE_NAMES
from reconcile_30d import Scope
from verify_first_week import main


class FirstWeekTest(unittest.TestCase):
    def setUp(self):
        rolling = fixture.RollingVerifyTest()
        self.addCleanup(rolling.doCleanups)
        rolling.setUp()
        self.rolling = rolling
        self.spec = json.loads(rolling.scope.read_bytes())
        self.spec["inventory_date"] = str(fixture.END + timedelta(days=1))
        rolling.scope.write_text(json.dumps(self.spec), encoding="utf-8")
        self.scope = Scope.from_json(self.spec)
        self.first_day = rolling.root / "first-day.json"
        self.captures = rolling.root / "captures"
        self.captures.mkdir()
        self.baseline = rolling.root / "baseline.csv"
        self.original = rolling.root / "lingxing-export.csv"
        self.source_inventory_at = rolling.source([], 7)["collected_from"]
        self.output = rolling.root / "first-week.json"

        def ads(day, name):
            if name == "sp_products":
                return [rolling.product(day, campaign_id="42", ad_group_id="7", ad_units=3,
                                        spend="2.1000", ad_sales="5.7500")]
            return []

        rolling.window(rolling.first, 9, ads)
        rolling.window(rolling.second, 11, ads)
        sources = json.loads(evidence_path(rolling.first, fixture.END).read_bytes())["sources"]
        snapshots = {
            "listing": json.loads(rolling.listing.read_bytes())["sources"]["listing"],
            "fba_inventory": {**rolling.source([
                {"child_asin": child, "scope": "selected_store", "seller_sku": child, "afn_fulfillable_quantity": 3}
                for child in self.scope.parent_by_child
            ], 7), "stock_time_basis": "current_query_interval"},
        }
        sources.update(snapshots)
        for name in SOURCE_NAMES:
            sources.setdefault(name, rolling.source([], 7))
        sources["sp_products"]["attribution_window_coverage"] = dict.fromkeys(("orders_7d", "units_7d", "sales_7d"), 1)
        self.sources = sources
        rolling.write_capture(self.first_day, fixture.END, sources)
        for day in self.scope.days:
            raw = {
                "sales_amount": rolling.source([
                    {"child_asin": child, "value": "10.0000"} for child in self.scope.parent_by_child
                ], 8),
                "sp_products": rolling.source(ads(day, "sp_products"), 8),
                **{name: rolling.source([], 8) for name in ("sd_products", "sb_campaigns", "sb_purchases")},
            }
            if day == fixture.END:
                raw.update(snapshots)
            rolling.write_capture(evidence_path(self.captures, day), day, raw)
        self.write_reference()
        self.original.write_bytes(b"Series,Report,Note\r\nFixture,Inventory,External export\r\n")

    def write_reference(self, stock=3):
        with self.baseline.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=OUTPUT_FIELDS)
            writer.writeheader()
            for day in (*self.scope.days, self.scope.inventory_date):
                for child, parent in self.scope.parent_by_child.items():
                    metrics = {"fba_available": stock} if day == self.scope.inventory_date else {
                        "total_sales": "10", "spend": "2.10" if child == fixture.CHILD else 0,
                        "ad_sales": "5.75" if child == fixture.CHILD else 0,
                        "ad_orders": int(child == fixture.CHILD), "ad_units": 3 if child == fixture.CHILD else 0,
                    }
                    writer.writerow({"store_id": self.scope.store, "currency": "USD", "report_date": day,
                                     "child_asin": child, "parent_asin": parent, **metrics})

    def invoke(self, expected, *, inventory_at=None, original=None):
        args = [
            "--scope", str(self.rolling.scope), "--first-day-capture", str(self.first_day),
            "--rolling-first", str(self.rolling.first), "--rolling-second", str(self.rolling.second),
            "--captures", str(self.captures), "--baseline", str(self.baseline), "--output", str(self.output),
            "--baseline-export", str(original or self.original),
            "--baseline-inventory-at", inventory_at or self.source_inventory_at,
        ]
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(args), expected, err.getvalue())
        return json.loads((err if expected == 2 else out).getvalue())

    def test_rebuilds_a_reviewable_private_report_from_the_three_raw_stages(self):
        self.assertEqual(self.invoke(0), {
            "status": "evidence_passed", "first_day": "verified", "rolling_14d": "verified",
            "reconciliation_30d": "passed", "checks": 18,
        })
        report = json.loads(self.output.read_bytes())
        self.assertEqual(set(report["first_day"]["source_rows"]), set(SOURCE_NAMES))
        self.assertEqual(report["first_day"]["products"]["SP"]["scope_rows"], 1)
        self.assertEqual(report["rolling_14d"]["second"]["repeated"],
                         {"inserted": 0, "updated": 0, "unchanged": 14, "removed": 0})
        reconciliation = report["reconciliation_30d"]
        self.assertEqual(reconciliation["evidence"]["inventory_alignment"], "within_observed_collection_interval")
        self.assertEqual(len(reconciliation["evidence"]["observed_receipt"]["source_sha256"]["days"]), 30)
        self.assertEqual(reconciliation["evidence"]["baseline_exports"], [
            {"file": self.original.name, "sha256": hashlib.sha256(self.original.read_bytes()).hexdigest()},
        ])
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        before = self.output.read_bytes()
        self.assertEqual(self.invoke(2)["stage"], "output")
        self.assertEqual(self.output.read_bytes(), before)

    def test_invalid_evidence_stops_at_the_right_stage(self):
        self.rolling.write_capture(self.first_day, fixture.END, self.sources, sid=99)
        self.assertEqual(self.invoke(2)["stage"], "first_day")
        self.rolling.write_capture(self.first_day, fixture.END, self.sources)
        second = evidence_path(self.rolling.second, fixture.END)
        before = second.read_bytes()
        shutil.copyfile(evidence_path(self.rolling.first, fixture.END), second)
        self.assertEqual(self.invoke(2)["stage"], "rolling_14d")
        second.write_bytes(before)
        late = self.rolling.source([], 9)["collected_from"]
        self.assertIn("超出实际 FBA", self.invoke(2, inventory_at=late)["reason"])
        shutil.copyfile(evidence_path(self.captures, self.scope.start), self.original)
        self.assertIn("不能使用本次试点取数证据", self.invoke(2)["reason"])
        self.assertFalse(self.output.exists())

    def test_out_of_tolerance_comparison_saves_a_nonpassing_report(self):
        self.write_reference(stock=4)
        self.assertEqual(self.invoke(1)["reconciliation_30d"], "failed_threshold")
        result = json.loads(self.output.read_bytes())
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["reconciliation_30d"]["failed_threshold_count"], 3)
