"""Strict cross-database comparisons of full and compact product projections."""
from contextlib import contextmanager
from datetime import timedelta
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,patch

import v6_pg_history_copy as history
from v6_metrics import ADDITIVE, InvalidEvidence, PT
from v6_store import connect, digest, ingest, install, _product_reference
from test_v6_store import DSN, STORE, SID, item, page

KEY = digest("example")
COLUMNS = ["batch_id","page_no","row_no","child_asin","spend","raw_payload","captured_at"]
OLD = (1,1,False,True,b"native-old",b"native-old")
NEW = (1,1,True,True,b"native-new",b"native-old")
EXTRA = (1,2,False,True,b"unchanged",b"unchanged")


class ProjectionComparison(unittest.TestCase):
    def setUp(self):
        self.src,self.dst = MagicMock(),MagicMock()
        self.src.info.dbname="test_origin"
        self.dst.info.dbname="test_replica"

    def test_copy_hash_and_non_product_guards_take_priority(self):
        with patch.object(history,"_same_projection") as inspect:
            with patch.object(history,"_stream",return_value=b"identical"):
                history._transfer(self.src,self.dst,history._FACT,COLUMNS,KEY,False)
            for rel,write in [(history._FACT,True),(history._RECORD,False),(history._PAGE,False)]:
                with self.subTest(rel=rel), patch.object(history,"_stream",side_effect=[b"a",b"b"]), \
                        self.assertRaisesRegex(InvalidEvidence,"history_binary_mismatch"):
                    history._transfer(self.src,self.dst,rel,COLUMNS,KEY,write)
            self.dst.info.dbname=self.src.info.dbname
            with patch.object(history,"_stream",side_effect=[b"a",b"b"]), \
                    self.assertRaisesRegex(InvalidEvidence,"history_binary_mismatch"):
                history._transfer(self.src,self.dst,history._FACT,COLUMNS,KEY,False)
            inspect.assert_not_called()

    def test_mixed_layout_replay_requires_each_local_original_and_identical_values(self):
        def compare(left,right):
            self.src.execute.return_value.fetchall.return_value=left
            self.dst.execute.return_value.fetchall.return_value=right
            with patch.object(history,"_stream",side_effect=[b"old",b"new"]):
                history._transfer(self.src,self.dst,history._FACT,COLUMNS,KEY,False)
        compare([OLD,EXTRA],[NEW,EXTRA])
        compare([NEW,EXTRA],[OLD,EXTRA])
        for db in self.src,self.dst:
            sql,args=db.execute.call_args.args
            self.assertEqual(args,(KEY,KEY))
            self.assertIn("FULL JOIN originals o USING(batch_id,page_no,row_no)",sql)
            self.assertIn("jsonb_send",sql)
            self.assertIn("sha256(convert_to((o.raw_payload)::text",sql)
            for key,column in history.PRODUCT_FIELDS.items():
                self.assertIn(f"d.{column} IS NOT DISTINCT FROM nullif(o.raw_payload->>'{key}'",sql)
            self.assertIn('d."spend",o.raw_payload,d."captured_at"',sql)
            self.assertIn('d."spend",d."raw_payload",d."captured_at"',sql)
        for left,right in [
            ([],[]),([OLD],[]),([OLD],[OLD]),([NEW],[NEW]),([OLD],[(1,2,*NEW[2:])]),
            ([OLD,EXTRA],[NEW,(*EXTRA[:4],b"changed",EXTRA[-1])]),
            ([OLD],[(*NEW[:5],b"other-column-changed")]),
            ([OLD,OLD],[NEW,NEW]),([OLD],[(*NEW[:3],False,*NEW[4:])]),
            ([(*OLD[:3],None,*OLD[4:])],[NEW]),
        ]:
            with self.subTest(left=left,right=right), self.assertRaisesRegex(InvalidEvidence,"history_binary_mismatch"):
                compare(left,right)

    def test_unsafe_or_incomplete_projection_is_rejected(self):
        for fields in (["page_no","row_no","batch_id"], COLUMNS+["raw_payload"], COLUMNS+["bad.name"]):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_copy_relation"):
                history._fact_signatures(self.src,fields,KEY)
        self.src.execute.assert_not_called()


class OldReplica:
    """A second physical layout in one isolated rollback fixture, never a second login."""
    def __init__(self,db):
        self.db=db
        self.info=SimpleNamespace(dbname='test_older_copy')

    @staticmethod
    def query(sql):
        return sql.replace("v6.dwd_product_performance_daily","pg_temp.full_day")

    def execute(self,sql,args):
        return self.db.execute(self.query(sql),args)

    @contextmanager
    def cursor(self):
        with self.db.cursor() as cur:
            yield SimpleNamespace(copy=lambda sql,args:cur.copy(self.query(sql),args))


@unittest.skipUnless(DSN,"requires isolated PostgreSQL")
class ProjectionPostgres(unittest.TestCase):
    def test_unchanged_copy_replays_both_directions_with_a_placeholder_and_a_mixed_batch(self):
        with connect(DSN) as db, db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,history._TEST)
            install(db,STORE,SID)
            now=db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT)
            day=now.date()-timedelta(days=4)
            rows=[dict(item("A"),item_name="sample",small_image_url="https://example.com/image.png"),
                  {**item("-"),**dict.fromkeys(ADDITIVE,0)},item("B")]
            with patch.dict(os.environ,RUIYI_V6_RECENT_DAYS=""):
                bid=ingest(db,STORE,SID,[page(rows,day=str(day),at=now.isoformat())])["batch"]
            table=history._FACT
            columns=[col for t,col,*rest in history._schema(db) if t==table]
            self.assertIn("raw_payload",columns)
            db.execute("""CREATE TEMP TABLE full_day ON COMMIT DROP AS SELECT *
                          FROM v6.dwd_product_performance_daily WHERE batch_id=%s""",(bid,))
            old=OldReplica(db)
            def verify():
                for src,dst in ((old,db),(db,old)):
                    history._transfer(src,dst,table,columns,bid,False)
            verify()
            db.execute(f"""UPDATE v6.dwd_product_performance_daily
                       SET raw_payload={_product_reference('raw_payload')}
                       WHERE batch_id=%s AND row_no=1""",(bid,))
            verify()
            for sql in [
                "UPDATE v6.dwd_product_performance_daily SET spend=99 WHERE batch_id=%s AND row_no=1",
                "UPDATE v6.dwd_product_performance_daily SET raw_payload=raw_payload||'{\"_lx_ref_v1\":\"stale\"}' WHERE batch_id=%s AND row_no=1",
                "UPDATE v6.dwd_product_performance_daily SET raw_payload=raw_payload||'{\"item_name\":\"wrong\"}' WHERE batch_id=%s AND row_no=1",
                "UPDATE v6.ods_record SET raw_payload=raw_payload||'{\"item_name\":\"wrong\"}' WHERE batch_id=%s AND row_no=1",
                "UPDATE full_day SET raw_payload=raw_payload||'{\"spend\":\"wrong\"}' WHERE batch_id=%s AND row_no=3",
                "DELETE FROM full_day WHERE batch_id=%s AND row_no=1",
            ]:
                with self.subTest(sql=sql),db.transaction(force_rollback=True):
                    db.execute(sql,(bid,))
                    with self.assertRaisesRegex(InvalidEvidence,"history_binary_mismatch"):
                        verify()
            db.execute(f"""UPDATE v6.dwd_product_performance_daily SET raw_payload={_product_reference('raw_payload')}
                       WHERE batch_id=%s AND row_no=3""",(bid,))
            verify()
            # Both copies are wrong in the same way. Comparing the two expanded
            # records would be insufficient without the local ODS checks.
            db.execute("UPDATE full_day SET spend=99 WHERE batch_id=%s AND row_no=1",(bid,))
            db.execute("UPDATE v6.dwd_product_performance_daily SET spend=99 WHERE batch_id=%s AND row_no=1",(bid,))
            with self.assertRaisesRegex(InvalidEvidence,"history_binary_mismatch"):
                verify()
