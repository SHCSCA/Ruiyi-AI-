"""Read-only HTTP contract for a separately authorised SP campaign's daily report."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException
from psycopg import Error as DatabaseError
from starlette.datastructures import QueryParams

import test_v6_budget_endpoints as api
import test_v6_focus_settings as s
import v6_campaign_budget_days as history
import v6_focus as focus
import v6_sp_campaign_reference as reference
import v6_sp_placement_reference as placement
from v6_group_compare import _blank, _side
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import manifest_hash
from v6_store import digest


DAY = timedelta(days=1)
EXTRA = str(int(s.GID)+1)
SIBLING = next(c for c in sorted(focus.members(s.PARENT)) if c != s.CHILD)
OTHER_PARENT = next(p for p in focus.PARENTS if p != s.PARENT)
OTHER = sorted(focus.members(OTHER_PARENT))[0]


class BudgetPerformance(TestCase):
    def setUp(self):
        case = self.case = api.BudgetEndpoints()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.ctx, self.db, self.client = case.ctx, case.db, case.client
        self.ctx.update(published=self.ctx["published"].replace(microsecond=731208),
                        closed_through=s.PRIOR)
        self.cutoff = self.ctx["published"].astimezone(PT).isoformat(timespec="microseconds")
        self.args = dict(api.ARGS,performance_day=str(s.PRIOR),observation_cutoff=self.cutoff)
        self.ref = case.base.refs[s.PRIOR]
        self.links = case.base.links
        self.links.side_effect = None
        self.bind(s.PRIOR)
        self.proof = self.enterContext(patch.object(history.settings,"_link_proof",
                                                   wraps=history.settings._link_proof))
        self.original = self.enterContext(patch.object(reference,"read",side_effect=self.campaign))
        self.placements = self.enterContext(patch.object(placement,"read",return_value=placement._blank("missing")))
        self.active = self.enterContext(patch.object(history.directory,"_active"))
        self.budget = self.enterContext(patch.object(history.ledger,"read"))
        self.metrics = self.enterContext(patch.object(history,"_metrics"))
        self.snapshots = self.enterContext(patch("v6_campaign_budget_observations.read"))

    def bind(self, day):
        self.members = {(day,s.CID,EXTRA):([s.CHILD],[s.CHILD]),
                        (day,s.CID,s.GID):([s.CHILD,SIBLING],[s.CHILD])}
        at = s.STAMP if day == s.DAY else bounds(day)[1]+timedelta(minutes=15)
        self.bindings = {day:replace(self.ref,day=day,received_at=at,first_received_at=at,
                                    batch_id=digest(str(day)),rows=3)}
        self.supplements = {}
        self.links.return_value = self.members,self.bindings,self.supplements

    def campaign(self, db, ctx, q):
        self.assertIs(db,self.db)
        self.assertIs(ctx,self.ctx)
        self.assertEqual(q.start_date,q.end_date)
        self.assertEqual((q.campaign_id,q.profile_id,q.ad_type,q.page,q.ad_group_id),
                         (s.CID,s.PROFILE,"SP",1,None))
        self.assertEqual(q,self.links.call_args.args[4])
        return _side(q.start_date,"openapi",self.bindings[q.start_date].received_at,37,1,
                     (855,2,Decimal("4.7401"),2,2,Decimal("96.50")))

    def get(self, **changes):
        params={**self.args,**changes}
        self.assertTrue(focus.permits(api.HISTORY,QueryParams(params)))
        reply=self.client.get(api.HISTORY,params=params)
        self.assertEqual(reply.status_code,200,reply.text)
        self.assertEqual(reply.headers["cache-control"],"no-store")
        for value in (SIBLING,OTHER,"private-marker",self.ref.scope_id,"raw_payload","batch_id"):
            self.assertNotIn(value,reply.text)
        d=reply.json()
        self.assertTrue({"observation","observation_day","observation_days","days","metrics","log"}.isdisjoint(d))
        self.assertEqual((d["source"],d["basis"],d["timezone"],d["currency"]),
                         ("lingxing-openapi","whole_campaign",PT.key,"USD"))
        self.assertRegex(d["evidence_id"],r"^[0-9a-f]{64}$")
        for key in ("store_id","campaign_id","profile_id","parent_asin","child_asin","ad_type",
                    "start_date","end_date","performance_day","observation_cutoff"):
            self.assertEqual(d[key],params.get(key),key)
        for key in ("release_id","window","page"):
            self.assertEqual(d[key],int(params[key]))
        self.assertEqual((d["stage"],d["page_size"]),("preview",7))
        self.assertEqual(d["published_at"],self.ctx["published"].astimezone(PT).isoformat(timespec="seconds"))
        return d

    def reject(self, params, code):
        reply=self.client.get(api.HISTORY,params=params)
        self.assertEqual(reply.status_code,code,reply.text)
        for value in ("campaign_daily","private-marker","96.50","evidence_id",SIBLING):
            self.assertNotIn(value,reply.text)

    def test_scoped_whole_campaign_is_not_split_or_loaded_as_product_or_budget(self):
        first=self.get(category="faucet")
        one=self.original.call_args.args[2]
        self.assertEqual((one.start_date,one.end_date,one.child_asin,one.parent_asin,one.category),
                         (s.PRIOR,s.PRIOR,s.CHILD,s.PARENT,"faucet"))
        self.links.assert_called_once_with(self.db,self.ctx,s.PROFILE,[s.PRIOR],one,campaign_wide=True)
        self.assertEqual(self.proof.call_count,2)
        self.placements.assert_called_once_with(self.db,self.ctx,one)
        self.assertEqual(first["placement_daily"],placement._blank("missing"))
        self.db.execute.assert_any_call("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        self.assertEqual(first["groups"],[dict(ad_group_id=s.GID,shared=True),dict(ad_group_id=EXTRA,shared=False)])
        self.assertEqual(first["total_days"],2)
        self.assertEqual(first["campaign_daily"],dict(source="openapi",status="ready",rows=1,
                         received_at=self.bindings[s.PRIOR].received_at.astimezone(PT).isoformat(timespec="seconds"),
                         values=dict(impressions=855,clicks=2,cost="4.7401",orders=2,units=2,sales="96.50")))
        self.assertEqual(first,self.get(category="faucet"))
        self.assertNotEqual(first["evidence_id"],self.get()["evidence_id"])
        windows={self.get(window=str(w))["evidence_id"] for w in (1,7,14,30)}
        self.assertEqual(len(windows),4)
        prior=self.get()
        self.bindings[s.PRIOR]=replace(self.bindings[s.PRIOR],batch_id=digest("changed product receipt"))
        self.assertNotEqual(prior["evidence_id"],self.get()["evidence_id"])
        for reader in (self.budget,self.snapshots,self.metrics,self.active):
            reader.assert_not_called()

    def test_only_current_seven_day_page_can_open_and_prior_page_uses_single_day(self):
        first=s.DAY-8*DAY
        batches={first+n*DAY:digest(str(n)) for n in range(9)}
        self.ctx.update(first=first,batches=batches,
                        manifest_sha256=manifest_hash("preview",s.SHOP,self.ctx["scope_id"],batches))
        self.args["start_date"]=str(first)
        for day,page in ((first,1),(s.DAY-7*DAY,1),(s.DAY-6*DAY,2),(s.DAY,2),(first,3)):
            self.reject(dict(self.args,performance_day=str(day),page=str(page)),422)
        self.links.assert_not_called()
        self.original.assert_not_called()
        for day,page in ((first,2),(s.DAY-7*DAY,2),(s.DAY-6*DAY,1),(s.DAY,1)):
            self.bind(day)
            detail=self.get(performance_day=str(day),page=str(page))
            self.assertEqual(detail["total_days"],9)
            self.assertEqual(detail["campaign_daily"]["status"],"intraday" if day==s.DAY else "ready")
            q=self.original.call_args.args[-1]
            self.assertEqual((q.start_date,q.end_date,q.page),(day,day,1))
            self.assertEqual(self.links.call_args.args[3],[day])

    def test_parent_may_include_multiple_matching_children_but_never_foreign_advertisers(self):
        del self.args["child_asin"]
        self.members[s.PRIOR,s.CID,s.GID]=([s.CHILD,SIBLING],[SIBLING,s.CHILD])
        self.assertTrue(self.get()["groups"][0]["shared"])
        self.assertIsNone(self.original.call_args.args[-1].child_asin)
        self.original.reset_mock()
        self.reject(dict(self.args,child_asin=s.CHILD),403)
        self.members[s.PRIOR,s.CID,s.GID]=([s.CHILD,OTHER],[OTHER])
        self.reject(self.args,403)
        self.original.assert_not_called()

    def test_unproved_inactive_sibling_foreign_day_or_account_vetoes_the_entire_read(self):
        for key,values in (
            ((s.PRIOR,s.CID,s.GID),([s.CHILD,s.FOREIGN],[s.CHILD])),
            ((s.PRIOR,s.CID,s.GID),([SIBLING],[SIBLING])),
            ((s.PRIOR,s.CID,s.GID),([s.CHILD],[])),
            ((s.PRIOR,s.CID,s.PROFILE),([s.CHILD],[s.CHILD])),
            ((s.PRIOR,"42",s.GID),([s.CHILD],[s.CHILD])),
            ((s.DAY,s.CID,s.GID),([s.CHILD],[s.CHILD]))):
            with self.subTest(key=key),patch.dict(self.members,{key:values}):
                self.reject(self.args,403)
        with patch.dict(self.members,{},clear=True):
            self.reject(self.args,403)
        for bad in (replace(self.ref,state="missing"),replace(self.ref,source="extracted"),
                    replace(self.ref,received_at=self.ctx["published"]+timedelta(microseconds=1))):
            with patch.dict(self.bindings,{s.PRIOR:bad}):
                self.reject(self.args,403)
        self.links.side_effect=InvalidEvidence("private-marker")
        self.reject(self.args,403)
        self.original.assert_not_called()
        self.active.assert_not_called()
        self.placements.assert_not_called()

    def test_bad_duplicate_or_conflicting_parameters_never_enter_read_transaction(self):
        for key in ("performance_day","observation_cutoff","page","window","start_date","release_id",
                    "campaign_id","profile_id","ad_type","child_asin","parent_asin"):
            self.reject([*self.args.items(),(key,self.args[key])],422)
        for key in ("performance_day","observation_cutoff","window","page"):
            self.reject({k:v for k,v in self.args.items() if k!=key},422)
        for value in ("","20261219","2026-12-19T00:00:00","2026-02-30",
                      str(s.PRIOR-DAY),str(s.DAY+DAY)):
            self.reject(dict(self.args,performance_day=value),422)
        for bad in (dict(observation_day=str(s.PRIOR)),dict(observation_day=str(s.DAY)),
                    dict(observation_cutoff=""),dict(observation_cutoff=self.cutoff[:-1]),
                    dict(observation_cutoff="X"*32),dict(observation_cutoff="2026-03-08T02:05:01.000000-08:00"),
                    dict(start_date="20261219"),dict(end_date="20261220"),
                    dict(page="01"),dict(page="0"),dict(window="07"),dict(window="2"),
                    dict(ad_type="SD"),dict(group_id=s.GID),dict(ad_group_id=s.GID),
                    dict(release_id="0"+str(s.RELEASE)),dict(source_day=str(s.PRIOR))):
            self.reject(dict(self.args,**bad),422)
        for bad in (dict(child_asin=s.FOREIGN),dict(parent_asin=OTHER_PARENT),dict(store_id="other"),
                    dict(release_id="2")):
            self.reject(dict(self.args,**bad),403)
        self.reject({k:v for k,v in self.args.items() if k not in ("parent_asin","child_asin")},403)
        self.case.connect.assert_not_called()

    def test_microsecond_version_cutoff_and_permission_drift_fail_before_original_lookup(self):
        for micro in (-1,1):
            changed=self.ctx["published"]+timedelta(microseconds=micro)
            self.reject(dict(self.args,observation_cutoff=changed.astimezone(PT).isoformat(timespec="microseconds")),409)
        self.reject(dict(self.args,profile_id="1122"),403)
        self.reject(dict(self.args,campaign_id=s.PROFILE),403)
        with patch.object(history,"current",side_effect=InvalidEvidence("focus_release_unavailable")):
            self.reject(self.args,409)
        with patch.object(history.settings,"bound",return_value=("other",s.SID,s.PROFILE)):
            self.reject(self.args,403)
        with patch.object(focus,"independent",return_value=False):
            self.reject(self.args,403)
        self.links.assert_not_called()
        self.original.assert_not_called()

    def test_placement_receipt_changes_the_evidence_but_not_campaign_selection(self):
        original=self.get()
        self.placements.return_value=dict(source="openapi",status="no_record",rows=0,
            received_at=self.bindings[s.PRIOR].received_at,items=[],total=None)
        refreshed=self.get()
        self.assertNotEqual(original["evidence_id"],refreshed["evidence_id"])
        self.assertEqual(original["campaign_daily"],refreshed["campaign_daily"])
        self.placements.side_effect=InvalidEvidence("private-marker")
        failed=self.get()
        self.assertEqual(failed["placement_daily"],placement._blank("unavailable"))
        self.assertEqual(failed["groups"],original["groups"])
        self.assertEqual(failed["campaign_daily"],original["campaign_daily"])

    def test_failed_report_keeps_independent_placements_but_permission_veto_stops_both(self):
        self.original.side_effect=DatabaseError("private-marker")
        self.placements.return_value=dict(source="openapi",status="empty",rows=0,
            received_at=self.bindings[s.PRIOR].received_at,items=[],total=None)
        data=self.get()
        self.assertEqual(data["campaign_daily"],_blank("unavailable"))
        self.assertEqual(data["placement_daily"]["status"],"empty")
        self.placements.side_effect=HTTPException(403,"denied")
        self.reject(self.args,403)

    def test_missing_or_bad_campaign_original_never_erases_verified_group_links(self):
        expected=[dict(ad_group_id=s.GID,shared=True),dict(ad_group_id=EXTRA,shared=False)]
        self.original.side_effect=None
        for side in (_blank("missing"),_blank("unavailable"),_side(s.PRIOR,"openapi",s.STAMP,0,0,None),
                     _side(s.PRIOR,"openapi",s.STAMP,4,0,None)):
            self.original.return_value=side
            data=self.get()
            self.assertEqual(data["groups"],expected)
            self.assertEqual(data["campaign_daily"]["status"],side["status"])
            self.assertIsNone(data["campaign_daily"]["values"])
        self.original.side_effect=InvalidEvidence("private-marker")
        result=self.get()
        self.assertEqual(result["campaign_daily"],_blank("unavailable"))
        self.assertEqual(result["groups"],expected)
