"""No external calls. The optional database test uses an isolated rollback-only fixture."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
import os
from unittest import TestCase
from unittest.mock import patch

import v6_native_group_window as native
import v6_group_archive as archive
import v6_ad_routes as ads
import v6_focus as focus
from v6_compare_totals import summarize
from v6_metrics import InvalidEvidence
from v6_release import manifest_hash
from v6_store import canonical,connect,digest,scope_of
from test_v6_focus_schema import _target
from test_v6_native_terms import PRIOR,TODAY,NOW,SCOPE,SHOP,SID,PROFILE,CID,GID,CHILD,TARGET,WORD,receipt

OTHER=next(c for c in sorted(focus.CHILDREN) if c!=CHILD)
LINKS={(PRIOR,CID,GID):([CHILD,OTHER],[CHILD])}
KINDS=("","keyword","target")


def make(kind,day=PRIOR,i=0):
    x=dict(campaign_id=CID,ad_group_id=GID,profile_id=PROFILE,report_date=str(day),sid=SID,
           impressions=16,clicks=2,cost="1.005",sales="900",orders=90,units=90)
    if kind:
        x.update(target_id=TARGET,query=WORD,target_type=kind,match_type="exact",target_text="example")
    else:
        x.update(ad_id=str(125+i),asin=OTHER if i else CHILD,sku="demo")
    for w in ads.WINDOWS:
        x.update({f"sales_{w}d":str(w+int(kind=="keyword")),f"orders_{w}d":w,f"units_{w}d":w})
    return x


def values(r,w):
    return tuple(D(r[c]) if c=="cost" or c.startswith("sales") else r[c] for c in native._columns(w))


def refs(day=PRIOR):
    return {(day,ep,k):replace(receipt(k,day,1 if k else 2),
        reason="intraday_as_of_release" if day==TODAY else None) for ep,k in native._ROLES}


class NativeWindow(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(archive,"bound",return_value=SCOPE))
        self.ctx=dict(stage="preview",release_kind="focus",store_id=SHOP,sid=SID,
                      scope_id=focus.data_scope(SID),published=NOW,release_id=focus.MIN_RELEASE+11,
                      batches={PRIOR:digest("a"),TODAY:digest("b")},first=PRIOR,last=TODAY)
        self.ctx["manifest_sha256"]=manifest_hash("preview",SHOP,self.ctx["scope_id"],self.ctx["batches"])
        self.refs=refs()
        self.items={k:[make(k,i=i) for i in range(1 if k else 2)] for k in KINDS}

    def execute(self,sql,args):
        self.assertIn("FULL JOIN projected",sql)
        self.assertIn("d.raw_payload",sql)
        self.assertEqual((args['cid'],args['gid']),(CID,GID))
        self.assertIn(f"d.sales_{self.w}d",sql)
        for k,bid,day in zip(args["kinds"],args["bids"],args["days"]):
            for i,r in enumerate(self.items[k],1):
                raw=dict(r,report_date=str(day))
                yield (day,bid,k,1,i,len(self.items[k]),NOW,canonical(raw),True,*values(raw,self.w))

    def get(self,window=7,links=LINKS):
        self.w=window
        return native.compare(self,self.ctx,SCOPE,CID,GID,[PRIOR],window,links,refs=self.refs)

    def test_uses_exact_window_all_children_and_both_term_shards(self):
        ids=set()
        for w in ads.WINDOWS:
            result=self.get(w)
            ids.add(result["evidence_id"])
            row,=result["days"]
            self.assertTrue(row["shared"])
            self.assertEqual(row["product"]["values"],dict(impressions=32,clicks=4,cost=D("2.010"),
                              orders=2*w,units=2*w,sales=D(2*w)))
            self.assertEqual(row["terms"]["values"]["sales"],D(2*w+1))
            self.assertNotIn(WORD,str(result))
        self.assertEqual(len(ids),4)
        self.assertNotIn(self.get(links={(PRIOR,CID,GID):([CHILD,OTHER],[OTHER])})["evidence_id"],ids)
        self.items["target"][0]["query"]="changed"
        self.assertNotIn(self.get()["evidence_id"],ids)

    def test_missing_partial_extracted_no_match_and_account_empty(self):
        key=PRIOR,ads.QUERY,"target"
        ref=self.refs[key]
        for candidate,status in ((ads.Batch(*key),"missing"),(replace(ref,state="conflict"),"unavailable"),
                                  (replace(ref,source="extracted"),"unavailable")):
            self.refs[key]=candidate
            self.assertEqual(self.get()["days"][0]["terms"],native._blank(status))
        self.refs[key]=ref
        self.items["keyword"]=self.items["target"]=[]
        self.assertEqual(self.get()["days"][0]["terms"]["status"],"no_record")
        for kind in KINDS[1:]:
            self.refs[PRIOR,ads.QUERY,kind]=receipt(kind,PRIOR,0)
        side=self.get()["days"][0]["terms"]
        self.assertEqual((side["status"],side["values"]),("empty",None))

    def test_only_closed_days_supply_differences(self):
        self.w=14
        links=dict(LINKS)
        links[TODAY,CID,GID]=LINKS[PRIOR,CID,GID]
        opts=dict(self.ctx,ad_type="SP",campaign_id=CID,group_id=GID,start_date=PRIOR,end_date=TODAY,
                  evidence_id=digest("pin"),timezone="America/Los_Angeles",currency="USD",targeted_as_of=NOW)
        with patch.object(ads,"select_batches",return_value=self.refs|refs(TODAY)) as selected:
            result=native.compare(self,self.ctx,SCOPE,CID,GID,[PRIOR,TODAY],self.w,links)
        selected.assert_called_once_with(self,self.ctx,PRIOR,TODAY,PROFILE,[ads.PRODUCT,ads.QUERY])
        stats=summarize(result,opts)
        self.assertEqual(stats["days"][1]["terms"]["status"],"intraday")
        self.assertEqual(stats["summary"]["sales"]["comparable_days"],1)
        self.assertEqual(stats["summary"]["sales"]["difference"],D(-1))
        self.assertIsNone(stats["days"][1]["difference"]["cost"])

    def test_bad_identity_window_or_source_never_return_values(self):
        for window in (True,3,0,"7"):
            with self.assertRaises(InvalidEvidence):
                self.get(window)
        for link in ({},{(PRIOR,CID,GID):([CHILD],[])},{(PRIOR,CID,GID):([CHILD,"outside"],[CHILD])}):
            with self.assertRaises(InvalidEvidence):
                self.get(links=link)
        for bad in ({"sid":9},{"profile_id":1},{"ad_group_id":"32"},{"target_type":"keyword"},{"currency_code":"EUR"}):
            with patch.dict(self.items["target"][0],bad),self.assertRaises(InvalidEvidence):
                self.get()
        key=PRIOR,ads.QUERY,"target"
        self.refs[key]=replace(self.refs[key],received_at=NOW+timedelta(seconds=1))
        with self.assertRaises(InvalidEvidence):
            self.get()

    def test_source_breakdown_never_changes_original_pair_or_accepts_another_day(self):
        def inspect(day):
            return native.compare(self,self.ctx,SCOPE,CID,GID,[PRIOR],self.w,LINKS,
                                  refs=self.refs,source_day=day)
        summary=self.get()
        detail=inspect(PRIOR)
        self.assertEqual(summary["evidence_id"],detail["evidence_id"])
        self.assertEqual(summary["days"],detail["days"])
        self.assertNotIn("source_reports",summary)
        self.assertEqual(detail["source_reports"]["keyword_terms"]["values"]["sales"],D(8))
        self.assertEqual(detail["source_reports"]["target_terms"]["values"]["sales"],D(7))
        self.assertEqual(detail["source_reports"]["product"],summary["days"][0]["product"])
        for other in (TODAY,str(PRIOR),False):
            with self.assertRaises(InvalidEvidence):
                inspect(other)
        self.refs[PRIOR,ads.QUERY,"target"]=ads.Batch(PRIOR,ads.QUERY,"target")
        missing=inspect(PRIOR)
        self.assertEqual(missing["days"][0]["terms"],native._blank("missing"))
        self.assertEqual(missing["source_reports"]["target_terms"],native._blank("missing"))
        self.assertEqual(missing["source_reports"]["keyword_terms"]["values"]["sales"],D(8))
        self.items["keyword"][0]["sales_7d"]="12.34"
        change=inspect(PRIOR)
        self.assertEqual(missing["evidence_id"],change["evidence_id"])
        self.assertNotEqual(missing["reports_digest"],change["reports_digest"])
        self.assertEqual(change["source_reports"]["keyword_terms"]["values"]["sales"],D("12.34"))
        self.assertNotIn(WORD,str(change))

    def test_isolated_selector_raw_rows_and_projected_business_keys(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires isolated test database")
        name=_target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),(name,None))
            db.execute("""CREATE SCHEMA v6;
                CREATE TABLE v6.sys_batch(batch_id text,endpoint text,scope_id text,scope jsonb,sid bigint,
                  currency text,contract_version text,received_at timestamptz,source_kind text,state text,
                  verified_at timestamptz,expected_rows bigint,received_rows bigint,page_count integer,
                  issues jsonb,first_day date,last_day date,store_id text);
                CREATE TABLE v6.ods_response(batch_id text,page_no int,request jsonb,total bigint,
                  row_count bigint,observed_at timestamptz);
                CREATE TABLE v6.ods_record(batch_id text,page_no int,row_no int,raw_payload jsonb);
                CREATE TABLE v6.dwd_ad_product_daily(batch_id text,scope_id text,store_id text,sid bigint,
                  report_date date,ad_type text,profile_id text,campaign_id text,ad_group_id text,
                  captured_at timestamptz,raw_payload jsonb,impressions bigint,clicks bigint,cost numeric,
                  orders_7d bigint,units_7d bigint,sales_7d numeric,source_report text,ad_id text,
                  child_asin text,seller_sku text);
                CREATE TABLE v6.dwd_ad_search_term_daily(LIKE v6.dwd_ad_product_daily,
                  target_type text,target_id text,match_type text,target_text text,query_term text,
                  query_raw text,term_hash text)""")
            for ep,k in native._ROLES:
                req=dict(sid=SID,report_date=str(PRIOR),show_detail=1,offset=0,length=1000)
                if k:
                    req["target_type"]=k
                scope=dict(scope_of(ep,req),profile_id=PROFILE)
                bid,key=digest("batch:"+k),digest(canonical(scope))
                n=len(self.items[k])
                db.execute("""INSERT INTO v6.sys_batch VALUES(%s,%s,%s,%s::jsonb,%s,'USD','ad-1',%s,
                     'response','captured',%s,%s,%s,1,'{"blocking":[]}',%s,%s,%s)""",
                     (bid,ep,key,canonical(scope),SID,NOW,NOW,n,n,PRIOR,PRIOR,SHOP))
                db.execute("INSERT INTO v6.ods_response VALUES(%s,1,%s::jsonb,%s,%s,%s)",
                           (bid,canonical(req),n,n,NOW))
                for ordinal,r in enumerate(self.items[k],1):
                    db.execute("INSERT INTO v6.ods_record VALUES(%s,1,%s,%s::jsonb)",(bid,ordinal,canonical(r)))
                    args=(bid,key,SHOP,SID,PRIOR,"SP",PROFILE,CID,GID,NOW,canonical(r),*values(r,7))
                    if k:
                        args+=("SP_QUERY_WORD",None,None,None,k,TARGET,r["match_type"],r["target_text"],
                               WORD,WORD,digest(WORD))
                    else:
                        args+=("SP_PRODUCT_AD",r["ad_id"],r["asin"],r["sku"])
                    db.execute("INSERT INTO v6."+ads.TABLE[ep]+" VALUES("+",".join(["%s"]*len(args))+")",args)
            def run():
                return native.compare(db,self.ctx,SCOPE,CID,GID,[PRIOR],7,LINKS)["days"][0]
            self.assertEqual(run()["product"]["values"]["sales"],D(14))
            self.assertEqual(run()["terms"]["values"]["sales"],D(15))
            observed=native.compare(db,self.ctx,SCOPE,CID,GID,[PRIOR],7,LINKS,source_day=PRIOR)
            self.assertEqual(observed["source_reports"]["keyword_terms"]["values"]["sales"],D(8))
            self.assertEqual(observed["source_reports"]["target_terms"]["values"]["sales"],D(7))
            for sql in ("UPDATE v6.dwd_ad_product_daily SET cost=10",
                        "UPDATE v6.dwd_ad_search_term_daily SET sales_7d=12",
                        "UPDATE v6.dwd_ad_search_term_daily SET query_raw='invalid',query_term='invalid'",
                        "UPDATE v6.ods_record SET row_no=0",
                        "DELETE FROM v6.ods_record"):
                with self.subTest(sql=sql),db.transaction(force_rollback=True):
                    db.execute(sql)
                    with self.assertRaises(InvalidEvidence):
                        run()
            db.execute("UPDATE v6.ods_response SET total=88")
            self.assertEqual(run()["terms"],native._blank("unavailable"))
