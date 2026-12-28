"""Offline filter and ordering contracts for SP campaign and group aggregates."""
from copy import deepcopy
from decimal import Decimal as D, localcontext
from unittest import TestCase

from fastapi import HTTPException
from starlette.datastructures import QueryParams

from v6_sp_filters import KEYS, apply, classify, parse


def item(cid="1", gid=None, *, cost="12.3456", orders=1, sales="50", acos="24.6912", **changes):
    metrics = dict(impressions=100, clicks=3, units=2, orders=orders, sales=D(sales) if sales is not None else None,
                   cost=D(cost) if cost is not None else None, acos=D(acos) if acos is not None else None)
    result = dict(campaign_id=cid, ad_group_id=gid, campaign_name="Shower "+cid,
                  group_name="Basin "+gid if gid else None, metrics=metrics, configuration_only=False,
                  configuration_day="2026-12-15", state="enabled", observed_days=3,
                  pending_days=0, conversion_pending_days=0)
    result.update(changes)
    result["period_status"] = classify(result, 3, 3)
    return result


def ids(items, **filters):
    return [i["campaign_id"] for i in apply(items, parse(filters), {})]


class SPFilters(TestCase):
    def invalid(self, params):
        with self.assertRaises(HTTPException) as failure:
            parse(params)
        self.assertEqual(failure.exception.status_code,422)

    def test_contract_defaults_whitespace_and_original_decimal_text(self):
        self.assertEqual(KEYS, frozenset(("keyword","config_state","period_status","amount_basis",
            "min_cost","max_cost","min_orders","max_orders","min_acos","max_acos","order_by")))
        self.assertEqual(parse(QueryParams("store_id=fixture&page=2&config_state=ALL&period_status=ALL"
                                           "&order_by=cost_desc&amount_basis=complete")), {})
        params=QueryParams("keyword=%20Basin%20&max_cost=0001.2000&min_acos=.1250&min_orders=000")
        self.assertEqual(parse(params),dict(keyword="Basin",max_cost="0001.2000",min_acos=".1250",min_orders="000"))
        maximum=dict(keyword="测"*120,min_cost="9"*24+".9999",max_orders="9"*19,max_acos=".0000")
        self.assertEqual(parse(maximum),maximum)

    def test_duplicate_empty_and_noncanonical_types_are_rejected(self):
        for key in KEYS:
            for value in ("",None,False,0,["0"]):
                self.invalid({key:value})
        for key,value in (("keyword","word"),("min_cost","0"),("amount_basis","complete"),
                          ("period_status","ALL"),("order_by","cost_desc")):
            self.invalid(QueryParams([(key,value),(key,value)]))
        for key,value in (("keyword","  "),("keyword","a\x00b"),("keyword","测"*121),
                          ("period_status","ready"),("amount_basis","partial"),("order_by","sales_asc"),
                          ("config_state","ENABLED")):
            self.invalid({key:value})

    def test_numeric_format_and_exact_inclusive_ranges(self):
        for field in ("cost","orders","acos"):
            for bad in ("-1","+0","0.","1e2","３","1.00001","1,000"," 0","0 ","NaN","Inf","."):
                self.invalid({"min_"+field:bad})
            self.invalid({"min_"+field:"10","max_"+field:"9"})
        for k,v in (("min_orders","2.0"),("max_orders","9"*20),("max_acos","9"*25),("min_cost","9"*25)):
            self.invalid({k:v})
        exact=item()
        for key,value in (("cost","12.3456"),("orders","1"),("acos","24.6912")):
            self.assertEqual(ids([exact],**{"min_"+key:value,"max_"+key:value}),["1"])
        data=[exact,item("2",cost="12.3456000001"),item("3",cost="12.3455999999"),
              item("4",orders=0),item("5",acos="24.69120001")]
        self.assertEqual(ids(data,min_cost="12.3456",max_cost="12.3456",min_orders="1",max_acos="24.6912"),["1"])

    def test_coverage_requires_every_day_and_all_six_fields_but_no_derived_ratios(self):
        zero=item(cost="0",orders=0,sales="0",acos=None)
        self.assertEqual(zero["period_status"],"complete")
        self.assertEqual(classify(zero,2,3),"partial")
        self.assertEqual(classify(zero,0,0),"partial")
        self.assertEqual(item(observed_days=2)["period_status"],"partial")
        for field in ("impressions","clicks","cost","sales","orders","units"):
            for value in (None,False,D("NaN")):
                self.assertEqual(classify(dict(zero,metrics=dict(zero["metrics"],**{field:value})),3,3),"partial")
        self.assertEqual(item(configuration_only=True,metrics=None,observed_days=0)["period_status"],"config")
        self.assertEqual(item(metrics=None,pending_days=1)["period_status"],"pending")
        self.assertEqual(item(conversion_pending_days=1,orders=None,observed_days=2)["period_status"],"pending")

    def test_pending_and_missing_measures_never_become_zero(self):
        data=[item("1",cost="0",orders=0,acos="0"),item("2",cost="0",orders=None,acos=None),
              item("3",cost="0",orders=None,acos=None,conversion_pending_days=1),
              item("4",cost="0",orders=0,pending_days=1,acos="0"),item("5",metrics=None,pending_days=3),
              item("6",configuration_only=True,metrics=None,observed_days=0)]
        self.assertEqual(ids(data),["1","2","3","4","5","6"])
        self.assertEqual(ids(data,min_cost="0"),["1"])
        self.assertEqual(ids(data,max_cost="0",amount_basis="observed"),["1","2","3","4"])
        self.assertEqual(ids(data,max_orders="0",amount_basis="observed"),["1","4"])
        self.assertEqual(ids(data,max_acos="0",amount_basis="observed"),["1","4"])
        for status,want in (("complete",["1"]),("partial",["2"]),("pending",["3","4","5"]),("config",["6"])):
            self.assertEqual(ids(data,period_status=status),want)

    def test_zero_denominator_or_missing_acos_cannot_match_even_a_zero_threshold(self):
        rows=[item("1",sales="0",acos="99999999"),item("2",sales="0",acos="0"),
              item("3",sales="10",acos=None),item("4",cost="0",sales="1",acos="0"),
              item("5",sales="-1",acos="12345"),item("6",sales=None,acos="0")]
        self.assertEqual(ids(rows,min_acos="0",amount_basis="observed"),["4"])
        self.assertEqual(ids(rows,order_by="acos_desc"),["4","1","2","3","5","6"])
        self.assertEqual(rows[0]["metrics"]["acos"],D("99999999"))

    def test_offsetting_sales_do_not_make_aggregate_acos_a_numeric_zero(self):
        from v6_mcp_product_routes import _aggregate
        rows=[item(cost="2.25",sales="12.10"),item(cost="1.50",sales="-12.10")]
        campaign=item(metrics=_aggregate([r["metrics"] for r in rows]))
        self.assertEqual(campaign["metrics"]["sales"],0)
        self.assertEqual(campaign["period_status"],"complete")
        self.assertEqual(ids([campaign],min_cost="3.75",max_cost="3.75"),["1"])
        self.assertEqual(ids([campaign],amount_basis="observed",min_acos="0"),[])

    def test_configuration_status_needs_a_real_observation_and_does_not_infer_from_spend(self):
        rows=[item("1",state="ENABLED",cost="0"),item("2",state="enabled",configuration_day=None),
              item("3",state="paused"),item("4",state="archived"),item("5",state="running"),item("6",state=None)]
        for key,expected in (("enabled",["1"]),("paused",["3"]),("archived",["4"]),("unknown",["2","5","6"])):
            self.assertEqual(ids(rows,config_state=key),expected)
        self.assertEqual(ids(rows,config_state="enabled",min_cost="1"),[])

    def test_group_match_locates_entire_campaign_without_pruning_or_netting(self):
        # The aggregate may include offsetting adjustments from multiple ads.
        rows=[item("101",cost="2.75",campaign_name="同名"),item("102",cost="1",campaign_name="同名")]
        index={"101":{"808","Basin blue","809","shower"},"102":{"777","Basin red"}}
        before=deepcopy((rows,index))
        for key in ("  blue  ","BAsin BLue","808","101"):
            result=apply(rows,parse(dict(keyword=key,min_cost="2.75",max_cost="2.75")),index)
            self.assertEqual(result,[rows[0]])
            self.assertIsNot(result,rows)
        self.assertEqual((rows,index),before)
        self.assertEqual(apply(rows,parse({"keyword":"同名"}),index),rows)
        groups=[item("101","808",group_name="Basin blue"),item("101","809",group_name="Shower")]
        self.assertEqual(apply(groups,parse({"keyword":"BLUE"}),index),groups[:1])
        self.assertEqual(apply(groups,parse({"keyword":"809"}),index),groups[1:])
        self.assertEqual(apply(groups,parse({"keyword":"101"}),index),groups)

    def test_sort_by_selected_metric_is_exact_stable_and_nulls_last(self):
        rows=[item("a",cost="2",orders=3,sales="4",acos="50",campaign_name="beta"),
              item("b",cost="2",orders=3,sales="8",acos="25",campaign_name="Beta"),
              item("c",cost="1.999999999",orders=4,sales="4",acos="50",campaign_name="alpha"),
              item("d",metrics=None,pending_days=1,campaign_name=None)]
        expected={"cost_desc":"abcd","cost_asc":"cabd","orders_desc":"cabd",
                  "sales_desc":"bacd","acos_desc":"acbd","name_asc":"cabd"}
        with localcontext() as context:
            context.prec=3
            for order,want in expected.items():
                self.assertEqual(ids(rows,order_by=order),list(want))
        self.assertEqual([r["campaign_id"] for r in rows],list("abcd"))
        groups=[item("1","10",group_name=None),item("1","11",group_name="z"),item("1","12",group_name="A")]
        self.assertEqual([i["ad_group_id"] for i in apply(groups,{"order_by":"name_asc"},{})],["12","11","10"])

    def test_global_scope_before_pagination_no_duplicates_or_missing_boundary_items(self):
        data=[item(str(n),orders=n%7,observed_days=3 if n%2 else 2) for n in range(1,241)]
        ordered=apply(data,parse(dict(min_orders="3",order_by="orders_desc")),{})
        expected=sorted((n for n in range(1,241) if n%2 and n%7>=3),key=lambda n:-(n%7))
        self.assertGreater(len(expected),60)
        pages=[ordered[start:start+20] for start in range(0,len(ordered),20)]
        self.assertEqual([int(x["campaign_id"]) for page in pages for x in page],expected)
