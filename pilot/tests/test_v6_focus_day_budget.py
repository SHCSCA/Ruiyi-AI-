"""No network or warehouse access. Reuse the real campaign and roster validators."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import test_v6_focus_settings as fixture
import v6_campaigns as campaigns
import v6_focus_day_budget as budget
import v6_focus as focus
from v6_metrics import PT, InvalidEvidence, bounds
from v6_store import canonical, digest


DAY, STAMP = fixture.DAY, fixture.STAMP
CID, GID, PROFILE = fixture.CID, fixture.GID, fixture.PROFILE


class Budget(TestCase):
    def setUp(self):
        self.db = fixture.Settings()
        self.addCleanup(self.db.doCleanups)
        self.db.setUp()
        self.ctx = self.db.ctx
        self.enterContext(patch("v6_lingxing_pg.bound",return_value=fixture.SCOPE))
        self.links = self.enterContext(patch("v6_product_terms.focus_links", return_value=(
            {(DAY,CID,GID):([fixture.CHILD],[fixture.CHILD])}, {}, {})))
        self.original = self.db.execute
        self.enterContext(patch.object(self.db,"execute",side_effect=self.query))

    def query(self,sql,args):
        if "SELECT b.endpoint,b.batch_id,b.scope" in sql:
            self.assertEqual(set(args[2]),{campaigns.PATHS[i] for i in (48,49,50)})
            self.assertIn("b.received_at>=%s AND b.received_at<%s", sql)
            self.assertEqual(args[-2:],bounds(DAY))
            # Deliberately return the fixture's latest header even on a day
            # mismatch, to exercise the independent post-selection checks.
            return self.original(sql,args[:-2])
        return self.original(sql,args)

    def read(self,day=DAY,profile=PROFILE):
        return budget.read(self.db,self.ctx,profile,CID,GID,day)

    def test_approved_group_gets_only_same_day_verified_settings(self):
        self.db.at[49]=fixture.EARLIER
        result=self.read()
        self.assertEqual(result,dict(day=str(DAY),timezone=PT.key,ad_type="SP",currency="USD",
            campaign_id=CID,group_id=GID,release_id=fixture.RELEASE,source="lingxing-openapi",
            basis="day_snapshot",observed_at=campaigns._pt(STAMP),roster_observed_at=campaigns._pt(STAMP),
            daily_budget="21.051",state="enabled",default_bid="0",group_state="enabled",
            group_observed_at=campaigns._pt(fixture.EARLIER),strategy="manual",rule_definition=None,
            campaign_facts=dict(start_date=None,end_date=None,last_over_budget_at=None,audience_adjustments=None),
            placement_adjustments=[dict(placement="placementProductPage",percentage="50"),
                                   dict(placement="placementTop",percentage="0")]))
        self.assertEqual(self.db.calls,[50,48,49])
        self.assertEqual(self.links.call_args.kwargs,{"campaign_wide":True})
        self.assertEqual(self.links.call_args.args[3],[DAY])
        self.assertEqual(self.db.membership.call_args.args[-2:],(DAY,DAY))
        for name in (PROFILE,fixture.CHILD,"private","user_name","sku","portfolio_id"):
            self.assertNotIn(name,canonical(result))

    def test_group_bid_unverified_never_inherits_another_day_or_zero(self):
        for stamp in (STAMP-timedelta(days=1),self.ctx["published"]+timedelta(seconds=1)):
            self.db.at[49]=stamp
            data=self.read()
            self.assertEqual(data["daily_budget"],"21.051")
            self.assertIsNone(data["default_bid"])
            self.assertIsNone(data["group_observed_at"])
        self.db.at[49]=STAMP
        self.db.data[49][0].update(profile_id=13,default_bid="4.22")
        self.assertIsNone(self.read()["group_state"])
        self.db.missing.add(49)
        self.assertIsNone(self.read()["default_bid"])

    def test_untrusted_campaign_or_roster_suppresses_snapshot(self):
        for ep in (48,50):
            for bad in (self.db.missing,self.db.broken):
                bad.add(ep)
                self.assertIsNone(self.read())
                bad.clear()
            with patch.dict(self.db.source,{ep:"extracted"}):
                self.assertIsNone(self.read())
            for stamp in (STAMP-timedelta(days=1),self.ctx["published"]+timedelta(seconds=1)):
                with patch.dict(self.db.at,{ep:stamp}):
                    self.assertIsNone(self.read())
            with patch.dict(self.db.data[ep][0],{"campaign_id":13}):
                self.assertIsNone(self.read())
        self.db.data[48][0]["daily_budget"]="-1"
        self.assertIsNone(self.read())

    def test_even_inactive_foreign_sibling_blocks_campaign_amounts(self):
        for child in (fixture.FOREIGN,None):
            self.db.data[50][1].update(asin=child,state="archived",ad_group_id=71)
            self.assertIsNone(self.read())
            self.assertNotIn(48,self.db.calls)
        self.db.data[50][1].update(asin=fixture.CHILD,ad_id=21)
        self.assertIsNone(self.read())

    def test_report_permission_and_pinned_release_required_before_any_settings_read(self):
        for day in (DAY+timedelta(days=1),STAMP,None):
            self.assertIsNone(self.read(day=day))
        for profile in ("19",CID,GID,None):
            self.assertIsNone(self.read(profile=profile))
        with patch.object(focus,"independent",return_value=False):
            self.assertIsNone(self.read())
        with patch.dict(self.ctx,{"manifest_sha256":digest("drift")}):
            self.assertIsNone(self.read())
        self.links.assert_not_called()
        self.links.return_value=({},{},{})
        self.assertIsNone(self.read())
        self.db.execute.assert_not_called()


class ReceiptWindow(TestCase):
    def test_period_chooses_its_own_roster_before_latest_and_does_not_hide_damage(self):
        from test_v6_campaigns import entry, P
        opts=campaigns.Options(ad_type="SP",profile_id=P,start_date=DAY,end_date=DAY)
        ctx=dict(store_id=fixture.SHOP,sid=1,published=STAMP+timedelta(days=2))
        prior=entry(stamp=STAMP,bid="selected")
        roster=(campaigns.PATHS[50],*prior[1:])
        newer=entry(stamp=STAMP+timedelta(days=1),bid="latest")
        headers=[prior,roster,newer]
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=headers
        with patch.object(campaigns,"_latest",return_value={}) as choose:
            campaigns.snapshots(db,ctx,opts,endpoint_ids={48,50},prefer_period=True)
            self.assertEqual(choose.call_args.args[0],[prior,roster])
            headers[1]=(*roster[:-1],False)
            campaigns.snapshots(db,ctx,opts,endpoint_ids={48,50},prefer_period=True)
            self.assertEqual(choose.call_args.args[0],[prior,headers[1]])
            campaigns.snapshots(db,ctx,opts,endpoint_ids={48,50})
            self.assertEqual(choose.call_args.args[0],headers)

    def test_rollback_only_pg_day_recency_does_not_borrow_the_next_day(self):
        import test_v6_settings_reuse as pg
        case=pg.SettingsPostgres()
        self.addCleanup(case.doCleanups)
        case.setUp()
        _,same_day,pages=case.copies()
        next_day=case.ingest(pg.pages(case.parts,at=bounds(pg.DAY)[1],trace="next"))
        opts=campaigns.Options(ad_type="SP",profile_id=pg.PROFILE)
        ctx=dict(store_id=pg.STORE,sid=pg.SID,published=case.db.execute(
            "SELECT clock_timestamp()").fetchone()[0])
        def winner(**kw):
            return campaigns.snapshots(case.db,ctx,opts,endpoint_ids={48},**kw)[pg.PROFILE,48,""]
        self.assertEqual(winner().batch,next_day)
        selected=winner(observed_day=pg.DAY)
        self.assertEqual((selected.batch,selected.state),(same_day,"captured"))
        self.assertEqual(selected.page_times,tuple(p.observed for p in pages))
        with case.db.transaction(force_rollback=True):
            case.db.execute("UPDATE v6.sys_batch SET expected_rows=expected_rows+1 WHERE batch_id=%s",
                            (same_day,))
            stale=winner(observed_day=pg.DAY)
            self.assertEqual((stale.batch,stale.state),(same_day,"unverified"))
            self.assertEqual(winner().batch,next_day)

    def test_filter_precedes_ranking_and_checks_every_page_including_dst_changes(self):
        from test_v6_campaigns import entry,P
        for day,hours in ((date(2026,3,8),23),(date(2026,11,1),25)):
            lo,hi=bounds(day)
            self.assertEqual(hi-lo,timedelta(hours=hours))
            options=campaigns.Options(ad_type="SP",profile_id=P)
            db=MagicMock()
            ctx=dict(store_id=fixture.SHOP,sid=1,published=hi+timedelta(minutes=1))
            records=[entry(stamp=lo-timedelta(seconds=1),bid="yesterday"),
                     entry(stamp=lo,bid="morning"),entry(stamp=hi-timedelta(seconds=1),bid="evening"),
                     entry(stamp=hi,bid="tomorrow")]
            def execute(sql,args):
                if "SELECT b.endpoint,b.batch_id,b.scope" in sql:
                    if len(args)==7:
                        return SimpleNamespace(fetchall=lambda:records)
                    self.assertIn("b.received_at>=%s AND b.received_at<%s",sql)
                    self.assertEqual(args[-2:],(lo,hi))
                    return SimpleNamespace(fetchall=lambda:[r for r in records if args[-2]<=r[5]<args[-1]])
                self.assertIn("WITH chosen AS",sql)
                stamp=next(r[5] for r in records if r[1]==args[1][0])
                return SimpleNamespace(fetchall=lambda:[
                    (args[1][0],1,dict(sid=1,offset=0),1,1,1,1,True,stamp)])
            db.execute.side_effect=execute
            self.assertEqual(campaigns.snapshots(db,ctx,options)[P,48,""].batch,"tomorrow")
            same=lambda:campaigns.snapshots(db,ctx,options,endpoint_ids={48},observed_day=day)[P,48,""]
            self.assertEqual((same().batch,same().state),("evening","captured"))
            records[2]=(*records[2][:-1],False)
            self.assertEqual((same().batch,same().state),("evening","unverified"))
            with self.assertRaises(InvalidEvidence):
                campaigns.snapshots(db,ctx,options,observed_day=datetime.now())

    def test_midnight_split_and_unordered_repeated_hour_must_not_appear(self):
        lo,hi=bounds(DAY)
        scope=fixture.SCOPE
        def candidate(times):
            path=campaigns.PATHS[48]
            return campaigns.Snapshot(48,"",PROFILE,digest("s"),
                dict(fixture.scope_of(path,dict(sid=scope[1])),profile_id=PROFILE),
                times[-1],"v3","response","captured",len(times),len(times),
                first_received_at=times[0],page_times=times)
        self.assertFalse(budget._on_day(candidate((lo-timedelta(seconds=1),STAMP)),48,scope,
                                        dict(published=hi),DAY))
        fold=date(2026,11,1)
        repeated=datetime(2026,11,1,1,17,tzinfo=PT)
        early,late=repeated.replace(fold=0),repeated.replace(fold=1)
        self.assertTrue(budget._on_day(candidate((early,late)),48,scope,dict(published=late),fold))
        self.assertFalse(budget._on_day(candidate((late,early)),48,scope,dict(published=late),fold))
        self.assertFalse(budget._on_day(candidate((late,)),48,scope,dict(published=early),fold))
