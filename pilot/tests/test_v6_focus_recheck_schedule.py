"""Synthetic Beijing clock, publication and transport. No database, timers or live requests."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import os
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import v6_focus_recheck as review
import v6_focus_recheck_schedule as schedule
from v6_metrics import InvalidEvidence, PT


START=datetime(2026,12,31,7,tzinfo=schedule.BEIJING).astimezone(timezone.utc)
SCOPE=("GOTONOVO-US",42,"697")
AGES=[*range(1,15),30,60]


class MorningReview(TestCase):
    def setUp(self):
        self.at=START
        self.db=MagicMock(closed=False)
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.reader=Mock()
        self.reader.read.side_effect=self.read
        self.held=set()
        self.sends=[]
        self.pauses=[]
        self.failure={}
        self.version=1_000_000_005
        self.before_wire=False
        self.enterContext(patch.dict(os.environ,RUIYI_PRODUCT_PACING="1",RUIYI_RECHECK_RELEASE="0"))
        self.enterContext(patch.object(review.focus,"independent",return_value=False))
        self.enterContext(patch.multiple(review.cap,_service=lambda db:None,
            snapshot=lambda db:nullcontext(),_clock=lambda db:self.at))
        self.enterContext(patch.multiple(review.job,_capacity=lambda db:None,snapshot=lambda db:nullcontext(),
            bound=lambda db:SCOPE,_clock=lambda db:self.at,_openapi_priority=lambda db,scope:None))
        self.enterContext(patch.multiple(review.primary,session=lambda:nullcontext(),
            current_primary=lambda:self.reader))
        self.enterContext(patch.object(schedule.time,"sleep",side_effect=self.pause))
        self.capacity=self.enterContext(patch.object(schedule,"capacity"))
        self.enterContext(patch.multiple(review,_guard=self.lock,_plan=self.plan,_commit=self.commit,
                                         _capacity=lambda db:None,ticket=lambda:nullcontext(100)))
        self.enterContext(patch.object(review.api,"decode"))

    @contextmanager
    def lock(self,db,key):
        self.assertNotIn(key,self.held)
        self.held.add(key)
        try:
            yield
        finally:
            self.held.remove(key)

    def pause(self,delay):
        self.pauses.append(((self.at-START).total_seconds(),bool(self.held)))
        self.at+=timedelta(seconds=delay)

    def plan(self,db,scope,today,interval):
        self.assertEqual(today,START.astimezone(PT).date())
        head=dict(release_id=self.version,published=START)
        # An unchanged review creates no ledger row. Re-reading the plan
        # alone cannot prove which dates were already observed this morning.
        targets=review.targets(today,today-365*review.DAY,set(),interval)
        return {},head,targets,"b"*64

    def read(self,sid,day,children,guard):
        self.assertTrue(self.reader.single_attempt)
        self.assertEqual(children,sorted(review.focus.CHILDREN))
        self.assertEqual(len(children),28)
        self.assertIn(review.job.LOCK,self.held)
        guard()
        if self.before_wire and len(self.sends)==2:
            self.before_wire=False
            self.at=START+timedelta(seconds=265)
            guard()
        age=(START.astimezone(PT).date()-day).days
        self.sends.append((age,(self.at-START).total_seconds()))
        self.at+=timedelta(seconds=12)
        if age in self.failure:
            raise self.failure[age]
        return {},b"scoped synthetic response"

    def commit(self,db,scope,today,interval,window,plan,selected,observed,started):
        self.assertEqual(selected.keys(),observed.keys())
        self.assertEqual(plan[1]["release_id"],self.version)
        day,=selected
        if selected[day]==1:
            self.version+=1
        return dict(release_id=self.version,days=[dict(day=str(day))])

    def test_beijing_time_stays_fixed_through_both_pacific_offsets(self):
        for month,hour in ((1,15),(7,16)):
            at=START.replace(month=month,day=15)
            self.assertTrue(schedule.morning(at))
            self.assertEqual(at.astimezone(PT).hour,hour)
            self.assertFalse(schedule.morning(at-timedelta(seconds=1)))
            self.assertFalse(schedule.morning(at+timedelta(minutes=1)))
            self.assertEqual(review.job._reserved(self.db,dict(now=at,scope=SCOPE)),"hourly_priority")

    def test_two_waves_preserve_no_change_dates_and_release_all_locks_for_other_jobs(self):
        result=review.run(self.db)
        self.assertEqual((result["status"],result["rows"],result["pending"]),("revised",448,[]))
        self.assertEqual([n for n,_ in self.sends],AGES)
        self.assertEqual(len(result["phases"]),2)
        self.assertTrue(all(151<=t<265 or 2011<=t<2605 for _,t in self.sends))
        self.assertFalse(self.held)
        self.assertTrue(any(360<t<1860 for t,_ in self.pauses))
        self.assertFalse(any(active for t,active in self.pauses if t<90 or 300<t<1950))
        self.assertEqual(result["quota_wait_ms"],1600)

    def test_guard_after_quota_wait_defers_only_unsent_requests(self):
        self.before_wire=True
        result=review.run(self.db)
        self.assertEqual([v["days"] for v in result["phases"]],[2,14])
        self.assertEqual([n for n,_ in self.sends],AGES)
        self.assertEqual(result["failures"],[])
        self.assertGreaterEqual(self.sends[2][1],2011)

    def test_slow_intraday_owner_finishes_before_the_quiet_minute_starts(self):
        @contextmanager
        def occupied(db,key):
            if key==review.job.LOCK and self.at<START+timedelta(seconds=111):
                raise InvalidEvidence("focus_publisher_busy")
            with self.lock(db,key):
                yield
        with patch.object(review,"_guard",occupied):
            result=review.run(self.db)
        self.assertEqual(result["rows"],448)
        self.assertEqual(self.sends[0],(1,111+schedule.QUIET))
        self.assertEqual([n for n,_ in self.sends],AGES)

    def test_local_failure_stays_pending_but_is_never_replayed_in_the_second_window(self):
        self.failure[3]=InvalidEvidence("focus_ratio_mismatch")
        result=review.run(self.db)
        self.assertEqual([n for n,_ in self.sends],AGES)
        self.assertEqual((result["status"],result["rows"]),("partial",420))
        self.assertEqual(result["pending"],[str(START.astimezone(PT).date()-3*review.DAY)])
        self.assertFalse(self.held)

    def test_uncertain_transport_stops_the_entire_service(self):
        self.failure[2]=InvalidEvidence("primary_temporarily_unavailable")
        result=review.run(self.db)
        self.assertEqual([n for n,_ in self.sends],[1,2])
        self.assertEqual(len(result["phases"]),1)
        self.assertEqual(result["status"],"partial")
        self.assertEqual(len(result["pending"]),15)
        self.assertFalse(self.held)

    def test_concurrent_sp_or_capacity_failure_prevents_dispatch(self):
        self.db.execute.return_value.fetchone.return_value=(False,)
        result=review.run(self.db)
        self.assertEqual(result["failures"][0]["reason"],"collector_busy")
        self.assertEqual(self.sends,[])
        self.at=START
        self.capacity.side_effect=InvalidEvidence("projection_capacity")
        with self.assertRaisesRegex(InvalidEvidence,"projection_capacity"):
            review.run(self.db)
        self.assertEqual(self.sends,[])

    def test_plan_and_operator_range_never_borrow_the_morning_window(self):
        day=START.astimezone(PT).date()-review.DAY
        interval=(day,day)
        plan=review.run(self.db,interval=interval,plan_only=True)
        self.assertEqual(plan["status"],"planned")
        with self.assertRaisesRegex(review.job._Deferred,"hourly_priority"):
            review.run(self.db,interval=interval,pin=plan["plan"])
        self.assertFalse(self.sends or self.pauses)

    def test_manual_due_outside_seven_uses_the_existing_safe_window(self):
        self.at=START+timedelta(minutes=33)
        result=review.run(self.db)
        self.assertEqual(result["status"],"revised")
        self.assertEqual([age for age,t in self.sends],AGES)
        self.assertNotIn("phases",result)

    def test_only_drained_release_due_can_cross_the_standard_five_minute_budget(self):
        def slow(sid,day,children,guard):
            result=self.read(sid,day,children,guard)
            self.at+=timedelta(seconds=13)
            return result
        self.reader.read.side_effect=slow
        self.at=START+timedelta(minutes=12)
        with patch.dict(os.environ,RUIYI_RECHECK_RELEASE="1"):
            result=review.run(self.db)
        self.assertEqual((result["status"],result["rows"]),("revised",448))
        self.assertEqual([n for n,_ in self.sends],AGES)
        self.assertNotIn("phases",result)
        self.sends.clear()
        self.at=START+timedelta(minutes=12)
        ordinary=review.run(self.db)
        self.assertEqual(ordinary["status"],"partial")
        self.assertEqual(ordinary["failures"][0]["reason"],"wait_expired")
        self.assertEqual(len(self.sends),12)

    def test_drained_release_cannot_override_minute_capacity_or_pacing(self):
        with patch.dict(os.environ,RUIYI_RECHECK_RELEASE="1",RUIYI_PRODUCT_PACING="0"):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_recheck_approval"):
                review.run(self.db)
        with patch.dict(os.environ,RUIYI_RECHECK_RELEASE="1"):
            for minute in (0,9,54,59):
                self.at=START+timedelta(minutes=minute)
                result=review.run(self.db)
                self.assertEqual(result["failures"][0]["reason"],"hourly_priority")
            self.at=START+timedelta(minutes=12)
            self.capacity.side_effect=InvalidEvidence("projection_capacity")
            result=review.run(self.db)
            self.assertEqual(result["failures"][0]["reason"],"projection_capacity")
        self.assertFalse(self.sends)

    def test_release_budget_remains_bounded_and_never_applies_to_operator_repairs(self):
        with patch.dict(os.environ,RUIYI_RECHECK_RELEASE="1"):
            self.at=START+timedelta(minutes=12)
            window=schedule.ReleaseWindow(self.db,SCOPE,self.at,self.pause,schedule.time.monotonic())
            self.at+=timedelta(seconds=719)
            window._before_rpc()
            self.at+=timedelta(seconds=1)
            with self.assertRaisesRegex(review.job._Deferred,"wait_expired"):
                window._before_rpc()
            day=START.astimezone(PT).date()-review.DAY
            with patch.object(schedule,"ReleaseWindow",side_effect=AssertionError("wrong schedule")):
                plan=review.run(self.db,interval=(day,day),plan_only=True)
                with patch.object(review,"_commit",return_value={"status":"reviewed"}):
                    review.run(self.db,interval=(day,day),pin=plan["plan"])
        self.assertEqual(len(self.sends),1)
