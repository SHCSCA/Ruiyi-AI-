"""No network or upstream. PG checks, when configured, only inspect rollback fixtures."""
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase,skipUnless
from unittest.mock import MagicMock,patch

from test_v6_store import STORE,SID,DSN,item,page
import v6_pg_history_copy as copy
from v6_metrics import ADDITIVE,PT,InvalidEvidence,bounds
from v6_store import canonical,connect,digest,ingest,install
from v6_release import append,install as release_install,product_scope
from v6_reconcile import compare_repeated_day


DAY=date(2026,11,1)
NOW=bounds(DAY)[1]+timedelta(hours=2)
A,B=digest("left"),digest("right")
CTX=dict(store_id=STORE,sid=SID,scope_id=product_scope(SID),stage="preview",release_id=314,
         first=DAY,last=DAY,closed_through=DAY,intraday=False,published=NOW,batches={DAY:A})
PAIR=dict(left=A,right=B)


def proof(extended=True):
    stats=dict(rows=1,difference_count=0,differences=[],
               fields=list(copy.DAILY_FIELDS if extended else copy.LEGACY_DAILY_FIELDS))
    if extended:
        stats.update(comparison_version=copy.DAILY_COMPARISON,
                     placeholder_rows={"left":1,"right":1},independent_responses=True)
    parts=[STORE,CTX["scope_id"],"daily_recheck_v1",str(DAY),str(DAY),PAIR]
    if extended:
        parts.append(copy.DAILY_COMPARISON)
    return (digest(canonical(parts)),PAIR,"matched",stats,NOW)


def pair():
    values={**dict.fromkeys(copy.DAILY_FIELDS,Decimal(0)),"amount":Decimal("17.01"),
            "spend":Decimal("4.50"),"ad_sales_amount":Decimal("9.00"),"clicks":3}
    a=dict(records={"C":values},first=NOW-timedelta(minutes=3),last=NOW-timedelta(minutes=2),
           rows=2,pages=1,verified=NOW,placeholder=1)
    b=dict(a,first=NOW-timedelta(minutes=1),last=NOW,records={"C":dict(values)})
    return a,b


class Transfer(TestCase):
    def test_latest_exact_proof_only_and_legacy_never_promoted(self):
        db=MagicMock()
        for extended in (False,True):
            spec=proof(extended)
            db.execute.return_value.fetchone.return_value=spec
            check,p,results,stamp=copy._proof(db,CTX,DAY)
            self.assertEqual((check,p,results,stamp),(spec[0],spec[1],spec[3],spec[4]))
            self.assertEqual(len(results["fields"]),18 if extended else 12)
            sql,params=db.execute.call_args.args
            self.assertEqual(params,(STORE,CTX["scope_id"],DAY,DAY,A,NOW))
            self.assertIn("ORDER BY checked_at DESC,check_id DESC LIMIT 1",sql)
            self.assertNotIn("outcome='matched'",sql)
        for j,v in [(0,"a"*64),(1,dict(left=A,right=A)),(1,dict(left=A,right=B,extra="x")),
                    (2,"different"),(3,dict(spec[3],difference_count=1)),
                    (3,dict(spec[3],fields=[])),(3,dict(spec[3],independent_responses=False)),
                    (4,NOW+timedelta(seconds=1))]:
            bad=list(proof())
            bad[j]=v
            db.execute.return_value.fetchone.return_value=bad
            with self.assertRaises(InvalidEvidence):
                copy._proof(db,CTX,DAY)

    def test_declared_metrics_are_rechecked_at_exact_scope(self):
        first,second=pair()
        for ext in (False,True):
            info=proof(ext)[3]
            info["control_totals"]=copy.totals(second["records"],include_extras=ext)
            self.assertEqual(copy._compare(first,second,info),18 if ext else 12)
            with self.assertRaises(InvalidEvidence):
                copy._compare(first,dict(second,first=first["last"]),info)
            with self.assertRaises(InvalidEvidence):
                copy._compare(first,dict(second,placeholder=0),info)
            with self.assertRaises(InvalidEvidence):
                copy._compare(first,second,dict(info,control_totals={}))
            with self.assertRaises(InvalidEvidence):
                copy._compare(first,dict(second,records={"C":dict(second["records"]["C"],acos=None)}),info)
            changed=dict(first,records={"C":dict(first["records"]["C"],clicks=2)})
            if ext:
                with self.assertRaises(InvalidEvidence):
                    copy._compare(changed,second,info)
            else:
                self.assertEqual(copy._compare(changed,second,info),12)

    def test_stream_checks_identical_native_bytes_including_row_order(self):
        src,dst=MagicMock(),MagicMock()
        reader=src.cursor.return_value.__enter__.return_value.copy.return_value.__enter__.return_value
        reader.__iter__.return_value=[b'header',b'first',b'last',b'tail']
        writer=MagicMock()
        it=MagicMock()
        it.__iter__.return_value=[b'headerfirst',b'lasttail']
        sink=dst.cursor.return_value.__enter__.return_value
        sink.copy.side_effect=[nullcontext(writer),nullcontext(it)]
        copy._transfer(src,dst,copy._RECORD,["batch_id","row_no"],A,True)
        self.assertIn("FROM STDIN (FORMAT BINARY)",sink.copy.call_args_list[0].args[0])
        self.assertIn("ORDER BY page_no,row_no",sink.copy.call_args_list[1].args[0])
        self.assertEqual(b''.join(c.args[0] for c in writer.write.call_args_list),b'headerfirstlasttail')
        it.__iter__.return_value=[b'headerlastfirsttail']
        sink.copy.side_effect=[nullcontext(it)]
        with self.assertRaisesRegex(InvalidEvidence,"binary_mismatch"):
            copy._transfer(src,dst,copy._RECORD,["row_no"],A,False)

    def test_reuse_verifies_but_does_not_write(self):
        src,dst=MagicMock(),MagicMock()
        with patch.object(copy,"_stream",return_value=b"proof") as stream:
            for table,stamp in [(copy._BATCH,"verified_at"),(copy._CHECK,"checked_at")]:
                copy._transfer(src,dst,table,[stamp,"store_id"],A,False,timestamp=NOW)
                left,right=stream.call_args_list[-2:]
                self.assertEqual(left.args[2],(NOW,A))
                self.assertEqual(right.args[2],(A,))
                self.assertIn("%s::timestamptz",left.args[1])
                self.assertIn('"'+stamp+'"',right.args[1])
                self.assertNotIn("INTO",right.args[1])
            dst.cursor.assert_not_called()
        for table in ["sys_accounts","sys_capture_checkpoint","sys_release","ods_archive","sys_model_keys"]:
            with self.assertRaises(InvalidEvidence):
                copy._transfer(src,dst,table,["batch_id"],A,True)
        self.assertEqual(len(copy._TABLES),5)

    def test_target_timestamps_do_not_backdate_new_rows_and_idempotent_replay(self):
        first,second=pair()
        transfer_pair={A:first,B:second}
        db=MagicMock()
        later=NOW+timedelta(hours=1)
        def cursor(statement,args=()):
            row=MagicMock()
            if "advisory" in statement:
                row.fetchone.return_value=(True,)
            if "SELECT batch_id,verified_at" in statement:
                row.fetchall.return_value=[(A,NOW)] if not both else [(A,NOW),(B,later)]
            if "SELECT checked_at" in statement:
                row.fetchone.return_value=(later,) if both else None
            if "clock_timestamp()" in statement:
                row.fetchone.return_value=(later,)
            return row
        db.execute.side_effect=cursor
        with patch.object(copy,"_verify_context",return_value=("same",CTX)), \
             patch.object(copy,"_schema",return_value=[]),patch.object(copy,"_transfer") as send:
            def attempt():
                return copy._commit(None,db,CTX,DAY,[],"same","proof",PAIR,NOW,transfer_pair,12)
            both=False
            result=attempt()
            self.assertEqual(result["batches_copied"],1)
            self.assertEqual(result["updates"],{DAY:A})
            self.assertEqual(result["source_checked_at"],NOW)
            self.assertEqual(result["target_checked_at"],later)
            self.assertTrue(result["check_copied"])
            self.assertEqual(len(send.call_args_list),9)
            self.assertEqual([c.args[2] for c in send.call_args_list if c.args[5]],
                             [copy._BATCH,copy._PAGE,copy._RECORD,copy._FACT,copy._CHECK])
            for call in send.call_args_list:
                if call.args[2] in (copy._BATCH,copy._CHECK):
                    self.assertEqual(call.kwargs["timestamp"],NOW if call.args[4]==A else later)
            both=True
            send.reset_mock()
            result=attempt()
            self.assertEqual(result["batches_reused"],2)
            self.assertFalse(result["check_copied"])
            self.assertTrue(send.called)
            self.assertTrue(all(not c.args[5] for c in send.call_args_list))

    def test_day_and_caller_are_pinned_and_no_credentials_in_errors(self):
        src,dst=MagicMock(),MagicMock()
        src.info.dbname=dst.info.dbname="test_example"
        with self.assertRaisesRegex(InvalidEvidence,"isolated_local"):
            copy.copy_selected_day(src,dst,CTX,DAY)
        dst.info.dbname="production"
        with self.assertRaisesRegex(InvalidEvidence,"isolated_local"):
            copy.copy_selected_day(src,dst,CTX,DAY)
        dst.info.dbname="test_target"
        for db in (src,dst):
            db.info.host="/local"
            db.info.encoding="utf-8"
            db.info.server_version=180000
            db.info.transaction_status=0
        with patch.object(copy,"_verify_context",side_effect=Exception("raw fixture context")):
            with self.assertRaisesRegex(InvalidEvidence,"^history_transfer_failed$"):
                copy.copy_selected_day(src,dst,CTX,DAY)
        dst.transaction.assert_not_called()

    def test_uncommitted_failure_cannot_report_progress(self):
        progress=MagicMock()
        a=dict(day=DAY,updates={DAY:A},rows=2)
        with patch.object(copy,"copy_selected_day",side_effect=[a,InvalidEvidence("test")]):
            with self.assertRaises(InvalidEvidence):
                copy.copy_selected_days(None,None,CTX,[DAY,DAY-timedelta(days=1)],progress=progress)
        progress.assert_called_once_with(dict(day=DAY,rows=2))

    def test_source_guards_technical_clock_and_stage(self):
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(NOW,digest('fixture'))
        with patch.object(copy,"head",return_value=CTX):
            self.assertEqual(copy._verify_context(db,CTX,DAY,source=True)[1],CTX)
            for ctx in (dict(CTX,stage="verified"),dict(CTX,sid=SID+1),dict(CTX,release_id=1),
                        dict(CTX,batches={DAY:B})):
                with self.assertRaises(InvalidEvidence):
                    copy._verify_context(db,ctx,DAY,source=True)
            with self.assertRaises(InvalidEvidence):
                copy._verify_context(db,CTX,NOW.astimezone(PT).date(),source=True)


@skipUnless(DSN,"isolated PostgreSQL fixture required")
class SourceFixture(TestCase):
    def test_checked_two_page_pair_corrupt_projection_and_readback(self):
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertTrue(copy._TEST.fullmatch(db.info.dbname))
            install(db,STORE,SID)
            release_install(db)
            day=db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT).date()-timedelta(days=4)
            begin=bounds(day)[1]+timedelta(minutes=10)
            def pack(second):
                rows=[[item("B000000001"),item("B000000002")],[{**item("-"),**dict.fromkeys(ADDITIVE,0)}]]
                pages=[page(block,day=str(day),total=3,no=i,offset=(i-1)*2,length=2,
                           at=(begin+timedelta(seconds=second+i)).isoformat()) for i,block in enumerate(rows,1)]
                return ingest(db,STORE,SID,pages)["batch"]
            left,right=pack(0),pack(10)
            compare_repeated_day(db,STORE,left,right)
            ctx=dict(CTX,**append(db,STORE,CTX["scope_id"],{day:left}))
            check,inputs,info,at=copy._proof(db,ctx,day)
            first=copy._receipt(db,ctx,day,left,at)
            other=copy._receipt(db,ctx,day,right,at)
            self.assertEqual(copy._compare(first,other,info),18)
            schema=copy._schema(db)
            for table in copy._TABLES:
                columns=[col for t,col,*rest in schema if t==table]
                stamp=first["verified"] if table==copy._BATCH else at if table==copy._CHECK else None
                copy._transfer(db,db,table,columns,check if table==copy._CHECK else left,False,timestamp=stamp)
            with db.transaction(force_rollback=True):
                db.execute("UPDATE v6.dwd_product_performance_daily SET clicks=17 WHERE batch_id=%s",(left,))
                with self.assertRaisesRegex(InvalidEvidence,"history_value_mismatch"):
                    copy._receipt(db,ctx,day,left,at)
            with db.transaction(force_rollback=True):
                db.execute("UPDATE v6.ods_response SET request_sha256='changed' WHERE batch_id=%s",(left,))
                with self.assertRaisesRegex(InvalidEvidence,"invalid_history_page"):
                    copy._receipt(db,ctx,day,left,at)
