"""Native #10 term ledger with strictly synthetic reads and an optional local PG fixture."""
from datetime import date, timedelta
from decimal import Decimal as D
import os
from unittest import TestCase,skipUnless
from unittest.mock import patch

import v6_focus as focus
import v6_group_word_sql as overlay
import v6_native_terms as native
from v6_ad_routes import Batch, PRODUCT, QUERY
from v6_metrics import InvalidEvidence,bounds
from v6_release import manifest_hash
from v6_store import canonical,digest
from lx_contract import strict_loads

SCOPE=("GOTONOVO-US",41,"90123456789012345678")
SHOP,SID,PROFILE=SCOPE
PRIOR=date(2026,12,17)
TODAY=PRIOR+timedelta(days=1)
NOW=bounds(TODAY)[0]+timedelta(hours=4)
CID,GID="12345","67890"
CHILD="B0QA000014"
PARENT="B0QA000018"
LINK=([CHILD],[CHILD])
WORD="  Exact  Term  淋浴  "
TARGET="98127654321012345678"
VARIANTS=("keyword","target")
DEFAULT=(42,5,D("1.005"),D("19.4949"),2,4)


def receipt(kind,day=PRIOR,n=3):
    return Batch(day,QUERY if kind else PRODUCT,kind,"captured" if n else "empty",
                 batch_id=digest(str(day)+":"+kind),scope_id=digest("scope:"+kind),
                 received_at=NOW,first_received_at=NOW-timedelta(minutes=1),
                 contract_version="v3",source="response",rows=n)


def record(kind="keyword",day=PRIOR,ordinal=1,target=TARGET,text=WORD,*,update=None,typed=DEFAULT):
    ref=receipt(kind,day)
    match="EXACT" if kind=="keyword" else ""
    raw={"report_date":str(day),"target_id":int(target),"match_type":match,"query":text,
         "campaign_id":int(CID),"ad_group_id":int(GID),"profile_id":int(PROFILE),
         "target_text":"   term   " if kind=="keyword" else "asin=EXAMPLE",
         "impressions":42,"clicks":5,"cost":"1.005","sales":"19.4949","orders":2,"units":4,
         "sales_7d":"99.99","orders_7d":12,"units_7d":16,"cpc":"98","acos":"89","roas":"6"}
    target_text=raw["target_text"]
    raw.update(update or {})
    return (day,CID,GID,kind,ref.batch_id,ref.scope_id,1,ordinal,NOW,canonical(raw),
            text,digest(text),target,target_text,match,*typed,True)


class NativeTerms(TestCase):
    def setUp(self):
        self.ctx=dict(release_id=focus.MIN_RELEASE+12,stage="preview",release_kind="focus",
                      store_id=SHOP,sid=SID,published=NOW,scope_id=focus.data_scope(SID),
                      first=PRIOR,last=TODAY,closed_through=PRIOR,batches={PRIOR:digest("old"),TODAY:digest("new")})
        c=self.ctx
        c["manifest_sha256"]=manifest_hash(c["stage"],SHOP,c["scope_id"],c["batches"])
        self.products=dict(product=dict(parent_asin=PARENT,child_asin=CHILD),
                           links={(PRIOR,CID,GID):LINK},refs={PRIOR:receipt("")})
        self.pairs={(PRIOR,QUERY,k):receipt(k) for k in VARIANTS}
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(native.archive,"bound",return_value=SCOPE))
        self.select=self.enterContext(patch.object(native.coverage.ads,"select_batches",return_value=self.pairs))
        self.items=[record("target"),record("keyword")]
        self.counts={(PRIOR,CID,GID,k):1 for k in VARIANTS}
        self.read_count=0

    def execute(self,sql,args):
        groups=list(zip(*args[:3],strict=True))
        batches=list(zip(*args[3:7],strict=True))
        self.assertEqual(set(groups),set(self.products["links"]))
        if sql==native.coverage._NATIVE_COUNTS:
            self.assertEqual(args[7:10],SCOPE)
            return [(d,c,g,k,b,s,self.counts.get((d,c,g,k),0))
                    for d,c,g in groups for t,k,b,s in batches if t==d]
        self.assertEqual(sql,native._ROWS)
        self.assertEqual(args[7:11],(PROFILE,*SCOPE))
        self.assertNotIn("sales_7d",sql)
        self.read_count+=1
        return iter(self.items)

    def read(self):
        return native.build(self,self.ctx,SCOPE,self.products,NOW)

    def test_unsuffixed_source_first_and_full_text_overlay(self):
        self.items[0]=record("target",typed=(42,5,D("1.005"),None,None,None))
        selected,rows,proof=self.read()
        key,manifest,when,count,state=selected[PRIOR]
        self.assertEqual((when,count,state),(NOW,2,"ready"))
        self.assertEqual(len(set((key,manifest))),2)
        self.assertEqual(proof[str(PRIOR)]["account_rows"],6)
        self.assertFalse(proof[str(PRIOR)]["account_empty"])
        self.assertEqual(proof[str(PRIOR)]["rows"],2)
        self.assertNotIn(WORD,canonical(proof))
        self.assertEqual([r[10] for r in rows],["keyword","target"])
        self.assertEqual([r[12] for r in rows],["EXACT",""])
        for i,r in enumerate(rows,2):
            self.assertEqual(r[:10],(SHOP,key,1,i,"SP",CID,None,GID,None,WORD))
            self.assertEqual(r[13:],(TARGET,*DEFAULT,None,None,None))
        self.assertEqual([r[11] for r in rows],["   term   ","asin=EXAMPLE"])
        decoded=strict_loads(overlay._payload(rows))
        self.assertEqual([r["sales"] for r in decoded],[D("19.4949")]*2)
        self.items.reverse()
        self.assertEqual(self.read(),(selected,rows,proof))

    def test_virtual_page_positions_across_variants_and_repeated_phrase(self):
        self.pairs[PRIOR,QUERY,"keyword"]=receipt("keyword",n=200)
        self.counts[PRIOR,CID,GID,"keyword"]=200
        self.items=[record("target")]+[record(ordinal=n,target=str(n)) for n in range(200,0,-1)]
        selected,rows,_=self.read()
        self.assertEqual(selected[PRIOR][3],201)
        self.assertEqual([r[2:4] for r in rows[-2:]],[(1,201),(2,2)])
        self.assertEqual(len(strict_loads(overlay._payload(rows))),201)

    def test_mixed_days_include_no_match_empty_and_intraday(self):
        self.products["links"][TODAY,CID,GID]=LINK
        self.products["refs"][TODAY]=receipt("",TODAY)
        for k in VARIANTS:
            self.pairs[TODAY,QUERY,k]=receipt(k,TODAY)
        self.counts.clear()
        self.items=[]
        selected,rows,proof=self.read()
        self.assertEqual([s[3:] for s in selected.values()],[(0,"empty"),(0,"intraday")])
        self.assertFalse(rows)
        self.assertFalse(proof[str(PRIOR)]["account_empty"])
        self.assertNotEqual(selected[TODAY][0],selected[PRIOR][0])
        for key in self.pairs:
            self.pairs[key]=receipt(key[-1],key[0],0)
        self.read_count=0
        selected,rows,proof=self.read()
        self.assertFalse(rows)
        self.assertEqual(self.read_count,0)
        self.assertTrue(proof[str(PRIOR)]["account_empty"])
        self.assertEqual(proof[str(PRIOR)]["account_rows"],0)
        self.assertEqual(selected[PRIOR][2],NOW)

    def test_absent_shard_or_only_targeted_roster_never_splices(self):
        del self.pairs[PRIOR,QUERY,"keyword"]
        self.assertEqual(self.read(),({},[],{}))
        self.assertEqual(self.read_count,0)
        self.pairs[PRIOR,QUERY,"keyword"]=receipt("keyword")
        self.products["refs"][PRIOR]=Batch(PRIOR,PRODUCT,"")
        self.products["group_roster"]={(PRIOR,CID,GID):object()}
        self.select.reset_mock()
        self.assertEqual(self.read(),({},[],{}))
        self.select.assert_not_called()
        self.products["supplemental"]={PRIOR:dict(
            capture_id=digest("mcp"),manifest_sha256=digest("seal"),row_count=1,first_seen=NOW,last_seen=NOW)}
        self.products.pop("group_roster")
        self.assertEqual(self.read()[0][PRIOR][3],2)

    def test_scope_denied_before_any_row_read(self):
        for diff in (dict(campaign_id="other"),dict(ad_group_id="1"),dict(child_asin="B000000000"),
                     dict(parent_asin="B0QA000032"),dict(unassigned=True)):
            with patch.dict(self.products["product"],diff),self.assertRaises(InvalidEvidence):
                self.read()
        for value in (([CHILD,"B000000000"],[CHILD]),([CHILD],[]),([CHILD],["B000000000"])):
            with patch.dict(self.products["links"],{(PRIOR,CID,GID):value}),self.assertRaises(InvalidEvidence):
                self.read()
        self.select.assert_not_called()

    def test_count_clock_projection_drift_and_duplicate_fail_closed(self):
        original=record()
        for variant in ([],[original,original],[record(),record(ordinal=2)]):
            self.items=variant
            with self.assertRaises(InvalidEvidence):
                self.read()
        for pos,bad in [(0,TODAY),(1,"101"),(2,"1"),(3,"foreign"),(4,digest("other")),
                        (5,digest("scope")),(6,0),(7,0),(8,NOW+timedelta(seconds=1)),
                        (10,WORD.strip()),(11,digest("bad")),(12,"1"),(13,"wrong"),(14,"BROAD"),
                        (15,123),(16,999),(17,D("1.01")),(18,D("99.99")),(19,12),(20,16),(21,False)]:
            item=list(original)
            item[pos]=bad
            self.items=[item,record("target")]
            with self.subTest(pos=pos),self.assertRaises(InvalidEvidence):
                self.read()

    def test_missing_default_is_not_replaced_by_a_fixed_window(self):
        for name in ("impressions","clicks","cost","sales","orders","units"):
            for v in (None,True,"","--","1_0","NaN","-1"):
                self.items=[record(update={name:v},typed=(None,)*6),record("target")]
                with self.subTest(name=name,value=v),self.assertRaises(InvalidEvidence):
                    self.read()
        for name in ("impressions","clicks","orders","units"):
            self.items=[record(update={name:"1.5"},typed=(None,)*6),record("target")]
            with self.assertRaises(InvalidEvidence):
                self.read()

    def test_metadata_and_names_are_only_from_this_original(self):
        for diff in (dict(sid=42),dict(profileId="1"),dict(campaignId="85"),dict(adGroupId=1),
                     dict(currency_code="CAD"),dict(sponsored_type="sd"),dict(target_type="target"),
                     dict(report_date=str(TODAY)),dict(target_id="9"),dict(campaign_name=1234)):
            self.items=[record(update=diff),record("target")]
            with self.assertRaises(InvalidEvidence):
                self.read()
        self.items=[record(update=dict(campaign_name="  Name ",ad_group_name="Case")),record("target")]
        self.assertEqual(self.read()[1][0][6:9],("  Name ",GID,"Case"))

    @skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"requires a disposable local test_* database")
    def test_pg_real_sql_binds_original_pages_and_rejects_projection_drift(self):
        from test_v6_focus_schema import _target
        from v6_store import connect
        dsn=os.environ["RUIYI_V6_INTEGRATION_DSN"]
        name=_target(dsn)
        # Only CTEs over synthetic JSON values. No schema or persistent rows.
        facts=[]
        for rec in self.items:
            d,c,g,k,bid,scope,p,ord_,stamp,body,query,term_hash,target,text,match,*_=rec
            raw=strict_loads(body)
            for n,group in enumerate((g,"9001","9002"),1):
                val=dict(raw,ad_group_id=group)
                facts.append(dict(store_id=SHOP,sid=SID,profile_id=PROFILE,source_report="SP_QUERY_WORD",
                           report_date=str(d),ad_type="SP",campaign_id=c,ad_group_id=group,
                           batch_id=bid,scope_id=scope,target_type=k,target_id=target,target_text=text,
                           query_term=query,query_raw=query,term_hash=term_hash,match_type=match,
                           impressions=42,clicks=5,cost=D("1.005"),sales=None,orders=None,units=None,
                           page_no=p,row_no=n,observed_at=stamp.isoformat(),captured_at=stamp.isoformat(),
                           raw_payload=val,original=val.copy()))
        cte="""WITH item AS (SELECT * FROM jsonb_to_recordset(%s::jsonb) AS rec(
                    store_id text,sid bigint,profile_id text,source_report text,report_date date,
                    ad_type text,campaign_id text,ad_group_id text,batch_id text,scope_id text,
                    target_type text,target_id text,target_text text,query_term text,query_raw text,
                    term_hash text,match_type text,impressions bigint,clicks bigint,cost numeric,
                    sales numeric,orders bigint,units bigint,page_no integer,row_no integer,
                    observed_at timestamptz,captured_at timestamptz,raw_payload jsonb,original jsonb)),
                records AS (SELECT batch_id,page_no,row_no,original AS raw_payload FROM item),
                pages AS (SELECT batch_id,page_no,observed_at,count(*) AS row_count FROM item
                   GROUP BY batch_id,page_no,observed_at) """
        with connect(dsn) as db,db.transaction(force_rollback=True):
            db.execute("SET TRANSACTION READ ONLY")
            self.assertEqual(db.execute("SELECT current_database()").fetchone(),(name,))
            class Synthetic:
                def execute(self,sql,args):
                    if sql==native._ROWS:
                        sql=sql.replace("WITH wanted AS",", wanted AS",1)
                    else:
                        assert sql==native.coverage._NATIVE_COUNTS
                    sql=(sql.replace("v6.dwd_ad_search_term_daily","item")
                            .replace("v6.ods_record","records").replace("v6.ods_response","pages"))
                    return db.execute(cte+sql,(canonical(facts),*args))
            def build():
                return native.build(Synthetic(),self.ctx,SCOPE,self.products,NOW)
            selected,rows,proof=build()
            self.assertEqual(selected[PRIOR][3],2)
            self.assertTrue(all(r[7]==GID and r[14:20]==DEFAULT for r in rows))
            self.assertEqual(proof[str(PRIOR)]["account_rows"],6)
            for mismatch in (dict(raw_payload={**facts[0]["raw_payload"],"cost":"1.006"}),
                             dict(sales=D("99.99")),dict(target_text="drift"),dict(ad_group_id="777")):
                with patch.dict(facts[0],mismatch),self.assertRaises(InvalidEvidence):
                    build()
