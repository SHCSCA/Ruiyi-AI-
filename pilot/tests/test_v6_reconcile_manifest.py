"""Release-bound reconciliations use scripted PostgreSQL rows and no network or database."""
from datetime import date, timedelta
from decimal import Decimal
import json
import unittest
from unittest.mock import MagicMock, patch

from v6_metrics import ADDITIVE, PERFORMANCE, InvalidEvidence, bounds
import v6_reconcile as reconcile
from v6_release import manifest_hash, product_scope
from v6_store import scope_of

STORE, SID = "demo", 42
SCOPE = product_scope(SID)
DOC = scope_of(PERFORMANCE, dict(sid=str(SID), summary_field="asin", currency_code="USD",
                                 stat_scope="ALL", is_recently_enum=False))
FIRST, LAST = date(2026, 11, 1), date(2026, 11, 2)
PUBLISHED = bounds(LAST)[1] + timedelta(hours=2)
DAILY = PUBLISHED - timedelta(minutes=5)
REFERENCE = PUBLISHED + timedelta(minutes=5)
BINDING = {FIRST: "first_A", LAST: "first_B"}
PIN = {str(day): key for day, key in BINDING.items()}


def receipt(key, first, last, at, *, earliest=None, verified=None, doc=DOC):
    return (key, first, last, SID, doc, earliest or at, at, verified or at + timedelta(seconds=2), 1)


class ManifestControls(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.db.execute.side_effect = self.execute
        self.stage = "preview"
        self.batches = dict(BINDING)
        self.closed, self.intraday = LAST, False
        self.observed = REFERENCE
        self.rows = [receipt("first_A", FIRST, FIRST, DAILY), receipt("first_B", LAST, LAST, DAILY),
                     receipt("control", FIRST, LAST, REFERENCE)]
        self.control = {**dict.fromkeys(ADDITIVE, Decimal(0)), "amount": Decimal("4")}
        self.facts = [("ASIN", 2, *(self.control[k] for k in ADDITIVE))]
        self.saved = []
        self.fallback = False
        self.query = ""
        self.enterContext(patch.object(reconcile, "control_rows", return_value={"ASIN": self.control}))
        self.enterContext(patch.object(reconcile, "record", side_effect=self.record))

    def record(self, db, store, scope, kind, start, end, inputs, outcome, results):
        self.assertEqual((store, scope, kind, start, end), (STORE, SCOPE, "period_v1", FIRST, LAST))
        self.saved.append(inputs)
        return {"outcome": outcome, **results}

    def execute(self, sql, params=()):
        cursor = MagicMock()
        if sql.startswith("SET TRANSACTION"):
            self.assertIn("REPEATABLE READ", sql)
        elif "SELECT scope_id,first_day" in sql:
            cursor.fetchone.return_value = ((SCOPE, FIRST, LAST, self.observed)
                                            if params == (STORE, PERFORMANCE, "control") else None)
        elif "JOIN v6.sys_release_proof" in sql:
            sha = manifest_hash(self.stage, STORE, SCOPE, self.batches)
            cursor.fetchone.return_value = ((7, FIRST, LAST, sha, self.intraday, self.closed, PUBLISHED)
                                            if params == (STORE, SCOPE, self.stage, 7, 7) else None)
        elif "FROM v6.sys_release_day" in sql:
            self.assertEqual(params, (7, STORE, SCOPE))
            cursor.fetchall.return_value = list(self.batches.items())
        elif "DISTINCT ON(first_day)" in sql:
            self.fallback = True
            cursor.fetchall.return_value = [(FIRST, "other_A", DAILY), (LAST, "other_B", DAILY)]
        elif "FROM v6.sys_batch b" in sql:
            self.query = sql
            self.assertEqual(params, (STORE, SCOPE, PERFORMANCE, ["control", "first_A", "first_B"]))
            cursor.fetchall.return_value = self.rows
        elif "FROM v6.dwd_product_performance_daily" in sql:
            self.assertEqual(params[4], ["other_A", "other_B"] if self.fallback else ["first_A", "first_B"])
            if not self.fallback:
                self.assertEqual(json.loads(params[5]), PIN)
            cursor.fetchall.return_value = self.facts
        elif "count(DISTINCT batch_id)" in sql:
            cursor.fetchone.return_value = (0,)
        else:
            self.fail("unexpected SQL")
        return cursor

    def compare(self, key=7, stage="preview"):
        return reconcile.compare_period(self.db, STORE, "control", release_id=key, stage=stage)

    def test_release_binds_worker_first_capture_instead_of_the_later_control(self):
        self.assertEqual(self.compare()["outcome"], "matched")
        self.assertFalse(self.fallback)
        self.assertEqual(self.saved, [{"daily": PIN, "reference": "control", "release_id": 7, "stage": "preview"}])
        for condition in ("b.source_kind='response'", "b.state='checked'", "b.expected_rows=b.received_rows",
                          "b.received_at<=b.verified_at", "p.last_seen=b.received_at"):
            self.assertIn(condition, self.query)

    def test_verified_lane_and_original_unpinned_mode(self):
        self.stage = "verified"
        self.assertEqual(self.compare(stage="verified")["outcome"], "matched")
        self.assertEqual(self.saved[-1]["stage"], "verified")
        self.assertEqual(reconcile.compare_period(self.db, STORE, "control")["outcome"], "matched")
        self.assertTrue(self.fallback)
        self.assertEqual(self.saved[-1], {"daily": {str(FIRST): "other_A", str(LAST): "other_B"},
                                          "reference": "control"})

    def test_invalid_selector_cannot_fall_back_to_automatic_selection(self):
        for release, stage in ((True, "preview"), (0, "preview"), ("7", "preview"),
                               (7, "staging"), (None, "verified")):
            with self.subTest(key=release, stage=stage), self.assertRaisesRegex(InvalidEvidence, "invalid_release_request"):
                self.compare(release, stage)
        self.db.execute.assert_not_called()

    def test_unknown_version_other_stage_or_other_store_is_unavailable(self):
        for release, stage in ((8, "preview"), (7, "verified")):
            with self.subTest(key=release), self.assertRaisesRegex(InvalidEvidence, "release_unavailable"):
                self.compare(release, stage)
        with self.assertRaisesRegex(InvalidEvidence, "invalid_period_control"):
            reconcile.compare_period(self.db, "other", "control", release_id=7)
        self.assertFalse(self.fallback)
        self.assertEqual(self.saved, [])

    def test_open_day_and_missing_manifest_entry_fail_closed(self):
        self.closed, self.intraday = FIRST, True
        with self.assertRaisesRegex(InvalidEvidence, "period_not_closed_in_release"):
            self.compare()
        del self.batches[LAST]
        with self.assertRaisesRegex(InvalidEvidence, "release_date_gap"):
            self.compare()
        self.assertFalse(self.fallback)
        self.assertEqual(self.saved, [])

    def test_all_control_pages_must_follow_release(self):
        self.observed = PUBLISHED
        with self.assertRaisesRegex(InvalidEvidence, "period_control_predates_release"):
            self.compare()
        self.observed = REFERENCE
        self.rows[-1] = receipt("control", FIRST, LAST, REFERENCE, earliest=DAILY)
        with self.assertRaisesRegex(InvalidEvidence, "period_control_predates_release"):
            self.compare()
        self.assertEqual(self.saved, [])

    def test_declared_close_time_cannot_mask_unclosed_or_later_verified_capture(self):
        for modified in (receipt("first_A", FIRST, FIRST, DAILY, earliest=bounds(FIRST)[0]),
                         receipt("first_A", FIRST, FIRST, DAILY, verified=REFERENCE),
                         receipt("first_A", LAST, LAST, DAILY)):
            self.rows[0] = modified
            with self.subTest(day=modified[1]), self.assertRaisesRegex(InvalidEvidence, "invalid_release_batch"):
                self.compare()
        self.assertEqual(self.saved, [])

    def test_scope_body_or_missing_evidence_cannot_be_substituted(self):
        self.rows[0] = receipt("first_A", FIRST, FIRST, DAILY, doc={**DOC, "other": True})
        with self.assertRaisesRegex(InvalidEvidence, "period_scope_mismatch"):
            self.compare()
        self.rows.pop(0)
        with self.assertRaisesRegex(InvalidEvidence, "incomplete_period_evidence"):
            self.compare()
        self.assertEqual(self.saved, [])

    def test_missing_projection_prevents_proof_and_value_differences_are_recorded(self):
        self.facts = []
        with self.assertRaisesRegex(InvalidEvidence, "incomplete_period_projection"):
            self.compare()
        self.assertEqual(self.saved, [])
        self.facts = [("ASIN", 2, *dict.fromkeys(ADDITIVE, Decimal(0)).values())]
        result = self.compare()
        self.assertEqual(result["outcome"], "different")
        self.assertEqual(result["difference_count"], 1)
        self.assertEqual(self.saved[0]["daily"], PIN)
