"""Synthetic, rollback-only checks for single-store brand observations."""
from datetime import timedelta
from pathlib import Path
import json
import unittest
from unittest.mock import patch

import v6_mcp_brand as brand
import v6_mcp_product as product
from v6_lingxing_read import CAMPAIGN,verify_filter
from v6_metrics import PT,InvalidEvidence
from v6_store import connect
from test_v6_mcp_product import reader,SCOPE,NOW,DAY,DSN


def sample(index=1,**extra):
    row=dict(profile_id=SCOPE[2],store_name='gotonovo-US',store_country='US',campaign_id=str(index),
        key=str(index),sponsored_type='hsa',ads_type='sb2',creative_type='COLLECTION',name='test',
        state='enabled',ad_group_creative_type=['VIDEO'],ad_group_creative_type_count=1,
        creative_asins=['B0QA000014','B000000002'],applied_templates=[{'type':2}],
        impressions=10,clicks=1,spends='2.50',sales='20',orders=1,ad_units=2,roas='8',
        acos='12.5',cpc='2.5')
    return {**row,**extra}


def payload(rows,count=None,**updates):
    n=len(rows) if count is None else count
    summary=dict(impressions=n*10,clicks=n,spends=str(n*2.5),sales=n*20,orders=n,ad_units=2*n)
    data=dict(code=1,success=True,recordsFiltered=n,data=[{**summary,**updates},*rows])
    return json.dumps(dict(code=1,success=True,data=data)).encode(),data


def report(*replies,day=DAY,at=NOW):
    return brand.collect(SCOPE,day,reader(*replies),lambda:at,pause=lambda _:None)


class Brand(unittest.TestCase):
    def test_broad_filter_sent_once_not_once_per_brand_bucket(self):
        query=brand.parameters(SCOPE[2],DAY,1)
        self.assertEqual(query['ads_type'],[['sb']])
        for changes in ({'ads_type':[['sbv']]},{'ads_type':[['sb'],['sbv']]},{'profile_ids':['9']},
                        {'ads_strategy':['TimingTactics']},{'report_date':'2026-12-11 - 2026-12-13'}):
            with self.assertRaises(InvalidEvidence):
                verify_filter(CAMPAIGN,{**query,**changes},SCOPE[2])
        with self.assertRaises(InvalidEvidence):
            report(payload([sample()]),day=DAY-timedelta(days=3))

    def test_creative_group_types_override_uninformative_campaign_label(self):
        for types,want in [(['VIDEO'],'SBV'),(['MANUAL_COLLECTION'],'SB'),(['PRODUCT_COLLECTION'],'SB'),
                           (['PRODUCT_COLLECTION','MANUAL_COLLECTION'],'SB'),
                           (['VIDEO','MANUAL_COLLECTION'],'MIXED'),(['BRAND_VIDEO'],'UNKNOWN'),
                           (['UNKNOWN','VIDEO'],'UNKNOWN'),([], 'UNKNOWN')]:
            row=sample(ad_group_creative_type=types,ad_group_creative_type_count=len(types))
            item=brand._project(SCOPE,DAY,row)
            self.assertEqual(item[3],want)
            self.assertEqual(item[5],sorted(row['creative_asins']))
        self.assertEqual(brand._project(SCOPE,DAY,sample(ad_group_creative_type_count=2))[3],"UNKNOWN")

    def test_reject_scope_drift_duplicate_or_missing_core_fields(self):
        for changes in (dict(profile_id='11'),dict(store_country='CA'),dict(sponsored_type='sp'),
                        dict(store_name='Other'),dict(creative_asins=['?']),dict(ads_type='sp'),
                        dict(key='2'),dict(clicks=None),dict(spends='-'),dict(ad_units=1),dict(orders=2)):
            with self.subTest(changes=changes),self.assertRaises(InvalidEvidence):
                report(payload([sample(**changes)]))
        with self.assertRaisesRegex(InvalidEvidence,'duplicate_brand_campaign'):
            report(payload([sample(),sample()]))
        with self.assertRaises(InvalidEvidence):
            report(payload([sample()],count=2))

    def test_multiple_pages_have_one_consistent_header(self):
        first=payload([sample(i+1) for i in range(200)],count=201)
        pages,total=report(first,payload([sample(201)],count=201))
        self.assertEqual((len(pages),total['impressions']),(2,2010))
        with self.assertRaisesRegex(InvalidEvidence,'brand_header_changed'):
            report(first,payload([sample(201)],count=201,orders=198))

    def test_no_quantity_inference_and_no_asin_guessing(self):
        s=sample(creative_asins=[],ad_units=None,applied_templates=None)
        items,_=report(payload([s],ad_units=None))
        self.assertEqual(items[0][-1][0][5:7],([],None))
        self.assertIsNone(items[0][-1][0][-4])
        self.assertEqual(report(payload([]))[0][0][-1],[])


@unittest.skipUnless(DSN,'requires isolated PostgreSQL')
class SealedBrand(unittest.TestCase):
    def setUp(self):
        self.db=db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,r'^test_[a-z0-9_]+$')
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
        db.execute(Path(brand.__file__).with_name('v6_lingxing_pg.sql').read_text('utf8'))
        db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                      VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
        self.enterContext(patch.object(product,'bound',return_value=SCOPE))
        self.at=db.execute("SELECT clock_timestamp()-interval '10 seconds'").fetchone()[0]
        self.day=self.at.astimezone(PT).date()
        self.ctx=dict(stage='preview',store_id=SCOPE[0],sid=SCOPE[1],first=self.day,last=self.day)
        brand.install(db)
        product.install(db)

    def read(self):
        return brand.selected(self.db,self.ctx,SCOPE[2],self.day,self.day)

    def test_brand_and_sp_remain_separate_and_corruption_refuses_replay(self):
        rows=[sample(),sample(2,creative_asins=[],ad_group_creative_type=None,ad_group_creative_type_count=0,ad_units=None)]
        pages,head=report(payload(rows,ad_units=2),day=self.day,at=self.at)
        result=product._write(self.db,SCOPE,self.day,pages,head,brand=True)
        self.assertEqual(result['unassigned'],1)
        self.assertEqual(self.read()[self.day]['row_count'],2)
        self.assertEqual(product.selected(self.db,self.ctx,SCOPE[2],self.day,self.day),{})
        for stmt in ("UPDATE lx_source.brand_day_item SET kind='UNKNOWN' WHERE campaign_id='1'",
                     "UPDATE lx_source.brand_day_item SET creative_asins=ARRAY['B123456789']",
                     "UPDATE lx_source.brand_day_page SET request='{}'::jsonb",
                     "DELETE FROM lx_source.brand_day_item WHERE campaign_id='2'"):
            with self.subTest(stmt=stmt),self.db.transaction(force_rollback=True):
                self.db.execute(stmt)
                with self.assertRaises(InvalidEvidence):self.read()
