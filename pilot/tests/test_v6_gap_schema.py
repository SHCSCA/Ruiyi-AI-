"""Roll-back-only migration checks for the SP and brand batch windows."""
from datetime import timedelta
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

import v6_gap_schema as gaps
import v6_mcp_product as product
import v6_mcp_brand as brand
from v6_metrics import InvalidEvidence, PT
from v6_store import connect
from test_v6_mcp_product import SCOPE, DSN, make, reader, row
from test_v6_mcp_brand import payload, sample


class Gate(unittest.TestCase):
    def test_only_named_isolated_or_bound_preview_database(self):
        db=MagicMock()
        for name in ("postgres","ruiyi_copy","test_","test_DB","x_test","test_a\n"):
            db.info.dbname=name
            with self.assertRaises(InvalidEvidence):
                gaps._authorize(db)
        db.info.dbname="test_migration_1"
        gaps._authorize(db)
        db.info.dbname="ruiyi"
        ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview")
        with patch.object(gaps,"current",return_value=ctx),patch.object(gaps,"bound",return_value=SCOPE) as scope:
            gaps._authorize(db)
            for overrides in (dict(sid=77),dict(store_id="OTHER"),dict(stage="verified")):
                with patch.dict(ctx,overrides),self.assertRaises(InvalidEvidence):
                    gaps._authorize(db)
            scope.return_value=("OTHER",SCOPE[1],SCOPE[2])
            with patch.dict(ctx,store_id="OTHER"),self.assertRaises(InvalidEvidence):
                gaps._authorize(db)

    def test_partial_schema_and_contention_abort_before_alter(self):
        db=MagicMock()
        db.info.dbname="test_gap"
        db.execute.return_value.fetchone.return_value=(False,)
        with self.assertRaisesRegex(InvalidEvidence,"batch_schema_busy"):
            gaps.install(db)
        db.execute.return_value.fetchone.return_value=(True,)
        with patch.object(gaps,"_reference"),patch.object(gaps,"_state",side_effect=[False,True]), \
                self.assertRaisesRegex(InvalidEvidence,"inconsistent_batch_migration"):
            gaps.install(db)
        self.assertFalse(any("ALTER TABLE" in m.args[0] for m in db.execute.call_args_list))


@unittest.skipUnless(DSN,"isolated PostgreSQL only")
class HistorySchema(unittest.TestCase):
    def setUp(self):
        self.db=db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,r"^test_[a-z0-9_]+$")
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
        db.execute(Path(product.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
        db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                    VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
        product.install(db)
        brand.install(db)
        self.enterContext(patch.object(product,"bound",return_value=SCOPE))
        self.now=db.execute("SELECT clock_timestamp()").fetchone()[0]-timedelta(seconds=30)
        self.day=self.now.astimezone(PT).date()
        self.ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",first=self.day-timedelta(days=365),
                      last=self.day)

    def write(self,module,age=0,shift=0):
        at=self.now+timedelta(seconds=shift)
        if at.astimezone(PT).date()!=self.day:
            self.skipTest("Business day rolled over during fixture")
        day=self.day-timedelta(days=age)
        body=make([row()]) if module is product else payload([sample()])
        args=module.collect(SCOPE,day,reader(body),lambda:at,_recovery=age>2)
        return product._write(self.db,SCOPE,day,*args,brand=module is brand,recovered=age>2)

    def read(self,module,age=0):
        day=self.day-timedelta(days=age)
        return module.selected(self.db,self.ctx,SCOPE[2],day,day)[day]

    def test_existing_rows_and_new_ordinary_writes_replay_unchanged(self):
        from psycopg.errors import UniqueViolation
        db=self.db
        before={}
        for module in (product,brand):
            self.write(module)
            before[module]=self.read(module)
        db.execute("SET CONSTRAINTS ALL IMMEDIATE")
        db.execute("SET CONSTRAINTS ALL DEFERRED")
        self.assertEqual(gaps.install(db),dict(status="installed",tables=2))
        self.assertEqual(gaps.install(db),dict(status="unchanged",tables=2))
        for module,table in ((product,"product_day_batch"),(brand,"brand_day_batch")):
            self.assertEqual(db.execute(f"SELECT recovered FROM lx_source.{table}").fetchall(),[(False,)])
            self.assertEqual(self.read(module),before[module])
            self.write(module,age=2)
            self.assertEqual(self.read(module,2)["row_count"],1)
            self.write(module,age=3)
            self.write(module,age=365)
            recovered=self.read(module,3)
            with self.assertRaises(UniqueViolation),db.transaction():
                self.write(module,age=3,shift=1)
            self.assertEqual(self.read(module,3),recovered)
            self.assertEqual(self.read(module,365)["row_count"],1)
            self.assertEqual(self.read(module),before[module])
            self.assertEqual(db.execute(f"SELECT count(*) FROM lx_source.{table} WHERE recovered").fetchone(),(2,))

    def test_flags_dates_status_and_pt_midnight_are_database_constraints(self):
        from psycopg.errors import CheckViolation, NotNullViolation
        gaps.install(self.db)
        for table,tool in gaps._TABLES.items():
            def probe(age,history,n=1,cross=False):
                observed=self.now-timedelta(days=3)
                end=observed+timedelta(hours=26) if cross else observed
                day=observed.astimezone(PT).date()-timedelta(days=age)
                self.db.execute(f"""INSERT INTO lx_source.{table}
                    (store_id,sid,profile_id,capture_id,report_day,tool_id,status,first_seen,last_seen,row_count,
                     page_count,active_rows,manifest_sha256,sheet_totals,recovered)
                    VALUES (%s,%s,%s,repeat('a',64),%s,%s,%s,%s,%s,%s,1,0,repeat('b',64),'{{}}',%s)""",
                    (*SCOPE,day,tool,'checked' if n else 'empty',observed,end,n,history))
            for values in ((-1,False),(3,False),(2,True),(366,True),(3,True,0),(1,False,1,True),(5,True,1,True)):
                with self.subTest(table=table,values=values),self.assertRaises(CheckViolation),self.db.transaction():
                    probe(*values)
            with self.assertRaises(NotNullViolation),self.db.transaction():
                probe(0,None)
            with self.db.transaction(force_rollback=True):
                probe(1,False,0)

    def test_wrong_constraint_index_or_columns_are_not_silently_fixed(self):
        db=self.db
        table="lx_source.brand_day_batch"
        for change in ("ADD COLUMN unexpected boolean",
                       "DROP CONSTRAINT brand_day_batch_check2, ADD CONSTRAINT brand_day_batch_check2 CHECK(true)",
                       "DROP CONSTRAINT brand_day_batch_pkey CASCADE"):
            with db.transaction(force_rollback=True):
                db.execute(f"ALTER TABLE {table} {change}")
                with self.assertRaises(InvalidEvidence):
                    gaps.install(db)
                self.assertEqual(db.execute("""SELECT count(*) FROM pg_attribute
                    WHERE attrelid='lx_source.product_day_batch'::regclass AND attname='recovered'""").fetchone(),(0,))
        gaps.install(db)
        db.execute("DROP INDEX lx_source.product_day_batch_recovered_once")
        db.execute("""CREATE UNIQUE INDEX product_day_batch_recovered_once
                   ON lx_source.product_day_batch(store_id,sid,profile_id,report_day) WHERE NOT recovered""")
        with self.assertRaisesRegex(InvalidEvidence,"unexpected_batch_indexes"):
            gaps.install(db)

    def test_readback_failure_rolls_back_both_tables(self):
        db=self.db
        with patch.object(gaps,"_state",side_effect=[False,False,False]), \
                self.assertRaisesRegex(InvalidEvidence,"batch_migration_readback_failed"):
            gaps.install(db)
        self.assertEqual(gaps.install(db)["status"],"installed")
