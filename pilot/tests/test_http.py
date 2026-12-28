import csv
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from w7_legacy_http import MAX_BYTES, SAMPLE, app


class HttpTests(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, RUIYI_PILOT_BACKEND="sqlite",
                                     RUIYI_PILOT_DB=str(Path(work) / "test.db")))
        self.client = self.enterContext(TestClient(app))
        self.day = {"store_id": "DEMO", "report_date": "2026-11-29"}

    def send(self, store, source, data):
        return self.client.post("/api/import", params={"store_id": store, "source": source},
                                content=data, headers={"Content-Type": "text/csv"})

    def test_sample_import_and_export(self):
        payload = self.client.get("/sample.csv").content
        self.assertEqual(self.send("DEMO", "sample", payload).json()["inserted"], 2)
        self.assertEqual(self.send("DEMO", "sample", payload).json()["unchanged"], 2)
        response = self.client.get("/api/daily", params=self.day).json()
        self.assertEqual(response["totals"]["spend"], "60.00")
        self.assertEqual(response["totals"]["ad_orders"], 2)
        self.assertEqual(response["totals"]["ad_units"], 3)
        downloaded = self.client.get("/api/daily.csv", params=self.day)
        self.assertEqual(downloaded.status_code, 200)
        rows = list(csv.DictReader(io.StringIO(downloaded.content.decode("utf-8-sig"))))
        self.assertEqual([r["ad_group_id"] for r in rows], ["G-DEMO-01", "G-DEMO-02"])

    def test_real_import_and_missing_orders(self):
        file = SAMPLE.read_bytes().replace(b"DEMO,", b"STORE,").replace(b"36.00,2,", b"36.00,,")
        self.assertEqual(self.send("STORE", "upload", file).status_code, 200)
        report = self.client.get("/api/daily", params={**self.day, "store_id": "STORE"}).json()
        self.assertEqual(report["source"], "upload")
        self.assertIsNone(report["totals"]["ad_orders"])
        self.assertIsNone(report["totals"]["cvr"])

    def test_sample_isolation_and_empty_report(self):
        contents = SAMPLE.read_bytes()
        for store, source in (("DEMO", "upload"), ("STORE", "sample"), ("STORE", "upload")):
            self.assertEqual(self.send(store, source, contents).status_code, 422)
        self.assertEqual(self.send("DEMO", "sample", contents + b"\n").status_code, 422)
        self.assertEqual(self.send("STORE", "upload", b"a" * (MAX_BYTES + 1)).status_code, 413)
        self.assertEqual(self.client.get("/api/daily.csv", params=self.day).status_code, 404)
