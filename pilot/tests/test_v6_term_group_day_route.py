"""Pinned source-group pages on the authenticated product-terms HTTP route.

Use the existing synthetic term receipts. Exercise the real product and term
signatures, Pacific date filters, auth and scope middleware with no live I/O.
"""
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import pilot_auth
import test_v6_mcp_terms as fixture
import test_v6_product_terms as listing
import v6_ad_routes as ads
import v6_app
import v6_focus as focus
import v6_mcp_terms as terms
import v6_product_terms as product
import v6_term_group_day as groups
from v6_group_compare import _side
from v6_metrics import InvalidEvidence, bounds
from v6_release import manifest_hash
from v6_store import digest


FIRST, LAST = fixture.FIRST, fixture.LAST
D = timedelta(days=1)
SHOP, SID, PROFILE = fixture.SCOPE
PATH = listing.PATH
VERSION = focus.MIN_RELEASE+12
PARENT, FOREIGN = sorted(focus.PARENTS)[:2]
CHILD, SIBLING = sorted(focus.members(PARENT))[:2]
RECEIVED = bounds(LAST)[1]+timedelta(minutes=1)
CUTOFF = RECEIVED+timedelta(minutes=15,microseconds=123456)
ORIGIN = "https://offline.example.test"


class TermGroupDayRoute(TestCase):
    def setUp(self):
        # Select the historical V6 router at assembly. Keep the four-parent
        # scope and the real authentication middleware on every request.
        app = FastAPI()
        app.middleware("http")(pilot_auth.authentication)
        v6_app.mount(app,lambda:None)
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(pilot_auth,"configured",return_value=True))
        self.account = pilot_auth.Principal("test.viewer","viewer","a"*48)
        self.enterContext(patch.object(pilot_auth,"request_principal",side_effect=lambda req:self.account))
        self.args = dict(store_id=SHOP,release_id=VERSION,child_asin=CHILD,ad_type="SP",
                         start_date=str(FIRST),end_date=str(LAST),page=1,page_size=25,
                         search="Raw",match_type="BROAD",shared="SHARED",targeted_as_of="latest")
        self.ctx = dict(store_id=SHOP,sid=SID,stage="preview",release_kind="focus",
                        release_id=VERSION,published=RECEIVED,scope_id=focus.data_scope(SID),
                        first=FIRST,last=LAST,batches={d:digest(str(d)) for d in (FIRST,LAST)})
        self.ctx["manifest_sha256"] = manifest_hash("preview",SHOP,self.ctx["scope_id"],self.ctx["batches"])
        self.db = fixture.database([fixture.receipt(FIRST),fixture.receipt(LAST)])
        ordinary = self.db.execute.side_effect
        def query(sql,args=None):
            if sql=="SELECT transaction_timestamp()":
                return SimpleNamespace(fetchone=lambda:(CUTOFF,))
            if "JOIN lx_source.term_item" in sql and "w(day,bid,cid,gid)" in sql:
                return [(FIRST,1),(LAST,1)]
            return ordinary(sql,args)
        self.db.execute.side_effect = query
        self.connect = self.enterContext(patch.object(terms,"connect",return_value=nullcontext(self.db)))
        self.current = self.enterContext(patch.object(terms,"current",return_value=self.ctx))
        self.links = {(d,"90","91"):([CHILD,SIBLING],[CHILD]) for d in (FIRST,LAST)}
        self.refs = {d:ads.Batch(d,ads.PRODUCT,"","captured",digest(f"product:{d}"),digest("scope"),
                                 source="response",received_at=RECEIVED,first_received_at=RECEIVED,rows=2)
                     for d in (FIRST,LAST)}
        self.members = self.enterContext(patch.object(product,"focus_links",return_value=(self.links,self.refs,{})))
        self.extend = self.enterContext(patch("v6_group_sources.extend",return_value={}))
        self.enterContext(patch("v6_group_sources.choose",return_value={}))
        self.enterContext(patch("v6_native_terms.build",return_value=({},[],{})))
        self.enterContext(patch.object(product,"_listing",return_value=listing.listing()))
        self.implementation = groups.read
        self.reader = self.enterContext(patch.object(groups,"read",side_effect=self.sources))
        def money(db,ctx,scope,products,day,links,through):
            self.assertEqual(through,CUTOFF)
            return {key:_side(day,"openapi",RECEIVED,2,1,(4,1,Decimal("1.10"),0,0,Decimal("0.00")))
                    for key in links}
        self.product_rows = self.enterContext(patch.object(groups,"_products",side_effect=money))
        self.enterContext(patch.object(groups,"_terms",return_value={}))
        self.client = self.enterContext(TestClient(app,base_url=ORIGIN))

    def sources(self, db, ctx, scope, products, selected, report, day, page):
        self.assertIs(db,self.db)
        self.assertIs(ctx,self.ctx)
        self.assertEqual(scope,fixture.SCOPE)
        self.assertIn(day,(FIRST,LAST))
        self.assertEqual(products["comparison_batches"],{})
        self.assertEqual(set(products["common_terms"]),{FIRST,LAST})
        self.assertEqual(set(selected),{FIRST,LAST})
        self.assertEqual(report["targeted_as_of"],CUTOFF.isoformat(timespec="microseconds"))
        self.assertEqual(report["page"],1)
        self.assertEqual(report["evidence_id"],self.pin["evidence_id"])
        self.assertIsNone(report["campaign_id"])
        self.assertIsNone(report["group_id"])
        return self.implementation(db,ctx,scope,products,selected,report,day,page)

    def get(self, query):
        response = self.client.get(PATH,params=query)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"no-store")
        self.assertNotIn(PROFILE,response.text)
        self.assertNotIn(SIBLING,response.text)
        return response.json()

    def root(self, **change):
        data = self.get({**self.args,**change})
        self.assertNotIn("group_day",data)
        self.assertEqual(data["targeted_as_of"],CUTOFF.isoformat(timespec="microseconds"))
        self.pin = dict(self.args,**change)
        self.pin.update(evidence_id=data["evidence_id"],targeted_as_of=data["targeted_as_of"])
        return data

    def pinned(self, **change):
        return {**self.pin,"source_groups_day":str(FIRST),"source_groups_page":1,**change}

    def reject(self, query, status):
        response = self.client.get(PATH,params=query)
        self.assertIn(response.status_code,status if isinstance(status,tuple) else (status,),response.text)
        self.assertNotIn('"group_day"',response.text)
        self.assertNotIn(PROFILE,response.text)
        self.assertNotIn("private-marker",response.text)

    def test_paged_group_rows_do_not_replace_or_repage_the_filtered_product_list(self):
        for i in range(20):
            self.links[FIRST,"90",str(200+i)] = ([CHILD],[CHILD])
        ordinary = self.root(category="faucet",spend_min="0.10",include_partial="true")
        self.reader.assert_not_called()
        for d,p in ((FIRST,1),(FIRST,2),(LAST,1),(FIRST,3)):
            data = self.get(self.pinned(source_groups_day=str(d),source_groups_page=p))
            detail = data.pop("group_day")
            self.assertEqual((detail["day"],detail["page"],detail["page_size"]),(str(d),p,20))
            for key in ("store_id","stage","evidence_id","targeted_as_of","start_date","end_date",
                        "ad_type","currency","timezone","release_id","attribution"):
                self.assertEqual(detail[key],ordinary[key],key)
            self.assertEqual(detail["basis"],"whole_group")
            ids = sorted(g for day,_,g in self.links if day==d)
            self.assertEqual(detail["total"],len(ids))
            self.assertEqual([r["group_id"] for r in detail["items"]],ids[(p-1)*20:p*20])
            for row in detail["items"]:
                self.assertEqual(row["product"]["values"]["cost"],"1.10")
                self.assertEqual(row["terms"]["status"],"missing")
                self.assertIsNone(row["terms"]["values"])
            self.assertEqual(data,ordinary)
            db,ctx,scope,products,selected,report,day,num = self.reader.call_args.args
            self.assertEqual((day,num,report["search"]),(d,p,"Raw"))
            opts = products["product"]
            self.assertEqual((opts["child_asin"],opts["category"],opts["match_type"],opts["shared"]),
                             (CHILD,"faucet","BROAD","SHARED"))
            self.assertEqual(str(opts["spend_min"]),"0.10")
            self.assertTrue(opts["include_partial"])
            self.assertEqual(self.extend.call_args.kwargs["through"],CUTOFF)
            self.current.assert_called_with(self.db,SHOP,release_id=VERSION)
        self.assertEqual(self.reader.call_count,4)
        self.assertEqual(self.product_rows.call_count,3)
        self.db.execute.assert_any_call("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        self.assertEqual(self.get(self.pin),ordinary)

    def test_parent_and_child_lists_have_distinct_pins_including_cutoff_and_filter(self):
        self.root()
        old = self.pinned()
        family = {k:v for k,v in self.args.items() if k!="child_asin"}
        family["parent_asin"] = PARENT
        self.args=family
        self.root()
        self.assertNotEqual(old["evidence_id"],self.pin["evidence_id"])
        self.reject(self.pinned(evidence_id=old["evidence_id"]),409)
        self.get(self.pinned())
        opts = self.reader.call_args.args[3]["product"]
        self.assertEqual((opts["parent_asin"],opts["child_asin"]),(PARENT,None))
        self.reader.reset_mock()
        for change in (dict(search="different"),dict(category="shower"),dict(shared="SINGLE"),
                       dict(search_mode="exact"),dict(page_size=9),dict(clicks_min="0"),
                       dict(include_partial="true"),dict(traffic="CLICKS_NO_ORDERS"),
                       dict(match_type="EXACT"),dict(child_asin=CHILD),
                       dict(targeted_as_of=(CUTOFF-timedelta(microseconds=1)).isoformat())):
            with self.subTest(change=change):
                self.reject(self.pinned(**change),409)
        self.reader.assert_not_called()

    def test_ambiguous_noncanonical_or_outside_group_requests_are_rejected_before_disclosure(self):
        self.root()
        query=self.pinned()
        for key in ("source_groups_day","source_groups_page","targeted_as_of","ad_type",
                    "evidence_id","release_id","child_asin"):
            self.reject({k:v for k,v in query.items() if k!=key},(403,422))
        for key in ("source_groups_day","source_groups_page","targeted_as_of","release_id","page","evidence_id"):
            self.reject([*query.items(),(key,query[key])],(403,422))
        for invalid in ("", "0", "-1", "01", "+1", "1.0", "1 ", "100000001", "1e1"):
            self.reject(self.pinned(source_groups_page=invalid),422)
        for invalid in ("",str(FIRST-D),str(LAST+D),"20261101","2026-11-01T00:00:00","2026-02-30"):
            self.reject(self.pinned(source_groups_day=invalid),422)
        for bad in ("latest", "", "2026-12-01", CUTOFF.isoformat(timespec="seconds"),
                    (CUTOFF+timedelta(microseconds=1)).isoformat()):
            self.reject(self.pinned(targeted_as_of=bad),422)
        for extra in (dict(page=2),dict(page="01"),dict(ad_type="ALL"),dict(ad_type="SB"),
                      dict(evidence_id="x"*64),dict(unassigned=True),dict(term_id=digest("term")),
                      dict(detail_date=str(FIRST)),dict(group_id="91"),dict(campaign_id="90"),
                      dict(campaign_id="90",group_id="91"),dict(compare_group="1"),
                      dict(attribution_date=str(FIRST)),dict(group_id=""),dict(order="asc")):
            self.reject(self.pinned(**extra),(403,422))
        self.reader.assert_not_called()

    def test_revoked_session_foreign_scope_or_unavailable_version_never_open_group(self):
        self.root()
        self.connect.reset_mock()
        viewer=self.account
        self.account=None
        self.reject(self.pinned(),401)
        self.account=viewer
        self.reject(self.pinned(parent_asin=FOREIGN),403)
        self.reject(self.pinned(store_id="elsewhere"),403)
        self.reject(self.pinned(child_asin="B0ZZZZZZZZ"),403)
        self.reject(self.pinned(release_id=1),403)
        self.connect.assert_not_called()
        self.reject(self.pinned(profile_id="8811"),403)
        self.assertEqual(self.client.post(PATH,params=self.pinned(),headers={"Origin":ORIGIN}).status_code,403)
        for code in ("release_unavailable","focus_release_unavailable"):
            self.current.side_effect=InvalidEvidence(code)
            self.reject(self.pinned(),(404,409,503))
        self.current.side_effect=None
        with patch.dict(self.ctx,release_id=VERSION+1):
            self.reject(self.pinned(release_id=VERSION+1),409)
        with patch.object(focus,"independent",return_value=False):
            self.reject(self.pinned(),422)
        self.reader.assert_not_called()

    def test_replaced_receipt_or_reassigned_group_invalidates_list_before_source_lookup(self):
        self.root()
        self.reject(self.pinned(evidence_id=digest("other")),409)
        with patch.dict(self.refs,{FIRST:replace(self.refs[FIRST],batch_id=digest("other"))}):
            self.reject(self.pinned(),409)
        with patch.dict(self.links,{(FIRST,"90","91"):([CHILD],[CHILD])}):
            self.reject(self.pinned(),409)
        self.members.side_effect=HTTPException(403)
        self.reject(self.pinned(),403)
        self.reader.assert_not_called()

    def test_unrelated_routes_and_invalid_source_cannot_receive_partial_data(self):
        self.root()
        data=self.pinned(campaign_id="90",group_id="91")
        answer=self.client.get(fixture.PATH,params=data)
        self.assertIn(answer.status_code,(403,422))
        self.reader.assert_not_called()
        self.reader.side_effect=InvalidEvidence("private-marker")
        self.reject(self.pinned(),503)
        self.reader.assert_called_once()
        self.assertNotIn("group_day",self.get(self.pin))
