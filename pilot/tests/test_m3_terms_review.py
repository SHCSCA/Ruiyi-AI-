"""S2.1 deterministic gates. No customer material and no vendor calls."""
from datetime import date, timedelta
from decimal import Decimal as D
from unittest import TestCase
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from m3_review_rollup import norm,phrase
from m3_review_rules import classify,cautions,features,series
from m3_terms_review import page,_query
from w4_access import required


def sample():
    return dict(term="black tub fixture",covered=False,mature=True,positive=False,recent_spend="6.50",
        product=False,shared=False,sources=[["keyword","active"]],spend="12.75",clicks=8,
        reviewed_spend="6.25",children=["X100000001"])


def settings():
    return dict(ready=True,fresh=True,changed=None,active=["X100000001"],campaign="Campaign",group="Group",
                terms=[sample()],wins=[])


class Gates(TestCase):
    def result(self,**kwargs):
        return classify({**sample(),**kwargs},settings(),False,set())[0]

    def test_only_confirmed_live_source_can_recommend(self):
        self.assertEqual(self.result(),"negate")
        for state in ("paused","manual_pause","reopened","unknown"):
            self.assertEqual(self.result(sources=[["keyword",state]]),"observe")
        self.assertEqual(self.result(sources=[]),"observe")
        self.assertEqual(self.result(product=True),"observe")
        self.assertEqual(self.result(shared=True),"observe")
        self.assertEqual(self.result(sources=[["keyword","active"],["keyword","paused"]]),"observe")
        self.assertEqual(classify(sample(),settings(),False,set(),True)[0],"observe")

    def test_negatives(self):
        self.assertTrue(phrase(norm("  BLACK   TuB fixture "),"black tub"))
        self.assertFalse(phrase("black tubs","black tub"))
        self.assertFalse(phrase("showerhead","shower"))
        self.assertFalse(phrase("black big tub","black tub"))
        self.assertFalse(phrase("a",""))
        self.assertEqual(self.result(covered=True),"covered")
        for flag in ("ready","fresh"):
            g=settings()
            g[flag]=False
            self.assertEqual(classify(sample(),g,False,())[0],"observe")
        self.assertEqual(classify({**sample(),"covered":True},g,False,())[0],"observe")

    def test_protections(self):
        self.assertEqual(self.result(mature=False),"attribution")
        self.assertEqual(self.result(positive=True),"protect")
        self.assertEqual(self.result(recent_spend="0"),"quiet")
        self.assertEqual(classify(sample(),settings(),True,())[0],"cross")
        self.assertEqual(classify(sample(),settings(),False,{"black tub"})[0],"protect")
        self.assertEqual(classify(sample(),settings(),False,{"lack"})[0],"negate")

    def test_no_generic_or_negated_examples(self):
        rows=[dict(term="bathroom faucet for sink with valve"),dict(term="tub trim")]
        wins=[(word,"2.98",1,"82.30") for word in (
            "for bathroom faucet","valve without tub","tub only","valve trim","tub and valve","valve trim")]
        examples,citations=cautions(rows,wins,{"A":"Shower Tub Spout with Valve","B":"Vanity"})
        self.assertEqual([x["term"] for x in examples],["tub and valve","valve trim"])
        self.assertEqual([x["match"] for x in citations],["Tub"])
        self.assertFalse(cautions([dict(term="only valve")],wins,{})[0])
        self.assertEqual(len(cautions(rows,[(f"tub {i}","1",1,"80") for i in range(7)],{})[0]),3)

    def test_numbers_and_title_are_literal(self):
        self.assertNotIn("4 inch",dict(features("14 inch sink")))
        self.assertNotIn("4 inch",dict(features("2.4 inch faucet")))
        self.assertEqual(cautions([dict(term="4 inch centerset")],[],{"a":"Exact 4 Inch Kit"})[1][0]["match"],"4 Inch")
        self.assertFalse(cautions([dict(term="bathtub")],[],{"a":"Tub"})[1])

    def test_daily(self):
        d=date(2026,12,29)
        result,total,n=series(d,{d:(D("2.00"),1),d-timedelta(days=29):(D("1.00"),2)})
        self.assertEqual((total,n,result["avg_cpc"],result["change_pct"]),(3,3,D(1),D(300)))
        self.assertIsNone(result["days"][1]["cpc"])
        self.assertEqual(sum(x["in_attribution_window"] for x in result["days"]),7)
        self.assertEqual(len(result["days"]),30)
        self.assertIsNone(series(d,{})[0]["avg_cpc"])

    def test_http_allowlist(self):
        prefix="/api/v2/terms/review"
        for path in (prefix,prefix+"/"+"f"*64):
            self.assertEqual(required("GET",path),"terms:read")
            for verb in ("POST","PUT","DELETE","PATCH"):
                self.assertIsNone(required(verb,path))
        self.assertIsNone(required("GET",prefix+"/1234"))
        for params in ({"queue":"done"},{"cursor":"x"},{"q":"bad!"},{"export":"csv"},{"start_date":"2026-01-01"}):
            with self.assertRaises(HTTPException):
                _query(params,None)

    def test_order_before_paging_and_bound_cursor(self):
        ctx=dict(release_id=123,closed_through=date(2026,12,29))
        actor=SimpleNamespace(parents={"p"},roster=(("p","X100000001"),),auth_version=1,
                              principal=SimpleNamespace(username="one"),allows=lambda key:True)
        def read(*_):
            values={}
            for i in range(23):
                g=settings()
                g["terms"][0]["recent_spend"]=str(i+1)
                values[("3",str(i+1))]=g
            return values,{}, {},{},{"p","X100000001"}
        with patch("m3_terms_review._read",read):
            first=page(None,ctx,actor,{})
            self.assertEqual([x["group_id"] for x in first["items"]],[str(i) for i in range(23,3,-1)])
            q=dict(cursor=first["next_cursor"],release_id="123")
            second=page(None,ctx,actor,q)
            self.assertEqual([x["group_id"] for x in second["items"]],["3","2","1"])
            self.assertIsNone(second["next_cursor"])
            actor.auth_version=2
            with self.assertRaises(HTTPException):
                page(None,ctx,actor,q)
