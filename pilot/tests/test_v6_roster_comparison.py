"""Per-campaign timing evidence and the bounded, release-pinned previous observation."""
from datetime import timedelta
from unittest import TestCase
from unittest.mock import patch

import test_v6_budget_endpoints as api
import test_v6_directory_timing as directory
import test_v6_timing_day as calendar
import test_v6_timing_roster_pin as pin
import v6_focus_timing as timing
import v6_timing_roster as roster
from v6_metrics import InvalidEvidence
from v6_release import manifest_hash
from v6_store import digest


DAY = timedelta(days=1)
END = api.s.DAY
MEMBERS = {"44":{(api.s.GID,"1",api.s.CHILD)}}
CODES = ("base_value_type","range_type","base_strategy")
NUMBERS = ("base_bid","base_top_percentage","base_product_page_percentage","base_rest_search_percentage")
EMPTY = dict.fromkeys((*CODES,*NUMBERS))


def extend(ctx, first, last, published):
    batches={first+DAY*n:digest(str(first+DAY*n)) for n in range((last-first).days+1)}
    ctx.update(first=first,last=last,published=published,batches=batches,
               manifest_sha256=manifest_hash(ctx["stage"],ctx["store_id"],ctx["scope_id"],batches))


class PerActivity(TestCase):
    def test_same_template_preserves_each_campaign_codes_zeros_and_scale(self):
        f=directory.DirectoryTiming()
        self.addCleanup(f.doCleanups)
        f.setUp()
        pages=f.add(directory.LO+directory.H,supplement=True)
        a,b=(p[-1][0][2]["templates"][0] for p in pages)
        a.update(base_value_type=0,range_type=3,base_strategy=0,base_bid="0.0000",
                 base_top_percentage="0",base_product_page_percentage=15,base_rest_search_percentage=None)
        b.update(base_value_type=999,range_type=0,base_strategy=1,base_bid="0.4300",
                 base_top_percentage="10.000",base_product_page_percentage=None,base_rest_search_percentage="0.0")
        rows=f.bindings()
        self.assertEqual(rows[directory.CID]["template_key"],rows[directory.SIBLING]["template_key"])
        t,=roster._group(rows,{cid:MEMBERS["44"] for cid in rows})
        self.assertTrue(set(EMPTY).isdisjoint(t))
        self.assertNotIn("template_fields",t)
        items={c["campaign_id"]:c["template_fields"] for c in t["campaigns"]}
        self.assertEqual(items[directory.SIBLING],dict(base_value_type=0,range_type=3,base_strategy=0,
            base_bid="0.0000",base_top_percentage="0",base_product_page_percentage="15",
            base_rest_search_percentage=None))
        self.assertEqual(items[directory.CID],dict(base_value_type=999,range_type=0,base_strategy=1,
            base_bid="0.4300",base_top_percentage="10.000",base_product_page_percentage=None,
            base_rest_search_percentage="0.0"))
        self.assertNotIn(a["uuid"],str(t))
        self.assertNotIn("template_fields",f.read()[directory.CID])

    def test_invalid_or_private_values_stay_unknown_without_alias_or_budget_fallback(self):
        f=directory.DirectoryTiming()
        self.addCleanup(f.doCleanups)
        f.setUp()
        pages=f.add(directory.LO+directory.H)
        fields=pages[1][-1][0][2]
        fields["templates"][0].update(base_value_type="1",range_type=-1,base_strategy=True,
            base_bid=directory.SCOPE[2],base_top_percentage=None,base_product_page_percentage="--",
            base_rest_search_percentage="=1+1")
        result=f.bindings()[directory.CID]
        self.assertEqual(result["template_fields"],EMPTY)
        self.assertNotIn(directory.SCOPE[2],str(result))
        self.assertEqual(result["base_budget"],"5.00")
        self.assertEqual(timing.binding_fields(dict(range_type=1000,base_bid="1e-5")),EMPTY)

    def test_old_binding_never_discloses_private_data_or_manufactures_values(self):
        old=calendar.binding(END-DAY,"15")
        for fields in ({},{"template_fields":{"uuid":"private-marker","base_bid":"-1"}}):
            t,=roster._group({"44":dict(old,**fields)},MEMBERS)
            self.assertEqual(t["campaigns"][0]["template_fields"],EMPTY)
            self.assertNotIn("private-marker",str(t))


class PreviousDay(TestCase):
    def setUp(self):
        self.api=api.BudgetEndpoints()
        self.addCleanup(self.api.doCleanups)
        self.api.setUp()
        self.db,self.ctx=self.api.db,self.api.ctx
        extend(self.ctx,END-45*DAY,END,self.ctx["published"])
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.sql_result=self.db.execute.return_value.fetchall
        self.sql_result.return_value=[]
        self.confirm=self.enterContext(patch.object(roster,"confirmed",return_value=MEMBERS))
        self.fallback=self.enterContext(patch.object(roster,"_reported",return_value={}))
        self.read=self.enterContext(patch.object(timing,"directory_bindings",side_effect=self.bindings))

    def bindings(self,db,ctx,scope,day,page):
        self.assertEqual((db,ctx,scope,page),(self.db,self.ctx,api.s.SCOPE,{"44"}))
        self.assertEqual(self.confirm.call_args.args[-1],day)
        return {"44":calendar.binding(day,"15")}

    def request(self,before=END):
        return self.api.client.get(api.ROSTER,params=dict(api.PIN,before_day=str(before)))

    def lookup(self,before=END):
        response=self.request(before)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"no-store")
        data=response.json()
        self.assertEqual(data["release_id"],self.ctx["release_id"])
        self.assertEqual(data["before_day"],str(before))
        self.assertEqual(data["search_first_day"],str(max(self.ctx["first"],before-30*DAY)))
        self.assertEqual(data["day"],str(END))
        self.assertIsNone(data["rule_definition"])
        return data

    def test_skip_unproved_days_and_read_only_real_candidates(self):
        before=END-2*DAY
        candidates=[before-i*DAY for i in (1,4,11,13,20,30)]
        self.sql_result.return_value=[(d,) for d in candidates]
        self.confirm.side_effect=[{},InvalidEvidence("invalid_negative_roster"),MEMBERS,{},MEMBERS]
        self.fallback.side_effect=[{},MEMBERS]
        self.read.side_effect=[{},{"44":calendar.binding(candidates[3],"15")}]
        answer=self.lookup(before)
        self.assertEqual(answer["status"],"ready")
        self.assertEqual(answer["requested_day"],str(candidates[3]))
        self.assertEqual(answer["observed_day"],str(candidates[3]))
        self.assertEqual(answer["membership_basis"],"daily_product_report")
        self.assertEqual(answer["templates"][0]["campaigns"][0]["template_fields"],EMPTY)
        self.assertEqual([c.args[-1] for c in self.confirm.call_args_list],candidates[:4])
        self.assertEqual([c.args[-2] for c in self.read.call_args_list],candidates[2:4])
        self.assertEqual(self.sql_result.call_count,1)
        sql,args=self.db.execute.call_args.args
        self.assertIn("ORDER BY c.first_day DESC LIMIT 30",sql)
        self.assertIn("s.verified_at<=%(cutoff)s",sql)
        self.assertEqual((args["first"],args["last"],args["cutoff"],args["version"]),
                         (before-30*DAY,before-DAY,self.ctx["published"],self.ctx["release_id"]))

    def test_lower_bound_is_inclusive_and_misses_do_not_claim_observation(self):
        for before in (END,self.ctx["first"]+2*DAY):
            lower=max(self.ctx["first"],before-30*DAY)
            self.sql_result.return_value=[(lower,)]
            found=self.lookup(before)
            self.assertEqual((found["requested_day"],found["observed_day"]),(str(lower),str(lower)))
        self.sql_result.reset_mock()
        self.confirm.reset_mock()
        for before in (self.ctx["first"],END):
            self.sql_result.return_value=[]
            missing=self.lookup(before)
            self.assertEqual((missing["status"],missing["templates"]),("unavailable",[]))
            self.assertTrue({"requested_day","observed_day","membership_basis"}.isdisjoint(missing))
        self.sql_result.assert_called_once()
        self.confirm.assert_not_called()

    def test_wrong_day_conflicting_campaign_or_unverified_membership_cannot_bleed(self):
        self.sql_result.return_value=[(END-DAY,),(END-2*DAY,),(END-3*DAY,)]
        self.confirm.side_effect=[{},MEMBERS,MEMBERS]
        self.fallback.return_value=MEMBERS
        self.read.side_effect=[{"44":calendar.binding(END,"99")},{"88":calendar.binding(END-2*DAY,"88")},{}]
        data=self.lookup()
        self.assertEqual((data["status"],data["templates"]),("unavailable",[]))
        self.assertTrue({"requested_day","observed_day","membership_basis"}.isdisjoint(data))

    def test_malformed_conflicting_and_out_of_range_dates(self):
        query=dict(api.PIN,before_day=str(END))
        for params in (dict(query,observed_day=str(END)),[*query.items(),("before_day",str(END))],
                       dict(query,extra="1"),dict(query,before_day="20260230"),
                       dict(query,before_day=str(END).replace("-","")),dict(query,before_day=""),
                       dict(query,before_day=str(END)+"T00:00:00")):
            self.assertEqual(self.api.client.get(api.ROSTER,params=params).status_code,422)
        self.api.connect.assert_not_called()
        for before in (self.ctx["first"]-DAY,END+DAY):
            self.assertEqual(self.request(before).status_code,422)
        self.sql_result.assert_not_called()
        self.confirm.assert_not_called()

    def test_outside_date_and_authorization_fail_closed(self):
        for day in (END,END-31*DAY):
            self.sql_result.return_value=[(day,)]
            self.assertEqual(self.request().status_code,503)
        self.confirm.assert_not_called()
        self.sql_result.return_value=[(END-DAY,),(END-2*DAY,)]
        for reason,status in (("store_not_authorized",403),("focus_release_unavailable",409)):
            self.confirm.side_effect=InvalidEvidence(reason)
            self.assertEqual(self.request().status_code,status)
        self.assertEqual(self.confirm.call_count,2)
        self.read.assert_not_called()
        self.fallback.assert_not_called()


class PreviousDayPostgres(TestCase):
    def test_only_prior_complete_pinned_observations_in_search_window(self):
        f=pin.TimingRosterPin()
        self.addCleanup(f.doCleanups)
        f.setUp()
        extend(f.ctx,pin.DAY-40*DAY,pin.DAY,pin.CUT)
        f.hour("current")
        f.hour("duplicate-date",day=pin.OLD,at=pin.CUT-DAY+pin.SECOND)
        for offset, change in ((2,dict(empty=True)),(3,dict(partial=True)),(4,dict(profile="88")),
                               (5,dict(error="rejected")),(30,{}),(31,{})):
            f.hour("day"+str(offset),day=pin.DAY-offset*DAY,at=pin.CUT-offset*DAY,**change)
        f.confirm.side_effect=[{},MEMBERS]
        with patch.object(roster,"_reported",return_value={}), \
             patch.object(timing,"directory_bindings",return_value={"44":calendar.binding(pin.DAY-30*DAY,"17")}):
            prior=roster.read(f.db,f.ctx,before_day=pin.DAY)
        self.assertEqual(prior["observed_day"],pin.DAY-30*DAY)
        self.assertEqual([c.args[-1] for c in f.confirm.call_args_list],[pin.OLD,pin.DAY-30*DAY])

    def test_supplement_sealed_after_the_requested_publication_remains_invisible(self):
        f=pin.TimingRosterPin()
        self.addCleanup(f.doCleanups)
        f.setUp()
        future=pin.DAY+DAY
        extend(f.ctx,pin.OLD,future,pin.CUT+DAY)
        f.supplement(verified=pin.CUT+DAY+pin.SECOND)
        f.confirm.return_value=MEMBERS
        with patch.object(timing,"directory_bindings",return_value={"44":calendar.binding(pin.OLD,"18")}):
            data=roster.read(f.db,f.ctx,before_day=future)
        self.assertEqual(data["observed_day"],pin.OLD)
        f.confirm.assert_called_once_with(f.db,f.ctx,(pin.STORE,pin.SID,pin.PROFILE),pin.OLD)
