"""One authorized day per disclosure. No real PG, provider calls or browser credentials."""
import json
from contextlib import nullcontext
from copy import deepcopy
from datetime import timedelta, timezone
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import test_v6_group_compare as fixture
from test_v6_group_compare import CID,GID,DAY,DAY2,CHILD,OTHER,PROFILE,KEY,SCOPE,RID,NOW,PARENT
from v6_data_routes import public
import v6_focus as focus
import v6_group_attribution as group
from v6_metrics import InvalidEvidence,PT
import v6_mcp_terms as terms
from v6_store import canonical, digest


class Disclosure(TestCase):
    def setUp(self):
        self.case=fixture.GroupCompare()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.exact()
        self.report=dict(ad_type="SP",campaign_id=CID,group_id=GID,release_id=RID,stage="preview",
              start_date=DAY,end_date=DAY2,store_id=SCOPE[0],timezone=PT.key,currency="USD",
              evidence_id=digest("selection"),targeted_as_of=NOW.isoformat(timespec="microseconds"))
        self.rows=self.enterContext(patch("v6_attribution_account.account_rows",
                                          side_effect=AssertionError("must not fetch account rows")))

    def update(self,leg,change):
        record=self.case.products[leg][KEY]
        for i,(at,params,raw,projection) in enumerate(record.pages):
            body=json.loads(raw)
            # The header may repeat across pages. It is never a detail row.
            body["data"]["data"][0].update(direct_orders=10000,direct_sales="9999.00")
            for no,row in enumerate(body["data"]["data"][1:]):
                change(row,i,no)
            record.pages[i]=(at,params,canonical(body).encode(),projection)

    def fill(self):
        self.update("group_roster",lambda row,i,n:row.update(
            direct_sales="0.00",indirect_sales=0,direct_orders="0",indirect_orders=0))
        self.update("group_words",lambda row,i,n:row.update(
            direct_sales="47.43",indirect_sales="12.06",direct_orders=int(not i),indirect_orders=int(bool(i))))

    def read(self,day=DAY,**patches):
        case=self.case
        return group.breakdown(case.db,case.ctx,SCOPE,case.products,case.selected,dict(self.report,**patches),day)

    def test_multi_page_detail_uses_all_rows_but_not_summary_or_search_filter(self):
        self.fill()
        result=self.read()
        self.assertTrue(result["shared"])
        self.assertEqual(result["day"],DAY)
        for k,v in self.report.items():
            self.assertEqual(result[k],v)
        p,t=result["product"],result["terms"]
        self.assertEqual((p["rows"],p["direct_sales"],p["indirect_orders"]),(2,D(0),0))
        self.assertEqual((t["rows"],t["direct_orders"],t["indirect_orders"]),(201,200,1))
        self.assertEqual(t["direct_sales"],D("47.43")*201)
        self.assertEqual(t["indirect_sales"],D("12.06")*201)
        serialized=json.dumps(public(result))
        for token in (CHILD,OTHER,PROFILE,"shower","99999999","record_id","keyword_id"):
            self.assertNotIn(token,serialized)
        self.rows.assert_not_called()

    def test_missing_split_is_not_zero_and_does_not_change_other_side(self):
        self.fill()
        self.update("group_words",lambda r,i,n:r.pop("direct_sales") if i else None)
        result=self.read()
        self.assertEqual(result["product"]["status"],"ready")
        self.assertEqual(result["terms"]["status"],"missing")
        for k in ("direct_sales","indirect_sales","direct_orders","indirect_orders"):
            self.assertIsNone(result["terms"][k])

    def test_group_mismatch_or_inconsistent_detail_refuses_even_when_totals_are_equal(self):
        self.fill()
        old=deepcopy(self.case.products)
        for changes in (dict(ad_group_id="777"),dict(sponsored_type="sb"),dict(campaign_id="4"),
                        dict(direct_orders=20),dict(indirect_sales="0.00"),dict(query="switched")):
            self.case.products=deepcopy(old)
            self.update("group_words",lambda r,i,n:r.update(changes) if i else None)
            with self.assertRaises(InvalidEvidence):
                self.read()
        self.case.products=deepcopy(old)
        self.update("group_roster",lambda r,i,n:r.update(asin=OTHER) if n==0 else None)
        with self.assertRaises(InvalidEvidence):
            self.read()

    def test_unlinked_empty_intraday_or_incomplete_is_not_disclosed(self):
        with self.assertRaises(HTTPException) as ctx:
            self.read(DAY2)
        self.assertEqual(ctx.exception.status_code,409)
        for opts in ({"n":0},{"at":fixture.bounds(DAY)[0]+timedelta(hours=5)},
                     {"values":(98,1,D(0),None,None,None)}):
            self.case.account(True,**opts)
            with self.assertRaises(HTTPException) as ctx:
                self.read()
            self.assertEqual(ctx.exception.status_code,409)
        self.rows.assert_not_called()

    def test_only_pinned_date_and_matching_proof_used_for_mixed_sources(self):
        self.fill()
        case=self.case
        case.account(True,day=DAY2)
        case.account(True,n=1,children=[CHILD],values=(10,2,D("1.23"),0,0,D(0)))
        self.rows.side_effect=None
        self.rows.return_value=[dict(fixture.ad(),direct_sales=0,indirect_sales=0,direct_orders=0,indirect_orders=0)]
        result=self.read()
        self.assertEqual(result["product"]["source"],"account")
        self.assertEqual(result["terms"]["source"],"group")
        args=self.rows.call_args
        self.assertEqual(args.args[1:5],(SCOPE,DAY,CID,GID))
        self.assertEqual(args.args[-1][0],case.products["comparison_batches"][DAY]["capture_id"])
        self.assertTrue(args.kwargs["product"])
        self.assertEqual(len(case.sql),1)
        self.assertEqual(case.sql[0][1],[DAY])
        self.rows.return_value[0]["asin"]="B123456789"
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.rows.return_value=[]
        with self.assertRaises(InvalidEvidence):
            self.read()

    def test_wrong_publication_and_scope_rejected(self):
        for change in (dict(store_id="foreign"),dict(stage="verified"),dict(currency="CAD"),dict(release_id=RID+1),
                       dict(ad_type="ALL"),dict(campaign_id="1"),dict(group_id="99"),dict(targeted_as_of=""),
                       dict(evidence_id=None),dict(timezone="UTC"),dict(start_date=DAY2)):
            with self.assertRaises(InvalidEvidence):
                self.read(**change)


class HTTPContract(TestCase):
    def setUp(self):
        app=FastAPI()
        app.include_router(terms.router)
        self.client=TestClient(app)
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.params=dict(store_id=SCOPE[0],release_id=RID,child_asin=CHILD,ad_type="SP",campaign_id=CID,
            group_id=GID,evidence_id=digest("request"),targeted_as_of=NOW.astimezone(timezone.utc).isoformat(
            timespec="microseconds"),compare_group=1,attribution_date=str(DAY),start_date=str(DAY),end_date=str(DAY2))
        self.db=MagicMock()
        self.db.execute.return_value.fetchone.return_value=(NOW+timedelta(minutes=2),)
        self.connect=self.enterContext(patch.object(terms,"connect",return_value=nullcontext(self.db)))
        self.enterContext(patch.object(terms,"current",return_value={"release_id":RID}))
        self.read=self.enterContext(patch.object(terms,"read",return_value={"ok":True}))

    def url(self,**changes):
        params={k:v for k,v in {**self.params,**changes}.items() if v is not None}
        return self.client.get("/api/v2/ads/product-terms",params=params)

    def test_accept_pinned_product_group_day_in_read_only_snapshot(self):
        r=self.url()
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertEqual(self.read.call_args.kwargs["attribution_date"],DAY)
        self.assertEqual(self.read.call_args.kwargs["through"],NOW)
        self.assertTrue(self.read.call_args.kwargs["compare_group"])
        self.db.execute.assert_any_call("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        self.assertEqual(self.url(attribution_date=None).status_code,200)
        self.assertNotIn("attribution_date",self.read.call_args.kwargs)

    def test_wrong_filters_and_broad_reads_never_reach_disclosure(self):
        for patching in (dict(compare_group=None),dict(terms="ignored"),dict(attribution_date=str(DAY2+timedelta(days=1))),
              dict(attribution_date="0"),dict(attribution_date=[str(DAY),str(DAY)]),dict(ad_type="ALL"),
              dict(targeted_as_of=None),dict(targeted_as_of="latest"),dict(group_id=None),dict(campaign_id=None),
              dict(page=2),dict(evidence_id=None),dict(term_id=digest("term")),dict(detail_date=str(DAY)),
              dict(child_asin="B123456789"),dict(child_asin=None)):
            self.assertIn(self.url(**patching).status_code,(403,422),patching)
        self.assertIn(self.client.get("/api/v2/ads/mcp-terms",params=self.params).status_code,(403,422))
        self.read.assert_not_called()
