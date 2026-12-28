import csv
import io
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import daily_report, import_csv, report_csv


DAY = "2026-11-29"
STORE = "test-store"
SAMPLE = {
    "report_date": DAY, "ad_type": "SP", "campaign_id": "C1",
    "ad_group_id": "G1", "child_asin": "CHILD-A", "impressions": "50",
    "clicks": "10", "spend": "10.2500", "ad_orders": "2", "ad_units": "5",
    "ad_sales": "25.0000",
}


def as_csv(*rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8-sig")


class TestCore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = str(Path(folder.name) / "test.sqlite")

    def ingest(self, *rows, store=STORE):
        return import_csv(self.db, as_csv(*rows), store)

    def report(self, day=DAY, store=STORE):
        return daily_report(self.db, store, day)

    def test_idempotent_upsert_and_isolation(self):
        other_day = dict(SAMPLE, report_date="2026-11-28")
        result = self.ingest(SAMPLE, SAMPLE, other_day)
        self.assertEqual((result["rows_read"], result["inserted"], result["duplicate_rows"]),
                         (3, 2, 1))
        self.assertEqual(self.ingest(SAMPLE)["unchanged"], 1)
        self.ingest(SAMPLE, store="other")
        self.assertEqual(self.ingest(dict(SAMPLE, spend="11.00"))["updated"], 1)
        self.assertEqual(self.report()["totals"]["spend"], "11.00")
        self.assertEqual(self.report("2026-11-28")["totals"]["spend"], "10.25")
        self.assertEqual(self.report(store="other")["totals"]["spend"], "10.25")
        self.assertEqual(len(self.report()["rows"]), 1)

    def test_null_is_not_zero_or_units(self):
        self.ingest(dict(SAMPLE, ad_orders="0"), dict(SAMPLE, ad_group_id="G2", ad_orders=""))
        report = self.report()
        zero, unknown = report["rows"]
        self.assertEqual((zero["ad_orders"], zero["cvr"]), (0, 0.0))
        self.assertEqual((unknown["ad_orders"], unknown["cvr"]), (None, None))
        self.assertEqual((report["totals"]["ad_orders"], report["totals"]["cvr"]), (None, None))
        self.assertEqual(report["missing_order_rows"], 1)
        self.assertEqual(report["totals"]["ad_units"], 10)
        no_orders = {k: v for k, v in SAMPLE.items() if k != "ad_orders"}
        self.ingest(no_orders)
        self.assertEqual(self.report()["missing_order_rows"], 2)

    def test_ratios_calculated_on_unrounded_totals(self):
        self.ingest(dict(SAMPLE, spend="0.0049", ad_sales="0.01"),
                    dict(SAMPLE, ad_group_id="G2", spend="0.0049",
                         ad_sales="0.03", clicks="30", ad_orders="0"))
        totals = self.report()["totals"]
        self.assertEqual((totals["spend"], totals["ad_sales"]), ("0.01", "0.04"))
        self.assertEqual((totals["acos"], totals["cvr"]), (24.5, 5.0))

    def test_null_ratios_and_csv_round_trip_display(self):
        self.ingest(dict(SAMPLE, clicks="0", ad_orders="", ad_sales="0"))
        report = self.report()
        self.assertIsNone(report["totals"]["acos"])
        self.assertIsNone(report["totals"]["cvr"])
        output = report_csv(report)
        self.assertTrue(output.startswith(b"\xef\xbb\xbf"))
        row, = csv.DictReader(io.StringIO(output.decode("utf-8-sig")))
        self.assertEqual((row["store_id"], row["report_date"], row["ad_group_id"]),
                         (STORE, DAY, "G1"))
        self.assertEqual((row["ad_orders"], row["acos"], row["spend"]), ("", "", "10.2500"))

    def test_export_preserves_four_decimals_on_reimport(self):
        self.ingest(dict(SAMPLE, spend="0.0049", ad_sales="11.1234",
                         external_note="unused"))
        report = self.report()
        record, = report["rows"]
        self.assertEqual((record["spend"], record["ad_sales"]), ("0.00", "11.12"))
        content = report_csv(report)
        exported, = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
        self.assertNotIn("external_note", exported)
        self.assertEqual((exported["spend"], exported["ad_sales"]), ("0.0049", "11.1234"))
        imported = import_csv(self.db, content, STORE)
        self.assertEqual((imported["unchanged"], imported["updated"]), (1, 0))
        self.assertEqual(self.report(), report)

    def test_formula_prefixes_and_control_characters_in_identifiers(self):
        for field in ("campaign_id", "ad_group_id", "child_asin", "store_id"):
            for value in ("=1", "+x", "-x", "@x", "  =x", "\tx", "x\nx", "\x00x"):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.ingest(dict(SAMPLE, **{field: value}))
        with self.assertRaises(ValueError):
            self.ingest(SAMPLE, store="@x")
        self.assertEqual(self.report()["rows"], [])
        self.ingest(dict(SAMPLE, ad_group_id="G-1"))
        result = import_csv(self.db, report_csv(self.report()), STORE)
        self.assertEqual(result["unchanged"], 1)

    def test_bad_row_or_conflict_rejects_entire_batch(self):
        self.ingest(SAMPLE)
        updated = dict(SAMPLE, spend="2.00")
        for broken in (dict(updated, spend="0.00001"), dict(updated, clicks="-3"),
                       dict(updated, report_date="2026-02-30"), dict(updated, spend="3.00")):
            with self.subTest(row=broken), self.assertRaises(ValueError):
                self.ingest(updated, broken)
            self.assertEqual(self.report()["totals"]["spend"], "10.25")
        with self.assertRaises(ValueError):
            self.ingest(dict(SAMPLE, store_id="other"))

    def test_sqlite_write_error_rolls_back(self):
        self.ingest(SAMPLE)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("""CREATE TRIGGER reject_row BEFORE INSERT ON pilot_ads_daily
                         WHEN NEW.ad_group_id='G2'
                         BEGIN SELECT RAISE(ABORT, 'test failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.ingest(dict(SAMPLE, spend="9.00"), dict(SAMPLE, ad_group_id="G2"))
        self.assertEqual(self.report()["totals"]["spend"], "10.25")

    def test_empty_day_has_headers_and_no_false_ratios(self):
        report = self.report()
        self.assertEqual(report["rows"], [])
        self.assertEqual(report["totals"]["spend"], "0.00")
        self.assertIsNone(report["totals"]["cvr"])
        self.assertEqual(len(report_csv(report).splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
