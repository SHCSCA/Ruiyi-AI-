"""Check PC endpoints with complete synthetic publication, never live credentials."""
from contextlib import nullcontext
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock,patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

import test_v6_focus_settings as s
import v6_campaign_budget_days as history
import v6_timing_roster as catalog
import v6_focus as focus
from v6_metrics import InvalidEvidence,PT


HISTORY="/api/v2/ads/campaign-budget-days"
ROSTER="/api/v2/ads/timing-roster"
PIN=dict(store_id=s.SHOP,release_id=str(s.RELEASE))
ARGS=dict(PIN,start_date=str(s.PRIOR),end_date=str(s.DAY),ad_type="SP",campaign_id=s.CID,
          profile_id=s.PROFILE,window="7",page="1",parent_asin=s.PARENT,child_asin=s.CHILD)
STAMP=s.STAMP.astimezone(PT).isoformat(timespec="seconds")


class BudgetEndpoints(TestCase):
    def setUp(self):
        self.base=s.Settings()
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.ctx=dict(self.base.ctx,intraday=True)
        self.db=MagicMock()
        self.db.info.dbname="ruiyi"
        self.db.execute.return_value.fetchone.return_value=(s.DAY,)
        self.connect=MagicMock(return_value=nullcontext(self.db))
        for service in (history,catalog):
            self.enterContext(patch.object(service,"current",return_value=self.ctx))
            self.enterContext(patch.object(service,"connect",self.connect))
        self.enterContext(patch.object(catalog,"bound",return_value=s.SCOPE))
        app=FastAPI()
        app.include_router(catalog.router)
        app.include_router(history.router)
        self.client=self.enterContext(TestClient(app))

    def test_duplicate_parameters_unscoped_products_and_groups_never_enter_database(self):
        for path,valid in ((ROSTER,PIN),(HISTORY,ARGS)):
            self.assertTrue(focus.permits(path,QueryParams(valid)))
            for args in (dict(valid,ad_group_id="22"),dict(valid,store_id="other"),
                         dict(valid,release_id="2"),[*valid.items(),("store_id",s.SHOP)]):
                self.assertIn(self.client.get(path,params=args).status_code,(403,422))
        self.assertEqual(self.client.get(HISTORY,params=dict(ARGS,child_asin=s.FOREIGN)).status_code,403)
        self.assertEqual(self.client.get(HISTORY,params=dict(ARGS,window="100")).status_code,422)
        self.connect.assert_not_called()

    def test_daily_product_values_and_budget_receipts_stay_independent(self):
        args=(s.PROFILE,s.CID,s.GID,s.CHILD,"privateSKU",s.PARENT,[s.DAY],1,100,8,
              Decimal("5.00"),2,3,Decimal("20.00"))
        receipt=dict(profile_id=s.PROFILE,endpoint=history.campaigns.PRODUCT,source="response",
                     state="captured",day=str(s.DAY))
        for rejected in (False,True):
            with patch.object(history.directory,"_active",return_value={s.CID:{s.DAY}}), \
                 patch.object(history.ledger,"read",return_value={s.DAY:dict(status="missing",received_at=None,events=[])},
                              side_effect=InvalidEvidence("unsafe") if rejected else None) as log, \
                 patch.object(history.campaigns,"_report_rows",return_value=([args],[],[receipt])) as reports:
                r=self.client.get(HISTORY,params=ARGS)
                self.assertEqual(r.status_code,200,r.text)
                self.assertEqual(r.headers['cache-control'],'no-store')
                self.assertNotIn("privateSKU",r.text)
                self.assertTrue(reports.call_args.kwargs["daily"])
                self.assertEqual(log.call_args.args[-1],{s.DAY})
                today,prior=r.json()["days"]
                self.assertEqual(today["metrics"]["acos"],"25.00")
                self.assertEqual(today["log"]["status"],"unverified" if rejected else "missing")
                self.assertIsNone(prior["metrics"])
                self.assertEqual(prior["log"]["status"],"restricted")
        with patch.object(history.directory,"_active",return_value={}),patch.object(history.ledger,"read") as log:
            self.assertEqual(self.client.get(HISTORY,params=dict(ARGS,page="2")).status_code,422)
            self.assertEqual(self.client.get(HISTORY,params=ARGS).status_code,200)
            log.assert_not_called()

    def test_group_by_template_identity_and_hide_unapproved_activities(self):
        members={k:{(s.GID,"1",s.CHILD)} for k in ("44","45","46")}
        def sample(k,v):
            return dict(template_key=k*64,name="same name",template_type=2,status=1,is_valid=1,timezone=PT.key,
                        start_date="2026-03-10 01:00:00",end_date="2027-03-30 23:59:59",
                        campaign_name="Sample",base_budget=v,daily_budget="1",observed_at=STAMP,
                        serving_status=None,phase="snapshot",uuid="private-marker")
        links={"44":sample("a","20"),"45":sample("b","10"),"46":sample("a","9")}
        with patch.object(catalog,"confirmed",return_value=members), \
             patch.object(catalog.timing,"directory_bindings",return_value=links):
            reply=self.client.get(ROSTER,params=PIN)
            self.assertEqual(reply.status_code,200,reply.text)
            self.assertNotIn("private-marker",reply.text)
            self.assertNotIn(s.PROFILE,reply.text)
            value=reply.json()
            self.assertEqual(value["status"],"ready")
            self.assertIsNone(value["rule_definition"])
            self.assertEqual([len(t["campaigns"]) for t in value["templates"]],[2,1])
            self.assertEqual([r["base_budget"] for r in value["templates"][0]["campaigns"]],["20","9"])
            with patch.dict(links,{"55":sample("c","8")}):
                self.assertEqual(self.client.get(ROSTER,params=PIN).status_code,503)
            with patch.dict(links["44"],name="different name"):
                self.assertEqual(self.client.get(ROSTER,params=PIN).status_code,503)

    def test_missing_roster_does_not_imply_no_schedules(self):
        with patch.object(catalog,"confirmed",return_value={}),patch.object(catalog.timing,"directory_bindings") as read:
            row=self.client.get(ROSTER,params=PIN).json()
            self.assertEqual((row["status"],row["templates"]),("unavailable",[]))
            read.assert_not_called()
        self.db.execute.return_value.fetchone.return_value=(s.PRIOR,)
        with patch.object(catalog,"confirmed",return_value={}) as check:
            self.client.get(ROSTER,params=PIN)
            self.assertEqual(check.call_args.args[-1],s.PRIOR)
        with patch.dict(self.ctx,manifest_sha256="wrong"):
            self.assertEqual(self.client.get(ROSTER,params=PIN).status_code,503)
