"""Offline evidence checks. All stores, groups, dates and receipts are synthetic."""
from dataclasses import astuple, replace
from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import MagicMock, patch

from v6_ad_routes import Candidate, QUERY
from v6_metrics import InvalidEvidence, bounds
from v6_store import canonical, digest, scope_of
import w12_term_proof as proof

DAY = date(2026, 11, 1)
ONE = timedelta(days=1)
LAST = DAY + ONE
AT = bounds(LAST)[0] + timedelta(minutes=10)
CTX = dict(store_id="fixture", sid=100, scope_version=9, published=AT, ad_days={DAY:"old", LAST:"new"})
SCOPE = ("fixture", 100, 72)


def receipt(day, kind, count=0, at=AT):
    request = dict(sid=100, show_detail=1, offset=0, report_date=str(day), target_type=kind)
    scope = dict(scope_of(QUERY, request), profile_id="77")
    candidate = Candidate(digest(kind + str(day)), QUERY, digest(canonical(scope)), scope, 100, "USD",
                          "test/1", at, "response", "captured" if count else "empty", True, count, count, 1, False)
    return candidate, (candidate.batch_id, 1, request, count, count, at)


class Receipts(TestCase):
    def test_both_empty_pages_are_real_evidence_even_without_an_active_group(self):
        for day in (DAY, LAST):
            source = MagicMock()
            kw, a = receipt(day, "keyword")
            target, b = receipt(day, "target")
            source.execute.side_effect = [[(*astuple(x), day, day) for x in (kw, target)], [a, b]]
            rows = proof._read_receipts(source, CTX, "77", {day})
            self.assertEqual(rows, {day:("empty", "empty", kw.batch_id, target.batch_id)})
            self.assertEqual(source.execute.call_args_list[0].args[1][-2:], (AT, AT))

    def test_blocked_wrong_profile_missing_page_and_partial_projection_cannot_prove_zero(self):
        kw, a = receipt(DAY, "keyword", 1)
        target, b = receipt(DAY, "target")
        foreign = dict(target.scope, profile_id="78")
        for alt, pages, counts, expected in (
            (target, [a, b], [(kw.batch_id, 1, True)], ("captured", "empty")),
            (target, [a], [(kw.batch_id, 1, True)], ("captured", "conflict")),
            (target, [a, b], [], ("unprojected", "empty")),
            (replace(target, blocking=True), [a], [(kw.batch_id, 1, True)], ("captured", "conflict")),
            (replace(target, source="extracted"), [a, b], [(kw.batch_id, 1, True)], ("captured", "conflict")),
            (replace(target, scope=foreign, scope_id=digest(canonical(foreign))), [a],
             [(kw.batch_id, 1, True)], ("captured", "missing")),
        ):
            source = MagicMock()
            source.execute.side_effect = [[(*astuple(x), DAY, DAY) for x in (kw, alt)], pages, counts]
            self.assertEqual(proof._read_receipts(source, CTX, "77", {DAY})[DAY][:2], expected)

    def test_intraday_on_a_closed_date_and_later_failed_receipt_block_fallback(self):
        source = MagicMock()
        kw, a = receipt(DAY, "keyword", at=AT-ONE)
        target, b = receipt(DAY, "target", at=AT-ONE)
        newer = replace(target, received_at=AT, batch_id=digest("failure"), state="partial")
        source.execute.side_effect = [[(*astuple(x), DAY, DAY) for x in (kw, target, newer)], [a, b]]
        self.assertEqual(proof._read_receipts(source, CTX, "77", {DAY})[DAY][:2],
                         ("intraday_only", "conflict"))

    def test_existing_receipt_reuse_and_sparse_rechecks(self):
        db, src = MagicMock(), MagicMock()
        record = ("empty", "captured", digest("a"), digest("b"))
        original = {DAY:record, LAST:record}
        self.assertEqual(proof._receipts(db, src, SCOPE, CTX, "77", original), original)
        src.execute.assert_not_called()
        db.cursor.assert_not_called()
        dates = {DAY, LAST, DAY-30*ONE}
        with patch.object(proof, "select_batches", return_value={}) as select:
            result = proof._read_receipts(src, CTX, "77", dates)
            self.assertEqual(set(result), dates)
            self.assertEqual([x.args[2:4] for x in select.call_args_list], [(DAY-30*ONE, DAY-30*ONE), (DAY, LAST)])


class Ownership(TestCase):
    owners = {"a":"one", "b":"one", "c":"two"}
    group = "101", "201"
    family = ["one", "two"]

    def groups(self, daily=(), directory=(), membership=()):
        return proof._ownership(self.owners, {DAY-ONE, DAY, LAST}, daily, directory, membership, LAST)

    def test_directory_is_not_backdated_and_history_covers_only_named_children(self):
        rows, fallback = self.groups(directory=[(*self.group, self.family, ["a", "c"], LAST)],
                                    membership=[(*self.group, self.family, "a", [DAY, LAST+ONE])])
        self.assertEqual(set(rows), fallback)
        self.assertEqual(set(rows), {(d, *self.group) for d in (DAY, LAST)})
        self.assertEqual(rows[(DAY, *self.group)], (set(self.family), {"a"}, {"a"}))
        self.assertEqual(rows[(LAST, *self.group)], (set(self.family), {"a", "c"}, {"a", "c"}))

    def test_daily_group_preserves_selector_and_unions_same_group_permissions_only(self):
        daily = [(d, *self.group, ["one"], ["a", "b"], ["a"]) for d in (DAY, LAST)]
        directory = [(*self.group, self.family, ["a", "c"], LAST)]
        rows, fallback = self.groups(daily, directory)
        self.assertFalse(fallback)
        self.assertEqual(rows[(DAY, *self.group)], ({"one"}, {"a", "b"}, {"a"}))
        self.assertEqual(rows[(LAST, *self.group)], (set(self.family), {"a", "b", "c"}, {"a"}))

    def test_mixed_and_conflicting_evidence_never_grants_an_empty_day(self):
        directory = [(*self.group, self.family, ["a", "c"], LAST)]
        for bad in ((["one"], ["a", "other"], ["a"]), (["one"], ["c"], ["c"]),
                    (["one"], ["a"], ["b"]), (["one"], ["a"], [])):
            self.assertFalse(self.groups([(LAST, *self.group, *bad)], directory)[0])
        for bad in ((["two"], "a"), (self.family, "other")):
            self.assertFalse(self.groups(directory=directory, membership=[(*self.group, *bad, [LAST])])[0])
        self.assertFalse(self.groups(directory=[(*self.group, ["one"], ["a", "foreign"], LAST)])[0])
        self.assertFalse(self.groups(membership=[(*self.group, self.family, "a", [DAY])])[0])

    def test_orphan_terms_and_unapproved_batches_cannot_be_treated_as_zeros(self):
        src = MagicMock()
        dates = {(d, *self.group) for d in (DAY, LAST)}
        receipts = {DAY:("captured", "empty", digest("kw"), digest("target")),
                    LAST:("missing", "captured", None, digest("unpaired"))}
        src.execute.return_value = [(DAY, *self.group)]
        self.assertEqual(proof._unpublished(src, SCOPE, "77", receipts, dates), {(DAY, *self.group)})
        query, args = src.execute.call_args.args
        self.assertEqual(args[:5], ([DAY], ["101"], ["201"], [digest("kw")], ["keyword"]))
        for clause in ("t.scope_id=b.scope_id", "t.batch_id=p.bid", "t.report_date=p.day", "t.ad_group_id=p.g"):
            self.assertIn(clause, query)

    def test_nonconsecutive_dates_keep_the_gap_and_repeated_pin_has_no_writes(self):
        daily = [(d, *self.group, ["one"], ["a"], ["a"]) for d in (LAST, DAY-ONE)]
        segments = proof._segments(self.groups(daily)[0])
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0][-1], [DAY-ONE, LAST])
        self.assertEqual(segments, proof._segments(self.groups(daily[::-1])[0]))
        db = MagicMock()
        db.execute.return_value.fetchone.side_effect = [(0,), None]
        proof._pin(db, SCOPE, CTX, segments)
        signature = db.execute.call_args.args[1][-1]
        second = MagicMock()
        second.execute.return_value.fetchone.side_effect = [(1,), (signature,), (1,), (digest("other"),)]
        proof._pin(second, SCOPE, CTX, segments)
        second.cursor.assert_not_called()
        self.assertTrue(all("INSERT" not in call.args[0] for call in second.execute.call_args_list))
        with self.assertRaises(InvalidEvidence):
            proof._pin(second, SCOPE, CTX, segments)
