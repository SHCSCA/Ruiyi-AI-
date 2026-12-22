"""Intraday SP and brand partials share validation, never source identities."""
from datetime import timedelta
from decimal import Decimal as D
import unittest
from unittest.mock import patch

import v6_mcp_product as sp
import v6_mcp_brand as sb
import v6_mcp_product_routes as promo
import v6_brand_routes as brand
import v6_partial_brand as archive
import v6_partial_product as partial
from v6_metrics import InvalidEvidence
from v6_store import canonical,digest
from test_v6_unreported_conversions import ad,head,packet,collect,mixed
from test_v6_mcp_product import SCOPE,DAY,NOW,DSN,reader,make,row
from test_v6_mcp_brand import sample,payload
from test_v6_pending_metrics import outstanding
import test_v6_partial_brand_store as base


class Transfer(unittest.TestCase):
    def test_multi_page_sp_mix_is_distinct_from_brand(self):
        group=[ad(sp,i+1,reported=i<173) for i in range(1001)]
        data=[packet(group[:1000],head(sp,173),1001),packet(group[1000:],head(sp,173),1001)]
        pages,totals=collect(sp,*data)
        raw,meta=archive._pack(SCOPE,DAY,pages,archive.PRODUCT)
        def restore(body,attrs,kind):
            sha=digest(body)
            key=digest(canonical([SCOPE[0],archive._ORIGIN,kind.tool,sha,attrs]))
            return archive._restore(SCOPE,DAY,key,NOW,NOW,body,sha,attrs,layout=kind)
        result,summary=restore(raw,meta,archive.PRODUCT)
        self.assertEqual(summary,totals)
        self.assertEqual(result["rows"],pages[0][3]+pages[1][3])
        self.assertEqual(sum(sp.is_conversion_pending(r) for r in result["rows"]),828)
        with self.assertRaises(InvalidEvidence):
            restore(raw,meta,archive.BRAND)
        for change in [dict(trace=meta['trace'][1:]),dict(trace=list(reversed(meta['trace']))),
                       dict(fingerprint="0"*64),dict(profile="8")]:
            with self.assertRaises(InvalidEvidence):
                restore(raw,dict(meta,**change),archive.PRODUCT)

    def test_replay_forbids_previous_days_mixed_currency_or_scope(self):
        for mod,fmt in ((sp,archive.PRODUCT),(sb,archive.BRAND)):
            pages,totals=collect(mod,mixed(mod))
            parts=[p[:3] for p in pages]
            rebuilt,summary,items=archive._inspect(SCOPE,DAY,parts,fmt)
            self.assertEqual((rebuilt,summary),(pages,totals))
            self.assertEqual(items[0][-9:],(0,0,D(0),None,None,None,None,None,None))
            for scope,day in ((SCOPE,DAY-timedelta(days=1)),(("OTHER",*SCOPE[1:]),DAY)):
                with self.assertRaises(InvalidEvidence):
                    archive._inspect(scope,day,parts,fmt)
            other=packet([dict(ad(mod,1),currency_code='CAD'),ad(mod,2,reported=True)],head(mod))
            with self.assertRaises(InvalidEvidence):
                archive._inspect(SCOPE,DAY,[(NOW,parts[0][1],other[0])],fmt)


@unittest.skipUnless(DSN,"isolated PostgreSQL required")
class PartialSources(unittest.TestCase):
    def setUp(self):
        fixture=base.Storage()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.db,self.day,self.ctx=fixture.db,fixture.day,fixture.ctx
        sp.install(self.db)
        self.enterContext(patch.object(sp,'_scope',return_value=SCOPE))
        # Isolate the 23:57 scheduling blackout from the test.
        self.enterContext(patch('v6_recent_terms.next_date',
            side_effect=lambda now,latest,age:None if self.day in latest else self.day))

    def test_earliest_complete_replaces_partial_without_losing_nulls_or_double_counting(self):
        for mod,api,full in [(sp,promo,make([row()])),(sb,brand,payload([sample()]))]:
            source=reader(outstanding(mod),mixed(mod),mixed(mod),full)
            def tick():
                return mod.tick(self.db,source,age=0)
            def query():
                return api._selected(self.db,self.ctx,SCOPE[2],self.day,self.day)[self.day]
            self.assertEqual(tick()["status"],"pending")
            self.assertTrue(query()["pending"])
            report=tick()
            self.assertTrue(report["partial"])
            self.assertFalse(report["reused"])
            middle=query()
            self.assertTrue(middle["partial"])
            self.assertEqual(middle["row_count"],2)
            self.assertEqual(sum(sp.is_conversion_pending(r) for r in middle['rows']),1)
            self.assertTrue(tick()["reused"])
            self.assertEqual(query(),middle)
            self.assertEqual(mod.selected(self.db,self.ctx,SCOPE[2],self.day,self.day),{})
            self.assertEqual(tick()["status"],"committed")
            self.assertEqual(tick()["status"],"idle")
            actual=query()
            self.assertTrue('pending' not in actual and 'partial' not in actual)
            self.assertNotEqual(middle["capture_id"],actual["capture_id"])
            self.assertEqual(actual['row_count'],1)
            self.assertEqual(source.fetch.call_count,4)
        self.assertEqual(self.db.execute('SELECT count(*) FROM lx_source.receipt').fetchone(),(4,))
        for table in ['product_day_item','brand_day_item']:
            self.assertEqual(self.db.execute('SELECT count(*) FROM lx_source.'+table).fetchone(),(1,))

    def test_incomplete_sp_readback_rolls_every_page_back(self):
        now=self.db.execute('SELECT clock_timestamp()').fetchone()[0]
        pages,head=collect(sp,mixed(sp),day=self.day,now=lambda:now)
        with patch.object(archive,'_latest',return_value=[]),self.assertRaises(InvalidEvidence):
            partial.save(self.db,SCOPE,self.day,pages,head)
        self.assertEqual(self.db.execute("select count(*) from lx_source.receipt").fetchone(),(0,))
