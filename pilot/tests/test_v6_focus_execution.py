"""A mixed campaign can only display the requested verified group's evidence."""
from datetime import date
from unittest import TestCase
from unittest.mock import MagicMock,patch
from fastapi import HTTPException
from fastapi.testclient import TestClient
from fastapi import FastAPI
from contextlib import nullcontext
import v6_campaigns as campaigns
import v6_execution_routes as ex
import v6_operation_view as operations
import v6_focus as focus
from v6_metrics import InvalidEvidence
from test_v6_execution_routes import D, CTX, SCOPE, PARAMS, PATH, source, bid, sample


class RestrictedExecution(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(ex,"connect",return_value=nullcontext(self.db)))
        self.enterContext(patch.object(ex,"current",return_value=CTX))
        self.app=FastAPI()
        self.app.include_router(ex.router)
        self.client=TestClient(self.app)
        self.q=dict(PARAMS,campaign_id="230",group_id="61",ad_type="SP",start_date=str(D),end_date=str(D))
        self.guard=self.enterContext(patch.object(campaigns,"require_focus_group",return_value=SCOPE[2]))
        self.main=self.enterContext(patch.object(ex,"read",side_effect=lambda *args,**kwargs:dict(start_date=D,end_date=D,
            store_id=SCOPE[0],ad_type="SP",campaign_id="230",group_id="61",status="ready",total=1,
            items=[dict(group_id="61",campaign_name="demo B0ZZZZZZZZ")],captures=500,verified_captures=40)))
        self.supplement=self.enterContext(patch.object(operations,"attach",side_effect=lambda db,ctx,base,p:base))
        self.tpl=self.enterContext(patch("v6_focus_timing.read",return_value=dict(day=str(D),timezone=ex.PT.key,ad_type="SP",
            group_id="61",campaign_id="230",basis="campaign_snapshot",observations=[],status="no_record")))

    def test_valid_group_in_mixed_campaign_requalifies_and_cannot_access_budget_or_templates(self):
        self.guard.side_effect=[HTTPException(403),SCOPE[2]]
        result=self.client.get(PATH,params=self.q)
        self.assertEqual(result.status_code,200)
        self.assertEqual([c.kwargs["campaign_wide"] for c in self.guard.call_args_list],[True,False])
        self.assertEqual(self.guard.call_args_list[0].args,self.guard.call_args_list[1].args)
        self.assertFalse(result.json()["campaign_access"])
        self.assertFalse(self.main.call_args.kwargs["campaign_access"])
        self.assertFalse(self.supplement.call_args.args[2]["campaign_access"])
        self.tpl.assert_not_called()
        for term in ("B0ZZZZZZZZ","captures","timing_observations"):
            self.assertNotIn(term,result.text)

    def test_unproved_group_cannot_retrieve_anything(self):
        self.guard.side_effect=HTTPException(403)
        self.assertEqual(self.client.get(PATH,params=self.q).status_code,403)
        self.assertEqual(self.client.get(PATH,params=dict(self.q,campaign_access="true")).status_code,422)
        self.main.assert_not_called()
        self.supplement.assert_not_called()
        self.tpl.assert_not_called()

    def test_product_origin_survives_narrower_access_and_cannot_mix_parent_and_child(self):
        product=dict(parent_asin="B0QA000018",child_asin="B0QA000014",category="ALL")
        with patch.object(focus,"independent",return_value=True):
            self.guard.side_effect=[HTTPException(403),SCOPE[2]]
            res=self.client.get(PATH,params=dict(self.q,**product))
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.json()["product_scope"],product)
            self.assertFalse(res.json()["campaign_access"])
            self.assertEqual([c.kwargs["product"] for c in self.guard.call_args_list],[product,product])
            self.guard.reset_mock()
            self.main.reset_mock()
            for bad in (dict(product,parent_asin="B0QA000032"),dict(product,child_asin="B0ZZZZZZZZ"),
                        dict(category="ALL"),dict(parent_asin="")):
                self.assertEqual(self.client.get(PATH,params=dict(self.q,**bad)).status_code,403)
            self.main.assert_not_called()
            self.guard.assert_not_called()

    def test_direct_product_recheck_passes_exact_child_and_category_into_link_proof(self):
        product=dict(parent_asin="B0QA000018",child_asin="B0QA000014",category="faucet")
        with patch.object(focus,"independent",return_value=True):
            self.guard.side_effect=HTTPException(403)
            self.assertEqual(self.client.get(PATH,params=dict(self.q,**product)).status_code,403)
            self.main.assert_not_called()
            self.assertEqual(self.guard.call_count,2)

    def test_daily_template_must_match_request_even_when_authorized(self):
        good=self.client.get(PATH,params=self.q).json()
        self.assertTrue(good["campaign_access"])
        self.assertEqual(good["timing_observations"]["day"],str(D))
        self.assertNotIn("B0ZZZZZZZZ",str(good))
        self.tpl.return_value["group_id"]="72"
        other=self.client.get(PATH,params=self.q).json()
        self.assertNotIn("timing_observations",other)
        self.assertEqual(other["timing_error"],"invalid_timing_receipt")
        self.assertEqual(other["items"],good["items"])
        self.tpl.side_effect=InvalidEvidence("bad_receipt")
        unavailable=self.client.get(PATH,params=self.q).json()
        self.assertEqual(unavailable["items"],good["items"])
        self.assertNotIn("timing_observations",unavailable)
        self.tpl.reset_mock()
        self.assertEqual(ex._attach_timing(self.db,CTX,SCOPE[2],dict(start_date=D,end_date=date(2026,12,15),
             campaign_access=True,ad_type="SP",campaign_id="230",group_id="61")).get("timing_observations"),None)
        self.tpl.assert_not_called()

    def test_strict_group_loader_never_relabels_campaign_or_another_groups_rows(self):
        rows=[dict(day=str(D),ad_type="SP",campaign_id="230",group_id=g,object_type=o,kind=k)
              for g,o,k in [(None,"campaign","budget"),("61","keyword","bid"),("62","keyword","bid"),
                           ("61","campaign","budget"),("61","keyword","budget"),("61","other","bid")]]
        self.assertEqual(ex._select(rows,D,D,'SP','230','61',campaign_access=False),[rows[1]])
        self.assertIn('%(campaign_access)s::bool',ex._CATALOG)
        self.assertLess(ex._CATALOG.index('%(campaign_access)s::bool'),ex._CATALOG.index('LIMIT %(limit)s'))
