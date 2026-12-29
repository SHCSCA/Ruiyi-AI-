"""v1.2.1 scoped workflows. All synthetic writes roll back on the W6 Unix-only instance."""
from contextlib import nullcontext
from datetime import date,timedelta
from decimal import Decimal
import json
import os
import psycopg
from types import SimpleNamespace as Obj
from unittest import TestCase,skipUnless
from unittest.mock import patch

from fastapi import HTTPException
from starlette.datastructures import QueryParams
from asin_profiles import Profile,ProfilePatch
from w3_identity import Access,STORE
from w4_access import required,scope
from w4_ads_scope import Session
from w4_ads_terms import terms
from w5_runtime import head
import w8_ads as ads
import w8_batch as batch
import w8_keywords as keywords

P="B000000011"
C="B000000021"
DAY=timedelta(days=1)


def access(pairs,version=1):
    return Access(Obj(username="operator"),frozenset({"keywords:write","profile:write","terms:read","matrix:read"}),
                  1,"CUSTOM_ASIN",frozenset(p for p,c in pairs),False,tuple(pairs),version)


def request(allowed):
    return Obj(query_params=QueryParams(),state=Obj(access=allowed))


class Rules(TestCase):
    def test_permissions(self):
        for suffix,verb,code in [
                ("products/parents/"+P+"/core-keywords","GET","matrix:read"),
                ("products/parents/"+P+"/core-keywords/distribute","POST","keywords:write"),
                ("products/parents/"+P+"/target-acos","POST","profile:write"),
                ("products/"+C+"/core-keywords/monitor","POST","keywords:write"),
                ("ads/top-group","GET","terms:read")]:
            path="/api/v2/"+suffix
            self.assertEqual(required(verb,path),code)
            self.assertIsNone(required("DELETE",path))
            with self.assertRaises(HTTPException) as fail:
                scope(request(None),code)
            self.assertEqual(fail.exception.status_code,403)

    def test_parent_out_of_scope(self):
        allowed=access([(P,C)])
        with patch.object(keywords,"snapshot",return_value=nullcontext((None,{},allowed))):
            with self.assertRaises(HTTPException) as fail:
                keywords.parent_keywords(request(allowed),"B000000012")
        self.assertEqual(fail.exception.status_code,403)

    def test_revisions_and_caps(self):
        original=Profile(rank_keywords=["a","b","c","d","e"],target_acos="11.75")
        for term,expected in [("test","full"),(" A ","unchanged")]:
            after,status=batch.update(original,3,3,ProfilePatch(rank_keywords=[term]),False)
            self.assertEqual((after,status),(original,expected))
        patch_target=ProfilePatch(target_acos="35")
        self.assertEqual(batch.update(original,3,2,patch_target,True),(original,"conflict"))
        self.assertEqual(batch.update(original,3,3,patch_target,False),(original,"unchanged"))
        updated,status=batch.update(original,3,3,patch_target,True)
        self.assertEqual((updated.target_acos,updated.rank_keywords,status),(35,original.rank_keywords,"saved"))
        self.assertEqual(batch.update(Profile(),0,0,patch_target,False)[0].target_acos,35)
        with self.assertRaises(HTTPException):
            batch.validate_children([dict(child_asin=C,revision=0)]*2)

    def test_mixed_selection_fails_before_first_edit(self):
        actor=access([(P,C)])
        body=dict(release_id=102,children=[dict(child_asin=c,revision=0) for c in (C,"B000000022")],
                  keywords=["tap"])
        with patch.object(batch,"connect",return_value=nullcontext(Obj(transaction=nullcontext))), \
             patch.object(batch,"authorize",return_value=actor), \
             patch.object(batch,"approved_write",return_value=dict(release_id=102,scope_version=1)), \
             patch.object(batch.profiles,"_put") as put:
            with self.assertRaises(HTTPException) as fail:
                batch.apply(request(actor),body,P,"distribute")
            self.assertEqual(fail.exception.status_code,403)
            put.assert_not_called()

    def test_rank_winners_and_homepage_crossing(self):
        now=date(2026,12,28)
        a,b=C,"B000000022"
        actor=access([(P,a),(P,b)])
        ctx={"closed_through":now,"release_id":1}
        def trail(n,m):
            return {"tap":{now-i*DAY:dict(day=now-i*DAY,status="ranked",organic=n+50*(i==1),
                    advertising=m,organic_page=2 if i==1 else 1,organic_page_rank=n,
                    ad_page=1,ad_page_rank=m) for i in reversed(range(30))}}
        ranks={a:trail(7,9),b:trail(8,5)}
        rows=[dict(child_asin=c,keywords=["tap"],finish=c) for c in (a,b)]
        db=Obj(execute=lambda *_: [(c,["tap"]) for c in (a,b)])
        with patch.object(keywords,"directory",return_value=rows),patch.object(keywords,"histories",return_value=ranks), \
             patch.object(keywords,"bids",return_value={}),patch.object(keywords,"performance",return_value={}):
            item,=keywords.family(db,ctx,actor,P)["items"]
            self.assertEqual(item["organic"]["child_asin"],a)
            self.assertEqual(item["advertising"]["child_asin"],b)
            self.assertEqual(len(item["children"]),2)
            self.assertEqual(len(item["children"][0]["history"]),30)
            self.assertIsNone(item["children"][0]["history"][-1]["orders"])
            self.assertEqual(len(keywords.moves(db,ctx,actor,[P])),2)
            ranks[a]["tap"][now]["organic_page_rank"]=None
            self.assertEqual([m["child_asin"] for m in keywords.moves(db,ctx,actor,[P])],[b])


@skipUnless(os.getenv("W6_ISOLATED")=="1","private PostgreSQL 18 only")
class Projected(TestCase):
    def setUp(self):
        from test_w8_rank import isolated
        isolated_owner=self.enterContext(isolated("RUIYI_V6_INTEGRATION_DSN","ruiyi"))
        # Only the Unix-only fixture initializer can assume the three mutually isolated roles.
        # Use one rollback-only transaction so fake groups never appear in the browser sample.
        db=self.enterContext(psycopg.connect(isolated_owner.info.dsn,user="postgres",autocommit=True))
        self.assertEqual(db.info.host,isolated_owner.info.host)
        self.enterContext(db.transaction(force_rollback=True))
        self.assertEqual(db.execute("SELECT current_setting('port'),inet_server_addr() IS NULL,"
                        "current_setting('listen_addresses')=''").fetchone(),("58917",True,True))
        db.execute("SET LOCAL ROLE ruiyi")
        self.db=db
        pairs=db.execute("""SELECT r.parent_asin,r.child_asin,m.scope_version
             FROM w5.sys_scope_rule r JOIN w5.publish_manifest m USING(store_id,sid,marketplace,scope_version)
             WHERE r.active AND m.head AND r.store_id=%s ORDER BY 1,2""",(STORE,)).fetchall()
        self.assertEqual(len(pairs),28)
        self.parent,_,version=pairs[0]
        self.actor=access([(p,c) for p,c,_ in pairs if p==self.parent],version)
        self.children=[c for p,c in self.actor.roster]
        self.assertGreaterEqual(len(self.children),2)
        self.release,self.end=db.execute("""SELECT release_id,closed_through FROM w5.publish_manifest
                 WHERE head AND store_id=%s""",(STORE,)).fetchone()

    def test_projected_group_names_and_exclusive_daily_amounts(self):
        db=self.db
        child=self.children[0]
        q="""SELECT store_id,sid,marketplace,pacific_date,batch_id FROM w5.publish_day
              WHERE store_id=%s AND release_id=%s AND domain='ads' AND pacific_date=%s"""
        args=(STORE,self.release,self.end)
        for i in (1,2,3):
            c,g=str(910000+i),str(920000+i)
            owned=self.children[:2] if i==3 else [child]
            header=([self.parent],c,owned,"Campaign "+str(i))
            db.execute("""INSERT INTO w5.dm_campaign_daily(store_id,sid,marketplace,pacific_date,batch_id,
                       data_version,parents,campaign_id,asins,name,placement_complete)
                       SELECT source.*,1,%s,%s,%s,%s,true FROM ("""+q+") source",(*header,*args))
            db.execute("""INSERT INTO w5.dm_ad_group_daily(store_id,sid,marketplace,pacific_date,batch_id,
                data_version,parents,campaign_id,group_id,asins,active_asins,campaign_parents,name,term_state,
                config_complete,negative_complete,spend)
                SELECT source.*,1,%s,%s,%s,%s,%s,%s,%s,'ready',true,true,%s FROM ("""+q+") source",
                ([self.parent],c,g,owned,owned,[self.parent],"Group "+str(i),i,*args))
            db.execute("""INSERT INTO w5.dm_search_term_daily(store_id,sid,marketplace,pacific_date,batch_id,
                data_version,parents,campaign_id,group_id,term,target_id,match_type,target_kind,ordinal,
                spend,clicks,orders,sales)
                SELECT source.*,1,%s,%s,%s,%s,'77','exact','keyword',1,%s,2,
                   ARRAY[0,1,2,3],ARRAY[0,15,20,25] FROM ("""+q+") source",
                ([self.parent],c,g,"W8 Fixture" if i==1 else "w8 fixture",i,*args))
        db.execute("SET LOCAL ROLE ruiyi_web_reader")
        ctx=head(db,self.actor,self.release)
        word="w8 fixture"
        s=Session(db,ctx,self.actor,dict(term=word,mode="compare"),calendar=[self.end])
        s.path="/api/v2/ads/groups/920001/terms"
        output=json.loads(terms(s,"910001","920001").body)["items"]
        self.assertEqual({r["group_name"] for r in output},{"Group 1","Group 2","Group 3"})
        self.assertEqual(output[0]["campaign_name"],"Campaign 3")
        self.assertIsNone(output[0]["child_asin"])
        self.assertEqual(ads.top_group(s)["group_id"],"920003")
        for mode in ("compare_daily","group","daily"):
            s.q.update(mode=mode,term="W8 Fixture" if mode!="compare_daily" else word)
            one,=json.loads(terms(s,"910001","920001").body)["items"]
            self.assertEqual((one["group_name"],one["campaign_name"]),("Group 1","Campaign 1"))
        facts=keywords.performance(db,ctx,{child:[word]})
        self.assertEqual(len(facts),1)
        fact=facts[child,word,self.end]
        self.assertEqual((fact["spend"],fact["clicks"],fact["orders"]),(3,4,2))
        self.assertEqual(fact["acos"],Decimal("10"))
        entry=keywords.family(db,ctx,self.actor,self.parent)
        self.assertEqual({i["child_asin"] for i in entry["children"]},set(self.children))

    def test_batch_write_audit_and_version_invalidation(self):
        db=self.db
        first,second=self.children[:2]
        db.execute("""INSERT INTO v6.dim_asin_profiles(store_id,child_asin,variant_role,rank_keywords,revision)
               VALUES(%s,%s,'NORMAL',ARRAY['old'],1),(%s,%s,'NORMAL',ARRAY['a','b','c','d','e'],1)
               ON CONFLICT(store_id,child_asin) DO UPDATE SET revision=1,rank_keywords=excluded.rank_keywords,
                 target_acos=NULL""",(STORE,first,STORE,second))
        db.execute("SET LOCAL ROLE ruiyi_pc_app")
        version="SELECT data_version FROM w5.preference_version WHERE store_id=%s"
        before=db.execute(version,(STORE,)).fetchone()[0]
        req=request(self.actor)
        body=dict(release_id=self.release,children=[dict(child_asin=c,revision=1) for c in (first,second)])
        with patch.object(batch,"connect",side_effect=lambda:nullcontext(db)), \
             patch.object(batch,"authorize",return_value=self.actor):
            reply=batch.apply(req,dict(body,keywords=["Test"]),self.parent,"distribute")
            self.assertEqual([r["status"] for r in json.loads(reply.body)["items"]],["saved","full"])
            reply=batch.apply(req,dict(body,target_acos="35",overwrite=False),self.parent,"target")
            self.assertEqual([r["status"] for r in json.loads(reply.body)["items"]],["conflict","saved"])
        self.assertEqual(db.execute(version,(STORE,)).fetchone()[0],before+2)
        db.execute("SET LOCAL ROLE ruiyi")
        self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_profile_history WHERE store_id=%s "
                        "AND object_id=ANY(%s)",(STORE,[first,second])).fetchone(),(2,))
        self.assertEqual(db.execute("SELECT count(*) FROM w3.auth_audit WHERE actor='operator' "
                        "AND action IN ('product.distribute','product.target')").fetchone(),(4,))
