"""Offline #53 campaign slicing. No external calls, spool locks or database."""
from __future__ import annotations

import copy
import gzip
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lx_collect as collector
from lx_collect_routes import Job
from v6_bulk import read_wire, source
from v6_ingest_spool import restore_job
from v6_metrics import InvalidEvidence


DAY = "2026-12-07"
STAMP = DAY + "T11:02:03-08:00"
ID = 9007199254740993


def job(campaign_id=None, kind="keyword"):
    return Job(53, 8, DAY, profile_id=9, target_type=kind, campaign_id=campaign_id)


def row(campaign_id=ID, target_id=4):
    return dict(profile_id=9, campaign_id=campaign_id, ad_group_id=None, target_id=target_id,
                negative_type="negativeKeyword", negative_text="sample",
                negative_match_type="negativeExact", state="enabled")


def fixture(root, route):
    folder = root / route.key
    folder.mkdir()
    data = dict(code=0, data=[row(route.campaign_id)], total=1)
    raw = collector._encode(data)
    notice = collector._receipt(route, route.request(1000, 1, 0, None), STAMP,
                                collector._Progress(), data, raw, 1000)
    manifest = dict(scope_key=route.key, scope=route.scope, pages=1, records=1, total=1,
                    status="complete", failure=None, pagination_complete=True, publishable=False)
    (folder / "manifest.json").write_bytes(collector._encode(manifest))
    (folder / "0000001.json.gz").write_bytes(gzip.compress(raw, mtime=0))
    (folder / "0000001.receipt.json").write_bytes(collector._encode(notice))
    (folder / "receipt.json").write_bytes(collector._encode([{**notice, "capture_state": "complete"}]))
    return folder, notice


class CampaignScope(unittest.TestCase):
    def test_unfiltered_wire_identity_is_unchanged(self):
        for kind in ("keyword", "target"):
            route = job(kind=kind)
            filters = dict(sid=8, target_type=kind)
            scope = dict(endpoint_id=53, endpoint="/pb/openapi/newad/spNegativeTargetsOrKeywords",
                         sid=8, profile_id="9", kind="snapshot", filters=filters, report_date=None)
            key = hashlib.sha256(json.dumps(scope, ensure_ascii=False, sort_keys=True,
                                            separators=(",", ":")).encode()).hexdigest()
            self.assertEqual(route.filters, filters)
            self.assertEqual(route.scope, scope)
            self.assertEqual(route.key, key)
            self.assertEqual(route.request(1000, 1, 0, None), {**filters, "length": 1000})
            self.assertEqual(route.request(1000, 2, 1000, "next"),
                             {**filters, "length": 1000, "next_token": "next"})

    def test_campaign_partition_is_part_of_every_request_and_scope(self):
        routes = [job(), job(ID), job(ID + 1), job(ID, "target")]
        self.assertEqual(len({r.key for r in routes}), len(routes))
        self.assertEqual(job(str(ID)).key, job(ID).key)
        for r in routes[1:]:
            self.assertEqual(r.scope["filters"]["campaign_id"], r.campaign_id)
            for page, cursor in ((1, None), (2, "cursor")):
                params = r.request(1000, page, (page - 1) * 1000, cursor)
                self.assertIs(type(params["campaign_id"]), int)
                self.assertEqual(params["campaign_id"], r.campaign_id)
                self.assertNotIn("campaign_ids", params)
                self.assertEqual(params["target_type"], r.target_type)
                self.assertEqual(params.get("next_token"), cursor)

    def test_exact_single_id_only(self):
        for invalid in (0, -1, True, "1e1", 23.0, "01", "1 ", " 1", "+1", [], (1, 2)):
            with self.assertRaises(ValueError):
                job(invalid)
        with self.assertRaises(ValueError):
            Job(48, 8, DAY, campaign_id=ID)
        with self.assertRaises(ValueError):
            Job(53, 8, DAY, target_type="keyword", campaign_ids=(ID,))
        hourly = Job(26, 8, DAY, profile_id=9, campaign_ids=(ID,))
        self.assertEqual(hourly.filters["campaign_ids"], [ID])

    def test_different_campaign_or_profile_never_matches(self):
        route = job(ID)
        collector._check_scopes(route, [row(), row(str(ID))])
        collector._check_scopes(route, [])
        for invalid in (None, ID - 1, float(ID), True, " " + str(ID)):
            with self.assertRaisesRegex(collector.CaptureError, "campaign_mismatch"):
                collector._check_scopes(route, [row(), row(invalid)])
        for invalid in (None, 10):
            with self.assertRaisesRegex(collector.CaptureError, "profile_mismatch"):
                collector._check_scopes(route, [{**row(), "profile_id": invalid}])

    def test_total_change_is_still_fatal_for_one_partition(self):
        progress = collector._Progress()
        progress.advance(job(ID), {"total": 2, "next_token": "cursor"}, [row()], 1)
        with self.assertRaisesRegex(collector.CaptureError, "total_drift"):
            progress.advance(job(ID), {"total": 3, "next_token": "another"}, [row(ID, 5)], 1)
        fresh = collector._Progress()
        fresh.advance(job(ID + 1), {"total": 1}, [row(ID + 1)], 1)
        self.assertEqual(fresh.status, "complete")

    def test_restore_and_bulk_are_isolated_even_on_forged_pages(self):
        with tempfile.TemporaryDirectory() as root:
            first, notice = fixture(Path(root), job(ID))
            other, _ = fixture(Path(root), job(ID + 1))
            self.assertEqual(restore_job(notice, 8), job(ID))
            forged = copy.deepcopy(notice)
            forged["scope"]["filters"]["campaign_id"] = ID + 1
            with self.assertRaisesRegex(InvalidEvidence, "job_identity_mismatch"):
                restore_job(forged, 8)
            forged["scope"]["filters"]["campaign_id"] = str(ID)
            with self.assertRaisesRegex(InvalidEvidence, "invalid_campaign_scope"):
                restore_job(forged, 8)
            a, b = source(first, "store", 8), source(other, "store", 8)
            self.assertNotEqual(a.batch, b.batch)
            self.assertFalse(read_wire(a, 1, 0, None).blocked)
            (first / "0000001.json.gz").write_bytes((other / "0000001.json.gz").read_bytes())
            with self.assertRaisesRegex(collector.CaptureError, "campaign_mismatch"):
                read_wire(a, 1, 0, None)
            (first / "invalid.json").write_bytes(b"{}")
            with self.assertRaisesRegex(InvalidEvidence, "rejected_or_pending_capture"):
                source(first, "store", 8)
            self.assertFalse(read_wire(b, 1, 0, None).blocked)
