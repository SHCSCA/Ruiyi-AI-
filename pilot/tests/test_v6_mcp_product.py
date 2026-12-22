"""Single-store SP sources. Test evidence is synthetic and rollback-only."""
from datetime import date,datetime,timedelta,timezone
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch,Mock

import v6_mcp_product as mp
from v6_lingxing_read import AD_PRODUCT,verify_filter
from v6_store import connect
from v6_metrics import InvalidEvidence,PT


SCOPE=('GOTONOVO-US',1,'98765')
NOW=datetime(2026,12,14,1,23,tzinfo=timezone.utc)
DAY=NOW.astimezone(PT).date()
DSN=os.getenv('RUIYI_V6_INTEGRATION_DSN')


def row(i=1,**extra):
    data=dict(profile_id=SCOPE[2],store_country='US',store_name='gotonovo-US',sponsored_type='sp',
              asin='B0QA000014',campaign_id='819',ad_group_id='10',ad_id=str(i),key=str(i),
              sku='sku01',state='enabled',campaign_name='a',ad_group_name='b',
              impressions='10',clicks=2,spends='1.23',orders='0',ad_units=0,sales=0,acos='99999999',
              roas='0.00',cpc='0.62',extra_field='preserved')
    return {**data,**extra}


def make(lines,total=None,**extra):
    total=len(lines) if total is None else total
    summary=dict(impressions=10*total,clicks=2*total,spends=str(mp._values(row())['spends']*total),
                 sales=0,orders=0,ad_units=0,**extra)
    doc=dict(success=True,code=1,data=dict(success=True,code=1,recordsFiltered=total,data=[summary,*lines]))
    return json.dumps(doc).encode(),doc['data']


def reader(*values):
    api=Mock()
    api.fetch.side_effect=list(values)
    return api


class Pages(unittest.TestCase):
    def fetch(self,*samples,day=DAY,clock=lambda:NOW):
        return mp.collect(SCOPE,day,reader(*samples),clock,pause=lambda _:None)

    def test_profile_integer_and_day_filter(self):
        args=mp.parameters(SCOPE[2],DAY,1)
        self.assertEqual(args['profile_id'],98765)
        self.assertNotIn('profile_ids',args)
        for v in [dict(profile_id=999),dict(sponsored_type=['sd']),dict(length=50),dict(with_ring=True),
                  dict(search_text='A'),dict(report_date='2026-12-08 - 2026-12-13')]:
            with self.assertRaises(InvalidEvidence):
                verify_filter(AD_PRODUCT,{**args,**v},SCOPE[2])

    def test_all_pages_have_one_repeated_header(self):
        with patch.object(mp,'LENGTH',1000):
            first=make([row(i) for i in range(1,1001)],1001)
            result,head=self.fetch(first,make([row(1001,asin=None)],1001))
            self.assertEqual([len(x[3]) for x in result],[1000,1])
            self.assertEqual(head['clicks'],2002)
            self.assertIsNone(result[1][-1][0][4])
            self.assertIn(b'extra_field',result[0][2])
            for bad in [make([row(2)],1001),make([row(1001)],1002),make([row(1001)],1001,cpc=80)]:
                with self.assertRaises(InvalidEvidence):self.fetch(first,bad)

    def test_invalid_rows_and_disagreement_rejected(self):
        for args in [dict(sponsored_type="sd"),dict(store_name='other'),dict(profile_id="765"),
                dict(asin='bad'),dict(store_country="CA"),dict(ad_group_id=None),dict(spends=None),
                dict(report_date='2026-01-01'),dict(currency_code='EUR'),dict(impressions=9),
                dict(clicks='2.3'),dict(key="2"),dict(orders=None)]:
            with self.subTest(case=args),self.assertRaises(InvalidEvidence):
                self.fetch(make([row(**args)]))
        self.assertEqual(self.fetch(make([]))[0][0][-1],[])

    def test_clock_guard_before_network_and_after_last_response(self):
        api=reader(make([row()]))
        with self.assertRaises(InvalidEvidence):
            mp.collect(SCOPE,DAY-timedelta(days=3),api,lambda:NOW)
        api.fetch.assert_not_called()
        times=iter([NOW,NOW,NOW+timedelta(days=1)])
        with self.assertRaises(InvalidEvidence):
            mp.collect(SCOPE,DAY,api,lambda:next(times))


@unittest.skipUnless(DSN,'isolated PG only')
class Source(unittest.TestCase):
    def setUp(self):
        self.db=db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,r'^test_[a-z0-9_]+$')
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
        db.execute(Path(mp.__file__).with_name('v6_lingxing_pg.sql').read_text('utf8'))
        db.execute("""INSERT INTO lx_source.binding (store_id,sid,profile_id,marketplace,timezone,registration_basis)
                 VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
        self.enterContext(patch.object(mp,'bound',return_value=SCOPE))
        mp.install(db)
        self.now=db.execute('SELECT clock_timestamp()').fetchone()[0]-timedelta(seconds=12)
        self.day=self.now.astimezone(PT).date()
        self.ctx=dict(stage='preview',store_id=SCOPE[0],sid=SCOPE[1],first=self.day,last=self.day)

    def save(self,items,shift=0):
        at=self.now+timedelta(seconds=shift)
        bits=mp.collect(SCOPE,self.day,reader(make(items)),lambda:at)
        return mp._write(self.db,SCOPE,self.day,*bits)

    def read(self):
        return mp.selected(self.db,self.ctx,SCOPE[2],self.day,self.day)

    def test_replay_and_reject_partial_or_changed_projection(self):
        self.assertEqual(self.read(),{})
        self.assertEqual(self.save([row(),row(2,asin=None)])['unassigned'],1)
        self.assertEqual(self.read()[self.day]['active_rows'],2)
        self.save([row(3)],shift=1)
        self.assertEqual(self.read()[self.day]['row_count'],1)
        for sql in ["UPDATE lx_source.product_day_item SET spends=3 WHERE ad_id='3'",
                    "UPDATE lx_source.product_day_item SET child_asin='AAAAAAAAAA'",
                    "UPDATE lx_source.product_day_batch SET row_count=3",
                    "UPDATE lx_source.product_day_page SET request='{}'::jsonb",
                    "UPDATE lx_source.product_day_page SET body_sha256=repeat('0',64)",
                    "DELETE FROM lx_source.product_day_item WHERE ad_id='3'"]:
            with self.subTest(sql=sql),self.db.transaction(force_rollback=True):
                self.db.execute(sql)
                with self.assertRaises(InvalidEvidence):self.read()

    def test_empty_receipt(self):
        self.save([])
        self.assertEqual(self.read()[self.day]['row_count'],0)
        self.assertEqual(self.read()[self.day]['active_rows'],0)

    def test_failed_readback_rolls_back_pages_and_items(self):
        with self.assertRaises(RuntimeError),self.db.transaction():
            self.save([row()])
            raise RuntimeError('fail before commit')
        self.assertEqual(self.read(),{})
        for rel in ('batch','page','item'):
            self.assertEqual(self.db.execute('SELECT count(*) FROM lx_source.product_day_'+rel).fetchone(),(0,))
