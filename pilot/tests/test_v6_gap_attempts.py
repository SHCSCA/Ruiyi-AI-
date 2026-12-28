"""Offline migration gates and optional rollback-only PG checks for history events."""
from datetime import date, timedelta
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from psycopg.pq import TransactionStatus

import v6_gap_attempts as ledger
from v6_metrics import PT, InvalidEvidence, bounds
from v6_store import connect


SCOPE=("GOTONOVO-US",93,"6660123")
DAY=date(2026,10,24)
NOW=bounds(date(2026,11,1))[0]+timedelta(minutes=115)
LATER=NOW+timedelta(minutes=20)
DSN=os.environ.get("RUIYI_V6_INTEGRATION_DSN")


def fake():
    db=MagicMock()
    db.info.dbname="ruiyi"
    db.info.transaction_status=TransactionStatus.INTRANS
    return db


class Attempts(unittest.TestCase):
    def setUp(self):
        self.db=fake()
        self.bound=self.enterContext(patch.object(ledger,"bound",return_value=SCOPE))

    def test_server_clock_and_ambiguous_pt_retry_instant_round_trip(self):
        expected=(*SCOPE,DAY,"sp","retry","mcp_connection_failed",LATER)
        self.db.execute.return_value.fetchone.return_value=expected
        self.assertEqual(ledger.record(self.db,SCOPE,DAY,"sp","retry","mcp_connection_failed",
                                       LATER.astimezone(PT)),1)
        sql,args=self.db.execute.call_args.args
        self.assertIn("clock_timestamp()",sql)
        self.assertEqual(args[:8],expected)
        self.db.execute.return_value.fetchone.return_value=None
        with self.assertRaisesRegex(InvalidEvidence,"readback"):
            ledger.record(self.db,SCOPE,DAY,"sp","retry","timeout",LATER)

    def test_reject_wrong_store_no_transaction_and_unsafe_diagnostics(self):
        for state,reason,when in (("held","error: http://private",None),("held","Error",None),
                                   ("held","x"*65,None),("held","reason\n",None),("held","",None),
                                   ("held",RuntimeError("failure"),None),("held","违规",None),
                                   ("started","other",None),("held","collecting",None),
                                   ("success","ok",None),("held","hold",LATER),
                                   ("started","collecting",LATER),("retry","timeout",None),
                                   ("retry","timeout",LATER.replace(tzinfo=None))):
            with self.subTest(state=state,reason=reason),self.assertRaises(InvalidEvidence):
                ledger.record(self.db,SCOPE,DAY,"terms",state,reason,when)
        for scope,day,feed in (((*SCOPE[:2],"88"),DAY,"sp"),(SCOPE,NOW,"brand"),(SCOPE,DAY,"all")):
            with self.assertRaises(InvalidEvidence):
                ledger.record(self.db,scope,day,feed,"started","collecting")
        self.db.info.transaction_status=TransactionStatus.IDLE
        with self.assertRaisesRegex(InvalidEvidence,"transaction"):
            ledger.record(self.db,SCOPE,DAY,"sp","held","network")
        self.db.execute.assert_not_called()

    def test_latest_scopes_feeds_and_counts_starts_not_outcomes(self):
        rows=[(DAY,"sp","held","totals_differ",NOW,None,1),
              (DAY,"brand","started","collecting",NOW,None,2),
              (DAY,"terms","retry","busy",NOW,LATER,0)]
        self.db.execute.return_value.fetchall.return_value=rows
        result=ledger.latest(self.db,SCOPE,DAY,DAY)
        self.assertEqual(result[DAY,"brand"],dict(state="started",reason="collecting",
            attempted_at=NOW,retry_at=None,attempts=2))
        self.assertEqual(result[DAY,"terms"]["retry_at"],LATER)
        sql,args=self.db.execute.call_args.args
        self.assertEqual(args,(*SCOPE,DAY,DAY))
        self.assertIn("attempt_id DESC",sql)
        self.assertIn("FILTER(WHERE state='started')",sql)
        rows.append(rows[0])
        with self.assertRaises(InvalidEvidence):
            ledger.latest(self.db,SCOPE,DAY,DAY)
        with self.assertRaises(InvalidEvidence):
            ledger.latest(self.db,(*SCOPE[:2],"77"),DAY,DAY)

    def test_installer_rejects_unbound_database_or_unverified_schema(self):
        ctx=dict(stage="preview",store_id=SCOPE[0],sid=SCOPE[1])
        with patch.object(ledger,"current",return_value=ctx) as current:
            for database,stage,sid in (("other","preview",SCOPE[1]),("ruiyi","verified",SCOPE[1]),
                                       ("ruiyi","preview",SCOPE[1]+1)):
                self.db.info.dbname=database
                current.return_value=dict(ctx,stage=stage,sid=sid)
                with self.assertRaises(InvalidEvidence):
                    ledger.install(self.db)
        self.assertFalse(any("CREATE " in c.args[0] for c in self.db.execute.call_args_list))
        for role,exists in ((False,False),(True,True)):
            db=fake()
            db.execute.return_value.fetchone.side_effect=[(True,),(role,exists)]
            with patch.object(ledger,"current",return_value=ctx), \
                    patch.object(ledger,"_shape",side_effect=[([],{},[]),([],{},[])]), \
                    self.assertRaisesRegex(InvalidEvidence,"attempt_shape" if role else "attempt_role"):
                ledger.install(db)
            self.assertFalse(any("GRANT " in c.args[0] for c in db.execute.call_args_list))

    def test_only_the_two_required_privileges_on_a_fresh_table(self):
        ctx=dict(stage="preview",store_id=SCOPE[0],sid=SCOPE[1])
        for existing in (False,True):
            db=fake()
            db.execute.return_value.fetchone.side_effect=[(True,),(True,existing)]
            with patch.object(ledger,"current",return_value=ctx),patch.object(ledger,"_verify") as verify:
                result=ledger.install(db)
            verify.assert_called_once_with(db,True)
            self.assertEqual(result["status"],"unchanged" if existing else "installed")
            changes=[m.args[0] for m in db.execute.call_args_list if m.args[0].startswith(("GRANT","REVOKE"))]
            self.assertEqual(changes,[] if existing else [
                "REVOKE ALL ON TABLE lx_source.report_recovery_attempt FROM PUBLIC",
                "GRANT SELECT,INSERT ON TABLE lx_source.report_recovery_attempt TO ruiyi_pc_app"])


@unittest.skipUnless(DSN,"requires isolated PostgreSQL")
class AttemptPostgres(unittest.TestCase):
    def setUp(self):
        self.db=db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,r"^test_[a-z0-9_]+$")
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
        db.execute(Path(ledger.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
        db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                   VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
        self.assertEqual(ledger.install(db)["status"],"installed")

    def test_append_rollback_and_distinct_history(self):
        db=self.db
        self.assertEqual(ledger.install(db)["status"],"unchanged")
        at=db.execute("SELECT clock_timestamp()").fetchone()[0]
        day=at.astimezone(PT).date()-timedelta(days=3)
        ledger.record(db,SCOPE,day,"sp","started","collecting")
        ledger.record(db,SCOPE,day,"sp","retry","network",at+timedelta(minutes=2))
        ledger.record(db,SCOPE,day,"sp","started","collecting")
        ledger.record(db,SCOPE,day,"terms","held","day_mismatch")
        with db.transaction(force_rollback=True):
            ledger.record(db,SCOPE,day,"sp","held","no_control")
        rows=ledger.latest(db,SCOPE,day,day)
        self.assertEqual(rows[day,"sp"]["state"],"started")
        self.assertEqual(rows[day,"sp"]["attempts"],2)
        self.assertEqual(rows[day,"terms"]["state"],"held")
        self.assertEqual(db.execute("SELECT count(*) FROM lx_source.report_recovery_attempt").fetchone(),(4,))
        with self.assertRaises(InvalidEvidence):
            ledger.record(db,SCOPE,day,"sp","retry","late",at)

    def test_conflicting_index_constraint_column_and_acl_are_rejected(self):
        for sql in ("DROP INDEX lx_source.report_recovery_latest",
                    "ALTER TABLE lx_source.report_recovery_attempt DROP CONSTRAINT attempt_reason",
                    "ALTER TABLE lx_source.report_recovery_attempt ADD COLUMN unexpected text",
                    "GRANT UPDATE ON lx_source.report_recovery_attempt TO PUBLIC"):
            with self.subTest(sql=sql),self.db.transaction(force_rollback=True):
                self.db.execute(sql)
                with self.assertRaises(InvalidEvidence):
                    ledger.install(self.db)
