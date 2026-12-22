"""Offline fixtures for one already-filtered query. No DSN, HTTP or provider calls."""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN, localcontext
from types import SimpleNamespace
import unittest

from v6_metrics import InvalidEvidence
from v6_term_history import term_history


DAY = date(2026, 11, 1)  # 25-hour Pacific business day


def sample(i, *, cost="2.00", sales="8", clicks=4, orders=2, units=3, impressions=27, status="ready"):
    selected = dict(sales=sales, orders=orders, units=units)
    m = dict(impressions=impressions, clicks=clicks, cost=cost, windows={"7": selected},
             **selected, cpc="0.50", acos="0.25", roas="4", display=dict(acos="25.00", roas="4.00"))
    return dict(day=str(DAY+timedelta(days=i)), status=status, source_rows=2, target_count=1,
                metrics=m if status == "ready" else None,
                observed_metrics=m if status == "partial" else None)


def absent(i, status):
    return dict(day=str(DAY+timedelta(days=i)), status=status, metrics=None, observed_metrics=None)


def history(*items, ad_type="SP", window=7, **filters):
    return term_history(items, ad_type=ad_type, window=window, filters=filters)


class TermHistoryTest(unittest.TestCase):
    def test_adjacent_absolute_differences_not_percent_growth(self):
        current = sample(1, cost="3.60", sales="9.00", clicks=6, orders=1, units=4, impressions=21)
        result = history(sample(0), current)
        self.assertEqual((result["status"], result["window_days"], result["attribution"]),
                         ("ready", 7, "explicit_window"))
        self.assertEqual((result["first_observed"], result["observed_days"], result["comparable_days"]),
                         (str(DAY), 2, 1))
        first, second = result["items"]
        self.assertEqual((first["first_observed"], first["reason"], first["previous_day"]),
                         (True, "first_day", None))
        self.assertFalse(first["comparable"])
        self.assertTrue(all(v is None for v in first["deltas"].values()))
        self.assertEqual((second["comparable"], second["previous_day"], second["reason"]),
                         (True, str(DAY), None))
        self.assertEqual(second["deltas"], dict(
            impressions=-6, clicks=2, orders=-1, units=1, cost=Decimal("1.60"), sales=Decimal("1.00"),
            cpc=Decimal("0.10"), acos_pp=Decimal("15"), roas=Decimal("-1.5")))
        self.assertFalse(second["unavailable"])

    def test_partial_first_observation_does_not_establish_newness_or_a_baseline(self):
        rows = [absent(0, "unavailable"), absent(1, "partial"), sample(2, status="partial"),
                sample(3), sample(4)]
        result = history(*rows)
        self.assertEqual(result["status"], "partial")
        self.assertEqual((result["first_observed"], result["first_observed_status"]),
                         (rows[2]["day"], "partial"))
        self.assertEqual((result["observed_days"], result["comparable_days"]), (3, 1))
        self.assertEqual([r["observed"] for r in result["items"]], [False, False, True, True, True])
        self.assertEqual([r["first_observed"] for r in result["items"]], [False, False, True, False, False])
        self.assertEqual([r["reason"] for r in result["items"]], [
            "current_unavailable", "current_partial", "current_partial", "previous_partial", None])
        self.assertTrue(all("new" not in r and "is_new" not in r for r in result["items"]))

    def test_no_record_empty_missing_and_partial_never_become_zero_or_bridge_days(self):
        for status in ("no_record", "empty", "partial", "unavailable"):
            with self.subTest(status=status):
                rows = [sample(0), absent(1, status), sample(2), sample(3)]
                result = history(*rows)
                self.assertEqual(result["comparable_days"], 1)
                _, missing, resumed, final = result["items"]
                self.assertEqual(missing["reason"], "current_"+status)
                self.assertFalse(missing["observed"])
                self.assertEqual(resumed["reason"], "previous_"+status)
                self.assertFalse(resumed["first_observed"])
                for item in (missing, resumed):
                    self.assertTrue(all(v is None for v in item["deltas"].values()))
                self.assertTrue(all(v == 0 for v in final["deltas"].values()))
        for status, expected in (("no_record", "empty"), ("empty", "empty"), ("unavailable", "unavailable")):
            result = history(absent(0, status))
            self.assertIsNone(result["first_observed"])
            self.assertIsNone(result["first_observed_status"])
            self.assertEqual(result["status"], expected)
        self.assertEqual(history()["status"], "unavailable")

    def test_gap_across_missing_calendar_row_keeps_only_the_next_adjacent_pair(self):
        result = history(sample(0), sample(2), sample(3))
        self.assertEqual((result["status"], result["comparable_days"]), ("partial", 1))
        gap = result["items"][1]
        self.assertEqual((gap["reason"], gap["previous_day"], gap["deltas"]["cost"]),
                         ("date_gap", None, None))
        self.assertTrue(result["items"][2]["comparable"])

    def test_real_zeros_and_nonpositive_denominators_are_distinct(self):
        current = sample(1, cost=0, sales=0, clicks=0, impressions=0, orders=0, units=0)
        result = history(sample(0), current, sample(2))
        _, down, up = result["items"]
        self.assertEqual((down["deltas"]["sales"], down["deltas"]["cost"], down["deltas"]["orders"]),
                         (Decimal(-8), Decimal(-2), -2))
        for item, side in ((down, "current"), (up, "previous")):
            self.assertTrue(item["observed"] and item["comparable"])
            for key, dep in (("acos_pp", "sales"), ("roas", "cost"), ("cpc", "clicks")):
                self.assertIsNone(item["deltas"][key])
                self.assertEqual(item["unavailable"][key], side+"_zero_"+dep)
        negative = sample(1, cost="-1", sales="-1", clicks=-1)
        _, down, up = history(sample(0), negative, sample(2))["items"]
        for item, side in ((down, "current"), (up, "previous")):
            for key, dep in (("acos_pp", "sales"), ("roas", "cost"), ("cpc", "clicks")):
                self.assertIsNone(item["deltas"][key])
                self.assertEqual(item["unavailable"][key], side+"_negative_"+dep)

    def test_zero_numerator_is_a_real_ratio_and_zero_denominator_is_not_a_sentinel(self):
        cost_zero = history(sample(0), sample(1, cost="0"))["items"][1]["deltas"]
        self.assertEqual((cost_zero["acos_pp"], cost_zero["cpc"], cost_zero["roas"]),
                         (Decimal("-25"), Decimal("-0.50"), None))
        sales_zero = history(sample(0), sample(1, sales="0"))["items"][1]["deltas"]
        self.assertEqual((sales_zero["acos_pp"], sales_zero["roas"]), (None, Decimal(-4)))

    def test_missing_metric_does_not_suppress_known_neighboring_fields(self):
        after = sample(1, cost="3", sales=None, orders=None)
        item = history(sample(0), after)["items"][1]
        self.assertTrue(item["comparable"])
        self.assertEqual(item["unavailable"], dict(
            sales="current_missing_sales", orders="current_missing_orders",
            acos_pp="current_missing_sales", roas="current_missing_sales"))
        self.assertEqual((item["deltas"]["cost"], item["deltas"]["cpc"]), (1, Decimal(".25")))
        missing = sample(1, cost=None, sales=None, orders=None, clicks=None, impressions=None, units=None)
        item = history(sample(0), missing)["items"][1]
        self.assertFalse(item["comparable"])
        self.assertEqual(item["reason"], "no_comparable_metrics")

    def test_selected_window_only_no_fallback_to_default_or_rounded_ratios(self):
        a, b = sample(0), sample(1)
        for row, sales in ((a, "5"), (b, "10")):
            row["metrics"]["windows"]["14"] = dict(sales=sales, orders=1, units=1)
            row["metrics"]["provider_metrics"] = dict(sales="500", window_days=None)
        for window, expected in ((1, None), (7, Decimal(0)), (14, Decimal(-20)), (30, None)):
            with self.subTest(window=window):
                item = history(a, b, window=window)["items"][1]
                self.assertEqual(item["deltas"]["acos_pp"], expected)
                self.assertEqual(item["deltas"]["cost"], Decimal(0))

    def test_subtraction_before_rounding_preserves_tiny_changes_and_decimal_context(self):
        prefix = "1."+"0"*72
        a = sample(0, cost=Decimal(prefix+"1"), sales="3", clicks=3)
        b = sample(1, cost=Decimal(prefix+"2"), sales="3", clicks=3)
        with localcontext() as ctx:
            ctx.prec = 4
            ctx.rounding = ROUND_DOWN
            row = history(a, b)["items"][1]
            self.assertEqual((ctx.prec, ctx.rounding), (4, ROUND_DOWN))
        with localcontext() as ctx:
            ctx.prec = 60
            self.assertEqual(row["deltas"]["cost"], Decimal("1e-73"))
            self.assertEqual(row["deltas"]["cpc"], Decimal("1e-73")/3)
            self.assertEqual(row["deltas"]["acos_pp"], Decimal("1e-71")/3)
            self.assertLess(row["deltas"]["roas"], Decimal(0))

    def test_sb_default_days_never_equal_selected_sp_window_and_sd_has_no_query(self):
        a, b = sample(0), sample(1, cost="4")
        for row in (a, b):
            row["metrics"]["provider_metrics"] = dict(sales="90", window_days=None)
        sb = history(a, b, ad_type="SB")
        self.assertIsNone(sb["window_days"])
        self.assertEqual(sb["attribution"], "provider_default_unverified_days")
        second = sb["items"][1]
        self.assertEqual(second["deltas"]["cpc"], Decimal("0.50"))
        for key in ("sales", "orders", "units", "acos_pp", "roas"):
            self.assertIsNone(second["deltas"][key])
            self.assertEqual(second["unavailable"][key], sb["attribution"])
        sd = history(a, b, ad_type="SD")
        self.assertEqual((sd["status"], sd["items"], sd["first_observed"]), ("unsupported", [], None))

    def test_filtered_scope_is_exact_and_detail_pagination_cannot_affect_the_series(self):
        filters = dict(target_type="keyword", target_id="11", query=" A%_ ")
        rows = [dict(sample(i), **filters) for i in (0, 1)]
        before = deepcopy(rows)
        first = history(*rows, **filters, detail_date=str(DAY), size=1)
        self.assertEqual(first, history(*rows, **filters, detail_date=None, size=50))
        self.assertEqual(before, rows)
        for field, value in (("target_id","12"), ("target_type","target"), ("window",14),
                             ("ad_type","SB"), ("query","A%_"), ("query"," a%_ ")):
            with self.subTest(field=field), self.assertRaisesRegex(InvalidEvidence, "mixed_term_history_scope"):
                history(rows[0], {**rows[1], field: value}, **filters)

    def test_invalid_numbers_and_ambiguous_input_fail_closed(self):
        for rows in ([sample(0), sample(0)], [sample(1), sample(0)], [sample(0, cost=1.1)],
                     [sample(0, cost=True)], [sample(0, sales="NaN")], [sample(0, orders="2.2")],
                     [dict(sample(0), day="2026-02-30")], [dict(sample(0), status="no_record")],
                     [dict(sample(0), source_rows=0)], [dict(sample(0), metrics=None)]):
            with self.assertRaises(InvalidEvidence):
                history(*rows)
        for options in (dict(ad_type="other"), dict(window=2), dict(window=True),
                        dict(target_type="campaign"), dict(target_id=" "), dict(query="\x00")):
            with self.assertRaises(InvalidEvidence):
                history(sample(0), **options)

    def test_actual_daily_contract_and_decimal_wire_representation(self):
        import v6_ad_routes as ad
        from v6_data_routes import public
        days = (DAY, DAY+timedelta(days=1))
        q = ad.Scope(*days, "fixture", window=7)
        refs = [SimpleNamespace(endpoint=ad.QUERY, day=d, state="captured") for d in days]
        records = [dict(dict.fromkeys(ad.COLUMNS, 1), report_date=d, source_rows=2, target_count=2,
                        sales_7d=Decimal(10), cost=Decimal(i+1)) for i, d in enumerate(days)]
        items = ad._daily_items(q, refs, ad.QUERY, records)
        delta = public(history(*items))["items"][1]["deltas"]
        self.assertEqual((delta["cost"], delta["acos_pp"], delta["roas"], delta["clicks"]),
                         ("1", "10", "-5", 0))
