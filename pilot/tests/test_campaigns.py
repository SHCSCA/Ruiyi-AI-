"""Verify campaign grain, dated budgets and safe reporting of incomplete facts."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from test_assemble_reconciliation import SID, SPEC, source
from w7_legacy_http import app
from assemble_reconciliation import PACIFIC
from campaign_evidence import DATA_ENV, build
from lingxing_sources_probe import sb_rows
from reconcile_30d import ScopeError

API = "/api/v1/ads/campaigns"
PROFILE = 9000000000000013
SP = 7654321
VIDEO = 800000000000137254
END = datetime(2026,11,29).date()
NOW = datetime(2026,11,30,16,tzinfo=PACIFIC)


class CampaignTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.captures = self.root / "captures"
        self.captures.mkdir()
        self.output = self.root / "current.json"
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ,{DATA_ENV:str(self.output)}))
        self.enterContext(patch("campaign_routes.previous_business_day",return_value=END))
        self.prior = END - timedelta(days=1)
        self.params = {"start_date":str(self.prior),"end_date":str(END)}

    def capture(self, day, sources, path=None, *, sid=SID):
        data = {"purpose":"source_probe","marketplace":"US","currency":"USD","timezone":PACIFIC.key,
                "report_date":str(day),"sid":sid,"sources":sources}
        path = path or self.captures / f"lingxing-sources-{day}.json"
        path.write_text(json.dumps(data),encoding="utf-8")
        return path

    def settings(self, when, *, sp="25", sb="40"):
        time = {"collected_from":f"{when}T11:00:00-08:00","collected_to":f"{when}T11:01:00-08:00"}
        def row(campaign, name, state, budget):
            return {"profile_id":PROFILE,"campaign_id":campaign,"name":name,"state":state,
                    "budget_type":"daily","budget":budget,"daily_budget":budget}
        ids = {"profile_id":PROFILE,"campaign_id":VIDEO,"ad_group_id":7}
        creative = [{**ids,"ad_creative_id":1,"ad_type":"SBV","creative_type":"VIDEO"},
                    {**ids,"ad_creative_id":2,"ad_type":"SB","creative_type":"PRODUCT_COLLECTION"}]
        return {"sp_campaign_settings":source([row(SP,"Search core","enabled",sp)],
                                              **time,budget_time_basis="current_query_interval"),
                "sb_campaign_settings":source([row(VIDEO,"Video core","paused",sb)],
                                              **time,budget_time_basis="current_query_interval"),
                "sb_creative_settings":source(creative,**time,creative_time_basis="current_query_interval")}

    def seed(self, *, unknown=False, legacy=False):
        for day, sp, video, others in ((self.prior,("10","20",1),("3","30",1),("5","40",2)),
                                      (END,("20","80",None),("7","70",2),("13","50",3))):
            def row(campaign, values):
                return dict(profile_id=PROFILE,campaign_id=campaign,report_date=str(day),
                            **dict(zip(("spend","ad_sales","ad_orders"),values)))
            creatives = [dict(row(VIDEO,video),ad_group_id=7,ad_creative_id=1),
                         dict(row(VIDEO,others),ad_group_id=7,ad_creative_id=2)]
            if unknown and day == END:
                creatives.append(dict(row(VIDEO,("1","2",1)),ad_group_id=7,ad_creative_id=3))
            brand = row(VIDEO,("20","120",5))
            if legacy:
                brand.pop("profile_id")
            settings = self.settings(str(END)) if day == END else {}
            self.capture(day,{"sp_campaigns":source([row(SP,sp)]),"sb_campaigns":source([brand]),
                              "sb_creative_daily":source(creatives),**settings})
        return self.capture(END,self.settings("2026-11-30",sp="50",sb="80"),self.root/"latest.json")

    def publish(self, *extra):
        evidence = build(SPEC,self.captures,extra,now=NOW)
        self.output.write_text(evidence.model_dump_json(),encoding="utf-8")
        return evidence

    def test_window_uses_video_only_and_yesterday_rate_uses_same_day_whole_brand_budget(self):
        self.assertEqual(self.client.get("/campaigns").status_code,200)
        self.assertEqual(self.client.get(API).json(),{"status":"awaiting_data","items":[]})
        self.publish(self.seed())
        response = self.client.get(API,params=self.params)
        self.assertEqual(response.headers["cache-control"],"no-store")
        data = response.json()
        self.assertEqual(data["source_covered_days"],{"SP":2,"SB":2,"SBV":2})
        sp, video = data["items"]
        self.assertEqual((sp["spend"],sp["ad_sales"],sp["acos_pct"],sp["roas"]),("30.0000","100.0000","30.00","3.33"))
        self.assertEqual((sp["ad_orders"],sp["observed"]["ad_orders"],sp["covered_days"]["ad_orders"]),(None,1,1))
        self.assertEqual((sp["settings"]["daily_budget"],sp["yesterday_budget"],sp["yesterday_budget_utilization_pct"]),
                         ("50.0000","25.0000","80.00"))
        self.assertEqual((video["campaign_id"],video["ad_type"],video["settings"]["state"]),(str(VIDEO),"SBV","paused"))
        self.assertEqual((video["spend"],video["ad_sales"],video["acos_pct"],video["ad_orders"],video["roas"]),
                         ("10.0000","100.0000","10.00",3,"10.00"))
        self.assertEqual((video["settings"]["daily_budget"],video["yesterday_spend"],video["yesterday_budget"],
                          video["yesterday_budget_utilization_pct"],video["budget_spend_basis"]),
                         ("80.0000","20.0000","40.0000","50.00","whole_brand_campaign"))
        self.assertTrue(video["provisional"])
        self.assertEqual(self.client.get(API,params={**self.params,"ad_type":"SBV","search":"Video"}).json()["items"],[video])
        whole_brand, = self.client.get(API,params={**self.params,"ad_type":"SB"}).json()["items"]
        self.assertEqual((whole_brand["ad_type"],whole_brand["spend"],whole_brand["ad_sales"],whole_brand["ad_orders"],
                          whole_brand["roas"]),("SB","40.0000","240.0000",10,"6.00"))
        self.assertEqual(self.client.get(API,params={**self.params,"page_size":1,"page":2}).json()["items"],[video])
        self.assertEqual(self.client.get(API,params={"store_id":"OTHER"}).json()["status"],"store_unavailable")
        self.assertEqual(self.client.get(API,params={"start_date":str(END)}).status_code,422)
        self.assertEqual(self.client.get(API,params={**self.params,"end_date":"2026-11-30"}).json()["status"],"range_unavailable")

    def test_units_are_independent_of_orders_and_legacy_evidence_stays_unknown(self):
        latest = self.seed()
        for day, quantity in ((self.prior,2),(END,5)):
            path = self.captures / f"lingxing-sources-{day}.json"
            capture = json.loads(path.read_text(encoding="utf-8"))
            capture["sources"]["sp_campaigns"]["records"][0]["ad_units"] = quantity
            path.write_text(json.dumps(capture),encoding="utf-8")
        self.publish(latest)
        data = self.client.get(API,params={**self.params,"metric_mode":"units"}).json()
        self.assertEqual(data["metric_mode"],"units")
        sp, video = data["items"]
        self.assertEqual((sp["ad_orders"],sp["ad_units"],sp["covered_days"]["ad_units"]),(None,7,2))
        self.assertEqual((video["ad_orders"],video["ad_units"],video["covered_days"]["ad_units"]),(3,None,0))

    def test_unclassified_creative_and_budget_conflict_leave_partial_and_legacy_spend_unknown(self):
        latest = self.seed(unknown=True,legacy=True)
        conflict = self.settings(str(END),sb="60")
        for node in conflict.values():
            node["collected_to"] = f"{END}T12:00:00-08:00"
        newer = self.capture(END,conflict,self.root/"changed.json")
        self.publish(latest,newer)
        data = self.client.get(API,params={**self.params,"ad_type":"SBV"}).json()
        video, = data["items"]
        self.assertEqual(data["unclassified_creative_rows"],1)
        self.assertEqual((video["spend"],video["observed"]["spend"],video["covered_days"]["spend"],video["acos_pct"]),
                         (None,"3.0000",1,None))
        self.assertIsNone(video["roas"])
        self.assertEqual((video["settings"]["daily_budget"],video["yesterday_budget"],video["yesterday_spend"],
                          video["yesterday_budget_utilization_pct"]),("80.0000",None,None,None))

    def test_manual_collection_is_recognized_but_zero_id_stays_unclassified(self):
        self.seed()
        path = self.captures / f"lingxing-sources-{END}.json"
        capture = json.loads(path.read_text(encoding="utf-8"))
        settings = capture["sources"]["sb_creative_settings"]["records"]
        settings[1].update(creative_type="MANUAL_COLLECTION",ad_type=None)
        node = capture["sources"]["sb_creative_daily"]
        node["records"].append({**node["records"][0],"ad_creative_id":None})
        node["source_rows"] += 1
        path.write_text(json.dumps(capture),encoding="utf-8")
        self.publish()
        date = {"start_date":str(END),"end_date":str(END)}
        video = self.client.get(API,params={**date,"ad_type":"SBV"}).json()
        self.assertEqual(video["unclassified_creative_rows"],1)
        self.assertIsNone(video["items"][0]["spend"])
        brand = self.client.get(API,params={**date,"ad_type":"SB"}).json()
        self.assertEqual((brand["items"][0]["spend"],brand["items"][0]["ad_sales"]),("20.0000","120.0000"))

    def test_capture_refuses_cross_store_and_keeps_brand_profile_when_provided(self):
        self.seed()
        foreign = self.capture(END,self.settings(str(END)),self.root/"other.json",sid=SID+1)
        with self.assertRaisesRegex(ScopeError,"sid 不一致"):
            self.publish(foreign)
        rows,_ = sb_rows([{"report_date":str(END),"profile_id":PROFILE,"campaign_id":VIDEO,"cost":"7","sales":"20"}],
                         str(END),"sb_campaigns")
        self.assertEqual((rows[0]["profile_id"],rows[0]["campaign_id"]),(PROFILE,VIDEO))
