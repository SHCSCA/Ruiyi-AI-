"""Coverage for scope-bound, idempotent local intake."""
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
import gzip
import hashlib
import io
import json
import os
from subprocess import CompletedProcess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from assemble_reconciliation import PACIFIC
from lingxing_backfill_queue import DB_ENV, scheduled_jobs
from lingxing_capture_batch import plan
from lingxing_local_sync import REMOTE_RECEIVE, SCHEDULE_STATUS, invoke_ssh, main, receive
from lingxing_sources_probe import PRODUCT_PERFORMANCE, SALES_TYPES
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

    def test_hourly_dispatch_returns_a_successful_ssh_exit_code(self):
        request = gzip.compress(json.dumps({"purpose":SCHEDULE_STATUS,"hourly":True}).encode())
        dispatch = {"status":"hourly_ready","job":{"ticket":"fixture"}}
        with (patch("lingxing_local_sync.sys.stdin",SimpleNamespace(buffer=io.BytesIO(request))),
              patch("lingxing_local_sync.receive",return_value=dispatch), redirect_stdout(io.StringIO()) as output):
            self.assertEqual(main(["receive"]),0)
            self.assertEqual(json.loads(output.getvalue()),dispatch)

    @unittest.skipUnless(os.name == "posix", "scheduled intake is received by the Linux test host")
    def test_scheduled_local_receipt_completes_once_and_links_the_exact_window(self):
        queue = self.root / "queue.sqlite3"
        self.env[DB_ENV] = str(queue)
        now = datetime(2026,11,30,8,tzinfo=PACIFIC)
        query = json.dumps({"purpose": SCHEDULE_STATUS}).encode()
        before_due = receive(query,self.root,self.env,now=now.replace(hour=1))
        self.assertEqual(before_due,{"status":"idle","scheduler":"waiting_time"})
        dispatch = receive(query,self.root,self.env,now=now)
        job = dispatch["job"]
        self.assertEqual((job["start_date"],job["end_date"],job["scheduled_for"]),
                         ("2026-11-16","2026-11-29","2026-11-30"))
        schedule = plan(self.report_day,14)
        when = now-timedelta(hours=1)
        reports = []
        for day,names in schedule.items():
            sources = (*names,*SALES_TYPES,PRODUCT_PERFORMANCE)
            if day == self.report_day:
                sources = (*sources,"listing","fba_inventory")
            payload = json.loads(self.bundle({
                name: source([],collected_from=when.isoformat(),collected_to=when.isoformat()) for name in sources
            }))
            reports.append({**payload["reports"][0],"report_date":str(day)})
        raw = json.dumps({**self.payload,"local_job":job["id"],"start_date":job["start_date"],
                          "reports":reports}).encode()
        with (patch("lingxing_local_sync.publish_captures",return_value={"store_id":SPEC["store_id"]}) as publish,
              patch("lingxing_local_sync.publish_operating_days",return_value={"status":"ready"}),
              patch("lingxing_local_sync.audit_job",return_value={"windows":{7:{"status":"passed"}}}) as audit):
            result = receive(raw,self.root,self.env,now=now)
            duplicate = receive(raw,self.root,self.env,now=now)
        self.assertEqual(result["status"],"published")
        self.assertTrue(duplicate["already_complete"])
        publish.assert_called_once()
        audit.assert_called_once()
        self.assertEqual(audit.call_args.kwargs["scheduled_job_id"],job["id"])
        self.assertEqual(set(audit.call_args.kwargs["day_sources"]),{str(day) for day in schedule})
        job_record = scheduled_jobs(queue,now.date(),now.date())[str(now.date())]
        self.assertEqual((job_record["status"],job_record["completed_days"]),("complete",14))


if __name__ == "__main__":
    unittest.main()
