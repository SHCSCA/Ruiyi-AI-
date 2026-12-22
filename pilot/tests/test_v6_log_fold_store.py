"""No provider calls. Full synthetic archive plus optional rollback-only PostgreSQL."""
from dataclasses import replace
from datetime import datetime
import gzip
import os
from unittest import TestCase
from unittest.mock import MagicMock,patch

from psycopg import errors
from psycopg.pq import TransactionStatus

from lx_contract import V3_VERSION
from v6_metrics import InvalidEvidence
import v6_log_fold_store as wall
import v6_store
from v6_store import Page, canonical, digest
from test_v6_log_fold_prefix import JOB, TASK, row
from test_v6_log_span_retry import SID, STORE, PROFILE, NOW, RUN, prefix


def fixture():
    rows=[]
    for day,n in wall.evidence._DAILY.items():
        for i in range(n):
            clock="01:12:00.123456" if day==wall.fold.LAST and i<6 else "04:00:00"
            rows.append(row(len(rows),stamp=f"{day} {clock}",ad_group_name=None))
    pages=tuple(Page.parse(dict(meta,capture_state="complete"),gzip.decompress(body))
                for *_,meta,body,__ in prefix(JOB,rows,7719))
    summary=dict(rows=7719,prefix_rows=6000,ambiguous=6,publication=False,
                 days={str(d):n for d,n in wall.evidence._DAILY.items()},
                 ambiguous_days={"2026-11-01":6})
    archive=wall.evidence.Archive(digest("isolated fold proof"),summary,pages,TASK,RUN,NOW)
    return archive,wall._identity(archive)[1]


def records(rows):
    names=("batch_id","page_no","row_no","report_date","campaign_id","wall_time","proof_sha256","row_sha256")
    return [dict(zip(names,(k,p,n,str(d),cid,t.isoformat(),pin,sha),strict=True))
            for k,p,n,d,cid,t,pin,sha in rows]


class References(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive,cls.batch=fixture()
        cls.rows=wall._records(JOB,cls.batch,cls.archive)
        cls.expected={(7,n):(wall.fold.LAST,str(10000+n-1+6000)) for n in range(437,443)}

    def test_verified_positions_retain_wall_clock_without_utc_choice(self):
        db=MagicMock()
        db.info.dbname="test_fold"
        db.info.transaction_status=TransactionStatus.INTRANS
        db.execute.return_value.fetchall.side_effect=[[],self.rows]
        with patch.object(wall,"verify_pages") as readback:
            result=wall.store(db,self.batch,self.archive)
        self.assertEqual(result,self.expected)
        readback.assert_called_once_with(db,self.batch,self.archive.pages)
        self.assertEqual(db.execute.call_args_list[1].args,
                         (wall._INSERT,(canonical(records(self.rows)),)))
        for key,page,no,day,cid,stamp,proof,sha in self.rows:
            self.assertEqual((key,page,day,proof),(self.batch,7,wall.fold.LAST,self.archive.pin))
            self.assertIsNone(stamp.tzinfo)
            self.assertEqual(stamp,datetime(2026,11,1,1,12,0,123456))
            self.assertEqual(sha,digest(canonical(self.archive.pages[page-1].data[no-1])))
        self.assertNotIn("occurred_at",wall._INSERT)

    def test_refuse_foreign_target_task_scope_or_inconsistent_archive(self):
        db=MagicMock()
        db.info.dbname="other"
        with self.assertRaisesRegex(InvalidEvidence,"invalid_wall_clock_database"):
            wall.install(db)
        db.info.dbname="test_fold"
        db.info.transaction_status=TransactionStatus.IDLE
        with self.assertRaisesRegex(InvalidEvidence,"fold_transaction_required"):
            wall.store(db,self.batch,self.archive)
        db.info.transaction_status=TransactionStatus.INTRANS
        with self.assertRaisesRegex(InvalidEvidence,"wrong_fold_batch"):
            wall.store(db,digest("other"),self.archive)
        for changes in (dict(pin=""),dict(summary=dict(self.archive.summary,ambiguous=5)),
                        dict(pages=self.archive.pages[:7]),dict(task=replace(TASK,scope_id=digest("other")))):
            with self.assertRaises(InvalidEvidence):
                wall.store(db,self.batch,replace(self.archive,**changes))
        db.execute.assert_not_called()

    def test_memory_or_readback_change_is_not_accepted(self):
        page=self.archive.pages[0]
        changed=replace(page,data=[dict(page.data[0],campaign_id=1),*page.data[1:]])
        with self.assertRaisesRegex(InvalidEvidence,"changed_manual_receipt"):
            wall._records(JOB,self.batch,replace(self.archive,pages=(changed,*self.archive.pages[1:])))
        db=MagicMock()
        db.info.dbname="test_fold"
        db.info.transaction_status=TransactionStatus.INTRANS
        db.execute.return_value.fetchall.return_value=self.rows[:5]
        with patch.object(wall,"verify_pages"),patch.object(wall,"_records",return_value=self.rows), \
             self.assertRaisesRegex(InvalidEvidence,"wall_clock_readback_mismatch"):
            wall.store(db,self.batch,self.archive)
        self.assertTrue(all(c.args[0]==wall._READ for c in db.execute.call_args_list))

    def test_privileges_readback_fails_closed(self):
        db=MagicMock()
        db.info.dbname=wall.DATABASE
        db.execute.return_value.fetchone.side_effect=[
            (True,),(True,),(1,),(True,True,False,False,True),(True,True,False,False,False)]
        with self.assertRaisesRegex(InvalidEvidence,"invalid_wall_clock_grants"):
            wall.install(db)
        self.assertIs(db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)

    def test_isolated_ods_guard_and_append_only_reference(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        from test_v6_focus_schema import _target
        name=_target(dsn)
        with v6_store.connect(dsn) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),
                             (name,None))
            v6_store.install(db,STORE,SID)
            v6_store.register_dictionary(db,V3_VERSION)
            db.execute("UPDATE v6.dim_stores SET advertising_authorized=true,profile_ids=ARRAY[%s]::text[] "
                       "WHERE store_id=%s",(PROFILE,STORE))
            wall.install(db)
            info=v6_store.ingest(db,STORE,SID,self.archive.pages,version=V3_VERSION)
            self.assertEqual((info["batch"],info["state"],info["rows"]),(self.batch,"captured",7719))
            source=self.archive.pages[6].data[436]
            raw=canonical(source)
            self.assertEqual(db.execute("SELECT v6.sp_log_wall_json(%s::jsonb)",(raw,)).fetchone(),(raw,))
            def insert(items):
                db.execute(wall._INSERT,(canonical(items),))
            for field in ("row_sha256","proof_sha256","campaign_id","wall_time"):
                invalid=records(self.rows)
                invalid[0][field]={"campaign_id":"1","wall_time":"2026-11-01 01:59:59"}.get(field,digest("bad"))
                with self.subTest(field=field),self.assertRaises(errors.CheckViolation),db.transaction():
                    insert(invalid)
            with self.assertRaises(errors.CheckViolation),db.transaction():
                insert(records(self.rows[:5]))
            for edit in (dict(profile_id=17),dict(sid=13),dict(sponsored_type="sb"),
                         dict(operate_type="adGroups"),dict(ad_group_id=100),dict(ad_group_name="wrong"),
                         dict(operate_time="2026-11-01T01:12:00.123456-07:00"),dict(object_id=1),
                         dict(report_date="2026-10-31")):
                with self.subTest(edit=edit),self.assertRaises(errors.CheckViolation),db.transaction():
                    modified=canonical(dict(source,**edit))
                    db.execute("""UPDATE v6.ods_record SET raw_payload=%s::jsonb
                        WHERE batch_id=%s AND page_no=7 AND row_no=437""",(modified,self.batch))
                    invalid=records(self.rows)
                    invalid[0]["row_sha256"]=digest(modified)
                    insert(invalid)
            self.assertEqual(db.execute(wall._READ).fetchall(),[])
            self.assertEqual(wall.store(db,self.batch,self.archive),self.expected)
            self.assertEqual(db.execute(wall._READ).fetchall(),self.rows)
            self.assertEqual(db.execute("SELECT count(*) FROM v6.dwd_ad_operation_timeline").fetchone(),(0,))
            for sql in ("DELETE FROM v6.sp_log_wall_clock","TRUNCATE v6.sp_log_wall_clock",
                        "UPDATE v6.sp_log_wall_clock SET wall_time=wall_time"):
                with self.assertRaisesRegex(errors.CheckViolation,"wall_clock_append_only"),db.transaction():
                    db.execute(sql)
