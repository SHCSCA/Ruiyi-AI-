"""Offline coverage for the authorized-campaign budget read, with real row replay."""
from dataclasses import replace
from datetime import date,datetime,timedelta
import unittest
from unittest.mock import Mock,patch

import test_v6_native_operations as fixture
import v6_campaign_budget_log as log
from v6_metrics import InvalidEvidence,PT


native,ads=log.native,log.native.ads
DAY,SCOPE,CID=fixture.DAY,fixture.SCOPE,fixture.CAMPAIGN
HOUR=timedelta(hours=1)
D=timedelta(days=1)
ROLE="campaigns"


def event(clock="06:00:00",origin="TimingTactics",old="1.00",new="20.00",day=DAY,**extra):
    def side(value):return [fixture.field("BUDGET_AMOUNT",value)]
    return fixture.operation(operate_time=f"{day} {clock}",function_name=origin,
        operate_before=side(old),operate_after=side(new),**extra)


class TestCampaignBudget(unittest.TestCase):
    def setUp(self):
        self.refs=fixture.batches()
        self.rows=[]
        self.queries=[]
        self.db=Mock()
        self.db.execute.side_effect=self.query
        self.select=self.enterContext(patch.object(ads,"select_batches",side_effect=self.selected))
        self.enterContext(patch.object(log.focus,"independent",return_value=True))
        self.enterContext(patch.object(native,"bound",return_value=SCOPE))
        self.ctx=fixture.CTX.copy()
        self.fold=False

    def selected(self,db,ctx,start,end,profile,endpoints):
        self.assertEqual((db,ctx,profile,endpoints),(self.db,self.ctx,SCOPE[2],[ads.LOG]))
        self.queries.append((start,end))
        return {k:v for k,v in self.refs.items() if start<=k[0]<=end}

    def query(self,sql,args):
        if sql==native._PERIODS:
            # The checked batch remains captured when a scoped fold veto is lifted.
            return [(r.batch_id,r.scope_id,r.variant,r.day,r.day,
                     "captured" if r.state=="unprojected" else r.state,r.received_at,r.contract_version)
                    for r in self.refs.values() if r.batch_id in args["bids"]]
        if sql==native._ROWS:
            self.assertEqual(set(args["roles"]),{ROLE})
            self.assertIsNone(args["group"])
            self.assertTrue(args["wide"])
            self.assertEqual(args["campaign"],CID)
            return [r for r in self.rows if r[0] in args["days"]]
        self.assertIn("sp_log_wall_clock",sql)
        self.assertEqual(args[0],CID)
        return Mock(fetchone=lambda:(self.fold,))

    def read(self,days=None):
        return log.read(self.db,self.ctx,SCOPE,CID,days if days is not None else {DAY})

    def test_mixed_fields_scheduled_manual_other_and_no_change_in_clock_order(self):
        multi=event("15:10:25","WebPage","20.00","10.00")
        multi["operate_before"].append(fixture.field("STATUS","ENABLED"))
        multi["operate_after"].append(fixture.field("STATUS","PAUSED"))
        records=[multi,event("23:03:01","TimingTactics","10.00","1.00"),
                 event(),event("13:01:01","history","20.0","20.00"),
                 event("13:01:02","WebPage","20.00","20.00"),
                 event("02:00:00",change_type="create"),
                 fixture.operation(operate_before=[fixture.field("IN_BUDGET","true")],
                                   operate_after=[fixture.field("IN_BUDGET","false")])]
        for ordinal,record in enumerate(records,1):
            self.rows.extend(fixture.projected(record,row=ordinal))
        del self.refs[DAY,ads.LOG,"adGroups"]
        found=self.read()[DAY]
        self.assertEqual(set(found),{"status","received_at","events"})
        self.assertEqual(found["status"],"received")
        self.assertEqual(found["received_at"],fixture.STAMP.astimezone(PT).isoformat(timespec="seconds"))
        self.assertEqual([r["origin"] for r in found["events"]],["schedule","other","manual","manual","schedule"])
        self.assertEqual([r["changed"] for r in found["events"]],[True,False,False,True,True])
        self.assertEqual(found["events"][3],dict(at=f"{DAY}T15:10:25-08:00",origin="manual",
                                               before="20.00",after="10.00",changed=True))
        self.assertNotIn("Private Operator",str(found))
        self.assertNotIn(SCOPE[2],str(found))
        self.assertTrue(all(set(r)=={"at","origin","changed","before","after"} for r in found["events"]))

    def test_explicit_campaign_toggles_do_not_change_the_budget_feed(self):
        def state(at,old,new):
            return fixture.operation(operate_time=f"{DAY} {at}",function_name="WebPage",
                operate_before=[fixture.field("STATUS",old)],operate_after=[fixture.field("STATUS",new)])
        both=event("07:12:09")
        both["operate_before"].append(fixture.field("STATUS","PAUSED"))
        both["operate_after"].append(fixture.field("STATUS","ENABLED"))
        rows=[state("18:23:56","enabled","paused"),both,event("23:02:11",old="10",new="1"),
              state("14:00:00","enabled","enabled"),state("15:00:00","paused","archived")]
        for i,x in enumerate(rows,1):
            self.rows.extend(fixture.projected(x,row=i))
        ordinary=self.read()[DAY]
        self.assertNotIn("state_events",ordinary)
        self.queries.clear()
        checked=log.read(self.db,self.ctx,SCOPE,CID,{DAY},include_states=True)[DAY]
        self.assertEqual(self.queries,[(DAY,DAY)])
        self.assertEqual(checked.pop("state_events"),[
            dict(at=f"{DAY}T07:12:09-08:00",origin="schedule",before="paused",after="enabled"),
            dict(at=f"{DAY}T18:23:56-08:00",origin="manual",before="enabled",after="paused")])
        self.assertEqual(checked,ordinary)
        self.assertEqual(len(checked["events"]),2)

    def test_status_without_a_unique_pair_or_outside_an_update_is_not_a_toggle(self):
        x=fixture.operation(operate_before=[fixture.field("STATUS","enabled")],
                            operate_after=[fixture.field("STATUS","paused")])
        for op in ("create","archive","update"):
            x["change_type"]=op
            if op=="update":
                x["operate_before"].append(fixture.field("STATUS","enabled"))
            self.assertIsNone(log._state_change(SCOPE,CID,(None,)*8+(x,[])))

    def test_missing_empty_selected_and_unverified_days_no_unauthorized_holes(self):
        dates={DAY,DAY-D,DAY-3*D,DAY-4*D}
        self.refs.update(fixture.batches(DAY-D,empty=True))
        self.refs.update(fixture.batches(DAY-3*D))
        self.refs.update(fixture.batches(DAY-4*D))
        key=DAY-3*D,ads.LOG,ROLE
        self.refs[key]=ads.Batch(*key)
        key=DAY-4*D,ads.LOG,ROLE
        self.refs[key]=replace(self.refs[key],state="missing",reason="empty_profile_unproven")
        data=self.read(dates)
        self.assertEqual(set(data),dates)
        self.assertEqual([data[x]["status"] for x in sorted(data)],["unverified","missing","empty","received"])
        self.assertIsNone(data[DAY-4*D]["received_at"])
        self.assertFalse(any(lo<=DAY-2*D<=hi for lo,hi in self.queries))
        self.assertTrue(all(not r["events"] for r in data.values()))

    def test_conflicting_projection_missing_value_and_late_page_fail_closed(self):
        entries=fixture.projected(event())
        corrupt=(*entries[0][:-2],False,entries[0][-1])
        for rows in ([corrupt],fixture.projected(event(old=None)),fixture.projected(event(new="invalid")),
                     fixture.projected(event(new=SCOPE[2])),entries+entries):
            self.rows=rows
            self.assertEqual(self.read()[DAY],dict(status="unverified",received_at=None,events=[]))
        key=DAY,ads.LOG,ROLE
        self.refs[key]=replace(self.refs[key],received_at=self.ctx["published"]+HOUR)
        self.assertEqual(self.read()[DAY]["status"],"unverified")

    def test_intraday_receipt_is_pinned_and_one_corrupt_day_does_not_block_its_neighbor(self):
        self.refs.update(fixture.batches(DAY+D))
        self.rows=fixture.projected(event())
        corrupt=fixture.projected(event("01:10:00",day=DAY+D),day=DAY+D,refs=self.refs)[0]
        self.rows.append((*corrupt[:-2],False,corrupt[-1]))
        data=self.read({DAY,DAY+D})
        self.assertEqual(data[DAY]["status"],"received")
        self.assertEqual(len(data[DAY]["events"]),1)
        self.assertEqual(data[DAY+D],dict(status="unverified",received_at=None,events=[]))
        self.rows[-1]=corrupt
        self.queries.clear()
        data=self.read({DAY,DAY+D})
        self.assertEqual(self.queries,[(DAY,DAY+D)])
        self.assertEqual(data[DAY+D]["events"][0]["at"],f"{DAY+D}T01:10:00-08:00")

    def test_only_the_campaign_shard_decides_daily_budget_availability(self):
        key=DAY,ads.LOG,ROLE
        self.refs[key]=fixture.batches(empty=True)[key]
        self.assertEqual(self.read()[DAY]["status"],"empty")
        self.refs[key]=replace(self.refs[key],source="extracted")
        self.assertEqual(self.read()[DAY]["status"],"unverified")
        self.refs[key]=ads.Batch(*key,state="intraday_only",reason="post_close_recapture_required")
        self.assertEqual(self.read()[DAY]["status"],"unverified")

    def test_open_day_original_cannot_be_mislabeled_as_missing_after_close(self):
        key=DAY,ads.LOG,ROLE
        ref=replace(self.refs[key],state="intraday_only",reason="post_close_recapture_required",
                    first_received_at=fixture.STAMP-D,received_at=fixture.STAMP-D)
        for end in (fixture.STAMP-D,fixture.STAMP):
            # Even a final post-midnight page does not close earlier pages.
            self.refs[key]=replace(ref,received_at=end)
            self.assertEqual(self.read()[DAY],dict(status="needs_close",received_at=None,events=[]))
        for values in (dict(source="extracted"),dict(reason=None),dict(first_received_at=None),
                       dict(received_at=self.ctx["published"]+HOUR),dict(batch_id=None),dict(rows=-1),
                       dict(first_received_at=fixture.STAMP-2*D)):
            self.refs[key]=replace(ref,**values)
            self.assertEqual(self.read()[DAY]["status"],"unverified")
        self.refs[key]=replace(ref,state="missing",reason="empty_profile_unproven",rows=0)
        self.assertEqual(self.read()[DAY]["status"],"unverified")
        self.refs[key]=ads.Batch(*key)
        self.assertEqual(self.read()[DAY]["status"],"missing")
        self.assertFalse(any(call.args[0]==native._ROWS for call in self.db.execute.call_args_list))

    def test_precise_budget_changes_and_numeric_equality_survive_source_replay(self):
        self.rows=fixture.projected(event(old="1.001",new="1.002"))
        self.rows+=fixture.projected(event("14:00:00",old="1.0020",new="1.002"),row=2)
        data=self.read()[DAY]
        self.assertEqual([(v["before"],v["after"],v["changed"]) for v in data["events"]],
                         [("1.001","1.002",True),("1.0020","1.002",False)])

    def test_fall_back_day_requires_campaign_specific_evidence_and_sorts_in_utc(self):
        day=date(2026,11,1)
        self.refs=fixture.batches(day)
        key=day,ads.LOG,ROLE
        self.refs[key]=replace(self.refs[key],state="unprojected",reason="ambiguous_pacific_time")
        self.assertEqual(self.read({day})[day],dict(status="ambiguous",received_at=None,events=[]))
        self.fold=True
        for n,t in enumerate(("01:02:00-08:00","01:59:59-07:00"),1):
            self.rows.extend(fixture.projected(event(t,day=day),row=n,day=day,refs=self.refs))
        self.assertEqual([r["at"] for r in self.read({day})[day]["events"]],
                         [f"{day}T01:59:59-07:00",f"{day}T01:02:00-08:00"])

    def test_same_second_no_fictional_sequence(self):
        self.rows=fixture.projected(event())+fixture.projected(event(origin="WebPage"),row=2)
        self.assertEqual(self.read()[DAY],dict(status="ambiguous",received_at=None,events=[]))

    def test_guard_rejects_cross_binding_and_bad_dates_before_receipts(self):
        for args in ((SCOPE,CID,{DAY+D*2}),(SCOPE,CID,{DAY-D*i for i in range(8)}),
                     (SCOPE,CID,{datetime.now(PT)}),((SCOPE[0],SCOPE[1],"999"),CID,{DAY}),
                     (SCOPE,SCOPE[2],{DAY}),(SCOPE,"invalid",{DAY})):
            with self.assertRaises(InvalidEvidence):
                log.read(self.db,self.ctx,*args)
        self.assertEqual(self.read(set()),{})
        self.select.assert_not_called()
