"""W4 ad authorisation, independent sources, attribution windows and result locks."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from starlette.datastructures import QueryParams

import v6_focus as focus
import w4_ads_common as common
import w4_ads_detail as detail
import w4_ads_scope as scope
import w4_ads_settings as settings
import w4_ads_terms as terms
import w12_term_calendar as calendar
from w4_access import required

DAY=date(2026,12,12)
NEXT=DAY+timedelta(days=1)
NOW=datetime(2026,12,13,4,tzinfo=timezone.utc)
PARENT,OTHER=sorted(focus.PARENTS)[:2]
A,B=sorted(focus.members(PARENT))[:2]
C=sorted(focus.members(OTHER))[0]
RID=1_000_000_111


def fact(asin,spend,*,day=DAY,group="33",healthy=True):
    return (day,"22",group,asin,PARENT if asin in (A,B) else OTHER,healthy,9,3,Decimal(spend),1,Decimal("20.5"))


def session(**fields):
    links,blocked=scope.classify([fact(A,"1.00"),fact(B,"2.01")],[],{A,B},{A})
    s=scope.Session.__new__(scope.Session)
    s.q=QueryParams(fields)
    s.profile="71519"
    s.scope=("STORE",99,s.profile)
    s.path="/api/v2/ads/campaigns"
    s.access=SimpleNamespace(parents={PARENT},auth_version=1,principal=SimpleNamespace(username="ops"))
    s.window=7
    s.allowed=s.selected={A,B}
    s.names={PARENT,A,B}
    s.ctx=dict(release_id=RID,manifest_sha256="1"*64,closed_through=NEXT)
    s.links,s.blocked=links,blocked
    s.dates=[DAY,NEXT]
    s.db=MagicMock()
    s.db.execute.return_value.fetchall.return_value=[]
    return s


class GroupScope(TestCase):
    def proof(self,reports,owners,first):
        self.enterContext(patch.object(calendar,"proofs",return_value=(reports,owners)))
        self.enterContext(patch.object(calendar,"first_record",return_value=first))

    def test_every_sibling_before_product_filter(self):
        rows=[fact(A,"1.00"),fact(B,"2.01"),fact(A,"5.10",day=NEXT),fact(C,"0.00",day=NEXT)]
        result,blocked=scope.classify(rows,[],{A,B},{A})
        self.assertEqual(set(result),{(DAY,"22","33")})
        self.assertEqual(blocked,{(NEXT,"22")})
        item=result[DAY,"22","33"]
        self.assertEqual(item.members,{A,B})
        self.assertEqual(item.selected,{A})
        self.assertEqual(item.facts["spend"],Decimal("3.01"))

    def test_an_unknown_or_unauthorised_sibling_vetoes_inactive_groups(self):
        for member in (C,None,"UNRESOLVED"):
            data,blocked=scope.classify([fact(A,"2.10")],[(DAY,"22","33",member)],{A,B},{A})
            self.assertFalse(data)
            self.assertEqual(blocked,{(DAY,"22")})

    def test_supplement_never_grants_ownership_or_increases_sales(self):
        data,_=scope.classify([fact(A,"2")],[(DAY,"22","33",B)],{A,B},{B})
        self.assertFalse(data)
        data,_=scope.classify([fact(A,"2")],[(DAY,"22","33",B)],{A,B},{A})
        self.assertEqual(data[DAY,"22","33"].facts["spend"],2)

    def test_unrelated_sibling_group_blocks_only_campaign_scope(self):
        obj=session()
        obj.links,obj.blocked=scope.classify([fact(A,"8"),fact(C,"3",group="44")],[],{A},{A})
        self.assertEqual(obj.group("22","33"),{DAY})
        for gid,wide in (("44",False),("33",True),("55",False)):
            with self.assertRaises(HTTPException) as err:
                obj.group("22",gid,wide=wide)
            self.assertEqual(err.exception.status_code,403)

    def test_bad_ad_identity_prevents_coverage(self):
        result,blocked=scope.classify([fact(A,"1.20",healthy=False)],[],{A,B},{A})
        self.assertFalse(result)
        self.assertEqual(blocked,{(DAY,"22")})

    def test_route_registration_and_strict_filtering(self):
        for suffix in ("timeline","hourly-performance","placements"):
            self.assertEqual(required("GET","/api/v2/ads/campaigns/12/"+suffix),"ads:read")
        for suffix in ("terms","targetings","negatives"):
            self.assertEqual(required("GET","/api/v2/ads/groups/12/"+suffix),"terms:read")
        for args in ("group_id=1&group_id=2","window=0","unknown=3","page_size=10000","action=unknown"):
            with self.assertRaises(HTTPException) as err:
                common.parse(SimpleNamespace(query_params=QueryParams(args)))
            self.assertEqual(err.exception.status_code,422)

    def test_unapproved_asin_in_label(self):
        obj=session()
        self.assertNotIn("B09999999Z",obj.clean("产品 B09999999Z"))
        self.assertIsNone(obj.clean("https://external.example"))

    def test_dates_without_group_membership_cannot_return_a_daily_amount(self):
        obj=session(mode="daily",term="tap")
        record=(DAY,"22","33","tap","exact","sink",obj.links[DAY,"22","33"].facts)
        self.proof({DAY,NEXT},{DAY:{A,B}},DAY)
        with patch.object(terms,"words",return_value=([record],{DAY:"no_record"})):
            rows=json.loads(terms.terms(obj,"22","33").body)["items"]
        self.assertEqual([r["day"] for r in rows],[str(NEXT),str(DAY)])
        self.assertEqual((rows[0]["status"],rows[0]["missing_reason"]),("missing_report","unverified_group"))
        self.assertTrue(all(rows[0][k] is None for k in common.METRICS))
        self.assertEqual(rows[0]["asins"],[])
        self.assertEqual(rows[1]["status"],"active")
        self.assertTrue(rows[1]["shared"])
        self.assertEqual(rows[1]["match_type"],"精准匹配")

    def test_group_click_differences_do_not_override_complete_reports_or_a_real_zero_row(self):
        for mode in ("daily","compare_daily"):
            obj=session(mode=mode,term="tap")
            obj.links[NEXT,"22","33"]=obj.links[DAY,"22","33"]
            zero={k:0 for k in ("impressions","clicks","spend","orders","sales")}
            record=(DAY,"22","33","tap","exact","sink",zero)
            for complete in (True,False):
                with self.subTest(mode=mode,complete=complete),patch.object(
                        terms,"words",return_value=([record],{DAY:"partial",NEXT:"partial"})), \
                        patch.object(calendar,"first_record",return_value=DAY), \
                        patch.object(calendar,"proofs",return_value=(
                            {NEXT} if complete else set(),{DAY:{A,B},NEXT:{A,B}})):
                    result=json.loads(terms.terms(obj,"22","33").body)
                    self.assertEqual(result["total"],2)
                    category="zero_activity" if complete else "missing_report"
                    self.assertEqual(result["calendar"]["counts"][category],1)
                    generated=result["items"][0]
                    if complete:
                        self.assertEqual((generated["status"],generated["impressions"],generated["clicks"]),
                                         ("zero_activity",0,0))
                        self.assertIsNone(generated["acos"])
                    else:
                        self.assertEqual(generated["status_label"],"报表待补采")
                        self.assertTrue(all(generated[k] is None for k in common.METRICS))
                    row=result["items"][-1]
                    self.assertEqual(row["status"],"active")
                    self.assertEqual((row["day"],row["clicks"],Decimal(row["spend"])),(str(DAY),0,0))
            with patch.object(terms,"words",return_value=([],{DAY:"empty"})), \
                 patch.object(calendar,"proofs",return_value=({DAY},{DAY:{A,B}})), \
                 patch.object(calendar,"first_record",return_value=None):
                self.assertEqual(json.loads(terms.terms(obj,"22","33").body)["items"],[])

    def test_before_first_empty_and_in_progress_empty_are_distinct(self):
        s=session(mode="daily",term="tap")
        last=NEXT+timedelta(days=1)
        s.dates.append(last)
        s.ctx.update(closed_through=NEXT)
        s.links[NEXT,"22","33"]=s.links[DAY,"22","33"]
        self.proof(set(s.dates),{d:{A,B} for d in s.dates},NEXT)
        record=(NEXT,"22","33","tap","exact","sink",s.links[DAY,"22","33"].facts)
        with patch.object(terms,"words",return_value=([record],{DAY:"ready",NEXT:"ready"})):
            result=json.loads(terms.terms(s,"22","33").body)
        self.assertEqual(result["calendar"]["counts"]["before_first_seen"],1)
        self.assertEqual(result["calendar"]["intraday"],[str(last)])
        live,observed,prior=result["items"]
        self.assertEqual((live["day"],live["status_label"],live["clicks"]),(str(last),"今日盘中暂无",0))
        self.assertEqual(observed["status"],"active")
        self.assertEqual(prior["status"],"before_first_seen")
        self.assertTrue(all(prior[k] is None for k in common.METRICS))
        self.assertTrue(all(r["first_seen_day"]==str(NEXT) for r in result["items"]))

    def test_verified_term_coverage_preserves_unallocated_clicks(self):
        from w12_term_calendar import coverage
        links=session().links
        k=(DAY,"22","33")
        state={DAY:"no_record"}
        self.assertEqual(coverage(links,state,{})[k],"partial")
        self.assertEqual(coverage(links,state,{k:[links[k].facts]})[k],"ready")
        self.assertEqual(coverage(links,{},{k:[links[k].facts]})[k],"missing")

    def test_compare_must_start_from_a_word_in_the_selected_group(self):
        obj=session(mode="compare",term="tap")
        obj.links[DAY,"77","44"]=obj.links[DAY,"22","33"]
        foreign=(DAY,"77","44","tap","exact","sink",obj.links[DAY,"77","44"].facts)
        with patch.object(terms,"words",return_value=([foreign],{DAY:"no_record"})):
            self.assertEqual(json.loads(terms.terms(obj,"22","33").body)["items"],[])


class ArithmeticAndEvidence(TestCase):
    def test_aggregate_divides_once_and_does_not_invent_missing_1d(self):
        one=dict(impressions=10,clicks=2,spend=Decimal(2),orders=1,sales=Decimal(10))
        two=dict(impressions=90,clicks=6,spend=Decimal(2),orders=2,sales=Decimal(30))
        combined=common.total([one,two])
        self.assertEqual((combined["acos"],combined["cpc"],combined["ctr"]),(10,Decimal("0.5"),8))
        partial=common.total([one,dict(two,sales=None,orders=None)])
        for field in ("acos","sales","cvr","orders","roas"):
            self.assertIsNone(partial[field])
        self.assertEqual(partial["clicks"],8)
        self.assertIsNone(common.total([])["spend"])

    def test_bid_fold_only_when_both_events_visible(self):
        s=session()
        event=dict(occurred_at=NOW,source="网页操作",target_label="测试",object_type="keyword",
                   kind="bid",before="0.50",after="0.70")
        data=dict(operations=dict(items=[]),items=[dict(event,event_id=k) for k in ("web","past")],
                  bid_folds=[dict(web_id="web",history_id="past",release_id=RID)])
        rows=detail._timeline_rows(s,data,"bid")
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["raw_log_count"],2)
        self.assertTrue(rows[0]["is_dedup_folded"])
        data["items"].pop()
        self.assertFalse(detail._timeline_rows(s,data,"bid")[0]["is_dedup_folded"])

    def test_targeting_reference_only_for_keywords(self):
        s=session()
        objects=[(51,dict(keyword_text="tap",keyword_id=81,bid="0.52",state="enabled",match_type="exact")),
                 (52,dict(target_id=82,bid="0.35",state="enabled",expression_type="auto",
                          expression=[{"type":"queryBroadRelMatches"}]))]
        cfg=SimpleNamespace(permitted={("22","33")},objects={("22","33"):objects},complete=True)
        with (patch.object(terms,"Configuration",return_value=cfg),
              patch.object(terms,"_target_stats",return_value=({},True)),
              patch("w4_keywords.bids",return_value={"tap":{"cpc":Decimal("1.11")}}) as cache):
            rows=json.loads(terms.targetings(s,"22","33").body)["items"]
        cache.assert_called_once_with(s.db,"STORE",["tap"])
        self.assertEqual(next(i for i in rows if i["kind"]=="关键词")["suggested_bid"],"1.11")
        self.assertIsNone(next(i for i in rows if i["kind"]=="自动投放")["suggested_bid"])

    def test_campaign_order_jump_and_export_scope(self):
        s=session(locate_campaign="22",locate_group="33")
        s.native={DAY:True,NEXT:True}
        rows=[dict(id=str(i),campaign_id=str(i),spend=Decimal(100-i),groups=[dict(group_id="33",name="g")],
                   name="活动",asins=[A],ad_type="SP") for i in range(1,30)]
        with patch.object(settings,"Configuration"),patch.object(settings,"_records",return_value=rows):
            result=json.loads(settings.directory(s).body)
        self.assertEqual(result["page"],2)
        self.assertEqual(result["items"][1]["campaign_id"],"22")
        self.assertTrue(result["query_id"])

    def test_result_token_catches_changed_filters_and_permissions(self):
        s=session(search="tap")
        rows=[dict(name="=formula",campaign_id="22",spend=Decimal("1.50"))]
        pin=json.loads(common.result(s,rows).body)["query_id"]
        s.q=QueryParams(search="tap",export="csv",query_id=pin)
        csv=common.result(s,rows,export=("campaign_id","name")).body.decode("utf8")
        self.assertIn("'=formula",csv)
        for q in (dict(page=2),dict(search="faucet",query_id=pin),dict(export="csv")):
            s.q=QueryParams(q)
            with self.assertRaises(HTTPException) as err:
                common.result(s,rows)
            self.assertEqual(err.exception.status_code,409)
        s.q=QueryParams(search="tap",query_id=pin)
        s.access.auth_version=2
        with self.assertRaises(HTTPException) as err:
            common.result(s,rows)
        self.assertEqual(err.exception.status_code,409)
