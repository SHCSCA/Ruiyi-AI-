"""One campaign's optional, read-only fields from both existing SP paths."""
from copy import deepcopy
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import test_v6_focus_day_budget as budgets
import test_v6_focus_timing as hourly
import v6_campaign_facts as facts
from v6_metrics import bounds
from v6_store import canonical


START="2026-11-09"
STAMP="2026-12-20 23:02:10"
SEGMENT=dict(audienceId="823409834509834530",audienceSegmentType="BEHAVIOR_DYNAMIC",
             label="private segment")
ENTRY=dict(shopperCohortType="AUDIENCE_SEGMENT",percentage=20,
           audienceSegments=[SEGMENT],remark="private text")
BID=dict(strategy="manual",shopperCohortBidding=[ENTRY],adjustments=[])
EXPECTED=dict(type="AUDIENCE_SEGMENT",percentage="20",segments=["BEHAVIOR_DYNAMIC"])


class CampaignFacts(TestCase):
    def test_settings_and_day_budget_expose_same_verified_projection_and_pin(self):
        case=budgets.Budget()
        self.addCleanup(case.doCleanups)
        case.setUp()
        row=case.db.data[48][0]
        row.update(start_date=START+" 00:00:00",end_date="",lastOverBudgetAt=STAMP,
                   last_over_budget_at="1999-01-01 00:00:00",bidding=canonical(BID))
        expected=dict(start_date=START,end_date=None,last_over_budget_at=STAMP,
                      audience_adjustments=[EXPECTED])
        with patch.object(case.db,"execute",case.original):
            old=case.db.payload()
        self.assertEqual(old["campaign"]["campaign_facts"],expected)
        self.assertEqual(old["campaign"]["placement_adjustments"],[])
        self.assertNotIn("campaign_facts",old["group"])
        snap=case.read()
        self.assertEqual(snap["campaign_facts"],expected)
        self.assertEqual(snap["strategy"],"manual")
        self.assertIsNone(snap["rule_definition"])
        for secret in (SEGMENT["audienceId"],"private","audienceId","profile_id","remark"):
            for data in (old["campaign"],snap):
                self.assertNotIn(secret,canonical(data))
        row["bidding"]=dict(BID,shopperCohortBidding=[])
        self.assertEqual(case.read()["campaign_facts"]["audience_adjustments"],[])
        with patch.object(case.db,"execute",case.original):
            self.assertEqual(case.db.get(evidence_id=old["evidence_id"]).status_code,409)
        row["bidding"]=dict(strategy="unknown_private_code",shopperCohortBidding=["invalid"])
        snap=case.read()
        self.assertIsNone(snap["campaign_facts"]["audience_adjustments"])
        self.assertIsNone(snap["strategy"])
        self.assertEqual(snap["daily_budget"],"21.051")
        case.db.data[50][1].update(asin=budgets.fixture.FOREIGN,ad_group_id=777)
        self.assertIsNone(case.read())
        with patch.object(case.db,"execute",case.original):
            self.assertIsNone(case.db.payload()["campaign"])

    def test_pinned_hourly_report_keeps_signed_balance_and_actual_flag(self):
        case=hourly.Timing()
        self.addCleanup(case.doCleanups)
        case.setUp()
        lo,hi=bounds(hourly.DAY)
        bidding=dict(BID,shopperCohortBidding=[dict(ENTRY,percentage=Decimal("20.0"))])
        balance=dict(spends="1.72",surplus_budget=Decimal("-0.72"),is_over_budget=True,
                     note="private financial note")
        raw=dict(hourly.FIELDS,bidding=bidding,start_date=START,end_date="2037-10-30",
                 surplus_budget=balance,spends="66.98",last_over_budget_at="2026-12-14 23:02:10")
        saved=deepcopy(raw)
        later=dict(raw,surplus_budget=dict(spends="0.00",surplus_budget=0,is_over_budget=False))
        runs=[hourly.round_rows(lo,fields=raw),hourly.round_rows(lo+hourly.H,fields=later)]
        self.assertNotIn("campaign_facts",case.read(*runs)["observations"][0])
        with patch.dict(hourly.CTX,dict(release_kind="focus",published=hi)):
            output=case.read(*runs,now=hi)
        second,first=output["observations"]
        self.assertEqual(first["campaign_facts"],
            dict(start_date=START,end_date="2037-10-30",last_over_budget_at="2026-12-14 23:02:10",
                 strategy="manual",snapshot_spend="1.72",remaining_budget="-0.72",over_budget=True,
                 audience_adjustments=[dict(EXPECTED,percentage="20.0")]))
        self.assertEqual(first["daily_budget"],"10.00")
        self.assertEqual(first["placements"]["business"],"5")
        self.assertNotEqual(first["templates"][0]["start_date"][:10],START)
        other=second["campaign_facts"]
        self.assertEqual((other["snapshot_spend"],other["remaining_budget"]),("0.00","0"))
        self.assertIs(other["over_budget"],False)
        self.assertEqual(saved,raw)
        for forbidden in (SEGMENT["audienceId"],"private financial note","66.98","audienceId"):
            self.assertNotIn(forbidden,canonical(output))
        for path in ("{bidding,shopperCohortBidding}","{bidding,strategy}",
                     "{surplus_budget,spends}","{surplus_budget,surplus_budget}",
                     "{surplus_budget,is_over_budget}","'last_over_budget_at'"):
            self.assertIn(path,hourly.view._OBSERVATIONS)

    def test_invalid_or_unknown_audience_data_can_never_look_like_an_empty_list(self):
        def extract(rows):
            return facts.project({},dict(shopperCohortBidding=rows))["audience_adjustments"]
        self.assertEqual(extract([]),[])
        self.assertEqual(extract([ENTRY,dict(ENTRY,percentage=0)]),
                         [EXPECTED,dict(EXPECTED,percentage="0")])
        self.assertIsNone(facts.project({}, {})["audience_adjustments"])
        for rows in (None,False,{},"[]",[ENTRY,None],[ENTRY]*65,[dict(ENTRY,shopperCohortType="unknown")],
                     [dict(ENTRY,audienceSegments=[])],[dict(ENTRY,audienceSegments=SEGMENT)],
                     [dict(ENTRY,audienceSegments=[None])],
                     [ENTRY,dict(ENTRY,audienceSegments=[dict(SEGMENT,audienceSegmentType="private")])]):
            with self.subTest(rows=type(rows)):
                self.assertIsNone(extract(rows))
        for value in (True,None,-1,"1e2","20.0%","20.0 ","1234567890",0.35,[],{},Decimal("NaN")):
            with self.subTest(value=value):
                self.assertIsNone(extract([dict(ENTRY,percentage=value)]))

    def test_unknown_time_financial_fields_and_free_text_never_infer_a_result(self):
        data=dict(start_date="2026-02-29",end_date="2026-10-10 25:00:00",
                  last_over_budget_at=STAMP+"-08:00",lastOverBudgetAt=STAMP,
                  surplus_budget=dict(spends="-1",surplus_budget="+1",is_over_budget=1),
                  daily_budget="10.00",spends="20.00")
        self.assertTrue(all(x is None for x in
                            facts.project(data,dict(strategy="private-code"),hourly=True).values()))
        for raw in (None,True,100,"{}",[],{"spends":None}):
            result=facts.project(dict(data,surplus_budget=raw),None,hourly=True)
            self.assertIsNone(result["remaining_budget"])
            self.assertIsNone(result["over_budget"])
            self.assertIsNone(result["snapshot_spend"])
        unchanged=facts.project(dict(data,surplus_budget={"surplus_budget":"-0.72"}),{},hourly=True)
        self.assertEqual(unchanged["remaining_budget"],"-0.72")
        self.assertIsNone(unchanged["over_budget"])
        self.assertIsNone(unchanged["snapshot_spend"])
