"""Synthetic SP campaign reconciliation. No real store connection or credentials."""
from dataclasses import astuple, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import v6_ad_compare as compare
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical, digest, scope_of

DAY = date(2026, 12, 6)
SID = 42
STAMP = datetime(2026, 12, 13, 20, tzinfo=timezone.utc)


def request(role):
    query = {"sid": SID, "report_date": str(DAY), "show_detail": 1, "offset": 0, "length": 1000}
    if role in ("keyword", "target"):
        query["target_type"] = role
    return query


def metadata(role):
    endpoint = compare.ROUTES[role]
    scope = scope_of(endpoint, request(role))
    return compare.Batch(digest(role), endpoint, digest(canonical(scope)), scope, SID, "USD",
                         "lx-product-1+lx-ads/1.0.0", STAMP, "response", "captured",
                         True, 1, 1, 1, False)


def facts(cost, clicks=1, orders=0, units=0, sales="0"):
    return {"cost": Decimal(cost), "clicks": clicks, "orders": orders, "units": units,
            "sales": None if sales is None else Decimal(sales)}


def mock_db(*, different_profile=False):
    responses = [MagicMock(), MagicMock(), MagicMock()]
    responses[1].fetchone.return_value = (SID, "USD", PT.key)
    batches = [metadata(role) for role in compare.ROUTES]
    batches[2] = replace(batches[2], source="extracted")
    responses[2].fetchall.return_value = list(map(astuple, batches))
    for role in compare.ROUTES:
        pages, rows = MagicMock(), MagicMock()
        pages.fetchall.return_value = [(1, request(role), 1, 1, 1, 1, STAMP)]
        profile = "1002" if role == "target" and different_profile else "1001"
        amount = "1.25" if role in ("keyword", "target") else "2.50"
        clicks = 1 if role in ("keyword", "target") else 2
        rows.fetchall.return_value = [(profile, "900", 1, clicks, Decimal(amount), 0, 0, Decimal("0"))]
        responses.extend((pages, rows))
    db = MagicMock()
    db.execute.side_effect = responses
    return db


class BatchSelection(unittest.TestCase):
    def test_latest_version_wins_even_when_partial(self):
        old = metadata("placement")
        new = replace(old, version="lx-product-1+lx-ads/2.0.0", state="partial", batch_id=digest("new"))
        selected, issues = compare.select_batches([new, old], None)
        self.assertEqual(selected, {"placement": new})
        self.assertEqual(issues, {k: "missing_batch" for k in ("product", "keyword", "target")})
        with self.assertRaisesRegex(InvalidEvidence, "batch_partial"):
            compare.check_batch(new, "placement", SID, "USD")
        tied = replace(new, batch_id=digest("tie"))
        self.assertEqual(compare.select_batches([new, tied], None)[1]["placement"], "ambiguous_latest_batch")

    def test_unverified_batches_and_filters_block_comparison(self):
        source = metadata("keyword")
        narrowed = scope_of(source.endpoint, {**request("keyword"), "campaign_ids": [123]})
        for change in ({"verified": False}, {"source": "legacy"}, {"currency": "EUR"},
                       {"blocking": True}, {"expected": 2}, {"state": "quarantine"}, {"sid": 999},
                       {"scope": narrowed, "scope_id": digest(canonical(narrowed))}):
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                compare.check_batch(replace(source, **change), "keyword", SID, "USD")

    def test_offsets_cursors_and_page_counts_must_match(self):
        b = replace(metadata("target"), pages=2, expected=3, received=3)
        req = request("target")
        first = (1, req, 3, 2, 2, 2, STAMP)
        compare.check_pages(b, DAY, [first, (2, {**req, "offset": 2}, 3, 1, 1, 1, STAMP)])
        req.pop("offset")
        compare.check_pages(b, DAY, [first, (2, {**req, "cursor_sha256": digest("cursor")}, 3, 1, 1, 1, STAMP)])
        for last in ((2, req, 3, 1, 1, 1), (2, {**req, "offset": 1}, 3, 1, 1, 1),
                     (2, {**req, "offset": 2}, 3, 1, 1, 2), (2, {**req, "offset": 2}, 4, 1, 1, 1),
                     (3, {**req, "offset": 2}, 3, 1, 1, 1)):
            with self.subTest(last=last), self.assertRaises(InvalidEvidence):
                compare.check_pages(b, DAY, [first, (*last, STAMP)])
        with self.assertRaises(InvalidEvidence):
            compare.check_pages(b, DAY, [first])

    def test_every_page_must_be_after_the_business_day_and_match_batch_clock(self):
        for day in (DAY, date(2026,3,8), date(2026,11,1)):
            midnight = datetime.combine(day+timedelta(days=1), datetime.min.time(), PT)
            end = midnight + timedelta(minutes=2)
            b = replace(metadata("target"), pages=2, expected=3, received=3, received_at=end)
            req = dict(request("target"),report_date=str(day))
            page = (1,req,3,2,2,2)
            last = (2,{**req,"offset":2},3,1,1,1)
            compare.check_pages(b, day, [(*page,midnight),(*last,end)])
            with self.assertRaisesRegex(InvalidEvidence,"post_close_recapture_required"):
                compare.check_pages(b,day,[(*page,midnight-timedelta(microseconds=1)),(*last,end)])
            for error in (-1,1):
                with self.assertRaisesRegex(InvalidEvidence,"page_receipt_time_mismatch"):
                    compare.check_pages(b,day,[(*page,midnight),(*last,end+timedelta(seconds=error))])

    def test_early_page_prevents_an_apparently_matching_comparison(self):
        db=mock_db()
        calls=list(db.execute.side_effect)
        calls[3].fetchall.return_value=[(1,request("placement"),1,1,1,1,datetime(2026,12,6,23,59,tzinfo=PT))]
        del calls[4]  # no projection query when the first role fails its time check
        db.execute.side_effect=calls
        result=compare.reconcile(db,"demo",DAY,persist=False)
        self.assertEqual(result["outcome"],"insufficient")
        self.assertEqual(result["issues"],{"placement":"post_close_recapture_required"})
        self.assertNotIn("totals",result)
        sql=db.execute.call_args_list[2].args[0]
        self.assertIn("verified_at>=received_at",sql)
        self.assertIn("verified_at<=statement_timestamp()",sql)
        self.assertIn("issues->'blocking' IS DISTINCT FROM '[]'",sql)
        self.assertIn("p.observed_at",db.execute.call_args_list[3].args[0])


class CampaignDifferences(unittest.TestCase):
    def test_four_click_discrepancies_do_not_change_attributed_sales(self):
        # Synthetic splits exercise the published control totals; no live campaign IDs.
        campaigns = {"a": facts("2230.00", 20, 85, 86, "8274.89"),
                     "b": facts("1.10", 2), "c": facts("1.30", 2), "d": facts("1.70", 2)}
        outcome, result = compare.compare({
            "placement": campaigns, "product": campaigns,
            "keyword": {"a": facts("2228.77", 19, 85, 86, "8274.89"), "b": facts("0.40")},
            "target": {"c": facts("0.20"), "d": facts("0.40")}})
        self.assertEqual(outcome, "different")
        self.assertEqual(result["totals"]["placement"]["cost"], Decimal("2234.10"))
        self.assertEqual(result["totals"]["search"]["cost"], Decimal("2229.77"))
        report = result["comparisons"]["placement_minus_search"]
        self.assertEqual(report["cost_difference_campaigns"], 4)
        self.assertEqual(report["reported_delta"]["cost"], Decimal("4.33"))
        self.assertEqual(report["reported_delta"]["sales"], 0)
        self.assertTrue(report["cost_gap_explained_by_common_campaigns"])
        self.assertTrue(all(x["clicks_delta"] == 1 for x in report["cost_differences"]))

    def test_missing_campaign_is_never_a_zero(self):
        a, b = {"A": facts("1")}, {"B": facts("1")}
        outcome, results = compare.compare({"placement": a, "product": a, "keyword": b, "target": b})
        self.assertEqual(outcome, "different")
        summary = results["comparisons"]["product_minus_search"]
        self.assertIsNone(summary["common_delta"]["cost"])
        self.assertFalse(summary["cost_gap_explained_by_common_campaigns"])
        gaps = results["differences"]["placement_minus_search"]
        self.assertEqual(gaps["not_returned_right"], a)
        self.assertEqual(gaps["not_returned_left"]["B"]["cost"], Decimal("2"))
        self.assertFalse(gaps["changed"])
        with self.assertRaisesRegex(InvalidEvidence, "missing_input"):
            compare.compare({"placement": a, "product": a, "keyword": b, "target": {}})

    def test_unknown_window_does_not_fall_back_to_default_sales(self):
        rows = {"placement": {"a": facts("2", 2, None, 0, None)},
                "product": {"a": facts("2", 2)}, "keyword": {"a": facts("1")},
                "target": {"a": facts("1")}}
        outcome, results = compare.compare(rows)
        self.assertEqual(outcome, "insufficient")
        self.assertIsNone(results["totals"]["placement"]["sales"])
        self.assertIsNone(results["comparisons"]["placement_minus_search"]["reported_delta"]["orders"])

    def test_per_campaign_mismatches_survive_equal_totals(self):
        first = {"a": facts("2"), "b": facts("1")}
        second = {"a": facts("1"), "b": facts("2")}
        outcome, results = compare.compare({"placement": first, "product": second,
                                            "keyword": {"a": second["a"]}, "target": {"b": second["b"]}})
        self.assertEqual(outcome, "different")
        summary = results["comparisons"]["placement_minus_search"]
        self.assertEqual(summary["reported_delta"]["cost"], 0)
        self.assertEqual(summary["cost_difference_campaigns"], 2)

    def test_same_profile_dry_run_and_explicit_windows(self):
        for days in (1, 7, 14, 30):
            db = mock_db()
            report = compare.reconcile(db, "demo", DAY, window=days, details=True, persist=False)
            self.assertEqual(report["outcome"], "matched")
            self.assertFalse(report["full_coverage"])
            self.assertEqual(report["extracted"], ["keyword"])
            self.assertEqual(report["grain"]["profile_id"], "1001")
            sql = [cmd.args[0] for cmd in db.execute.call_args_list]
            self.assertIn("READ ONLY", sql[0])
            self.assertEqual(sum(f"sales_{days}d" in text for text in sql), 4)
            self.assertFalse(any("INSERT" in line for line in sql))

    def test_profile_mismatch_is_persisted_as_insufficient(self):
        db = mock_db(different_profile=True)
        with patch.object(compare, "record", return_value={"outcome": "insufficient"}) as writer:
            compare.reconcile(db, "demo", DAY)
        args = writer.call_args.args
        self.assertEqual(args[3], "sp_campaign_reports_v1")
        self.assertEqual(args[-2], "insufficient")
        self.assertEqual(args[-1]["issues"]["profile"], "inconsistent_profiles")
        self.assertNotIn("totals", args[-1])


if __name__ == "__main__":
    unittest.main()
