"""Test merchant migration as a consumer. No live inputs or deployment commands."""
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import os
import unittest
from unittest.mock import MagicMock, patch

from test_v6_merchant_file import LOG, PERF, STORE, operation, product, workbook
from v6_context import binding
from v6_merchant_file import read_bytes
import v6_merchant_pg as merchant
from v6_metrics import InvalidEvidence
from v6_store import connect, install as install_base


DSN = os.getenv("RUIYI_V6_INTEGRATION_DSN")
SID = 970042
TABLES = ("merchant_source", "merchant_row", "merchant_product_day", "merchant_ad_event")


def samples():
    products = workbook(product(负责人=None),
                        product(日期="2026-11-29", 父ASIN="P000000099", MSKU="ITEM", 点击=Decimal(0)),
                        numbers=[2, 5])
    negative = operation(对象详情=Decimal("7.0"), 操作对象="SP 广告组否定关键词",
                         类型="新增", 操作前的数据="", 操作后的数据="关键词 : 7,匹配方式 : 否定词组",
                         功能来源="网页操作", 广告组="fixture\n组")
    operations = workbook(operation(), negative, operation(), numbers=[2, 14, 36])
    return products, operations


class OfflineReadback(unittest.TestCase):
    def setUp(self):
        self.ctx = dict(store_id=STORE, sid=SID, stage="preview", scope_id="fixture")
        self.content = samples()[0]
        self.doc = read_bytes(self.content, PERF, STORE)
        self.db = MagicMock()
        self.source = (self.content, SID, "performance", self.doc["columns"], self.doc["sheet"],
                       self.doc["row_count"], merchant.VERSION, date(2026, 11, 29), date(2026, 11, 30),
                       self.doc["time_label"])
        self.rows = [(r["row_no"], date.fromisoformat(r["day"]), r["raw"], r["child_asin"],
                      r["parent_asin"], r["skus"], r["values"]) for r in self.doc["rows"]]

    def read(self, rows):
        header = MagicMock()
        header.fetchone.return_value = self.source
        self.db.execute.side_effect = [header, rows]
        merchant._readback(self.db, self.ctx, self.content, self.doc)

    def test_exact_snapshot_and_corrupt_raw_or_normalized_data(self):
        self.read(deepcopy(self.rows))
        for col, field, value in [(2, "销量", "0"), (2, "负责人", ""), (6, "acos", Decimal("0.181"))]:
            data = deepcopy(self.rows)
            data[0][col][field] = value
            with self.subTest(field=field), self.assertRaises(InvalidEvidence):
                self.read(data)

    def test_metadata_compared_before_row_query(self):
        for column, altered in ((0, b"other"), (1, SID+1), (2, "operations"),
                                (3, self.doc["columns"][::-1]), (5, 1), (6, "future"),
                                (7, date(2026, 11, 28)), (9, "foreign time")):
            values = list(self.source)
            values[column] = altered
            with self.subTest(column=column), self.assertRaises(InvalidEvidence):
                db = MagicMock()
                db.execute.return_value.fetchone.return_value = tuple(values)
                merchant._readback(db, self.ctx, self.content, self.doc)
            self.assertEqual(db.execute.call_count, 1)

    def test_strict_json_booleans_and_complete_inventory(self):
        for col, field in ((2, "销量"), (6, "volume")):
            data = deepcopy(self.rows)
            data[0][col][field] = False  # Python False == Decimal(0), unlike JSON false.
            with self.subTest(field=field), self.assertRaises(InvalidEvidence):
                self.read(data)
        for rows in (self.rows[:-1], self.rows+[self.rows[0]], self.rows[::-1]):
            with self.subTest(length=len(rows)), self.assertRaises(InvalidEvidence):
                self.read(rows)

    def test_event_nested_boolean_and_source_projection_independent(self):
        content = samples()[1]
        doc = read_bytes(content, LOG, STORE)
        header = MagicMock()
        header.fetchone.return_value = (content, SID, "operations", doc["columns"], doc["sheet"], 3,
                                        merchant.VERSION, date(2026,11,1), date(2026,11,1), doc["time_label"])
        expected = []
        for r in doc["rows"]:
            expected.append((r["row_no"],date.fromisoformat(r["day"]),r["raw"],datetime.fromisoformat(r["at"]),
                             r["channel"],r["campaign"],r["group"],r["object"],r["source"],r["type"],
                             r["outcome"],r["counted"],r["duplicateOf"],merchant._events(r)))
        self.db.execute.side_effect = [header,deepcopy(expected)]
        merchant._readback(self.db,self.ctx,content,doc)
        for label in ("nested", "match", "raw"):
            rows = deepcopy(expected)
            if label == "nested":
                rows[0][-1]["fields"][0]["numeric"] = 1
            elif label == "match":
                rows[1][-1]["negative"]["match"] = "否定精准"
            else:
                rows[1][2]["对象详情"] = "7.0"
            self.db.execute.side_effect = [header,rows]
            with self.subTest(label=label), self.assertRaises(InvalidEvidence):
                merchant._readback(self.db,self.ctx,content,doc)

    def test_unbound_store_refused_before_db_use(self):
        with self.assertRaises(InvalidEvidence):
            merchant.store(self.db, dict(self.ctx, store_id="another"), self.content, PERF)
        self.db.execute.assert_not_called()


@unittest.skipUnless(DSN, "dedicated rollback PostgreSQL test DSN required")
class MerchantPG(unittest.TestCase):
    """Every change, including the DDL, stays inside one rollback transaction."""

    def setUp(self):
        self.db = db = connect(DSN)
        self.addCleanup(db.close)
        self.assertRegex(db.info.dbname, r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
        self.enterContext(db.transaction(force_rollback=True))
        self.enterContext(patch.dict(os.environ, RUIYI_V6_STORE=STORE,
                                     RUIYI_STORAGE_BACKEND="v6_pg", RUIYI_V6_STAGE="preview",
                                     RUIYI_V6_DEPLOYMENT=""))
        install_base(db, STORE, SID)
        self.ctx = binding(db)
        merchant.install(db)
        self.products, self.operations = samples()
        self.assertEqual(self.counts(), (0, 0, 0, 0))

    def counts(self):
        return tuple(self.db.execute("SELECT count(*) FROM v6."+table+" WHERE store_id=%s",
                                     (STORE,)).fetchone()[0] for table in TABLES)

    def submit(self, payload, name):
        return merchant.store(self.db, self.ctx, payload, name)

    def test_install_and_reuse_preserve_raw_cells_and_source_order(self):
        documents = ((self.products, PERF), (self.operations, LOG))
        first = [self.submit(*d) for d in documents]
        self.assertEqual([(r["state"], r["kind"], r["columns"], r["rows"], r["readback"]) for r in first],
                         [("stored", "performance", 153, 2, True), ("stored", "operations", 13, 3, True)])
        self.assertEqual(self.counts(), (2, 5, 2, 3))

        def manifest():
            return self.db.execute("""SELECT file_sha256,imported_at FROM v6.merchant_inventory
                                  WHERE store_id=%s ORDER BY file_sha256""", (STORE,)).fetchall()

        original = manifest()
        self.assertEqual([k for k, stamp in original], sorted(sha256(content).hexdigest() for content, _ in documents))
        merchant.install(self.db)
        for receipt, (content, name) in zip(first, documents):
            self.assertEqual(self.submit(content, name), dict(receipt, state="reused"))
            doc = read_bytes(content, name, STORE)
            merchant._readback(self.db, self.ctx, content, doc)
            actual = self.db.execute("""SELECT row_no,report_date,raw_payload FROM v6.merchant_row
                                    WHERE store_id=%s AND file_sha256=%s ORDER BY row_no""",
                                     (STORE, receipt["sha256"])).fetchall()
            self.assertEqual(actual, [(r["row_no"], date.fromisoformat(r["day"]), r["raw"]) for r in doc["rows"]])
        self.assertEqual(self.counts(), (2, 5, 2, 3))
        self.assertEqual(manifest(), original)
        product_rows = self.db.execute("""SELECT row_no,seller_skus,metrics FROM v6.merchant_product_day
                                        WHERE store_id=%s ORDER BY row_no""", (STORE,)).fetchall()
        self.assertEqual(product_rows[0][:2], (2, ["S-A", "S-B"]))
        self.assertEqual(product_rows[0][2]["acos"], Decimal("0.1807"))
        self.assertEqual(product_rows[0][2]["spend"], product()["广告花费"])
        self.assertIsNone(product_rows[0][2]["clicks"])
        self.assertEqual(product_rows[1][2]["clicks"], 0)
        events = self.db.execute("""SELECT row_no,local_time,counted,duplicate_of,detail FROM v6.merchant_ad_event
                                  WHERE store_id=%s ORDER BY row_no""", (STORE,)).fetchall()
        self.assertEqual([v[:4] for v in events], [
            (2, datetime(2026,11,1,1,30), True, None), (14, datetime(2026,11,1,1,30), True, None),
            (36, datetime(2026,11,1,1,30), False, 2)])
        self.assertEqual(events[1][-1]["negative"]["text"],"7")
        self.assertEqual(events[1][-1]["negative"]["match"],"否定词组")

    def test_replay_rejects_mutations_without_replacing_historical_data(self):
        for content, name in ((self.products, PERF), (self.operations, LOG)):
            doc = read_bytes(content, name, STORE)
            self.submit(content, name)
            queries = [
                "UPDATE v6.merchant_source SET version='tampered'",
                "UPDATE v6.merchant_source SET sid=sid+1",
                "UPDATE v6.merchant_row SET raw_payload=raw_payload||'{\"extra\":1}'::jsonb",
            ]
            if name == PERF:
                queries.extend([
                    "UPDATE v6.merchant_product_day SET parent_asin=NULL",
                    "UPDATE v6.merchant_product_day SET metrics=jsonb_set(metrics,'{volume}','false')",
                    "UPDATE v6.merchant_row SET raw_payload=jsonb_set(raw_payload,'{销量}','false')",
                    "DELETE FROM v6.merchant_product_day",
                ])
            else:
                queries.extend([
                    "UPDATE v6.merchant_ad_event SET local_time=local_time+interval '1 second'",
                    "UPDATE v6.merchant_ad_event SET detail=jsonb_set(detail,'{success}','1')",
                    "UPDATE v6.merchant_ad_event SET counted=NOT counted",
                    "DELETE FROM v6.merchant_ad_event",
                ])
            for sql in queries:
                with self.subTest(sql=sql), self.db.transaction(force_rollback=True):
                    affected=self.db.execute(sql+" WHERE store_id=%s AND file_sha256=%s",
                                             (STORE,doc["sha256"])).rowcount
                    self.assertGreater(affected,0)
                    with self.assertRaises(InvalidEvidence):
                        merchant._readback(self.db, self.ctx, content, doc)
                    with self.assertRaises(InvalidEvidence):
                        self.submit(content,name)
            self.assertEqual(self.submit(content,name)["state"],"reused")

    def test_digest_constraint_and_pair_failure_rollback(self):
        from psycopg.errors import CheckViolation
        with self.assertRaises(InvalidEvidence):
            with self.db.transaction():
                self.submit(self.products, PERF)
                self.submit(self.operations, "foreign-US-US-操作日志-a.xlsx")
        self.assertEqual(self.counts(), (0,0,0,0))
        first = self.submit(self.products, PERF)
        with self.assertRaises(CheckViolation), self.db.transaction(force_rollback=True):
            self.db.execute("UPDATE v6.merchant_source SET workbook=%s WHERE file_sha256=%s AND store_id=%s",
                            (b"invalid",first["sha256"],STORE))
        self.assertEqual(self.submit(self.products, PERF)["state"],"reused")

    def test_store_binding_and_file_boundaries(self):
        doc=read_bytes(self.products, PERF, STORE)
        for bad in (dict(store_id="ghost"), dict(stage="verified"),
                    dict(sid=SID+1), dict(scope_id="0"*64)):
            with self.subTest(bad=bad), self.assertRaises(InvalidEvidence):
                merchant.store(self.db, dict(self.ctx, **bad), self.products, PERF)
        for other in (product(店铺="another"), product(国家="英国")):
            with self.assertRaises(InvalidEvidence):
                self.submit(workbook(other), PERF)
        self.assertEqual(self.counts(), (0,0,0,0))
        self.submit(self.products, PERF)
        for bad in (dict(store_id="ghost"), dict(sid=SID+1)):
            with self.subTest(bad=bad), self.assertRaises(InvalidEvidence):
                merchant._readback(self.db, dict(self.ctx, **bad), self.products, doc)
        self.assertEqual(self.counts(), (1,2,2,0))
