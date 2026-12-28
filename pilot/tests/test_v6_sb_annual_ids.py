"""Synthetic JSONB only. Verify the two different SB grains against PostgreSQL."""
from datetime import date
from types import SimpleNamespace
from unittest import skipUnless,TestCase

from test_v6_store import DSN
from v6_store import connect,canonical
import v6_ad_archive as archive
import v6_annual_settings as settings


@skipUnless(DSN,"Isolated PostgreSQL required")
class SBKeys(TestCase):
    def setUp(self):
        self.db=db=self.enterContext(connect(DSN))
        self.assertRegex(db.info.dbname,"^test_[a-z0-9_]+$")
        self.enterContext(db.transaction(force_rollback=True))
        self.assertIsNone(db.execute("select to_regnamespace('v6')").fetchone()[0])
        db.execute("create schema v6")
        db.execute("""create table v6.ods_record(batch_id text,page_no int,row_no int,raw_payload jsonb);
           create table v6.ods_response(batch_id text,page_no int,request jsonb,row_count int,total int,observed_at timestamptz)""")
        self.day=date(2026,12,12)
        self.query=SimpleNamespace(ad_type="SB",profile_id="545")
        self.bid="9"*64

    def load(self,items):
        self.db.execute("delete from v6.ods_record")
        self.db.execute("delete from v6.ods_response")
        self.db.execute("""insert into v6.ods_response values(%s,1,'{}'::jsonb,%s,%s,now())""",
                        (self.bid,len(items),len(items)))
        for i,item in enumerate(items,1):
            self.db.execute("insert into v6.ods_record values(%s,1,%s,%s::jsonb)",(self.bid,i,canonical(item)))

    def test_purchase_allows_explicit_nulls_but_not_missing_identifiers_or_duplicates(self):
        row=dict(profile_id=545,campaign_id=None,ad_group_id=None,asin="B001234567",
                 report_date=str(self.day),attribution_type="Promoted")
        def check(*items):
            self.load(items)
            ref=SimpleNamespace(batch_id=self.bid,variant="",day=self.day)
            return archive._verify(self.db,self.query,16,[ref])[self.bid]
        self.assertEqual(check(row,dict(row,attribution_type="Brand Halo",campaign_id=3,ad_group_id=4)),(2,True))
        self.assertEqual(check(row,dict(row,sales14d=500)),(2,False))
        for key in ("profile_id","campaign_id","ad_group_id","asin","attribution_type","report_date"):
            self.assertEqual(check({k:v for k,v in row.items() if k!=key}),(1,False))
        for bad in (dict(profile_id=52),dict(campaign_id=0),dict(ad_group_id="5"),dict(asin=""),
                    dict(report_date="2026-12-11"),dict(attribution_type=None)):
            self.assertEqual(check(dict(row,**bad)),(1,False))

    def test_creative_uses_real_id_does_not_demote_ad_creative_zero_or_accept_missing(self):
        row=dict(profile_id=545,campaign_id=123,ad_group_id=45,creative_id=818,ad_creative_id=0)
        def check(*items):
            self.load(items)
            q=canonical([dict(batch_id=self.bid,ep=57,variant="")])
            return self.db.execute(settings._PAGES,(q,[self.bid],"545")).fetchone()[7]
        self.assertTrue(check(row,dict(row,creative_id=819),dict(row,creative_id=820,ad_creative_id=1)))
        self.assertFalse(check(row,dict(row,ad_creative_id=921)))
        for key in row:
            self.assertFalse(check({k:v for k,v in row.items() if k!=key}))
        for bad in (dict(creative_id=0),dict(ad_creative_id=-1),dict(ad_creative_id="0"),dict(creative_id=1.1),
                    dict(campaign_id=None),dict(profile_id=779)):
            self.assertFalse(check(dict(row,**bad)))
