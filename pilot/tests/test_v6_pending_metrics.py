"""End-to-end pending ad identities against isolated, rollback-only PostgreSQL."""
from datetime import timedelta
import gzip
import json
from pathlib import Path
from unittest.mock import patch
import unittest

import v6_mcp_brand as sb
import v6_mcp_product as sp
import v6_pending_metrics as pending
from v6_metrics import PT,InvalidEvidence
from v6_store import connect
from test_v6_mcp_product import SCOPE,NOW,DAY,DSN,reader,make,row
from test_v6_mcp_brand import sample,payload


def outstanding(mod,begin=1,n=1,total=None):
    empty={**dict.fromkeys(sp.ADDITIVE),"cpc":0,"acos":"0.00","roas":0}
    detail=dict.fromkeys(sp.FIELDS) if mod is sb else empty
    line=sample if mod is sb else row
    doc=dict(code=1,success=True,data=dict(code=1,success=True,recordsFiltered=n if total is None else total,
             data=[empty,*[line(i,**detail) for i in range(begin,begin+n)]]))
    return json.dumps(doc).encode(),doc["data"]


def collect(mod,stamp,day,*pages):
    return mod.collect(SCOPE,day,reader(*pages),lambda:stamp,
                       pause=lambda _:None,allow_pending=True)


class Validate(unittest.TestCase):
    def test_validate_reparses_originals_and_rejects_tampering(self):
        for mod in (sp,sb):
            bits,head=collect(mod,NOW,DAY,outstanding(mod))
            self.assertEqual(pending._validate(SCOPE,DAY,bits,head,mod is sb)[1],1)
            stamp,q,raw,links=bits[0]
            for part in [(stamp,dict(q,page=2),raw,links),
                         (stamp,q,raw,[("wrong",*links[0][1:])]),
                         (stamp,q,raw,[]),(stamp+timedelta(days=4),q,raw,links),
                         (stamp,q,outstanding(mod,begin=2)[0],links)]:
                with self.assertRaises(InvalidEvidence):
                    pending._validate(SCOPE,DAY,[part],head,mod is sb)

    def test_an_amount_cannot_enter_the_identity_only_lane(self):
        for mod,data in [(sp,make([row()])),(sb,payload([sample()]))]:
            for body in (data,make([]) if mod is sp else payload([])):
                bits,head=collect(mod,NOW,DAY,body)
                with self.assertRaises(InvalidEvidence):
                    pending._validate(SCOPE,DAY,bits,head,mod is sb)


@unittest.skipUnless(DSN,"isolated PostgreSQL required")
class Storage(unittest.TestCase):
    def setUp(self):
        self.db=db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,r'^test_[a-z0-9_]+$')
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
        db.execute(Path(sp.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
        db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
            VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
        for module in (sp,pending):
            self.enterContext(patch.object(module,"bound",return_value=SCOPE))
        for mod in (sp,sb):
            self.enterContext(patch.object(mod,"_scope",return_value=SCOPE))
            mod.install(db)
        pending.install(db)
        pending.install(db)
        self.now=db.execute("select clock_timestamp()").fetchone()[0]
        self.day=self.now.astimezone(PT).date()
        self.ctx=dict(stage='preview',store_id=SCOPE[0],sid=SCOPE[1],
                      first=self.day-timedelta(days=6),last=self.day)

    def read(self,mod,day=None):
        d=day or self.day
        seen=mod.selected(self.db,self.ctx,SCOPE[2],d,d)
        extended=pending.with_pending(self.db,self.ctx,SCOPE[2],d,d,seen,brand=mod is sb)
        return seen,extended

    def count(self,table):
        return self.db.execute("SELECT count(*) FROM lx_source."+table).fetchone()[0]

    def test_both_tools_are_atomic_replayable_but_not_financial_facts(self):
        for mod in (sp,sb):
            raw=outstanding(mod)
            bits=collect(mod,self.now,self.day,raw)
            for reused in (False,True):
                status=pending.save(self.db,SCOPE,self.day,*bits,brand=mod is sb)
                self.assertEqual((status['status'],status['reused']),('pending',reused))
            regular,extra=self.read(mod)
            self.assertEqual(regular,{})
            item=extra[self.day]
            self.assertTrue(item['pending'])
            self.assertEqual(item['entities'],[bits[0][0][3][0][:-9]])
            self.assertNotIn('active_rows',item)
            self.assertNotIn('metrics',item)
            self.assertTrue(pending.already_seen(self.db,SCOPE,self.day,brand=mod is sb))
            data=self.db.execute("""SELECT r.content,r.attrs FROM lx_source.receipt r
                       JOIN lx_source.pending_metric_page p USING(store_id,receipt_id)
                       WHERE p.tool_id=%s""",(sb.CAMPAIGN if mod is sb else sp.AD_PRODUCT,)).fetchone()
            self.assertEqual(gzip.decompress(data[0]),raw[0])
            self.assertEqual(data[1]['query'],bits[0][0][1])
        self.assertEqual(self.count("receipt"),2)
        self.assertEqual(self.count("pending_metric_page"),2)
        for t in ('product_day_batch','brand_day_batch','product_day_item','brand_day_item','ad_capture'):
            self.assertEqual(self.count(t),0)

    def test_pending_does_not_consume_hour_and_a_real_report_wins(self):
        # Isolate the 23:57 blackout from this test of the hourly cursors.
        with patch("v6_recent_terms.next_date",side_effect=lambda now,latest,age:None if latest else self.day):
            for mod,sample_data in ((sp,make([row()])),(sb,payload([sample()]))):
                api=reader(outstanding(mod),outstanding(mod),sample_data)
                self.assertEqual(mod.tick(self.db,api,age=0)['status'],'pending')
                self.assertTrue(mod.tick(self.db,api,age=0)['reused'])
                self.assertEqual(self.read(mod)[0],{})
                self.assertEqual(mod.tick(self.db,api,age=0)['status'],'committed')
                self.assertEqual(mod.tick(self.db,api,age=0)['status'],'idle')
                self.assertEqual(api.fetch.call_count,3)
                stored,visible=self.read(mod)
                self.assertEqual(stored,visible)
                self.assertEqual(stored[self.day]['active_rows'],1)
                self.assertNotIn('pending',visible[self.day])
        self.assertEqual(self.count("receipt"),2)
        self.assertEqual(self.count("pending_metric_page"),2)
        self.assertEqual(self.count("product_day_item"),1)
        self.assertEqual(self.count("brand_day_item"),1)

    def test_lost_page_or_changed_evidence_never_serves_a_partial_roster(self):
        pages=(outstanding(sb,1,200,201),outstanding(sb,201,1,201))
        bits=collect(sb,self.now,self.day,*pages)
        pending.save(self.db,SCOPE,self.day,*bits,brand=True)
        self.assertEqual(self.read(sb)[1][self.day]['row_count'],201)
        for stmt in ["DELETE FROM lx_source.pending_metric_page WHERE page_no=2",
                     "UPDATE lx_source.pending_metric_page SET entities=jsonb_set(entities,'{0,1}','\"changed\"') WHERE page_no=1",
                     "UPDATE lx_source.receipt SET attrs=jsonb_set(attrs,'{total}','999')",
                     "UPDATE lx_source.receipt SET content='x'::bytea,byte_sha256=encode(sha256('x'::bytea),'hex')",
                     "UPDATE lx_source.pending_metric_page SET manifest_sha256=repeat('a',64)"]:
            with self.subTest(stmt=stmt),self.db.transaction(force_rollback=True):
                self.db.execute(stmt)
                with self.assertRaises(InvalidEvidence):
                    self.read(sb)

    def test_failed_readback_keeps_neither_links_nor_originals(self):
        bits=collect(sp,self.now,self.day,outstanding(sp))
        with patch.object(pending,"_inventory",side_effect=[{},{}]):
            with self.assertRaisesRegex(InvalidEvidence,"pending_readback_mismatch"):
                pending.save(self.db,SCOPE,self.day,*bits)
        self.assertEqual(self.count("receipt"),0)
        self.assertEqual(self.count("pending_metric_page"),0)
        self.assertEqual(self.read(sp),({},{}))

    def test_cross_scope_and_missing_historical_days(self):
        day=self.day-timedelta(days=1)
        bits=collect(sp,self.now,day,outstanding(sp))
        pending.save(self.db,SCOPE,day,*bits)
        self.assertEqual(self.read(sp),({},{}))
        with self.assertRaises(InvalidEvidence):
            pending.with_pending(self.db,self.ctx,'999',day,day,{})
        for changes in [dict(stage="verified"),dict(sid=2),dict(store_id="OTHER")]:
            with self.assertRaises(InvalidEvidence):
                pending.with_pending(self.db,dict(self.ctx,**changes),SCOPE[2],day,day,{})
        self.assertEqual(set(pending.with_pending(self.db,self.ctx,SCOPE[2],day,self.day,{})),{day})
