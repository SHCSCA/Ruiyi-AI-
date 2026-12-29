"""Whole-campaign selection from two independent same-release SP receipts."""
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import v6_focus as focus
import v6_focus_hour_roster as roster
from v6_ad_routes import Batch, PRODUCT
from v6_campaigns import PATHS
from v6_metrics import InvalidEvidence, bounds
from v6_release import manifest_hash
from v6_store import canonical, digest, scope_of


SHOP, SID, PROFILE = "GOTONOVO-US", 37, "99887766554433221100"
DAY = date(2026, 12, 21)
STAMP = bounds(DAY)[0] + timedelta(hours=19)
CHILD, SIBLING = sorted(focus.CHILDREN)[:2]
LARGE = "9007199254740999"
FOREIGN = "B0ZZZZZZZZ"


class HourRoster(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus, "independent", return_value=True))
        self.enterContext(patch.object(roster, "bound", return_value=(SHOP, SID, PROFILE)))
        self.member = self.enterContext(patch.object(roster, "_members"))
        self.batches = self.enterContext(patch.object(roster, "select_batches"))
        self.report = [("90","101","1001",CHILD,True),
                       (LARGE,"102","1002",SIBLING,True),("7","103","1003",CHILD,True)]
        self.config = list(self.report)
        self.received = self.verified = True
        self.setup_dates(DAY, DAY)

    def setup_dates(self, anchor, day):
        pin = STAMP if anchor == DAY else bounds(anchor)[1] - timedelta(seconds=1)
        self.day = day
        self.ctx = dict(store_id=SHOP, sid=SID, release_id=focus.MIN_RELEASE+50,
                        scope_id=focus.data_scope(SID), first=anchor-timedelta(days=5), last=anchor,
                        stage="preview", release_kind="focus", published=pin,
                        batches={anchor-timedelta(days=n):digest(str(n)) for n in range(6)})
        self.ctx["manifest_sha256"] = manifest_hash("preview", SHOP, self.ctx["scope_id"], self.ctx["batches"])
        self.members = {(day, c): p for p, children in focus.PAIRS.items() for c in children}
        self.member.return_value = self.members, {}
        self.observed = bounds(day)[0] + timedelta(hours=9)
        self.first = self.observed
        self.batch_stamp = pin - timedelta(minutes=1)
        self.ref = Batch(day, PRODUCT, "", "captured", digest("product"), digest("scope"),
                         self.batch_stamp, source="response", rows=len(self.report),
                         first_received_at=self.batch_stamp, reason="intraday_as_of_release" if day==anchor else None)
        self.batch = digest("settings")
        self.claimed = len(self.config)

    def execute(self, query, args):
        if "SELECT b.endpoint,b.batch_id,b.scope" in query:
            self.assertEqual(args,(SHOP,SID,[PATHS[50]],self.ctx["published"],self.ctx["published"],
                                   PROFILE,PROFILE,*bounds(self.day)))
            scope = dict(scope_of(PATHS[50],{"sid":SID}), profile_id=PROFILE)
            rows = [(PATHS[50],self.batch,scope,digest(canonical(scope)),None,self.observed,
                     "lx-ads/3.0.0","response","captured",2,self.claimed,self.claimed,self.verified)]
            return SimpleNamespace(fetchall=lambda:rows if self.received else [])
        if "WITH chosen AS" in query:
            rows = [(self.batch,1,dict(sid=SID,offset=0),1,self.claimed,1,1,True,self.first),
                    (self.batch,2,dict(sid=SID,offset=1),self.claimed-1,self.claimed,
                     self.claimed-1,self.claimed-1,True,self.observed)]
            return SimpleNamespace(fetchall=lambda:rows)
        if query == roster._REPORT:
            self.assertEqual(args,(SHOP,SID,PROFILE,self.ref.scope_id,self.ref.batch_id,self.day))
            self.assertNotIn("clicks",query)
            self.assertNotIn("cost",query)
            self.assertNotIn("impressions",query)
            return SimpleNamespace(fetchall=lambda:[row[:4] for row in self.report])
        self.assertEqual(query,roster._SETTINGS.replace("v6.ods_record ", "v6.ods_record_resolved "))
        self.assertEqual(args,(PROFILE,str(SID),self.batch))
        self.assertNotIn("state",query)
        return SimpleNamespace(fetchall=lambda:self.config)

    def discover(self, **changes):
        self.batches.return_value = {(self.day,PRODUCT,""):replace(self.ref, **changes)}
        with patch("v6_settings_reuse.installed",return_value=True):
            return roster.discover(self,self.ctx,PROFILE,self.day)

    def test_d0_intraday_and_closed_d1_d2_use_their_own_receipt_day(self):
        for anchor in (DAY,date(2026,11,2),date(2026,3,9)):
            for age in (0,1,2):
                with self.subTest(anchor=anchor,age=age):
                    self.setup_dates(anchor,anchor-timedelta(days=age))
                    self.assertEqual(self.discover(),(7,90,int(LARGE)))
                    self.assertEqual(self.batches.call_args.args,(self,self.ctx,self.day,self.day,PROFILE,[PRODUCT]))
                    self.assertEqual(self.member.call_args.args[-2:],(self.day,self.day))
                    self.assertEqual(self.discover(reason=None if not age else "intraday_as_of_release"),())
                    if age:
                        self.assertEqual(self.discover(first_received_at=bounds(self.day)[1]-timedelta(seconds=1)),())

    def test_covering_only_other_dates_or_an_unverified_header_is_not_enough(self):
        for change in (dict(state="empty"), dict(state="partial"), dict(state="intraday_only"),
                       dict(source="extracted"), dict(day=DAY-timedelta(days=1)), dict(variant="keyword"),
                       dict(first_received_at=None), dict(received_at=STAMP+timedelta(seconds=1)),
                       dict(first_received_at=bounds(DAY)[0]-timedelta(seconds=1)), dict(rows=4)):
            self.assertEqual(self.discover(**change),())
        self.received = False
        self.assertEqual(self.discover(),())
        self.received,self.verified = True,False
        self.assertEqual(self.discover(),())
        self.verified=True
        self.first=bounds(DAY)[0]-timedelta(seconds=1)
        self.assertEqual(self.discover(),())
        self.first=self.observed=STAMP+timedelta(seconds=1)
        self.assertEqual(self.discover(),())

    def test_ad_clock_can_advance_without_replacing_product_membership(self):
        product=STAMP-timedelta(hours=2)
        self.ctx.update(product_published=product,ad_cutoff=STAMP)
        self.assertEqual(self.discover(),(7,90,int(LARGE)))
        self.assertEqual(self.batches.call_args.args[1]["published"],STAMP)
        self.assertEqual(self.member.call_args.args[1]["published"],product)
        self.ctx.update(product_published=STAMP+timedelta(seconds=1))
        with self.assertRaises(InvalidEvidence):
            self.discover()

    def test_missing_or_inconsistent_membership_disables_the_whole_read(self):
        self.members.pop((DAY, CHILD))
        self.assertEqual(self.discover(),())
        self.members[DAY,CHILD] = next(p for p in focus.PARENTS if CHILD not in focus.members(p))
        self.assertEqual(self.discover(),())

    def test_a_single_unapproved_sibling_on_either_side_vetoes_whole_campaign(self):
        for child in (None,"",FOREIGN):
            self.config.append(("90","201","2001",child,True))
            self.claimed+=1
            self.assertEqual(self.discover(),(7,int(LARGE)))
            self.config.pop()
            self.claimed-=1
            self.report.append(("90","201","2001",child,False))
            self.assertEqual(self.discover(rows=len(self.report)),(7,int(LARGE)))
            self.report.pop()
        self.config.append(("90","201","2001",SIBLING,True))
        self.claimed+=1
        self.assertEqual(self.discover(),(7,90,int(LARGE)))
        self.report.append(("90","201","2001",SIBLING,True))
        self.assertEqual(self.discover(rows=len(self.report)),(7,90,int(LARGE)))

    def test_wrong_identity_never_launches_a_read_and_zero_traffic_is_not_missing(self):
        for bad in (("90","101",None,CHILD,True), ("90","101","1001",SIBLING,True),
                    ("90","999","1001",CHILD,True), ("90","101","1001",CHILD,False),
                    ("5","201","2001",CHILD,True)):
            self.config[0] = bad
            self.assertEqual(self.discover(),(7,int(LARGE)))
        self.config = list(self.report)
        self.report[0] = (*self.report[0][:4],False)
        self.assertEqual(self.discover(),(7,90,int(LARGE)))
        self.config.pop()
        self.assertEqual(self.discover(),())

    def test_campaign_conflicts_and_duplicates_never_cross_authorize(self):
        self.config.append(("90","102","2001",CHILD,True))
        self.claimed+=1
        self.assertEqual(self.discover(),(7,))
        self.config[-1]=self.config[0]
        self.assertEqual(self.discover(),(7,int(LARGE)))
        self.config[-1]=(None,"999","2001",CHILD,True)
        self.assertEqual(self.discover(),())

    def test_invalid_sibling_cannot_hide_a_conflicting_campaign_owner(self):
        # Any recognizable group or ad ID must agree across all source rows,
        # even when the other field, child or scope flag is unusable.
        for sibling in (("5","101","2001",FOREIGN,True), ("5","103","1001",FOREIGN,True),
                        ("5","101",None,CHILD,True), ("5",None,"1001",CHILD,True),
                        ("5","101","2001",CHILD,False), ("5","201","1001",CHILD,False)):
            for table in ("roster","report"):
                if table=="report" and sibling[-1] is False:
                    continue  # The scope flag is specific to the settings view.
                for prepend in (True,False):
                    with self.subTest(row=sibling,source=table,prepend=prepend):
                        config=list(self.config)
                        report=[r[:4] for r in self.report]
                        target=config if table=="roster" else report
                        target.insert(0 if prepend else len(target),sibling if table=="roster" else sibling[:4])
                        allowed=roster._exclusive(report,config,PROFILE,focus.CHILDREN)
                        self.assertEqual(allowed, (int(LARGE),) if sibling[1]=="103" else (7,int(LARGE)))

    def test_unbound_requests_fail_before_loading_either_report(self):
        for changes in (dict(store_id="other"),dict(sid=22),dict(stage="verified"),dict(release_kind="legacy"),
                        dict(scope_id="other"),dict(manifest_sha256=digest("foreign")),dict(release_id=42)):
            with self.assertRaises(InvalidEvidence):
                roster.discover(self,dict(self.ctx,**changes),PROFILE,DAY)
        for profile,d in (("123",DAY),(PROFILE,DAY-timedelta(days=3)),(PROFILE,DAY+timedelta(days=1))):
            with self.assertRaises(InvalidEvidence):
                roster.discover(self,self.ctx,profile,d)
        self.batches.assert_not_called()
        self.member.assert_not_called()
