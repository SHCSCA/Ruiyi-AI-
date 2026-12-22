"""Offline M2 fixtures. No live job, DB credentials, network or collector lock."""
from __future__ import annotations

from contextlib import nullcontext
import gzip
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lx_collect as collector
import lx_contract as contract
import v6_bulk as bulk
from v6_metrics import InvalidEvidence

SID = 7
DAY = "2026-12-07"


def negative(identity, **changes):
    row = dict(profile_id=19, campaign_id=37, ad_group_id=None, target_id=identity,
               negative_type="negativeKeyword", negative_text="Original Term",
               negative_match_type="negativeExact", state="enabled")
    return {**row, **changes}


def spool(root, rows, *, total=None, target="keyword", endpoint=53):
    """Produce the exact collector receipt representation without acquiring its lock."""
    job = collector.Job(endpoint, SID, DAY, profile_id=19, target_type=target)
    folder = root / job.key
    folder.mkdir(exist_ok=True)
    progress = collector._Progress()
    total = sum(map(len, rows)) if total is None else total
    notices = []
    for i, block in enumerate(rows, 1):
        payload = dict(code=0, data=block, total=total, request_id=f"req-{i}")
        if progress.count + len(block) < total:
            payload["next_token"] = "opaque-cursor-" + str(i)
        params = job.request(10, i, progress.count, progress.cursor)
        raw = collector._encode(payload)
        notice = collector._receipt(job, params, f"{DAY}T14:29:{i:02}-08:00", progress,
                                    payload, raw, 10)
        notices.append(notice)
        (folder / notice["file"]).write_bytes(gzip.compress(raw, mtime=0))
        (folder / f"{i:07}.receipt.json").write_bytes(collector._encode(notice))
    summary = dict(scope_key=job.key, scope=job.scope, pages=progress.page, records=progress.count,
                   total=total, status=progress.status, failure=None,
                   pagination_complete=progress.status != "partial", publishable=False)
    (folder / "manifest.json").write_bytes(collector._encode(summary))
    if summary["pagination_complete"]:
        data = [{**item, "capture_state": progress.status} for item in notices]
        (folder / "receipt.json").write_bytes(collector._encode(data))
    return folder


class Bulk(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_complete_commitments_and_readback(self):
        folder = spool(self.root, [[negative(9007199254740993)], [negative(9007199254740994)]])
        src = bulk.source(folder, "store", SID)
        first = bulk.read_wire(src, 1, 0, None)
        second = bulk.read_wire(src, 2, 1, first.next_cursor)
        self.assertFalse(first.blocked or second.blocked)
        self.assertNotEqual(first.identities, second.identities)
        self.assertNotIn(first.next_cursor, bulk.canonical(second.meta))
        self.assertEqual(hashlib.sha256(first.next_cursor.encode()).hexdigest(),
                         second.meta["request"]["cursor_sha256"])
        self.assertEqual(second.meta["records_through_page"], 2)
        self.assertFalse((folder / ".lock").exists())
        db = MagicMock()
        stream = db.cursor.return_value.__enter__.return_value
        stream.__iter__.return_value = [
            (n, wire.meta, bulk._values(wire)[2], bulk._values(wire)[8], True, bulk._values(wire)[0])
            for n, wire in enumerate((first, second), 1)]
        self.assertEqual(bulk._aggregate_digest(db, src), bulk.digest((folder / "receipt.json").read_bytes()))
        (folder / "receipt.json").write_bytes(b"[]")
        with self.assertRaisesRegex(InvalidEvidence, "final_receipt"):
            bulk._aggregate_digest(db, src)

    def test_spool_versions_origin_and_cursor_chain(self):
        folder = spool(self.root, [[negative(11)], [negative(12)]])
        src = bulk.source(folder, "store", SID)
        self.assertNotEqual(src.batch, bulk.source(folder, "store", SID, contract.VERSION).batch)
        with self.assertRaises(ValueError):
            bulk.source(folder, "store", SID, "not-a-contract")
        with self.assertRaises(InvalidEvidence):
            bulk.source(folder, "store", SID + 1)
        with self.assertRaisesRegex(InvalidEvidence, "page_evidence_mismatch"):
            bulk.read_wire(src, 2, 1, "other-cursor")
        index = folder / "0000001.receipt.json"
        notice = contract.strict_loads(index.read_bytes())
        index.write_bytes(collector._encode({**notice, "contract_version": contract.V2_VERSION}))
        with self.assertRaisesRegex(InvalidEvidence, "unsupported_capture"):
            bulk.source(folder, "store", SID)

    def test_partial_to_full_and_no_new_snapshot_on_resume(self):
        folder = spool(self.root, [[negative(1)]], total=2)
        src = bulk.source(folder, "store", SID)
        self.assertEqual(bulk.read_wire(src, 1, 0, None).meta["status"], "partial")
        with self.assertRaisesRegex(InvalidEvidence, "capture_incomplete"):
            bulk._seal(None, src)
        full = spool(self.root, [[negative(1)], [negative(2)]])
        self.assertEqual(src.batch, bulk.source(full, "store", SID).batch)
        with self.assertRaisesRegex(InvalidEvidence, "capture_changed"):
            src.unchanged()

    def test_failures_cannot_be_replayed_or_sealed(self):
        folder = spool(self.root, [[negative(1)]])
        src = bulk.source(folder, "store", SID)
        for marker in ("invalid.json", "pending.json"):
            path = folder / marker
            path.write_bytes(b"{}")
            with self.assertRaises(InvalidEvidence):
                bulk.source(folder, "store", SID)
            with self.assertRaises(InvalidEvidence):
                bulk.read_wire(src, 1, 0, None)
            path.unlink()
        manifest = folder / "manifest.json"
        manifest.write_bytes(collector._encode({**src.manifest, "failure": "provider_error"}))
        with self.assertRaisesRegex(InvalidEvidence, "manifest_not_usable"):
            bulk.source(folder, "store", SID)
        manifest.write_bytes(collector._encode(src.manifest))
        stray = folder / "0000003.receipt.json"
        stray.write_bytes(b"{}")
        with self.assertRaisesRegex(InvalidEvidence, "unexpected_spool_file"):
            bulk._seal(None, src)
        stray.unlink()
        (folder / "receipt.json").unlink()
        with self.assertRaises(InvalidEvidence):
            bulk.source(folder, "store", SID)

    def test_zero_is_empty_and_wrong_scope_and_type_are_blocked(self):
        empty = bulk.source(spool(self.root, [[]]), "store", SID)
        self.assertEqual(bulk.read_wire(empty, 1, 0, None).meta["status"], "empty")
        wrong = bulk.source(spool(self.root, [[negative(42)]], target="target"), "store", SID)
        self.assertTrue(bulk.read_wire(wrong, 1, 0, None).blocked)
        bad = bulk.source(spool(self.root, [[negative(42, negative_text=None)]]), "store", SID)
        self.assertTrue(bulk.read_wire(bad, 1, 0, None).blocked)

    def test_bounded_range_rechecks_anchor_and_cannot_jump(self):
        folder = spool(self.root, [[negative(1)], [negative(2)], [negative(3)]])
        src = bulk.source(folder, "store", SID)
        first = bulk.read_wire(src, 1, 0, None)
        db = MagicMock(autocommit=True)
        db.info.transaction_status = 0
        db.execute.return_value.fetchone.return_value = (True,)
        with patch.object(bulk, "_open_batch", return_value=(1, 1, "partial", None)), \
                patch.object(bulk, "_stage") as stage, patch.object(bulk, "_seal") as seal, \
                patch.object(bulk, "_anchor", return_value=(1, first.next_cursor)) as anchor:
            result = bulk.ingest(db, folder, "store", SID, max_pages=1)
            anchor.assert_called_once_with(db, src, 1)
            self.assertEqual(stage.call_count, 1)
            self.assertEqual(stage.call_args.args[2].meta["page"], 2)
            seal.assert_not_called()
            self.assertEqual(result["state"], "partial")
            self.assertEqual(result["added_pages"], 1)
            with self.assertRaisesRegex(InvalidEvidence, "cannot_skip_pages"):
                bulk.ingest(db, folder, "store", SID, start_page=3)

    def test_checkpoint_needs_byte_exact_receipt_gzip_and_identities(self):
        src = bulk.source(spool(self.root, [[negative(1)]]), "store", SID)
        page = bulk.read_wire(src, 1, 0, None)
        db = MagicMock()
        db.transaction.return_value = nullcontext()
        saved = list(bulk._values(page))
        saved[1] = page.meta
        saved[-1] = page.issues
        db.execute.return_value.fetchone.return_value = tuple(saved)
        bulk._stage(db, src, page, replay=True)
        for index, value in ((1, {}), (7, b"other"), (9, []), (4, 99)):
            corrupt = saved.copy()
            corrupt[index] = value
            db.execute.return_value.fetchone.return_value = tuple(corrupt)
            with self.assertRaisesRegex(InvalidEvidence, "page_readback_mismatch"):
                bulk._stage(db, src, page, replay=True)

    def test_cross_page_duplicates_do_not_publish(self):
        src = bulk.source(spool(self.root, [[negative(1)]]), "store", SID)
        db = MagicMock()
        duplicate = MagicMock()
        duplicate.fetchone.return_value = (1,)
        finish = MagicMock()
        finish.fetchone.return_value = ("quarantine", "duplicate_identity")
        db.execute.side_effect = [None, None, None, duplicate, finish]
        with patch.object(bulk, "_aggregate_digest", return_value="a" * 64):
            self.assertEqual(bulk._seal(db, src), ("quarantine", "duplicate_identity"))
        self.assertIn("HAVING count(*)>1", db.execute.call_args_list[3].args[0])
        self.assertEqual(db.execute.call_args.args[1][0], "duplicate_identity")

    def test_projection_requires_complete_batch_and_exact_row(self):
        row = negative(9, extra={"nested": ["x", 2]})
        src = bulk.source(spool(self.root, [[row]]), "store", SID)
        wire = bulk.read_wire(src, 1, 0, None)
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = None
        with self.assertRaisesRegex(InvalidEvidence, "unavailable_page"):
            bulk.read_page(db, src.batch, 1)
        self.assertIn("v6.bulk_complete", db.execute.call_args.args[0])
        db.execute.return_value.fetchone.return_value = (
            wire.compressed, hashlib.sha256(wire.compressed).digest(), wire.meta["sha256"], 1)
        db.execute.return_value.fetchall.return_value = [(src.batch, 1, 1, row)]
        self.assertEqual(bulk.read_page(db, src.batch, 1)[0][-1], row)
        db.execute.return_value.fetchall.return_value = [(src.batch, 1, 1, {})]
        with self.assertRaisesRegex(InvalidEvidence, "projection_readback_mismatch"):
            bulk.read_page(db, src.batch, 1)
