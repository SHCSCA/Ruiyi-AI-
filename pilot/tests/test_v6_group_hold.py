"""Offline group hold checks and one opt-in, rollback-only PostgreSQL test."""
from datetime import date,datetime,timedelta
import os
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,patch

from psycopg.conninfo import conninfo_to_dict
from psycopg.errors import CheckViolation
from psycopg.pq import TransactionStatus

import v6_group_hold as hold
from v6_metrics import InvalidEvidence
from v6_store import connect,digest


SCOPE=("GOTONOVO-US",41,"112233")
DAY=date(2026,10,23)
KEY=(DAY,"123","456",digest("product-day"))
REASON="group_roster_not_exclusive"
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview")


def fake():
    db=MagicMock()
    db.info.dbname="ruiyi"
    db.info.transaction_status=TransactionStatus.INTRANS
    return db


class GroupHold(unittest.TestCase):
    def setUp(self):
        self.db=fake()
        self.scope=self.enterContext(patch.object(hold,"_scope",return_value=SCOPE))
        self.current=self.enterContext(patch("v6_gap_schema.current",return_value=CTX))
        self.binding=self.enterContext(patch("v6_gap_schema.bound",return_value=SCOPE))

    def test_record_uses_only_candidate_identity_and_constant_reason(self):
        self.assertEqual(hold.REASONS,{"group_roster_not_exclusive","empty_group_words","missing_product_measure"})
        for reason in hold.REASONS:
            args=(*SCOPE,*KEY,reason)
            self.db.execute.return_value.fetchone.side_effect=[args,None]
            self.assertIs(hold.record(self.db,SCOPE,*KEY,reason),True)
            self.assertIs(hold.record(self.db,SCOPE,*KEY,reason),False)
            sql,values=self.db.execute.call_args.args
            self.assertEqual(values,args)
            self.assertIn("INSERT INTO lx_source.focus_group_hold",sql)
            self.assertIn("ON CONFLICT "+hold._KEY+" DO NOTHING",sql)
            self.assertNotIn("UPDATE",sql)
            self.assertNotIn("asin",sql.lower())
        self.db.execute.return_value.fetchone.side_effect=[(*SCOPE,*KEY,"empty_group_words")]
        with self.assertRaisesRegex(InvalidEvidence,"readback"):
            hold.record(self.db,SCOPE,*KEY,REASON)
        self.db.transaction.assert_not_called()

    def test_reject_malformed_keys_and_any_non_allowlisted_text_before_sql(self):
        for reason in (None,"","OTHER","empty_group_words\n","error: raw text","B0ZZZZZZZZ",
                       "missing_product_measure ","success",True,RuntimeError("not a reason"),[]):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_group_hold_reason"):
                hold.record(self.db,SCOPE,*KEY,reason)
        for i,values in enumerate(((datetime(2026,10,23),None,str(DAY)),("0",1,"abc","1"*32),
                                   ("","001",True,"３"),(None,"F"*64,"1"*63,"0"*64+"\n"))):
            for value in values:
                bad=list(KEY)
                bad[i]=value
                with self.assertRaisesRegex(InvalidEvidence,"invalid_group_hold_key"):
                    hold.record(self.db,SCOPE,*bad,REASON)
        self.db.execute.assert_not_called()
        self.scope.assert_not_called()

    def test_require_transaction_single_bound_profile_and_date_range(self):
        for bad in (("OTHER",*SCOPE[1:]),(SCOPE[0],True,SCOPE[2]),(*SCOPE[:2],"999"),None):
            with self.assertRaises(InvalidEvidence):
                hold.record(self.db,bad,*KEY,REASON)
            with self.assertRaises(InvalidEvidence):
                hold.held(self.db,bad,DAY,DAY)
        self.db.info.transaction_status=TransactionStatus.IDLE
        with self.assertRaisesRegex(InvalidEvidence,"transaction"):
            hold.record(self.db,SCOPE,*KEY,REASON)
        for start,end in ((DAY,DAY-timedelta(days=1)),(DAY,None),(str(DAY),DAY)):
            with self.assertRaisesRegex(InvalidEvidence,"range"):
                hold.held(self.db,SCOPE,start,end)
        self.db.execute.assert_not_called()

    def test_read_is_scoped_and_new_product_batch_is_a_different_key(self):
        another=(*KEY[:3],digest("second batch"))
        rows=[(*KEY,REASON),(*another,"empty_group_words")]
        self.db.execute.return_value.fetchall.return_value=rows
        self.assertEqual(hold.held(self.db,SCOPE,DAY,DAY),{KEY:REASON,another:"empty_group_words"})
        sql,args=self.db.execute.call_args.args
        self.assertEqual(args,(*SCOPE,DAY,DAY))
        self.assertIn("WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s",sql)
        for bad in (rows[0],(*KEY,"unexpected"),(DAY+timedelta(days=1),*KEY[1:],REASON)):
            self.db.execute.return_value.fetchall.return_value=rows+[bad]
            with self.assertRaises(InvalidEvidence):
                hold.held(self.db,SCOPE,DAY,DAY)

    def test_reject_wrong_deployment_missing_role_or_busy_schema_before_creation(self):
        for database,ctx in (("production",CTX),("ruiyi",dict(CTX,stage="verified")),
                             ("ruiyi",dict(CTX,sid=11)),("ruiyi",dict(CTX,store_id="other"))):
            self.db.info.dbname=database
            self.current.return_value=ctx
            with self.assertRaises(InvalidEvidence):
                hold.install(self.db)
        self.current.return_value=CTX
        for response,reason in (([(False,)],"busy"),([(True,),(False,False)],"role")):
            self.db.execute.return_value.fetchone.side_effect=response
            with self.assertRaisesRegex(InvalidEvidence,reason):
                hold.install(self.db)
        self.assertFalse(any(c.args[0].startswith(("CREATE","ALTER","GRANT","REVOKE"))
                             for c in self.db.execute.call_args_list))

    def test_only_new_table_gets_an_acl_and_reinstall_changes_nothing(self):
        for exists in (False,True):
            db=fake()
            db.execute.return_value.fetchone.side_effect=[(True,),(True,exists)]
            with patch.object(hold,"_verify") as verify:
                result=hold.install(db)
            verify.assert_called_once_with(db,True)
            self.assertEqual(result,dict(status="unchanged" if exists else "installed",tables=1))
            ddl=[c.args[0] for c in db.execute.call_args_list if c.args[0].startswith(
                ("GRANT","REVOKE","CREATE","ALTER","DROP"))]
            if exists:
                self.assertEqual(ddl,[])
            else:
                self.assertEqual(len(ddl),3)
                self.assertTrue(ddl[0].startswith("CREATE TABLE lx_source.focus_group_hold "))
                self.assertIn("PRIMARY KEY "+hold._KEY,ddl[0])
                self.assertIn(hold._OWNER,ddl[0])
                self.assertEqual(ddl[1:],["REVOKE ALL ON TABLE lx_source.focus_group_hold FROM PUBLIC",
                    "GRANT SELECT,INSERT ON TABLE lx_source.focus_group_hold TO ruiyi_pc_app"])

    def test_catalog_verification_fails_closed_for_shape_index_external_or_inherited_grants(self):
        grants=[("ruiyi_pc_app","INSERT",False),("ruiyi_pc_app","SELECT",False)]
        indexes=[(True,"CREATE UNIQUE INDEX x ON lx_source.focus_group_hold USING btree "+hold._KEY)]
        for failure in (None,"shape","relation","index","grants","role"):
            with self.subTest(failure=failure):
                shape=([],{},["PRIMARY KEY "+hold._KEY])
                actual=([],{},sorted([*shape[2],hold._OWNER]))
                privilege=grants+[("other","INSERT",False)] if failure=="grants" else grants
                self.db.execute.side_effect=[None,SimpleNamespace(fetchone=lambda:(failure!="relation",)),
                    SimpleNamespace(fetchall=lambda:[] if failure=="index" else indexes),
                    SimpleNamespace(fetchall=lambda:privilege),
                    SimpleNamespace(fetchone=lambda:(failure!="role",))]
                with patch.object(hold,"_shape",side_effect=[shape,shape if failure=="shape" else actual]):
                    if failure is None:
                        hold._verify(self.db,True)
                    else:
                        with self.assertRaisesRegex(InvalidEvidence,failure):
                            hold._verify(self.db,True)


class IsolatedPG(unittest.TestCase):
    def test_install_record_constraint_conflict_and_full_rollback(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires a disposable local test_* PostgreSQL database")
        options=conninfo_to_dict(dsn)
        name=options.get("dbname","")
        host=options.get("host",os.environ.get("PGHOST",""))
        self.assertTrue(re.fullmatch(r"test_[a-z0-9_]{1,58}",name) is not None
            and (host in ("localhost","127.0.0.1","::1") or host.startswith("/") and "," not in host)
            and not options.get("service") and not os.environ.get("PGSERVICE")
            and options.get("hostaddr",os.environ.get("PGHOSTADDR","")) in ("","127.0.0.1","::1"))
        with connect(dsn) as db:
            target=db.execute("""SELECT current_database()=%s AND
                ((inet_server_addr() IS NULL AND inet_client_addr() IS NULL) OR
                 (inet_server_addr() IN ('127.0.0.1'::inet,'::1'::inet)
                   AND inet_client_addr() IN ('127.0.0.1'::inet,'::1'::inet)))""",(name,)).fetchone()
            self.assertEqual(target,(True,))
            empty="SELECT to_regnamespace('lx_source')"
            with db.transaction(force_rollback=True):
                self.assertEqual(db.execute(empty).fetchone(),(None,))
                db.execute(Path(hold.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
                db.execute("""INSERT INTO lx_source.binding
                    (store_id,sid,profile_id,marketplace,timezone,registration_basis)
                    VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
                self.assertEqual(hold.install(db)["status"],"installed")
                self.assertEqual(hold.install(db)["status"],"unchanged")
                self.assertIs(hold.record(db,SCOPE,*KEY,REASON),True)
                self.assertIs(hold.record(db,SCOPE,*KEY,REASON),False)
                self.assertIs(hold.record(db,SCOPE,*KEY,"empty_group_words"),False)
                fresh=(*KEY[:3],digest("new batch"))
                self.assertIs(hold.record(db,SCOPE,*fresh,"missing_product_measure"),True)
                with db.transaction(force_rollback=True):
                    self.assertTrue(hold.record(db,SCOPE,DAY,KEY[1],"9",KEY[-1],"empty_group_words"))
                self.assertEqual(hold.held(db,SCOPE,DAY,DAY),{KEY:REASON,fresh:"missing_product_measure"})
                later=DAY+timedelta(days=1)
                self.assertEqual(hold.held(db,SCOPE,later,later),{})
                with self.assertRaises(CheckViolation),db.transaction():
                    db.execute("""INSERT INTO lx_source.focus_group_hold
                        (store_id,sid,profile_id,report_day,campaign_id,group_id,product_batch,reason)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,'not_allowed')""",(*SCOPE,later,*KEY[1:]))
                for ddl in ("ALTER TABLE lx_source.focus_group_hold ADD COLUMN unrelated text",
                            "ALTER TABLE lx_source.focus_group_hold DROP CONSTRAINT focus_hold_reason",
                            "GRANT UPDATE ON TABLE lx_source.focus_group_hold TO PUBLIC"):
                    with db.transaction(force_rollback=True):
                        db.execute(ddl)
                        with self.assertRaises(InvalidEvidence):
                            hold.install(db)
            self.assertEqual(db.execute(empty).fetchone(),(None,))
