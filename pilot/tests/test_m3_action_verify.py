"""Deterministic Pacific examples, authorization gaps and single-campaign evidence."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException
from starlette.datastructures import QueryParams

from m1_rule import PT, DAY, stamp
from m3_action_data import _membership
from m3_action_timeline import verified_timeline
from m3_action_verify import (MANUAL, SCHEDULE, UNKNOWN, Operation, Readback, Review, budget_changes,
                              campaign_field, field_value, source)
from w4_ads_common import parse

T = date(2026,12,20)
CID = "710000017"
PARENT = "B000000001"
OTHER = "B000000002"
BUDGET = campaign_field(CID,"budget")


def at(d,clock):
    return stamp(datetime.fromisoformat(f"{d}T{clock}").replace(tzinfo=PT))


def op(d,clock,origin="manual",before=8,after=10,field=BUDGET,ident=""):
    t=at(d,clock)
    return Operation((d,clock+ident),t,origin,field,field_value(field[-1],before),
                     field_value(field[-1],after))


def example():
    v=Review(CID,T+9*DAY)
    v.wide={T+n*DAY:frozenset({PARENT}) for n in range(11)}
    v.sealed=set(v.wide)
    v.current_day=T+10*DAY
    v.current_budget=Decimal(1)
    return v


class Verification(TestCase):
    def test_c7daacb_override_two_sources_no_order_attribution(self):
        first=op(T,"17:08:21")
        v=example()
        v.events=[first]
        v.values[BUDGET].append(Readback(at(T,"18:06:00"),Decimal("10.00")))
        for n in range(1,8):
            d=T+n*DAY
            v.events.extend((op(d,"00:37:34","timing_tactics",10,1),
                             op(d,"06:00:00","timing_tactics",1,10)))
        state=campaign_field(CID,"state")
        v.events.extend((op(T+2*DAY,"09:11:09","manual","ENABLED","PAUSED",state),
                         op(T+2*DAY,"09:42:12","manual","PAUSED","ENABLED",state)))
        result=v.freeze().verification(first)
        self.assertEqual(result["source_label"],MANUAL)
        self.assertEqual(result["readback"],"confirmed")
        self.assertTrue(result["readback_at"].startswith("2026-12-20T18:06:00"))
        self.assertEqual(result["override"]["duration_seconds"],26953)
        self.assertEqual(result["override"]["duration"],"7 小时 29 分钟")
        self.assertEqual(result["override"]["after"],"$1.00")
        self.assertEqual(result["override"]["source_label"],SCHEDULE)
        self.assertEqual(result["followup"],dict(total=16,schedule=14,manual=2,complete=True,mature=False))
        self.assertIn("不能将订单变化单独归因", result["followup_note"])
        self.assertTrue(result["conflict"])
        self.assertFalse(v.conflict(v.events[1]))
        self.assertEqual(v.summary({T})["conflict_count"],1)

    def test_cc3c8ed_gap_and_current_controller(self):
        v=example()
        d=v.current_day
        v.current_budget=Decimal("2")
        v.events=[op(d,"06:04:16","timing_tactics",1,5),op(d,"17:39:47","manual",5,2)]
        v.values[BUDGET]=[Readback(at(d,"06:06:00"),5),Readback(at(d,"18:06:38"),2)]
        rows=v.freeze().mid_changes(d,at(d,"17:06:28"),at(d,"18:06:29"))
        self.assertTrue(rows[0]["in_gap"])
        self.assertFalse(rows[1]["in_gap"])
        self.assertEqual((rows[0]["source_label"],rows[0]["verify_status"],rows[0]["before"],rows[0]["after"]),
                         (MANUAL,"ok","$5.00","$2.00"))
        self.assertIn("11 小时 35 分钟",rows[1]["verify_text"])
        self.assertEqual(rows[1]["verify_status"],"warn")
        self.assertEqual(v.summary({d})["current_budget"],"$2.00")
        self.assertIn(MANUAL,v.summary({d})["current_controller"])
        v.current_budget=Decimal("4")
        self.assertEqual(v.summary({d})["current_controller"],UNKNOWN)

    def test_unknown_is_not_evidence_of_a_person_or_automation(self):
        for value in ("unknown","未明确",None,"history","Manual","WebPage"):
            self.assertEqual(source(value),UNKNOWN)
        self.assertEqual(source("auto_rule"),source("rule"))
        self.assertEqual(source("schedule"),source("timing_tactics"))
        for origin in ("unknown","manual","auto_rule"):
            v=example()
            a=op(T,"13:00:00")
            v.events=[a,op(T,"14:00:00",origin,10,1)]
            result=v.freeze().verification(a)
            self.assertIsNotNone(result["override"])
            self.assertFalse(result["conflict"])
            self.assertEqual(result["readback"],"unconfirmed")

    def test_missing_day_or_ownership_change_stops_coverage(self):
        for value in (None,frozenset({OTHER})):
            v=example()
            a=op(T,"23:00:00")
            v.events=[a,op(T+DAY,"00:01:00","schedule",10,1)]
            v.values[BUDGET]=[Readback(at(T+DAY,"00:00:01"),10)]
            v.wide[T+DAY]=value
            if not value:
                del v.wide[T+DAY]
            r=v.freeze().verification(a)
            self.assertFalse(r["conflict"])
            self.assertFalse(r["followup"]["complete"])
            self.assertIsNone(r["override"])
            self.assertEqual(r["readback"],"unconfirmed")

    def test_distinct_fields_no_early_or_post_override_confirmation(self):
        a=op(T,"08:00:00")
        b=op(T,"11:00:00","timing_tactics",10,2)
        v=example()
        v.events=[a,op(T,"09:00:00","manual","ENABLED","PAUSED",campaign_field(CID,"state")),
                  op(T,"10:00:00","manual",1,5,("7","keyword","1","bid")),b]
        v.values[BUDGET]=[Readback(a.at,10),Readback(at(T,"10:05:00"),5),
                          Readback(b.at,10),Readback(at(T,"11:01:00"),10)]
        r=v.freeze().verification(a)
        self.assertEqual(r["override"]["duration_seconds"],10800)
        self.assertEqual(r["readback"],"unconfirmed")

    def test_ambiguous_time_and_discontinuous_value_are_not_credited(self):
        a=op(T,"09:00:00")
        for peers in ([op(T,"10:00:00","schedule",9,1)],
                      [op(T,"10:00:00","schedule",10,2),op(T,"10:00:00","schedule",10,1,ident="2")]):
            v=example()
            v.events=[a,*peers]
            v.values[BUDGET]=[Readback(at(T,"10:30:00"),10)]
            r=v.freeze().verification(a)
            self.assertFalse(r["conflict"])
            self.assertIsNone(r["override"])
            self.assertEqual(r["readback"],"unconfirmed")

    def test_manual_window_uses_elapsed_time_on_short_and_long_pacific_days(self):
        for d,h in ((date(2026,3,8),23),(date(2026,11,1),25),(T,24)):
            a=op(d,"00:15:00")
            v=Review(CID,d+10*DAY)
            v.wide={d:{PARENT}, d+DAY:{PARENT}}
            v.events=[a,op(d+DAY,"00:15:00","timing_tactics",10,1)]
            r=v.freeze().verification(a)
            self.assertEqual(r["override"]["duration_seconds"],h*3600)
            self.assertEqual(r["conflict"],h<=24)

    def test_target_day_does_not_invent_intraday_time_or_confirm_after_another_change(self):
        field=("2","keyword","3","bid")
        a=op(T,"08:00:00",field=field)
        for extra,expected in (([],True),([op(T+DAY,"18:06:00","manual",10,12,field)],False)):
            v=example()
            v.events=[a,*extra]
            v.values[field]=[Readback(T,10),Readback(T+DAY,10)]
            r=v.freeze().verification(a)
            self.assertEqual(r["readback_at"],"2026-12-21" if expected else None)

    def test_negative_requires_next_day_same_object(self):
        field=("2","negative_keyword","29","negative")
        a=op(T,"08:00:00","manual",None,"精准否定",field)
        for d in (T,T+DAY,T+2*DAY):
            v=example()
            v.events=[a]
            v.values[field]=[Readback(at(d,"11:00:00"),"已开启")]
            r=v.freeze().verification(a)
            self.assertEqual(r["readback"]=="confirmed",d==T+DAY)

    def test_late_readback_and_unknown_log_gap_do_not_invent_maturity(self):
        v=example()
        v.closed=T+14*DAY
        v.sealed.remove(T+4*DAY)
        a=op(T,"10:00:00")
        v.events=[a]
        note=v.freeze().verification(a)
        self.assertFalse(note["followup"]["mature"])
        self.assertIn("记录尚不完整",note["followup_note"])

    def test_safe_normalization(self):
        self.assertEqual(field_value("state","状态 已暂停"),"已暂停")
        self.assertEqual(field_value("state","PAUSED"),"已暂停")
        self.assertEqual(field_value("budget","每日预算 5.25 · 预算内标记 true"),Decimal("5.25"))
        for value in ("nan","Infinity","-1","0","1 · 2","80%","身份 3"):
            self.assertIsNone(field_value("budget",value))


class Boundaries(TestCase):
    def setUp(self):
        self.access=SimpleNamespace(parents=frozenset({PARENT}),roster=[(PARENT,"A")],
                 principal=SimpleNamespace(username="reader"),auth_version=1,scope_version=1,
                 permissions={"ads:read"},allows=lambda perm:perm=="ads:read")
        self.ctx=dict(store_id="GOTONOVO-US",sid=42,marketplace="US",release_id=1500000002,
                      base_id=1500000001,scope_version=1,first=T-8*DAY,last=T,closed_through=T-DAY,
                      data_version=2,manifest_sha256="a"*64,catalog_id="b"*64,ad_cutoff=at(T,"19:30:00"))

    @patch("m1_db.enabled",return_value=True)
    def test_batch_budget_uses_only_current_slot_membership_and_physical_pin(self,_):
        db=Mock()
        admin_day=[(T,CID,[PARENT],["A"])]
        directory=[(CID,T,[PARENT],["A"],Decimal("2"),"ENABLED")]
        operation=[(T,CID,"","campaign",CID,"budget",at(T,"17:39:47"),"manual","op1",
                    "5","2","operation",True,[PARENT])]
        observations=[(CID,T,at(T,"17:40:00"),"2","ENABLED",[PARENT,OTHER]),
                      (CID,T,at(T,"18:06:38"),"2","ENABLED",[PARENT])]
        db.execute.side_effect=[admin_day,directory,[],operation,None,observations]
        requests={"p":(CID,T,[PARENT],at(T,"17:06:00"),at(T,"18:06:00"))}
        changes=budget_changes(db,self.ctx,self.access,requests)["p"]
        self.assertFalse(changes["scheduled"])
        item,=changes["mid_changes"]
        self.assertTrue(item["in_gap"])
        self.assertEqual(item["verify_status"],"ok")
        self.assertIn("18:06:38",item["verify_text"])
        for call in db.execute.call_args_list:
            self.assertEqual(call.args[1]["release"],self.ctx["base_id"])

    @patch("m1_db.enabled",return_value=False)
    def test_verified_campaign_paging_preserves_folding_and_filters_after_comparison(self,_):
        db=Mock()
        records=[(T,CID,"","campaign",CID,"budget",at(T,t),who,key,old,new,"operation",True,[PARENT])
                 for t,who,key,old,new in (("17:01:02","manual","one","5","10"),
                                           ("19:00:00","timing_tactics","two","10","2"))]
        displayed=[(T,"one",at(T,"17:01:02"),"改预算","网页操作","budget","测试","5","10",2)]
        db.execute.side_effect=[[(T,CID,[PARENT],["A"])],[(CID,T,[PARENT],["A"],2,"ENABLED")],
                                [],[],records,SimpleNamespace(fetchall=lambda:displayed)]
        s=SimpleNamespace(db=db,ctx=self.ctx,q={"only_conflict":"1","action":"budget"},selected={"A"},
                          access=self.access,dates=[T],path="/api/v2/ads/campaigns/7/timeline",
                          clean=lambda t:t,window=7,span=lambda _:None)
        data=json.loads(verified_timeline(s,CID,None,"budget",True).body)
        self.assertEqual(data["total"],1)
        self.assertTrue(data["items"][0]["is_dedup_folded"])
        self.assertEqual(data["items"][0]["verification"]["override"]["after"],"$2.00")
        self.assertEqual(data["control_summary"]["current_controller"],UNKNOWN)
        query,args=db.execute.call_args.args
        self.assertIn("LIMIT %(limit)s OFFSET %(offset)s",query)
        self.assertEqual(args["events"].obj,{str(T):{"one":True}})

    def test_only_conflict_whitelist_on_sp_timeline_only(self):
        def check(path,query):
            return parse(SimpleNamespace(query_params=QueryParams(query),url=SimpleNamespace(path=path)))
        path="/api/v2/ads/campaigns/7/timeline"
        self.assertEqual(check(path,"only_conflict=1")["only_conflict"],"1")
        for wrong in ("only_conflict=2","only_conflict=0&only_conflict=1","only_conflict=yes",
                      "ad_type=SB&only_conflict=1"):
            with self.assertRaises(HTTPException):
                check(path,wrong)
        with self.assertRaises(HTTPException):
            check("/api/v2/ads/campaigns","only_conflict=1")

    def test_denied_ad_permission_and_incomplete_parent_visibility(self):
        requests={"one":(CID,T,[PARENT],None,None)}
        access=SimpleNamespace(parents={PARENT},allows=lambda name:False)
        db=Mock()
        self.assertEqual(budget_changes(db,{},access,requests),{})
        db.execute.assert_not_called()
        access.allows=lambda name:True
        v=example()
        v.wide[T]=frozenset({PARENT,OTHER})
        with patch("m3_action_data.campaigns",return_value={CID:v}):
            self.assertEqual(budget_changes(db,{"first":T},access,requests),{})

    def test_group_proof_with_unauthorized_sibling_removes_entire_campaign_day(self):
        db=Mock()
        kid="B100000001"
        db.execute.side_effect=(
            [(T,CID,[PARENT],[kid])],
            [(CID,T,[PARENT],[kid],Decimal("2"),"ENABLED")],
            [(T,CID,"7",[PARENT],[kid],[PARENT,OTHER])],
        )
        access=SimpleNamespace(parents={PARENT},roster=[(PARENT,kid)])
        v=Review(CID,T)
        _membership(db,dict(book="A",last=T),access,{CID:v},{kid},True)
        self.assertNotIn(T,v.wide)
        self.assertIsNone(v.current_budget)

    def test_historical_page_cache_cannot_hide_new_controller(self):
        from w5_cache import _page_key
        request=SimpleNamespace(url=SimpleNamespace(path="/api/v2/ads/campaigns/7/timeline"),
                                query_params=QueryParams("ad_type=SP&end_date=2026-12-12&start_date=2026-12-01"))
        self.assertIsNone(_page_key(request,{},None))
