from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, MagicMock, patch

import test_v6_focus_capture as fixture
import v6_focus_job as job
import v6_lingxing_read as wire
from v6_metrics import InvalidEvidence

NOW=datetime(2026,12,16,8,24,0,tzinfo=timezone.utc)


class ScopedJob(TestCase):
    def setUp(self):
        self.db=MagicMock(closed=False)
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.enterContext(patch.object(job,"snapshot",return_value=nullcontext()))
        self.service=self.enterContext(patch.object(job,"_service"))
        self.cap=self.enterContext(patch.object(job,"_capacity"))
        self.time=self.enterContext(patch.object(job,"_clock",return_value=NOW))
        self.slot=self.enterContext(patch.object(job,"_reserved",return_value=None))
        self.binding=self.enterContext(patch.object(job,"bound",return_value=("GOTONOVO-US",2,"11")))
        self.enterContext(patch.object(job,"current",return_value=dict(store_id="GOTONOVO-US",sid=2,stage="preview")))
        self.read=self.enterContext(patch.object(job,"collect",side_effect=self.observe))
        self.enterContext(patch("v6_focus_release.head",return_value=None))

    def observe(self,db,day,*,reader=None):
        return dict(source="new",day=str(day),rows=28,at=NOW.isoformat(),
                    rate_check=dict(fields=84,rows=28,status="matched",zero_convention=2,different=0,unknown=0),
                    comparison=dict(status="matched",compared=196,different=0,release_id=564))

    def test_one_call_per_pacific_day_and_no_request_for_older_history(self):
        r=job.run(self.db)
        self.assertEqual(r["status"],"observed")
        self.assertEqual([row["day"] for row in r["results"]],["2026-12-16","2026-12-15","2026-12-14"])
        self.assertEqual(self.read.call_count,3)
        self.assertEqual(self.cap.call_count,3)
        self.assertIn("unlock",self.db.execute.call_args.args[0])

    def test_whole_store_override_not_allowed(self):
        with patch.object(job,"host_connection") as host:
            for bad in [[],["--all"],["--rolling","--all"],["--rolling","--day","2025-12-01"]]:
                self.assertEqual(job.main(bad),2)
            host.assert_not_called()
        self.binding.return_value=("foreign",2,"11")
        with self.assertRaises(InvalidEvidence):job.run(self.db)
        self.read.assert_not_called()

    def test_throttle_stops_the_round_and_surfaces_the_safe_reason(self):
        self.read.side_effect=InvalidEvidence("mcp_rate_limited")
        with patch.object(job,"host_connection",return_value=nullcontext(self.db)), \
                patch("v6_focus_release.publish") as publish,patch("builtins.print") as output:
            self.assertEqual(job.main(["--rolling"]),2)
        self.read.assert_called_once()
        publish.assert_not_called()
        self.assertIn('"reason":"mcp_rate_limited"',output.call_args.args[0])
        self.assertIn("unlock",self.db.execute.call_args.args[0])

    def test_only_local_contention_yields_with_bounded_wait(self):
        pause=Mock()
        self.slot.side_effect=["collector_busy","timing_priority",None,None,None]
        result=job.available_cycle(self.db,pause=pause)
        self.assertEqual((result["status"],pause.call_count,self.read.call_count),("observed",2,3))
        self.slot.side_effect=None
        self.slot.return_value="collector_busy"
        pause.reset_mock()
        self.read.reset_mock()
        self.assertEqual(job.available_cycle(self.db,pause=pause)["status"],"deferred")
        delays=[c.args[0] for c in pause.call_args_list]
        self.assertTrue(135<=sum(delays)<=150)
        self.assertTrue(all(0<d<=15 for d in delays))
        self.read.assert_not_called()
        self.slot.return_value=None
        pause.reset_mock()
        self.read.side_effect=InvalidEvidence("mcp_http_rejected")
        with self.assertRaises(InvalidEvidence):job.available_cycle(self.db,pause=pause)
        pause.assert_not_called()
        self.read.assert_called_once()

    def test_a_deferred_cycle_may_not_enter_the_next_hour(self):
        self.slot.return_value="collector_busy"
        fold=datetime(2026,11,1,8,22,tzinfo=timezone.utc)
        for start in (NOW,NOW-timedelta(hours=1),fold):
            pause=Mock()
            self.time.side_effect=[start,start,start+timedelta(hours=1)]
            report=job.available_cycle(self.db,pause=pause)
            self.assertEqual((report["status"],report["reason"]),("deferred","focus_hour_changed"))
            pause.assert_called_once()
            self.read.assert_not_called()

    def test_short_gap_after_ninety_seconds_resumes_the_same_date_outside_any_transaction(self):
        now=NOW
        transaction=False
        pauses=[]
        @contextmanager
        def snapshot(db):
            nonlocal transaction
            self.assertFalse(transaction)
            transaction=True
            try:
                yield
            finally:
                transaction=False
        def wait(seconds):
            nonlocal now
            self.assertFalse(transaction)
            self.assertEqual(self.read.call_count,1)
            pauses.append(seconds)
            now+=timedelta(seconds=seconds)
        def busy(db,p):
            self.assertTrue(transaction)
            if self.read.call_count==1 and (p["now"]-NOW).total_seconds()<105:
                return "collector_busy"
        self.time.side_effect=lambda db:now
        self.slot.side_effect=busy
        with patch.object(job,"snapshot",snapshot):
            result=job.available_cycle(self.db,pause=wait)
        self.assertEqual(result["status"],"observed")
        self.assertTrue(105<=sum(pauses)<=120)
        self.assertEqual([c.args[1] for c in self.read.call_args_list],
                         [NOW.astimezone(job.PT).date()-timedelta(days=i) for i in range(3)])
        self.assertEqual(self.cap.call_count,len(pauses)+3)
        calls=[c.args[0] for c in self.db.execute.call_args_list]
        self.assertEqual(sum("pg_try_advisory_lock" in s for s in calls),1)
        self.assertEqual(sum("pg_advisory_unlock" in s for s in calls),1)

    def test_wait_budget_is_shared_between_dates_and_partial_round_never_publishes(self):
        elapsed=0
        def quiet(db,p):
            if self.read.called or elapsed<85:
                return "collector_busy"
        def wait(delay):
            nonlocal elapsed
            elapsed+=delay
        self.time.side_effect=lambda db:NOW+timedelta(seconds=elapsed)
        self.slot.side_effect=quiet
        result=job.available_cycle(self.db,pause=wait)
        self.assertEqual((result["status"],result["reason"],len(result["results"])),
                         ("deferred","collector_busy",1))
        self.assertTrue(135<=elapsed<=150)
        self.read.assert_called_once()
        with patch.object(job,"host_connection",return_value=nullcontext(self.db)), \
             patch.object(job,"available_cycle",return_value=result),patch("v6_focus_release.publish") as publish, \
             patch("builtins.print"):
            self.assertEqual(job.main(["--rolling"]),3)
            publish.assert_not_called()

    def test_after_sleep_time_regression_overrun_and_guard_window_stop_without_network(self):
        pause=Mock()
        self.slot.return_value="collector_busy"
        for end in (NOW-timedelta(seconds=1),NOW+timedelta(seconds=151)):
            self.time.side_effect=[NOW,NOW,end]
            self.assertEqual(job.available_cycle(self.db,pause=pause)["status"],"deferred")
        self.time.side_effect=None
        with patch.object(job.time,"monotonic",side_effect=[100,100,100,251]):
            self.assertEqual(job.available_cycle(self.db,pause=pause)["reason"],"wait_expired")
        pause.reset_mock()
        self.time.return_value=NOW.replace(minute=53,second=59)
        self.assertEqual(job.available_cycle(self.db,pause=pause)["status"],"deferred")
        pause.assert_not_called()
        self.read.assert_not_called()

    def test_role_binding_and_capacity_rechecked_before_retry(self):
        self.slot.return_value="collector_busy"
        for guard in (self.service,self.cap):
            pause=Mock()
            guard.side_effect=[None,InvalidEvidence("access_lost")]
            with self.assertRaisesRegex(InvalidEvidence,"access_lost"):
                job.available_cycle(self.db,pause=pause)
            pause.assert_called_once()
            self.read.assert_not_called()
            guard.side_effect=None
        self.binding.side_effect=[("GOTONOVO-US",2,"11"),("GOTONOVO-US",2,"12")]
        with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_binding"):
            job.available_cycle(self.db,pause=Mock())
        self.read.assert_not_called()
        self.assertIn("unlock",self.db.execute.call_args.args[0])

    def test_only_approved_work_can_trigger_a_pause(self):
        for reason in ("services_unavailable","timing_offline","hourly_priority","unexpected_holder",
                       "untrusted_sensitive_diagnostic"):
            pause=Mock()
            self.slot.return_value=reason
            result=job.available_cycle(self.db,pause=pause)
            self.assertEqual(result["status"],"deferred")
            self.assertNotIn("sensitive",str(result))
            pause.assert_not_called()
        self.db.execute.return_value.fetchone.return_value=(False,)
        self.assertEqual(job.available_cycle(self.db,pause=pause)["status"],"busy")
        pause.assert_not_called()
        self.read.assert_not_called()

    def test_day_change_busy_or_unavailable_never_expand_scope(self):
        self.time.side_effect=[NOW,NOW,NOW+timedelta(hours=1)]
        result=job.run(self.db)
        self.assertEqual((result["status"],len(result["results"])),("deferred",1))
        self.time.side_effect=None
        self.read.reset_mock()
        self.db.execute.return_value.fetchone.return_value=(False,)
        self.assertEqual(job.run(self.db)["status"],"busy")
        self.read.assert_not_called()
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.slot.return_value="collector_busy"
        self.assertEqual(job.run(self.db)["status"],"deferred")
        self.read.assert_not_called()
        self.slot.return_value=None
        self.read.side_effect=InvalidEvidence("mcp_tool_unavailable")
        with self.assertRaises(InvalidEvidence):job.run(self.db)
        self.read.assert_called_once()
        self.assertIn("unlock",self.db.execute.call_args.args[0])

    def test_wrong_count_cannot_be_published(self):
        self.read.side_effect=lambda db,d:dict(self.observe(db,d),rows=1666)
        with self.assertRaises(InvalidEvidence):job.run(self.db)
        self.read.assert_called_once()

    def test_scheduled_release_requires_three_successful_days(self):
        from contextlib import redirect_stdout
        import io
        result=dict(status="observed",results=[dict(rate_status="matched") for _ in range(3)])
        with patch.object(job,"host_connection",return_value=nullcontext(self.db)), \
             patch.object(job,"run",return_value=result), \
             patch("v6_focus_release.publish",return_value={"status":"published"}) as pub, \
             redirect_stdout(io.StringIO()):
            self.assertEqual(job.main(["--rolling"]),0)
            pub.assert_called_once_with(self.db)
            pub.reset_mock()
            result["status"]="review"
            result["results"][1]["rate_status"]="different"
            self.assertEqual(job.main(["--rolling"]),3)
            result["results"].pop(1)
            self.assertEqual(job.main(["--rolling"]),3)
            pub.assert_not_called()

    def test_differences_mark_review_without_changing_original_values(self):
        def changed(db,day):
            entry=self.observe(db,day)
            entry["rate_check"].update(status="different",different=1)
            return entry
        self.read.side_effect=changed
        report=job.run(self.db)
        self.assertEqual(report["status"],"review")
        self.assertEqual([r["rate_differences"] for r in report["results"]],[1,1,1])
        self.assertEqual(self.read.call_count,3)


class Reservation(TestCase):
    def test_only_work_locks_held_by_the_expected_ad_service_are_transient(self):
        state={k:dict(exclusive=True) for k in ("timing","reports")}
        work={k:"idle" for k in ("timing","terms","sp","brand")}
        db=MagicMock()
        p=dict(scope=("GOTONOVO-US",2,"11"),now=NOW)
        with patch.object(job,"_reservation",return_value="collector_busy"), \
             patch.object(job,"_services",return_value=(state,work)):
            work["sp"]="held"
            self.assertEqual(job._reserved(db,p),"collector_busy")
            work["brand"]="unexpected_holder"
            self.assertEqual(job._reserved(db,p),"unexpected_holder")
            state["reports"]["exclusive"]=False
            self.assertEqual(job._reserved(db,p),"services_unavailable")
        with patch.object(job,"_reservation",return_value="timing_priority"), \
             patch.object(job,"pulse",return_value=SimpleNamespace(online=True)) as heartbeat:
            self.assertEqual(job._reserved(db,p),"timing_priority")
            heartbeat.return_value.online=False
            self.assertEqual(job._reserved(db,p),"timing_offline")


class Session(fixture.DB):
    """Simulate the two nested session locks and real transaction boundaries."""
    def __init__(self):
        super().__init__()
        self.locks=set()
        self.owned=True
        self.checks=[]

    def execute(self,sql,args=None):
        if sql==job._OWNED:
            self.checks.append(args[0])
            valid=self.owned and set(args[0])==self.locks
            return SimpleNamespace(fetchone=lambda:(valid,))
        if "pg_try_advisory_lock" in sql:
            self.locks.add(args[0])
        if "pg_advisory_unlock" in sql:
            self.locks.remove(args[0])
        return super().execute(sql,args)

    @contextmanager
    def transaction(self):
        prior=self.info.transaction_status
        try:
            self.info.transaction_status=fixture.cap.TransactionStatus.INTRANS
            with super().transaction():
                yield
        finally:
            self.info.transaction_status=prior


class TransportRetry(TestCase):
    def setUp(self):
        self.db=Session()
        self.day=self.db.now.astimezone(job.PT).date()
        self.days=[self.day-timedelta(days=i) for i in range(3)]
        self.waits=[]
        self.calls=[]
        self.failures={}
        self.advance={}
        self.enterContext(patch.object(fixture.cap,"os",SimpleNamespace(name="posix")))
        self.enterContext(patch.object(fixture.cap,"current",return_value=fixture.CTX))
        self.enterContext(patch.object(fixture.cap,"_scope",return_value=fixture.SCOPE))
        self.enterContext(patch.object(fixture.cap,"_capacity"))
        self.enterContext(patch.object(job,"current",return_value=fixture.CTX))
        self.binding=self.enterContext(patch.object(job,"bound",return_value=fixture.SCOPE))
        self.capacity=self.enterContext(patch.object(job,"_capacity"))
        self.reserve=self.enterContext(patch.object(job,"_reserved",return_value=None))
        self.reader=self.enterContext(patch.object(job,"Reader",side_effect=self.new_reader))
        self.enterContext(patch.object(fixture.cap,"Reader",side_effect=self.new_reader))
        self.enterContext(patch("v6_focus_release.head",return_value=None))

    def pause(self,delay):
        self.assertEqual(self.db.info.transaction_status,fixture.cap.TransactionStatus.IDLE)
        self.assertIn(job.LOCK,self.db.locks)
        self.waits.append(delay)
        self.db.now+=timedelta(seconds=delay)

    def new_reader(self):
        return SimpleNamespace(product_check=self.fetch)

    def fetch(self,sid,requested,children):
        self.assertEqual(self.db.info.transaction_status,fixture.cap.TransactionStatus.IDLE)
        self.assertEqual((sid,children),(fixture.SCOPE[1],sorted(fixture.cap.focus.CHILDREN)))
        self.calls.append(requested)
        index=len(self.calls)
        self.db.now+=timedelta(seconds=self.advance.get(index,0))
        if wire._BEFORE_RPC.get() is not None:
            wire._BEFORE_RPC.get()()
        if index in self.failures:
            raise self.failures[index]
        return fixture.cap._query(sid,requested),fixture.encoded(fixture.envelope())

    def cycle(self):
        return job.available_cycle(self.db,pause=self.pause)

    def test_retries_the_failed_read_not_the_day_or_any_successful_sibling(self):
        self.failures[2]=InvalidEvidence("mcp_connection_failed")
        self.reserve.side_effect=[None,None,"collector_busy",None,None]
        with patch.object(job,"collect",wraps=job.collect) as collect:
            result=self.cycle()
            self.assertEqual([c.args[1] for c in collect.call_args_list],self.days)
        self.assertEqual(self.calls,[self.days[0],self.days[1],self.days[1],self.days[2]])
        self.assertEqual(self.waits,[45,5])
        self.assertEqual(self.db.checks,[[job.LOCK,f"ruiyi:focus-product:{fixture.SCOPE[0]}:{self.days[1]}"]]*2)
        self.assertEqual((len(result["results"]),len(self.db.ledger),len(self.db.writes)),(3,3,3))
        self.assertEqual(self.capacity.call_count,5)
        self.assertFalse(self.db.locks)
        self.assertIsNone(wire._BEFORE_RPC.get())
        # Reentering the same hour must use the three checked original receipts.
        self.reserve.side_effect=None
        self.assertEqual([v["source"] for v in self.cycle()["results"]],["archive"]*3)
        self.assertEqual(len(self.calls),4)

    def test_reader_initialization_is_read_only_and_retry_is_shared_across_days(self):
        self.reader.side_effect=[InvalidEvidence("mcp_connection_failed"),self.new_reader(),self.new_reader()]
        self.failures[2]=InvalidEvidence("mcp_connection_failed")
        with self.assertRaisesRegex(InvalidEvidence,"mcp_connection_failed"):
            self.cycle()
        self.assertEqual((self.calls,self.waits),(self.days[:2],[45]))
        self.assertEqual(len(self.db.writes),1)
        self.assertFalse(self.db.locks)
        self.assertIsNone(wire._BEFORE_RPC.get())

    def test_second_failure_stops_immediately_and_no_pause_mode_never_retries(self):
        self.failures={i:InvalidEvidence("mcp_connection_failed") for i in range(1,4)}
        with self.assertRaisesRegex(InvalidEvidence,"mcp_connection_failed"):
            job.run(self.db)
        self.assertEqual(self.calls,[self.day])
        with self.assertRaisesRegex(InvalidEvidence,"mcp_connection_failed"):
            self.cycle()
        self.assertEqual(self.calls,[self.day]*3)
        self.assertEqual(self.waits,[45])
        self.assertFalse(self.db.writes)
        self.assertFalse(self.db.locks)

    def test_no_retry_for_permission_provider_or_other_faults(self):
        for exc in (InvalidEvidence("mcp_http_rejected"),InvalidEvidence("mcp_query_rejected"),
                    InvalidEvidence("mcp_rate_limited"),
                    InvalidEvidence("mcp_tool_unavailable"),InvalidEvidence("mcp_connection_failed_extra"),
                    InvalidEvidence("invalid_focus_scope"),RuntimeError("mcp_connection_failed")):
            self.calls.clear()
            self.failures[1]=exc
            with self.assertRaises(type(exc)):
                self.cycle()
            self.assertEqual(self.calls,[self.day])
        self.assertEqual(self.waits,[])
        self.assertFalse(self.db.writes)

    def test_receipt_and_publish_errors_are_never_inside_the_transport_retry(self):
        error=InvalidEvidence("mcp_connection_failed")
        with patch.object(fixture.cap,"receipt",side_effect=error) as write,self.assertRaises(InvalidEvidence):
            self.cycle()
        write.assert_called_once()
        self.assertFalse(self.db.writes)
        self.assertEqual(self.waits,[])
        with patch.object(job,"host_connection",return_value=nullcontext(self.db)), \
             patch("v6_focus_release.publish",side_effect=error) as publish,patch("builtins.print"):
            self.assertEqual(job.main(["--rolling"]),2)
            publish.assert_called_once()
        self.assertEqual(self.calls,[self.day,*self.days])
        self.assertEqual(len(self.db.ledger),3)

    def test_waited_for_busy_collector_and_backoff_must_fit_one_budget(self):
        self.reserve.side_effect=lambda db,p:"collector_busy" if sum(self.waits)<105 else None
        self.failures[1]=InvalidEvidence("mcp_connection_failed")
        result=self.cycle()
        self.assertEqual(result["status"],"deferred")
        self.assertLessEqual(sum(self.waits),150)
        self.assertNotIn(45,self.waits)
        self.assertEqual(self.calls,[self.day])

    def test_recheck_day_lock_ownership_binding_and_capacity_after_disconnect(self):
        self.failures[1]=InvalidEvidence("mcp_connection_failed")
        self.db.owned=False
        with self.assertRaisesRegex(InvalidEvidence,"focus_lock_lost"):
            self.cycle()
        self.db.owned=True
        self.binding.side_effect=[fixture.SCOPE,(*fixture.SCOPE[:2],"999")]
        self.calls.clear()
        with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_binding"):
            self.cycle()
        self.binding.side_effect=None
        self.calls.clear()
        self.capacity.side_effect=[None,InvalidEvidence("history_near_capacity")]
        with self.assertRaisesRegex(InvalidEvidence,"history_near_capacity"):
            self.cycle()
        self.assertEqual(self.waits,[45]*3)
        self.assertEqual(self.calls,[self.day])
        self.assertFalse(self.db.locks)
        self.assertFalse(self.db.writes)

    def test_restart_guard_preserves_hour_and_service_deadlines_before_and_after_sleep(self):
        self.failures[1]=InvalidEvidence("mcp_connection_failed")
        # At 195s, waiting 45s would no longer leave the two-minute reserve.
        self.advance[1]=195
        with self.assertRaisesRegex(InvalidEvidence,"mcp_connection_failed"):
            self.cycle()
        self.assertFalse(self.waits)
        for jump in (timedelta(hours=1),timedelta(days=1),timedelta(seconds=-100)):
            self.db.now=fixture.NOW
            self.calls.clear()
            self.advance.clear()
            def delayed(delay):
                self.pause(delay)
                self.db.now+=jump
            result=job.available_cycle(self.db,pause=delayed)
            self.assertEqual(result["reason"],"focus_hour_changed")
            self.assertEqual(self.calls,[self.day])
        self.db.now=fixture.NOW
        self.calls.clear()
        self.advance[1]=190
        def late(delay):
            self.pause(delay)
            self.db.now+=timedelta(seconds=6)
        self.assertEqual(job.available_cycle(self.db,pause=late)["reason"],"wait_expired")
        self.assertEqual(self.calls,[self.day])
        self.assertFalse(self.db.writes)

    def test_even_a_first_reader_cannot_send_an_rpc_late_in_the_service_window(self):
        self.advance[1]=301
        self.assertEqual(self.cycle()["reason"],"wait_expired")
        self.assertFalse(self.db.writes)
        self.assertFalse(self.db.locks)
        self.assertIsNone(wire._BEFORE_RPC.get())
