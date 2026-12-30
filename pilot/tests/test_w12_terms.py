import csv
from datetime import date,timedelta
from decimal import Decimal
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import patch
from fastapi import HTTPException
from starlette.datastructures import QueryParams
from w4_ads_common import safe,BASE,METRICS
import w4_ads_terms as terms
import w12_term_calendar as calendar
import test_w4_ads as fixtures
from w12_term_scope import project,MASKED,KIND


class Sources(TestCase):
    def test_restricted_asins_keep_amounts_but_not_plaintext_or_target_id(self):
        day=date(2026,12,21)
        rows=[(day,"1",g,word,"exact","B099999998","target","987654",
                dict(impressions=3,clicks=1,cost=Decimal("1.26"),orders=0,sales=0))
              for g,word in (("2","B099999998"),("2","b099999997"),("3","B099999996"))]
        actual=project(rows,lambda value:safe(value,None,set()))
        self.assertEqual(len(actual),2)
        self.assertEqual(actual[0][3:8],(MASKED,"",None,KIND,""))
        self.assertEqual(actual[0][-1]["spend"],Decimal("2.52"))
        self.assertEqual(actual[1][-1]["clicks"],1)
        self.assertNotIn("B099",repr(actual))
        self.assertNotIn("987654",repr(actual))

    def test_never_group_ordinary_keywords_or_non_asin_redactions(self):
        base=(date(2026,12,22),"1","2")
        data=[(*base,word,"",None,kind,"11",dict(cost=1)) for word,kind in
              (("B099999998","keyword"),("x B099999998","target"),("normal","keyword"),
               ("B099999999","target"))]
        rows=project(data,lambda value:safe(value,None,{"B099999999"}))
        self.assertEqual([r[3] for r in rows],["normal","B099999999"])


class TermHistory(TestCase):
    def setUp(self):
        self.s=fixtures.session(mode="daily",term="tap")
        self.s.path="/api/v2/ads/groups/33/terms"
        self.days=[fixtures.DAY+timedelta(days=i) for i in range(5)]
        self.s.dates=self.days
        self.s.ctx.update(closed_through=self.days[-2])
        self.s.links.clear()
        members={fixtures.A,fixtures.B}
        self.first=self.enterContext(patch.object(calendar,"first_record",return_value=self.days[1]))
        self.proof=self.enterContext(patch.object(calendar,"proofs",return_value=(
            set(self.days)-{self.days[2]},{d:members for d in self.days if d!=self.days[3]})))
        self.words=self.enterContext(patch.object(terms,"words",return_value=([],{})))

    def fetch(self,**options):
        self.s.q=QueryParams(dict({"mode":"daily","term":"tap"},**options))
        return terms.terms(self.s,"22","33")

    def test_no_selected_spend_still_has_a_pinned_history_and_filtered_csv(self):
        self.first.return_value=self.days[1]-timedelta(days=14)
        for mode in ("daily","compare_daily"):
            result=json.loads(self.fetch(mode=mode).body)
            self.assertEqual(result["first_seen_day"],str(self.first.return_value))
            self.assertEqual(result["calendar"]["counts"],dict(active=0,before_first_seen=0,
                                                               zero_activity=3,missing_report=2))
            self.assertEqual([x["status_label"] for x in result["items"]],
                             ["今日盘中暂无","归属待核","报表待补采","当日无触发","当日无触发"])
            self.assertTrue(all(Decimal(result["items"][0][k])==0 for k in BASE))
            self.assertTrue(all(result["items"][0][k] is None for k in METRICS if k not in BASE))
            with self.assertRaises(HTTPException) as stale:
                self.fetch(mode=mode,export="csv",day_status="zero_activity",query_id=result["query_id"])
            self.assertEqual(stale.exception.status_code,409)
            selected=json.loads(self.fetch(mode=mode,day_status="missing_report").body)
            self.assertEqual(selected["total"],2)
            exported=self.fetch(mode=mode,day_status="missing_report",query_id=selected["query_id"],export="csv")
            rows=list(csv.DictReader(StringIO(exported.body.decode("utf-8-sig"))))
            self.assertEqual([row["美西业务日"] for row in rows],[x["day"] for x in selected["items"]])
            self.assertEqual([row["状态分类"] for row in rows],["归属待核","报表待补采"])
            self.assertTrue(all(row["first_seen_day"]==str(self.first.return_value) and
                                not row["点击"] and not row["花费（美元）"] for row in rows))

    def test_before_first_is_blank_only_on_verified_dates(self):
        self.first.return_value=self.days[-1]+timedelta(days=1)
        result=json.loads(self.fetch().body)
        self.assertEqual(result["calendar"]["counts"]["before_first_seen"],3)
        self.assertEqual(result["calendar"]["counts"]["missing_report"],2)
        self.assertTrue(all(row[k] is None for row in result["items"] for k in METRICS))
        self.first.return_value=None
        never=json.loads(self.fetch().body)
        self.assertEqual(never["items"],[])
        self.assertIsNone(never["first_seen_day"])
        self.proof.return_value=(set(self.days),{})
        with self.assertRaises(HTTPException) as denied:
            self.fetch()
        self.assertEqual(denied.exception.status_code,403)

    def test_live_native_zero_remains_active_and_masked_ids_never_escape(self):
        today=self.days[-1]
        row=fixtures.session().links[fixtures.DAY,"22","33"]
        self.s.links[today,"22","33"]=row
        self.words.return_value=([(today,"22","33",MASKED,"","B099999998",dict.fromkeys(BASE,0))],{})
        result=json.loads(self.fetch(term=MASKED).body)
        active=result["items"][0]
        self.assertEqual((active["status"],active["status_label"],active["intraday"]),
                         ("active","盘中有触发",True))
        self.assertTrue(active["masked_product"])
        self.assertNotIn("B099999998",str(result))
        with self.assertRaises(HTTPException):
            self.fetch(term="B099999998")
        with self.assertRaises(HTTPException):
            self.fetch(mode="compare",term=MASKED)
