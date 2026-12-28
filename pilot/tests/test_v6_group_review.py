"""Offline group-day hints. Exercise both real selectors with synthetic cursors."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
import json
from unittest import TestCase
from unittest.mock import MagicMock,patch

from psycopg.errors import QueryCanceled

import test_v6_mcp_terms as fixture
import v6_ad_routes as ad
import v6_campaigns as campaigns
import v6_focus as focus
import v6_group_review as review
import v6_lingxing_pg as pg
import v6_mcp_product as full
import v6_mcp_terms as terms
import v6_product_terms as products
from v6_metrics import InvalidEvidence,bounds
from v6_store import digest


SCOPE=fixture.SCOPE
SHOP,SID,PROFILE=SCOPE
CID,GID="819","71"
PARENT="B0QA000018"
CHILD="B0QA000014"
SIBLING=next(c for c in focus.members(PARENT) if c!=CHILD)
OTHER=next(c for c in focus.CHILDREN if c not in focus.members(PARENT))
DAYS=[fixture.FIRST+timedelta(days=i) for i in range(7)]
KEY=CID,GID
VALUE=dict(impressions=20,clicks=4,cost=D("3.60"),orders=1,sales=D(30))
ZERO=dict(impressions=0,clicks=0,cost=D(0),orders=None,sales=None)


def item(gid=GID,**extra):
    return dict(campaign_id=CID,ad_group_id=gid,configuration_only=False,source_rows=1,
                metrics=VALUE,**extra)


def ref(day,state="captured",source="response"):
    return ad.Batch(day,ad.PRODUCT,"",state,batch_id=digest(str(day)),scope_id="source",source=source)


def link(day,gid=GID,advertised=None,choices=None):
    return day,CID,gid,True,advertised or [CHILD],[CHILD] if choices is None else choices


class DatedHints(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.savepoints=[]
        @contextmanager
        def savepoint():
            self.savepoints.append("open")
            try:
                yield
            except Exception:
                self.savepoints.append("rollback")
                raise
            self.savepoints.append("release")
        self.db.transaction.side_effect=savepoint
        self.ctx=dict(fixture.CTX,store_id=SHOP,sid=SID,scope_id=focus.data_scope(SID),
                      release_kind="focus",release_id=focus.MIN_RELEASE,stage="preview",
                      first=DAYS[0],last=DAYS[-1],published=bounds(DAYS[-1])[1],
                      batches={d:digest(str(d)) for d in DAYS})
        self.options=campaigns.Options(parent_asin=PARENT,child_asin=CHILD,ad_type="SP",category="faucet",
                                       campaign_id=CID,profile_id=PROFILE)
        self.active=self.enterContext(patch.object(focus,"active",return_value=True))
        self.enabled=self.enterContext(patch.object(focus,"independent",return_value=True))
        self.bound=self.enterContext(patch.object(pg,"bound",return_value=SCOPE))
        self.enterContext(patch("v6_focus_sp_receipt.supplement",side_effect=AssertionError("not a roster")))
        self.refs={(d,ad.PRODUCT,""):ref(d) for d in DAYS}
        self.native=self.enterContext(patch.object(products,"select_batches",return_value=self.refs))
        self.sealed=self.enterContext(patch.object(full,"selected",return_value={}))
        self.links=self.enterContext(patch.object(products,"focus_links",wraps=products.focus_links))
        self.period=self.enterContext(patch.object(terms,"_period",wraps=terms._period))
        self.roster=[link(d) for d in DAYS]
        self.term_rows=[fixture.receipt(d) for d in DAYS]
        self.items=[item()]
        self.selected={d:dict(row_count=1) for d in DAYS}
        self.grouped={KEY:[(d,VALUE) for d in DAYS]}
        self.membership_query=[]
        def execute(sql,args=None):
            if "WITH product_ads" in sql:
                self.membership_query.append((sql,args))
                return iter(self.roster)
            if sql==terms._BATCHES:
                return iter(r for r in self.term_rows if args[3]<=r[0]<=args[4])
            raise AssertionError("unexpected cursor")
        self.db.execute.side_effect=execute

    def get(self,dates=DAYS):
        result=review.attach(self.db,self.ctx,PROFILE,dates,self.options,self.items,self.grouped,self.selected)
        self.assertIs(result,self.items)
        return self.items[0]["review"]

    def test_dates_require_active_group_membership_and_pin_real_product_filters_once(self):
        a,b,c,d,e,f,g=DAYS
        self.roster=[link(a,advertised=[CHILD,SIBLING]),link(b),link(c),link(e),
                     link(f,choices=[]),link(g),link(g,"72",advertised=[CHILD,OTHER])]
        self.selected[b]=dict(pending=True,row_count=1)
        self.selected[d]=dict(targeted_children=1,row_count=1)
        self.grouped[KEY]=[(g,dict(VALUE,cost=D(0))),(a,VALUE),(a,VALUE),(b,VALUE),
                           (c,ZERO),(d,VALUE),(e,None),(f,VALUE)]
        self.grouped[CID,"72"]=[(g,VALUE)]
        self.items.extend([item("72"),dict(item("73"),configuration_only=True,metrics=None)])
        # A verified empty term receipt still lets the user confirm the absence.
        self.term_rows=[fixture.receipt(a,0),fixture.receipt(d)]
        before=deepcopy((self.selected,self.grouped))
        info=self.get()
        self.assertEqual(info,dict(status="verified",term_status="verified",linked_dates=[str(a),str(g)],
                                   term_dates=[str(a)],shared_dates=[str(a)]))
        self.assertEqual(self.items[1]["review"]["shared_dates"],[str(g)])
        self.assertEqual(self.items[1]["review"]["term_dates"],[])
        self.assertEqual(self.items[2]["review"]["linked_dates"],[])
        self.assertEqual((self.selected,self.grouped),before)
        self.assertEqual(self.savepoints,["open","release","open","release"])
        self.links.assert_called_once_with(self.db,self.ctx,PROFILE,DAYS,self.options)
        self.period.assert_called_once_with(self.db,SCOPE,DAYS)
        sql,args=self.membership_query[0]
        self.assertIn("v6.focus_release_day",sql)
        self.assertIn("v6.focus_product_daily",sql)
        self.assertIn("bool_and",sql)
        self.assertEqual((args["parent_asin"],args["child_asin"],args["category"],args["campaign"]),
                         (PARENT,CHILD,"faucet",CID))
        public=json.dumps([r["review"] for r in self.items])
        for hidden in (SIBLING,CHILD,OTHER,PROFILE,"campaign_id","capture_id","receipt_id","raw_payload"):
            self.assertNotIn(hidden,public)

    def test_targeted_data_never_authorizes_without_a_separate_whole_group_witness(self):
        a,b,c,d,*_=DAYS
        self.selected={x:dict(targeted_children=1) for x in DAYS}
        self.refs.update({(x,ad.PRODUCT,""):ref(x,"missing") for x in DAYS})
        self.assertEqual(self.get()["linked_dates"],[])
        self.period.assert_not_called()
        self.refs[a,ad.PRODUCT,""]=ref(a)
        self.refs[b,ad.PRODUCT,""]=ref(b,source="extracted")
        self.refs[c,ad.PRODUCT,""]=ref(c,"intraday_only")
        self.refs[d,ad.PRODUCT,""]=ref(d,"conflict")
        self.assertEqual(self.get()["linked_dates"],[str(a)])

    def test_unproven_siblings_and_foreign_or_idle_group_cannot_expand_review(self):
        a,b,c,d,e,f,g=DAYS
        self.roster=[(a,CID,GID,False,[CHILD,"B0ZZZZZZZZ"],[CHILD]),
                     (b,CID,GID,False,[CHILD,None],[CHILD]),link(c,choices=[]),link(d,"77"),
                     link(e),link(f),link(g)]
        self.grouped[KEY]=[(a,VALUE),(b,VALUE),(c,VALUE),(d,VALUE),(e,ZERO),(f,None),(g,VALUE)]
        self.selected.pop(g)
        data=self.get()
        self.assertEqual(data,dict(status="verified",term_status="verified",linked_dates=[],
                                   term_dates=[],shared_dates=[]))
        self.period.assert_not_called()

    def test_complete_mcp_roster_supplements_only_when_proved(self):
        day=DAYS[-1]
        self.refs[day,ad.PRODUCT,""]=ref(day,"missing")
        closed=bounds(day)[1]
        self.sealed.return_value={day:dict(capture_id=digest("whole"),first_seen=closed,last_seen=closed)}
        self.roster=[link(day)]
        self.options=replace(self.options,ad_group_id=GID)
        self.grouped[KEY]=[(day,VALUE)]
        self.assertEqual(self.get()["linked_dates"],[str(day)])
        sql,args=self.membership_query[0]
        self.assertIn("lx_source.product_day_item",sql)
        self.assertNotIn("focus_sp_child",sql)
        self.assertEqual(args["grp"],GID)

    def test_past_intraday_roster_does_not_attest_the_whole_day(self):
        day=DAYS[2]
        early=bounds(day)[0]+timedelta(hours=4)
        self.refs[day,ad.PRODUCT,""]=replace(ref(day),first_received_at=early,received_at=early,
                                             reason="intraday_as_of_release")
        self.sealed.return_value={day:dict(capture_id=digest("unfinished"),first_seen=early,last_seen=early)}
        self.roster=[link(day)]
        self.grouped[KEY]=[(day,VALUE)]
        self.assertEqual(self.get()["linked_dates"],[])
        self.period.assert_not_called()

    def test_term_error_does_not_erase_verified_product_dates_or_primary_metrics(self):
        self.period.side_effect=QueryCanceled("private original")
        self.roster=[link(DAYS[1],advertised=[CHILD,SIBLING])]
        data=self.get()
        self.assertEqual((data["status"],data["term_status"]),("verified","unavailable"))
        self.assertEqual(data["shared_dates"],data["linked_dates"])
        self.assertEqual(data["linked_dates"],[str(DAYS[1])])
        self.assertEqual(data["term_dates"],[])
        self.assertEqual(self.savepoints,["open","release","open","rollback"])
        self.assertEqual(self.items[0]["metrics"],VALUE)
        self.assertNotIn("private",str(self.items))

    def test_bad_group_proof_fails_closed_and_replaces_any_stale_review(self):
        self.items[0]["review"]={"linked_dates":["old"]}
        for error in (QueryCanceled("private database detail"),InvalidEvidence("private roster")):
            self.links.side_effect=error
            result=self.get()
            self.assertEqual(result,dict(status="unavailable",term_status="unavailable",linked_dates=[],
                                         term_dates=[],shared_dates=[]))
            self.assertEqual(self.savepoints[-1],"rollback")
            self.assertNotIn("private",str(self.items))
        self.period.assert_not_called()

    def test_other_scope_and_nonconsecutive_dates_never_enter_proof_queries(self):
        original=self.options
        for update in (dict(child_asin=OTHER),dict(ad_type="SB"),dict(profile_id="3333"),
                       dict(campaign_id="73"),dict(ad_group_id="88"),dict(unassigned=True),
                       dict(child_asin=None,parent_asin=None)):
            self.options=replace(original,**update)
            self.assertEqual(self.get()["status"],"unavailable")
        self.options=original
        for wrong in ([],DAYS[1:3]+DAYS[4:],DAYS+[DAYS[-1]],DAYS+[DAYS[-1]+timedelta(days=1)]):
            self.assertEqual(self.get(wrong)["status"],"unavailable")
        self.enabled.return_value=False
        self.assertEqual(self.get()["status"],"unavailable")
        self.links.assert_not_called()
        self.period.assert_not_called()

    def test_no_lookups_for_configuration_or_identity_only_rows(self):
        self.items[0]["configuration_only"]=True
        self.assertEqual(self.get()["linked_dates"],[])
        self.items[0]["configuration_only"]=False
        self.grouped[KEY]=[(DAYS[0],None)]
        self.assertEqual(self.get()["linked_dates"],[])
        self.links.assert_not_called()
        self.period.assert_not_called()


class GroupReport(TestCase):
    def test_hints_are_opt_in_pinned_and_seen_on_both_group_and_detail(self):
        import test_v6_focus_sp_routes as sp
        case=sp.TargetedProducts()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.store()
        day=sp.DAY
        params=dict(level="groups",campaign_id=sp.CID)
        self.assertEqual(case.request(review_days="1",**params).status_code,422)
        first=case.read()
        params.update(evidence_id=first["evidence_id"])
        original=case.read(**params)
        self.assertNotIn("review",original["items"][0])
        opts=dict(params,review_days="1")
        self.assertEqual(case.request(**dict(opts,evidence_id="0"*64)).status_code,409)
        native={(day,ad.PRODUCT,""):ref(day,"missing")}
        with patch.object(products,"select_batches",return_value=native), \
             patch.object(full,"selected",return_value={}),patch.object(terms,"_period",return_value={day:()}) as words:
            no_proof=case.read(**opts)
            self.assertEqual(no_proof["items"][0]["review"]["linked_dates"],[])
            self.assertEqual(no_proof["selection_id"],original["selection_id"])
            words.assert_not_called()
            native[day,ad.PRODUCT,""]=ref(day)
            prior=case.case.db.execute.side_effect
            def query(sql,args=None):
                if "WITH product_ads" in sql:
                    return [(day,sp.CID,sp.GROUP,True,[sp.CHILD],[sp.CHILD])]
                return prior(sql,args)
            case.case.db.execute.side_effect=query
            linked=case.read(**opts)
            group,=linked["items"]
            self.assertEqual(group["review"]["term_dates"],[str(day)])
            self.assertEqual(group["metrics"],original["items"][0]["metrics"])
            detail=case.read(**opts,detail_id=group["id"],selection_id=linked["selection_id"])
            self.assertEqual(detail["items"][0]["review"],group["review"])
            words.side_effect=QueryCanceled("secret")
            fallback=case.read(**opts)
            self.assertEqual(fallback["items"][0]["review"]["term_status"],"unavailable")
            self.assertEqual(fallback["items"][0]["review"]["linked_dates"],[str(day)])
            self.assertEqual(fallback["selection_totals"],linked["selection_totals"])
