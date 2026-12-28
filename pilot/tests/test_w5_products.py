"""Pure W5 product contract tests. No external facilities or production credentials."""
from datetime import date,timedelta
from decimal import Decimal
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

from v6_metrics import InvalidEvidence
from w4_facts import Facts
from w5_product_compare import _combine,_compare
from w5_product_fixture import populate
from w5_product_read import Report,_ranges,_sort
from w5_product_sql import PERIOD,STORE_DAYS,day_key,period_source


LAST=date(2026,12,27)
DAY=timedelta(days=1)
AMOUNTS=dict(sales=Decimal("12.80"),spend=Decimal("2.70"),ad_sales=Decimal("4.20"),
             orders=4,units=4,impressions=300,clicks=52,ad_orders=1,ad_units=1,
             natural_orders=3,sessions=10,page_views=18)


def sample():
    r=object.__new__(Report)
    r.db=MagicMock()
    r.first=LAST-6*DAY
    r.end=LAST
    r.groups=r.members={"family":["one","two"]}
    r.parents={"family":("unclassified",0)}
    r.categories={}
    r.category_totals={}
    r.children={"one","two"}
    r.owner={"one":"family","two":"family"}
    r.access=SimpleNamespace(parents={"family"})
    r.allow_all=True
    r.params={}
    r.ctx=dict(first=LAST-364*DAY,last=LAST)
    r.pins={LAST-n*DAY:str(n) for n in range(365)}
    return r


def records(args):
    output=[]
    for d in args["dates"]:
        row=dict(AMOUNTS)
        if d==LAST:
            row.update(spend=Decimal("0.00"),ad_sales=Decimal("18.00"),sessions=None)
        output.append((d,2,*(row[k] for k in PERIOD),None if d==LAST else 22))
    return output


class ProductReads(TestCase):
    def test_no_unpinned_dates_and_fallback_for_custom_width(self):
        args=sample()
        changed=day_key(LAST,["x","revision-a","same"])
        self.assertNotEqual(changed,day_key(LAST,["x","revision-b","same"]))
        self.assertNotEqual(changed,day_key(LAST,["same","revision-a","x"]))
        self.assertIn("w5.dm_child_daily",period_source("child",5,False,True))
        self.assertIn("w5.product_window",period_source("parent",7,True,False))
        self.assertIn("w5.dm_parent_daily",period_source("parent",1,False,True))
        self.assertEqual(list(_ranges((args.first,args.first+DAY,LAST))),
                         [(args.first,args.first+DAY),(LAST,LAST)])

    def test_mixed_dates_split_and_recompute(self):
        r=sample()
        spans=[]
        def segment(ctx,access,domain,a,b,params,load):
            self.assertEqual(domain,"product")
            spans.append((a,b))
            return load()
        def execute(sql,params):
            self.assertEqual(sql,STORE_DAYS)
            self.assertEqual(params["keys"],[r.pins[d] for d in params["dates"]])
            return SimpleNamespace(fetchall=lambda:records(params))
        r.db.execute.side_effect=execute
        with patch.dict(sys.modules,{"w5_cache":SimpleNamespace(segment=segment)}):
            r.calendar=r.series(r.first,LAST,r.groups)
        self.assertEqual(spans,[(r.first,LAST-3*DAY),(LAST-2*DAY,LAST)])
        result=r.aggregate(r.first,LAST)
        self.assertEqual(result["sales"],Decimal("89.60"))
        self.assertEqual(result["spend"],Decimal("16.20"))
        self.assertEqual(result["acos"],Decimal("37.50"))
        self.assertEqual(result["roas"],Decimal("2.67"))
        self.assertIsNone(result["stock"])
        self.assertIsNone(result["sessions"])
        self.assertEqual(result["page_views"],126)

    def test_limited_scope_never_reads_store_rollup(self):
        r=sample()
        r.allow_all=False
        def execute(sql,args):
            self.assertNotIn("product_store_day",sql)
            self.assertIn("dm_parent_daily",sql)
            self.assertEqual(args["selection"],["family"])
            return SimpleNamespace(fetchall=lambda:records(args))
        r.db.execute.side_effect=execute
        with patch.dict(sys.modules,{"w5_cache":SimpleNamespace(segment=lambda *args:args[-1]())}):
            r.calendar=r.series(r.first,LAST,r.groups)
        self.assertEqual(len(r.calendar),7)

    def test_wrong_day_count_aborts(self):
        r=sample()
        r.db.execute.return_value.fetchall.return_value=[]
        with patch.dict(sys.modules,{"w5_cache":SimpleNamespace(segment=lambda *args:args[-1]())}):
            with self.assertRaises(InvalidEvidence):
                r.series(r.first,LAST,r.groups)

    def test_online_reader_r19_version_invalidates_on_config_change(self):
        from w4_products import _result
        from fastapi import HTTPException
        r=sample()
        r.ctx.update(manifest_sha256="a"*64,data_version=1,scope_version=2,release_id=1600000000)
        r.proofs,r.saved,r.parents,r.rule_version={},{},{"family":("tub",1)},4
        r.calendar={LAST:{**AMOUNTS,"stock":12,"dos":None}}
        r.access.auth_version=9
        r.access.principal=SimpleNamespace(username="sample")
        req=SimpleNamespace(query_params={})
        key=_result(req,r.access,r,"matrix")["query_id"]
        req.query_params={"page":"2","query_id":key}
        self.assertEqual(_result(req,r.access,r,"matrix")["query_id"],key)
        r.rule_version+=1
        with self.assertRaises(HTTPException) as fail:
            _result(req,r.access,r,"matrix")
        self.assertEqual(fail.exception.status_code,409)

    def test_direct_asin_does_not_use_group_ratio(self):
        self.assertIn("acos*100",_sort("acos",True))
        self.assertIn("ad_sales>0",_sort("acos",False))
        self.assertIn("nullif",_sort("asin",False))

    def test_compare_flags_duplicate_and_missing_amounts(self):
        key=(LAST,"parent","")
        before={key:_combine([(Decimal("0.00"),Decimal("0.00"),Decimal("0.00"))])}
        after={key:_combine([(Decimal("0.00"),Decimal("1.00"),Decimal("0.00"))])}
        self.assertEqual(_compare(before,before)["days_different"],0)
        diff=_compare(before,after)
        self.assertEqual(diff["days_different"],1)
        self.assertIsNone(diff["max_abs"]["roas"])
        self.assertEqual(_compare(before,{})["days_different"],1)

    def test_fixture_refuses_service_and_network_database(self):
        db=MagicMock()
        for row in (("ruiyi",5432,None),("test_fixture",55471,None),
                    ("test_fixture",58916,"127.0.0.1")):
            db.execute.return_value.fetchone.return_value=row
            with self.assertRaises(RuntimeError):
                populate(db,{})
        self.assertEqual(db.execute.call_count,3)
