"""Shared 429 window; isolated PG checks cannot touch the business DB."""
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
import os
import unittest
from unittest.mock import MagicMock,Mock,patch
from uuid import uuid4

from test_v6_focus_schema import _target
from v6_metrics import InvalidEvidence
from v6_store import connect
import v6_mcp_cooldown as gate
import v6_ad_host as host
import v6_lingxing_read as wire


TRACE="f"*32+".1797583745105"
REQUEST="e44751fa-19de-4e54-8102-788fef07aac9"
DIAGNOSTIC=Path(gate.__file__).with_name("v6_mcp_cooldown_diagnostic.sql")


class Limits(unittest.TestCase):
    def test_gate_commits_before_optional_record_and_diagnostic_failure_cannot_cancel_it(self):
        db=MagicMock(autocommit=True,closed=False)
        stamp=datetime(2026,12,21,3,0,tzinfo=timezone.utc)
        event=("tools/call","help",wire.TERM,TRACE,REQUEST)
        steps=[]
        def execute(sql,args):
            if sql==gate._WRITE:
                self.assertEqual(args,(400,))
                steps.append("cooldown")
                return Mock(fetchone=lambda:(1,stamp,stamp,stamp))
            self.assertEqual(sql,gate._DIAGNOSTIC)
            self.assertEqual(args,(stamp,stamp,*event))
            steps.append("record")
            raise RuntimeError("unavailable diagnostic storage")
        def details():
            steps.append("parse")
            return event
        db.execute.side_effect=execute
        with gate.using(lambda:nullcontext(db)):
            with self.assertRaisesRegex(InvalidEvidence,"^mcp_rate_limited$"):
                gate.limited(400,diagnostic=details)
        self.assertEqual(steps,["cooldown","parse","record"])
        db.commit.assert_not_called()
        db.rollback.assert_not_called()
        with self.assertRaisesRegex(InvalidEvidence,"^mcp_rate_limited$"):
            gate.limited(400,diagnostic=details)
        self.assertEqual(steps,["cooldown","parse","record"])

    def test_only_private_operations_can_read_the_diagnostic_table(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:self.skipTest("requires isolated PG")
        name=_target(dsn)
        role="test_mcp_"+uuid4().hex
        with connect(dsn) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('lx_source')").fetchone(),(name,None))
            if db.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()!=(True,):
                self.skipTest("requires isolated test cluster owner")
            db.execute("CREATE SCHEMA lx_source")
            db.execute(f"CREATE ROLE {role} NOLOGIN")
            db.execute(f"GRANT USAGE ON SCHEMA lx_source TO {role}")
            db.execute(DIAGNOSTIC.read_text("utf8").replace("ruiyi_pc_app",role))
            table="lx_source.mcp_rate_diagnostic"
            for privilege in ("SELECT","UPDATE","DELETE","TRUNCATE"):
                self.assertEqual(db.execute("SELECT has_table_privilege(%s,%s,%s)",(role,table,privilege)).fetchone(),(False,))
            db.execute(f"SET LOCAL ROLE {role}")
            stamp=datetime(2026,12,21,3,0,tzinfo=timezone.utc)
            for trace,request in ((TRACE,REQUEST),(TRACE,None),(None,REQUEST),(None,None),(None,None)):
                db.execute(gate._DIAGNOSTIC,(stamp,stamp,"tools/call","help",wire.TERM,trace,request))
            db.execute("RESET ROLE")
            got=db.execute("SELECT error_code,rpc_method,tool,target_tool,trace_id,request_id "
                           "FROM lx_source.mcp_rate_diagnostic ORDER BY trace_id NULLS LAST").fetchall()
            self.assertEqual(got,[(429,"tools/call","help",wire.TERM,TRACE,REQUEST),
                                  (429,"tools/call","help",wire.TERM,None,None)])
            from psycopg.errors import CheckViolation
            for detail in (("tools/call","help",wire.TERM,"x"*64,None),
                           ("tools/call","help","not a tool",None,None),("tools/list","help",None,None,None),
                           ("initialize",None,None,None,"Bearer "+REQUEST)):
                with self.assertRaises(CheckViolation), db.transaction():
                    db.execute(gate._DIAGNOSTIC,(stamp,stamp,*detail))

    def test_missing_and_corrupt_gate_prevent_network(self):
        db=MagicMock(autocommit=True,closed=False)
        make=Mock(return_value=nullcontext(db))
        with gate.using(make), patch.object(wire,"_credential",side_effect=AssertionError("no credentials")):
            make.assert_not_called()
            for row in (None,(1,),("true",)):
                db.execute.return_value.fetchone.return_value=row
                with self.assertRaisesRegex(InvalidEvidence,"mcp_cooldown_unavailable"):
                    wire.Reader()
            db.execute.return_value.fetchone.return_value=(True,)
            with self.assertRaisesRegex(InvalidEvidence,"mcp_rate_limited"):
                wire.Reader()
            make.assert_called_once()
        gate.check()

    def test_partial_reports_cannot_trigger_followup_or_claim_success(self):
        limited=host.reports.CycleResult(("committed","rate_limited"))
        with patch.object(host,"_capacity"),patch.object(host.reports,"cycle_result",return_value=limited), \
             patch.object(host,"_notice") as notice,patch.object(host,"_operations") as logs, \
             patch.object(host,"_refresh") as refresh:
            self.assertEqual(host._run(MagicMock(),"reports",True),2)
            notice.assert_called_once_with("reports","rate_limited")
            with patch.object(host.time,"sleep",side_effect=StopIteration):
                with self.assertRaises(StopIteration):host._run(MagicMock(),"reports",False)
            logs.assert_not_called()
            refresh.assert_not_called()

    def test_limited_survives_business_rollback_and_all_workers_see_it(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:self.skipTest("requires isolated PG")
        name=_target(dsn)
        with connect(dsn) as admin:
            self.assertEqual(admin.execute("SELECT current_database(),to_regnamespace('lx_source')").fetchone(),(name,None))
            admin.execute("CREATE SCHEMA lx_source")
            self.addCleanup(self.cleanup,dsn)
            ddl=Path(gate.__file__).with_suffix('.sql').read_text('utf8')
            admin.execute(ddl.replace(" TO ruiyi_pc_app;"," TO CURRENT_USER;"))
            diagnostic=DIAGNOSTIC.read_text("utf8").replace(" TO ruiyi_pc_app;"," TO CURRENT_USER;")
            admin.execute(diagnostic.replace("REVOKE ALL ON TABLE lx_source.mcp_rate_diagnostic FROM ruiyi_pc_app;",""))
            def state():
                return admin.execute("SELECT strikes,blocked_until,extract(epoch from blocked_until-limited_at)::int FROM lx_source.mcp_rate_window").fetchone()
            with gate.using(lambda:connect(dsn)):
                gate.check()
                with self.assertRaisesRegex(InvalidEvidence,"mcp_supplement_required"):
                    gate.check(reserve=True)
                instant=admin.execute("SELECT last_request_at FROM lx_source.mcp_rate_window").fetchone()[0]
                with gate.using(lambda:connect(dsn)):
                    with self.assertRaisesRegex(InvalidEvidence,"mcp_supplement_required"):
                        gate.check(reserve=True)
                second=admin.execute("SELECT last_request_at FROM lx_source.mcp_rate_window").fetchone()[0]
                self.assertIsNone(instant)
                self.assertIsNone(second)
                with self.assertRaisesRegex(InvalidEvidence,"mcp_rate_limited"):
                    with admin.transaction():
                        gate.limited(2,diagnostic=lambda:("tools/call","action",wire.TERM,TRACE,REQUEST))
                self.assertEqual(state()[::2],(1,900))
                stop=state()[1]
                with self.assertRaisesRegex(InvalidEvidence,"mcp_rate_limited"):
                    with gate.using(lambda:connect(dsn)):
                        gate.limited(None,diagnostic=lambda:("tools/call","action",wire.TERM,TRACE,REQUEST))
                self.assertEqual(state()[1],stop)
                self.assertEqual(admin.execute("""SELECT t.trace_id,t.request_id,t.error_code,
                      t.window_started_at=w.limited_at,t.received_at=w.limited_at
                      FROM lx_source.mcp_rate_diagnostic t JOIN lx_source.mcp_rate_window w USING(source)""").fetchall(),
                      [(TRACE,REQUEST,429,True,True)])
            with gate.using(lambda:connect(dsn)):
                with self.assertRaisesRegex(InvalidEvidence,"mcp_rate_limited"):
                    gate.check()
                with self.assertRaisesRegex(InvalidEvidence,"mcp_rate_limited"):
                    gate.check(reserve=True)
                self.assertEqual(admin.execute("SELECT last_request_at FROM lx_source.mcp_rate_window").fetchone()[0],second)
                with self.assertRaisesRegex(InvalidEvidence,"mcp_rate_limited"):
                    gate.limited(3610)
                self.assertGreater(state()[1],stop)
                for mins,step,secs in ((1,2,1800),(1,3,2700),(1,4,3600),(1,4,3600),(121,1,900)):
                    admin.execute("UPDATE lx_source.mcp_rate_window SET limited_at=now()-interval '5 hours',blocked_until=now()-make_interval(mins=>%s)",(mins,))
                    gate.check()
                    with self.assertRaisesRegex(InvalidEvidence,"mcp_rate_limited"):gate.limited(0)
                    self.assertEqual(state()[::2],(step,secs))

    @staticmethod
    def cleanup(dsn):
        _target(dsn)
        with connect(dsn) as db:
            db.execute("DROP TABLE IF EXISTS lx_source.mcp_rate_diagnostic")
            db.execute("DROP TABLE IF EXISTS lx_source.mcp_rate_window")
            db.execute("DROP SCHEMA lx_source RESTRICT")
