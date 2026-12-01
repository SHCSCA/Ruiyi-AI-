import csv
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from import_lingxing_search_terms import main
from lingxing_sources_probe import SEARCH_TYPES, decimal_json, search_rows
import search_terms as terms


DAY = date(2026, 11, 29)
STORE = "FIXTURE-US"
SID = 123
CHILD = "B000000011"


class LingXingImportTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "search-terms.sqlite3"
        self.scope = {"store_id": STORE, "lingxing_sid": SID, "end_date": str(DAY), "parents": {
            "B000000010": [CHILD, "B000000012"], "B000000020": ["B000000021", "B000000022"],
            "B000000030": ["B000000031", "B000000032"],
        }}
        self.write("scope.json", self.scope)

    def write(self, name, payload):
        path = self.root / name
        path.write_text(json.dumps(payload, default=decimal_json), encoding="utf-8")
        return path

    def row(self, day=DAY, **changes):
        return {"report_date": str(day), "query": "outdoor hose", "match_type": "BROAD", "campaign_id": 30,
                "ad_group_id": 90, "target_id": 21, "clicks": 14, "cost": "2.3142", "sales": "5.1000",
                "orders": 0, "units": None, **changes}

    def capture(self, day, keywords=(), targets=(), **changes):
        sources = {}
        for (name, kind), raw in zip(SEARCH_TYPES.items(), (keywords, targets)):
            rows, details = search_rows(raw, str(day), kind)
            sources[name] = {"status": "records_returned" if rows else "empty_source", "source_rows": len(rows),
                             "records": rows, **details}
        payload = {"purpose": "source_probe", "marketplace": "US", "currency": "USD", "sid": SID,
                   "timezone": "America/Los_Angeles", "report_date": str(day), "sources": sources, **changes}
        self.write(f"lingxing-sources-{day}.json", payload)
        return payload

    def run_import(self, *extra, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = main(["--scope", str(self.root / "scope.json"), "--captures", str(self.root),
                           "--database", str(self.db), "--end-date", str(DAY), "--days", "1", *extra])
        self.assertEqual(status, expected, err.getvalue())
        return err.getvalue() if status else json.loads(out.getvalue())["days"]

    def rows(self, start=DAY):
        return terms.aggregate(self.db, STORE, str(start), str(DAY))

    def upload(self, keyword):
        body = ",".join(terms.FIELDS) + f"\n{STORE},{DAY},30,90,,,BROAD,{keyword},1,0,,1,0\n"
        terms.import_terms(self.db, body.encode(), STORE)

    def test_daily_refresh_keeps_review_and_manual_rows_and_handles_empty_day(self):
        self.upload("manual hose")
        self.capture(DAY, [self.row()])
        self.assertEqual(self.run_import()[str(DAY)]["inserted"], 1)
        term = self.rows()[0]["term_id"]
        terms.change_marks(self.db, STORE, [term], "TO_NEGATE")
        self.assertEqual(self.run_import()[str(DAY)]["unchanged"], 1)
        self.capture(DAY, [self.row(clicks=24)])
        self.assertEqual(self.run_import()[str(DAY)]["updated"], 1)
        row = self.rows()[0]
        self.assertEqual((row["clicks"], row["ops_status"]), (24, "TO_NEGATE"))
        rule = terms.classify(row, {}, terms.Rules())
        self.assertFalse(rule["negative_export_ready"])
        self.assertEqual(len(list(csv.DictReader(io.StringIO(terms.export_terms([rule], True).decode("utf-8-sig"))))), 0)
        with self.assertRaisesRegex(ValueError, "领星日包"):
            self.upload("outdoor hose")
        self.capture(DAY)
        self.assertEqual(self.run_import()[str(DAY)]["removed"], 1)
        self.assertEqual([row["keyword"] for row in self.rows()], ["manual hose"])
        self.capture(DAY, [self.row()])
        self.run_import()
        self.assertEqual(self.rows()[0]["ops_status"], "TO_NEGATE")

    def test_distinct_sources_mapping_and_independent_missing_metrics(self):
        path = self.write("mapping.json", {"sid": SID, "assignments": [
            {"target_type": "keyword", "campaign_id": 30, "ad_group_id": 90, "target_id": target,
             "child_asin": CHILD, "category": "shower", "evidence": "Synthetic assignment"} for target in (21, 22)
        ]})
        self.capture(DAY, [self.row(units=6), self.row(target_id=22, clicks=7, units=2, orders=None)],
                     [self.row(match_type="TARGETING_EXPRESSION", orders=7, units=None)])
        result = self.run_import("--target-mapping", str(path))[str(DAY)]
        self.assertEqual((result["workbench_rows"], result["child_asin_unconfirmed_rows"], result["unknown_match_rows"]),
                         (2, 1, 1))
        mapped, pending = self.rows()
        self.assertEqual((mapped["target_asin"], mapped["clicks"], mapped["spend"], mapped["ad_orders"], mapped["ad_units"]),
                         (CHILD, 21, 46284, None, 8))
        self.assertEqual((pending["target_asin"], pending["match_type"], pending["ad_orders"], pending["ad_units"]),
                         ("", "UNKNOWN", 7, None))

    def test_whole_window_validation_and_database_collision_roll_back(self):
        earlier = DAY - timedelta(days=13)
        for offset in range(13):
            day = earlier + timedelta(days=offset)
            self.capture(day, [self.row(day)])
        self.assertIn("缺少", self.run_import("--days", "14", expected=2))
        self.assertFalse(self.db.exists())
        self.capture(DAY, [self.row(), self.row()])
        self.assertIn("重复搜索明细", self.run_import("--days", "14", expected=2))
        self.assertFalse(self.db.exists())
        self.capture(DAY, [self.row()], sid=SID + 1)
        self.assertIn("sid 不一致", self.run_import("--days", "14", expected=2))
        self.capture(DAY, [self.row()])
        self.upload("outdoor hose")
        self.assertIn("已手工上传", self.run_import("--days", "14", expected=2))
        self.assertEqual(self.rows(earlier)[0]["clicks"], 1)

    def test_fourteen_days_refresh_is_repeatable_and_store_binding_persists(self):
        earlier = DAY - timedelta(days=13)
        for offset in range(14):
            day = earlier + timedelta(days=offset)
            self.capture(day, [self.row(day, units=2)])
        first = self.run_import("--days", "14")
        again = self.run_import("--days", "14")
        self.assertEqual(sum(r["inserted"] for r in first.values()), 14)
        self.assertEqual(sum(r["unchanged"] for r in again.values()), 14)
        self.assertEqual(self.rows(earlier)[0]["clicks"], 196)
        self.capture(DAY, [self.row()], sid=SID + 1)
        self.write("scope.json", {**self.scope, "lingxing_sid": SID + 1})
        self.assertIn("绑定不一致", self.run_import(expected=2))
