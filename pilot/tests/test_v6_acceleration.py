"""Release-bound projection checks. No live database, schema writes, or credential access."""
from datetime import date
from decimal import Decimal
import io
import os
import unittest
from unittest.mock import MagicMock, patch

from lx_contract import strict_loads
import v6_acceleration as acc
import v6_read as read
from v6_metrics import PT, VERSION, InvalidEvidence
from v6_store import canonical, digest


A, B = date(2026, 3, 7), date(2026, 3, 8)
STORE, SCOPE, ID = "fixture", "s"*64, 81
DAY = "a"*64
CONTROL = "b"*64
FILTERS = read.Filters.parse(None, None, None, False)


def release(first=A, last=A, store=STORE, scope=SCOPE, rid=ID, stage="preview", batch=DAY,
            manifest="c"*64, dictionary=VERSION):
    days = {first: batch}
    if first != last:
        days[last] = "d"*64
    meta = dict(stage=stage, manifest_sha256=manifest, currency="USD", timezone=PT.key,
                dictionary=dictionary, days=len(days))
    return read.Release(store, scope, rid, first, last, 42, days, meta)


def grouped(n, *, daily=True):
    days = 1 if daily else 2
    rows, labels = [], {}
    for i in range(1, n+1):
        key = f"child:C{i:04d}"
        row = dict.fromkeys(read.FIELDS, 0)
        row.update(group_key=key, n=days, days=days, control=None, child_count=1, position=i,
                   representative=f"C{i:04d}", parents=["P1"], acos=1, tacos=1, roas=0,
                   amount=0, spend=Decimal("1.000000000000000001"), clicks=None)
        rows.append(row)
        labels[key] = dict(title=f"商品 {i}", seller_skus=["A", "B"], small_image_url=None,
                           captured_at="2026-03-09T00:00:00-07:00", source_updated_at=None)
    return rows, labels


def prepared(rows, labels, current=release()):
    binding = acc.Binding.from_release(current, "child", None)
    blocks = acc._encode(rows, labels)
    hashes = [digest(body) for body in blocks]
    revision = [(DAY, "512", len(rows), len(rows))]
    root = acc._root(binding.key, digest(canonical(revision)), len(rows), hashes)
    header = (len(rows), hashes, root, *binding.fields)
    db = MagicMock()
    db.info.dbname = "isolated_test"
    source, rev, content = MagicMock(), MagicMock(), MagicMock()
    source.fetchone.return_value = header
    rev.fetchall.return_value = revision
    content.fetchall.return_value = list(enumerate(blocks))
    db.execute.side_effect = [source, rev, content]
    return db, source, rev, content


class Eligibility(unittest.TestCase):
    def test_only_unfiltered_amount_descending(self):
        self.assertTrue(acc.eligible(FILTERS, "", "amount", True))
        self.assertTrue(acc.eligible(read.Filters.parse(None, None, None, False, category="ALL"), "", "amount", True))
        for args in (("P", None, None, False), (None, "C", None, False), (None, None, "sku", False),
                     (None, None, None, True), ("P", None, None, False, True), (None, None, None, False, False, "tub")):
            self.assertFalse(acc.eligible(read.Filters.parse(*args), "", "amount", True))
        for args in (("x", "amount", True), ("", "amount", False), ("", "acos", True), (None, "amount", True)):
            self.assertFalse(acc.eligible(FILTERS, *args))

    def test_keys_bind_whole_manifest_selected_dates_controls_level_and_dictionary(self):
        def key(item, level="child", control=None):
            return acc.Binding.from_release(item, level, control).key
        keys = [key(release()), key(release(last=B)), key(release(last=B), control=CONTROL),
                key(release(), "parent"), key(release(store="other")), key(release(scope="other")),
                key(release(rid=ID+1)), key(release(manifest="other")), key(release(batch="new")),
                key(release(dictionary="next"))]
        self.assertEqual(len(keys), len(set(keys)))
        with self.assertRaises(InvalidEvidence):
            key(release(stage="verified"))
        with self.assertRaises(InvalidEvidence):
            key(release(), "parent", CONTROL)

    def test_cli_refuses_non_test_and_guard_refuses_verified(self):
        db = MagicMock()
        db.info.dbname = "shop_test"
        db.info.server_version = 180001
        db.execute.return_value.fetchone.return_value = ("shop_test",)
        with patch.object(acc.v6_context, "binding", return_value={"stage": "verified"}):
            with self.assertRaisesRegex(InvalidEvidence, "preview_required"):
                acc.install(db)
        with patch.object(acc, "connect") as connect, patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(acc.main(["install", "--database", "shop"]), 2)
            connect.assert_not_called()


class Integrity(unittest.TestCase):
    def test_page_crosses_blocks_unaligned_tail_and_past_end(self):
        rows, labels = grouped(124)
        blocks = acc._encode(rows, labels)
        hashes = list(map(digest, blocks))
        all_blocks = list(enumerate(blocks))
        for page, size, selected in ((2, 41, all_blocks[:2]), (3, 41, all_blocks[1:]),
                                     (4, 41, all_blocks[2:]), (5, 41, []), (1, 500, all_blocks)):
            total, subset, found = acc._slice(124, page, size, hashes, selected)
            self.assertEqual(total, 124)
            self.assertEqual(subset, rows[(page-1)*size:page*size])
            self.assertEqual(set(found), {r["group_key"] for r in subset})
        self.assertIsInstance(strict_loads(blocks[0])[0][0]["spend"], Decimal)
        self.assertEqual(acc._slice(124, 6, 25, hashes, []), (124, [], {}))

    def test_stale_header_revision_or_bad_block_reject_entire_page(self):
        for issue in ("header", "source", "damage", "missing", "rank"):
            db, source, rev, content = prepared(*grouped(2))
            if issue == "header":
                header = source.fetchone.return_value
                source.fetchone.return_value = (*header[:-1], "old-layout")
            if issue == "source":
                rev.fetchall.return_value = [(DAY, "513", 2, 2)]
            if issue == "damage":
                content.fetchall.return_value = [(0, "[]")]
            if issue == "missing":
                content.fetchall.return_value = []
            if issue == "rank":
                content.fetchall.return_value = [(1, content.fetchall.return_value[0][1])]
            self.assertIsNone(acc.lookup(db, release(), FILTERS, "child", 1, 25, "", "amount", True, None), issue)

    def test_valid_header_receipts_and_block_roundtrip(self):
        rows, labels = grouped(2)
        db, *_ = prepared(rows, labels)
        self.assertEqual(acc.lookup(db, release(), FILTERS, "child", 1, 25, "", "amount", True, None),
                         (2, rows, labels))

    def test_multi_day_control_header_is_mandatory_for_period_sentinel(self):
        rows, labels = grouped(1, daily=False)
        row = rows[0]
        control = {key: row[key] for key in (*read.ADDITIVE, *read.RATIOS)}
        row["control"] = control
        text = acc._encode(rows, labels)[0]
        _, restored, _ = acc._slice(1, 1, 25, [digest(text)], [(0, text)])
        supplied = restored[0]
        exact = read._metrics(supplied, A, B, True, reference=CONTROL, control=supplied["control"])
        fallback = read._metrics(supplied, A, B, True, reference=None, control=supplied["control"])
        self.assertEqual(exact["basis"], "lingxing_period")
        self.assertEqual(exact["display"], {"acos": 100, "tacos": 100, "roas": 0})
        self.assertEqual(fallback["sources"]["acos"], "zero_denominator")
        self.assertIsNone(fallback["display"]["tacos"])

    def test_schema_absent_falls_back_but_connection_error_propagates(self):
        db = MagicMock()
        db.info.dbname = "shop_test"
        for code, expected in (("42P01", None), ("08003", RuntimeError)):
            error = RuntimeError()
            error.sqlstate = code
            db.execute.side_effect = error
            args = (db, release(), FILTERS, "parent", 1, 25, "", "amount", True, None)
            if expected:
                with self.assertRaises(expected):
                    acc.lookup(*args)
            else:
                self.assertIsNone(acc.lookup(*args))

    def test_single_child_raw_sentinel_and_dynamic_category_survive(self):
        rows, labels = grouped(1)
        cached = (1, rows, labels)
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [("P1", "tub", 5)]
        with patch.dict(os.environ, {"RUIYI_V6_PRODUCT_ACCELERATION": "1"}), \
             patch.object(read, "_release", return_value=release()), \
             patch.object(acc, "lookup", return_value=cached), \
             patch.object(read, "_page", return_value=(1, rows)) as original, \
             patch.object(read, "_labels", return_value=labels):
            request = (db, STORE, SCOPE, ID, A, A)
            result = read.products(*request, level="child", category="ALL", stage="preview")
            self.assertTrue(read.product_projection_hit())
            original.assert_not_called()
            item = result["items"][0]
            self.assertEqual(item["display"], {"acos": 100, "tacos": 100, "roas": 0})
            self.assertEqual(item["sources"]["acos"], "lingxing")
            self.assertEqual(item["values"]["spend"], Decimal("1.000000000000000001"))
            self.assertIsNone(item["values"]["clicks"])
            self.assertEqual(item["category"], "tub")
            self.assertEqual(item["assignment_history"][0]["category_revision"], 5)
            with patch.dict(os.environ, {"RUIYI_V6_PRODUCT_ACCELERATION": "0"}):
                direct = read.products(*request, level="child", category="ALL", stage="preview")
            self.assertFalse(read.product_projection_hit())
            self.assertEqual(result, direct)
            db.execute.return_value.fetchall.return_value = [("P1", "shower", 6)]
            updated = read.products(*request, level="child", category="ALL", stage="preview")
            self.assertTrue(read.product_projection_hit())
            self.assertEqual(updated["items"][0]["assignment_history"][0]["category_revision"], 6)
            self.assertEqual(updated["items"][0]["category"], "shower")
            self.assertEqual(item["category"], "tub")
            original.assert_called_once()

    def test_release_rejection_precedes_any_cache_lookup(self):
        with patch.dict(os.environ, {"RUIYI_V6_PRODUCT_ACCELERATION": "1"}), \
             patch.object(read, "_release", side_effect=InvalidEvidence("invalid_release_batch")), \
             patch.object(acc, "lookup") as lookup:
            with self.assertRaisesRegex(InvalidEvidence, "invalid_release_batch"):
                read.products(MagicMock(), STORE, SCOPE, ID, A, A, stage="preview")
            lookup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
