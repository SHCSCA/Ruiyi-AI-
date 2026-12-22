"""The MCP-only group roster must not unlock a store-wide OpenAPI query."""
from unittest import TestCase
from unittest.mock import patch, MagicMock
from datetime import timedelta
from fastapi import HTTPException

from test_v6_execution_routes import CTX, D, SCOPE, SHOP, T
from v6_execution_routes import _attach_native
from v6_metrics import InvalidEvidence, PT


class NativeBoundary(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.ctx=dict(CTX,release_kind="focus",published=T,manifest_sha256="a"*64)
        self.data=dict(store_id=SHOP,release_id=1,stage="preview",timezone=PT.key,
            published_at=T,ad_type="SP",start_date=D,end_date=D,campaign_id="230",group_id="61",
            campaign_access=False,source="lingxing-mcp",items=[{"event_id":"supplement"}])
        self.response=dict(self.data,observed_at=T,source="lingxing-openapi",items=[])
        self.scope=self.enterContext(patch("v6_execution_routes.bound",return_value=SCOPE))
        self.enterContext(patch("v6_focus.independent",return_value=True))
        self.guard=self.enterContext(patch("v6_campaigns.require_focus_group",return_value=SCOPE[2]))
        self.read=self.enterContext(patch("v6_native_operations.read",return_value=self.response))

    def report(self):
        return _attach_native(self.db,self.ctx,SCOPE[2],self.data)

    def test_roster_has_no_implicit_campaign_rights(self):
        self.data["product_scope"]=dict(parent_asin="B0QA000018")
        result=self.report()
        self.guard.assert_called_once_with(self.db,self.ctx,SCOPE[2],"230","61",D,D,ad_type="SP",campaign_wide=False)
        self.assertFalse(self.read.call_args.kwargs["campaign_access"])
        self.assertIs(result["native_operations"],self.response)
        self.assertNotIn("native_operations",self.data)
        self.guard.side_effect=HTTPException(403,"scope denied")
        self.assertIs(self.data,self.report())
        self.read.assert_called_once()

    def test_response_cannot_broaden_or_postdate_the_read(self):
        for field,wrong in (("group_id","62"),("campaign_id","12"),("campaign_access",True),
                            ("source","lingxing-mcp"),("observed_at",T+timedelta(microseconds=1))):
            with self.subTest(field=field):
                self.read.return_value=dict(self.response,**{field:wrong})
                result=self.report()
                self.assertNotIn("native_operations",result)
                self.assertEqual(result["items"],self.data["items"])
                self.assertIn("native_operations_error",result)

    def test_missing_native_day_is_different_from_damaged_evidence(self):
        self.read.return_value=None
        self.assertIs(self.report(),self.data)
        self.read.side_effect=InvalidEvidence("broken")
        self.assertIn("native_operations_error",self.report())
        self.scope.return_value=(SHOP,1,"123")
        self.read.reset_mock()
        self.assertIn("native_operations_error",self.report())
        self.read.assert_not_called()
