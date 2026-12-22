"""Read-only route inventory and restart behavior, without store credentials."""
import gzip
import hashlib
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lingxing_openapi_probe import OpenApi, RateLimitError
from lx_collect import CaptureError, Job, collect, iter_pages, jobs_for_day, plan_for_day
from lx_collect_routes import CATALOG_ONLY, PATHS
from lx_contract import load_contract

DAY = "2026-12-06"
SID = 42
TOKEN = "not-a-live-session"


def response(rows, total=None, cursor=None):
    obj = {"code": 0, "total": len(rows) if total is None else total, "data": rows}
    if cursor:
        obj["next_token"] = cursor
    return obj


def campaign(cid):
    return {"campaign_id": cid, "profile_id": "123456789012345678", "report_date": DAY}


class AdvertisingContracts(unittest.TestCase):
    def test_all_ids_are_classified_and_no_extra_path_can_be_posted(self):
        jobs, skipped = plan_for_day(
            SID, DAY, profile_id="123", campaign_ids={"sp": [8], "sb": [9], "sd": [10]},
            asins=["B012345678"], mskus=["SKU-1"], department_scope=True, advertiser_ids=[999], country="US",
        )
        full = {e["id"]: e["path"] for e in load_contract()["endpoints"] if e["path"]}
        self.assertEqual(full, dict(PATHS))
        self.assertEqual({j.endpoint_id: j.path for j in jobs}, full)
        self.assertEqual(len(skipped), 11)
        self.assertEqual(set(skipped), CATALOG_ONLY)
        self.assertEqual(len({j.key for j in jobs}), len(jobs))
        with self.assertRaises(ValueError):
            jobs_for_day(SID, DAY, ids=[18])
        for rogue in (True, 67, 0, "/some/other/route", 18):
            with self.subTest(rogue=rogue), self.assertRaises(ValueError):
                Job(rogue, SID, DAY)
        with self.assertRaises(ValueError):
            Job(1, SID, DAY, sponsored_type="sb", operate_type="portfolios")
        with self.assertRaises(ValueError):
            Job(38, SID, DAY)

    def test_filters_and_capture_grain(self):
        jobs, skipped = plan_for_day(SID, DAY)
        self.assertEqual(sum(j.endpoint_id == 1 for j in jobs), 25)
        self.assertEqual(skipped[41], "profile_required")
        for i in (10, 15, 53):
            self.assertEqual({j.filters["target_type"] for j in jobs if j.endpoint_id == i}, {"keyword", "target"})
        self.assertIsNone(Job(48, SID, DAY).scope["report_date"])
        self.assertNotIn("report_date", Job(48, SID, DAY).filters)
        self.assertEqual(Job(14, SID, DAY).filters["target_type"], "ALL")
        self.assertEqual(Job(56, SID, DAY).filters["targeting_type"], "ALL")
        self.assertEqual(jobs_for_day(SID, "2026-12-08", ids=[66], country="US")[0].report_date, DAY)
        pages = jobs_for_day(SID, DAY, ids=[29], profile_id=888, campaign_ids={"sp": list(range(1, 52))})
        self.assertEqual([len(j.filters["campaign_ids"]) for j in pages], [50, 1])
        self.assertEqual(pages[0].filters["agg_dimension"], "all_ad_target_placement")
        jobs = jobs_for_day(SID, DAY, ids=[45], asins=[f"B{n:09d}" for n in range(11)])
        self.assertEqual([len(j.items) for j in jobs], [10, 1])
        self.assertEqual(jobs[0].request(25, 2, 25, None)["page"], 2)


class AdvertisingCapture(unittest.TestCase):
    def setUp(self):
        # Model the collecting host using the existing offline HTTP fixtures.
        self.enterContext(patch("lingxing_openapi_probe.WINDOWS_CLIENT",False))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "new"
        self.pages = []
        self.calls = []
        self.delays = []
        self.job = Job(3, SID, DAY)

        def handler(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.host, "openapi.lingxing.com")
            self.assertEqual(request.url.path, self.job.path)
            self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)
            self.calls.append(json.loads(request.content))
            data = self.pages.pop(0)
            if isinstance(data, bytes):
                return httpx.Response(200, content=data)
            if isinstance(data, int):
                return httpx.Response(data)
            return httpx.Response(200, json=data)

        transport = httpx.Client(transport=httpx.MockTransport(handler))
        self.addCleanup(transport.close)
        self.api = OpenApi(transport, "0123456789abcdef", "fake", clock=lambda: 1795852800, sleep=self.delays.append)

    def capture(self, **kwargs):
        return collect(self.api, TOKEN, self.job, self.root, delay=0, **kwargs)

    def test_exact_wire_bytes_cursor_hash_resume_and_idempotency(self):
        raw = (b'{"code":0, "data":[{"campaign_id":987654321987654321,"profile_id":"1",'
               b'"report_date":"2026-12-06","cost":1.1234567891234567890}],"total":2,"next_token":"next-a"}')
        self.pages = [raw, response([campaign(2)], 2, "last-page-also-has-a-token")]
        self.assertEqual(self.capture(max_pages=1)["status"], "partial")
        index = self.root / self.job.key / "receipt.json"
        self.assertFalse(index.exists())
        self.assertEqual(self.capture()["status"], "complete")
        self.assertEqual([item["capture_state"] for item in json.loads(index.read_text("utf8"))],
                         ["complete", "complete"])
        self.assertEqual(self.capture()["records"], 2)
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn("offset", self.calls[1])
        self.assertEqual(self.calls[1]["next_token"], "next-a")
        stored = list(iter_pages(self.root, self.job))
        first, second = stored
        self.assertEqual(first[1], raw)
        self.assertEqual(first[0]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(second[0]["request"]["cursor_sha256"], hashlib.sha256(b"next-a").hexdigest())
        self.assertNotIn(TOKEN, json.dumps(second[0]))
        self.assertNotIn("next-a", json.dumps(second[0]))
        self.assertEqual(first[0]["page"], 1)
        self.assertTrue(second[0]["pagination_complete"])
        self.assertFalse(self.capture()["publishable"])

    def test_sink_must_acknowledge_before_following_cursor(self):
        self.pages = [response([campaign(1)], 2, "two"), response([campaign(2)], 2)]
        with self.assertRaisesRegex(CaptureError, "sink_not_committed"):
            self.capture(sink=lambda *_: False)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue((self.root / self.job.key / "pending.json").exists())
        committed = []
        self.capture(sink=lambda meta, raw: committed.append(meta["page"]))
        self.assertEqual(committed, [1, 2])
        self.assertEqual(len(self.calls), 2)

    def test_sb_campaign_alias_is_scoped_and_preserved(self):
        self.job = Job(1, SID, DAY, sponsored_type="sb", operate_type="campaigns")
        row = {"sponsored_type": "sb", "operate_type": "sbCampaigns", "operate_time": DAY + " 08:15:00"}
        self.pages = [response([row])]
        self.assertEqual(self.capture()["status"], "complete")
        _, raw = next(iter_pages(self.root, self.job))
        self.assertEqual(json.loads(raw)["data"], [row])
        for number, (channel, operation, changed) in enumerate([
            ("sp", "campaigns", {"sponsored_type": "sp"}),
            ("sb", "keywords", {}),
            ("sb", "campaigns", {"sponsored_type": "sd"}),
            ("sb", "campaigns", {"operate_time": "2026-12-07 08:15:00"}),
            ("sb", "campaigns", {"operate_type": "sbCampaign"}),
        ]):
            self.job = Job(1, SID, DAY, sponsored_type=channel, operate_type=operation)
            self.pages = [response([{**row, **changed}])]
            with self.subTest(number=number), self.assertRaisesRegex(CaptureError, "operation_scope_mismatch"):
                collect(self.api, TOKEN, self.job, self.root / str(number), delay=0)

    def test_auto_rule_count_is_page_local(self):
        self.job = Job(2, SID, DAY)
        self.pages = [response([{"actionAt": DAY + " 01:15:01"}, {"actionAt": DAY + " 02:00:01"}], 2, "again"),
                      response([{"actionAt": DAY + " 03:10:01"}], 1)]
        result = self.capture()
        self.assertEqual(result["total"], 3)
        self.assertEqual(self.calls[1]["nextToken"], "again")
        self.assertEqual(self.calls[1]["limit"], 100)
        self.assertNotIn("next_token", self.calls[1])
        rows = list(iter_pages(self.root, self.job))
        self.assertIsNone(rows[0][0]["total"])
        self.assertEqual(rows[1][0]["total_scope"], "page")
        self.assertEqual(rows[1][0]["total"], 3)

    def test_aggregate_and_nested_analytics(self):
        self.job = Job(40, SID, DAY, items=("A",), group_type="hourly")
        self.pages = [{"code": 0, "total": 0, "data": {"list": [{"key": "sub_total"}]}}]
        self.assertEqual(self.capture()["records"], 1)
        self.job = Job(46, SID, DAY, items=("B012345678",))
        self.pages = [{"code": 0, "total": 2, "data": {"list": [{"key": k}], "total": 2}} for k in "AB"]
        self.assertEqual(self.capture(page_size=1)["total"], 2)
        self.assertEqual(self.calls[-1]["page"], 2)

    def test_offset_counts_actual_rows_and_empty_is_not_complete(self):
        self.job = Job(22, SID, DAY)
        # Endpoint 22 is target-grained. The second page can belong to the same campaign.
        self.pages = [response([dict(campaign(1), ad_group_id=21, target_id=n)], 2) for n in (42, 43)]
        self.assertEqual(self.capture()["records"], 2)
        self.assertEqual(self.calls[1]["offset"], 1)
        self.job = Job(21, SID, DAY)
        self.pages = [response([])]
        result = self.capture()
        self.assertEqual(result["status"], "empty")
        self.assertFalse(result["publishable"])

    def test_bad_pages_require_new_batch_and_retain_evidence(self):
        first = response([campaign(1)], 2, "new")
        cases = {
            "cursor_loop": [first, response([campaign(2)], 2, "new")],
            "total_drift": [first, response([campaign(2)], 3, "different")],
            "repeated_page": [first, first],
            "duplicate_identity": [response([campaign(1), dict(campaign(1), cost=99)])],
            "missing_cursor": [response([campaign(1)], 3)],
            "missing_or_extra_rows": [response([], 2)],
            "day_mismatch": [response([dict(campaign(1), report_date="2026-12-05")])],
            "partial_provider_error": [dict(response([campaign(1)]), error_details=["partial"])],
        }
        for code, pages in cases.items():
            with self.subTest(reason=code):
                self.root = self.root.parent / code
                self.pages = list(pages)
                with self.assertRaisesRegex(CaptureError, code):
                    self.capture()
                folder = self.root / self.job.key
                self.assertTrue((folder / "invalid.json").exists())
                self.assertTrue(any(folder.glob("*.rejected.json.gz")))
                with self.assertRaisesRegex(CaptureError, "new_batch_required"):
                    self.capture()

    def test_staged_integrity_revalidated(self):
        self.pages = [response([campaign(1)])]
        self.capture()
        path = self.root / self.job.key / "0000001.json.gz"
        path.write_bytes(gzip.compress(json.dumps(response([campaign(2)])).encode()))
        with self.assertRaisesRegex(CaptureError, "page_evidence_mismatch"):
            list(iter_pages(self.root, self.job))

    def test_no_credentials_or_ambiguous_json_in_spool(self):
        for name, body in (("credentials", response([dict(campaign(1), access_token="secret-value")])),
                           ("duplicate", b'{"code":0,"data":[],"data":[],"total":0}')):
            self.root = self.root.parent / name
            self.pages = [body]
            with self.assertRaises(CaptureError):
                self.capture()
            folder = self.root / self.job.key
            self.assertFalse(any(folder.glob("*.gz")))
            self.assertNotIn("secret-value", (folder / "invalid.json").read_text("utf8"))

    def test_denial_throttle_and_redirects_stop_with_safe_status(self):
        self.pages = [{"code": 403000, "message": "sensitive upstream message"}]
        with self.assertRaisesRegex(CaptureError, "provider_403000"):
            self.capture()
        self.assertNotIn("sensitive", (self.root / self.job.key / "manifest.json").read_text("utf8"))
        self.pages = [302]
        with self.assertRaisesRegex(CaptureError, "http_302"):
            self.capture()
        self.pages = [429] * 4
        with self.assertRaises(RateLimitError):
            self.capture()
        self.assertEqual([v for v in self.delays if v], [5, 15, 45])
        self.assertEqual(len(self.calls), 6)
