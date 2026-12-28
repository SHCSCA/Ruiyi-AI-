"""W6 narrow evidence gates. No server, account or actual signing credentials used."""
import copy
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import lx_contract as contract
import v6_readiness as readiness
import w6_history as history


class ContractDirectory(unittest.TestCase):
    def test_historical_bytes_normalized_digest_and_all_endpoint_identities(self):
        blob = contract.v3_bytes(contract.V3_CONTRACT_PATH)
        self.assertEqual(sha256(blob).hexdigest(), contract.V3_SHA256)
        bundle = contract.load_contract(contract.V3_VERSION)
        self.assertEqual(bundle, contract.strict_loads(blob))
        self.assertEqual(sha256(history.canonical(json.loads(blob))).hexdigest(), contract.V3_CANONICAL_SHA256)
        endpoints = bundle["endpoints"]
        baseline = contract.load_contract(contract.V2_VERSION)["endpoints"]
        self.assertEqual([r["id"] for r in endpoints], list(range(1, 67)))
        self.assertEqual([(r["id"], r["path"]) for r in endpoints],
                         [(r["id"], r["path"]) for r in baseline])
        self.assertEqual(sum(len(r["fields"]) for r in endpoints), 1430)
        self.assertEqual(sum(len(r["receipts"]) for r in endpoints), 208)
        with TemporaryDirectory() as folder:
            historical = Path(folder) / "historical.json"
            historical.write_bytes(blob.replace(b"\n", b"\r\n"))
            self.assertEqual(contract.v3_bytes(historical), blob)

    def test_bad_index_missing_or_changed_fragment_cannot_load(self):
        with TemporaryDirectory() as folder:
            index = Path(folder) / contract.V3_CONTRACT_PATH.name
            shutil.copyfile(contract.V3_CONTRACT_PATH, index)
            with self.assertRaises(ValueError):
                contract.v3_bytes(index)
            first = json.loads(index.read_bytes())["parts"][0]
            (index.parent / first["file"]).write_bytes(b"[]")
            with self.assertRaises(ValueError):
                contract.v3_bytes(index)
            index.write_bytes(index.read_bytes().replace(b"operations", b"../outside"))
            with self.assertRaises(ValueError):
                contract.v3_bytes(index)


def synthetic():
    rows = [dict(kind="daily_search", ordinal=i, count=1, reason="store_mismatch",
                 review_ref=f"fixture-{i}", destination="quarantine_locator_only",
                 original_row="confirmed", distinct_store_key="confirmed") for i in range(1, 8)]
    rows.append(dict(kind="legacy_session", ordinal=None, count=1, reason="excluded_sessions",
                     review_ref="fixture-8", destination="not_migrated", original_row="not_collected"))
    return dict(snapshot_ref="fixture", checked_at="2020-01-01T00:00:00+00:00", items=rows,
                counts=dict(itemized=8, outside_review=0, partial_sources=1),
                search_terms=dict(frozen_copy={"matching_locators": 7}), sessions=dict(stored_rows=0))


class CustodyGate(unittest.TestCase):
    def setUp(self):
        self.report = synthetic()
        self.key = Ed25519PrivateKey.generate()
        self.public = self.key.public_key().public_bytes_raw().hex()
        self.enterContext(patch.multiple(history,
                          M1_DATABASE=history.evidence_digest(self.report, frozen=False),
                          M1_FROZEN=history.evidence_digest(self.report, frozen=True)))
        self.form = history.unsigned_receipt(self.report, "a" * 64)

    def approve_fixture(self):
        payload = self.form["payload"]
        payload.update(custodian="test-custodian", signed_at="2020-01-02T00:00:00+00:00",
                       decision="retain_quarantine_and_exclusion", ownership_and_retention_record="fixture-A",
                       revocation_and_rotation_record="fixture-B")
        self.form["signature"] = self.key.sign(history.canonical(payload)).hex()

    def test_unsigned_and_wrong_authority_fail(self):
        self.assertFalse(history.verify(self.report, self.form, self.public))
        self.approve_fixture()
        self.assertTrue(history.verify(self.report, self.form, self.public))
        wrong = Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        self.assertFalse(history.verify(self.report, self.form, wrong))
        self.form["payload"]["items"][0]["review_ref"] = "modified"
        self.assertFalse(history.verify(self.report, self.form, self.public))

    def test_other_batch_extra_partial_or_session_row_never_covered(self):
        self.approve_fixture()
        for change in (lambda obj: obj.update(snapshot_ref="other"),
                       lambda obj: obj["counts"].update(partial_sources=2),
                       lambda obj: obj["counts"].update(outside_review=1),
                       lambda obj: obj["items"][2].update(ordinal=40),
                       lambda obj: obj["items"][2].update(reason="other"),
                       lambda obj: obj["items"][-1].update(destination="migrated"),
                       lambda obj: obj["sessions"].update(stored_rows=1)):
            variant = copy.deepcopy(self.report)
            change(variant)
            self.assertFalse(history.verify(variant, self.form, self.public))
        self.report["items"][0]["distinct_store_key"] = "pending"
        with self.assertRaises(ValueError):
            history.unsigned_receipt(self.report, "a" * 64)

    def test_valid_signature_without_revocation_evidence_still_blocked(self):
        self.approve_fixture()
        payload = self.form["payload"]
        payload["revocation_and_rotation_record"] = None
        self.form["signature"] = self.key.sign(history.canonical(payload)).hex()
        self.assertFalse(history.verify(self.report, self.form, self.public))

    def test_formal_readiness_only_waives_exact_signed_partial(self):
        db = MagicMock()
        rows = [("search-terms/search-terms.sqlite3#search_term_daily", "partial", 12, 5, 7, 0, None, None, 7, 7, 12),
                ("auth/accounts.sqlite3#pilot_session", "excluded_sessions", 1, 0, 0, 1, None, None, 0, 0, 1)]
        db.execute.return_value.fetchall.return_value = rows
        ctx = {"store_id": "synthetic"}
        with patch.dict(os.environ, {"RUIYI_W6_LEGACY_RECEIPT": ""}):
            checks, _ = readiness._legacy(db, ctx, "test-batch")
            self.assertEqual(checks[1]["status"], "blocked")
        self.approve_fixture()
        with TemporaryDirectory() as folder, patch("v6_legacy_exceptions._review", return_value=self.report) as review:
            file = Path(folder).resolve() / "test-only.json"
            file.write_bytes(history.canonical(self.form))
            with patch.dict(os.environ, {"RUIYI_W6_LEGACY_RECEIPT": str(file),
                                         "RUIYI_W6_LEGACY_PUBLIC_KEY_HEX": self.public}):
                checks, _ = readiness._legacy(db, ctx, "test-batch")
                review.assert_called_once_with(db, ctx, "test-batch", None)
                self.assertEqual(checks[1]["status"], "pass")
                self.assertTrue(checks[1]["signed_m1"])
                self.assertEqual(checks[0]["status"], "blocked")  # Other inventory is still mandatory.
                rows.append(("other", "partial", 2, 1, 1, 0, None, None, 1, 0, 2))
                checks, _ = readiness._legacy(db, ctx, "test-batch")
                self.assertEqual(checks[1]["status"], "blocked")
                review.assert_called_once()
