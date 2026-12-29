"""Pure recheck rules. No database, clock or provider access."""
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal
import unittest

import v6_focus as focus
from v6_focus_recheck_rules import CHECKPOINTS, compare, due, revision
from v6_focus_schema import COLUMNS
from v6_metrics import ADDITIVE, InvalidEvidence


class Milestones(unittest.TestCase):
    def test_fourteen_closed_days_plus_two_long_reviews_are_idempotent(self):
        today = date(2026, 12, 21)
        first = date(2025, 12, 22)
        expected = {today-timedelta(days=n): n for n in [*range(1, 15), 30, 60]}
        self.assertEqual(CHECKPOINTS, (*range(1, 15), 30, 60))
        # A checkpoint retained from the old schedule must never add D+15.
        self.assertEqual(due(today, first, {(date(2026, 12, 6), 15)}), expected)
        self.assertEqual(due(today, first, set()), expected)
        self.assertEqual(due(today, first, set(expected.items())), {})
        done = {(date(2026, 12, 13), 3), (date(2026, 11, 21), 30)}
        self.assertEqual(due(today, first, done), {d: n for d, n in expected.items() if n != 30})
        self.assertEqual(set(due(today + timedelta(days=1), first, done)),
                         {d + timedelta(days=1) for d in expected})

    def test_day_boundaries_include_first_and_never_catch_up(self):
        for day in (date(2026, 3, 8), date(2026, 11, 1), date(2028, 2, 29), date(2025, 12, 31)):
            for age in range(62):
                with self.subTest(day=day, age=age):
                    plan = due(day + timedelta(days=age), day, frozenset())
                    self.assertEqual(plan.get(day), age if age in CHECKPOINTS else None)
                    self.assertTrue(all(d >= day for d in plan))
        self.assertEqual(due(date.min, date.min, set()), {})

    def test_invalid_calendars_and_completion_keys(self):
        today = date(2026, 12, 21)
        for end, start, done in ((datetime(2026, 12, 21), today, set()),
                                 (today, datetime(2026, 12, 1), set()),
                                 (today, today + timedelta(days=1), set()),
                                 (today, today, None), (today, today, {today}),
                                 (today, today, {(today, 3.0)}), (today, today, {(str(today), 8)})):
            with self.subTest(done=done), self.assertRaises(InvalidEvidence):
                due(end, start, done)


def projection():
    return [dict(dict.fromkeys(COLUMNS, 0), parent_asin=parent, child_asin=child,
                 seller_skus=["SKU B", "SKU A"], raw_payload={"item_name": "fixture"})
            for parent in sorted(focus.PARENTS) for child in sorted(focus.members(parent))]


class ProjectionDiff(unittest.TestCase):
    def test_revision_gate_ignores_nonmonetary_noise_but_detects_offsetting_changes(self):
        before, after = projection(), projection()
        before[0].update(ads_sd_sales=None)
        after[1].update(clicks=2, ad_cpc=Decimal("0.50"), volume=2, seller_skus=["new"])
        self.assertTrue(compare(before, after))
        self.assertEqual(revision(before, after), {})
        before[2]["spend"] = before[3]["spend"] = 1
        after[2]["spend"] = 2
        self.assertEqual(revision(before, after), compare(before, after))
        self.assertIn("spend", revision(before, after)[before[3]["child_asin"]])

    def test_compare_only_business_values_by_child_without_mutating(self):
        before = projection()
        after = deepcopy(before)[::-1]
        for index, row in enumerate(after, 1):
            row.update(row_no=index, raw_payload={"small_image_url": "different"}, batch_id="other")
            row["seller_skus"].reverse()
            for field in COLUMNS:
                row[field] = Decimal("0.000")
        original = deepcopy((before, after))
        self.assertEqual(compare(before, after), {})
        self.assertEqual((before, after), original)

    def test_all_columns_and_sku_membership_are_observable(self):
        before, after = projection(), projection()
        for field in COLUMNS:
            after[0][field] = 1
        after[0]["seller_skus"] = []
        after[3]["spend"] = Decimal("0.00000000000000000000000001")
        after[7].update(ads_sp_sales=Decimal("91.18"), ad_sales_amount=Decimal("91.18"),
                        ad_order_quantity=1)
        self.assertEqual(compare(before, after[::-1]), {
            before[0]["child_asin"]: sorted([*COLUMNS, "seller_skus"]),
            before[3]["child_asin"]: ["spend"],
            before[7]["child_asin"]: ["ad_order_quantity", "ad_sales_amount", "ads_sp_sales"],
        })

    def test_optional_nulls_are_distinct_from_zero(self):
        before, after = projection(), projection()
        before[0].update(ad_ctr=None, sessions_total=None, clicks=None, shared_ads_sb_sales=None)
        after[0].update(sessions_total=None, ad_cpc=None)
        self.assertEqual(compare(before, after), {
            before[0]["child_asin"]: ["ad_cpc", "ad_ctr", "clicks", "shared_ads_sb_sales"]})
        del after[0]["sessions_total"]
        with self.assertRaises(InvalidEvidence):
            compare(before, after)

    def test_lost_core_values_even_previously_zero_withhold_the_whole_day(self):
        before = projection()
        for field in (*ADDITIVE, "clicks", "impressions", "ad_order_quantity",
                      "natural_orders", "direct_ad_sales", "ads_sp_sales", "shared_ads_sbv_sales"):
            after = projection()
            after[0]["spend"] = 7
            after[-1][field] = None
            with self.subTest(field=field), self.assertRaises(InvalidEvidence):
                compare(before, after)

    def test_missing_duplicate_unknown_or_reassigned_children_are_rejected(self):
        good = projection()
        for bad in (good[:-1], good + [good[0]], good[:-1] + [good[0]], good[:-1] + [None],
                    good[:-1] + [dict(good[-1], child_asin="B000000000")],
                    good[:-1] + [dict(good[-1], parent_asin=good[0]["parent_asin"])],
                    good[:-1] + [dict(good[-1], parent_asin=None)]):
            for pair in ((bad, good), (good, bad)):
                with self.assertRaises(InvalidEvidence):
                    compare(*pair)

    def test_invalid_measures_and_skus_cannot_compare_equal_by_coercion(self):
        good = projection()
        for change in (dict(spend=False), dict(amount=0.0), dict(acos="0"),
                       dict(ad_ctr=Decimal("NaN")), dict(spend=Decimal("Infinity")),
                       dict(natural_orders=Decimal("1.5")), dict(page_views_total=2**63),
                       dict(ad_order_quantity=Decimal("0.0001")), dict(seller_skus="SKU"),
                       dict(seller_skus=["A", "A"]), dict(seller_skus=[" "]),
                       dict(seller_skus=["A\x00B"]), dict(seller_skus=[None])):
            bad = projection()
            bad[0].update(change)
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                compare(good, bad)
