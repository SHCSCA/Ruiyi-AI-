"""Budget, exact-match and immutable snapshot tests for the optional negative directory projection."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import gzip
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import v6_campaigns as ads
import v6_negative_search as search
from v6_metrics import InvalidEvidence


class CompactProjection(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.parts = [("b", 1, "a", "c", None, 2, 30)]

    def test_estimate_only_and_empty_retry_do_not_write(self):
        with patch.object(search, "read_engine", return_value=None), \
             patch.object(search, "_pending", return_value=self.parts), patch.object(search, "_write") as write:
            plan = search.build(self.db, "shop", limit=1)
            self.assertEqual(plan["text_bytes_upper"], 30)
            self.assertTrue(plan["more_possible"])
            self.assertFalse(plan["installed"])
            self.assertEqual(plan["state"], "estimate")
            self.db.execute.assert_not_called()
            with self.assertRaisesRegex(InvalidEvidence, "not_installed"):
                search.build(self.db, "shop", apply=True)
            write.assert_not_called()
        with patch.object(search, "read_engine", return_value="v"), \
             patch.object(search, "_pending", return_value=[]), patch.object(search, "_write") as write:
            self.assertEqual(search.build(self.db, "shop", apply=True)["state"], "no_pending_groups")
            write.assert_not_called()

    def test_reject_over_budget_and_inconsistent_trigger_readback(self):
        with patch.object(search, "read_engine", return_value="v"), \
             patch.object(search, "_pending", return_value=self.parts), patch.object(search, "_write") as write:
            with self.assertRaisesRegex(InvalidEvidence, "budget_exceeded"):
                search.build(self.db, "shop", budget_mib=1, apply=True)
            write.assert_not_called()
            for invalid in ((1, 3, 30), (1, 2, 40), (0, None, None)):
                write.return_value = invalid
                with self.assertRaisesRegex(InvalidEvidence, "size_mismatch"):
                    search.build(self.db, "shop", apply=True)

    def test_literal_match_sql_handles_digits_separators_and_unbuilt_groups(self):
        for term in ("00%_ ", "中英", "42", "abc'\\"):
            sql, args = ads._negative_match_sql(term, "v")
            self.assertEqual(args, [term, len(term), term])
            self.assertNotIn("has_long_number", sql)
            self.assertIn("s.batch_id IS NULL", sql)
            self.assertIn("jsonb_array_elements(n.entries)", sql)
            self.assertNotIn("LIKE", sql)
        sql, args = ads._negative_match_sql("12345678901", "v")
        self.assertIn("NOT s.has_long_number", sql)
        self.assertIn("strpos(s.folded_terms", sql)
        sql, args = ads._negative_match_sql("a\x1fb", "v")
        self.assertEqual(args, ["a\x1fb"])
        self.assertNotIn("folded_terms", sql)
        self.assertIn("jsonb_array_elements", sql)
        self.assertEqual(ads._negative_match_sql("", "v"), ("false", []))
        self.assertIn("n.negative_text", ads._negative_match_sql("xyz", None)[0])

    def test_shadow_never_revives_empty_or_tied_scope(self):
        now = datetime.now(timezone.utc)
        refs = {("19", None, "keyword"): ads._prefer_negative(None,
                ("keyword", "b", "s", "checked", 2, now, now, None))}
        ctx = dict(store_id="shop", sid=7, published=now)
        self.db.execute.return_value.__iter__.return_value = [
            ("19", "keyword", "37", "4", "b", "s", 1, True),
            ("19", "keyword", "38", "4", "b", "s", 1, False)]
        with patch.object(ads, "read_engine", return_value="v"):
            for state in ("empty", "conflict"):
                refs["19", "37", "keyword"] = replace(refs["19", None, "keyword"], state=state)
                result = ads._combined_counts(self.db, ctx, {}, ads.Options(search="12345678901"), refs)
                self.assertEqual([r[4] for r in result], ["38"])
                sql, args = self.db.execute.call_args.args
                self.assertIn("LEFT JOIN v6.negative_terms_v1", sql)
                self.assertIn("FROM v6.negative_index n JOIN v6.negative_coverage", sql)
                self.assertIn("x.bid IS DISTINCT FROM n.batch_id", sql)
                self.assertIn("c.verified_at<=%s", sql)
                self.assertIn("c.received_at<=%s", sql)
                self.assertNotIn("FROM v6.negative_snapshot", sql)
                self.assertIn('"bid":null', args[-1])
                self.db.execute.reset_mock()
                self.assertEqual(ads._combined_counts(self.db, ctx, {}, ads.Options(campaign_id="37"), refs), [])
                self.db.execute.assert_not_called()


class CompactProjectionIntegration(unittest.TestCase):
    def test_sealed_partial_backfill_and_search_match_unaccelerated_read(self):
        dsn = os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("isolated PG required")
        import lx_contract
        import v6_negative_index as ix
        from v6_store import canonical, connect, digest, install
        from test_v6_bulk import negative
        from test_v6_store import STORE, SID
        from uuid import uuid4

        with connect(dsn) as db, db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.endswith("_test") or db.info.dbname.startswith("test_"))
            install(db, STORE, SID)
            db.execute((Path(ix.__file__).parent / "v6_bulk.sql").read_text("utf8"))
            ix.install(db)
            bid = "e" * 64
            scope = dict(endpoint="/pb/openapi/newad/spNegativeTargetsOrKeywords", endpoint_id=53,
                         sid=SID, profile_id=19, filters=dict(target_type="keyword"))
            words = ["alpha", "Beta", "A%_C", "0" * 13, None, "雪 + X", "雪 + X", "u\x1fv"]
            entries = [negative(i + 1, negative_text=t, ad_group_id=4) for i, t in enumerate(words)]
            entries += [negative(9, negative_text="other"), negative(10, negative_text="红色", ad_group_id=5)]
            size = len(entries)
            raw = canonical(dict(code=0, data=entries, total=size)).encode()
            data = gzip.compress(raw)
            receipt = dict(page=1, records=size, records_through_page=size, sha256=digest(raw), request={})
            db.execute("""INSERT INTO v6.bulk_batch(batch_id,store_id,sid,scope_id,scope,collector_version,
                contract_version,first_receipt_sha256,expected_rows,page_size,page_count,received_rows,
                state,manifest_sha256,receipts_sha256,verified_at)
                VALUES (%s,%s,%s,%s,%s::jsonb,'fixture',%s,%s,%s,1000,1,%s,'checked',%s,%s,now())""",
                (bid, STORE, SID, bid, canonical(scope), lx_contract.VERSION, bid, size, size, bid, bid))
            db.execute("""INSERT INTO v6.bulk_page(batch_id,page_no,observed_at,receipt,receipt_sha256,
                field_issues,row_count,through_count,body_sha256,gzip_sha256,body_gzip,identities)
                VALUES (%s,1,now(),%s::jsonb,%s,'[]',%s,%s,%s,sha256(%s),%s,%s::uuid[])""",
                (bid, canonical(receipt), bid, size, size, digest(raw), data, data, [uuid4() for _ in entries]))
            ix.project(db, STORE, bid, free_mib=0)
            ctx = dict(store_id=STORE, sid=SID, published=db.execute("SELECT clock_timestamp()").fetchone()[0])
            options = ads.Options(ad_type="SP", profile_id="19")
            refs = ads._negative_refs(db, ctx, {}, options)
            needles = ("", "12345678901", "0" * 13, "a%_", "a_e", "雪 + x", "红", "other", "abeta",
                       "alpha\x1fbeta", "u\x1fv", " " * 30)

            def read():
                return {term: sorted(ads._combined_counts(db, ctx, {}, replace(options, search=term), refs))
                        for term in needles}

            with patch.object(ads, "read_engine", return_value=None):
                expected = read()
            self.assertEqual([r[6] for r in expected[""] if r[5] == "4"], [len(words)])
            for term in ("abeta", "alpha\x1fbeta", "a_e", "12345678901"):
                self.assertFalse(any(r[-1] for r in expected[term]))
            for term in ("u\x1fv", "a%_", "0" * 13, "红"):
                self.assertTrue(any(r[-1] for r in expected[term]))
            search.install(db)
            self.assertTrue(search.read_engine(db))
            self.assertEqual(search.build(db, STORE, batch=bid)["rows"], size)
            self.assertEqual(read(), expected)
            self.assertEqual(search.build(db, STORE, batch=bid, apply=True, limit=1)["parts"], 1)
            self.assertEqual(read(), expected)
            self.assertEqual(search.build(db, STORE, batch=bid, apply=True)["parts"], 2)
            self.assertEqual(read(), expected)
            self.assertEqual(search.build(db, STORE, batch=bid, apply=True)["parts"], 0)
            # Caller-supplied counts or search text must never be trusted.
            db.execute("UPDATE v6.negative_terms_v1 SET entry_count=999,folded_terms='wrong' WHERE batch_id=%s",
                       (bid,))
            self.assertEqual(read(), expected)
            self.assertEqual(ix.project(db, STORE, bid, free_mib=0)["state"], "replayed")
