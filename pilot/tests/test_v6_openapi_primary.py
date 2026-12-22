"""Check origin boundaries for the default-attribution product and term readers."""
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import patch,MagicMock

from test_v6_mcp_product_routes import CHILD, PARENT, FIRST, LAST, seal
from v6_metrics import InvalidEvidence,bounds
import v6_mcp_product_routes as report
from v6_mcp_terms import _metrics
from v6_group_compare import _originals
from v6_group_attribution import _part
from v6_product_terms import _predicate
from v6_store import digest

SCOPE=("GOTONOVO-US",1,"12345")


class Primary(TestCase):
    def test_no_mcp_query_for_authoritative_day_and_derived_ratios(self):
        entry=dict(seal(FIRST,1),openapi=True)
        day={FIRST:entry}
        raw=_metrics(1,[7,2,D("4.10"),1,D("10.00"),1,None,None,None])
        with patch("v6_group_sources.enabled",return_value=True),patch(
            "v6_native_product.build",return_value=(day,[(FIRST,"1","2",None,None,raw)],{})),patch.object(
                report,"_selected",return_value={}) as secondary:
            selected,facts,_=report._product_reports(MagicMock(),{},SCOPE,[FIRST,LAST],{(FIRST,CHILD):PARENT})
            self.assertEqual(secondary.call_args.args[-2:],(LAST,LAST))
            self.assertEqual(selected,day)
            row=facts[0][-1]
            self.assertEqual((row["acos"],row["cpc"],row["roas"].quantize(D("0.0001")),row["basis"]),
                             (D(41),D("2.05"),D("2.4390"),"ratio_of_sums"))
            self.assertEqual(raw["basis"],"source")
            self.assertIsNone(raw["acos"])
            secondary.return_value=day
            with self.assertRaises(InvalidEvidence):
                report._product_reports(MagicMock(),{},SCOPE,[FIRST,LAST],{(FIRST,CHILD):PARENT})

    def test_default_term_cost_and_no_fabricated_direct_or_indirect_sales(self):
        bid=digest("one"),digest("two")
        picked=(*bid,bounds(FIRST)[1],1,"ready")
        evidence=dict(source="openapi",capture_id=bid[0],manifest=bid[1],rows=1,account_rows=8,account_empty=False)
        row=(SCOPE[0],bid[0],1,2,"SP","1",None,"2",None,"word","keyword",None,"exact","3",
             18,2,D("4.10"),D("10.00"),1,2,None,None,None)
        key=FIRST,"1","2"
        product=dict(links={key:([CHILD],[CHILD])},native_terms={FIRST:picked},native_proof={str(FIRST):evidence},
                     common_terms={},group_rows=[row])
        def get():
            return _originals(None,{},SCOPE,product,[FIRST],"1","2")[1][FIRST]
        value=get()
        self.assertEqual(value["values"],dict(impressions=18,clicks=2,cost=D("4.10"),sales=D(10),orders=1,units=2))
        split=_part(None,SCOPE,product,key,value,product=False)
        self.assertEqual(split["status"],"missing")
        self.assertIsNone(split["indirect_sales"])
        product["group_rows"]=[(*row[:7],"99",*row[8:])]
        with self.assertRaises(InvalidEvidence):get()
        product["group_rows"]=[]
        with self.assertRaises(InvalidEvidence):get()
        evidence["rows"]=0
        product["native_terms"][FIRST]=(*picked[:3],0,"empty")
        self.assertEqual(get()["status"],"no_record")
        evidence.update(account_empty=True,account_rows=0)
        self.assertEqual(get()["status"],"empty")

    def test_default_term_filter_keeps_original_acos_for_mcp_only(self):
        old,_=_predicate(dict(acos_min=D(10)))
        mixed,_=_predicate(dict(acos_min=D(10)),native=True)
        self.assertNotIn("derived_days",old)
        self.assertIn("first_observed=ANY",mixed)
        self.assertIn("cost*100",mixed)
        values=_metrics(1,[7,0,D(0),0,D(0),0,None,None,None],derived=True)
        self.assertTrue(all(values[k] is None for k in ("cpc","acos","roas")))
