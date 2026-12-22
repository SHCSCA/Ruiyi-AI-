"""Released metric contract tests, using a scripted PG read cursor."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import v6_read as read
from v6_metrics import ADDITIVE, InvalidEvidence, PT

A = date(2026, 11, 30)
B = date(2026, 12, 1)
C = date(2026, 12, 2)
NOW = datetime(2026, 12, 3, 4, 15, 5, tzinfo=timezone.utc)
SCOPE = "f" * 64
BINDING = ("demo", SCOPE, 123)
HEADER = (A, C, NOW, "manifest", False, 42, "USD", PT.key)
DAYS = [(A, "first", NOW, None, True), (B, "second", NOW, None, True), (C, "third", NOW, NOW, True)]


def db_for(*sets, days=None, header=HEADER, stage="verified"):
    db = MagicMock()
    cursor, dates, dims = MagicMock(), MagicMock(), MagicMock()
    if header:
        a, c, stamp, _, live, sid, currency, zone = header
        valid = {d: bid for d, bid, *_ in DAYS if a <= d <= c}
        sha = read.manifest_hash(stage, BINDING[0], SCOPE, valid)
        cursor.fetchone.return_value = (123, a, c, sha, live, c, stamp)
        dates.fetchall.return_value = list(valid.items())
        dims.fetchone.return_value = (sid, currency, zone)
    else:
        cursor.fetchone.return_value = None
    steps = [MagicMock(), cursor, dates, dims]
    for rows in (DAYS if days is None else days, *sets):
        step = MagicMock()
        step.fetchall.return_value = rows
        steps.append(step)
    db.execute.side_effect = steps
    return db


def sums(days=1, count=1, amount="100", spend="3", sales="12"):
    return {**dict.fromkeys(read.FIELDS, 0), "n": count, "days": days,
            "amount": Decimal(amount), "spend": Decimal(spend), "ad_sales_amount": Decimal(sales),
            "acos": Decimal("0.2499999"), "tacos": Decimal("0.03001"), "roas": Decimal("4.001")}


def facts(bucket, **changes):
    metrics = sums(**changes)
    return (bucket, *(metrics[k] for k in read._KEYS))


class Binding(unittest.TestCase):
    def test_nested_reads_share_snapshot_only_on_the_same_connection(self):
        first, second = MagicMock(), MagicMock()
        with read.snapshot(first):
            with read.snapshot(first):
                with read.snapshot(second):
                    pass
            with read.snapshot(first):
                pass
        self.assertEqual((first.transaction.call_count, second.transaction.call_count), (1, 1))
        self.assertIn("REPEATABLE READ, READ ONLY", first.execute.call_args.args[0])
        with read.snapshot(first):
            pass
        self.assertEqual(first.transaction.call_count, 2)

    def test_invalid_release_scope_and_holes_fail_before_metrics(self):
        for db, issue in [
            (db_for(header=None), "release_unavailable"),
            (db_for(header=(B, *HEADER[1:])), "outside_release_scope"),
            (db_for(days=[DAYS[0], DAYS[2]]), "release_day_gap"),
            (db_for(days=[DAYS[0], DAYS[0], DAYS[2]]), "release_day_gap"),
            (db_for(days=[DAYS[0], (*DAYS[1][:-1], False), DAYS[2]]), "invalid_release_batch"),
            (db_for(days=[DAYS[0], (B, "first", NOW, NOW, True), DAYS[2]]), "invalid_release_batch"),
        ]:
            with self.subTest(issue=issue), self.assertRaisesRegex(InvalidEvidence, issue):
                read.overview(db, *BINDING, A, C)

    def test_store_binding_and_checked_state_are_explicit(self):
        db = db_for([facts(None), facts(A)], days=DAYS[:1])
        report = read.overview(db, *BINDING, str(A), str(A))
        calls = db.execute.call_args_list
        self.assertIn("READ ONLY", calls[0].args[0])
        self.assertEqual(calls[1].args[1], ("demo", SCOPE, "verified", 123, 123))
        self.assertIn("b.state='checked'", calls[4].args[0])
        sql = calls[5].args[0]
        self.assertIn("d.batch_id=r.batch_id", sql)
        self.assertIn("d.scope_id=r.scope_id", sql)
        self.assertEqual(report["meta"]["release_id"], 123)
        self.assertIsNone(report["meta"]["source_updated_at"])

    def test_preview_is_explicit_and_manifest_is_revalidated(self):
        db = db_for([facts(None), facts(A)], days=DAYS[:1], stage="preview")
        report = read.overview(db, *BINDING, A, A, stage="preview")
        self.assertEqual(report["meta"]["stage"], "preview")
        self.assertEqual(db.execute.call_args_list[1].args[1][2], "preview")
        with self.assertRaisesRegex(InvalidEvidence, "invalid_manifest"):
            read.overview(db_for(stage="preview"), *BINDING, A, C)

    def test_boundaries_for_weeks_and_months(self):
        start = A - timedelta(days=1)  # Sunday
        self.assertEqual(list(read._spans(start, C, "week")), [(start, start), (A, C)])
        self.assertEqual(list(read._spans(start, C, "month")), [(start, A), (B, C)])
        leap = date(2024, 2, 29)
        self.assertEqual(list(read._spans(leap, leap + read.DAY, "month"))[0], (leap, leap))


class ProductMetrics(unittest.TestCase):
    def test_only_explicit_child_can_use_direct_single_day_values(self):
        for filters, expected in [({}, "0.25"), ({"parent_asin": "parent"}, "0.25"),
                                  ({"child_asin": "child"}, "0.2499999")]:
            db = db_for([facts(None), facts(A)], days=DAYS[:1])
            result = read.overview(db, *BINDING, A, A, **filters)
            self.assertEqual(result["total"]["values"]["acos"], Decimal(expected))
            self.assertEqual(result["total"]["display"]["acos"], Decimal("25.00"))
            self.assertEqual(result["total"]["display"]["roas"], Decimal("4.00"))

    def test_period_control_matches_exact_daily_batch_mapping(self):
        rows = [facts(A), facts(B), facts(None, days=2, count=2)]
        control = {**sums(), "acos": Decimal("0.24"), "roas": Decimal("4.20")}
        db = db_for(rows, [(A, B, "period")], [("period", control)], days=DAYS[:2])
        report = read.overview(db, *BINDING, A, B, child_asin="child")
        self.assertEqual(report["total"]["reference_batch"], "period")
        self.assertEqual(report["total"]["basis"], "lingxing_period")
        self.assertEqual(report["total"]["display"]["roas"], Decimal("4.20"))
        self.assertEqual(report["series"][0]["basis"], "lingxing_day")
        control_query = db.execute.call_args_list[6]
        self.assertIn("c.inputs->'daily'=x.daily", control_query.args[0])
        self.assertIn("c.kind='period_v1' AND c.outcome='matched'", control_query.args[0])
        self.assertIn("n.inputs->'daily'=x.daily", control_query.args[0])
        self.assertIn("(n.checked_at,n.check_id)>(c.checked_at,c.check_id)", control_query.args[0])
        self.assertEqual(json.loads(control_query.args[1][0])[0]["daily"], {str(A): "first", str(B): "second"})
        self.assertEqual(control_query.args[1][1:4], (BINDING[2],*BINDING[:2]))
        self.assertIn("c.checked_at<=r.published_at", control_query.args[0])
        self.assertIn("c.inputs->>'stage'=%s", control_query.args[0])
        self.assertIn("n.inputs->>'stage'=%s", control_query.args[0])
        self.assertEqual(control_query.args[1][4:6], ("verified", "verified"))
        self.assertIn("b.scope->'filters'->>'sid'=%s", control_query.args[0])
        self.assertIn("b.source_kind='response'", control_query.args[0])
        self.assertIn("c.results->>'difference_count'='0'", control_query.args[0])
        self.assertEqual(json.loads(control_query.args[1][6]), list(ADDITIVE))

    def test_category_filter_applies_to_same_business_day_as_child_and_parent(self):
        db = db_for([facts(A), facts(None)], days=DAYS[:1])
        report = read.overview(db, *BINDING, A, A, category="unclassified", child_asin="child",
                               parent_asin="P1")
        sql, args = db.execute.call_args_list[5].args
        self.assertIn("c.parent_asin=d.parent_asin", sql)
        self.assertIn("c.store_id=d.store_id", sql)
        self.assertEqual(args[-3:], (["P1"], ["child"], "unclassified"))
        self.assertEqual(report["meta"]["category_basis"], "current_parent_configuration")
        self.assertEqual(report["meta"]["category"], "unclassified")
        with self.assertRaisesRegex(InvalidEvidence, "invalid_scope_category"):
            read.overview(db, *BINDING, A, A, category="unknown")

    def test_negative_denominator_and_absent_direct_values_do_not_claim_original_ratios(self):
        daily = sums(amount="-100", sales="-12")
        from v6_metrics import aggregate
        self.assertEqual(aggregate([daily])["sources"]["acos"], "negative_denominator")
        self.assertIsNone(aggregate([dict(daily, spend="-1")])["values"]["roas"])
        self.assertEqual(aggregate([daily],original=True)["sources"]["tacos"], "lingxing")
        group = read._metrics(daily, A, A, False)
        for name in ("acos", "tacos"):
            self.assertIsNone(group["display"][name])
            self.assertIsNone(group["values"][name])
            self.assertEqual(group["sources"][name], "negative_denominator")
        self.assertIn("CASE WHEN g.amount>0", read._sort("tacos", False))
        self.assertEqual(read._metrics(daily, A, A, True)["sources"]["tacos"], "lingxing")
        missing = dict(sums(days=2, count=2), acos=None, tacos=None, roas=None)
        result = read._metrics(missing, A, B, True, reference="r", control=missing)
        self.assertEqual(result["basis"], "ratio_of_sums")
        self.assertIsNone(result["reference_batch"])
        self.assertEqual(result["display"]["tacos"], Decimal("3.00"))

    def test_daily_null_ratios_keep_source_null_even_with_positive_denominators(self):
        row = dict(sums(), acos=None, roas=None, tacos=Decimal("0.58"))
        item = read._metrics(row, A, A, True)
        self.assertEqual(item["display"], dict(acos=None,tacos=Decimal("58.00"),roas=None))
        self.assertEqual(item["sources"], dict(acos="not_returned",tacos="lingxing",roas="not_returned"))
        self.assertEqual(item["basis"],"lingxing_day")
        empty = read._metrics(dict(row, tacos=None), A, A, True)
        self.assertEqual(empty["sources"],dict.fromkeys(read.RATIOS, "not_returned"))
        self.assertEqual(empty["basis"],"lingxing_day")
        for k in read.RATIOS:
            self.assertEqual(read._sort(k, True), "g."+k)
            self.assertEqual(read._metrics(row,A,A,False)["sources"][k], "ratio_of_sums")

    def test_unmatched_or_inconsistent_period_uses_ratio_of_sums(self):
        rows = [facts(None, days=2, count=2)]
        for controls in [([],), ([(A, B, "period")], [("period", sums(amount="9999"))])]:
            db = db_for(rows, *controls, days=DAYS[:2])
            report = read.overview(db, *BINDING, A, B, grain="period", child_asin="C1")
            self.assertIsNone(report["total"]["reference_batch"])
            self.assertEqual(report["total"]["values"]["acos"], Decimal("0.25"))
            self.assertEqual(report["series"][0]["basis"], "ratio_of_sums")

    def test_filtered_days_are_not_invented(self):
        rows = [facts(None, days=2, count=2), facts(A), facts(C)]
        report = read.overview(db_for(rows), *BINDING, A, C, child_asin="child", sku="SKU-1")
        self.assertEqual(report["total"]["observed_days"], 2)
        self.assertEqual(report["total"]["expected_days"], 3)
        self.assertEqual(report["total"]["basis"], "ratio_of_sums")
        self.assertEqual(report["series"][1]["basis"], "not_returned")
        self.assertIsNone(report["series"][1]["values"]["amount"])

    def test_unknown_extras_zero_denominators_and_sentinels(self):
        row = sums(amount="0", spend="0", sales="0")
        row.update(clicks=None, tacos=Decimal("-1"))
        grouped = read._metrics(row, A, A, False)
        self.assertTrue(all(grouped["display"][k] is None for k in read.RATIOS))
        self.assertIsNone(grouped["values"]["clicks"])
        self.assertEqual(read._metrics(row, A, A, True)["display"]["tacos"], Decimal("-100.00"))
        for field in ADDITIVE:
            with self.subTest(field=field), self.assertRaises(InvalidEvidence):
                read._metrics({**row, field: None}, A, A, False)


class ProductPaging(unittest.TestCase):
    def test_unassigned_groups_do_not_collapse_and_skus_never_multiply_sales(self):
        key = "unassigned:C1"
        record = {**sums(), "group_key": key, "parents": [None], "child_count": 1, "representative": "C1"}
        labels = [(key, "Name", "https://example.com/item.jpg", NOW, None, ["AAA", "BBB"])]
        db = db_for([(7, record)], labels, days=DAYS[:1])
        page = read.products(db, *BINDING, A, A, unassigned=True, sku=["BBB", "AAA"],
                             page=2, page_size=2, search="A%_'", sort="acos")
        self.assertEqual(page["total"], 7)
        item = page["items"][0]
        self.assertEqual(item["assignment"], "unassigned")
        self.assertEqual(item["child_asin"], "C1")
        self.assertEqual(item["seller_skus"], ["AAA", "BBB"])
        self.assertEqual(item["values"]["amount"], Decimal("100"))
        self.assertEqual(item["small_image_url"], "https://example.com/item.jpg")
        self.assertIsNone(item["source_updated_at"])
        sql, args = db.execute.call_args_list[5].args
        self.assertIn("d.seller_skus &&", sql)
        self.assertNotIn("unnest", sql)
        self.assertNotIn("A%_'", sql)
        self.assertIn("A%_'", args)
        self.assertIn("HAVING bool_or", sql)
        self.assertIn("'unassigned:'||d.child_asin", sql)
        self.assertIn('g.group_key COLLATE "C" ASC', sql)
        self.assertEqual(args[-2:], (3, 4))

    def test_child_reassigned_during_interval(self):
        key = "child:C2"
        record = {**sums(days=2, count=2), "group_key": key, "parents": ["P1", "P2"],
                  "child_count": 1, "representative": "C2"}
        label = (key, None, "https://example.com/i?token=bad", NOW, NOW, [])
        db = db_for([], [(1, record)], [label],
                    [("C2", "P2", [[B,B]]), ("C2", "P1", [[A,A]])], days=DAYS[:2])
        item = read.products(db, *BINDING, A, B, level="child")["items"][0]
        self.assertIsNone(item["parent_asin"])
        self.assertEqual(item["parent_asins"], ["P1", "P2"])
        self.assertEqual(item["assignment"], "mixed")
        self.assertIsNone(item["small_image_url"])
        self.assertEqual(item["assignment_history"], [
            {"parent_asin":"P1","start_date":str(A),"end_date":str(A)},
            {"parent_asin":"P2","start_date":str(B),"end_date":str(B)}])

    def test_only_selected_owner_dates_are_attached_and_gaps_are_not_filled(self):
        key = "child:C2"
        record = {**sums(days=2, count=2), "group_key": key, "parents": ["P1"],
                  "child_count": 1, "representative": "C2"}
        label = (key, None, None, NOW, NOW, [])
        db = db_for([], [(1, record)], [label], [("C2","P1",[[A,A],[C,C]])], [("P1","tub",8)])
        result = read.products(db, *BINDING, A, C, level="child", parent_asin="P1", category="tub")
        history = result["items"][0]["assignment_history"]
        self.assertEqual([r["start_date"] for r in history], [str(A), str(C)])
        self.assertEqual(result["meta"]["category_revisions"], {"P1": 8})
        self.assertEqual(history[-1]["category_revision"], 8)
        sql, args = db.execute.call_args_list[-2].args
        self.assertIn("range_agg", sql)
        self.assertEqual(args[-3:], (["P1"], "tub", ["C2"]))
        broken = db_for([], [(1, record)], [label], [("C2","P1",[[A,C]])])
        with self.assertRaisesRegex(InvalidEvidence,"membership_mismatch"):
            read.products(broken, *BINDING, A, C, level="child")

    def test_page_beyond_last_preserves_total(self):
        db = db_for([(23, None)], days=DAYS[:1])
        page = read.products(db, *BINDING, A, A, page=10)
        self.assertEqual((page["total"], page["items"]), (23, []))
        with self.assertRaises(InvalidEvidence):
            read.products(db, *BINDING, A, A, page_size=0)
        with self.assertRaises(InvalidEvidence):
            read.Filters.parse("P1", None, None, True)
        with self.assertRaises(InvalidEvidence):
            read._sort("amount DESC --", True)


if __name__ == "__main__":
    unittest.main()
