"""Isolated gate, session and immutable-history checks. No remote credentials."""
from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch

import test_v6_supplement_gate_pg as fixture
import v6_template_once as once
from v6_historical_evidence import archive_notes, HOLDS
from v6_metrics import InvalidEvidence
from v6_store import connect
import os


class ApprovalAndHistory(TestCase):
    def setUp(self):
        case = self.case = fixture.SupplementGate()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.db = case.db
        self.db.execute("""
            CREATE SCHEMA v6;
            CREATE TABLE v6.sys_accounts(username text PRIMARY KEY,role text,active boolean);
            CREATE TABLE v6.sys_account_sessions(username text,session_id text PRIMARY KEY,expires_epoch bigint);
            INSERT INTO v6.sys_accounts VALUES ('reviewer','admin',true);
            INSERT INTO v6.sys_account_sessions VALUES
                ('reviewer',repeat('a',64),extract(epoch FROM clock_timestamp())::bigint+1200);
        """)
        self.command = dict(username="reviewer",session="a"*64,release_id=1000000001,day=str(case.today))

    def test_real_session_and_lock_refuse_another_request_then_charge_first_slot(self):
        scope=("GOTONOVO-US",11,"22")
        gap=once.worker.Gap(scope,self.case.today,self.command["release_id"],fixture.PROOF,frozenset({"1"}))
        self.case.issue()
        plan=self.enterContext(patch.object(once.worker,"plan",return_value=gap))
        def capture(db, current, *, authorize):
            authorize()
            self.assertEqual(self.case.reserve(),0)
            self.assertEqual(self.case.reserve(nonce=fixture.OTHER),-1)
            return {"status":"observed"}
        collect=self.enterContext(patch.object(once.worker,"collect",side_effect=capture))
        with connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as other:
            other.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))",(once.LOCK,))
            self.assertEqual(once.run(self.db,self.command),{"status":"busy"})
            plan.assert_not_called()
        self.assertEqual(once.run(self.db,self.command),{"status":"observed"})
        self.db.execute("UPDATE v6.sys_accounts SET active=false")
        with self.assertRaisesRegex(InvalidEvidence,"admin_required"):
            once.run(self.db,self.command)
        self.assertEqual(collect.call_count,1)
        self.assertEqual(self.case.state()[0],1)

    def test_mark_all_held_originals_once_without_publishing_amounts(self):
        db=self.db
        db.execute("""CREATE TABLE lx_source.report_recovery_attempt (
          store_id text,sid bigint,profile_id text,report_day date,feed text,state text,
          reason text,attempted_at timestamptz DEFAULT clock_timestamp());
          CREATE INDEX ix_attempts ON lx_source.report_recovery_attempt(store_id,sid,profile_id,report_day);
          INSERT INTO lx_source.report_recovery_attempt(store_id,sid,profile_id,report_day,feed,state,reason)
          SELECT 'GOTONOVO-US',11,'22','2025-12-15'::date+i,feed,'held','incomplete_recovery_summary'
          FROM generate_series(0,5) i CROSS JOIN unnest(ARRAY['sp','brand']) feed WHERE i<4 OR feed='brand';
          INSERT INTO lx_source.report_recovery_attempt VALUES
          ('GOTONOVO-US',11,'22','2026-11-05','brand','held','independent_daily_totals_differ',clock_timestamp()),
          ('GOTONOVO-US',11,'22','2026-11-05','brand','held','independent_daily_totals_differ',clock_timestamp()),
          ('GOTONOVO-US',11,'22','2026-11-05','sp','held','no_positive_cost_control',clock_timestamp()),
          ('GOTONOVO-US',11,'33','2026-11-06','sp','held','incomplete_recovery_summary',clock_timestamp()),
          ('GOTONOVO-US',11,'22','2026-11-07','sp','held','incomplete_recovery_summary',clock_timestamp()+interval '1 day');
        """)
        a,b=date(2025,12,15),date(2026,11,7)
        scope=("GOTONOVO-US",11,"22")
        at=db.execute("SELECT clock_timestamp()").fetchone()[0]
        ctx=dict(store_id=scope[0],sid=scope[1],first=a,last=b,published=at,
                 batches={a+timedelta(days=i):"sample" for i in range((b-a).days+1)})
        plan=db.execute("EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) "+HOLDS,(*scope,a,b,at)).fetchone()[0]
        self.assertEqual(plan[0]["Plan"]["Actual Rows"],11)
        notes=archive_notes(db,ctx,scope,a,b)
        self.assertEqual(len(notes),11)
        self.assertEqual([n["status"] for n in notes],["held_incomplete"]*10+["held_conflict"])
        self.assertTrue(all(n["label"]=="待核/字段不全" and not n["usable_for_totals"] for n in notes))
