"""Local fixtures only. No Postgres service, SQLite file, credential or network required."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
from core import StorageError
import product_workbench_routes as products
import search_terms
import search_terms_routes as routes
import v6_terms as pg
import v6_legacy as legacy
from v6_metrics import InvalidEvidence
import xiyou_rank_history as ranks


STORE = "TEST-US"
CHILD = "B000000001"
DAY = date(2026, 12, 6)
SEEN = "2026-12-06T23:02:01-08:00"
K = "a" * 64
CTX = {"store_id": STORE, "sid": 17, "stage": "verified"}


def request(role="operator"):
    principal = SimpleNamespace(username="one", role=role)
    return SimpleNamespace(state=SimpleNamespace(principal=principal), headers={}, base_url="https://work.test/")


class TermStorage(unittest.TestCase):
    def setUp(self):
        enabled = patch.dict(os.environ, RUIYI_STORAGE_BACKEND="v6_pg", RUIYI_V6_STORE=STORE,
                             RUIYI_V6_STAGE="verified", RUIYI_XIYOU_RANK_DB="forbidden.sqlite3",
                             RUIYI_SEARCH_TERM_DB="forbidden.sqlite3")
        enabled.start()
        self.addCleanup(enabled.stop)

    def test_legacy_identity_keeps_source_grains_and_original_word(self):
        p = dict(campaign="SP/17/18", grp="19", word="Tea  Set", match="EXACT",
                 owners='["B000000001"]', outside=0)
        s = dict(campaign_id="18", ad_group_id="19", target_asin=CHILD, match_type="EXACT",
                 keyword=p["word"])
        first = pg.legacy_identity("review", p)
        second = pg.legacy_identity("ops", s)
        self.assertNotEqual(first, second)
        self.assertNotEqual(first, pg.legacy_identity("review", {**p, "outside": 1}))
        self.assertNotEqual(second, pg.legacy_identity("ops", {**s, "keyword": "tea set"}))
        self.assertNotEqual(second, pg.legacy_identity("ops", {**s, "ad_group_id": "20"}))
        self.assertEqual(second, pg.digest('["18","19","B000000001","EXACT","Tea  Set"]'))

    def test_no_file_fallback_when_pg_is_missing(self):
        with patch("sqlite3.connect", side_effect=AssertionError("local database")), \
             patch("v6_terms.connect", side_effect=RuntimeError("private DSN")), \
             patch.object(products.annual, "source", side_effect=AssertionError("old annual")):
            self.assertIsNone(ranks.snapshot_path())
            self.assertIsNone(routes.db_path())
            for call in (
                lambda: search_terms.connection(None),
                lambda: search_terms.review_window(None, STORE, str(DAY), str(DAY), "ALL"),
                lambda: routes.search_rows(STORE, str(DAY), str(DAY)),
                lambda: ranks.rank_records(None, {CHILD: ["sample"]}, str(DAY), str(DAY)),
                lambda: ranks.write_batch(None, []),
                lambda: products.review_keys(),
            ):
                with self.assertRaisesRegex(StorageError, "^((?!private).)*$"):
                    call()
            self.assertEqual(products.directory().headers["location"], "/workbench?view=products")
            self.assertEqual(products.directory(DAY, DAY).status_code, 303)
            with self.assertRaises(HTTPException) as exc:
                products.counts(DAY, DAY)
            self.assertEqual(exc.exception.status_code, 503)
            self.assertEqual(exc.exception.detail["status"], "ad_catalog_pending")
            with self.assertRaises(HTTPException):
                routes.sample()
            self.assertFalse(ranks.refresh_configured())
            self.assertEqual(ranks.refresh_daily(CHILD, ["sample"], DAY)["live_calls"], 0)
            self.assertEqual(routes.fresh_evidence("DEMO", [{"keyword": "shower head"}]), {})

    def test_binding_rejects_foreign_store_and_unseeded_domain(self):
        db = MagicMock()
        with self.assertRaisesRegex(InvalidEvidence, "store_not_authorized"):
            pg.review_keys(db, "OTHER")
        db.execute.assert_not_called()
        db.execute.return_value.fetchone.side_effect = [(17, "USD", pg.PT.key), ({"ops": K},)]
        with self.assertRaisesRegex(InvalidEvidence, "domain_not_initialized"):
            pg.rank_records(db, {CHILD: ["word"]}, str(DAY), str(DAY))

    def test_identity_gate_requires_server_scoped_evidence_and_exact_hash(self):
        db = MagicMock()
        payload = dict(store_id=STORE, term_id=K, campaign_id="1", ad_group_id="2",
                       target_asin=CHILD, match_type="EXACT", keyword="sample")
        db.execute.return_value.__iter__.return_value = [(payload,)]
        with self.assertRaisesRegex(InvalidEvidence, "term_identity_mismatch"):
            pg._authorize(db, CTX, {"ops_keys": K}, "ops", [K], DAY, DAY)
        with self.assertRaises(InvalidEvidence):
            pg._authorize(db, CTX, {}, "ops", [K], DAY, DAY)
        with patch.object(pg, "identity_reader", return_value=set()):
            with self.assertRaises(pg.TermInput):
                pg._authorize(db, CTX, {}, "review", [K], DAY, DAY)

    def test_reset_appends_revision_and_stale_requests_do_not_write(self):
        db = MagicMock()
        with patch.object(pg.context, "binding", return_value=CTX), patch.object(pg, "_source", return_value={}), \
             patch.object(pg, "identity_reader", return_value={K}), patch.object(pg, "_lock"), \
             patch.object(pg, "_states", side_effect=[{K: (4, "TO_SCALE")}, {K: (5, "UNMARKED")}]):
            self.assertEqual(pg.change(db, "ops", [K], "UNMARKED", "alice",
                                       expected={K: 4}), {K: 5})
            self.assertIn("INSERT INTO v6.dwd_term_change", db.execute.call_args.args[0])
            self.assertEqual(db.execute.call_args.args[1], (STORE, "ops", K, 5, None, "UNMARKED", "alice"))
        db.reset_mock()
        with patch.object(pg.context, "binding", return_value=CTX), patch.object(pg, "_source", return_value={}), \
             patch.object(pg, "identity_reader", return_value={K}), patch.object(pg, "_lock"), \
             patch.object(pg, "_states", return_value={K: (2, True)}):
            with self.assertRaises(pg.RevisionConflict):
                pg.change(db, "review", [K], False, "bob", expected={K: 1})
            self.assertEqual(pg.change(db, "review", [K], True, "bob"), {K: 2})
            db.execute.assert_not_called()

    def test_routes_require_operator_and_report_conflicts(self):
        prior_day = date(2020, 1, 3)
        review = products.TermMark(term=K, reviewed=True, start_date=prior_day, end_date=prior_day)
        mark = routes.MarkRequest(store_id=STORE, term_ids=[K], ops_status="REVIEWED")
        with patch.object(pg, "runtime", return_value={K: 3}) as called:
            for body, fn, channel in ((review, products.review, "review"), (mark, routes.mark, "ops")):
                with self.assertRaises(HTTPException) as denied:
                    fn(body, request("viewer"))
                self.assertEqual(denied.exception.status_code, 403)
                fn(body, request())
                self.assertEqual(called.call_args.args[1], channel)
                self.assertEqual(called.call_args.args[-1], "one")
            called.side_effect = pg.RevisionConflict()
            with self.assertRaises(HTTPException) as exc:
                routes.mark(mark, request())
            self.assertEqual(exc.exception.status_code, 409)

    def test_rank_history_keeps_empty_observation_different_from_missing(self):
        row = ("US", CHILD, " Key Word ", "organic", str(DAY), SEEN, None, None, None)
        normalized = pg.rank_tuple(row)
        self.assertEqual(normalized[2], "key word")
        self.assertEqual(normalized[5].isoformat(), "2026-12-07T07:02:01+00:00")
        for invalid in ((0, "or", None), (True, "or", 1), (4, "sp", None), (None, "or", 1)):
            with self.assertRaises(InvalidEvidence):
                pg.rank_tuple((*row[:6], *invalid))
        records = {("key word", "organic", str(DAY)): (None, None, None, SEEN)}
        with patch.object(pg, "runtime", return_value={CHILD: records}):
            report = ranks.reports(None, CHILD, ["Key Word"], DAY)["Key Word"]
            self.assertEqual(report["organic"]["observation_status"], "unranked")
            self.assertEqual(report["organic"]["missing_dates"], ["2026-11-29"])
            self.assertEqual(report["advertising"]["observation_status"], "missing")
            self.assertIsNone(report["organic"]["rank_delta_7d"])
            self.assertEqual(ranks.rank_records(None, {CHILD: ["key word"]}, str(DAY), "2026-11-29"),
                             {CHILD: {}})

    def test_rank_write_same_timestamp_conflict_is_not_silently_overwritten(self):
        db = MagicMock()
        db.execute.return_value.rowcount = 0
        db.execute.return_value.fetchone.return_value = (0,)
        row = ("US", CHILD, "key", "organic", DAY, SEEN, 3, "or", 1)
        with self.assertRaisesRegex(InvalidEvidence, "conflicting_rank_observation"):
            pg._rank_write(db, STORE, [row])
        self.assertIn("ON CONFLICT DO NOTHING", db.execute.call_args_list[0].args[0])

    def test_only_ops_daily_can_exclude_verified_foreign_store_rows(self):
        good = legacy.Item.accepted({"store_id": STORE, "term_id": K},
                                    {"store_id": STORE, "term_id": K}, str(DAY))
        foreign = legacy.Item.rejected("c" * 64, "store_mismatch")
        source = legacy.Source(pg.ORIGINS["ops_keys"], "sqlite", {}, 2)
        proof = legacy.summarize(source, [good, foreign])
        db = MagicMock()
        with patch.object(legacy, "stored_items", return_value=[good, foreign]):
            self.assertEqual(pg._verified_origin(db, "ops_keys", proof, STORE, 17), proof.identity(STORE, 17))
            for name in ("review", "ops", "review_keys", "ranks"):
                with self.assertRaises(InvalidEvidence):
                    pg._verified_origin(db, name, replace(proof, origin=pg.ORIGINS[name]), STORE, 17)
            for broken in (replace(proof, excluded_count=1), replace(proof, rejected_count=2),
                           replace(proof, descriptor={"rejected_reasons": {"invalid_input": 1}})):
                with self.assertRaises(InvalidEvidence):
                    pg._verified_origin(db, "ops_keys", broken, STORE, 17)
        for changed in ([foreign, good], [good, legacy.Item.rejected("d" * 64, "store_mismatch")],
                        [good, legacy.Item.rejected("c" * 64, "invalid_input")],
                        [legacy.Item.accepted({}, {"store_id": "OTHER"}, str(DAY)), foreign]):
            with patch.object(legacy, "stored_items", return_value=changed):
                with self.assertRaises(InvalidEvidence):
                    pg._verified_origin(db, "ops_keys", proof, STORE, 17)

    def test_quarantine_entries_participate_in_ordered_source_hash(self):
        good = legacy.Item.accepted({"store_id": STORE}, {"store_id": STORE}, None)
        foreign = legacy.Item.rejected("e" * 64, "store_mismatch")
        src = legacy.Source(pg.ORIGINS["ops_keys"], "sqlite", {}, 2)
        proof = legacy.summarize(src, [foreign, good])
        db = MagicMock()
        quarantine = MagicMock()
        quarantine.__iter__.return_value = [(1, foreign.sha, foreign.reason)]
        other = MagicMock()
        other.fetchone.return_value = None
        db.execute.side_effect = [quarantine, other, quarantine, other]
        rows = db.cursor.return_value.__enter__.return_value
        rows.__iter__.return_value = [(2, legacy.canonical(good.key), None, legacy.canonical(good.payload), good.sha)]
        pg._verified_origin(db, "ops_keys", proof, STORE, 17)
        self.assertIn("v6.legacy_quarantine", db.execute.call_args_list[0].args[0])
        quarantine.__iter__.return_value = [(1, "f" * 64, foreign.reason)]
        with self.assertRaisesRegex(InvalidEvidence, "legacy_digest_mismatch"):
            pg._verified_origin(db, "ops_keys", proof, STORE, 17)

    def test_unmapped_legacy_labels_remain_evidence_only(self):
        db = MagicMock()
        cursor = db.cursor.return_value.__enter__.return_value
        cursor.__iter__.return_value = [({"store": STORE, "term": "plain words"},)]
        self.assertEqual(pg._seed_state(db, STORE, "review", "origin", "batch"),
                         {"recognized": 0, "unmapped": 1})
        db.execute.assert_not_called()

    def test_query_adapter_overlays_state_only_for_exact_term(self):
        db = MagicMock()
        with patch.object(pg.context, "binding", return_value=CTX), patch.object(pg, "_source", return_value={}), \
             patch.object(pg, "_states", return_value={K: (2, "TO_NEGATE")}):
            with self.assertRaises(StorageError):
                pg.search_rows(db, STORE, DAY, DAY, "ALL", "ALL", "")
            rows = [{"term_id": K, "keyword": "tea"}, {"term_id": "b" * 64, "keyword": "tea"}]
            with patch.object(pg, "search_reader", return_value=rows):
                live = pg.search_rows(db, STORE, DAY, DAY, "ALL", "ALL", "")
            self.assertEqual([r["ops_status"] for r in live], ["TO_NEGATE", "UNMARKED"])
            self.assertEqual([r["revision"] for r in live], [2, 0])
