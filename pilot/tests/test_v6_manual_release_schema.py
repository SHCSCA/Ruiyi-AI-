"""Verify the view-only migration and lineage in a rollback-only local database."""
from datetime import timedelta
import os
from unittest import TestCase
from unittest.mock import MagicMock

import v6_focus_recheck_schema as automatic
import v6_manual_release_schema as views
import v6_manual_review_schema as manual
from v6_focus_openapi import query
from v6_metrics import InvalidEvidence, PERFORMANCE, bounds
from v6_release import manifest_hash
from v6_store import canonical, connect, digest
from test_v6_focus_schema import ANCHOR_ID, ARCHIVE, NEW, OLD, SCOPE, SECOND, SID, STORE, _target
from test_v6_focus_recheck_schema import _origin, _selected, INSERT
from test_v6_manual_review_schema import _setup, _job, _state, _day, CHILD, SHA, TOKEN


DAY = timedelta(days=1)
RUN = NEW + 100*DAY
LATE = RUN - DAY
AUTO = RUN - 3*DAY
STAMP = bounds(RUN)[0] + timedelta(hours=4)
CHECKED = STAMP + 20*SECOND


def _version(db, seq, previous, batches, *, scope=SCOPE):
    stamp = STAMP + seq*60*SECOND
    mapping = {**batches, RUN: digest("tail" + str(seq))}
    return db.execute("""INSERT INTO v6.focus_manifest
        (store_id,sid,scope_id,previous_id,legacy_release_id,first_day,effective_day,last_day,
         product_received_at,published_at,batches,manifest_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING release_id""",
        (STORE,SID,scope,previous,ANCHOR_ID,OLD,NEW,RUN,stamp,stamp+SECOND,
         canonical({str(k):v for k,v in mapping.items()}),
         manifest_hash("preview",STORE,scope,mapping))).fetchone()[0]


def _review(db,job_id,day,old):
    key=digest(job_id+str(day))
    params=dict(query(SID,day),length=1,search_value=[CHILD])
    attrs=dict(kind="focus_manual_product_v1",job_id=job_id,prior_batch_id=old,query=params,day=str(day))
    db.execute("""INSERT INTO lx_source.receipt
           (store_id,receipt_id,origin,acquired_at,attrs,object_name,byte_sha256)
           VALUES(%s,%s,'lingxing-openapi',%s,%s::jsonb,%s,%s)""",
           (STORE,key,CHECKED,canonical(attrs),PERFORMANCE,SHA))
    _day(db,job_id,day,key,{CHILD:{"spend":[10,9],"amount":[20,30]}},batch=old,stamp=CHECKED)
    db.execute("""INSERT INTO v6.focus_origin
           (store_id,sid,scope_id,batch_id,report_date,receipt_id,fact_key,received_at,verified_at)
           VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
           (STORE,SID,SCOPE,key,day,key,digest("facts"+key),CHECKED,CHECKED+SECOND))
    return key


def _batch(db,key):
    return db.execute("""SELECT source_kind,endpoint,received_rows FROM v6.focus_batch
                         WHERE store_id=%s AND scope_id=%s AND batch_id=%s""",
                      (STORE,SCOPE,key)).fetchall()


def _preview(db,label,base,original,dates):
    job = _job(db,base,label,first_day=dates[0],last_day=dates[-1],
               created_at=STAMP+2*SECOND,updated_at=STAMP+2*SECOND,expires_at=STAMP+2*DAY)
    _state(db,job,"running")
    updates = {day:_review(db,job,day,original[day]) for day in dates}
    _state(db,job,"preview",token=TOKEN)
    return job,updates


class Migration(TestCase):
    def test_only_views_change_and_unknown_targets_are_rejected(self):
        ddl=views.schema()
        self.assertIn("CREATE VIEW v6.focus_review_history AS",ddl)
        self.assertEqual(ddl.count("CREATE OR REPLACE VIEW"),2)
        self.assertNotRegex(ddl,r"(?i)\b(?:CREATE TABLE|ALTER TABLE|DROP|INSERT|DELETE|UPDATE|TRUNCATE)\b")
        db=MagicMock()
        for db.info.dbname, role in (("other","ruiyi_pc_app"),("ruiyi",None),("test_case","public")):
            with self.assertRaises(InvalidEvidence):
                views.install(db,role)
        db.execute.assert_not_called()

    def test_cannot_grant_history_write_access(self):
        db=MagicMock()
        db.info.dbname="ruiyi"
        db.execute.return_value.fetchone.side_effect=[(True,),(True,),(True,True)]
        with self.assertRaisesRegex(InvalidEvidence,"invalid_review_grants"):
            views.install(db)
        self.assertIs(db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)


class Isolated(TestCase):
    def _run(self,db):
        _setup(db)
        db.execute("""UPDATE v6.sys_batch s SET received_at=o.received_at,verified_at=o.verified_at
            FROM v6.focus_origin o WHERE s.batch_id=o.batch_id AND s.batch_id=%s""",(ARCHIVE,))
        automatic.install(db, role=None)
        manual.install(db, role=None)
        def acl():
            return db.execute("""SELECT oid,relowner,relacl::text FROM pg_class
                WHERE oid IN ('v6.focus_release_day'::regclass,'v6.focus_batch'::regclass)
                ORDER BY oid""").fetchall()
        before=acl()
        views.install(db,role=None)
        self.assertEqual(before,acl())
        with self.assertRaisesRegex(InvalidEvidence,"unexpected_manual_release_schema"):
            views.install(db,role=None)
        def columns(name):
            return db.execute("""SELECT attname,atttypid,atttypmod FROM pg_attribute
               WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum""",
                              (name,)).fetchall()
        self.assertEqual(columns("v6.focus_review_history"),columns("v6.focus_recheck"))
        original={OLD:ARCHIVE,NEW:_origin(db,"regular",STAMP-SECOND,NEW),
                  LATE:_origin(db,"rolling",STAMP-SECOND,LATE),
                  AUTO:_origin(db,"auto prior",STAMP-SECOND,AUTO)}
        base=_version(db,0,None,original)
        for day in original:
            self.assertEqual(_selected(db,base,day),[original[day]])
        self.assertEqual(_batch(db,original[NEW]),[("lingxing_openapi",PERFORMANCE,28)])
        self.assertEqual(_batch(db,ARCHIVE),[("response",PERFORMANCE,28)])
        job,updates=_preview(db,"multi",base,original,[OLD,NEW])
        # A legitimate same-day product publication came after collection.
        prior=_version(db,1,base,original)
        new={**original,**updates}
        result=_version(db,2,prior,new)
        for day,key in updates.items():
            self.assertEqual(_selected(db,result,day),[])
            self.assertEqual(_batch(db,key),[])
        _state(db,job,"confirmed")
        self.assertEqual(db.execute("SELECT count(*) FROM v6.focus_review_history").fetchone(),(0,))
        _state(db,job,"applied",result=result)
        history=db.execute("""SELECT report_date,checkpoint,run_day,checked_at,prior_release_id,release_id,
              prior_batch_id,batch_id,source_sha256,changes FROM v6.focus_review_history ORDER BY report_date""").fetchall()
        self.assertEqual(history,[(d,-1,RUN,CHECKED,prior,result,original[d],updates[d],
                                   SHA,{CHILD:["amount","spend"]}) for d in (OLD,NEW)])
        later=_version(db,3,result,new)
        continued=_version(db,4,later,new)
        fork=_version(db,5,base,new)
        reverted=_version(db,6,continued,original)
        reintroduced=_version(db,7,reverted,new)
        for day,key in updates.items():
            self.assertEqual(_batch(db,key),[("lingxing_openapi",PERFORMANCE,28)])
            for rid in (base,prior,reverted):
                self.assertEqual(_selected(db,rid,day),[original[day]])
            for rid in (result,later,continued):
                self.assertEqual(_selected(db,rid,day),[key])
            for rid in (fork,reintroduced):
                self.assertEqual(_selected(db,rid,day),[])
        # A submitted review cannot approve D1/D2 or unrelated prior scope.
        for label,seq,dates,previous in (
            ("too-recent",8,[LATE],prior),
            ("stale-one-day",9,[OLD,NEW],_version(db,10,base,{**original,NEW:updates[NEW]})),
            ("unrelated",11,[OLD],_version(db,12,None,original)),
            ("different-scope",13,[OLD],_version(db,14,base,original,scope=digest("other scope")))):
            job,changes=_preview(db,label,base,original,dates)
            _state(db,job,"confirmed")
            rid=_version(db,seq+10,previous,{**original,**changes})
            _state(db,job,"applied",result=rid)
            for day,key in changes.items():
                self.assertEqual(_selected(db,rid,day),[])
                self.assertEqual(_batch(db,key),[])
        self.assertEqual(db.execute("SELECT count(*) FROM v6.focus_review_history").fetchone(),(2,))
        # A regular review still uses its own table and original timestamp.
        at=STAMP+timedelta(minutes=31)
        auto=_origin(db,"automatic",at,AUTO)
        regular=_version(db,32,continued,{**new,AUTO:auto})
        db.execute(INSERT,(STORE,SID,SCOPE,AUTO,3,RUN,at,continued,regular,original[AUTO],auto,
                           digest("test response"),canonical({CHILD:["spend"]})))
        self.assertEqual(db.execute("""SELECT * FROM v6.focus_review_history WHERE checkpoint=3""").fetchall(),
                         db.execute("SELECT * FROM v6.focus_recheck").fetchall())
        self.assertEqual(_selected(db,regular,OLD),[updates[OLD]])
        self.assertEqual(_selected(db,regular,AUTO),[auto])
        db.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def test_manual_approval_is_scoped_versioned_and_inherited(self):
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
                self._run(db)
            self.assertEqual(db.execute(empty).fetchone(),(None,None))
