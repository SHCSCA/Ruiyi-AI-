"""Verify the actual 3-parent by 30-day reconciliation contract."""
import csv
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reconcile_30d as rc


PARENT = "B0PARENT01"
SCOPE = {
    "store_id": "US-VALIDATION",
    "end_date": "2026-11-29",
    "inventory_date": "2026-11-30",
    "parents": {
        PARENT: ["B0CHILD001", "B0CHILD002"],
        "B0PARENT02": ["B0CHILD003", "B0CHILD004"],
        "B0PARENT03": ["B0CHILD005", "B0CHILD006"],
    },
}


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        self.scope = json.loads(json.dumps(SCOPE))
        parsed = rc.Scope.from_json(self.scope)
        self.rows = []
        for child, parent in parsed.parent_by_child.items():
            common = dict(store_id=parsed.store, parent_asin=parent, child_asin=child, currency="USD")
            self.rows.extend(dict(common, report_date=day.isoformat(), total_sales="15.0000",
                                  spend="10.0000", ad_sales="12.0000", ad_orders="1",
                                  ad_units="3", fba_available="999")
                             for day in parsed.days)
            self.rows.append(dict(common, report_date=parsed.inventory_date.isoformat(), fba_available="6"))
        self.observed = [dict(row) for row in self.rows]

    @staticmethod
    def encode(rows, fields=rc.CSV_FIELDS):
        text = io.StringIO(newline="")
        out = csv.DictWriter(text, fieldnames=sorted(fields))
        out.writeheader()
        out.writerows(rows)
        return text.getvalue().encode("utf-8-sig")

    def report(self):
        return rc.make_report(json.dumps(self.scope).encode(), self.encode(self.rows), self.encode(self.observed))

    def period_rows(self):
        self.scope["lingxing_sid"] = 42
        scope = rc.Scope.from_json(self.scope)
        return [dict(store_id=scope.store, sid="42", parent_asin=parent, child_asin=child, currency="USD",
                     start_date="2026-10-31", end_date="2026-11-29", inventory_date="2026-11-30",
                     total_sales="450", spend="300", ad_sales="360", ad_orders="30", ad_units="90", fba_available="6")
                for child, parent in scope.parent_by_child.items()]

    def period_report(self, rows):
        return rc.make_report(json.dumps(self.scope).encode(), self.encode(rows, rc.PERIOD_FIELDS),
                              self.encode(self.observed), baseline_grain="period")

    @staticmethod
    def check(report, field):
        return next(item for item in report["checks"] if item["metric"] == field and item["parent_asin"] == PARENT)

    def test_reconcile_180_days_child_rows_and_18_checks(self):
        report = self.report()
        self.assertEqual((report["scope"]["daily_rows_per_input"], report["check_count"], report["status"]),
                         (180, 18, "passed"))
        self.assertEqual(report["scope"]["start_date"], "2026-10-31")
        self.assertEqual(self.check(report, "ad_orders")["baseline"], "60")
        self.assertEqual(self.check(report, "ad_units")["baseline"], "180")
        self.assertEqual(self.check(report, "fba_available")["baseline"], "12")
        self.assertEqual(len(report["input_sha256"]["baseline"]), 64)

    def test_threshold_uses_unrounded_amount_and_requires_reasons(self):
        self.observed[0]["spend"] = "16.0000"
        report = self.report()
        self.assertEqual(report["status"], "pending_explanations")
        self.assertTrue(self.check(report, "spend")["within_1pct"])
        self.scope["explanations"] = {PARENT: {"spend": "Approved synthetic reconciliation example."}}
        self.assertEqual(self.report()["status"], "passed")
        self.observed[0]["spend"] = "16.0001"
        report = self.report()
        self.assertEqual((report["status"], report["failed_threshold_count"]), ("failed_threshold", 1))
        self.assertFalse(self.check(report, "spend")["within_1pct"])

    def test_cancelling_differences_still_require_explanation(self):
        self.observed[0]["ad_orders"] = "2"
        self.observed[1]["ad_orders"] = "0"
        report = self.report()
        item = self.check(report, "ad_orders")
        self.assertEqual(item["signed_delta"], "0")
        self.assertEqual(len(item["difference_rows"]), 2)
        self.assertEqual(report["status"], "pending_explanations")

    def test_period_baseline_preserves_child_differences_and_requires_daily_observations(self):
        source = self.period_rows()
        exact = self.period_report(source)
        self.assertEqual((exact["status"], exact["scope"]["baseline_metric_rows"], exact["scope"]["observed_daily_rows"]),
                         ("passed", 6, 180))
        self.assertEqual(self.check(exact, "ad_orders")["baseline"], "60")
        self.assertEqual(self.check(exact, "ad_units")["baseline"], "180")
        self.observed[0]["spend"] = "16.0000"
        self.observed[31]["spend"] = "4.0000"
        report = self.period_report(source)
        self.assertEqual(report["status"], "pending_explanations")
        check = self.check(report, "spend")
        self.assertEqual(check["signed_delta"], "0.0000")
        self.assertEqual(len(check["difference_rows"]), 2)
        self.assertTrue(all(row["start_date"] == "2026-10-31" and row["end_date"] == "2026-11-29"
                            and "report_date" not in row for row in check["difference_rows"]))
        self.observed.pop(1)
        with self.assertRaisesRegex(rc.ScopeError, "缺少 1 条日明细"):
            self.period_report(source)

    def test_period_baseline_rejects_mixed_scope_or_missing_metrics(self):
        source = self.period_rows()
        for data, reason in ((source[1:], "缺少 1 条子体汇总"), (source + source[:1], "重复提供"),
                             ([dict(source[0], sid="43"), *source[1:]], "sid"),
                             ([dict(source[0], start_date="2026-11-01"), *source[1:]], "30 天区间"),
                             ([dict(source[0], ad_units=""), *source[1:]], "缺少 ad_units"),
                             ([dict(source[0], inventory_date="2026-12-01"), *source[1:]], "库存日期")):
            with self.subTest(reason=reason), self.assertRaisesRegex(rc.ScopeError, reason):
                self.period_report(data)

    def test_zero_baseline_and_exact_separate_stock_snapshot(self):
        for side in (self.rows, self.observed):
            for row in side:
                if row["parent_asin"] == PARENT and "ad_sales" in row:
                    row["ad_sales"] = "0.0000"
        self.assertEqual(self.report()["status"], "passed")
        self.observed[0]["ad_sales"] = "0.0001"
        report = self.report()
        self.assertIsNone(self.check(report, "ad_sales")["absolute_relative_error_pct"])
        self.assertEqual(report["status"], "failed_threshold")

    def test_inventory_can_share_the_last_business_day(self):
        original_stock_date = self.scope.pop("inventory_date")
        self.rows = [r for r in self.rows if r["report_date"] != original_stock_date]
        self.observed = [dict(r) for r in self.rows]
        for side in (self.rows, self.observed):
            for row in side:
                if row["report_date"] == self.scope["end_date"]:
                    row["fba_available"] = "6"
        report = self.report()
        self.assertEqual(report["scope"]["inventory_date"], self.scope["end_date"])
        self.assertEqual(self.check(report, "fba_available")["baseline"], "12")

    def test_rejects_missing_duplicates_and_wrong_scope(self):
        reports = [
            (self.observed[1:], "缺少 1 条日明细"),
            (self.observed + [self.observed[0]], "重复提供"),
            ([dict(self.observed[0], ad_orders=""), *self.observed[1:]], "缺少 ad_orders"),
            ([dict(self.observed[0], parent_asin="B0PARENT02"), *self.observed[1:]], "父子体映射"),
            ([dict(self.observed[0], currency="CAD"), *self.observed[1:]], "美元口径"),
            ([r for r in self.observed if r["report_date"] != self.scope["inventory_date"]], "库存快照"),
        ]
        for rows, reason in reports:
            with self.subTest(reason=reason), self.assertRaisesRegex(rc.ScopeError, reason):
                rc.make_report(json.dumps(self.scope).encode(), self.encode(self.rows), self.encode(rows))

    def test_cli_writes_private_report_without_replacing_or_aliasing_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            scope, baseline, observed, output, raw_export = (
                folder / name for name in ("scope.json", "base.csv", "observed.csv", "result.json", "lingxing-export.xlsx")
            )
            scope.write_text(json.dumps(self.scope))
            baseline.write_bytes(self.encode(self.rows))
            observed.write_bytes(self.encode(self.observed))
            raw_export.write_bytes(b"original export bytes retained separately")
            args = ["--scope", str(scope), "--baseline", str(baseline), "--observed", str(observed)]
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(rc.main([*args, "--output", str(output), "--baseline-export", str(raw_export)]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["check_count"], 18)
            self.assertNotIn("store_id", stdout.getvalue())
            original = output.read_bytes()
            self.assertEqual(json.loads(original)["status"], "passed")
            listed = json.loads(original)["evidence"]["baseline_exports"]
            self.assertEqual(listed, [{"file": "lingxing-export.xlsx", "sha256": hashlib.sha256(raw_export.read_bytes()).hexdigest()}])
            with redirect_stderr(io.StringIO()):
                self.assertEqual(rc.main([*args, "--output", str(output)]), 2)
                self.assertEqual(rc.main([*args[:-1], str(baseline)]), 2)
            self.assertEqual(output.read_bytes(), original)
