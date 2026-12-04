import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lingxing_capture_batch import evidence_path, plan
from lingxing_openapi_probe import PACIFIC
from verify_lingxing_rolling import main


END = datetime.now(PACIFIC).date() - timedelta(days=5)
PARENTS = {f"B0000000{n}0": [f"B0000000{n}1", f"B0000000{n}2"] for n in (1, 2, 3)}
CHILD = next(iter(PARENTS.values()))[0]
SID = 45


class RollingVerifyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.first, self.second = self.root / "first", self.root / "second"
        self.first.mkdir()
        self.second.mkdir()
        self.output = self.root / "result.json"
        self.scope = self.root / "scope.json"
        self.scope.write_text(json.dumps({"store_id": "FIXTURE-US", "lingxing_sid": SID,
                                          "end_date": str(END), "parents": PARENTS}), encoding="utf-8")
        self.listing = self.root / "listing.json"
        pairs = [{"parent_asin": parent, "child_asin": child} for parent, children in PARENTS.items() for child in children]
        self.write_capture(self.listing, END, {"listing": self.source(pairs, 7)})

    def source(self, rows, hour):
        clock = datetime.combine(END + timedelta(days=1), datetime.min.time(), tzinfo=PACIFIC)
        return {"status": "records_returned" if rows else "empty_source", "source_rows": len(rows),
                "records": rows, "collected_from": (clock + timedelta(hours=hour)).isoformat(),
                "collected_to": (clock + timedelta(hours=hour, seconds=5)).isoformat()}

    def product(self, day, **fields):
        return {"report_date": str(day), "ad_type": "SP", "campaign_id": 42, "ad_group_id": 7,
                "child_asin": CHILD, "impressions": 120, "clicks": 7, "ad_orders": 1,
                "ad_units": 6, "spend": "2.3142", "ad_sales": "56.1250", **fields}

    def write_capture(self, path, day, sources, sid=SID):
        path.write_text(json.dumps({"purpose": "source_probe", "marketplace": "US", "currency": "USD",
                                    "timezone": "America/Los_Angeles", "report_date": str(day), "sid": sid,
                                    "sources": sources}), encoding="utf-8")

    def window(self, directory, hour, rows):
        for day, names in plan(END, 14).items():
            sources = {name: self.source(rows(day, name), hour) for name in names}
            for name, window in (("sp_products", "7d"), ("sd_products", "14d")):
                sources[name]["attribution_window_coverage"] = {
                    f"{field}_{window}": sources[name]["source_rows"] // 2 for field in ("orders", "units", "sales")
                }
            self.write_capture(evidence_path(directory, day), day, sources)

    def invoke(self, expected=0):
        args = ["--scope", str(self.scope), "--listing-capture", str(self.listing), "--first", str(self.first),
                "--second", str(self.second), "--output", str(self.output)]
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(args), expected, err.getvalue())
        return json.loads((out if expected in (0, 1) else err).getvalue())

    def test_atomic_replay_tracks_corrections_deletions_and_order_unit_coverage(self):
        first_day = min(plan(END, 14))

        def first(day, source):
            if source == "sp_products":
                return [self.product(day), self.product(day, campaign_id=300, child_asin="B000004444")]
            return []

        def second(day, source):
            if source == "sp_products" and day != first_day:
                return [self.product(day, ad_orders=None, ad_units=9)] if day == END else first(day, source)
            if source == "sd_products" and day == END:
                return [self.product(day, ad_type="SD", ad_orders=0, ad_units=0)]
            return []

        self.window(self.first, 9, first)
        self.window(self.second, 11, second)
        summary = self.invoke()
        self.assertEqual(summary["first"], {"inserted": 14, "updated": 0, "unchanged": 0, "removed": 0})
        self.assertEqual(summary["second"], {"inserted": 1, "updated": 1, "unchanged": 12, "removed": 1})
        report = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(report["changed_capture_days"], [str(first_day), str(END)])
        self.assertEqual(report["verified_listing_children"], 6)
        self.assertEqual(report["second"]["repeated"], {"inserted": 0, "updated": 0, "unchanged": 14, "removed": 0})
        self.assertEqual(report["first"]["days"][str(END)]["products"]["SP"]["one_order_multiple_units_rows"], 1)
        self.assertEqual(report["second"]["days"][str(END)]["products"]["SP"]["missing_orders_rows"], 1)
        self.assertEqual(report["first"]["days"][str(END)]["products"]["SP"]["out_of_scope_rows"], 1)
        self.assertEqual(report["first"]["days"][str(END)]["products"]["SP"]["attribution_window_fields_present"],
                         {"orders_7d": 1, "units_7d": 1, "sales_7d": 1})
        self.assertEqual(list(self.root.glob("ruiyi-rolling-*")), [])
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)

    def test_copied_or_incomplete_captures_cannot_verify(self):
        self.window(self.first, 9, lambda day, source: [])
        for path in self.first.iterdir():
            shutil.copyfile(path, self.second / path.name)
        self.assertIn("采集时间重叠", self.invoke(expected=2)["reason"])
        evidence_path(self.second, END).unlink()
        self.assertIn("缺少", self.invoke(expected=2)["reason"])
        self.assertFalse(self.output.exists())

    def test_empty_windows_report_insufficient_evidence(self):
        self.window(self.first, 9, lambda day, source: [])
        self.window(self.second, 11, lambda day, source: [])
        self.assertEqual(self.invoke(expected=1)["status"], "insufficient_product_rows")

    def test_parent_mapping_must_match_listing(self):
        pairs = [{"parent_asin": "B000000099", "child_asin": CHILD}]
        self.write_capture(self.listing, END, {"listing": self.source(pairs, 7)})
        self.assertIn("父体与试点范围不同", self.invoke(expected=2)["reason"])
