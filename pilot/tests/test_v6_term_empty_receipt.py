"""Replayable, unsealed historical empty replies. Rollback-only synthetic PostgreSQL."""
from datetime import timedelta
from unittest.mock import Mock, patch
import unittest

from psycopg.pq import TransactionStatus

import test_v6_term_recovery as fixture
import v6_lingxing_read as wire
import v6_mcp_terms as reports
import v6_report_gaps as gaps
import v6_term_recovery as recovery
import v6_term_seal as seal
from v6_metrics import InvalidEvidence, bounds
from v6_store import canonical, connect, digest


SCOPE=fixture.SCOPE
EMPTY_COUNTS=(1,1,1,0,0,0)  # receipt, ad_capture, ad_page, ad_row, term_batch, term_item


def empty(summary=None,**changes):
    rows=[summary] if summary is not None else []
    data=dict(code=1,success=True,recordsFiltered=0,data=rows)
    raw=canonical(dict(code=1,success=True,data=data,**changes)).encode()
    return raw,data


@unittest.skipUnless(fixture.DSN,"isolated PostgreSQL only")
class EmptyReceipt(unittest.TestCase):
    def setUp(self):
        # The shared fixture owns the only writing connection and rolls the
        # entire test schema back, including every successful nested commit.
        self.fx=fixture.Recovery()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.db=self.fx.db
        self.day=self.fx.day
        self.reader=Mock()
        self.enterContext(patch.object(gaps,"_scope",return_value=SCOPE))
        self.enterContext(patch.object(gaps,"current",return_value=self.fx.ctx))
        self.enterContext(patch.object(gaps,"_capacity"))
        # receive() requires an idle connection. Use only the clock of the
        # same isolated cluster for the fetch while the fixture transaction
        # stays open. The callback is synthetic, never the MCP client.
        clock=self.enterContext(connect(fixture.DSN))
        self.assertEqual(clock.info.dbname,self.db.info.dbname)
        self.assertTrue(clock.autocommit)
        real_receive=recovery.receive
        def staged(db,*args,**kwargs):
            self.assertIs(db,self.db)
            self.assertEqual(clock.info.transaction_status,TransactionStatus.IDLE)
            return real_receive(clock,*args,**kwargs)
        self.receive=self.enterContext(patch.object(recovery,"receive",side_effect=staged))

    def run_day(self,reader):
        return gaps._term_day(self.db,SCOPE,self.day,reader)

    def held(self,reader):
        result=self.run_day(reader)
        self.assertEqual((result["status"],result["reason"],result["rows"],result["pages"]),
                         ("held","verified_empty_term",0,1))
        self.assertEqual(self.fx.counts(),EMPTY_COUNTS)
        self.assertEqual(reports._inventory(self.db.execute(reports._BATCHES,
            (*SCOPE,self.day,self.day,wire.TERM)),SCOPE,[self.day]),{})
        return result

    def test_empty_original_is_verified_held_and_reused_without_a_second_fetch(self):
        for summary in (None,dict(impressions=0,clicks=0,spends="0.00",sales="0",orders=0,ad_units=0)):
            with self.subTest(summary=summary),self.db.transaction(force_rollback=True):
                self.reader.reset_mock()
                self.receive.reset_mock()
                self.reader.fetch.return_value=empty(summary)
                raw=self.reader.fetch.return_value[0]
                self.held(self.reader)
                self.reader.fetch.assert_called_once_with(wire.TERM,
                    wire.request(wire.TERM,SCOPE[2],self.day,self.day),SCOPE[2])
                sql="""SELECT a.capture_id,a.status,a.expected,a.page_count,a.first_seen,a.last_seen,
                              p.page_no,p.row_count,p.receipt_id,r.acquired_at,r.byte_sha256,r.content
                       FROM lx_source.ad_capture a JOIN lx_source.ad_page p USING(store_id,capture_id)
                       JOIN lx_source.receipt r USING(store_id,receipt_id)
                       WHERE a.store_id=%s AND a.sid=%s AND a.profile_id=%s AND a.tool_id=%s
                         AND a.first_day=%s AND a.last_day=%s"""
                args=(*SCOPE,wire.TERM,self.day,self.day)
                original,=self.db.execute(sql,args).fetchall()
                key,status,n,pages,lo,hi,page,rows,oid,at,sha,content=original
                self.assertEqual((status,n,pages,page,rows),("empty",0,1,1,0))
                self.assertEqual((lo,hi,content,sha),(at,at,raw,digest(raw)))
                self.assertGreaterEqual(lo,bounds(self.day)[1])
                header=self.db.execute(seal._CAPTURE,(*SCOPE,key,wire.TERM,self.day,self.day)).fetchone()
                data=self.db.execute(seal._PAGES,(SCOPE[0],key,wire.TERM))
                values,meta=seal._verify(SCOPE,self.day,key,header,data)
                self.assertEqual(values,[])
                self.assertEqual((meta[3],meta[4],meta[7],meta[8]),(key,self.day,0,1))
                self.held(self.fx.never)
                self.fx.never.fetch.assert_not_called()
                self.receive.assert_called_once()
                self.assertEqual(self.db.execute(sql,args).fetchall(),[original])

    def test_invalid_empty_packet_does_not_survive_a_failed_check(self):
        for sample in (empty({"spends":"0.01"}),empty({"report_date":str(self.day+timedelta(days=1))}),
                       empty({"currency_code":"EUR"}),empty(report_date=str(self.day-timedelta(days=1)))):
            with self.subTest(case=sample[0][:120]):
                self.reader.fetch.return_value=sample
                with self.assertRaises(InvalidEvidence):
                    self.run_day(self.reader)
                self.assertEqual(self.fx.counts(),(0,)*6)

    def test_wrong_original_clock_or_unverified_page_blocks_refetch(self):
        for when in (bounds(self.day)[0]+timedelta(hours=1),bounds(self.day)[1]-timedelta(microseconds=1)):
            with self.subTest(when=when),self.db.transaction(force_rollback=True):
                self.fx.archive(at=when,empty=True)
                with self.assertRaises(InvalidEvidence):
                    self.run_day(self.fx.never)
                self.assertEqual(self.fx.counts(),EMPTY_COUNTS)
        self.reader.fetch.return_value=empty()
        self.held(self.reader)
        with self.db.transaction(force_rollback=True):
            self.db.execute("UPDATE lx_source.receipt SET attrs='{}'::jsonb")
            with self.assertRaises(InvalidEvidence):
                self.run_day(self.fx.never)
            self.assertEqual(self.fx.counts(),EMPTY_COUNTS)
        with self.db.transaction(force_rollback=True):
            self.db.execute("DELETE FROM lx_source.ad_page")
            with self.assertRaises(InvalidEvidence):
                self.run_day(self.fx.never)
            self.assertEqual(self.fx.counts(),(1,1,0,0,0,0))
        self.held(self.fx.never)
        self.fx.never.fetch.assert_not_called()

    def test_changed_staging_clock_and_post_store_failure_roll_back_all_rows(self):
        self.reader.fetch.return_value=empty()
        stage=self.receive.side_effect
        def stale(*args,**kwargs):
            scope,day,started,packets=stage(*args,**kwargs)
            return scope,day,started-timedelta(days=1),packets
        self.receive.side_effect=stale
        with self.assertRaises(InvalidEvidence):
            self.run_day(self.reader)
        self.assertEqual(self.fx.counts(),(0,)*6)
        self.receive.side_effect=stage
        with patch.object(seal,"_verify",side_effect=InvalidEvidence("broken_replay")) as verify:
            with self.assertRaises(InvalidEvidence):
                self.run_day(self.reader)
            verify.assert_called()
        self.assertEqual(self.fx.counts(),(0,)*6)
        self.held(self.reader)
