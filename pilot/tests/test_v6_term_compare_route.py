"""OpenAPI group comparison through the authenticated app's terms route."""
from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import MagicMock,patch

from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient

import test_v6_native_group_window as base
import v6_ad_routes as ads
import v6_campaigns as campaigns
import v6_focus as focus
from v6_store import digest


PATH="/api/v2/ads/terms"
DAY=base.PRIOR
CID,GID=base.CID,base.GID
QUERY=dict(store_id=base.SHOP,ad_type="SP",campaign_id=CID,ad_group_id=GID,window="7",
           profile_id=base.PROFILE,start_date=str(DAY),end_date=str(DAY),page=1,page_size=25,
           target_type="keyword",search="subset")


class WindowEndpoint(TestCase):
    def setUp(self):
        self.fixture=f=base.NativeWindow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.ctx=f.ctx
        self.params=dict(QUERY,release_id=f.ctx["release_id"])
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.db=MagicMock()
        self.db.transaction.side_effect=lambda:nullcontext()
        self.db.execute.side_effect=self.execute
        self.enterContext(patch.object(ads,"connect",return_value=nullcontext(self.db)))
        self.enterContext(patch.object(ads.v6_context,"current",return_value=f.ctx))
        self.permission=self.enterContext(patch.object(campaigns,"require_focus_group",
                                                       side_effect=self.approve))
        self.query=self.enterContext(patch.object(ads,"select_batches",
            side_effect=lambda *a:{k:v for k,v in f.refs.items() if k[1]==ads.QUERY}))
        self.page=self.enterContext(patch.object(ads,"_terms",return_value={"items":[],"total":0}))
        app=FastAPI()
        app.include_router(ads.router)
        self.client=self.enterContext(TestClient(app))

    def execute(self,sql,args=None):
        if sql.startswith("SET TRANSACTION"):
            self.assertIn("REPEATABLE READ, READ ONLY",sql)
            return None
        return list(self.fixture.execute(sql,args))

    def approve(self,*args,**kwargs):
        self.assertEqual(kwargs,dict(ad_type="SP",campaign_wide=False,return_links=True))
        self.assertEqual(args[2:7],(base.PROFILE,CID,GID,DAY,DAY))
        return base.PROFILE,base.LINKS,{DAY:self.fixture.refs[DAY,ads.PRODUCT,""]}

    def request(self,**opts):
        return self.client.get(PATH,params={**self.params,**opts})

    def test_whole_group_uses_all_shards_even_after_a_no_match_filter(self):
        proofs=set()
        for window in (1,7,14,30):
            self.fixture.w=window
            head=self.request(window=window).json()
            self.assertEqual(head["items"],[])
            self.assertEqual(len(head["evidence"]),1)
            reply=self.request(window=window,evidence_id=head["evidence_id"],compare_group="1")
            self.assertEqual(reply.status_code,200,reply.text)
            self.assertEqual(reply.headers["cache-control"],"no-store")
            compare=reply.json()["comparison"]
            self.assertEqual(compare["window"],window)
            self.assertEqual(compare["attribution"],"openapi_window")
            self.assertEqual(compare["targeted_as_of"],head["window_compare_at"])
            self.assertEqual(compare["evidence_id"],head["evidence_id"])
            self.assertEqual(compare["basis"],"whole_group")
            proofs.add(compare["evidence_id"])
            self.assertEqual(compare["summary"]["sales"]["product"],str(window*2))
            self.assertEqual(compare["summary"]["sales"]["terms"],str(window*2+1))
            self.assertEqual(compare["summary"]["sales"]["difference"],"-1")
            self.assertNotIn(base.WORD,reply.text)
            self.assertNotIn("batch_rows",reply.text)
        self.assertEqual(len(proofs),4)
        self.assertEqual(self.page.call_count,4)

    def test_window_scope_filter_product_or_hidden_shard_changes_invalidate_pin(self):
        head=self.request().json()
        def check(**fields):
            return self.request(compare_group="1",evidence_id=head["evidence_id"],**fields).status_code
        for change in (dict(window=14),dict(search="other"),dict(target_type="target"),dict(page_size=20)):
            self.assertEqual(check(**change),409)
        for ep,k in ((ads.PRODUCT,""),(ads.QUERY,"target")):
            key=DAY,ep,k
            r=self.fixture.refs[key]
            with patch.dict(self.fixture.refs,{key:replace(r,batch_id=digest("new"))}):
                self.assertEqual(check(),409)
        self.permission.side_effect=HTTPException(403)
        self.assertEqual(check(),403)

    def test_missing_scope_duplicate_and_unpinned_comparison_rejected(self):
        for change in ({"compare_group":"on"},{"compare_group":"1"},{"page":2,"compare_group":"1",
                     "evidence_id":digest("x")},{"compare_group":"1","parent_asin":base.CHILD}):
            self.assertEqual(self.request(**change).status_code,422)
        self.assertEqual(self.client.get(PATH,params=[*self.params.items(),
                         ("compare_group","1"),("compare_group","1")]).status_code,422)
        self.permission.assert_not_called()
