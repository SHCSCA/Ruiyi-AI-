"""Coverage for scope-bound, idempotent local intake."""
from datetime import date
import hashlib
import json
from subprocess import CompletedProcess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lingxing_capture_batch import plan
from lingxing_local_sync import REMOTE_RECEIVE, invoke_ssh, receive
from reconcile_30d import ScopeError
from test_assemble_reconciliation import SID, SPEC, source
from warehouse import DSN_ENV, LISTING_ENV, SCOPE_ENV


class LocalIntakeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scope = self.root / "scope.json"
        self.scope.write_text(json.dumps(SPEC), encoding="utf-8")
        self.listing = self.root / "listing.json"
        self.listing.write_text("{}", encoding="utf-8")
        self.env = {SCOPE_ENV: str(self.scope), LISTING_ENV: str(self.listing), DSN_ENV: "db"}
        self.report_day = date(2026, 11, 29)
        self.payload = {"purpose": "lingxing_local_intake", "sid": SID,
                        "scope_sha256": hashlib.sha256(self.scope.read_bytes()).hexdigest(),
                        "start_date": self.report_day.isoformat(), "end_date": self.report_day.isoformat()}

    def bundle(self, sources):
        report = {"purpose": "source_probe", "marketplace": "US", "currency": "USD",
                  "timezone": "America/Los_Angeles", "report_date": self.report_day.isoformat(),
                  "sid": SID, "sources": sources}
        return json.dumps({**self.payload, "reports": [report]}).encode()

    def test_partial_capture_archives_without_warehouse_publication(self):
        raw = self.bundle({})
        with patch("lingxing_local_sync.publish_captures") as publish:
            first = receive(raw, self.root, self.env)
            second = receive(raw, self.root, self.env)
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "evidence_saved")
        self.assertEqual((self.root / first["receipt"] / "receipt.json").read_bytes(), raw)
        publish.assert_not_called()

    def test_complete_batch_uses_existing_warehouse_loader_and_current_scope(self):
        sources = {name: source([]) for name in plan(self.report_day, 1)[self.report_day]}
        raw = self.bundle(sources)
        with patch("lingxing_local_sync.publish_captures", return_value={"days": 1}) as publish:
            result = receive(raw, self.root, self.env)
        self.assertEqual(result["status"], "published")
        publish.assert_called_once_with("db", (self.scope, self.listing, None), self.root / result["receipt"],
                                        self.report_day, self.report_day, expected_sid=SID)
        self.scope.write_text(json.dumps(SPEC, indent=2), encoding="utf-8")
        with self.assertRaisesRegex(ScopeError, "试点范围"):
            receive(raw, self.root, self.env)

    def test_ssh_returns_a_saved_receipt_when_warehouse_commit_is_pending(self):
        args = SimpleNamespace(port=22, identity_file=self.root / "identity",
                               known_hosts=self.root / "known_hosts", target="pilot@receiver")
        receipt = {"status": "warehouse_pending", "receipt": "test", "reason": "父体与试点范围不同"}
        result = CompletedProcess([], 1, stdout=json.dumps(receipt).encode(), stderr=b"")
        with patch("lingxing_local_sync.subprocess.run", return_value=result):
            self.assertEqual(invoke_ssh(args, REMOTE_RECEIVE, b"bundle"), receipt)


if __name__ == "__main__":
    unittest.main()
