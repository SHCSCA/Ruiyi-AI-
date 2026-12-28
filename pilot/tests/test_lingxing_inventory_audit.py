import copy
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lingxing_capture_batch import evidence_path
from lingxing_inventory_audit import STOCK_FIELDS, build, main
from reconcile_30d import Scope, ScopeError

from test_assemble_reconciliation import CHILD, PARENT, SID, SPEC, source


class InventoryAuditTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.scope_file, self.result = self.root / "scope.json", self.root / "result.json"
        self.spec = copy.deepcopy(SPEC)
        self.scope = Scope.from_json(self.spec)
        self.by_child = self.scope.parent_by_child
        self.first, self.last = self.scope.start, self.scope.end
        self.listing = {"listing": source([{"child_asin": child, "parent_asin": parent}
                                          for child, parent in self.by_child.items()])}
        self.stock_rows = [{"child_asin": child, "scope": "selected_store", "seller_sku": "fixture",
                            **dict.fromkeys(STOCK_FIELDS.values(), 0)} for child in self.by_child]
        for row in self.stock_rows:
            short = row["child_asin"] == "B0CHILD004"
            row.update(afn_fulfillable_quantity=4 if short else 1 if row["child_asin"] == CHILD else 10,
                       afn_reserved_quantity=9, afn_inbound_working_quantity=50,
                       afn_inbound_shipped_quantity=2, afn_inbound_receiving_quantity=1)
        for day in self.scope.days:
            sold = {child: (2 if child == CHILD and day == self.first else 2 if child == "B0CHILD004" else 0)
                    for child in self.by_child}
            self.write(day, {"sales_units": source([{"child_asin": child, "value": qty}
                                                   for child, qty in sold.items()])})
        self.add_final_sources()

    def add_final_sources(self):
        path = evidence_path(self.root, self.last)
        sources = json.loads(path.read_bytes())["sources"]
        self.write(self.last, {**sources, **self.listing, "fba_inventory": source(self.stock_rows,
                   stock_time_basis="current_query_interval", collected_from="2026-11-30T11:30:00-08:00",
                   collected_to="2026-11-30T11:30:05-08:00")})

    def write(self, day, sources):
        evidence_path(self.root, day).write_text(json.dumps({"purpose": "source_probe", "marketplace": "US",
            "currency": "USD", "timezone": "America/Los_Angeles", "sid": SID,
            "report_date": str(day), "sources": sources}), encoding="utf-8")

    def cli(self, expected):
        self.scope_file.write_text(json.dumps(self.spec), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            status = main(["--scope", str(self.scope_file), "--captures", str(self.root), "--output", str(self.result)])
        self.assertEqual(status, expected, err.getvalue())
        return json.loads(out.getvalue() if status in (0, 1) else err.getvalue())

    def test_cli_uses_exact_units_before_rounding_and_parent_uses_smallest_child_dos(self):
        summary = self.cli(expected=0)
        self.assertEqual((summary["children"], summary["dos_ready_children"]), (6, 6))
        data = json.loads(self.result.read_bytes())
        child = data["children"][CHILD]
        self.assertEqual((child["sold_units_30d"], child["avg_daily_units_30d"], child["dos_days"]), (2, "0.0667", 15))
        self.assertEqual((child["fba_available"], child["inbound_working"], child["fba_inbound"]), (1, 50, 3))
        self.assertEqual(data["children"]["B0CHILD003"]["dos_days"], 999)
        self.assertEqual(data["children"]["B0CHILD003"]["dos_state"], "no_sales")
        self.assertEqual(data["parents"]["B0PARENT02"]["dos_days"], 2)
        self.assertEqual(len(data["source_sha256"]["daily"]), 30)
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(self.result.stat().st_mode), 0o600)

    def test_missing_units_and_shared_stock_only_block_affected_metrics(self):
        day = self.scope.days[1]
        path = evidence_path(self.root, day)
        daily = json.loads(path.read_bytes())["sources"]["sales_units"]
        rows = [row for row in daily["records"] if row["child_asin"] != CHILD]
        self.write(day, {"sales_units": source(rows)})
        shared = {**self.stock_rows[0], "scope": "shared_pool_pending", **dict.fromkeys(STOCK_FIELDS.values(), 0)}
        shared.update(afn_fulfillable_quantity=21, afn_inbound_receiving_quantity=None)
        self.stock_rows.append(shared)
        self.add_final_sources()
        self.assertEqual(self.cli(expected=1)["dos_ready_children"], 5)
        data = json.loads(self.result.read_bytes())
        child = data["children"][CHILD]
        self.assertIsNone(child["dos_days"])
        self.assertIsNone(child["fba_inbound"])
        self.assertEqual(child["missing_sales_dates"], [str(day)])
        self.assertEqual(child["fba_reserved"], 9)
        self.assertEqual(child["inventory_blockers"]["fba_available"], "unresolved_shared_inventory")
        self.assertEqual(data["parents"][PARENT]["missing_child_dos"], 1)
        self.assertIsNone(data["parents"][PARENT]["dos_days"])
        self.stock_rows.pop()
        self.add_final_sources()
        self.spec["confirmed_zero_units"] = {str(day): {CHILD: "Synthetic independent units evidence"}}
        fixed = build(self.spec, self.root)
        self.assertEqual(fixed["children"][CHILD]["dos_days"], 15)

    def test_missing_source_cannot_be_filled_by_zero_notes_and_duplicates_are_rejected(self):
        day = self.scope.days[2]
        self.write(day, {"sales_units": {"status": "failed"}})
        self.spec["confirmed_zero_units"] = {str(day): {CHILD: "Synthetic zero note"}}
        marked = build(self.spec, self.root)
        self.assertEqual(marked["missing_sales_source_dates"], [str(day)])
        self.assertEqual(marked["children"][CHILD]["missing_sales_dates"], [str(day)])
        trend = {"child_asin": CHILD, "value": 2}
        self.write(day, {"sales_units": source([trend, trend])})
        with self.assertRaisesRegex(ScopeError, "重复"):
            build(self.spec, self.root)
