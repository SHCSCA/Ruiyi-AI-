"""Synthetic raw MCP detail: no account IDs, service, filesystem or PG."""
from copy import deepcopy
from decimal import Decimal as D, Inexact, localcontext
from unittest import TestCase

from v6_attribution_math import split
from v6_metrics import InvalidEvidence


PARTS=("direct_sales","indirect_sales","direct_orders","indirect_orders")
MISSING=dict(status="missing",**dict.fromkeys(PARTS))


def promotion(**changes):
    row=dict(impressions="501",clicks="8",spends="12.0001",sales="100.50",orders="3",ad_units="7",
             direct_sales="43.01",indirect_sales="57.49",direct_orders="1",indirect_orders="2")
    return {**row,**changes}


def totals(**changes):
    values=dict(impressions=501,clicks=8,cost=D("12.0001"),sales=D("100.50"),orders=3,units=7)
    return {**values,**changes}


class AttributionMath(TestCase):
    def invalid(self,rows,values,*,product=True):
        with self.assertRaisesRegex(InvalidEvidence,"^invalid_group_attribution$"):
            split(rows,values,product=product)

    def test_promotion_strings_preserve_real_split_ignore_percentages_and_share_no_labels(self):
        inputs=[promotion(asin="irrelevant",direct_sales_percent="99",indirect_orders_of_orders_percent=800,
                          direct_units=7,indirect_units=0,query="private",same_sales="70",same_orders=3)]
        before=deepcopy(inputs)
        result=split(inputs,totals(),product=True)
        self.assertEqual(result,dict(status="ready",direct_sales=D("43.01"),indirect_sales=D("57.49"),
                                     direct_orders=1,indirect_orders=2))
        self.assertIs(type(result["direct_orders"]),int)
        self.assertIs(type(result["direct_sales"]),D)
        self.assertEqual(inputs,before)

    def test_original_term_rows_keep_distinct_targets_and_do_not_inherit_promotion_totals(self):
        rows=[dict(query="same word",keyword_id=str(i),impressions=n,clicks=1,spends="1.2345",
                   sales="0.00",orders=0,ad_units=0,direct_sales="0.00",indirect_sales="0.00",
                   direct_orders=0,indirect_orders=0) for i,n in enumerate((10,15,60))]
        values=totals(impressions=85,clicks=3,cost=D("3.7035"),sales=D("0"),orders=0,units=0)
        result=split(rows,values,product=False)
        self.assertEqual(result,dict(status="ready",direct_sales=D(0),indirect_sales=D(0),
                                     direct_orders=0,indirect_orders=0))
        self.invalid(rows,totals(),product=False)

    def test_multiple_details_aggregate_exactly_even_under_tiny_caller_precision(self):
        extra=promotion(sales="0.000000000000000003",direct_sales="0.000000000000000001",
                        indirect_sales=D("0.000000000000000002"),orders=4,direct_orders=3,indirect_orders="1.0")
        values=totals(impressions=1002,clicks=16,orders=7,units=14,cost=D("24.0002"),
                      sales=D("100.500000000000000003"))
        with localcontext() as ctx:
            ctx.prec=3
            ctx.traps[Inexact]=True
            out=split([promotion(),extra],values,product=False)
            self.assertEqual(ctx.prec,3)
        self.assertEqual(out["direct_sales"],D("43.010000000000000001"))
        self.assertEqual(out["indirect_sales"],D("57.490000000000000002"))
        self.assertEqual((out["direct_orders"],out["indirect_orders"]),(4,3))
        self.invalid([promotion(),extra],dict(values,sales=D("100.50")),product=False)

    def test_missing_amount_or_count_never_implies_a_zero_or_a_residual(self):
        for key in (*PARTS,"orders","sales"):
            for placeholder in (None,"","-","--","—"):
                with self.subTest(key=key,placeholder=placeholder):
                    self.assertEqual(split([promotion(**{key:placeholder})],totals(),product=True),MISSING)
            row=promotion()
            del row[key]
            self.assertEqual(split([row],totals(),product=False),MISSING)
        for key in ("sales","orders"):
            self.assertEqual(split([promotion()],totals(**{key:None}),product=False),MISSING)
        self.assertEqual(split([],None,product=True),MISSING)
        self.assertEqual(split([promotion()],None,product=True),MISSING)
        # Old OpenAPI columns and derived ratios cannot replace the direct MCP fields.
        row=promotion(same_orders=1,same_sales="43.01",direct_sales_percent=100)
        for key in PARTS:
            del row[key]
        self.assertEqual(split([row],totals(),product=True),MISSING)

    def test_zero_traffic_or_unreported_impressions_do_not_manufacture_conversions(self):
        for exposure in (None,0):
            waiting=dict(impressions=exposure,clicks=0,spends="0.00",sales=None,orders=None,
                         ad_units=None,acos=0,cpc=0,roas=0,direct_sales="0",indirect_sales="0",
                         direct_orders=0,indirect_orders=0)
            observed=totals(impressions=None if exposure is None else 501,sales=None,orders=None,units=None)
            self.assertEqual(split([promotion(),waiting],observed,product=True),MISSING)
            self.invalid([promotion(),waiting],dict(observed,clicks=7))
        for product in (True,False):
            known=split([promotion()],totals(),product=product)
            self.assertEqual(split([promotion(impressions=None)],totals(impressions=None),product=product),known)
            self.invalid([promotion()],totals(impressions=500),product=product)

    def test_each_measure_checks_its_own_control_and_units_are_not_orders(self):
        for field in totals():
            values=totals()
            values[field]+=1
            for product in (True,False):
                self.invalid([promotion()],values,product=product)
        self.invalid([promotion()],totals(orders=7,units=3))
        self.invalid([promotion(direct_sales=None)],totals(cost=D("12.0000")))
        self.invalid([promotion(direct_orders=None,indirect_orders=4)],totals())
        self.invalid([promotion(indirect_sales="-",direct_sales="100.5001")],totals())

    def test_offsetting_per_row_disagreements_cannot_pass_by_netting(self):
        values=totals(cost=D("24.0002"),sales=D("201"),orders=6,units=14,impressions=1002,clicks=16)
        self.invalid([promotion(direct_sales="43.00"),promotion(direct_sales="43.02")],values)
        self.invalid([promotion(direct_orders=0),promotion(direct_orders=2)],values,product=False)
        self.invalid([promotion(indirect_sales=None),promotion(indirect_sales="57.50")],values)
        self.invalid([promotion(direct_orders=None),promotion(orders="bad")],values)

    def test_invalid_numbers_and_shapes_always_use_the_fixed_safe_error(self):
        for key in promotion():
            for invalid in (True,False,12.0,"not-a-number","1,000","1e3","-1",D("NaN"),D("Infinity")):
                self.invalid([promotion(**{key:invalid})],totals())
        for key in ("clicks","impressions","orders","ad_units","direct_orders","indirect_orders"):
            self.invalid([promotion(**{key:"1.25"})],totals())
            self.invalid([promotion(**{key:2**53})],totals())
        for field in totals():
            self.invalid([promotion()],totals(**{field:False}),product=False)
        for bad in (None,[None],[()],promotion()):
            self.invalid(bad,totals())
        self.invalid([promotion()],[],product=True)
        self.invalid([promotion()],totals(),product=1)
