"""Bounded server continuation. No network or real business records."""
from contextlib import nullcontext
from datetime import date,datetime,timedelta,timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest import skipUnless
from pathlib import Path
from test_v6_mcp_product import DSN,make,row,reader,SCOPE as FIXTURE_SCOPE
from v6_store import connect
import v6_mcp_product as sp
from unittest.mock import patch,MagicMock

from v6_metrics import InvalidEvidence,PT
import v6_history_worker as worker

NOW=datetime(2026,12,15,23,16,tzinfo=timezone.utc)
DAY=timedelta(days=1)
TODAY=NOW.astimezone(PT).date()
TARGET=TODAY-5*DAY
SCOPE=("GOTONOVO-US",55,"123456")
CTX=dict(first=TODAY-400*DAY,closed_through=TODAY-DAY,batches={TARGET:"pinned"},
         stage="preview",store_id=SCOPE[0],sid=SCOPE[1],release_id=39)


class Calendar(TestCase):
    def setUp(self):
        self.db=MagicMock(autocommit=True,closed=False)
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.enterContext(patch.object(worker,"snapshot",return_value=nullcontext()))
        self.enterContext(patch.object(worker,"current",return_value=CTX))
        self.enterContext(patch.object(worker,"_scope",return_value=SCOPE))
        self.stamp=self.enterContext(patch.object(worker.gaps,"_stamp",return_value=NOW))
        self.capacity=self.enterContext(patch.object(worker.gaps,"_capacity"))
        self.facts=self.enterContext(patch.object(worker,"_present",return_value=set()))
        self.latest=self.enterContext(patch.object(worker.events,"latest",return_value={}))
        self.record=self.enterContext(patch.object(worker.events,"record"))
        self.network=self.enterContext(patch.object(worker,"Reader",side_effect=AssertionError("network forbidden")))

    def prepare(self):
        return worker.plan(self.db,TARGET,TARGET,["sp"])

    def test_calendar_is_explicit_day_bound_and_never_expands_at_rollover(self):
        for first,last,feeds in ((TODAY-365*DAY,TODAY,["sp"]),(TODAY,TARGET,["sp"]),
                                 (TARGET,TARGET,["sp","sp"]),(TARGET,TARGET,["sd"])):
            with self.assertRaises(InvalidEvidence):
                worker.plan(self.db,first,last,feeds)
        first,last=TODAY-365*DAY,TODAY-3*DAY
        p=worker.plan(self.db,first,last,["sp","brand","terms"])
        self.assertEqual(len(p["pending"]),363*3)
        self.assertEqual(p["pending"][:3],[(first,k) for k in ("sp","brand","terms")])
        self.assertEqual(p["pending"][3],(last,"sp"))
        self.assertEqual(p["pending"][29*3],(first+DAY,"sp"))
        self.stamp.return_value=NOW+DAY
        self.assertEqual(worker.plan(self.db,first,last,["sp"])["first"],first+DAY)
        self.assertEqual(worker.plan(self.db,first,last,["sp"])["last"],last)

    def test_precedence_and_transaction_uncertainty(self):
        self.facts.return_value={(TARGET,"sp")}
        self.latest.return_value={(TARGET,"sp"):dict(state="started"),(TARGET,"brand"):dict(state="held"),
          (TARGET,"terms"):dict(state="started"),(TARGET-DAY,"terms"):dict(state="retry",retry_at=NOW+DAY)}
        r=worker.plan(self.db,TARGET-DAY,TARGET,["sp","brand","terms"])
        self.assertEqual(r["pending"],[(TARGET-DAY,"sp"),(TARGET-DAY,"brand")])
        self.assertEqual((r["unknown"],r["blocked"],r["existing"]),([(TARGET,"terms")],[(TARGET,"brand")],1))
        self.assertEqual(len(r["delayed"]),1)
        self.stamp.return_value=NOW+DAY
        later=worker.plan(self.db,TARGET-DAY,TARGET,["sp","brand","terms"])
        self.assertIn((TARGET-DAY,"terms"),later["pending"])
        self.assertNotIn((TARGET,"terms"),later["pending"])

    def test_only_pre_request_zero_holds_can_use_the_new_control(self):
        for reason,count,retry in (("no_positive_cost_control",1,True),("no_positive_cost_control",2,False),
                                    ("no_positive_ad_evidence",1,False),("verified_empty_term",1,False)):
            self.latest.return_value={(TARGET,feed):dict(state="held",reason=reason,attempts=count)
                                      for feed in ("sp","brand","terms")}
            p=worker.plan(self.db,TARGET,TARGET,["sp","brand","terms"])
            self.assertEqual(p["pending"],[(TARGET,"sp"),(TARGET,"brand")] if retry else [])
            self.assertIn((TARGET,"terms"),p["blocked"])

    def test_dry_run_no_lock_or_writes(self):
        result=list(worker.run(self.db,TARGET,TARGET,["sp"]))
        self.assertEqual(result[0]["candidates"],1)
        self.record.assert_not_called()
        self.db.execute.assert_not_called()
        self.network.assert_not_called()
        self.db.execute.return_value.fetchone.return_value=(False,)
        with self.assertRaisesRegex(InvalidEvidence,"already_running"):
            list(worker.run(self.db,TARGET,TARGET,["terms"],write=True))

    def test_reserved_for_live_and_never_writes_when_capacity_low(self):
        plan=self.prepare()
        for minute in (0,9,56,59):
            self.assertEqual(worker._reserved(self.db,dict(plan,now=NOW.replace(minute=minute))),"hourly_priority")
        trio={"reports":dict(exclusive=True),"timing":dict(exclusive=True)}
        with patch.object(worker,"_services",return_value=(trio,{"sp":"held"})) as locks:
            self.assertEqual(worker._reserved(self.db,plan),"collector_busy")
            locks.return_value=(trio,{"sp":"idle"})
            with patch.object(worker,"pulse",return_value=SimpleNamespace(online=True,pending=True)) as check:
                self.assertEqual(worker._reserved(self.db,plan),"timing_priority")
                check.return_value.pending=False
                self.assertIsNone(worker._reserved(self.db,plan))
        self.capacity.side_effect=InvalidEvidence("history_near_capacity")
        process=worker.run(self.db,TARGET,TARGET,["sp"],write=True)
        self.assertEqual(next(process)["status"],"plan")
        self.assertEqual(next(process),dict(status="waiting",reason="history_near_capacity"))
        process.close()
        self.record.assert_not_called()

    def test_retry_budget_single_holds_and_denial(self):
        for code,count,expect in (("mcp_connection_failed",0,"retry"),("mcp_connection_failed",1,"retry"),
                ("mcp_connection_failed",2,"stopped"),("invalid_term_capture",0,"held"),
                ("empty_recovery_report",0,"held"),("mcp_http_rejected",0,"stopped"),
                ("confidential text",0,"stopped")):
            p=self.prepare()
            if count:
                p["log"]={(TARGET,"sp"):dict(attempts=count)}
            with patch.object(worker.gaps,"recover",side_effect=InvalidEvidence(code)) as fetch, \
                    patch.object(worker,"_network_retries",return_value=count):
                result=worker.step(self.db,p)
                self.assertEqual(result["status"],expect)
                self.assertNotIn("confidential",str(result))
                self.assertEqual(fetch.call_count,1)
                self.assertEqual(self.record.call_args_list[-2].args[4:6],("started","collecting"))
                self.assertEqual(self.record.call_args.args[4],"retry" if expect=="retry" else "held")

    def test_old_empty_markers_are_reconciled_once_without_reopening_verified_holds(self):
        for reason,count,retry in (("empty_term_original",1,True),("prior_empty_response",0,True),
                                  ("empty_term_original",2,False),("prior_empty_response",1,False),
                                  ("verified_empty_term",1,False),("invalid_term_capture",1,False)):
            for state in ("held","started"):
                self.latest.return_value={(TARGET,k):dict(state=state,reason=reason,attempts=count)
                                          for k in ("sp","brand","terms")}
                self.facts.return_value=set()
                p=worker.plan(self.db,TARGET,TARGET,["sp","brand","terms"])
                self.assertEqual(p["pending"],[(TARGET,"terms")] if state=="held" and retry else [])
                self.facts.return_value={(TARGET,"terms")}
                self.assertEqual(worker.plan(self.db,TARGET,TARGET,["terms"])["pending"],[])
        self.network.assert_not_called()

    def test_verified_empty_receipt_is_a_hold_never_a_report(self):
        p=worker.plan(self.db,TARGET,TARGET,["terms"])
        for source in ("original","new"):
            receipt=dict(status="held",reason="verified_empty_term",source=source,rows=0,pages=1)
            with patch.object(worker.gaps,"_term_day",return_value=receipt):
                result=worker.step(self.db,p)
                self.assertEqual(result,dict(day=str(TARGET),feed="terms",status="held",
                                             reason="verified_empty_term",source=source))
                self.assertEqual(self.record.call_args.args[4:6],("held","verified_empty_term"))

    def test_confirmed_ingest_requires_durable_fact_and_suppresses_duplicates(self):
        p=self.prepare()
        with patch.object(worker.gaps,"recover",return_value={"status":"committed"}) as recovery:
            self.assertEqual(worker.step(self.db,p)["status"],"stopped")
            self.facts.return_value={(TARGET,"sp")}
            self.assertEqual(worker.step(self.db,p)["status"],"committed")
            recovery.reset_mock()
            inventory=list(worker.run(self.db,TARGET,TARGET,["sp"],write=True))
            self.assertEqual(inventory[-1]["status"],"drained")
            recovery.assert_not_called()

    def test_day_rechecked_before_every_page(self):
        r=worker.CheckedReader(self.db,TARGET,TODAY)
        r.inner=MagicMock()
        params={"report_date":f"{TARGET} - {TARGET}"}
        r.fetch("tool",params,SCOPE[2])
        self.stamp.return_value=NOW+DAY
        with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
            r.fetch("tool",params,SCOPE[2])
        self.assertEqual(r.inner.fetch.call_count,1)
        with self.assertRaisesRegex(InvalidEvidence,"invalid_report_scope"):
            r.fetch("tool",{"report_date":str(TODAY)},SCOPE[2])

    def test_lost_day_lock_does_not_consume_budget_or_starve_another_feed(self):
        p=self.prepare()
        self.db.execute.return_value.fetchone.return_value=(False,)
        for _ in range(4):
            self.assertEqual(worker.step(self.db,p)["reason"],"busy")
        self.record.assert_not_called()
        self.network.assert_not_called()
        self.assertTrue(all("pg_try_advisory_lock" in c.args[0] for c in self.db.execute.call_args_list))
        self.db.execute.return_value.fetchone.return_value=(True,)
        with patch.object(worker,"_reserved",return_value=None), \
             patch.object(worker,"step",side_effect=[
                 dict(status="retry",reason="busy",wait_seconds=45),
                 dict(status="stopped",reason="mcp_http_rejected")]) as run:
            results=list(worker.run(self.db,TARGET,TARGET,["sp","brand"],write=True,pause=lambda _:None))
            self.assertEqual([r["status"] for r in results],["plan","retry","stopped"])
            self.assertEqual(run.call_args.args[1]["pending"],[(TARGET,"brand")])

    def test_legacy_busy_or_capacity_holds_do_not_promote_ambiguous_starts(self):
        for code in ("busy","history_near_capacity","history_disk_reserve","business_day_changed"):
            self.latest.return_value={(TARGET,"sp"):dict(state="held",reason=code),
                (TARGET,"brand"):dict(state="started",reason="collecting"),
                (TARGET,"terms"):dict(state="held",reason="mcp_connection_failed")}
            p=worker.plan(self.db,TARGET,TARGET,["sp","brand","terms"])
            self.assertEqual(p["pending"],[(TARGET,"sp")])
            self.assertEqual(p["blocked"],[(TARGET,"terms")])
            self.assertEqual(p["unknown"],[(TARGET,"brand")])

    def test_expired_or_unverified_day_not_reported_as_drained(self):
        first=TODAY-365*DAY
        self.stamp.return_value=NOW+DAY
        for last in (first,first+DAY):
            self.facts.side_effect=lambda db,scope,lo,hi,feeds: ({(last,"sp")} if lo>first else set())
            result=list(worker.run(self.db,first,last,["sp"],write=True))[-1]
            self.assertEqual((result["status"],result["expired"],result["expired_first"]),
                             ("review",1,str(first)))
        self.network.assert_not_called()
        self.record.assert_not_called()

    def test_calendar_freezes_its_initial_right_edge(self):
        def reserve(db,p):
            self.stamp.return_value=NOW+DAY
            self.facts.return_value={(TODAY-3*DAY,"sp")}
            return "hourly_priority"
        with patch.object(worker,"_reserved",side_effect=reserve) as holds:
            session=worker.run(self.db,TODAY-3*DAY,TODAY-DAY,["sp"],write=True,pause=lambda _:None)
            self.assertEqual(next(session)["last"],str(TODAY-3*DAY))
            self.assertEqual(next(session)["status"],"waiting")
            self.assertEqual(next(session)["status"],"drained")
            holds.assert_called_once()

    def test_normal_day_rollover_and_capacity_deferrals_do_not_create_permanent_holds(self):
        p=self.prepare()
        for reason in ("business_day_changed","history_near_capacity","history_disk_reserve"):
            with patch.object(worker.gaps,"recover",side_effect=InvalidEvidence(reason)):
                out=worker.step(self.db,p)
                self.assertEqual(out["status"],"retry")
                self.assertEqual(self.record.call_args.args[4:6],("retry",reason))
                self.assertGreater(self.record.call_args.args[6],NOW)
        self.record.reset_mock()
        self.stamp.return_value=NOW+DAY
        self.assertEqual(worker.step(self.db,p)["status"],"replan")
        self.record.assert_not_called()
        self.assertIn("pg_advisory_unlock",self.db.execute.call_args.args[0])

    def test_capacity_drop_after_lock_neither_claims_nor_spends_an_attempt(self):
        p=self.prepare()
        self.capacity.side_effect=InvalidEvidence("history_disk_reserve")
        self.assertEqual(worker.step(self.db,p)["status"],"waiting")
        self.assertIn("pg_advisory_unlock",self.db.execute.call_args.args[0])
        self.record.assert_not_called()
        self.network.assert_not_called()

    def test_term_reader_reentrant_lock_acquired_and_released_exactly_twice(self):
        p=worker.plan(self.db,TARGET,TARGET,["terms"])
        self.facts.return_value={(TARGET,"terms")}
        with patch.object(worker.gaps,"recover",return_value={"status":"preserved"}):
            self.assertEqual(worker.step(self.db,p)["status"],"preserved")
        calls=self.db.execute.call_args_list
        self.assertEqual(len(calls),4)
        self.assertTrue(all("pg_try_advisory_lock" in c.args[0] for c in calls[:2]))
        self.assertTrue(all("pg_advisory_unlock" in c.args[0] for c in calls[2:]))
        self.assertEqual({c.args[1] for c in calls},
                         {(f"ruiyi:ad-recovery:{SCOPE[0]}:{SCOPE[2]}:terms:{TARGET}",)})

    def test_confirmation_clock_rollover_after_capture_and_lock_pairing_on_failure(self):
        p=self.prepare()
        def midnight(*args,**kwargs):
            self.stamp.return_value=NOW+DAY
            raise InvalidEvidence("control_clock_changed")
        with patch.object(worker.gaps,"recover",side_effect=midnight):
            self.assertEqual(worker.step(self.db,p)["reason"],"business_day_changed")
        self.assertEqual(self.record.call_args.args[4],"retry")
        self.stamp.return_value=NOW
        with patch.object(worker.gaps,"recover",side_effect=RuntimeError("uncertain commit")), \
             self.assertRaises(RuntimeError):
            worker.step(self.db,p)
        self.assertEqual(self.record.call_args.args[4],"started")
        statements=self.db.execute.call_args_list
        self.assertIn("pg_advisory_unlock",statements[-1].args[0])
        self.assertEqual(statements[-1].args[1],statements[-2].args[1])

    def test_only_transport_outcomes_count_toward_two_retries(self):
        p=self.prepare()
        p["log"][(TARGET,"sp")]=dict(attempts=9,state="retry",reason="busy")
        for prior,outcome in ((0,"retry"),(1,"retry"),(2,"stopped")):
            self.db.execute.return_value.fetchone.side_effect=[(True,),(prior,),(True,)]
            with patch.object(worker.gaps,"recover",side_effect=InvalidEvidence("mcp_connection_failed")):
                result=worker.step(self.db,p)
            self.assertEqual(result["status"],outcome)
            sql,values=self.db.execute.call_args_list[-2].args
            self.assertIn("state='retry' AND reason='mcp_connection_failed'",sql)
            self.assertEqual(values,(*SCOPE,TARGET,"sp"))

    def test_bad_one_day_proofs_cannot_stop_unrelated_dates_or_weaken_access_denial(self):
        p=self.prepare()
        for name in ("invalid_term_page","bad_term_summary","duplicate_brand_campaign","product_page_drift",
                     "mcp_http_rejected","mcp_tool_unavailable","mcp_query_rejected","mcp_profile_mismatch"):
            with patch.object(worker.gaps,"recover",side_effect=InvalidEvidence(name)):
                result=worker.step(self.db,p)
            self.assertEqual(result["status"],"stopped" if name.startswith("mcp_") else "held")
            self.assertEqual(self.record.call_args.args[4:6],("held",name))

    def test_new_reader_and_contract_discovery_recheck_pt_day(self):
        reader=worker.CheckedReader(self.db,TARGET,TODAY)
        params={"report_date":f"{TARGET} - {TARGET}"}
        self.stamp.return_value=NOW+DAY
        with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
            reader.fetch("tool",params,SCOPE[2])
        self.network.assert_not_called()
        reader.inner=MagicMock()
        self.stamp.side_effect=[NOW,NOW+DAY]
        with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
            reader.fetch("tool",params,SCOPE[2])
        reader.inner.fetch.assert_not_called()


@skipUnless(DSN,"isolated PG")
class RecoveryState(TestCase):
    def setUp(self):
        db=self.db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,r'^test_[a-z0-9_]+$')
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
        db.execute(Path(sp.__file__).with_name('v6_lingxing_pg.sql').read_text("utf8"))
        db.execute("""INSERT INTO lx_source.binding (store_id,sid,profile_id,marketplace,timezone,registration_basis)
                      VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",FIXTURE_SCOPE)
        sp.install(db)
        worker.events.install(db)
        from v6_gap_schema import install
        import v6_mcp_brand as brand
        brand.install(db)
        install(db)
        self.at=db.execute("SELECT clock_timestamp()").fetchone()[0]
        self.day=self.at.astimezone(PT).date()-5*DAY
        self.enterContext(patch.object(worker,"snapshot",return_value=nullcontext()))
        self.enterContext(patch.object(worker,"_scope",return_value=FIXTURE_SCOPE))
        self.enterContext(patch.object(worker,"current",return_value=dict(CTX,first=self.day-20*DAY,
            closed_through=self.day+2*DAY,sid=FIXTURE_SCOPE[1],batches={self.day:"a"})))

    def test_two_sessions_cannot_start_history_together(self):
        worker.lock(self.db)
        with connect(DSN) as other,self.assertRaisesRegex(InvalidEvidence,"already_running"):
            worker.lock(other)

    def test_interruption_before_and_after_committed_fact(self):
        day=self.day
        worker.events.record(self.db,FIXTURE_SCOPE,day,"sp","started","collecting")
        worker.events.record(self.db,FIXTURE_SCOPE,day,"brand","started","collecting")
        worker.events.record(self.db,FIXTURE_SCOPE,day,"brand","held","bad_day")
        def view():
            return worker.plan(self.db,day,day,["sp","brand"])
        p=view()
        self.assertEqual((p["unknown"],p["blocked"],p["pending"]),([(day,"sp")],[(day,"brand")],[]))
        pages=sp.collect(FIXTURE_SCOPE,day,reader(make([row()])),lambda:self.at,_recovery=True)
        with self.db.transaction(force_rollback=True):
            sp._write(self.db,FIXTURE_SCOPE,day,*pages,recovered=True)
            self.assertEqual(view()["existing"],1)
        self.assertEqual(view()["unknown"],[(day,"sp")])
        sp._write(self.db,FIXTURE_SCOPE,day,*pages,recovered=True)
        p=view()
        self.assertEqual((p["existing"],p["unknown"],p["pending"]),(1,[],[]))
        self.assertEqual(p["log"][day,"sp"]["attempts"],1)
        self.assertEqual(p["blocked"],[(day,"brand")])
