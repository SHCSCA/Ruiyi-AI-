"""Evidence contracts for fallback SP product membership. No provider calls."""
from datetime import timedelta
import os
import unittest
from unittest.mock import MagicMock
import test_v6_product_terms as base
from test_v6_product_terms import A,B,PARENT,CTX,FIRST,LAST,term,calculator
from v6_ad_routes import Batch
from v6_campaigns import Options
from v6_metrics import InvalidEvidence, PT, bounds
import v6_product_terms as product
from v6_store import digest, canonical

PROFILE=base.SCOPE[2]
DSN=os.environ.get("RUIYI_V6_INTEGRATION_DSN")


def proof(day=LAST, *, intraday=False, rows=3, revision=1):
    at=bounds(day)[0 if intraday else 1]+timedelta(seconds=revision)
    token=digest(f"{day}/{revision}")
    return dict(capture_id=token,manifest_sha256=digest("receipt/"+token),
                row_count=rows,first_seen=at,last_seen=at)


class ProductEvidence(unittest.TestCase):
    def setUp(self):
        case=self.fixture=base.ProductTerms()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.mcp_rows=[(LAST,"90","91",[A],[A])]
        self.reads=[]
        prior=case.db.execute.side_effect
        def execute(sql,args=None):
            if "FROM lx_source.product_day_item" in sql:
                self.reads.append((sql,args))
                return iter(self.mcp_rows)
            return prior(sql,args)
        case.db.execute.side_effect=execute
        self.proofs=self.fixture.mcp_products
        self.proofs.return_value={LAST:proof(intraday=True)}
        case.listing=[(1,*term()[:4],2,2,FIRST,LAST,"Campaign","Group",*calculator(2),
                       [FIRST,LAST],["BROAD"],True)]

    def test_mix_disjoint_sources_no_double_count_or_money_transfer(self):
        case=self.fixture
        # A shadowed MCP observation on an already covered OpenAPI day
        # must have no influence on the row count, term, or evidence hash.
        self.proofs.return_value[FIRST]=proof(FIRST)
        result=case.get()
        self.assertEqual(result.status_code,200)
        data=result.json()
        self.assertEqual(data["status"],"partial")
        self.assertEqual(data["product"],dict(channel="SP",child_asin=A,parent_asin=None,
            category="ALL",unassigned=False,covered_days=2,matched_days=2,available_days=2,
            metrics_basis="group_on_linked_days",supported=True,
            openapi_days=1,mcp_days=1,mcp_after_release_days=1,mcp_intraday_days=1))
        self.assertEqual([d["product_source"] for d in data["days"]],["openapi","mcp"])
        self.assertTrue(data["days"][1]["product_after_release"])
        self.assertTrue(data["days"][1]["product_intraday"])
        self.assertEqual(data["days"][1]["product_observed_at"],
                         proof(intraday=True)["last_seen"].astimezone(PT).isoformat(timespec="seconds"))
        item,=data["items"]
        self.assertEqual(item["linked_dates"],[str(FIRST),str(LAST)])
        self.assertEqual(item["source_rows"],2)
        self.assertEqual(item["metrics"]["cost"],"7.20")
        self.assertEqual(item["child_asins"],[A])
        self.assertEqual(item["product_count"],2)
        self.assertTrue(item["shared"])
        self.assertNotIn(B,str(data))
        self.assertNotIn(PROFILE,str(data))
        self.assertNotIn(self.proofs.return_value[LAST]["capture_id"],str(data))
        self.assertEqual(case.sql[-1][1]["days"],[FIRST,LAST])
        links,args=self.reads[0]
        self.assertNotIn(self.proofs.return_value[FIRST]["capture_id"],str(args))
        self.assertIn(self.proofs.return_value[LAST]["capture_id"],str(args))
        self.assertIn("i.ad_type='SP'",links)
        self.assertIn("i.impressions>0 OR i.clicks>0 OR i.spends>0",links)
        self.assertNotIn("i.sales",links)
        self.assertNotIn("lx_source.ad_capture",links)
        self.proofs.return_value[FIRST]=proof(FIRST,revision=27)
        detail=case.get(term_id=item["term_id"],evidence_id=data["evidence_id"]).json()
        self.assertEqual(detail["term"],item)
        self.assertEqual([d["linked"] for d in detail["items"]],[True,True])
        self.assertEqual([d["product_source"] for d in detail["items"]],["openapi","mcp"])
        self.assertEqual(detail["daily_basis"],"whole_group")

    def test_new_capture_or_assignment_invalidates_even_when_observed_terms_stable(self):
        case=self.fixture
        first=case.get().json()
        args=dict(term_id=first["items"][0]["term_id"],evidence_id=first["evidence_id"])
        for record in (proof(revision=2),dict(proof(intraday=True),manifest_sha256=digest("changed")),
                       proof(rows=0),None):
            self.proofs.return_value={LAST:record} if record else {}
            self.assertEqual(case.get(**args).status_code,409)
            self.assertEqual(case.get(evidence_id=first["evidence_id"],page=2).status_code,409)
        self.proofs.return_value={LAST:proof(intraday=True)}
        self.mcp_rows=[(LAST,"90","91",[A,B],[A])]
        self.assertEqual(case.get(**args).status_code,409)

    def test_intraday_product_membership_blocks_traffic_until_explicit_opt_in(self):
        case=self.fixture
        opts=dict(traffic="CLICKS_NO_ORDERS",match_type="BROAD",search_mode="exact",search=" Raw Query ")
        blocked=case.get(**opts).json()
        self.assertTrue(blocked["metric_filter_blocked"])
        self.assertEqual((blocked["total"],blocked["covered_days"],blocked["product"]["mcp_intraday_days"]),
                         (0,2,1))
        self.assertTrue(all("FROM aggregated WHERE" not in sql for sql,_ in case.sql))
        # A zero-order group on two linked dates. Both independent product
        # reports only establish membership, never the value of a metric.
        def no_orders(n):
            values=list(calculator(n))
            values[3:6]=[0,0,0]
            return values
        combo=(*term()[:4],2,2,FIRST,LAST,"Campaign","Group",*no_orders(2))
        case.listing=[(1,*combo,[FIRST,LAST],["BROAD"],True)]
        prior=case.db.execute.side_effect
        def execute(sql,args=None):
            if sql==base.m._DAILY:
                self.assertTrue(args["exact"])
                return MagicMock(**{"fetchall.return_value":[(None,*combo),*[
                    (d,*term(day=d,metrics=no_orders(1))) for d in (FIRST,LAST)]]})
            if sql==base.m._TARGETS:
                return iter([("keyword","waterfall","broad","1",1,2,*no_orders(1))])
            return prior(sql,args)
        case.db.execute.side_effect=execute
        allowed=case.get(**opts,include_partial=True).json()
        self.assertFalse(allowed.get("metric_filter_blocked"))
        item,=allowed["items"]
        self.assertEqual((item["metrics"]["clicks"],item["metrics"]["orders"]),(6,0))
        self.assertEqual(allowed["status"],"partial")
        self.assertNotEqual(allowed["evidence_id"],blocked["evidence_id"])
        detail=dict(term_id=item["term_id"],evidence_id=allowed["evidence_id"])
        self.assertEqual(case.get(**opts,**detail).status_code,409)
        self.assertEqual(case.get(**opts,include_partial=True,**detail).json()["term"],item)
        listing=[sql for sql,_ in case.sql if "FROM aggregated WHERE" in sql]
        self.assertEqual(len(listing),2)
        for sql in listing:
            self.assertLess(sql.index("GROUP BY"),sql.index("clicks>0 AND orders=0"))
            self.assertLess(sql.index("clicks>0 AND orders=0"),sql.index("LIMIT"))
            self.assertIn("count(orders)=count(*)",sql)
        case.listing=[(0,None)]
        self.assertEqual(case.get(**opts,include_partial=True,**detail).status_code,404)
        self.proofs.return_value={LAST:proof()}
        self.assertEqual(case.get(**opts,include_partial=True,**detail).status_code,409)
        fresh=case.get(**opts).json()
        self.assertEqual(fresh["status"],"empty")
        self.assertFalse(fresh.get("metric_filter_blocked"))

    def test_mixed_sources_reconcile_each_additive_term_metric_on_linked_days(self):
        case=self.fixture
        data=case.get().json()
        item,=data["items"]
        args=dict(term_id=item["term_id"],evidence_id=data["evidence_id"])
        self.assertEqual(case.get(**args).status_code,200)
        good=case.listing[0]
        for index in range(6):
            for incomplete in (True,False):
                row=list(good)
                field=11+index  # total, four term keys, four coverage values, two labels.
                row[field]=None if incomplete else row[field]+1
                case.listing=[tuple(row)]
                with self.subTest(index=index,incomplete=incomplete):
                    self.assertEqual(case.get(**args).status_code,503)

    def test_empty_or_non_matching_products_do_not_widen_to_groups(self):
        case=self.fixture
        case.listing=base.listing()
        self.proofs.return_value={LAST:proof(rows=0)}
        result=case.get().json()
        self.assertEqual(result["days"][1]["product_status"],"empty")
        self.assertFalse(result["days"][1]["product_matched"])
        self.assertEqual(result["product"]["available_days"],1)
        self.assertEqual(self.reads,[])
        self.proofs.return_value={LAST:proof()}
        self.mcp_rows=[]
        result=case.get().json()
        self.assertEqual(result["days"][1]["product_status"],"captured")
        self.assertFalse(result["days"][1]["product_matched"])
        self.assertEqual(result["items"][0]["linked_dates"],[str(FIRST)])
        self.assertEqual(result["items"][0]["metrics"]["cost"],"3.60")
        case.select.return_value=base.product_days("missing")
        self.assertEqual(case.get().json()["items"],[])

    def test_only_missing_or_stale_intraday_day_can_be_supplemented(self):
        refs={FIRST:Batch(FIRST,product.PRODUCT,"","captured")}
        for state in ("empty","captured","unprojected","conflict"):
            refs[LAST]=Batch(LAST,product.PRODUCT,"",state)
            self.assertEqual(product._fallback(None,CTX,PROFILE,refs),{})
        self.proofs.assert_not_called()
        refs[LAST]=Batch(LAST,product.PRODUCT,"","intraday_only")
        self.assertEqual(product._fallback(None,CTX,PROFILE,refs),self.proofs.return_value)
        for record in (dict(proof(),capture_id="bad"),dict(proof(),manifest_sha256="bad"),
                       dict(proof(),first_seen=bounds(FIRST)[0]),dict(proof(),row_count=-1)):
            self.proofs.return_value={LAST:record}
            with self.assertRaises(InvalidEvidence):
                product._fallback(None,CTX,PROFILE,refs)

    def test_unsupported_day_and_bad_scope_fail_closed(self):
        for kind in ("SB","SD"):
            result=self.fixture.get(ad_type=kind).json()
            self.assertEqual(result["items"],[])
            self.assertFalse(result["product"]["supported"])
        self.proofs.assert_not_called()
        for relation in ([(FIRST,"90","91",[A],[A])],[(LAST,"90","91",[A],[B])],
                         [(LAST,"90","91",[B],[B])],self.mcp_rows*2):
            self.mcp_rows=relation
            self.assertEqual(self.fixture.get().status_code,503)

    def test_no_overlapping_receipt_can_block_approved_openapi_day(self):
        end=LAST+timedelta(days=3)
        parent=dict(CTX,last=end)
        refs={d:Batch(d,product.PRODUCT,"","captured" if d==LAST else "missing")
              for d in (FIRST+timedelta(days=i) for i in range(5))}
        def read(db,ctx,profile,first,last):
            self.assertFalse(first<=LAST<=last)
            return {first:proof(first)}
        self.proofs.side_effect=read
        result=product._fallback(None,parent,PROFILE,refs)
        self.assertEqual(set(result),{FIRST,LAST+timedelta(days=1)})
        self.assertEqual([(q.args[3],q.args[4]) for q in self.proofs.call_args_list],
                         [(FIRST,FIRST),(LAST+timedelta(days=1),end)])


@unittest.skipUnless(DSN,"isolated PostgreSQL required")
class ProductLinkSQL(unittest.TestCase):
    def test_traffic_group_totals_and_null_metrics_before_paging_in_read_only_sql(self):
        from v6_store import connect
        scope=base.SCOPE
        rows=[]
        def add(group,day,clicks,orders,cost,match="EXACT"):
            rows.append(dict(store_id=scope[0],capture_id=str(day),ad_type="SP",campaign_id="90",group_id=group,
                             query_raw=" Tap ",target_type="keyword",match_type=match,page_no=1,row_no=len(rows)+2,
                             impressions=50,clicks=clicks,cost=cost,orders=orders,sales=0,units=0))
        add("20",FIRST,2,0,2)
        add("20",LAST,3,0,3,"BROAD")
        add("21",FIRST,5,0,10)
        add("21",LAST,1,1,4,"BROAD")    # A second matching target converted.
        add("22",FIRST,5,None,10)
        add("22",LAST,1,0,4)           # Incomplete orders cannot sum to zero.
        add("23",FIRST,None,0,11)
        add("24",FIRST,0,0,10)
        add("25",FIRST,1,0,1)
        add("26",FIRST,1,0,None)
        add("27",FIRST,3,0,20)         # No dated link to this product.
        products=dict(links={(d,"90",str(g)):([A],[A]) for d in (FIRST,LAST) for g in range(20,27)},
                      product=dict(shared="ALL",match_type="EXACT",search_mode="exact",
                                   traffic="CLICKS_NO_ORDERS",include_partial=True,spend_min=0))
        class Fixture:
            def execute(self,sql,args):
                cte="""WITH terms AS (
                    SELECT * FROM jsonb_to_recordset(%(rows)s::jsonb) AS t(
                    store_id text,capture_id text,ad_type text,campaign_id text,group_id text,query_raw text,
                    campaign_name text,group_name text,page_no int,row_no int,impressions bigint,clicks bigint,
                    cost numeric,orders bigint,sales numeric,units bigint,cpc numeric,acos numeric,roas numeric,
                    target_type text,match_type text)), scoped AS"""
                sql=sql.replace("WITH scoped AS",cte).replace("lx_source.term_item","terms")
                return db.execute(sql,dict(args,rows=canonical(rows)))
        def query(**changes):
            args=dict(prefix="fixture",store=scope[0],ids=[str(FIRST),str(LAST)],dates=[FIRST,LAST],
                      limit=1,offset=0,term=None,search=" Tap ")
            return product._listing(Fixture(),dict(args,**changes),products)
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
            db.execute("SET TRANSACTION READ ONLY")
            first,=query()
            item=product._decorate(first[1:],"fixture",scope[2],products["links"])
            self.assertEqual((first[0],item["group_id"],item["metrics"]["cost"],item["metrics"]["clicks"]),
                             (2,"20",5,5))
            self.assertEqual(query(offset=1)[0][3],"25")
            self.assertEqual(query(term=item["term_id"],offset=90)[0][3],"20")
            rejected=digest("fixture:SP:90:21: Tap ")
            self.assertEqual(query(term=rejected)[0][0],0)
            self.assertEqual(query(search="Tap")[0][0],0)
            products["product"].pop("spend_min")
            self.assertEqual(query()[0][0],3)

    def test_scope_in_real_sql_with_positive_and_ambiguous_product_rows(self):
        # Inline synthetic relations let the real membership SQL run without
        # creating tables or loading private capture data.
        from v6_store import connect
        shop,sid,profile=base.SCOPE
        key=proof()["capture_id"]
        cap=dict(store_id=shop,sid=sid,profile_id=profile,capture_id=key,report_day=str(LAST),
                 tool_id="ad_campaign_product_report",status="checked")
        def link(group,asin,**metrics):
            return dict(store_id=shop,capture_id=key,ad_type="SP",campaign_id="90",group_id=group,
                        child_asin=asin,**metrics)
        items=[link("20",A,impressions=1),link("20",A,clicks=2),link("20",None),
               link("20",B,clicks=0,spends="0.00",impressions=0),
               link("21",A),link("22",A,clicks=1),link("22",B,spends="0.03"),
               link("23",None,clicks=1),link("23",A,clicks=1),
               link("24",A,clicks=0,spends="0",impressions=0),
               dict(link("25",A,clicks=1),ad_type="SD"),
               dict(link("26",A,clicks=1),capture_id="wrong"),
               dict(link("27",A,clicks=1),campaign_id="99"),
               link("28",A,spends="0.01"),
               link("29",A,impressions=0,clicks=0,spends="0",sales="99.90"),
               link("29",B,impressions=20,clicks=3,spends="3.60"),
               link("30",A,clicks=1),link("30","",spends="0.01"),
               link("31",A,impressions=1),link("31",None,impressions=0,clicks=0,spends="0"),
               link("32",A,clicks=1),link("32","malformed",impressions=1)]
        native=[dict(store_id=shop,sid=sid,profile_id=profile,scope_id="product",report_date=str(LAST),
                     batch_id=i["capture_id"],source_report="SP_PRODUCT_AD",ad_type=i["ad_type"],
                     campaign_id=i["campaign_id"],ad_group_id=i["group_id"],child_asin=i["child_asin"],
                     impressions=i.get("impressions"),clicks=i.get("clicks"),cost=i.get("spends"),
                     sales=i.get("sales")) for i in items]
        native.extend([dict(native[0],ad_group_id="33",source_report="SD_PRODUCT_AD"),
                       dict(native[0],ad_group_id="34",report_date=str(FIRST)),
                       dict(native[0],ad_group_id="35",scope_id="other")])
        def member(asin,parent):
            return dict(store_id=shop,scope_id=CTX["scope_id"],report_date=str(LAST),batch_id="bound",
                        sid=sid,child_asin=asin,parent_asin=parent,currency_code="USD",source_scope="asin")
        sales=[member(A,PARENT),member(B,None),dict(member(A,None),batch_id="old")]
        day=dict(store_id=shop,scope_id=CTX["scope_id"],release_id=CTX["release_id"],report_date=str(LAST),batch_id="bound")
        tables=[
           ("v6.dwd_ad_product_daily","store_id text,sid bigint,profile_id text,scope_id text,report_date date,"
             "batch_id text,source_report text,ad_type text,campaign_id text,ad_group_id text,child_asin text,"
             "impressions bigint,clicks bigint,cost numeric,sales numeric",native),
           ("lx_source.product_day_item","store_id text,capture_id text,ad_type text,campaign_id text,group_id text,child_asin text,impressions bigint,clicks bigint,spends numeric",items),
           ("lx_source.product_day_batch","store_id text,sid bigint,profile_id text,capture_id text,report_day date,tool_id text,status text",[cap]),
           ("v6.sys_release_day","store_id text,scope_id text,release_id bigint,report_date date,batch_id text",[day]),
           ("v6.dwd_product_performance_daily","store_id text,scope_id text,sid bigint,report_date date,batch_id text,child_asin text,parent_asin text,currency_code text,source_scope text",sales)]
        class Fixture:
            def execute(self,sql,args):
                cte=[]
                for i,(table,cols,_) in enumerate(tables):
                    cte.append(f"r{i} AS (SELECT * FROM jsonb_to_recordset(%s::jsonb) AS k({cols}))")
                    sql=sql.replace(table,f"r{i}")
                sql=sql.replace("WITH refs AS", "WITH "+",".join(cte)+", refs AS")
                return db.execute(sql,(*(canonical(t[2]) for t in tables),*args))
        def read(mcp,**kwargs):
            options=Options(campaign_id="90",**kwargs)
            batch=proof() if mcp else Batch(LAST,product.PRODUCT,"","captured",key,"product")
            return product._links(Fixture(),CTX,profile,options,{LAST:batch},mcp=mcp)
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
            db.execute("SET TRANSACTION READ ONLY")
            for mcp in (False,True):
                with self.subTest(mcp=mcp):
                    self.assertEqual(read(mcp,child_asin=A,parent_asin=PARENT),
                          {(LAST,"90","20"):([A],[A]),(LAST,"90","22"):([A,B],[A]),
                           (LAST,"90","28"):([A],[A]),(LAST,"90","31"):([A],[A])})
                    self.assertEqual(read(mcp,child_asin=A,unassigned=True),{})
                    self.assertEqual(read(mcp,child_asin=B,unassigned=True),
                          {(LAST,"90","22"):([A,B],[B]),(LAST,"90","29"):([B],[B])})
                    self.assertEqual(read(mcp,parent_asin=PARENT,ad_group_id="20"),{(LAST,"90","20"):([A],[A])})
                    self.assertEqual(read(mcp,child_asin=A,ad_group_id="29"),{})
            cap["profile_id"]="wrong"
            for row in native:
                row["profile_id"]="wrong"
            self.assertEqual(read(True,child_asin=A),{})
            self.assertEqual(read(False,child_asin=A),{})
