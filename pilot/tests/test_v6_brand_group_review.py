"""Offline daily brand controls. All identities and amounts are synthetic."""
from datetime import date
from decimal import Decimal
import unittest

import v6_lingxing_read as wire
from v6_metrics import InvalidEvidence


DAY = date(2026, 11, 5)
PROFILE = "9007199254740993001"
CID = "9007199254740993002"
GID = "9007199254740993003"


def row(cid=CID, gid=None, **changes):
    data = dict(campaign_id=cid, impressions=100, clicks=10, spends="4.50",
                sales="18.00", orders=2, ad_units=3)
    if gid is not None:
        data["ad_group_id"] = gid
    return {**data, **changes}


def split():
    return [row(gid=GID, impressions=70, clicks=3, spends="1.10000", sales="15", orders=1, ad_units=1),
            row(gid="45", impressions=30, clicks=7, spends="3.4", sales="3.000", orders=1, ad_units=2)]


def compare(campaigns, groups):
    from v6_brand_group_review import compare_rows
    return compare_rows(campaigns, groups)


class BrandTotals(unittest.TestCase):
    def test_roll_up_by_campaign_before_comparison(self):
        # One activity can contain several groups. The composite ID also
        # permits the same group digits under a different activity.
        campaigns = [row(), row("91", spends="0", sales=0, orders=0, ad_units=0)]
        groups = [row("91", GID, spends=0, sales="0.00", orders="0", ad_units="0"), *reversed(split())]
        result = compare(campaigns, groups)
        self.assertEqual(result["matched"], 2)
        for field in ("different", "campaign_only", "group_only", "incomplete"):
            self.assertEqual(result[field], [])

    def test_equal_spend_does_not_hide_conversion_differences(self):
        result = compare([row(orders=1, sales="18.001", ad_units=4)], split())
        self.assertEqual(result["matched"], 0)
        diff, = result["different"]
        self.assertEqual(diff["campaign_id"], CID)
        self.assertCountEqual(diff["group_ids"], [GID, "45"])
        self.assertEqual({k: Decimal(str(v)) for k,v in diff["differences"].items()},
                         dict(orders=-1, sales=Decimal("0.001"), ad_units=1))
        self.assertNotIn("spends", diff["differences"])

    def test_opposite_subcent_campaign_deltas_do_not_net_to_zero(self):
        campaigns = [row("81", spends="4.5000001"), row("82", spends="4.4999999")]
        groups = [row("82", "3"), row("81", "4")]
        result = compare(campaigns, groups)
        self.assertEqual(result["matched"], 0)
        self.assertEqual(len(result["different"]), 2)
        self.assertEqual({x["campaign_id"]: Decimal(str(x["differences"]["spends"]))
                          for x in result["different"]},
                         {"81": Decimal("0.0000001"), "82": Decimal("-0.0000001")})

    def test_each_required_field_is_compared_independently_with_campaign_minus_groups(self):
        for field,original in (("impressions", 100), ("clicks", 10), ("orders", 2),
                               ("spends", Decimal("4.50")), ("sales", Decimal("18.00"))):
            with self.subTest(field=field):
                x = row(**{field: original-1}, cpc="999", acos="99", roas="333")
                result = compare([x], split())
                only, = result["different"]
                self.assertEqual(only["differences"], {field: -1})
                self.assertFalse(result["incomplete"])

    def test_invalid_identity_and_malformed_numeric_never_become_missing_or_zero(self):
        for invalid in (row("", GID), row("0", GID), row(CID, "0"), row(CID, ""),
                        row(gid=GID, orders="0.9"), row(gid=GID, spends="not-a-number")):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidEvidence):
                compare([row()], [invalid])

    def test_units_optional_no_sum_of_known_subset_or_inference_from_orders(self):
        groups = split()
        groups[1]["ad_units"] = None
        for campaign, items in ((row(ad_units=None), split()), (row(ad_units=9), groups),
                                (row(ad_units=None), groups)):
            with self.subTest(campaign=campaign):
                result = compare([campaign], items)
                self.assertEqual(result["matched"], 1)
                self.assertFalse(result["different"] or result["incomplete"])
        result = compare([row(ad_units=0)], split())
        self.assertEqual(result["different"][0]["differences"], {"ad_units": -3})

    def test_missing_required_fields_are_not_zero_or_comparable(self):
        for field in ("impressions", "clicks", "spends", "sales", "orders"):
            for side in ("campaign", "group"):
                with self.subTest(field=field, side=side):
                    campaigns = [row()]
                    groups = split()
                    (campaigns if side=="campaign" else groups)[0][field] = None
                    result = compare(campaigns, groups)
                    self.assertEqual(result["incomplete"], [CID])
                    self.assertEqual(result["matched"], 0)
                    self.assertEqual(result["different"], [])

    def test_unpaired_campaign_ids_are_not_inferred_from_similar_totals(self):
        result = compare([row(), row("51")], [row(gid=GID), row("52", "2"), row("52", "3")])
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["campaign_only"], ["51"])
        self.assertEqual(result["group_only"], ["52"])
        self.assertFalse(result["incomplete"] or result["different"])

    def test_duplicate_ids_even_with_identical_amounts_must_fail(self):
        for campaigns, groups in (([row(), row()], split()), ([row()], [row(gid=GID), row(gid=GID)]),
                                  ([row()], [row("82", "5"), row("82", "5", orders=0)])):
            with self.assertRaises(InvalidEvidence):
                compare(campaigns, groups)


class GroupScope(unittest.TestCase):
    def setUp(self):
        self.request = dict(profile_ids=[PROFILE], report_date="2026-11-05 - 2026-11-05",
                            page=1, length=200, sponsored_type=["sb", "sbv"], with_ring=0,
                            sort_field="spends", sort_type="desc")

    def test_exact_single_day_combined_brand_scope(self):
        for page in (1, 2, 100):
            expected = {**self.request, "page":page}
            wire.verify_filter(wire.GROUP, expected, PROFILE)
            self.assertEqual(wire.request(wire.GROUP, PROFILE, DAY, DAY, page=page,
                                          sponsored_type=["sb", "sbv"]),expected)
        # The two-row header control stays single-page.
        wire.verify_filter(wire.GROUP, {**self.request, "length":2}, PROFILE)
        with self.assertRaises(InvalidEvidence):
            wire.verify_filter(wire.GROUP, {**self.request,"length":2,"page":2}, PROFILE)

    def test_cross_profile_day_or_channel_and_extra_filters_rejected(self):
        changes = (
            {"profile_ids":["91"]}, {"profile_ids":[PROFILE,"91"]}, {"profile_id":PROFILE},
            {"report_date":"2026-11-05 - 2026-11-06"}, {"report_date":"2026-11-05"}, {"report_date":None},
            {"report_date":"2026-02-29 - 2026-02-29"}, {"report_date":"2026-04-31 - 2026-04-31"},
            {"sponsored_type":["sp"]}, {"sponsored_type":["sb"]}, {"sponsored_type":["sbv"]},
            {"sponsored_type":["sb","sbv","sd"]}, {"sponsored_type":["sbv","sb"]},
            {"page":0}, {"page":101}, {"page":True}, {"page":"2"}, {"length":201}, {"length":"200"},
            {"with_ring":False}, {"with_ring":1}, {"sort_type":"asc"}, {"sort_field":"impressions"},
            {"campaign_id":["71"]}, {"ads_strategy":["TimingTactics"]}, {"ads_type":[["sb"]]},
        )
        for change in changes:
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                wire.verify_filter(wire.GROUP, {**self.request,**change}, PROFILE)
        for key in ("with_ring","profile_ids","report_date","sort_type","sort_field","page","length"):
            with self.subTest(omitted=key), self.assertRaises(InvalidEvidence):
                wire.verify_filter(wire.GROUP, {k:v for k,v in self.request.items() if k!=key}, PROFILE)
        with self.assertRaises(InvalidEvidence):
            wire.verify_filter(wire.CAMPAIGN, self.request, PROFILE)
