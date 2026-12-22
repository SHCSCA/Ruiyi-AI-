"""Synthetic fixtures for percentage-point versus relative performance changes."""
from datetime import date
from decimal import Decimal
import unittest
from unittest.mock import Mock

import v6_overview_routes as routes
import v6_read


def cards(current, prior, *, first=date(2026, 12, 1), days=1, intraday=False, direct=False):
    def report(start, amounts):
        last = start + (days-1)*routes.DAY
        if amounts is None:
            return None
        sales, spend, ad_sales = map(Decimal, amounts[:3])
        row = dict.fromkeys(v6_read.FIELDS, 0)
        row.update(amount=sales, spend=spend, ad_sales_amount=ad_sales, ads_sp_cost=spend,
                   n=days, days=days)
        if direct:
            row.update(zip(("acos", "tacos", "roas"), map(Decimal, amounts[3:])))
        total = v6_read._metrics(row, start, last, direct)
        # A single period bucket suffices here. The cards use the whole period.
        return dict(total=total, series=[dict(total, start=str(start), end=str(last))],
                    meta=dict(days=days, is_intraday=intraday))

    window = Mock(first=first, ctx={"first": date(2026, 1, 1)})
    window.q = routes.Selection(None, None, "ALL", None, None, "orders", True)
    window.previous.return_value = report(first-days*routes.DAY, prior)
    window.period_receipts.return_value = ([], [{}]*days if prior else [])
    window.context.return_value = {}
    data = routes._json(routes._summary(window, report=report(first, current)))
    window.previous.assert_called_once_with(first-days*routes.DAY, first-routes.DAY)
    return {card["metric"]: card for card in data["cards"]}


class OverviewRatioChanges(unittest.TestCase):
    def test_periods_and_revised_release(self):
        prior_dec = ("196487.87", "32362.39", "123172.31")
        cases = (
            (date(2026, 11, 1), 30, ("436786.10", "71314.66", "246535.87"),
             ("387387.84", "48442.69", "166811.31"), ("-0.11", "3.83", "0.58")),
            (date(2026, 12, 1), 12, ("155009.74", "26880.57", "88260.09"),
             prior_dec, ("4.19", "0.87", "-13.91")),
            (date(2026, 12, 1), 12, ("155009.74", "27083.89", "87106.47"),
             prior_dec, ("4.82", "1.00", "-15.49")),
        )
        for first, days, current, prior, expected in cases:
            with self.subTest(current=current):
                result = cards(current, prior, first=first, days=days)
                names = ("acos", "tacos", "roas")
                self.assertEqual(tuple(result[k]["display_change"] for k in names), expected)
                self.assertEqual(tuple(result[k]["display_change_unit"] for k in names), ("pp", "pp", "%"))
                for k in ("sales", "spend", "ad_sales", "units", "orders"):
                    self.assertEqual(result[k]["display_change"], result[k]["change_pct"])
                    self.assertEqual(result[k]["display_change_unit"], "%")
        self.assertEqual(result["acos"]["change_pct"], "18.34")
        self.assertEqual(result["tacos"]["change_pct"], "6.08")
        self.assertEqual(result["roas"]["change_pct"], "-15.50")

    def test_direct_rates_use_displayed_operands_and_preserve_raw_delta(self):
        result = cards((200, 25, 100, "0.25005", "0.125", "4"),
                       (200, 25, 100, "0.25004", "0.125", "4"), direct=True)
        acos = result["acos"]
        self.assertEqual((acos["value"], acos["previous"]), ("25.01", "25.00"))
        self.assertEqual((acos["display_change"], acos["change_points"]), ("0.01", "0.00"))

    def test_missing_baselines_intraday_and_sentinel_rates_are_not_comparable(self):
        valid = (200, 25, 100)
        sentinel = (0, 20, 0, 1, 1, 0)
        prior = (*valid, "0.25", "0.125", 4)
        for result in (cards(valid, None), cards(valid, valid, days=2, intraday=True),
                       cards(prior, sentinel, direct=True)):
            for name in ("acos", "tacos", "roas"):
                self.assertIsNone(result[name]["display_change"])

    def test_zero_numerator_vs_zero_or_rounded_to_zero_baseline(self):
        zero_cost = cards((200, 25, 100), (200, 0, 100))
        self.assertEqual(zero_cost["acos"]["display_change"], "25.00")
        self.assertEqual(zero_cost["tacos"]["display_change"], "12.50")
        self.assertIsNone(zero_cost["roas"]["display_change"])
        zero_sales = cards((200, 25, 0), (200, 25, 100))
        self.assertIsNone(zero_sales["acos"]["display_change"])
        self.assertEqual(zero_sales["roas"]["display_change"], "-100.00")
        rounded = cards((200, 25, 100), (200, 25, "0.01"))["roas"]
        self.assertEqual(rounded["previous"], "0.00")
        self.assertIsNone(rounded["display_change"])
        self.assertIsNotNone(rounded["change_pct"])
