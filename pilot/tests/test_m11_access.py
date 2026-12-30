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

    def health_session(self,rows,titles=(),profiles=(),allowed=("A",)):
        db=MagicMock()
        result=MagicMock()
        result.fetchall.return_value=rows
        db.execute.side_effect=[result,titles,profiles]
        return SimpleNamespace(db=db,ctx=dict(release_id=1,last=DAY),access=SimpleNamespace(
            parents=set(allowed),roster=(("A","1"),("A","2"),("B","3"))))

    def test_return_three_examples_only(self):
        s=self.health_session([("term","term_group_feed","同步","等报告",8,SLOT,"产品",name,["A"])
                               for name in "abc"])
        r=_health(s,"store_id=%s",["GOTONOVO-US"])
        self.assertEqual((r[0]["count"],r[0]["remaining"],r[0]["targets"]),
                         (8,5,[dict(asin="A",name="产品",detail=name) for name in "abc"]))

    def test_rank_count_uses_authorized_child_keyword_pairs(self):
        rows=[("rank","rank_feed","同步","等排名",1,SLOT,"旧标题","核心词",["A"])]
        s=self.health_session(rows,[("A","真实标题 B012345678")],
                              [("1",["Bath", "bath ", "Sink"]),("2",["Bath"]),("3",["Private"])])
        result=_health(s,"store_id=%s",["GOTONOVO-US"])
        self.assertEqual(result[0]["targets"],[dict(asin="A",name="真实标题 …",detail="3 个监控词")])
        self.assertEqual(s.db.execute.call_args.args[1][1],["1","2"])

    def test_shared_feed_has_no_arbitrary_thumbnail(self):
        rows=[("budget","spend_feed","同步","等花费",1,SLOT,"授权产品","广告活动",["A","B"])]
        s=self.health_session(rows,allowed=("A","B"))
        target=_health(s,"store_id=%s",["GOTONOVO-US"],"B")[0]["targets"][0]
        self.assertEqual(target,dict(asin="",name="2 个产品共同等待更新",detail="今日广告花费与预算"))
        self.assertEqual(s.db.execute.call_count,1)
        with self.assertRaises(HTTPException) as error:
            _health(self.health_session(rows),"store_id=%s",["GOTONOVO-US"])
        self.assertEqual(error.exception.status_code,403)

    def test_campaign_respects_parent_filter_and_masks_foreign_asin(self):
        rows=[("budget","spend","同步","等花费",1,SLOT,"共同投放","春季 B012345678",["A","B"])]
        s=self.health_session(rows,[("B","商品 B")],allowed=("A","B"))
        target=_health(s,"store_id=%s",["GOTONOVO-US"],"B")[0]["targets"][0]
        self.assertEqual(target,dict(asin="B",name="商品 B",detail="涉及 2 个产品 · 春季 …"))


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
