"""Offline review fixtures. No environment DSN or real account file is used."""
from contextlib import closing, nullcontext, redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import v6_legacy as legacy
import v6_legacy_exceptions as review


STORE, SID = "SYNTHETIC-REGISTERED", 123456789


class Rows(list):
    def fetchone(self):
        return self[0] if self else None


class Stream:
    def __init__(self, data):
        self.data = data

    def execute(self, sql, args):
        assert "FROM v6.legacy_row WHERE source_id=%s ORDER BY ordinal" in sql
        assert args == (self.data.term_key,)

    def __iter__(self):
        return iter(self.data.loaded)


class Snapshot:
    info = SimpleNamespace(dbname="test_private")

    def __init__(self, receipt, rows, sessions=1):
        self.commands = []
        self.locked = "on"
        self.loaded = []
        self.rejected = []
        self.receipts = [receipt]
        if sessions is not None:
            src = legacy.Source(review.SESSION, "sqlite", {}, sessions, disposition="excluded_sessions")
            self.receipts.append(legacy.summarize(src, ()))
        self.batch = legacy.snapshot_id(self.receipts, STORE, SID)
        self.term_key = receipt.identity(STORE, SID)
        for i, item in enumerate(rows, 1):
            if item.reason:
                self.rejected.append((i, item.sha, item.reason))
            else:
                self.loaded.append((i, legacy.canonical(item.key), item.day, legacy.canonical(item.payload), item.sha))
        self.extra_sessions = 0

    def transaction(self):
        return nullcontext()

    def cursor(self, name):
        assert name == "v6_legacy_output"
        return nullcontext(Stream(self))

    def execute(self, sql, args=()):
        sql = " ".join(sql.split())
        self.commands.append(sql)
        if sql.startswith("SET "):
            return
        if "transaction_timestamp()" in sql:
            return Rows([(datetime(2026, 12, 1, tzinfo=timezone.utc), self.locked, "repeatable read")])
        if "FROM v6.dim_stores" in sql:
            return Rows([(SID, "USD", "America/Los_Angeles")])
        if "FROM v6.legacy_batch" in sql:
            return Rows([(1,)] if args == (self.batch, STORE, SID, legacy.VERSION) else [])
        if "FROM v6.legacy_manifest" in sql:
            assert args == (self.batch, STORE)
            return Rows((r.identity(STORE, SID), r.origin, r.source_kind, r.disposition,
                         legacy.canonical(r.descriptor), r.content_sha256, r.row_count, r.loaded_count,
                         r.rejected_count, r.excluded_count, r.first_day, r.last_day,
                         len(self.loaded) if r.origin == review.TERMS else self.extra_sessions, 0,
                         len(self.rejected) if r.origin == review.TERMS else 0) for r in self.receipts)
        assert args == (self.term_key,)
        if sql.startswith("SELECT ordinal,row_sha256,reason FROM v6.legacy_quarantine"):
            return Rows(self.rejected)
        assert sql.startswith("SELECT 1 FROM v6.legacy_account")
        return Rows()


class LegacyExceptions(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, RUIYI_STORAGE_BACKEND="v6_pg",
                                     RUIYI_V6_STORE=STORE, RUIYI_V6_STAGE="preview"))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.archive = root / "sensitive-filename.sqlite3"
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("""CREATE TABLE search_term_daily(store_id TEXT,report_date TEXT,
                     term_id TEXT,keyword TEXT,spend INTEGER,
                     PRIMARY KEY(store_id,report_date,term_id)) WITHOUT ROWID""")
            db.executemany("INSERT INTO search_term_daily VALUES (?,?,?,?,?)",
                           [(store, "2026-12-01", "anonymous-key-" + str(i), "customer-input", 10000)
                            for i, store in enumerate([STORE, *["OTHER-PRIVATE"]*7, STORE])])

    def snapshot(self, *, early=False, sessions=1):
        with closing(sqlite3.connect(self.archive)) as db:
            src = legacy.sqlite_table(db, review.TERM_FILE, review.TERM_TABLE, STORE, SID)
            items = list(src.rows())
            if early:
                src.disposition = "partial"
            return Snapshot(legacy.summarize(src, items), items, sessions)

    def cli(self, db, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(review, "connect", return_value=nullcontext(db)):
            code = review.main(["--legacy-batch", db.batch, *args])
        self.assertFalse(err.getvalue())
        for secret in (STORE, str(SID), "OTHER-PRIVATE", "anonymous-key", "customer-input",
                       "sensitive-filename", db.batch, db.term_key, *[x[1] for x in db.rejected]):
            self.assertNotIn(secret, out.getvalue())
        return code, json.loads(out.getvalue())

    def test_pinned_pg_only_keeps_quarantine_and_count_separate(self):
        db = self.snapshot(early=True)
        self.assertNotIn("rejected_reasons", db.receipts[0].descriptor)
        with patch.object(sqlite3, "connect", side_effect=AssertionError("no implicit file access")):
            code, report = self.cli(db)
        self.assertEqual((code, report["decision"], report["human_review"]), (2, "hold", "pending"))
        self.assertTrue(report["matches_handover_exception_counts"])
        self.assertEqual(report["counts"]["reported"], 10)
        self.assertEqual(report["counts"]["loaded"], 2)
        self.assertEqual(report["counts"]["store_mismatch"], 7)
        self.assertEqual(report["counts"]["partial_sources"], 1)
        self.assertEqual((report["counts"]["itemized"], report["counts"]["outside_review"]), (8, 0))
        self.assertEqual(report["search_terms"]["ordered_digest"], "confirmed")
        self.assertEqual(report["search_terms"]["frozen_copy"]["status"], "pending")
        self.assertEqual([x["ordinal"] for x in report["items"][:-1]], [r[0] for r in db.rejected])
        self.assertEqual(len({r["review_ref"] for r in report["items"]}), 8)
        self.assertTrue(all(r["review"] == "pending" for r in report["items"]))
        self.assertTrue(all(r["distinct_store_key"] == "pending" for r in report["items"][:-1]))
        session = report["items"][-1]
        self.assertEqual((session["ordinal"], session["count"], session["original_row"], session["revocation"]),
                         (None, 1, "not_collected", "pending"))
        self.assertEqual(db.commands[0], "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        self.assertTrue(all(s.startswith(("SELECT ", "SET ")) for s in db.commands))
        self.assertFalse(any("password_hash" in s or "pilot_session" in s for s in db.commands))

    def test_explicit_frozen_file_matches_early_and_current_without_writes(self):
        before = self.archive.read_bytes()
        for early in (False, True):
            db = self.snapshot(early=early)
            pg_only = review.inspect(db, db.batch)
            code, report = self.cli(db, "--frozen-terms", str(self.archive))
            self.assertEqual(code, 2)
            self.assertEqual(report["decision"], "hold")
            self.assertEqual(report["search_terms"]["frozen_copy"]["matching_locators"], 7)
            for row, old in zip(report["items"][:-1], pg_only["items"][:-1], strict=True):
                self.assertEqual(row["review_ref"], old["review_ref"])
                self.assertEqual((row["original_row"], row["distinct_store_key"], row["review"]),
                                 ("confirmed", "confirmed", "pending"))
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertEqual(list(self.archive.parent.iterdir()), [self.archive])

    def test_no_confirmation_from_mismatched_or_missing_backup(self):
        db = self.snapshot()
        missing = self.archive.with_name("not-present")
        result = review.inspect(db, db.batch, missing)
        self.assertEqual(result["search_terms"]["frozen_copy"]["status"], "missing")
        self.assertFalse(missing.exists())
        with closing(sqlite3.connect(self.archive)) as source, source:
            source.execute("UPDATE search_term_daily SET spend=90000 WHERE store_id=?", (STORE,))
        result = review.inspect(db, db.batch, self.archive)
        self.assertEqual(result["search_terms"]["frozen_copy"],
                         {"status": "pending", "reason": "frozen_copy_mismatch", "matching_locators": 7})
        self.assertTrue(all(r["distinct_store_key"] == "pending" for r in result["items"][:-1]))
        wal = Path(str(self.archive) + "-wal")
        wal.touch()
        result = review.inspect(db, db.batch, self.archive)
        self.assertEqual(result["search_terms"]["frozen_copy"]["reason"], "standalone_copy_required")

    def test_ambiguous_store_keys_and_missing_session_receipts(self):
        with closing(sqlite3.connect(self.archive)) as source, source:
            source.execute("UPDATE search_term_daily SET store_id=? WHERE store_id=?", (STORE.lower(), "OTHER-PRIVATE"))
        db = self.snapshot()
        report = review.inspect(db, db.batch, self.archive)
        self.assertEqual(report["search_terms"]["frozen_copy"]["status"], "confirmed")
        self.assertTrue(all(r["distinct_store_key"] == "pending" for r in report["items"][:-1]))
        db = self.snapshot(sessions=None)
        self.assertEqual(review.inspect(db, db.batch)["sessions"]["status"], "missing")
        self.assertFalse(review.inspect(db, db.batch)["matches_handover_exception_counts"])

    def test_other_rejections_do_not_get_relabeled_or_echoed(self):
        row = legacy.Item.rejected("b"*64, "customer-input")
        source = legacy.Source(review.TERMS, "sqlite", {"pk": review.TERM_KEY}, 1)
        db = Snapshot(legacy.summarize(source, [row]), [row])
        code, result = self.cli(db)
        self.assertEqual(code, 2)
        self.assertEqual(result["items"][0]["reason"], "other_rejection")
        self.assertEqual(result["counts"]["other_rejections"], 1)
        self.assertFalse(result["matches_handover_exception_counts"])

    def test_valid_digest_cannot_authorize_another_store_or_session_material(self):
        foreign = {"store_id": "OTHER-PRIVATE", "report_date": "2026-12-01", "term_id": "anonymous-key"}
        row = legacy.Item.accepted(foreign, foreign, foreign["report_date"])
        src = legacy.Source(review.TERMS, "sqlite", {"pk": review.TERM_KEY}, 1)
        db = Snapshot(legacy.summarize(src, [row]), [row])
        self.assertEqual(self.cli(db)[1]["reason"], "term_owner_mismatch")
        db = self.snapshot()
        db.receipts[1] = replace(db.receipts[1], descriptor={"unexpected": "customer-input"})
        db.batch = legacy.snapshot_id(db.receipts, STORE, SID)
        self.assertEqual(self.cli(db)[1]["reason"], "session_exclusion_mismatch")

    def test_declines_an_account_file_before_selecting_any_rows(self):
        db = self.snapshot()
        with closing(sqlite3.connect(self.archive)) as source, source:
            source.execute("CREATE TABLE pilot_session(id TEXT)")
        with patch.object(legacy, "sqlite_table", side_effect=AssertionError("must not project this file")):
            code, report = self.cli(db, "--frozen-terms", str(self.archive))
        self.assertEqual(code, 2)
        self.assertEqual(report["search_terms"]["frozen_copy"]["reason"], "unexpected_copy_schema")

    def test_tamper_scope_and_incomplete_counts_block_report(self):
        db = self.snapshot()
        db.locked = "off"
        self.assertEqual(self.cli(db), (1, {"decision": "hold", "reason": "read_only_required"}))
        db = self.snapshot()
        with patch.dict(os.environ, RUIYI_V6_STORE="DIFFERENT"):
            self.assertEqual(self.cli(db)[1]["reason"], "batch_not_in_scope")
        db = self.snapshot()
        db.extra_sessions = 1
        self.assertEqual(self.cli(db)[1]["reason"], "count_mismatch")
        db = self.snapshot()
        db.receipts[0] = replace(db.receipts[0], content_sha256="0"*64)
        self.assertEqual(self.cli(db)[1]["reason"], "manifest_mismatch")
        db = self.snapshot()
        db.rejected[0] = (1, "a"*64, "store_mismatch")
        self.assertEqual(self.cli(db)[1]["reason"], "source_digest_mismatch")
        db = self.snapshot()
        db.rejected.pop()
        self.assertEqual(self.cli(db)[1]["reason"], "count_mismatch")
        db = self.snapshot()
        db.loaded[0] = (*db.loaded[0][:-1], "0"*64)
        self.assertEqual(self.cli(db)[1]["reason"], "payload_mismatch")

    def test_options_and_database_diagnostics_cannot_echo_arguments(self):
        for argv in (["--legacy-batch", "private-example"], ["--wrong-option", "private-example"],
                     ["--legacy-batch", "b"*64]):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out), patch.object(
                    review, "connect", side_effect=RuntimeError("private-example")):
                self.assertEqual(review.main(argv), 1)
            self.assertNotIn("private-example", out.getvalue())
            self.assertEqual(json.loads(out.getvalue())["decision"], "hold")


if __name__ == "__main__":
    unittest.main()
