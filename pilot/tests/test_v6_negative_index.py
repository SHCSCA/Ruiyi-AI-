"""Projection checks for sealed SP negative receipts and fail-closed readback."""
import unittest
from unittest.mock import MagicMock, patch
import v6_negative_index as ix
from v6_metrics import InvalidEvidence


class NegativeProjection(unittest.TestCase):
    def setUp(self):
        db = self.db = MagicMock()
        self.meta = (1,1,"a"*64,"b"*64,"827","35")
        self.row = ("b",1,1,0,"827","35",None,"1",{"negative_match_type":"negativePhrase"})
        self.result = [("827","35",None,[[1,self.row[-1]]])]

    def run_projection(self, seal=None, rows=None, copied=None):
        def query(sql, *args):
            sql = " ".join(sql.split())
            cur = MagicMock()
            if "FROM v6.bulk_batch" in sql:
                cur.fetchone.return_value = self.meta
            elif "FROM v6.negative_seal" in sql:
                cur.fetchone.return_value = seal
            elif "FROM v6.negative_index" in sql:
                cur.fetchall.return_value = self.result if copied is None else copied
            elif "FROM v6.negative_snapshot" in sql:
                cur.fetchone.return_value = (1,)
            return cur
        self.db.execute.side_effect = query
        with patch.object(ix,"read_page",return_value=[self.row] if rows is None else rows):
            return ix.project(self.db,"fixture","b",free_mib=0)

    def test_seal_replay_and_reject_mismatched_receipt(self):
        self.assertEqual(self.run_projection()["state"],"verified")
        self.assertEqual(self.run_projection(seal=self.meta[:4])["state"],"replayed")
        with self.assertRaisesRegex(InvalidEvidence,"seal_changed"):
            self.run_projection(seal=(1,1,"a"*64,"c"*64))

    def test_replay_reads_content_even_when_seal_is_unchanged(self):
        for copied in ([], [("827","35",None,[[1,{"negative_match_type":"negativeExact"}]])]):
            with self.assertRaisesRegex(InvalidEvidence,"entries_changed"):
                self.run_projection(seal=self.meta[:4],copied=copied)

    def test_unverified_wrong_campaign_and_readback(self):
        with self.assertRaisesRegex(InvalidEvidence,"identity_mismatch"):
            self.run_projection(rows=[(*self.row[:5],"36",*self.row[6:])])
        with self.assertRaisesRegex(InvalidEvidence,"entries_changed"):
            self.run_projection(copied=[])
        self.meta=None
        with self.assertRaisesRegex(InvalidEvidence,"unverified"):
            self.run_projection()


class NegativeGuard(unittest.TestCase):
    def test_real_seal_forbids_insert_and_mutation(self):
        import os
        import gzip
        from pathlib import Path
        from v6_store import connect, install, canonical, digest
        from test_v6_store import STORE, SID
        from test_v6_bulk import negative
        import lx_contract
        dsn = os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("isolated PG required")
        import psycopg
        with connect(dsn) as db, db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.endswith("_test") or db.info.dbname.startswith("test_"))
            install(db,STORE,SID)
            db.execute((Path(ix.__file__).parent/"v6_bulk.sql").read_text("utf8"))
            ix.install(db)
            stamp = "c"*64
            scope = {"endpoint":"/pb/openapi/newad/spNegativeTargetsOrKeywords","endpoint_id":53,
                     "sid":SID,"profile_id":19,"filters":{"target_type":"keyword"}}
            raw = canonical({"code":0,"data":[negative(22)],"total":1}).encode()
            data = gzip.compress(raw)
            receipt = {"page":1,"records":1,"records_through_page":1,"sha256":digest(raw),"request":{}}
            db.execute("""INSERT INTO v6.bulk_batch(batch_id,store_id,sid,scope_id,scope,collector_version,
                contract_version,first_receipt_sha256,expected_rows,page_size,page_count,received_rows,
                state,manifest_sha256,receipts_sha256,verified_at)
                VALUES (%s,%s,%s,%s,%s::jsonb,'fixture',%s,%s,1,1000,1,1,'checked',%s,%s,now())""",
                (stamp,STORE,SID,stamp,canonical(scope),lx_contract.VERSION,stamp,stamp,stamp))
            db.execute("""INSERT INTO v6.bulk_page(batch_id,page_no,observed_at,receipt,receipt_sha256,
                field_issues,row_count,through_count,body_sha256,gzip_sha256,body_gzip,identities)
                VALUES (%s,1,now(),%s::jsonb,%s,'[]',1,1,%s,sha256(%s),%s,ARRAY[gen_random_uuid()])""",
                (stamp,canonical(receipt),stamp,digest(raw),data,data))
            with self.assertRaisesRegex(psycopg.Error,"incomplete_projection"),db.transaction():
                db.execute("INSERT INTO v6.negative_seal VALUES (%s,1,1,now(),now(),%s,%s)",(stamp,stamp,stamp))
            for state in ("verified","replayed"):
                self.assertEqual(ix.project(db,STORE,stamp,free_mib=0)["state"],state)
            for table in ("negative_index","negative_seal"):
                with self.assertRaisesRegex(psycopg.Error,"immutable"),db.transaction():
                    db.execute(f"DELETE FROM v6.{table} WHERE batch_id=%s",(stamp,))
            with self.assertRaisesRegex(psycopg.Error,"already_sealed"),db.transaction():
                db.execute("INSERT INTO v6.negative_index VALUES(%s,1,'19','37','2','[[1,{}]]')",(stamp,))
