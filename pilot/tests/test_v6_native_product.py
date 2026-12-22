"""Scoped #6 receipts with unsuffixed measures, no live API or business database."""
from dataclasses import replace
from decimal import Decimal as D
import os
from unittest import TestCase
from unittest.mock import MagicMock, patch

from test_v6_coverage_promotion import CHILD, CTX, OLD, OTHER, PARENT, SIBLING, SCOPE
from test_v6_focus_schema import _target
import v6_ad_routes as ads
import v6_focus as focus
import v6_mcp_product_routes as reports
import v6_native_product as native
from v6_metrics import InvalidEvidence, bounds
from v6_store import canonical, connect, digest, scope_of


SHOP,SID,PROFILE=SCOPE
STAMP=bounds(OLD)[1]
KEY=(OLD,CHILD)
MEMBERS={KEY:PARENT}
BID=digest("SP #6 response")
REF=ads.Batch(OLD,ads.PRODUCT,"","captured",BID,digest("native-scope"),STAMP,
              "ad-1","response",None,1,STAMP)
DEFAULT=(57,4,D("1.192310000000000001"),2,D("85.69"),3)
RAW=tuple(map(str,DEFAULT))


def record(*,typed=DEFAULT,raw=RAW,child=CHILD,sku="A",valid=True,cname=None,gname=None):
    return (OLD,BID,REF.scope_id,child,"81","82","83",sku,STAMP,
            *typed,*raw,cname,gname,valid)


class NativeProduct(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.bound=self.enterContext(patch.object(native,"bound",return_value=SCOPE))
        self.ref=REF
        self.pick=self.enterContext(patch.object(ads,"select_batches",
             side_effect=lambda *args:{(OLD,ads.PRODUCT,""):self.ref}))
        self.db.execute.return_value=[record()]

    def read(self):
        return native.build(self.db,CTX,SCOPE,[OLD],MEMBERS)

    def test_default_metrics_missing_projections_and_source_key(self):
        self.db.execute.return_value=[record(typed=(None,)*6)]
        selected,rows,costs=self.read()
        item=selected[OLD]
        self.assertEqual((item["capture_id"],item["openapi"],item["first_seen"],item["last_seen"]),
                         (BID,True,STAMP,STAMP))
        self.assertNotIn(item["manifest_sha256"],(REF.scope_id,BID))
        self.assertEqual(len(reports._receipt_keys(selected)[0]),5)
        self.assertEqual(rows[0][:5],(OLD,"81","82",None,None))
        self.assertEqual(tuple(rows[0][5][k] for k in native._FIELDS),DEFAULT)
        self.assertEqual([rows[0][5][k] for k in ("cpc","acos","roas")],[None]*3)
        self.assertEqual(dict(costs),{KEY:[("openapi","83","81","82",DEFAULT[2])]})
        self.ref=replace(self.ref,contract_version="ad-2")
        self.assertNotEqual(self.read()[0][OLD]["manifest_sha256"],item["manifest_sha256"])
        self.pick.assert_called_with(self.db,CTX,OLD,OLD,PROFILE,[ads.PRODUCT])

    def test_multiple_ad_skus_remain_separate_and_names_are_projected_safely(self):
        self.ref=replace(REF,rows=2)
        self.db.execute.return_value=[record(cname="campaign",gname="group"),
                                      record(sku="B",cname=PROFILE,gname="password=private")]
        _,rows,costs=self.read()
        self.assertEqual((len(rows),len(costs[KEY])),(2,2))
        self.assertEqual(rows[0][3:5],("campaign","group"))
        self.assertEqual(rows[1][3:5],(None,None))

    def test_incomplete_unknown_mismatched_and_ambiguous_metrics_never_substitute(self):
        for i,field in enumerate(native._FIELDS):
            for bad in (None,"","--","1_0","nan","17.5",True):
                raw=list(RAW)
                raw[i]=bad
                self.db.execute.return_value=[record(raw=raw)]
                with self.subTest(field=field,value=bad),self.assertRaises(InvalidEvidence):
                    self.read()
        for i in (0,1,3,5):
            raw=list(RAW)
            typed=list(DEFAULT)
            raw[i]="1.2"
            typed[i]=None
            self.db.execute.return_value=[record(typed=typed,raw=raw)]
            with self.assertRaises(InvalidEvidence):
                self.read()

    def test_scope_checks_fail_before_reading_any_facts(self):
        for members in ({KEY:OTHER},{(CTX["last"],CHILD):PARENT},{(OLD,"B000000000"):PARENT}):
            with self.assertRaises(InvalidEvidence):
                native.build(self.db,CTX,SCOPE,[OLD],members)
        self.bound.return_value=(SHOP,SID,"9332")
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.pick.assert_not_called()
        self.db.execute.assert_not_called()

    def test_isolated_pg_selects_only_current_release_exact_child_and_original_window(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires isolated local PG")
        name=_target(dsn)
        request=dict(sid=str(SID),report_date=str(OLD),show_detail=1,offset=0)
        ad_scope=scope_of(ads.PRODUCT,request)
        ad_key=digest(canonical(ad_scope))
        with connect(dsn) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),(name,None))
            db.execute("""CREATE SCHEMA v6;
                CREATE TABLE v6.sys_batch(batch_id text,endpoint text,scope_id text,scope jsonb,sid bigint,
                  currency text,contract_version text,received_at timestamptz,source_kind text,state text,
                  verified_at timestamptz,expected_rows bigint,received_rows bigint,page_count integer,
                  issues jsonb,first_day date,last_day date,store_id text);
                CREATE TABLE v6.ods_response(batch_id text,page_no integer,request jsonb,total bigint,
                  row_count bigint,observed_at timestamptz);
                CREATE TABLE v6.dwd_ad_product_daily(report_date date,batch_id text,scope_id text,
                  child_asin text,campaign_id text,ad_group_id text,ad_id text,seller_sku text,
                  captured_at timestamptz,impressions bigint,clicks bigint,cost numeric,orders bigint,
                  sales numeric,units bigint,raw_payload jsonb,store_id text,sid bigint,profile_id text,
                  source_report text,ad_type text,orders_7d bigint,sales_7d numeric,units_7d bigint)""")
            db.execute("""INSERT INTO v6.sys_batch VALUES(%s,%s,%s,%s::jsonb,%s,'USD','ad-1',%s,'response',
                          'captured',%s,2,2,1,'{"blocking":[]}',%s,%s,%s)""",
                       (BID,ads.PRODUCT,ad_key,canonical(ad_scope),SID,STAMP,STAMP,OLD,OLD,SHOP))
            db.execute("INSERT INTO v6.ods_response VALUES(%s,1,%s::jsonb,2,2,%s)",(BID,canonical(request),STAMP))
            for idx,child in enumerate((CHILD,SIBLING),1):
                payload=dict(report_date=str(OLD),profile_id=PROFILE,campaign_id="81",ad_group_id="82",
                    ad_id=str(idx),asin=child,sku="A",**dict(zip(native._FIELDS,RAW)),
                    orders_7d=42,sales_7d=199,units_7d=99)
                db.execute("""INSERT INTO v6.dwd_ad_product_daily VALUES(%s,%s,%s,%s,'81','82',%s,'A',%s,
                    %s,%s,%s,NULL,NULL,NULL,%s::jsonb,%s,%s,%s,'SP_PRODUCT_AD','SP',42,199,99)""",
                    (OLD,BID,ad_key,child,str(idx),STAMP,*DEFAULT[:3],canonical(payload),*SCOPE))
            # Include the real selector, page verification and DWD projection counts.
            with patch.object(ads,"select_batches",ORIGINAL):
                selected,rows,costs=native.build(db,CTX,SCOPE,[OLD],MEMBERS)
                self.assertEqual(selected[OLD]["row_count"],2)
                self.assertEqual((len(rows),set(costs)),(1,{KEY}))
                self.assertEqual(tuple(rows[0][5][k] for k in native._FIELDS),DEFAULT)
                db.execute("UPDATE v6.dwd_ad_product_daily SET cost=83 WHERE child_asin=%s",(CHILD,))
                with self.assertRaises(InvalidEvidence):
                    native.build(db,CTX,SCOPE,[OLD],MEMBERS)
                db.execute("UPDATE v6.sys_batch SET verified_at=%s",(CTX["published"].replace(year=2027),))
                self.assertEqual(native.build(db,CTX,SCOPE,[OLD],MEMBERS),({},[],{}))


ORIGINAL=ads.select_batches
