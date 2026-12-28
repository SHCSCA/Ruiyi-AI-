"""Rollback-only integration test for a fresh, local test_* database."""
from datetime import timedelta
from decimal import Decimal
import os
import re
import unittest
from unittest.mock import patch

from psycopg import errors
from psycopg.conninfo import conninfo_to_dict

import v6_focus as focus
import v6_focus_schema as schema
import v6_read as read
from v6_campaigns import Options
from v6_focus_release import ANCHOR_ID, EFFECTIVE
from v6_mcp_product_routes import _members
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds
from v6_release import manifest_hash, product_scope
from v6_store import PRODUCT_FIELDS, canonical, connect, digest


STORE,SID="GOTONOVO-US",42
SCOPE,LEGACY=focus.data_scope(SID),product_scope(SID)
OLD,NEW=EFFECTIVE-timedelta(days=1),EFFECTIVE
SECOND=timedelta(seconds=1)
# Closed legacy observation, then the new intraday receipt on the same PT date.
OLD_AT,NEW_AT=bounds(OLD)[1]+SECOND,bounds(NEW)[0]+timedelta(minutes=3)
ARCHIVE,ORIGINAL,POINTER,FACT=map(digest,("archive","original","pointer","contents"))
PAIRS=[(p,c) for p in sorted(focus.PARENTS) for c in sorted(focus.members(p))]
_LOCAL={"localhost","127.0.0.1","::1"}


def _target(dsn):
    params=conninfo_to_dict(dsn)
    name=params.get("dbname","")
    host=params.get("host",os.environ.get("PGHOST",""))
    if (not re.fullmatch("test_[a-z0-9_]{1,58}",name)
            or not (host in _LOCAL or host.startswith("/") and "," not in host)
            or params.get("service") or os.environ.get("PGSERVICE")
            or params.get("hostaddr",os.environ.get("PGHOSTADDR","")) not in ("","127.0.0.1","::1")):
        raise ValueError("requires local disposable test database")
    return name


def _fixtures(db):
    spec=", ".join(col+(" bigint" if key in schema._COUNTS else " numeric")
                   for key,col in PRODUCT_FIELDS.items())
    db.execute(f"""
        CREATE SCHEMA v6;
        CREATE SCHEMA lx_source;
        CREATE TABLE lx_source.receipt (
            store_id text,receipt_id text,origin text,acquired_at timestamptz,attrs jsonb,
            PRIMARY KEY(store_id,receipt_id));
        CREATE TABLE v6.dim_stores (
            store_id text,sid bigint,timezone text,currency_code text,status int,marketplace text,country_code text);
        CREATE TABLE v6.sys_release_day (
            store_id text,scope_id text,release_id bigint,batch_id text,report_date date);
        CREATE TABLE v6.sys_batch (
            store_id text,scope_id text,batch_id text PRIMARY KEY,sid bigint,endpoint text,
            source_kind text,state text,issues jsonb,currency text,received_at timestamptz,
            source_updated_at timestamptz,verified_at timestamptz,first_day date,last_day date,
            received_rows int,expected_rows int);
        CREATE TABLE v6.dwd_product_performance_daily (
            store_id text,scope_id text,batch_id text,sid bigint,report_date date,child_asin text,
            parent_asin text,page_no int,row_no int,seller_skus text[],raw_payload jsonb,
            currency_code text,source_scope text,captured_at timestamptz,{spec});
    """)
    db.execute("INSERT INTO v6.dim_stores VALUES(%s,%s,%s,'USD',1,'US','US')",(STORE,SID,PT.key))
    db.execute("INSERT INTO v6.sys_release_day VALUES(%s,%s,%s,%s,%s)",(STORE,LEGACY,ANCHOR_ID,ARCHIVE,OLD))
    db.execute("""INSERT INTO v6.sys_batch VALUES (%s,%s,%s,%s,%s,'response','checked',
                 '{"blocking":[]}'::jsonb,'USD',%s,%s,%s,%s,%s,29,29)""",
               (STORE,LEGACY,ARCHIVE,SID,PERFORMANCE,OLD_AT,OLD_AT-SECOND,OLD_AT+SECOND,OLD,OLD))
    # The legacy batch is a whole-store observation. A second, unrelated scope
    # with the same child IDs must never multiply the selected facts.
    rows=[(STORE,scope,ARCHIVE,SID,OLD,c,p,n,[c],OLD_AT)
          for scope in (LEGACY,digest("other scope"))
          for n,(p,c) in enumerate([*PAIRS,(PAIRS[0][0],"B0ZZZZZZZZ")],1)]
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO v6.dwd_product_performance_daily
           (store_id,scope_id,batch_id,sid,report_date,child_asin,parent_asin,page_no,row_no,seller_skus,
            raw_payload,currency_code,source_scope,captured_at,amount,spend,ad_sales_amount,ads_sp_cost,
            order_items,volume,ads_sd_cost,shared_ads_sb_cost,shared_ads_sbv_cost,acos,tacos,roas)
           VALUES (%s,%s,%s,%s,%s,%s,%s,2,%s,%s,'{}'::jsonb,'USD','asin',%s,10,1,5,1,1,1,0,0,0,.2,.1,5)""",rows)


def _observe(db,receipt,stamp,previous=None,*,origin="lingxing-mcp"):
    attrs=dict(day=str(NEW),kind="focus_product_capture_v1",original=ORIGINAL if previous else None)
    db.execute("INSERT INTO lx_source.receipt VALUES(%s,%s,%s,%s,%s::jsonb)",
               (STORE,receipt,origin,stamp,canonical(attrs)))
    db.execute("""INSERT INTO v6.focus_origin
        (store_id,sid,scope_id,batch_id,report_date,receipt_id,fact_key,received_at,verified_at)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",(STORE,SID,SCOPE,receipt,NEW,receipt,FACT,stamp,stamp+SECOND))
    batches={OLD:ARCHIVE,NEW:receipt}
    signature=manifest_hash("preview",STORE,SCOPE,batches)
    version,=db.execute("""INSERT INTO v6.focus_manifest
        (store_id,sid,scope_id,previous_id,legacy_release_id,first_day,effective_day,last_day,
         product_received_at,published_at,batches,manifest_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING release_id""",
        (STORE,SID,SCOPE,previous,ANCHOR_ID,OLD,NEW,NEW,stamp,stamp+2*SECOND,
         canonical({str(d):v for d,v in batches.items()}),signature)).fetchone()
    return dict(release_id=version,scope_id=SCOPE,store_id=STORE,sid=SID,release_kind="focus",
                stage="preview",published=stamp+2*SECOND,batches=batches,first=OLD,last=NEW,
                closed_through=OLD,product_received_at=stamp,effective_day=NEW,legacy_release_id=ANCHOR_ID,
                manifest_sha256=signature)


class FocusSchema(unittest.TestCase):
    def test_unsafe_targets_rejected_before_connect(self):
        for dsn in ("dbname=ruiyi host=/tmp","dbname=test_local host=example.invalid",
                    "dbname=test_tmp host=localhost hostaddr=198.51.100.7",
                    "dbname=test_tmp service=another host=/tmp","dbname=test_x host=/tmp,localhost"):
            with self.assertRaises(ValueError):
                _target(dsn)

    def _populate(self,db):
        db.execute("""INSERT INTO v6.focus_origin
            (store_id,sid,scope_id,batch_id,report_date,legacy_release_id,legacy_scope,received_at,verified_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",(STORE,SID,SCOPE,ARCHIVE,OLD,ANCHOR_ID,LEGACY,OLD_AT,OLD_AT+SECOND))
        sql="""INSERT INTO v6.focus_item
            (fact_key,row_no,child_asin,parent_asin,seller_skus,raw_payload,amount,spend,ad_sales_amount,
             ads_sp_cost,order_items,volume,ads_sd_cost,shared_ads_sb_cost,shared_ads_sbv_cost,acos,tacos,roas)
            VALUES(%s,%s,%s,%s,%s,%s::jsonb,20,2,10,2,2,2,0,0,0,.2,.1,5)"""
        rows=[(FACT,n,c,p,[c],canonical(dict(_focus_row_sha256=digest(c))))
              for n,(p,c) in enumerate(PAIRS,1)]
        db.execute(sql,rows[0])
        # Different ordinal, same child. A primary-key conflict alone is not enough.
        with self.assertRaises(errors.UniqueViolation),db.transaction():
            db.execute(sql,(FACT,2,*rows[0][2:]))
        with self.assertRaises(errors.CheckViolation),db.transaction():
            db.execute(sql,(FACT,2,rows[1][2],rows[-1][3],*rows[1][4:]))
        with db.cursor() as cur:
            cur.executemany(sql,rows[1:])
        with self.assertRaises(errors.UniqueViolation),db.transaction():
            db.execute("INSERT INTO v6.focus_origin SELECT * FROM v6.focus_origin")
        prior=_observe(db,ORIGINAL,NEW_AT)
        later=_observe(db,POINTER,NEW_AT+timedelta(hours=1),prior["release_id"])
        self.assertLess(prior["release_id"],later["release_id"])
        self.assertEqual(db.execute("SELECT count(*) FROM v6.focus_item").fetchone(),(28,))
        return prior,later

    def _check_mapping(self,db,ctx,stamp):
        batch=ctx["batches"][NEW]
        self.assertTrue(focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE)
        with patch.object(focus,"active",return_value=True):
            members,prices=_members(db,ctx,Options(),OLD,NEW)
            self.assertEqual(members,{(d,c):p for d in (OLD,NEW) for p,c in PAIRS})
            for _,child in PAIRS:
                self.assertEqual(prices[OLD,child],(ARCHIVE,OLD_AT,Decimal(1)))
                self.assertEqual(prices[NEW,child],(batch,stamp,Decimal(2)))
            self.assertEqual(_members(db,dict(ctx,scope_id=LEGACY),Options(),OLD,NEW),({},{}))
            with self.assertRaises(InvalidEvidence):
                _members(db,dict(ctx,published=stamp),Options(),OLD,NEW)
            # Supply a two-day context instead of bootstrapping a year. The
            # actual release date checks and all read SQL run against PG.
            with patch.object(focus,"independent",return_value=True),patch("v6_context.current",return_value=ctx):
                release=read._release(db,STORE,SCOPE,ctx["release_id"],OLD,NEW,"preview")
            self.assertEqual(release.meta["release_kind"],"focus")
            self.assertEqual(release.meta["captured_at"],read._time(stamp))
            self.assertIsNone(release.meta["source_updated_at"])
            filters=read.Filters.parse(None,None,None,False)
            source,args=read._facts(release,filters,constrain_release=True)
            stats=db.execute(f"""SELECT d.report_date,{read._STATS} {source}
                GROUP BY d.report_date ORDER BY d.report_date""",tuple(args)).fetchall()
            self.assertEqual([row[0] for row in stats],[OLD,NEW])
            for (day,*values),expected in zip(stats,(280,560),strict=True):
                total=read._metrics(dict(zip(read._KEYS,values,strict=True)),day,day,False)
                self.assertEqual((total["row_count"],total["values"]["amount"]),(28,expected))
                self.assertEqual(total["values"]["roas"],5)
            key="child:"+PAIRS[0][1]
            label=read._labels(db,release,filters,"child",[key])[key]
            self.assertEqual(label["captured_at"],read._time(stamp))
            self.assertEqual(label["seller_skus"],[PAIRS[0][1]])

    def _check_group_candidates(self,db,ctx):
        """Compare the product browse and exact-campaign path on real PG."""
        import v6_ad_routes as ad
        import v6_product_terms as terms
        import v6_mcp_product as reports
        parent,child=PAIRS[0]
        sibling=PAIRS[1][1]
        profile="998"
        with db.transaction(force_rollback=True),patch.object(focus,"active",return_value=True):
            db.execute("""CREATE TABLE v6.dwd_ad_product_daily(
                store_id text,sid bigint,batch_id text,scope_id text,report_date date,
                profile_id text,ad_type text,source_report text,campaign_id text,
                ad_group_id text,child_asin text,impressions bigint,clicks bigint,cost numeric)""")
            db.execute("""CREATE TABLE lx_source.product_day_batch(store_id text,sid bigint,
                capture_id text,profile_id text,report_day date,tool_id text,status text,
                last_seen timestamptz,sealed_at timestamptz)""")
            db.execute("""CREATE TABLE lx_source.product_day_item(store_id text,capture_id text,
                campaign_id text,group_id text,child_asin text,ad_type text,impressions bigint,clicks bigint,spends numeric)""")
            ref=ad.Batch(OLD,ad.PRODUCT,"","captured",batch_id="native",scope_id="account",
                         source="response",received_at=OLD_AT)
            db.execute("""INSERT INTO lx_source.product_day_batch VALUES
                (%s,%s,'capture',%s,%s,'ad_campaign_product_report','checked',%s,%s)""",
                (STORE,SID,profile,OLD,OLD_AT,OLD_AT))
            for gid,c,n in [('21',child,2),('21',sibling,0),('22',child,2),('23',child,2),
                            ('23',None,0),('24','B0ZZZZZZZZ',8),('25',sibling,1)]:
                db.execute("""INSERT INTO v6.dwd_ad_product_daily VALUES(
                    %s,%s,'native','account',%s,%s,'SP','SP_PRODUCT_AD','10',%s,%s,%s,0,0)""",
                    (STORE,SID,OLD,profile,gid,c,n))
            # The second report contributes no spend but must still be able
            # to veto a claim of exclusive pilot ownership.
            db.execute("""INSERT INTO lx_source.product_day_item VALUES
                (%s,'capture','10','22','B0ZZZZZZZZ','SP',0,0,0)""",(STORE,))
            with patch.object(terms,'select_batches',return_value={(OLD,ad.PRODUCT,''):ref}), \
                    patch.object(reports,'selected',return_value={OLD:dict(capture_id="capture")}):
                for product,groups in ((dict(child_asin=child),{'21'}),(dict(parent_asin=parent),{'21','25'})):
                    allowed={}
                    for campaign in (None,'10'):
                        blocked=set()
                        opts=Options(ad_type='SP',campaign_id=campaign,**product)
                        links,_,_=terms.focus_links(db,ctx,profile,[OLD],opts,blocked_days=blocked)
                        self.assertEqual(set(links),{(OLD,'10',g) for g in groups})
                        self.assertEqual(set(links[OLD,'10','21'][0]),{child,sibling})
                        self.assertEqual(links[OLD,'10','21'][1],[child])
                        self.assertEqual(blocked,{OLD})
                        allowed[campaign]=links
                    self.assertEqual(allowed[None],allowed['10'])

    def test_legacy_and_targeted_days_remain_separate_and_immutable(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty isolated local test_* PostgreSQL database")
        name=_target(dsn)
        with connect(dsn) as db:
            self.assertEqual(db.execute("""SELECT current_database()=%s AND
                ((inet_server_addr() IS NULL AND inet_client_addr() IS NULL) OR
                 (inet_server_addr() IN ('127.0.0.1'::inet,'::1'::inet)
                  AND inet_client_addr() IN ('127.0.0.1'::inet,'::1'::inet)))""",(name,)).fetchone(),(True,))
            empty="SELECT to_regnamespace('v6'),to_regnamespace('lx_source')"
            with db.transaction(force_rollback=True):
                self.assertEqual(db.execute(empty).fetchone(),(None,None))
                _fixtures(db)
                schema.install(db)
                with self.assertRaisesRegex(InvalidEvidence,"focus_schema_present"):
                    schema.install(db)
                prior,later=self._populate(db)
                self._check_group_candidates(db,prior)
                self._check_mapping(db,prior,NEW_AT)
                self._check_mapping(db,later,NEW_AT+timedelta(hours=1))
                stamp=NEW_AT+timedelta(hours=2)
                api=_observe(db,digest("direct-api"),stamp,later["release_id"],origin="lingxing-openapi")
                self._check_mapping(db,api,stamp)
                self.assertEqual(db.execute("SELECT source_kind,endpoint FROM v6.focus_batch WHERE batch_id=%s",
                                            (api["batches"][NEW],)).fetchone(),
                                 ("lingxing_openapi","/bd/productPerformance/openApi/asinList"))
                self.assertEqual(db.execute("SELECT source_kind FROM v6.focus_batch WHERE batch_id=%s",
                                            (prior["batches"][NEW],)).fetchone(),("lingxing_mcp",))
                for table,column in (("focus_origin","sid"),("focus_item","amount"),("focus_manifest","sid")):
                    for sql in (f"UPDATE v6.{table} SET {column}={column}",f"DELETE FROM v6.{table}",
                                f"TRUNCATE v6.{table}"):
                        with self.assertRaisesRegex(errors.RaiseException,"append-only"),db.transaction():
                            db.execute(sql)
                self._check_mapping(db,prior,NEW_AT)
            self.assertEqual(db.execute(empty).fetchone(),(None,None))
