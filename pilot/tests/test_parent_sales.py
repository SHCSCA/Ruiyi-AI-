from datetime import date
from decimal import Decimal
import unittest

from parent_sales import day_totals, latest, listing_observation, sale_observation
from reconcile_30d import ScopeError


class ParentSalesTest(unittest.TestCase):
    def test_listing_uses_capture_time_and_preserves_ambiguous_membership(self):
        def listing(stamp, parents):
            rows = [{"child_asin": "B000000001", "parent_asin": parent} for parent in parents]
            return listing_observation({"listing": {"records": rows, "status": "records_returned",
                                      "source_rows": len(rows), "collected_to": stamp}})

        older = listing("2020-10-02T12:00:00-07:00", ["B000000002"])
        newer = listing("2020-10-02T13:00:00-07:00", ["B000000003"] * 2)
        self.assertEqual(latest(newer, older), newer)
        self.assertEqual(newer[1], {"B000000001": ["B000000003"]})
        conflict = listing("2020-10-02T13:00:00-07:00", ["B000000002", "B000000003"])
        with self.assertRaises(ScopeError):
            latest(newer, conflict)

    def test_complete_daily_evidence_distinguishes_counts_money_zero_and_unknown(self):
        day = date(2020, 10, 1)
        sources = {}
        for name, amount in (("sales_amount", "12.53"), ("sales_orders", 1), ("sales_units", 3)):
            sources[name] = {"status": "records_returned", "source_rows": 1, "currency": "USD",
                             "records": [{"child_asin": "B000000001", "value": amount}],
                             "collected_from": "2020-10-02T11:00:00-07:00", "collected_to": "2020-10-02T11:01:00-07:00"}
        obs = sale_observation(sources, day)
        self.assertEqual(obs[1]["B000000001"], {"total_sales": "12.53", "total_orders": 1, "total_units": 3})
        self.assertIsNone(sale_observation({"sales_amount": sources["sales_amount"]}, day))
        zero = dict(total_sales=Decimal(0), total_orders=0, total_units=0)
        basis = {"parents": {"parent": {"child"}}, "days": {day: {"parent": zero}}}
        self.assertEqual(day_totals(basis, day), zero)
        self.assertIsNone(day_totals(basis, date(2020, 10, 2))["total_units"])
        basis["parents"]["ambiguous"] = {"child"}
        self.assertIsNone(day_totals(basis, day)["total_sales"])
