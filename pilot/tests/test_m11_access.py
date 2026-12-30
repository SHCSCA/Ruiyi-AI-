"""Only offline inputs. No new requests to search or advertising providers."""
from datetime import datetime, timedelta, timezone, date
from unittest import TestCase
from unittest.mock import MagicMock
from types import SimpleNamespace
from fastapi import HTTPException

from m1_activity import candidates, confirm_activity
from m1_templates import validate
from m1_policy import route
from m1_read import parents, _health
from m1_plan import preview
from m1_rule import Item
from w8_rank_backfill import _pending
from starlette.datastructures import QueryParams

SLOT=datetime(2026,12,30,0,0,tzinfo=timezone.utc)
NEXT=SLOT+timedelta(hours=4)
DAY=date(2026,12,29)


class RankSlots(TestCase):
    def test_unobserved_gets_one_later_slot_only(self):
        rows=[("test",SLOT,"unobserved")]
        self.assertEqual(_pending(["test"],{"test"},rows,SLOT),([],[]))
        self.assertEqual(_pending(["test"],{"test"},rows,NEXT),([],["test"]))
        for state in ("unobserved","ranked","unranked","failed"):
            self.assertEqual(_pending(["test"],{"test"},rows+[("test",NEXT,state)],
                                     NEXT+timedelta(hours=4)),([],[]))

    def test_completed_never_repeat_or_buy_history(self):
        terms=["a","b","c","d","e"]
        rows=[("a",SLOT,"ranked"),("b",SLOT,"unranked"),("c",SLOT,"unobserved")]
        self.assertEqual(_pending(terms,{"c","d"},rows,NEXT),(["e"],["c","d"]))

    def test_failed_is_not_a_valid_rank(self):
        self.assertEqual(_pending(["x"],{"x"},[("x",SLOT,"failed")],NEXT),([],["x"]))


class Visibility(TestCase):
    def test_category_query_only_on_parent_endpoint(self):
        for path,allowed in [("parents",True),("summary",False)]:
            self.assertEqual(route("GET","/api/v2/alerts/"+path,QueryParams("category=tub")),allowed)
        self.assertFalse(route("GET","/api/v2/alerts/parents",QueryParams("category=tub&category=faucet")))

    def test_count_roster_children_without_image_or_daily_row(self):
        db=MagicMock()
        db.execute.side_effect=[[("A","faucet",1)],[]]
        s=SimpleNamespace(db=db,ctx=dict(store_id="GOTONOVO-US",release_id=1,last=DAY),
                          access=SimpleNamespace(parents={"A"},roster=(("A","1"),("A","2"),("B","3"))))
        self.assertEqual(parents(s,{"category":"faucet"})["items"],
                         [dict(asin="A",category="faucet",name="A",child_count=2)])
        with self.assertRaises(HTTPException):
            parents(s,{"category":"wrong"})

    def test_return_three_examples_only(self):
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[
            ("term","term_group_feed","同步","等报告",8,SLOT,"产品",name,["A"]) for name in "abc"]
        r=_health(SimpleNamespace(db=db),"store_id=%s",["GOTONOVO-US"])
        self.assertEqual((r[0]["count"],r[0]["remaining"],r[0]["targets"]),(8,5,["产品 · a","产品 · b","产品 · c"]))


class ManualRegistration(TestCase):
    def setUp(self):
        self.head=dict(ad_type="SP",parents=["A"],name="A",state="ENABLED",budget=1)
        self.template=next(iter(candidates(DAY,{"12":self.head},{"12":str(DAY)},set(),{}).values()))
        self.doc=dict(revision=0,start_date=str(DAY),end_date=None,
            intervals=[dict(start=360,end=600,mask=127,action="fixed",value=30)],
            registration=dict(confirmed=True,baseline=20))

    def test_discover_without_inventing_any_template_or_price(self):
        self.assertTrue(self.template["manual"])
        self.assertEqual(self.template["intervals"],[])
        self.assertIsNone(self.template["bindings"][0]["baseline"])
        self.assertFalse(candidates(DAY,{"12":self.head},{},{"12"},{}))
        self.assertFalse(candidates(DAY,{"12":dict(self.head,ad_type="SB")},{},set(),{}))
        self.assertFalse(candidates(DAY,{"12":dict(self.head,state="PAUSED")},{},set(),{}))
        self.assertTrue(candidates(DAY,{"12":dict(self.head,state="PAUSED")},{"12":str(DAY)},set(),{}))

    def test_confirmation_and_base_mandatory(self):
        for registration in (None,{},dict(confirmed=False,baseline=20),dict(confirmed=True,baseline=0)):
            with self.assertRaises(HTTPException):
                validate(dict(self.doc,registration=registration),self.template)
        with self.assertRaises(HTTPException):
            confirm_activity(dict(self.template,plan_key="activity-wrong"),self.doc["registration"],preview=False)
        result=validate(self.doc,self.template)
        self.assertEqual(result["bindings"][0]["baseline"],20)
        self.assertEqual([row["expected"] for row in preview(result,DAY,1)],["$30.00","$20.00"])
