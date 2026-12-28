"""Manual review queue DDL and rollback-only PostgreSQL contract tests."""
from datetime import timedelta
import os
from unittest import TestCase
from unittest.mock import MagicMock

from psycopg import errors

import v6_focus as focus
import v6_focus_schema as base
from v6_focus_openapi import query
import v6_manual_review_schema as schema
from v6_metrics import InvalidEvidence, PERFORMANCE, bounds
from v6_release import manifest_hash
from v6_store import canonical, connect, digest
from test_v6_focus_schema import (
    ANCHOR_ID, ARCHIVE, LEGACY, NEW, OLD, PAIRS, SCOPE, SECOND, SID, STORE, _fixtures, _target,
)


FIRST = NEW - timedelta(days=365)
AT = bounds(NEW)[1] - 10*SECOND
RECEIVED = AT + 20*SECOND  # The worker finishes on the following Pacific day.
PARENT, CHILD = PAIRS[0]
OTHER = PAIRS[-1][1]
DATES = {OLD: ARCHIVE, FIRST: digest("oldest"), OLD-timedelta(days=1):digest("earlier")}
TOKEN, SHA = digest("preview"), digest("product source")
JOB = """INSERT INTO v6.product_review_job
    (job_id,store_id,sid,scope_id,username,parent_asin,child_asin,first_day,last_day,
     base_release_id,state,created_at,updated_at,expires_at)
    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""
DAY = """INSERT INTO v6.product_review_day
    (job_id,report_date,prior_batch_id,checked_at,source_sha256,receipt_id,changes)
    VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb)"""


def _setup(db):
    _fixtures(db)
    db.execute(f"""
        ALTER TABLE lx_source.receipt ADD COLUMN object_name text, ADD COLUMN byte_sha256 text;
        ALTER TABLE lx_source.receipt ADD CONSTRAINT receipt_origin_check CHECK ({schema.ORIGIN_CHECK});
        CREATE TABLE v6.sys_accounts(username text PRIMARY KEY,role text NOT NULL,active boolean NOT NULL);
        INSERT INTO v6.sys_accounts VALUES ('admin','admin',true),('viewer','viewer',true),
              ('paused','admin',false),('second','admin',true)
    """)
    base.install(db)
    for day, batch in DATES.items():
        db.execute("""INSERT INTO v6.focus_origin(store_id,sid,scope_id,batch_id,report_date,
                      legacy_release_id,legacy_scope,received_at,verified_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                   (STORE,SID,SCOPE,batch,day,ANCHOR_ID,LEGACY,AT-10*SECOND,AT-9*SECOND))


def _manifest(db, label, previous=None, scope=SCOPE):
    mapping = {**DATES, NEW:digest(label)}
    return db.execute("""INSERT INTO v6.focus_manifest
        (store_id,sid,scope_id,previous_id,legacy_release_id,first_day,effective_day,last_day,
         product_received_at,published_at,batches,manifest_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING release_id""",
        (STORE,SID,scope,previous,ANCHOR_ID,FIRST-timedelta(days=8),NEW,NEW,AT-6*SECOND,AT-5*SECOND,
         canonical({str(k):v for k,v in mapping.items()}),manifest_hash("preview",STORE,scope,mapping))
        ).fetchone()[0]


def _job(db, base_id, label, **kw):
    data = dict(job_id=digest(label),store_id=STORE,sid=SID,scope_id=SCOPE,username="admin",
                parent_asin=None,child_asin=CHILD,first_day=OLD,last_day=OLD,base_release_id=base_id,
                state="queued",created_at=AT,updated_at=AT,expires_at=AT+timedelta(hours=48))
    data.update(kw)
    db.execute(JOB,tuple(data.values()))
    return data["job_id"]


def _state(db, job_id, state, *, token=None, result=None):
    db.execute("""UPDATE v6.product_review_job SET state=%s,token=COALESCE(%s,token),
                  result_release_id=%s,updated_at=updated_at+interval '1 second' WHERE job_id=%s""",
               (state,token,result,job_id))


def _receipt(db, job_id, day, children, **overrides):
    args = dict(query(SID,day),search_value=sorted(children),length=len(children))
    attrs = dict(kind="focus_manual_product_v1",job_id=job_id,prior_batch_id=DATES[day],day=str(day),query=args)
    attrs.update(overrides)
    key = digest(canonical(attrs))
    db.execute("""INSERT INTO lx_source.receipt(store_id,receipt_id,origin,acquired_at,attrs,object_name,byte_sha256)
                  VALUES (%s,%s,'lingxing-openapi',%s,%s::jsonb,%s,%s)""",
               (STORE,key,RECEIVED,canonical(attrs),PERFORMANCE,SHA))
    return key


def _day(db, job_id, day, receipt=None, changes=None, *, batch=None, sha=SHA, stamp=RECEIVED):
    db.execute(DAY,(job_id,day,batch or DATES[day],stamp,sha,receipt,canonical(changes or {})))


class Access(TestCase):
    def test_no_unexpected_targets_or_lineage_bypass(self):
        db = MagicMock()
        for db.info.dbname, role in (("sales","ruiyi_pc_app"), ("ruiyi",None), ("ruiyi","test_fake"),
                                     ("test_job","public"), ("test_job",'test_q"; SELECT 1;--')):
            with self.assertRaises(InvalidEvidence):
                schema.install(db,role)
        db.execute.assert_not_called()
        ddl = schema.schema()
        self.assertIn("actual IS DISTINCT FROM expected",ddl)
        self.assertIn("PRIMARY KEY (job_id,report_date)",ddl)
        self.assertIn("DEFERRABLE INITIALLY DEFERRED FOR EACH ROW",ddl)
        self.assertNotIn("ON DELETE CASCADE",ddl)
        self.assertNotIn("REFERENCES v6.sys_accounts",ddl)
        for p,c in PAIRS:
            self.assertIn(p,ddl)
            self.assertIn(c,ddl)

    def test_only_worker_state_columns_mutable(self):
        db = MagicMock()
        db.info.dbname = "ruiyi"
        db.execute.return_value.fetchone.side_effect = [
            (True,), (True,),
            (True,True,False,["state","updated_at","token","result_release_id","reason"]),
            (True,True,False,["changes"])]
        with self.assertRaisesRegex(InvalidEvidence,"invalid_review_grants"):
            schema.install(db)
        self.assertIs(db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)


class RollbackOnly(TestCase):
    def _owners(self,db,base_id):
        for kw in (dict(username="viewer"),dict(username="paused"),dict(username="unknown"),
                   dict(parent_asin=PARENT),dict(child_asin=None),dict(child_asin="B0ZZZZZZZZ"),
                   dict(first_day=FIRST-timedelta(days=1)),dict(last_day=NEW),dict(sid=SID+1),
                   dict(scope_id=digest("other")),dict(state="preview")):
            with self.subTest(kw=kw),self.assertRaises(errors.CheckViolation),db.transaction():
                _job(db,base_id,"bad",**kw)
        job = _job(db,base_id,"owners")
        for assignment in ("username='second'","last_day=last_day+1","parent_asin='unspecified'",
                           "expires_at=expires_at+interval '1 hour'","state='confirmed'"):
            with self.assertRaises(errors.CheckViolation),db.transaction():
                db.execute(f"UPDATE v6.product_review_job SET {assignment} WHERE job_id=%s",(job,))
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _day(db,job,OLD)
        _state(db,job,"running")
        _state(db,job,"running")
        for edit in (dict(batch=DATES[FIRST]),dict(stamp=AT-SECOND),dict(stamp=AT+timedelta(hours=48))):
            with self.assertRaises(errors.CheckViolation),db.transaction():
                _day(db,job,OLD,**edit)
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _day(db,job,FIRST)
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"preview",token=TOKEN)
        _day(db,job,OLD)
        with self.assertRaises(errors.UniqueViolation),db.transaction():
            _day(db,job,OLD)
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"preview",token=TOKEN)
        _state(db,job,"unchanged")
        for sql in ("UPDATE v6.product_review_day SET changes=changes","DELETE FROM v6.product_review_day",
                    "TRUNCATE v6.product_review_day","DELETE FROM v6.product_review_job"):
            with self.assertRaisesRegex(errors.RaiseException,"append-only"),db.transaction():
                db.execute(sql)

    def _decisions(self,db,base_id):
        job = _job(db,base_id,"one",first_day=FIRST,last_day=FIRST)
        _state(db,job,"running")
        changes = {CHILD:{"spend":[10,14],"seller_skus":[["AA"],["BB"]],"ad_cvr":[None,0]}}
        with self.assertRaisesRegex(errors.CheckViolation,"missing_review_day"),db.transaction():
            _receipt(db,job,FIRST,[CHILD])
            db.execute("SET CONSTRAINTS ALL IMMEDIATE")
        for who in ([OTHER],sorted(focus.CHILDREN),[CHILD,OTHER]):
            with self.assertRaisesRegex(errors.CheckViolation,"invalid_review_receipt"),db.transaction():
                source = _receipt(db,job,FIRST,who)
                _day(db,job,FIRST,source,changes)
        source = _receipt(db,job,FIRST,[CHILD])
        for delta in ({},{OTHER:{"amount":[2,3]}},{CHILD:{}},{CHILD:{"amount":[2]}},
                      {CHILD:{"spend":[2,2]}},{CHILD:{"amount":[True,3]}},
                      {CHILD:{"amount":["3",4]}},{CHILD:{"surprise":[2,3]}},
                      {CHILD:{"seller_skus":[["A","B"],["B","A"]]}},
                      {CHILD:{"seller_skus":[["A","A"],["B"]]}}):
            with self.subTest(delta=delta),self.assertRaises(errors.CheckViolation),db.transaction():
                _day(db,job,FIRST,source,delta)
        for edit in (dict(stamp=RECEIVED+SECOND),dict(sha=digest("different"))):
            with self.assertRaises(errors.CheckViolation),db.transaction():
                _day(db,job,FIRST,source,changes,**edit)
        _day(db,job,FIRST,source,changes)
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"unchanged")
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"preview")
        _state(db,job,"preview",token=TOKEN)
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _day(db,job,FIRST)
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"confirmed",token=digest("other token"))
        db.execute("UPDATE v6.sys_accounts SET active=false WHERE username='admin'")
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"confirmed")
        db.execute("UPDATE v6.sys_accounts SET active=true WHERE username='admin'")
        _state(db,job,"confirmed")
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"cancelled")
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"applied",result=base_id)
        later = _manifest(db,"result",base_id)
        _state(db,job,"applied",result=later)
        self.assertEqual(db.execute("SELECT state,token,result_release_id FROM v6.product_review_job "
                                    "WHERE job_id=%s",(job,)).fetchone(),("applied",TOKEN,later))

    def _parent(self,db,base_id):
        prior = OLD-timedelta(days=1)
        job = _job(db,base_id,"family",child_asin=None,parent_asin=PARENT,first_day=prior)
        _state(db,job,"running")
        source = _receipt(db,job,OLD,focus.members(PARENT))
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _day(db,job,OLD,source,{OTHER:{"spend":[1,4]}})
        _day(db,job,OLD,source,{CHILD:{"spend":[1,4]}})
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"preview",token=TOKEN)
        _day(db,job,prior)
        _state(db,job,"preview",token=TOKEN)
        self.assertEqual([d for d, in db.execute("SELECT report_date FROM v6.product_review_day "
            "WHERE job_id=%s ORDER BY report_date",(job,))],[prior,OLD])
        _state(db,job,"cancelled")
        with self.assertRaises(errors.CheckViolation),db.transaction():
            _state(db,job,"confirmed")
        db.execute("DELETE FROM v6.sys_accounts WHERE username='admin'")
        self.assertEqual(db.execute("SELECT count(*) FROM v6.product_review_day WHERE job_id=%s",
                                    (job,)).fetchone(),(2,))

    def test_immutable_selection_and_review_before_approval(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        name=_target(dsn)
        with connect(dsn) as db:
            self.assertEqual(db.execute("""SELECT current_database()=%s AND
                ((inet_server_addr() IS NULL AND inet_client_addr() IS NULL) OR
                 (inet_server_addr() IN ('127.0.0.1'::inet,'::1'::inet)
                  AND inet_client_addr() IN ('127.0.0.1'::inet,'::1'::inet)))""",(name,)).fetchone(),(True,))
            empty="SELECT to_regnamespace('v6'),to_regnamespace('lx_source')"
            with db.transaction(force_rollback=True):
                self.assertEqual(db.execute(empty).fetchone(),(None,None))
                _setup(db)
                with self.assertRaisesRegex(errors.CheckViolation,"unknown_receipt_origin_check"),db.transaction():
                    db.execute("ALTER TABLE lx_source.receipt DROP CONSTRAINT receipt_origin_check,"
                               "ADD CONSTRAINT receipt_origin_check CHECK (origin IS NOT NULL)")
                    schema.install(db,role=None)
                schema.install(db,role=None)
                for kind in ("focus_product_capture_v1","unknown"):
                    args=(STORE,digest(kind),AT,canonical(dict(kind=kind)),PERFORMANCE,SHA)
                    sql="""INSERT INTO lx_source.receipt(store_id,receipt_id,origin,acquired_at,attrs,
                        object_name,byte_sha256) VALUES(%s,%s,'lingxing-openapi',%s,%s::jsonb,%s,%s)"""
                    if kind=="unknown":
                        with self.assertRaises(errors.CheckViolation),db.transaction():
                            db.execute(sql,args)
                    else:
                        db.execute(sql,args)
                base_id=_manifest(db,"start")
                self._owners(db,base_id)
                self._decisions(db,base_id)
                self._parent(db,base_id)
                db.execute("SET CONSTRAINTS ALL IMMEDIATE")
            self.assertEqual(db.execute(empty).fetchone(),(None,None))
