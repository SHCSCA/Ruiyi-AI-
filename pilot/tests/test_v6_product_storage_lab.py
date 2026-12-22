"""Offline safety checks and byte-level COPY fixtures. No PG or DSN required."""
from datetime import date, timedelta
import json
import unittest
from unittest.mock import MagicMock, patch

import v6_product_storage_lab as lab
from v6_metrics import InvalidEvidence
from v6_store import scope_of


SID = 99
SCOPE = scope_of(lab.PERFORMANCE, dict(sid=str(SID),currency_code="USD",summary_field="asin",
                                       stat_scope="ALL",is_recently_enum=False))
DAY = date(2026,12,15)
KEY = "a"*64
META = (KEY,lab.STORE,SID,lab.product_scope(SID),DAY,2,1,SCOPE)


def cursor_result(one=None, many=None, count=None):
    result = MagicMock(rowcount=count)
    result.fetchone.return_value = one
    result.fetchall.return_value = many
    return result


def copy_reader(db, fragments):
    cursor = db.cursor.return_value.__enter__.return_value
    cursor.copy.return_value.__enter__.return_value = iter(fragments)
    return cursor


class StorageLab(unittest.TestCase):
    def setUp(self):
        self.src, self.dst = MagicMock(), MagicMock()
        self.src.info.dbname = lab.DATABASE
        self.src.info.transaction_status = lab.TransactionStatus.INTRANS
        self.dst.info.dbname = "test_ry46_123abc"
        self.dst.info.transaction_status = lab.TransactionStatus.IDLE
        self.dst.info.host = "/private/pg"
        self.dst.info.port = 55582
        self.src.execute.return_value = cursor_result((True,),[META])

    def test_refuses_alias_non_snapshot_wrong_port_and_tcp(self):
        with self.assertRaises(InvalidEvidence):
            lab.run(self.src,self.src,[KEY])
        for obj, attr, bad in (
            (self.src.info,"transaction_status",lab.TransactionStatus.IDLE),
            (self.dst.info,"transaction_status",lab.TransactionStatus.INTRANS),
            (self.dst.info,"host","127.0.0.1"),(self.dst.info,"host","/path,/other"),
            (self.dst.info,"port",5432),(self.dst.info,"dbname","ruiyi"),
            (self.dst.info,"dbname","test_ry46_x;"),(self.dst.info,"dbname","test_ry46_")):
            with self.subTest(attr=attr,bad=bad),patch.object(obj,attr,bad),self.assertRaises(InvalidEvidence):
                lab.run(self.src,self.dst,[KEY])
        self.src.execute.return_value = cursor_result((False,))
        with self.assertRaisesRegex(InvalidEvidence,"read_only"):
            lab.run(self.src,self.dst,[KEY])
        self.dst.transaction.assert_not_called()
        self.dst.execute.assert_not_called()

    def test_counterfeit_socket_or_occupied_target_never_runs_ddl(self):
        for local, empty in ((False,True),(True,False)):
            self.dst.execute.side_effect = [None,cursor_result((local,)),cursor_result((empty,))]
            with self.assertRaises(InvalidEvidence):
                lab.run(self.src,self.dst,[KEY])
        self.assertTrue(all("CREATE" not in c.args[0] for c in self.dst.execute.call_args_list))
        self.dst.transaction.assert_called_with(force_rollback=True)

    def test_missing_or_inconsistent_metadata_before_target_transaction(self):
        for ids in ([],[KEY,KEY],[KEY.upper()],["not-an-id"],[KEY,"b"*64]):
            with self.assertRaises(InvalidEvidence):
                lab.run(self.src,self.dst,ids)
        for idx,bad in ((1,"elsewhere"),(2,SID+1),(3,"c"*64),(4,DAY+timedelta(days=2)),(7,{})):
            other = list(META)
            other[0], other[idx] = "b"*64,bad
            self.src.execute.return_value = cursor_result((True,),[META,tuple(other)])
            with self.assertRaises(InvalidEvidence):
                lab.run(self.src,self.dst,[KEY,other[0]])
        self.dst.transaction.assert_not_called()

    def test_stream_sensitive_to_all_fields_and_order_even_with_identical_amounts(self):
        query = "SELECT batch_id,page_no,row_no,raw_payload,nested_json FROM lab.original WHERE batch_id=%s"
        def signature(rows, split=False):
            body = lab.canonical(rows).encode()
            cursor = copy_reader(self.src,[body[:12],body[12:]] if split else [body])
            result = lab._stream(self.src,query,KEY)
            self.assertIn("ORDER BY page_no,row_no",cursor.copy.call_args.args[0])
            return result
        row = [KEY,1,1,{"amount":10,"parent":"P","opaque":{"a":1}},{}]
        second = [KEY,1,2,{"amount":10},{}]
        before = signature([row,second])
        self.assertEqual(signature([row,second],True),before)
        self.assertNotEqual(signature([second,row]),before)
        for change in ({"parent":"Q"},{"opaque":{"a":2}},{"image":None},{"amount":"10"}):
            self.assertNotEqual(signature([[*row[:3],{**row[3],**change},{}],second]),before)
        self.assertNotEqual(signature([[*row[:4],{"decoded":1}],second]),before)
        self.assertIn("ROW(store_id,sid,scope_id,report_date,raw_payload)",lab._KEY)
        self.assertIn("REFERENCES lab.payload(fingerprint)",lab._SCHEMA)

    def test_missing_rows_fingerprint_conflict_or_changed_reconstruction_abort(self):
        for positions,valid,checks,error in (
            ([(1,1,3,2)],(2,),[1],"ordinals"),
            ([(1,1,2,2)],(1,),[1],"fingerprint"),
            ([(1,1,2,2)],(2,),[1,2],"readback"),
            ([(1,1,2,2)],(2,),[1,1,2],"readback")):
            self.dst.execute.side_effect = [cursor_result(many=positions),cursor_result(count=1),
                                            cursor_result(count=2),cursor_result(valid)]
            with patch.object(lab,"_stream",side_effect=checks),self.assertRaisesRegex(InvalidEvidence,error):
                lab._batch(self.src,self.dst,META)

    def test_signed_savings_include_both_tables_and_indexes_then_rollback(self):
        self.dst.execute.side_effect = [None,cursor_result((True,)),cursor_result((True,)),None,
                                         cursor_result((2,2,1)),cursor_result((8192,1024)),
                                         cursor_result((6144,512)),cursor_result((4096,512))]
        with patch.object(lab,"_batch",return_value=1):
            result = lab.run(self.src,self.dst,[KEY])
        self.assertEqual((result["saved_bytes"],result["saved_pct"]),(-2048,-25))
        self.assertEqual(result["reused_rows"],1)
        self.assertNotIn(KEY,json.dumps(result))
        self.dst.transaction.assert_called_once_with(force_rollback=True)
        self.src.commit.assert_not_called()
        self.dst.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
