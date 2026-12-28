"""Rollback-only term recovery tests using actual archive, sealing and report readers."""
from datetime import date, timedelta
from decimal import Decimal
import os
from pathlib import Path
from unittest.mock import Mock, patch
import unittest

from lx_contract import strict_loads
import v6_lingxing_read as wire
import v6_mcp_terms as reports
from v6_metrics import InvalidEvidence, PT, bounds
from v6_store import canonical, connect, digest
import v6_term_seal as seal
import v6_term_recovery as recovery


DSN=os.getenv("RUIYI_V6_INTEGRATION_DSN")
SCOPE=("GOTONOVO-US",52,"775512398")
DAY=timedelta(days=1)


def packet(day,*,text="hardware faucet",empty=False,summary=None,**changes):
    totals=dict(impressions=20,clicks=3,spends="3.6001",sales="59.49",orders=1,ad_units=2,
                cpc="1.20",acos="6.05",roas="16.52")
    item=dict(totals,profile_id=SCOPE[2],store_name=SCOPE[0],store_country="US",campaign_id="82",
              ad_group_id="83",sponsored_type="sp",ads_object="keyword",keyword_id="999",
              record_id="fixture-record",key="fixture-key",query=text,match_type="exact",
              report_date=str(day),currency_code="USD")
    item.update(changes)
    data=dict(code=1,success=True,recordsFiltered=int(not empty),
              data=[] if empty else [{**totals,**(summary or {})},item])
    return canonical(dict(code=1,success=True,data=data)).encode(),data


class Fixture(unittest.TestCase):
    def test_synthetic_archive_passes_live_replay_rules_without_a_reader(self):
        day=date(2026,11,1)
        at=bounds(day)[1]+timedelta(minutes=15)
        raw,data=packet(day)
        self.assertEqual(strict_loads(raw)["data"],data)
        query=wire.request(wire.TERM,SCOPE[2],day,day)
        filters={k:v for k,v in query.items() if k!="page"}
        sha=digest(raw)
        attrs=dict(query=query,at=at.isoformat())
        receipt=digest(canonical([SCOPE[0],"lingxing-mcp",wire.TERM,sha,attrs]))
        key=digest(canonical([*SCOPE,wire.TERM,filters,[[at.isoformat(),sha]]]))
        records=wire.business(data,wire.TERM,SCOPE[0],SCOPE[2],day,day)
        index=[list(r[:4]) for r in records]
        pages=[(1,1,receipt,raw,sha,at,attrs,True,index)]
        header=(filters,"checked",1,1,at,at,True,1)
        rows,meta=seal._verify(SCOPE,day,key,header,pages)
        self.assertEqual((len(rows),meta[3],meta[4]),(1,key,day))
        self.assertEqual(rows[0][-7:-3],(Decimal("3.6001"),Decimal("59.49"),1,2))

    def test_operator_rejects_wrong_scope_or_dates_before_lookup(self):
        from psycopg.pq import TransactionStatus
        db,reader=Mock(),Mock()
        db.info.transaction_status=TransactionStatus.INTRANS
        today=date(2026,12,15)
        ctx=dict(stage="preview",store_id=SCOPE[0],sid=SCOPE[1])
        for age in (-1,0,1,2,366):
            with self.assertRaises(InvalidEvidence):
                recovery.recover(db,ctx,SCOPE,today-age*DAY,today,reader,write=True)
        for change in (dict(stage="verified"),dict(store_id="OTHER"),dict(sid=0)):
            with self.assertRaises(InvalidEvidence):
                recovery.recover(db,dict(ctx,**change),SCOPE,today-3*DAY,today,reader,write=True)
        db.info.transaction_status=TransactionStatus.IDLE
        with self.assertRaises(InvalidEvidence):
            recovery.recover(db,ctx,SCOPE,today-3*DAY,today,reader,write=True)
        db.execute.assert_not_called()
        reader.fetch.assert_not_called()


@unittest.skipUnless(DSN,"isolated PostgreSQL only")
class Recovery(unittest.TestCase):
    def setUp(self):
        self.db=db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,r"^test_[a-z0-9_]+$")
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
        for name in ("v6_lingxing_pg.sql","v6_term_seal.sql"):
            db.execute(Path(seal.__file__).with_name(name).read_text("utf-8"))
        db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                   VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
        self.now=db.execute("SELECT clock_timestamp()").fetchone()[0]
        self.today=self.now.astimezone(PT).date()
        self.day=self.today-8*DAY
        self.at=bounds(self.day)[1]+timedelta(minutes=5)
        self.ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",release_id=537,
                      published=self.now,first=self.today-365*DAY,last=self.today,
                      closed_through=self.today-DAY,batches={self.day:digest("pinned")})
        self.enterContext(patch.object(seal,"binding",return_value=self.ctx))
        for module in (wire,seal,reports):
            self.enterContext(patch.object(module,"bound",return_value=SCOPE))
        self.enterContext(patch.object(reports,"DATABASE",db.info.dbname))
        self.enterContext(patch.object(wire.Reader,"__init__",side_effect=AssertionError("no network")))
        self.never=Mock()
        self.never.fetch.side_effect=AssertionError("stored evidence must not trigger another request")

    def archive(self,at=None,**changes):
        source=Mock()
        source.fetch.return_value=packet(self.day,**changes)
        result=wire.capture(self.db,source,wire.TERM,self.day,self.day,include_capture_id=True,
                            receipt_clock=lambda:at or self.at)
        source.fetch.assert_called_once_with(wire.TERM,wire.request(wire.TERM,SCOPE[2],self.day,self.day),SCOPE[2])
        return result["capture_id"]

    def recover(self,write=False,reader=None):
        # Match the operator's one-day transaction. A failed verification
        # must never leave a partial archive or new financial projection.
        with self.db.transaction():
            self.db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                            ("fixture-term:"+str(self.day),))
            return recovery.recover(self.db,self.ctx,SCOPE,self.day,self.today,
                                    reader if reader is not None else self.never,write=write)

    def counts(self):
        return self.db.execute("""SELECT (SELECT count(*) FROM lx_source.receipt),
            (SELECT count(*) FROM lx_source.ad_capture),(SELECT count(*) FROM lx_source.ad_page),
            (SELECT count(*) FROM lx_source.ad_row),(SELECT count(*) FROM lx_source.term_batch),
            (SELECT count(*) FROM lx_source.term_item)""").fetchone()

    def proof(self):
        rows=self.db.execute(reports._BATCHES,(*SCOPE,self.day,self.day,wire.TERM))
        return reports._inventory(rows,SCOPE,[self.day])[self.day]

    def test_existing_unsealed_archive_only_adds_one_projection_and_is_repeat_safe(self):
        key=self.archive()
        self.assertEqual(self.recover()["status"],"unsealed")
        self.assertEqual(self.counts(),(1,1,1,1,0,0))
        result=self.recover(True)
        self.assertEqual((result["status"],result["rows"],result["source"]),("committed",1,"original"))
        self.assertEqual(self.counts(),(1,1,1,1,1,1))
        chosen=self.proof()
        self.assertEqual((chosen[0],*chosen[2:]),(key,self.at,1,"ready"))
        report=reports.read(self.db,self.ctx,self.day,self.day)
        item,=report["items"]
        self.assertEqual((item["query"],item["metrics"]["cost"],item["metrics"]["orders"]),
                         ("hardware faucet",Decimal("3.6001"),1))
        for write in (False,True):
            self.assertEqual(self.recover(write)["status"],"preserved")
            self.assertEqual(self.proof(),chosen)
            self.assertEqual(self.counts(),(1,1,1,1,1,1))
        self.never.fetch.assert_not_called()

    def test_missing_original_only_fetches_when_writing(self):
        self.assertEqual(self.recover()["status"],"missing_original")
        self.assertEqual(self.counts(),(0,0,0,0,0,0))
        source=Mock()
        source.fetch.return_value=packet(self.day)
        result=self.recover(True,source)
        self.assertEqual((result["status"],result["rows"],result["source"]),("committed",1,"new"))
        source.fetch.assert_called_once_with(wire.TERM,wire.request(wire.TERM,SCOPE[2],self.day,self.day),SCOPE[2])
        self.assertEqual(self.counts(),(1,1,1,1,1,1))
        self.assertEqual(self.proof()[3:],(1,"ready"))
        self.assertEqual(self.recover(True)["status"],"preserved")
        self.never.fetch.assert_not_called()

    def test_staged_packet_is_bound_to_day_and_preserves_original_clock(self):
        from v6_term_recovery import receive
        from psycopg.pq import TransactionStatus
        staged=Mock(autocommit=True)
        staged.info.transaction_status=TransactionStatus.INTRANS
        with self.assertRaises(InvalidEvidence):
            receive(staged,SCOPE,self.day,self.today,self.never)
        staged.info.transaction_status=TransactionStatus.IDLE
        stamp=self.now-timedelta(seconds=1)
        if stamp.astimezone(PT).date()!=self.today:self.skipTest("PT midnight")
        staged.execute.return_value.fetchone.return_value=(stamp,)
        api=Mock()
        api.fetch.return_value=packet(self.day)
        original=receive(staged,SCOPE,self.day,self.today,api)
        with self.assertRaises(InvalidEvidence),self.db.transaction():
            recovery.recover(self.db,self.ctx,SCOPE,self.day-DAY,self.today,
                             self.never,write=True,received=original)
        self.assertEqual(self.counts(),(0,0,0,0,0,0))
        result=recovery.recover(self.db,self.ctx,SCOPE,self.day,self.today,
                                self.never,write=True,received=original)
        self.assertEqual((result["source"],self.proof()[2]),("new",stamp))
        self.never.fetch.assert_not_called()
        api.fetch.assert_called_once()
        self.assertEqual(self.counts(),(1,1,1,1,1,1))

    def test_existing_intraday_wrong_day_and_bad_total_are_never_promoted(self):
        bad=[dict(empty=True,at=bounds(self.day)[0]+timedelta(hours=2)),
             dict(at=bounds(self.day)[0]+timedelta(hours=2)),
             dict(report_date=str(self.day-DAY)),dict(summary={"report_date":str(self.day+DAY)}),
             dict(summary={"spends":"3.60"})]
        for change in bad:
            with self.subTest(change=change),self.db.transaction(force_rollback=True):
                self.archive(**change)
                before=self.counts()
                with self.assertRaises(InvalidEvidence):
                    self.recover(True)
                self.assertEqual(self.counts(),before)
                self.never.fetch.assert_not_called()

    def test_tied_or_corrupt_latest_capture_never_falls_back(self):
        self.archive()
        with self.db.transaction(force_rollback=True):
            self.archive(text="other")
            with self.assertRaises(InvalidEvidence):
                self.recover(True)
            self.assertEqual(self.counts(),(2,2,2,2,0,0))
        key=self.archive(at=self.at+timedelta(minutes=1),text="latest")
        self.db.execute("UPDATE lx_source.ad_row SET raw_payload='{}'::jsonb WHERE capture_id=%s",(key,))
        with self.assertRaises(InvalidEvidence):
            self.recover(True)
        self.assertEqual(self.counts(),(2,2,2,2,0,0))
        self.never.fetch.assert_not_called()

    def test_verified_empty_archive_keeps_one_receipt_without_promoting_it(self):
        api=Mock()
        api.fetch.return_value=packet(self.day,empty=True)
        value=self.recover(True,api)
        self.assertEqual(value,dict(status="held",reason="verified_empty_term",rows=0,pages=1,source="new"))
        api.fetch.assert_called_once()
        for write in (False,True):
            self.assertEqual(self.recover(write),dict(value,source="original"))
            self.assertEqual(self.counts(),(1,1,1,0,0,0))
        self.never.fetch.assert_not_called()
        import v6_annual_coverage as annual
        import v6_gap_attempts as events
        events.install(self.db)
        events.record(self.db,SCOPE,self.day,"terms","held","verified_empty_term")
        feed=dict(key="terms",days=[dict(day=self.day,**annual._cell("missing"))])
        annual._apply_holds(self.db,SCOPE,[self.day],[feed],self.db.execute("SELECT clock_timestamp()").fetchone()[0])
        self.assertEqual(feed["days"][0],dict(day=self.day,**annual._cell("held_empty")))
        self.assertEqual(self.counts(),(1,1,1,0,0,0))

    def test_new_invalid_page_leaves_no_original_or_projection(self):
        for change in (dict(summary={"orders":2}),dict(report_date=str(self.today))):
            reader=Mock()
            reader.fetch.return_value=packet(self.day,**change)
            with self.subTest(change=change),self.assertRaises(InvalidEvidence):
                self.recover(True,reader)
            self.assertEqual(self.counts(),(0,0,0,0,0,0))

    def test_readback_failure_and_outer_abort_leave_old_evidence_untouched(self):
        key=self.archive()
        with patch.object(reports,"_inventory",side_effect=InvalidEvidence("broken_replay")), \
             self.assertRaises(InvalidEvidence):
            self.recover(True)
        self.assertEqual(self.counts(),(1,1,1,1,0,0))
        with self.assertRaisesRegex(RuntimeError,"abort"),self.db.transaction():
            self.assertEqual(self.recover(True)["status"],"committed")
            self.assertEqual(self.proof()[0],key)
            raise RuntimeError("abort")
        self.assertEqual(self.counts(),(1,1,1,1,0,0))
        self.never.fetch.assert_not_called()
