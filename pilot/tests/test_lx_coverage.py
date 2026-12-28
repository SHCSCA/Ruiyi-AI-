import csv
from datetime import date
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lx_coverage as coverage
from lx_collect_routes import Job
from lx_contract import load_contract, VERSION
from v6_store import canonical, digest, scope_of, CONTRACT


DAY = "2026-12-11"
START = date.fromisoformat(DAY)
OBSERVED = "2026-12-12T07:30:00+00:00"  # 11th in Pacific time
ASOF = "2026-12-12T08:00:00+00:00"
SID = 123987
STORE = "store-private-name"


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


class Coverage(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / "intake"
        self.root.mkdir()

    def fixture(self, job, counts=(5,), observed=OBSERVED):
        folder = self.root / "ads" / job.key
        folder.mkdir(parents=True)
        total, seen, pages = sum(counts), 0, []
        state = "empty" if not total else "evidence_only" if job.endpoint_id == 66 else "complete"
        for number, count in enumerate(counts, 1):
            q = job.request(5, number, seen, None)
            if number > 1:
                q["cursor_sha256"] = digest(str(number))
            seen += count
            last = number == len(counts)
            item = {**job.scope, "scope": job.scope, "scope_key": job.key, "contract_version": VERSION,
                    "page": number, "index": number - 1, "request": q, "observed": observed,
                    "records": count, "records_through_page": seen,
                    "total": None if job.endpoint_id == 2 and not last else total,
                    "page_total": count if job.endpoint_id == 2 else total, "pagination_complete": last,
                    "status": state if last else "partial", "sha256": digest(f"page{number}"),
                    "request_id": "sensitive-request-id"}
            write(folder / f"{number:07}.receipt.json", item)
            pages.append({**item, "capture_state": state})
        write(folder / "receipt.json", pages)
        write(folder / "manifest.json", {"scope": job.scope, "scope_key": job.key, "status": state,
                                          "total": total, "pages": len(pages), "records": total,
                                          "pagination_complete": True})
        return folder, pages

    def report(self, **kwargs):
        return coverage.build_report([self.root, self.root / "ads"], STORE, SID, START,
                                     kwargs.pop("end", START), as_of=ASOF, **kwargs)

    def test_deduplicate_sources_including_overlapping_roots(self):
        self.fixture(Job(3, SID, DAY), (5, 2))
        self.fixture(Job(3, 99, DAY), (2,))
        self.fixture(Job(3, SID, "2026-12-10"))
        self.fixture(Job(2, SID, DAY), (5, 1))
        output = self.report()
        self.assertEqual(output["summary"]["endpoints"], 66)
        self.assertEqual(output["summary"]["local_with_rows"], 2)
        self.assertIsNone(output["summary"]["pg_contract_matched"])
        local = output["endpoints"][2]["local"]
        self.assertEqual((local["batches"], local["pages"], local["records"]), (1, 2, 7))
        self.assertEqual(local["observed"]["age_seconds"], 1800)
        self.assertEqual(local["source_updated"]["freshness"], "unknown")
        self.assertEqual(output["endpoints"][1]["local"]["issues"], {})
        self.assertFalse(any(e["full_coverage"] for e in output["endpoints"]))

    def test_variants_empty_snapshots_and_known_objects(self):
        self.fixture(Job(1, SID, DAY, sponsored_type="sp", operate_type="keywords"))
        self.fixture(Job(15, SID, DAY, target_type="target"), (0,))
        self.fixture(Job(53, SID, "2026-12-01", target_type="keyword"))
        for group, items in [("hourly", ("a", "b")), ("weekly", ("a",))]:
            self.fixture(Job(40, SID, DAY, group_type=group, items=items))
        self.fixture(Job(66, SID, "2026-12-06", country="US"))
        entries = self.report()["endpoints"]
        self.assertEqual(entries[0]["local"]["missing_scope_periods"], 24)
        empty = entries[14]["local"]
        self.assertEqual((empty["empty_scope_periods"], empty["nonempty_scope_periods"]), (1, 0))
        self.assertEqual(empty["variants"][0]["missing_or_blocked"], [DAY])
        self.assertEqual(empty["variants"][1]["empty"], [DAY])
        self.assertEqual(entries[52]["local"]["closed_scope_periods"], 1)
        self.assertEqual(entries[39]["local"]["variants"][1]["known_objects_not_checked"], {DAY: 1})
        self.assertIn("object_inventory_unverified", entries[39]["gaps"])
        week = entries[65]["local"]
        self.assertEqual(week["closed_scope_periods"], 1)
        self.assertEqual(week["nonempty_scope_periods"], 0)

    def test_incomplete_and_conflicting_pages(self):
        folder, pages = self.fixture(Job(3, SID, DAY), (5, 1))
        (folder / "0000001.receipt.json").unlink()
        other, _ = self.fixture(Job(4, SID, DAY))
        (other / "receipt.json").unlink()
        write(other / "pending.json", {})
        third, _ = self.fixture(Job(5, SID, DAY), observed="2026-12-13T12:00:00Z")
        write(third / "invalid.json", {"reason": "unexpected_credentials"})
        entries = self.report()["endpoints"]
        self.assertIn("receipt_mismatch", entries[2]["local"]["issues"])
        self.assertIn("no_final_receipt", entries[3]["local"]["issues"])
        self.assertIn("pending", entries[3]["local"]["issues"])
        self.assertIn("unexpected_credentials", entries[4]["local"]["issues"])
        self.assertEqual(entries[4]["local"]["observed"]["freshness"], "future")
        self.assertFalse(any(e["local"]["closed_scope_periods"] for e in entries))
        pages[-1]["page"] = 3
        write(folder / "receipt.json", pages)
        self.assertIn("page_gap", self.report()["endpoints"][2]["local"]["issues"])

    def test_redaction_and_ledger_errors_are_not_dated_receipts(self):
        self.fixture(Job(45, SID, DAY, items=("ABC1234567",)))
        ledger = [{"id": 1, "scope": "sensitive-request-id", "failed": code} for code in
                  ("http_403", "http_422", "provider_102", "provider_3001008", "secret-exception")]
        ledger.append({"missing": {"38": "department_scope_required"}})
        (self.root / "ledger.jsonl").write_text("\n".join(map(json.dumps, ledger)) + "\n{", encoding="utf8")
        json_file, csv_file = self.base / "audit.json", self.base / "audit.csv"
        with patch("lx_coverage.connect") as db, patch("builtins.print"):
            coverage.main(["--root", str(self.root), "--store", STORE, "--sid", str(SID),
                           "--start", DAY, "--end", DAY, "--as-of", ASOF,
                           "--json", str(json_file), "--csv", str(csv_file)])
        db.assert_not_called()
        for path in (json_file, csv_file):
            text = path.read_text("utf-8-sig")
            for secret in ("ABC1234567", "secret-exception", "sensitive-request-id", STORE, str(SID)):
                self.assertNotIn(secret, text)
        with csv_file.open(encoding="utf-8-sig", newline="") as fp:
            self.assertEqual(len(list(csv.DictReader(fp))), 66)
        report = json.loads(json_file.read_text("utf8"))
        self.assertEqual(report["scan_warnings"], {"unreadable_ledger_line": 1})
        first = report["endpoints"][0]
        self.assertEqual(first["local"]["batches"], 0)
        for code in ("auth_or_permission", "request_or_parameter", "rejected_provider_102",
                     "rate_limit", "unclassified_failure"):
            self.assertIn(code, first["ledger_unscoped"])

    def test_pg_snapshot_restricts_store_window_and_uses_read_only(self):
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = []
        coverage.pg_snapshot(db, STORE, SID, START, START)
        calls = db.execute.call_args_list
        self.assertIn("READ ONLY", calls[0].args[0])
        self.assertIn("v6.sys_contract", calls[1].args[0])
        self.assertIn("v6.sys_batch", calls[2].args[0])
        self.assertNotIn(STORE, calls[2].args[0])
        self.assertEqual(calls[2].args[1][:2], (STORE, SID))

    def test_newer_contract_can_block_older_accepted_batch(self):
        job = Job(3, SID, DAY)
        _, pages = self.fixture(job)
        latest = "lx-ads/2.0.0"
        versions = (VERSION, latest)
        overrides = {v: {**load_contract(), "version": v} for v in versions}
        definition = overrides[VERSION]["endpoints"][2]
        registry = {(v, 3): (job.path, digest(canonical(definition)), definition) for v in versions}
        scope = scope_of(job.path, pages[0]["request"])
        rows = []
        for v, state in zip(versions, ("captured", "partial")):
            version = CONTRACT.split("+")[0] + "+" + v
            batch = coverage.batch_id(STORE, job.path, pages, version)
            rows.append([job.path, scope, START, START, OBSERVED, None, 1, 5, 5, state, OBSERVED,
                         "response", version, batch, int(state == "partial")])
        with patch.object(coverage, "SUPPORTED", versions), patch.object(
                coverage, "load_contract", side_effect=lambda v=VERSION: overrides[v]):
            entry = self.report(pg=(registry, rows))["endpoints"][2]
        self.assertEqual(entry["pg_superseded_batches"], 1)
        self.assertEqual(entry["pg_matched_batches"], 1)
        self.assertEqual(entry["pg_unmatched_batches"], 0)
        self.assertEqual(entry["pg_blocked_matches"], 1)
        self.assertEqual(entry["pg"]["states"], {"partial": 1})
        self.assertEqual(entry["pg"]["nonempty_scope_periods"], 0)
        self.assertEqual(entry["pg"]["records"], 5)

    def test_pg_contract_and_batch_match_do_not_clear_quarantine(self):
        job = Job(3, SID, DAY)
        _, pages = self.fixture(job)
        scope = scope_of(job.path, pages[0]["request"])
        expected_id = coverage.batch_id(STORE, job.path, pages)
        entry = load_contract()["endpoints"][2]
        good = (job.path, digest(canonical(entry)), entry)
        row = [job.path, scope, START, START, OBSERVED, None, 1, 5, 5, "quarantine",
               OBSERVED, "response", CONTRACT, expected_id, 1]
        output = self.report(pg=({(VERSION, 3): good}, [row]))["endpoints"][2]
        self.assertEqual(output["pg_contract"], "matched")
        self.assertEqual(output["pg_matched_batches"], 1)
        self.assertEqual(output["pg_blocked_matches"], 1)
        self.assertIn("quarantine", output["pg"]["issues"])
        self.assertEqual(output["pg"]["nonempty_scope_periods"], 0)
        row[9], row[13], row[14] = "captured", "different", 0
        output = self.report(pg=({(VERSION, 3): (job.path, "", entry)}, [row]))["endpoints"][2]
        self.assertEqual(output["pg_contract"], "mismatch")
        self.assertEqual(output["pg_unmatched_batches"], 1)
        self.assertIn("missing_pg_batch", output["gaps"])
        row[3] = date(2026, 12, 12)
        output = self.report(pg=({}, [row]), end=row[3])["endpoints"][2]
        self.assertEqual(output["pg"]["missing_scope_periods"], 2)
        self.assertIn("undated_or_multiday", output["pg"]["issues"])


if __name__ == "__main__":
    unittest.main()
