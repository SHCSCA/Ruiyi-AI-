"""Explicit PT calendar reads never replace a missing day with another binding."""
from datetime import timedelta
from unittest import TestCase
from unittest.mock import MagicMock,patch

from starlette.datastructures import QueryParams

import test_v6_budget_endpoints as api
import test_v6_timing_roster_pin as pin
import v6_ad_routes as ads
import v6_focus as focus
import v6_focus_settings as settings
import v6_timing_roster as roster
from v6_metrics import InvalidEvidence


def binding(day,amount):
    return dict(template_key="f"*64,name="Synthetic",template_type=2,status=1,is_valid=1,
                timezone="America/Los_Angeles",start_date="2026-01-01 00:00:00",
                end_date="2026-12-31 23:59:59",campaign_name="Campaign",
                base_budget=amount,daily_budget="1.00",serving_status=None,
                observed_at=f"{day}T01:00:00-08:00",phase="hour")


class TimingDay(TestCase):
    def setUp(self):
        self.api=fixture=api.BudgetEndpoints()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.query=dict(api.PIN,observed_day=str(api.s.PRIOR))

    def test_reject_ambiguous_noncanonical_and_unrelated_requests(self):
        self.assertTrue(focus.permits(api.ROSTER,QueryParams(self.query)))
        for params in ([*self.query.items(),("observed_day",str(api.s.DAY))],
                       dict(self.query,report_date=str(api.s.DAY)),dict(self.query,observed_day="20261219"),
                       dict(self.query,observed_day="2026-12-19T00:00:00"),dict(self.query,observed_day="")):
            self.assertFalse(focus.permits(api.ROSTER,QueryParams(params)))
            self.assertEqual(self.api.client.get(api.ROSTER,params=params).status_code,422)
        self.assertFalse(focus.permits("/api/v2/sync/receipts",QueryParams(self.query)))
        for key in ("store_id","release_id"):
            self.assertFalse(focus.permits(api.ROSTER,QueryParams({k:v for k,v in self.query.items() if k!=key})))
        self.api.connect.assert_not_called()

    def test_outside_manifest_and_bad_calendar_days_are_not_read(self):
        for day in ("2026-02-30",str(api.s.PRIOR-timedelta(days=1)),str(api.s.DAY+timedelta(days=1))):
            with self.subTest(day=day),patch.object(roster,"confirmed") as approve:
                reply=self.api.client.get(api.ROSTER,params=dict(self.query,observed_day=day))
                self.assertEqual(reply.status_code,422)
                approve.assert_not_called()

    def test_prove_selected_day_and_reject_wrong_clock(self):
        day=api.s.PRIOR
        db,ctx=self.api.db,self.api.ctx
        db.execute.return_value.fetchone.return_value=(day,)
        members={"44":{(api.s.GID,"1",api.s.CHILD)}}
        with patch.object(roster,"confirmed",return_value=members) as confirm, \
                patch.object(roster.timing,"directory_bindings",return_value={"44":binding(day,"15")}) as read:
            reply=self.api.client.get(api.ROSTER,params=self.query)
            self.assertEqual(reply.status_code,200,reply.text)
            self.assertEqual(reply.headers["cache-control"],"no-store")
            d=reply.json()
            self.assertEqual((d["first_day"],d["day"],d["requested_day"],d["observed_day"]),
                             (str(day),str(api.s.DAY),str(day),str(day)))
            self.assertEqual(d["templates"][0]["campaigns"][0]["base_budget"],"15")
            confirm.assert_called_once_with(db,ctx,api.s.SCOPE,day)
            read.assert_called_once_with(db,ctx,api.s.SCOPE,day,{"44"})
            read.return_value={"44":binding(api.s.DAY,"10")}
            self.assertEqual(self.api.client.get(api.ROSTER,params=self.query).status_code,503)
            db.execute.return_value.fetchone.return_value=(api.s.DAY,)
            self.assertEqual(self.api.client.get(api.ROSTER,params=self.query).status_code,503)
            self.assertEqual(read.call_count,2)

    def test_missing_report_has_an_explicit_selection_and_no_claim_of_observation(self):
        self.api.db.execute.return_value.fetchone.return_value=(None,)
        with patch.object(roster,"confirmed") as confirm:
            d=self.api.client.get(api.ROSTER,params=self.query).json()
            self.assertEqual((d["requested_day"],d["status"],d["templates"]),(str(api.s.PRIOR),"unavailable",[]))
            self.assertNotIn("observed_day",d)
            confirm.assert_not_called()

    def test_never_use_daily_links_for_published_day_or_ordinary_latest_request(self):
        with patch.object(roster,"confirmed",return_value={}),patch.object(roster,"_reported") as other:
            d=self.api.client.get(api.ROSTER,params=dict(api.PIN,observed_day=str(api.s.DAY))).json()
            self.assertEqual(d["templates"],[])
            self.api.db.execute.return_value.fetchone.return_value=(api.s.PRIOR,)
            self.assertEqual(self.api.client.get(api.ROSTER,params=api.PIN).json()["templates"],[])
            other.assert_not_called()


class HistoricalLinks(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.ctx=dict(first=pin.OLD,last=pin.DAY,batches=pin.BATCHES,published=pin.CUT,release_id=pin.VERSION)
        self.a,self.b=sorted(focus.members(api.s.PARENT))[:2]
        self.keys=[(pin.OLD,str(x),"191") for x in range(1,204)]
        self.proof=ads.Batch(pin.OLD,ads.PRODUCT,"","captured","b"*64,"a"*64,
                             pin.CUT,source="response",rows=220,first_received_at=pin.CUT)
        self.lookup=self.enterContext(patch.object(settings,"focus_links",side_effect=self.links))

    def links(self,db,ctx,profile,period,q,*,campaign_wide=False,campaign_ids=None):
        self.assertEqual((db,ctx,profile,period),(self.db,self.ctx,pin.PROFILE,[pin.OLD]))
        self.assertEqual((q.start_date,q.end_date,q.profile_id),(pin.OLD,pin.OLD,pin.PROFILE))
        if campaign_wide:
            self.assertEqual(q.parent_asin,api.s.PARENT)
            self.assertTrue(campaign_ids and len(campaign_ids)<=200)
            # The second check vetoes a campaign if any sibling is not exclusive.
            keys=[k for k in self.keys if k[1] in campaign_ids and k[1]!="9"]
        else:
            self.assertIsNone(campaign_ids)
            self.assertIsNone(q.parent_asin)
            keys=self.keys
        return {k:([self.a,self.b],[self.a]) for k in keys},{pin.OLD:self.proof},{}

    def read(self):
        return roster._reported(self.db,self.ctx,(pin.STORE,pin.SID,pin.PROFILE),pin.OLD)

    def test_batch_and_veto_with_only_proven_products(self):
        result=self.read()
        self.assertEqual(self.lookup.call_count,3)
        self.assertEqual(len(result),202)
        self.assertNotIn("9",result)
        self.assertEqual(result["3"],{("191",None,self.a)})
        self.assertNotIn(self.b,str(result))

    def test_extracted_or_late_report_is_not_a_daily_proof(self):
        from dataclasses import replace
        for change in (dict(source="extracted"),dict(received_at=pin.CUT+pin.SECOND)):
            with patch.object(self,"proof",replace(self.proof,**change)),self.assertRaises(InvalidEvidence):
                self.read()

    def test_header_or_failed_settings_do_not_grant_access(self):
        self.db.execute.return_value.fetchone.return_value=(False,)
        self.assertEqual(self.read(),{})
        self.lookup.assert_not_called()


class ObservedDayPG(TestCase):
    def setUp(self):
        self.fixture=f=pin.TimingRosterPin()
        self.addCleanup(f.doCleanups)
        f.setUp()  # Isolated test_* only, temporary tables in a rollback-only transaction.

    def test_exact_history_with_newer_report_and_supplement(self):
        f=self.fixture
        f.supplement()
        f.confirm.return_value={"44":{(api.s.GID,"1",api.s.CHILD)}}
        def sources(db,ctx,scope,day,page):
            self.assertEqual(page,{"44"})
            self.assertEqual(f.confirm.call_args.args[-1],day)
            return {"44":binding(day,"10" if day==pin.DAY else "15")}
        with patch.object(roster.timing,"directory_bindings",side_effect=sources):
            current=roster.read(f.db,f.ctx)
            self.assertEqual(current["observed_day"],pin.DAY)
            self.assertNotIn("requested_day",current)
            old=roster.read(f.db,f.ctx,pin.OLD)
            self.assertEqual((old["day"],old["observed_day"],old["requested_day"]),(pin.DAY,pin.OLD,pin.OLD))
            self.assertEqual(old["templates"][0]["campaigns"][0]["base_budget"],"15")
            self.assertEqual(current["templates"][0]["campaigns"][0]["base_budget"],"10")

    def test_day_without_a_sealed_run_never_falls_back_to_older_report(self):
        f=self.fixture
        f.hour("late",finished=pin.CUT+pin.SECOND)
        f.supplement(verified=pin.CUT+pin.SECOND)
        value=roster.read(f.db,f.ctx,pin.DAY)
        self.assertEqual((value["requested_day"],value["templates"],value["status"]),(pin.DAY,[],"unavailable"))
        self.assertNotIn("observed_day",value)
        f.confirm.assert_not_called()
        f.assert_pinned(pin.OLD)

    def test_confirmed_day_uses_report_only_without_either_settings_header(self):
        f=self.fixture
        f.db.execute("""CREATE TABLE v6.sys_batch (store_id text,sid bigint,endpoint text,
                         first_day date,received_at timestamptz,state text)""")
        links={(pin.OLD,"44","123"):([api.s.CHILD],[api.s.CHILD])}
        ref=ads.Batch(pin.OLD,ads.PRODUCT,"","captured","e"*64,"a"*64,pin.CUT,
                      source="response",rows=1,first_received_at=pin.CUT)
        with patch.object(settings,"focus_links",return_value=(links,{pin.OLD:ref},{})) as reports, \
                patch.object(roster.timing,"directory_bindings",return_value={"44":binding(pin.OLD,"15")}) as rows:
            got=roster.read(f.db,f.ctx,pin.OLD)
            self.assertEqual(got["observed_day"],pin.OLD)
            self.assertEqual(got["membership_basis"],"daily_product_report")
            self.assertEqual(got["templates"][0]["campaigns"][0]["children"],[api.s.CHILD])
            self.assertEqual(reports.call_count,2)
            self.assertEqual(rows.call_args.args[-1],{"44"})
            for ep in (48,50):
                with f.db.transaction(force_rollback=True):
                    f.db.execute("INSERT INTO v6.sys_batch VALUES (%s,%s,%s,%s,%s,'conflict')",
                                 (pin.STORE,pin.SID,roster.campaigns.PATHS[ep],pin.OLD,pin.CUT-pin.SECOND))
                    reports.reset_mock()
                    got=roster.read(f.db,f.ctx,pin.OLD)
                    self.assertEqual((got["status"],got["templates"]),("unavailable",[]))
                    reports.assert_not_called()
