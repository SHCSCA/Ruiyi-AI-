"""Permission, lineage and snapshot tests with in-memory cursors only."""
from contextlib import nullcontext
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import matrix_preferences as matrix
import v6_legacy as legacy
import v6_preferences as pg
from v6_metrics import InvalidEvidence, PT

TODAY = date(2026, 12, 13)
DAY = date(2026, 12, 12)
STAMP = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
STORE = "DEMO-US"
SID = 19
BID = "b" * 64
STORE_SCOPE = "a" * 64
PREF = ("alice", STORE, matrix.PREF_KEY)
CTX = {"stage": "verified", "store_id": STORE, "sid": SID, "scope_id": STORE_SCOPE,
       "release_id": 7, "batches": {DAY: BID}, "closed_through": DAY}


def request(role="viewer", user="alice", etag=None):
    owner = SimpleNamespace(username=user, role=role)
    return SimpleNamespace(state=SimpleNamespace(principal=owner), headers={"if-match": etag})


def metrics():
    return {"meta": {"manifest_sha256": pg.manifest_hash("verified", STORE, STORE_SCOPE, {DAY: BID}),
                     "store": STORE, "scope_id": STORE_SCOPE, "release_id": 7, "stage": "verified",
                     "start": str(DAY), "end": str(DAY), "dictionary": "dictionary", "currency": "USD",
                     "timezone": PT.key, "captured_at": STAMP.isoformat(), "source_updated_at": None},
            "total": {"observed_days": 1, "values": {"amount": 10}}}


class Preferences(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"RUIYI_STORAGE_BACKEND": "v6_pg", "RUIYI_V6_STORE": STORE}))
        self.enterContext(patch.object(matrix, "scoped_matrix", side_effect=AssertionError("old matrix")))
        self.enterContext(patch.object(matrix, "connect", side_effect=AssertionError("old public warehouse")))
        self.enterContext(patch("sqlite3.connect", side_effect=AssertionError("old local store")))
        self.db = MagicMock()
        self.enterContext(patch.object(pg, "database", side_effect=lambda: nullcontext(self.db)))

    def test_owner_and_store_are_taken_from_session_and_configuration(self):
        self.db.execute.return_value.fetchone.return_value = (SID, "USD", PT.key)
        self.assertEqual(matrix.active_scope(request(), None), (PREF, None))
        self.assertEqual(matrix.active_scope(request(user="bob"), STORE)[0][0], "bob")
        self.assertEqual(matrix.active_scope(request(), "OTHER")[1].status_code, 409)
        self.assertEqual(matrix.active_scope(SimpleNamespace(state=SimpleNamespace()), STORE)[1].status_code, 401)

    def test_user_preference_query_and_empty_revision(self):
        with patch.object(pg, "binding", return_value=CTX):
            self.db.execute.return_value.fetchone.return_value = None
            response = matrix.read_columns(request())
            self.assertEqual(response.headers["etag"], '"0"')
            sql, args = self.db.execute.call_args.args
            self.assertIn("v6.sys_user_preferences", sql)
            self.assertEqual(args, PREF)
            self.db.execute.return_value.fetchone.return_value = ([], 5, STAMP)
            result = matrix.write_columns(matrix.Columns([]), request(etag='"4"'))
            self.assertEqual(result.status_code, 412)
            self.assertEqual(result.headers["etag"], '"5"')
            self.assertEqual(json.loads(result.body)["data"]["columns"], [])
            again = matrix.write_columns(matrix.Columns([]), request(etag='"5"'))
            self.assertEqual(again.headers["etag"], '"5"')
            self.assertFalse(any("INSERT" in call.args[0] for call in self.db.execute.call_args_list))

    def test_preference_revision_history_and_import_do_not_override_user(self):
        self.db.execute.return_value.fetchone.return_value = (["sales"], 2, STAMP)
        with patch.object(pg, "saved", return_value=([], 1, STAMP)):
            row, status = pg.update(self.db, PREF, ["sales"], 1)
        self.assertEqual((row[1], status), (2, 200))
        history = self.db.execute.call_args
        self.assertIn("v6.sys_preference_revision", history.args[0])
        self.assertEqual(history.args[1][:3], PREF)
        self.db.execute.return_value.fetchone.return_value = None
        self.assertIsNone(pg._save(self.db, PREF, ["sales"], 1, source=BID, stamp=STAMP))
        self.assertIn("DO NOTHING", self.db.execute.call_args.args[0])

    def test_replay_is_isolated_by_batch_and_historical_scope(self):
        self.db.execute.return_value.fetchall.return_value = [
            (1, TODAY, DAY, "operator", STAMP, "c" * 64, {"brief_status": "ready", "other": "secret"}, 4)]
        with patch.object(pg, "binding", return_value=CTX):
            output = pg.legacy_history(self.db, BID, STORE, 1, 10)
        self.assertEqual(output["evidence_scope"], "legacy_pilot")
        self.assertFalse(output["can_record"])
        self.assertFalse(output["full_coverage"])
        self.assertNotIn("secret", json.dumps(output))
        sql, args = self.db.execute.call_args.args
        self.assertEqual(args[:2], (STORE, BID))
        self.assertNotIn("sys_daily_inspection", sql)


class Import(unittest.TestCase):
    def test_manifest_and_stored_row_digests_are_verified(self):
        data = {"store_id": STORE, "id": 8, "user_id": "alice", "pref_key": matrix.PREF_KEY,
                "revision": 4, "updated_at": STAMP.isoformat(), "pref_value": ["clicks"]}
        item = legacy.Item.accepted({"id": 8}, data, None)
        receipts = []
        for origin in (pg.OLD_PREF, pg.OLD_REVIEW):
            rows = [item] if origin == pg.OLD_PREF else []
            src = legacy.Source(origin, "postgres", {"scope": "store", "pk": ["id"]}, len(rows))
            receipts.append(legacy.summarize(src, rows))
        batch = legacy.snapshot_id(receipts, STORE, SID)
        inventory = [(r.identity(STORE, SID), r.origin, r.source_kind, r.disposition, json.dumps(r.descriptor),
                      r.content_sha256, r.row_count, r.loaded_count, 0, 0, None, None) for r in receipts]
        db = MagicMock()
        fingerprint = [item.sha]

        def execute(sql, args):
            cursor = MagicMock()
            if "legacy_batch" in sql:
                cursor.fetchone.return_value = (STORE, SID, legacy.VERSION)
            elif "legacy_manifest" in sql:
                cursor.fetchall.return_value = inventory
            elif "legacy_row" in sql:
                cursor.fetchall.return_value = ([(1, json.dumps(item.key), None, json.dumps(data), fingerprint[0])]
                                                if args[0] == inventory[0][0] else [])
            else:
                self.fail("Unexpected SQL")
            return cursor

        db.execute.side_effect = execute
        selected = list(pg._sources(db, CTX, batch))
        self.assertEqual(selected[0][2], [data])
        with self.assertRaisesRegex(InvalidEvidence, "legacy_manifest_mismatch"):
            list(pg._sources(db, CTX, "0" * 64))
        fingerprint[0] = "0" * 64
        with self.assertRaisesRegex(InvalidEvidence, "legacy_row_mismatch"):
            list(pg._sources(db, CTX, batch))

    def test_old_inspection_date_must_agree_with_report(self):
        row = {"inspection_date": str(TODAY), "report_date": str(DAY), "publication_sha256": BID,
               "operator_id": "pilot", "evidence": {"publication_sha256": BID}, "completed_at": STAMP.isoformat()}
        self.assertEqual(pg._pilot_row(row)[:3], (TODAY, DAY, BID))
        with self.assertRaises(InvalidEvidence):
            pg._pilot_row({**row, "report_date": str(TODAY)})
        with self.assertRaises(InvalidEvidence):
            pg._pilot_row({**row, "evidence": {"publication_sha256": "other"}})


class Inspection(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.db.execute.return_value.fetchone.return_value = None
        self.ctx = self.enterContext(patch.object(pg, "current", return_value=CTX))
        self.enterContext(patch.object(pg, "_today", return_value=TODAY))
        self.data = self.enterContext(patch.object(pg, "overview", return_value=metrics()))
        self.checked = self.enterContext(patch.object(pg, "checked", return_value={DAY: (STAMP, "response", 10, 1)}))
        self.enterContext(patch.object(pg, "projection"))
        self.matched = self.enterContext(patch.object(pg, "matched", return_value={"check"}))

    def test_previews_unclosed_days_and_missing_versions_are_not_confirmable(self):
        state = pg.review(self.db, STORE, None, can_record=True)
        self.assertFalse(state["can_record"])
        self.assertEqual(state["status"], "explicit_release_required")
        for args in ({"stage": "preview"}, {"closed_through": None}, {"release_id": 8}):
            with self.subTest(args=args), self.assertRaises(InvalidEvidence):
                pg._selection({**CTX, **args}, TODAY, 7)
        self.data.assert_not_called()

    def test_extracted_or_unverified_metrics_are_blocked(self):
        self.checked.return_value = {DAY: (STAMP, "extracted", 10, 1)}
        with self.assertRaisesRegex(InvalidEvidence, "awaiting_closed_response"):
            pg.review(self.db, STORE, 7)
        self.checked.return_value = {DAY: (STAMP, "response", 10, 1)}
        self.matched.return_value = set()
        with self.assertRaisesRegex(InvalidEvidence, "missing_exact_control"):
            pg.review(self.db, STORE, 7)

    def test_review_has_limited_scope_and_does_not_grant_pilot_progress(self):
        status = pg.review(self.db, STORE, 7, can_record=True)
        self.assertTrue(status["can_record"])
        self.assertEqual(status["evidence"]["batch_id"], BID)
        self.assertFalse(status["full_coverage"])
        self.assertIsNone(status["qualified_dates"])
        self.assertIn("negative_handoff", status["evidence"]["unverified_checks"])
        self.db.execute.return_value.fetchone.return_value = ("operator", STAMP, status["revision"], status["evidence"])
        state = pg.review(self.db, STORE, 7, can_record=True, actor="operator", expected=status["revision"])
        self.assertFalse(state["can_record"])
        self.assertEqual(state["status"], "product_review_recorded")
        self.assertFalse(any("legacy_pilot" in cmd.args[0] for cmd in self.db.execute.call_args_list))

    def test_stale_operator_confirmation_and_viewer_write_are_rejected(self):
        with self.assertRaisesRegex(InvalidEvidence, "evidence_changed"):
            pg.review(self.db, STORE, 7, can_record=True, actor="alice", expected="stale")
        self.assertFalse(any("INSERT" in call.args[0] for call in self.db.execute.call_args_list))
        with patch.object(pg, "require_same_origin"):
            result = pg.record_inspection(pg.ReviewInput(store_id=STORE, release_id=7, revision=BID), request())
        self.assertEqual(result.status_code, 403)


if __name__ == "__main__":
    unittest.main()
