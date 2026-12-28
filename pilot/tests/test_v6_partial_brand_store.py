"""A partial brand replay always retains exposure-only cells as nulls."""
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import unittest

import v6_mcp_brand as brand
import v6_mcp_product as product
import v6_brand_routes as route
import v6_partial_brand as partial
import v6_pending_metrics as pending
from v6_metrics import PT,InvalidEvidence
from v6_store import connect,canonical,digest
from test_v6_mcp_product import SCOPE,NOW,DAY,DSN,reader
from test_v6_mcp_brand import payload,sample
from test_v6_partial_brand_capture import opening,campaign,envelope,SUMMARY
from test_v6_pending_metrics import outstanding


def take(day,now,*pages):
    return brand.collect(SCOPE,day,reader(*pages),lambda:now,pause=lambda _:None,
                         allow_pending=True,allow_partial=True)


class Archive(unittest.TestCase):
    def test_decode_reuse_does_not_bypass_proofs_or_share_results(self):
        pages,_=take(DAY,NOW,opening())
        body,attrs=partial._pack(SCOPE,DAY,pages)
        sha=digest(body)
        key=digest(canonical([SCOPE[0],partial._ORIGIN,partial._TOOL,sha,attrs]))
        def replay(data=body,meta=attrs,stamp=NOW,scope=SCOPE):
            return partial._restore(scope,DAY,key,stamp,NOW,data,sha,meta)
        partial._cached.cache_clear()
        self.addCleanup(partial._cached.cache_clear)
        with patch.object(partial,"_decode",wraps=partial._decode) as parse:
            report,head=replay()
            report['rows'][0][5].clear()
            report['rows'].clear()
            head['impressions']=999
            next_report,next_head=replay()
            self.assertEqual(parse.call_count,1)
            self.assertEqual(next_report['rows'],pages[0][3])
            self.assertEqual(next_head['impressions'],8)
            for opts in [dict(data=b"stale"),dict(meta=dict(attrs,sid=44)),
                         dict(scope=("other",*SCOPE[1:])),dict(stamp=NOW+timedelta(seconds=1))]:
                with self.assertRaises(InvalidEvidence):
                    replay(**opts)

    def test_multiblock_roundtrip_and_corrupt_metadata(self):
        first=envelope([campaign(1,SUMMARY)]+[campaign(i) for i in range(2,201)],total=201)
        last=envelope([campaign(201)],total=201)
        pages,head=take(DAY,NOW,first,last)
        body,attrs=partial._pack(SCOPE,DAY,pages)
        def replay(body,attrs):
            sha=digest(body)
            key=digest(canonical([SCOPE[0],partial._ORIGIN,partial._TOOL,sha,attrs]))
            return partial._restore(SCOPE,DAY,key,NOW,NOW,body,sha,attrs)
        result,totals=replay(body,attrs)
        self.assertEqual(result["row_count"],201)
        self.assertEqual(head,totals)
        self.assertEqual(result["rows"],pages[0][-1]+pages[1][-1])
        for content,metadata in [(body+b'ignored',attrs),(body[:-1],attrs),
                                 (body,dict(attrs,trace=attrs['trace'][:1])),
                                 (body,dict(attrs,trace=attrs['trace'][::-1])),
                                 (body,dict(attrs,profile="11")),
                                 (body,dict(attrs,fingerprint="0"*64))]:
            with self.assertRaises(InvalidEvidence):
                replay(content,metadata)

    def test_candidate_must_be_mixed_and_same_day(self):
        for value in (outstanding(brand),payload([]),payload([sample()])):
            pages,_=take(DAY,NOW,value)
            with self.assertRaises(InvalidEvidence):
                partial._inspect(SCOPE,DAY,[p[:3] for p in pages])
        p,_=take(DAY,NOW,opening())
        with self.assertRaises(InvalidEvidence):
            partial._inspect(SCOPE,DAY-timedelta(days=1),[p[0][:3]])


@unittest.skipUnless(DSN,"isolated PostgreSQL required")
class Storage(unittest.TestCase):
    def setUp(self):
        self.db=db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,r'^test_[a-z0-9_]+$')
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
        db.execute(Path(product.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
        db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
            VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
        for module in (product,pending,partial):
            self.enterContext(patch.object(module,"bound",return_value=SCOPE))
        self.enterContext(patch.object(brand,"_scope",return_value=SCOPE))
        brand.install(db)
        pending.install(db)
        self.now=db.execute("SELECT clock_timestamp()").fetchone()[0]
        self.day=self.now.astimezone(PT).date()
        self.ctx=dict(stage='preview',store_id=SCOPE[0],sid=SCOPE[1],first=self.day,last=self.day)

    def read(self):
        return route._selected(self.db,self.ctx,SCOPE[2],self.day,self.day)[self.day]

    def test_complete_wins_over_partial_and_partial_over_pending_same_hour(self):
        src=reader(outstanding(brand),opening(),opening(),payload([sample()]))
        with patch("v6_recent_terms.next_date",side_effect=lambda now,latest,age:None if latest else self.day):
            def one():
                return brand.tick(self.db,src,age=0)
            self.assertEqual(one()['status'],'pending')
            self.assertTrue(self.read()['pending'])
            mixed=one()
            self.assertEqual((mixed['status'],mixed['partial'],mixed['reused']),('pending',True,False))
            before=self.read()
            self.assertTrue(before['partial'])
            self.assertEqual(before['row_count'],154)
            self.assertEqual(sum(brand.is_sparse(row) for row in before['rows']),151)
            self.assertTrue(one()['reused'])
            self.assertEqual(self.read(),before)
            self.assertEqual(self.db.execute("SELECT count(*) FROM lx_source.receipt").fetchone(),(2,))
            self.assertEqual(self.db.execute("SELECT count(*) FROM lx_source.brand_day_batch").fetchone(),(0,))
            self.assertEqual(one()['status'],'committed')
            self.assertEqual(one()['status'],'idle')
            full=self.read()
            self.assertNotIn('partial',full)
            self.assertNotIn('pending',full)
            self.assertEqual(full["row_count"],1)
            self.assertNotEqual(before['capture_id'],full['capture_id'])
            self.assertEqual(src.fetch.call_count,4)

    def test_only_changed_data_is_retained_and_latest_corruption_fails_closed(self):
        def capture(replies):
            stamp=self.db.execute("SELECT clock_timestamp()").fetchone()[0]
            return partial.save(self.db,SCOPE,self.day,*take(self.day,stamp,replies))
        original=opening()
        self.assertFalse(capture(original)['reused'])
        before=self.read()
        self.assertTrue(capture(original)['reused'])
        head=dict(SUMMARY,impressions=11)
        self.assertFalse(capture(envelope([campaign(1,head),campaign(2)],head))['reused'])
        after=self.read()
        self.assertNotEqual(before['capture_id'],after['capture_id'])
        self.assertEqual(after['rows'][0][-9],11)
        self.assertEqual(self.db.execute('select count(*) from lx_source.receipt').fetchone(),(2,))
        self.db.execute("UPDATE lx_source.receipt SET attrs=attrs||jsonb_build_object('fingerprint','bad') WHERE receipt_id=%s",
                        (after['capture_id'],))
        with self.assertRaises(InvalidEvidence):
            self.read()

    def test_readback_failure_rolls_back_and_other_store_is_not_permitted(self):
        pages=take(self.day,self.now,opening())
        with patch.object(partial,'_latest',return_value=[]),self.assertRaises(InvalidEvidence):
            partial.save(self.db,SCOPE,self.day,*pages)
        with self.assertRaises(InvalidEvidence):
            partial.save(self.db,("OTHER",*SCOPE[1:]),self.day,*pages)
        self.assertEqual(self.db.execute("select count(*) from lx_source.receipt").fetchone(),(0,))
