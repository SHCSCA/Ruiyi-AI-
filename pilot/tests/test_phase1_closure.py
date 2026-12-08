import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import annual_workbench
from verify_lingxing_parity import amounts, Comparisons


class ClosureTests(unittest.TestCase):
    def test_distinct_sales_and_ad_scopes(self):
        def row(child, sales, orders, units, spend, attributed, clicks, ad_orders):
            return dict(child_asin=child,total_sales=sales,total_orders=orders,total_units=units,spend=spend,
                        ad_sales=attributed,ad_clicks=clicks,ad_orders=ad_orders,ad_units=ad_orders)
        actual = amounts([row("a","105.19",10,12,"4.95","14.00",8,2),row("b","99.80",6,7,"9","12",4,1)],{"a"})
        self.assertEqual(actual["sales"],Decimal("204.99"))
        self.assertEqual(actual["units"],19)
        self.assertEqual(actual["acos"],Decimal("35.36"))
        self.assertEqual(actual["tacos"],Decimal("4.71"))
        self.assertEqual(actual["natural_order_share"],80)
        self.assertEqual(actual["cpc"],Decimal(".62"))

    def test_missing_evidence_cannot_match_zero(self):
        result=Comparisons()
        result.check("金额","缺少",None,Decimal(0))
        self.assertEqual(result.failed["金额"],1)
        result.check("金额","分","0.0100",Decimal(".01"))
        self.assertEqual(result.failed["金额"],1)

    def test_both_shells_load_shared_date_presets(self):
        from v5_workspace import workbench
        import product_workbench_routes as products
        with patch.object(products,"scoped_matrix",return_value=("scope_empty",None)), patch.object(annual_workbench,"source",return_value=None):
            for html in (workbench().body,products.directory().body):
                self.assertIn(b'/v5-shell.js',html)
        shell=(Path(__file__).parents[1]/"static"/"v5-shell.js").read_text(encoding="utf-8")
        for key in ('yesterday','this_month','last_month','annual','custom'):
            self.assertIn(key,shell)
