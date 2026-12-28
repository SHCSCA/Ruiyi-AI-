from decimal import Decimal, localcontext
from unittest import TestCase
from v6_product_parity import check,inspect


class ProductParity(TestCase):
    def test_all_rows_share_same_definitions_and_rounding(self):
        row=dict(spend="1",ad_sales_amount="32",amount="160",acos="0.0313",tacos="0.0063",roas="32")
        with localcontext() as ctx:
            ctx.prec=4
            summary=inspect([dict(row,asin=str(x)) for x in range(28)])
        self.assertEqual((summary["equal"],summary["fields"],summary["status"]),(84,84,"matched"))
        self.assertEqual(check(dict(row,acos="3.13"),"acos"),"different")
        self.assertEqual(check(dict(row,roas="0.03125"),"roas"),"different")

    def test_only_explicit_sentinels_count_without_a_denominator(self):
        empty=dict(spend="0",amount="0",ad_sales_amount="0",acos="0",tacos="0",roas="0")
        expense=dict(empty,spend="8",acos="1",tacos="1")
        no_cost=dict(empty,ad_sales_amount="30",amount="45")
        out=inspect([empty,expense,no_cost])
        self.assertEqual((out["status"],out["zero_convention"],out["equal"]),("matched",6,3))
        self.assertEqual(check(dict(expense,acos="99999999"),"acos"),"different")
        self.assertEqual(check(dict(expense,tacos=None),"tacos"),"missing")
        self.assertEqual(check(dict(no_cost,spend="-1"),"roas"),"unclassified")
        self.assertEqual(inspect([])["status"],"unverified")

    def test_no_replacement_or_silent_acceptance(self):
        row=dict(spend="3",amount="12",ad_sales_amount="1",acos="4",tacos="0.25",roas=None)
        out=inspect([row])
        self.assertEqual((out["status"],out["different"],out["unknown"]),("different",1,1))
        self.assertEqual((row["acos"],row["roas"]),("4",None))
