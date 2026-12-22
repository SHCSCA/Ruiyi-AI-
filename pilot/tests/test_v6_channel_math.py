"""Synthetic product-performance amounts only, with no ad or PG dependency."""
from copy import deepcopy
from decimal import Decimal as D, Inexact, ROUND_DOWN, localcontext
from unittest import TestCase

from v6_channel_math import FIELDS, summarize
from v6_metrics import InvalidEvidence


def only_sp(cost,sales):
    return dict(dict.fromkeys(FIELDS,D(0)),spend=cost,ad_sales_amount=sales,
                ads_sp_cost=cost,ads_sp_sales=sales)


class Channels(TestCase):
    def test_declared_order_and_shared_allocations_are_used_exactly_once(self):
        self.assertEqual(FIELDS,("spend","ad_sales_amount","ads_sp_cost","ads_sp_sales",
            "ads_sd_cost","ads_sd_sales","shared_ads_sb_cost","shared_ads_sb_sales",
            "shared_ads_sbv_cost","shared_ads_sbv_sales"))
        item=dict(zip(FIELDS,map(D,(10,70,1,5,2,10,3,40,4,15)),strict=True))
        item.update(ads_sb_cost=D(999),ads_sbv_sales=D(888),campaign_spend=D(777),acos=D(99))
        saved=deepcopy(item)
        out=summarize(item)
        self.assertEqual(item,saved)
        self.assertEqual((out["cost"],out["sales"]),(D(10),D(70)))
        self.assertEqual(out["channels"],{
            "SP":dict(cost=D(1),sales=D(5),acos=D("20.00"),roas=D("5.00")),
            "SD":dict(cost=D(2),sales=D(10),acos=D("20.00"),roas=D("5.00")),
            "SB":dict(cost=D(3),sales=D(40),acos=D("7.50"),roas=D("13.33")),
            "SBV":dict(cost=D(4),sales=D(15),acos=D("26.67"),roas=D("3.75"))})
        for key in ("cost_check","sales_check"):
            self.assertEqual(out[key],dict(status="matched",difference=D(0),different_rows=0,missing_rows=0))

    def test_ratios_use_summed_measures_and_half_up_display_units(self):
        a=only_sp(D(1),D(32))
        b=only_sp(D(200),D(201))
        self.assertEqual(str(summarize([a])["channels"]["SP"]["acos"]),"3.13")
        self.assertEqual(str(summarize([b])["channels"]["SP"]["roas"]),"1.01")
        period=summarize(iter((a,b)))
        self.assertEqual(period["channels"]["SP"],dict(cost=D(201),sales=D(233),acos=D("86.27"),roas=D("1.16")))
        self.assertEqual((period["cost"],period["sales"]),(D(201),D(233)))

    def test_explicit_zero_is_known_but_cannot_be_a_denominator(self):
        for cost,sales,acos,roas in ((0,0,None,None),(0,3,D("0.00"),None),(5,0,None,D("0.00"))):
            data=summarize(only_sp(D(cost),D(sales)))
            sp=data["channels"]["SP"]
            self.assertEqual((sp["acos"],sp["roas"]),(acos,roas))
            self.assertEqual((data["cost_check"]["status"],data["sales_check"]["status"]),("matched","matched"))
            for ratio in (sp["acos"],sp["roas"]):
                if ratio is not None:
                    self.assertEqual(ratio.as_tuple().exponent,-2)

    def test_original_totals_survive_differences_and_sign_is_original_minus_parts(self):
        item=dict(only_sp(D(1),D(30)),spend=D("1.001"),ad_sales_amount=D("24.12345"))
        result=summarize([item])
        self.assertEqual(result["cost"],D("1.001"))
        self.assertEqual(result["sales"],D("24.12345"))
        self.assertEqual(result["cost_check"],dict(status="different",difference=D("0.001"),
                                                    different_rows=1,missing_rows=0))
        self.assertEqual(result["sales_check"],dict(status="different",difference=D("-5.87655"),
                                                     different_rows=1,missing_rows=0))
        self.assertEqual(result["channels"]["SP"]["roas"],D("30.00"))

    def test_offsetting_child_or_day_differences_remain_visible(self):
        a=dict(only_sp(D(10),D(100)),spend=D(9),ad_sales_amount=D(101))
        b=dict(only_sp(D(10),D(100)),spend=D(11),ad_sales_amount=D(99))
        result=summarize([a,b,only_sp(D(1),D(1))])
        for k in ("cost_check","sales_check"):
            self.assertEqual(result[k],dict(status="different",difference=D(0),different_rows=2,missing_rows=0))

    def test_one_missing_channel_value_keeps_independent_totals_and_other_measures(self):
        a=only_sp(D(2),D(8))
        b=dict(a,ads_sd_sales=None)
        result=summarize([a,b])
        self.assertEqual(result["channels"]["SD"],dict(cost=D(0),sales=None,acos=None,roas=None))
        self.assertEqual(result["channels"]["SP"]["sales"],D(16))
        self.assertEqual(result["sales"],D(16))
        self.assertEqual(result["sales_check"],dict(status="missing",difference=None,different_rows=0,missing_rows=1))
        self.assertEqual(result["cost_check"]["status"],"matched")

    def test_different_has_priority_over_missing_and_unknown_original_stays_unknown(self):
        a=only_sp(D(3),D(12))
        b=dict(a,spend=None,shared_ads_sb_sales=None)
        c=dict(a,spend=D("2.99"),ad_sales_amount=D("11.99"))
        out=summarize([a,b,c])
        self.assertIsNone(out["cost"])
        self.assertEqual(out["sales"],D("35.99"))
        self.assertEqual(out["channels"]["SP"]["cost"],D(9))
        self.assertIsNone(out["channels"]["SB"]["sales"])
        for key in ("cost_check","sales_check"):
            self.assertEqual(out[key],dict(status="different",difference=None,different_rows=1,missing_rows=1))
        empty=summarize(dict.fromkeys(FIELDS))
        self.assertIsNone(empty["cost"])
        self.assertIsNone(empty["sales"])
        self.assertEqual(empty["cost_check"]["missing_rows"],1)

    def test_precision_does_not_depend_on_ambient_context_or_round_before_comparison(self):
        nearly_one=D("0."+"9"*95)
        item=only_sp(nearly_one,D(32))
        second=dict(item,spend=D(1))
        with localcontext() as ctx:
            ctx.prec=4
            ctx.rounding=ROUND_DOWN
            ctx.traps[Inexact]=True
            self.assertEqual(summarize(item)["channels"]["SP"]["acos"],D("3.12"))
            out=summarize([item,second])
            self.assertEqual(ctx.prec,4)
        self.assertEqual(out["cost"],D("1."+"9"*95))
        self.assertEqual(out["cost_check"]["difference"],D("1e-95"))
        self.assertEqual(out["cost_check"]["different_rows"],1)

    def test_invalid_inputs_are_rejected_even_after_previous_unknown_values(self):
        good=only_sp(D(1),D(2))
        for bad in (None,False,[],iter(()),[good,None],list(FIELDS),{},42):
            with self.assertRaises(InvalidEvidence):
                summarize(bad)
        for field in FIELDS:
            missing=good.copy()
            del missing[field]
            with self.assertRaises(InvalidEvidence):
                summarize([good,missing])
            for invalid in (True,False,0,1.23,"0",D("NaN"),D("sNaN"),D("Infinity"),D("-Infinity")):
                with self.subTest(field=field,value=invalid),self.assertRaises(InvalidEvidence):
                    summarize([dict.fromkeys(FIELDS),dict(good,**{field:invalid})])
