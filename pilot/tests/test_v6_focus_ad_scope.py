"""Restricted advertising queries. Synthetic two-day release, no credentials."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

import v6_ad_routes as ad
import v6_brand_routes as brand
import v6_campaigns as campaigns
import v6_focus as focus
import v6_lingxing_pg as pg
import v6_mcp_product as product
import v6_mcp_product_routes as promo
import v6_mcp_terms as terms
import v6_product_terms as linked
from v6_metrics import InvalidEvidence,PERFORMANCE,bounds
from v6_release import product_scope
from v6_store import digest


PARENT,OTHER,*_=sorted(focus.PARENTS)
CHILD=sorted(focus.members(PARENT))[0]
OUTSIDE="B0ZZZZZZZZ"
FIRST=date(2026,12,11)
LAST=FIRST+timedelta(days=1)
DATES=[FIRST,LAST]
SHOP,SID,PROFILE=SCOPE=("GOTONOVO-US",50,"7778")
CID,GID="11","22"
CTX=dict(store_id=SHOP,sid=SID,scope_id=product_scope(SID),stage="preview",first=FIRST,last=LAST,
         release_id=60,published=bounds(LAST)[1]+timedelta(minutes=2),
         batches={d:digest(str(d)) for d in DATES})
FOCUSED=dict(CTX,release_kind="focus",scope_id=focus.data_scope(SID),release_id=focus.MIN_RELEASE)


def source(day,kind="missing"):
    return ad.Batch(day,ad.PRODUCT,"",kind,batch_id=digest(str(day)),scope_id="scope",source="response")


def seal(day):
    at=bounds(day)[1]+timedelta(seconds=1)
    return dict(capture_id=digest("cap"+str(day)),first_seen=at,last_seen=at,manifest_sha256=digest("m"+str(day)),
                row_count=22,active_rows=10)


class Restricted(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(pg,"bound",return_value=SCOPE))
        self.db=MagicMock()
        self.db.info.dbname="ruiyi"
        self.inventory=self.enterContext(patch.object(linked,"select_batches",return_value={
            (d,ad.PRODUCT,""):source(d) for d in DATES}))
        self.reports=self.enterContext(patch.object(product,"selected",return_value={d:seal(d) for d in DATES}))
        self.proof=[(d,CID,GID,True,[CHILD],[CHILD]) for d in DATES]
        self.db.execute.return_value=self.proof

    def denied(self,func,*args,**kwargs):
        with self.assertRaises(HTTPException) as err:
            func(*args,**kwargs)
        self.assertEqual(err.exception.status_code,403)

    def group(self,**kwargs):
        fields=dict(profile=PROFILE,campaign_id=CID,group_id=GID,first=FIRST,last=LAST,ad_type="SP")
        return campaigns.require_focus_group(self.db,CTX,**{**fields,**kwargs})

    def test_scope_must_match_the_release_kind_even_for_a_bound_profile(self):
        current=FOCUSED
        self.assertEqual(campaigns._focus_profile(self.db,current,None),PROFILE)
        self.assertEqual(campaigns._focus_profile(self.db,CTX,PROFILE),PROFILE)
        for ctx in (dict(current,scope_id=CTX["scope_id"]),dict(CTX,scope_id=current["scope_id"]),
                    dict(current,stage="verified"),dict(CTX,release_kind="unrecognized")):
            self.denied(campaigns.require_focus_group,self.db,ctx,PROFILE,CID,GID,FIRST,LAST)
        self.db.execute.assert_not_called()

    def test_focus_group_relationships_keep_unknown_ads_until_exclusivity_proof(self):
        ctx=FOCUSED
        self.inventory.return_value={(d,ad.PRODUCT,""):source(d,"captured") for d in DATES}
        self.assertEqual(campaigns.require_focus_group(self.db,ctx,PROFILE,CID,GID,FIRST,LAST),PROFILE)
        sql,args=self.db.execute.call_args.args
        for name in ("v6.focus_release_day","v6.focus_batch"):
            self.assertIn("LEFT JOIN "+name,sql)
        self.assertIn("LEFT JOIN LATERAL (SELECT * FROM v6.focus_product_daily f",sql)
        self.assertIn("f.batch_id=r.batch_id AND f.report_date=r.report_date",sql)
        self.assertIn("JOIN v6.dwd_ad_product_daily",sql)
        self.assertIn("JOIN lx_source.product_day_item",sql)
        self.assertIn("bool_and((d.valid AND b.batch_id IS NOT NULL",sql)
        self.assertIn("r.report_date=d.day",sql)
        self.assertIn("p.report_date=r.report_date",sql)
        self.assertIn(f"b.endpoint='{PERFORMANCE}' AND b.source_kind IN ('response','extracted','lingxing_openapi')",sql)
        self.assertNotIn("b.source_kind='lingxing_mcp' OR b.source_kind='lingxing_openapi'",sql)
        self.assertIn("b.endpoint='query_product_performance_asin_lists' AND b.source_kind='lingxing_mcp'",sql)
        self.assertEqual((args["release"],args["scope"]),(ctx["release_id"],ctx["scope_id"]))
        for child in (None,OUTSIDE):
            self.db.execute.return_value=[self.proof[0],(LAST,CID,GID,False,[CHILD,child],[CHILD])]
            self.denied(campaigns.require_focus_group,self.db,ctx,PROFILE,CID,GID,FIRST,LAST)

    def test_focus_members_use_the_pinned_day_not_a_previous_batch(self):
        ctx=FOCUSED
        opts=campaigns.Options(parent_asin=PARENT,child_asin=CHILD)
        first=(FIRST,CHILD,PARENT,ctx["batches"][FIRST],Decimal("1.10"),bounds(FIRST)[1],True)
        last=(LAST,CHILD,PARENT,ctx["batches"][LAST],Decimal("2.20"),bounds(LAST)[1],True)
        self.db.execute.return_value=[first,last]
        _,prices=promo._members(self.db,ctx,opts,FIRST,LAST)
        self.assertEqual(prices[LAST,CHILD],(ctx["batches"][LAST],bounds(LAST)[1],Decimal("2.20")))
        sql,args=self.db.execute.call_args.args
        self.assertIn("FROM v6.focus_release_day r JOIN LATERAL (SELECT * FROM v6.focus_product_daily f",sql)
        self.assertIn("f.batch_id=r.batch_id AND f.report_date=r.report_date",sql)
        self.assertIn("LEFT JOIN v6.focus_batch b",sql)
        self.assertIn(focus.product_test(ctx,"b"),sql)
        self.assertEqual(sql.count("%s"),len(args))
        self.assertIn(focus.SQL_FOCUS("p"),sql)
        for bad in ((*last[:3],first[3],*last[4:]),(*last[:-1],False),(*last[:5],CTX["published"]+timedelta(seconds=1),True)):
            self.db.execute.return_value=[first,bad]
            with self.assertRaises(InvalidEvidence):
                promo._members(self.db,ctx,opts,FIRST,LAST)

    def test_annual_members_use_checked_days_before_child_expansion(self):
        ctx=FOCUSED
        self.db.execute.return_value=[]
        promo._members(self.db,ctx,campaigns.Options(parent_asin=PARENT),LAST-timedelta(days=364),LAST)
        sql,args=self.db.execute.call_args.args
        self.assertIn("WITH checked AS MATERIALIZED",sql)
        self.assertIn("FROM v6.focus_release_day r LEFT JOIN v6.focus_batch b",sql)
        self.assertIn("FROM checked r JOIN LATERAL (SELECT * FROM v6.focus_product_daily f",sql)
        self.assertIn("f.batch_id=r.batch_id AND f.report_date=r.report_date",sql)
        self.assertIn(focus.product_test(ctx,"b"),sql)
        self.assertIn(focus.SQL_FOCUS("p"),sql)
        self.assertIn("p.sid=r.sid AND r.received_at=p.captured_at",sql)
        self.assertEqual(sql.count("%s"),len(args))

    def test_focus_directory_uses_product_views_only_for_daily_membership(self):
        import test_v6_campaigns as fixture
        ctx=FOCUSED
        opts=campaigns.Options(profile_id=PROFILE,parent_asin=PARENT,child_asin=CHILD,ad_type="SP")
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[]
        sources={(PROFILE,50,""):replace(fixture.source(50,PROFILE),page_times=(bounds(LAST)[0],))}
        with patch.object(campaigns,"select_batches",return_value={
                (d,ad.PRODUCT,""):source(d,"captured") for d in DATES}):
            campaigns._report_rows(db,ctx,[PROFILE],opts,FIRST,LAST)
        campaigns._parents(db,ctx,sources,FIRST,LAST,opts)
        campaigns.snapshots(db,ctx,opts,endpoint_ids={50})
        ad.select_batches(db,ctx,FIRST,LAST,PROFILE,[ad.PRODUCT])
        sales,parents,ads,reports=(call.args for call in db.execute.call_args_list)
        self.assertIn("JOIN v6.dwd_ad_product_daily",sales[0])
        self.assertIn("pinned_members AS MATERIALIZED",sales[0])
        self.assertIn("r.report_date IN (SELECT day FROM selected)",sales[0])
        self.assertIn("p.report_date=d.report_date AND p.child_asin=d.child_asin",sales[0])
        self.assertIn("d.scope_id=x.scope",sales[0])
        self.assertIn("p.report_date=r.report_date",sales[0])
        self.assertIn([LAST],parents[1])
        for sql,args in (sales,parents):
            self.assertEqual(sql.count("%s"),len(args))
            for name in ("v6.focus_release_day","v6.focus_product_daily","v6.focus_batch"):
                self.assertIn(name,sql)
            self.assertIn(ctx["scope_id"],args)
            self.assertIn(ctx["published"],args)
            self.assertIn(focus.product_test(ctx,"pb"),sql)
            self.assertNotIn("v6.sys_batch",sql)
        for sql,args in (ads,reports):
            self.assertIn("FROM v6.sys_batch",sql)
            self.assertNotIn("v6.focus_batch",sql)
            self.assertIn(ctx["published"],args)
            self.assertNotIn(ctx["scope_id"],args)

    def test_reject_unbounded_or_unpaired_product_before_connecting(self):
        for parent,child,unassigned in ((None,None,False),(OTHER,CHILD,False),(PARENT,OUTSIDE,False),
                                        (OUTSIDE,None,False),(None,CHILD,True)):
            opts=campaigns.Options(child_asin=child,parent_asin=parent,unassigned=unassigned)
            self.denied(campaigns._respond,"groups",opts)
            self.denied(promo._read,self.db,CTX,DATES,"campaigns",opts,1,10,None,None)
            self.denied(linked.prepare,self.db,CTX,PROFILE,DATES,dict(child_asin=child,parent_asin=parent,
                        unassigned=unassigned),"SP")
        self.denied(brand._read,self.db,CTX,DATES,campaigns.Options(child_asin=CHILD),1,20,None,None)
        self.denied(terms.terms,None,SHOP,FIRST,LAST,release_id=60)
        self.db.execute.assert_not_called()

    def test_group_requires_every_day_and_all_rows_including_unknown_and_idle_ads(self):
        self.assertEqual(self.group(),PROFILE)
        sql,args=self.db.execute.call_args.args
        self.assertIn(focus.SQL_FOCUS("p"),sql)
        self.assertIn("bool_and",sql)
        self.assertIn("LEFT JOIN v6.dwd_product_performance_daily",sql)
        self.assertIn("p.child_asin=d.child_asin",sql)
        self.assertIn("p.report_date=r.report_date",sql)
        self.assertIn("b.received_at=p.captured_at",sql)
        self.assertIn("b.verified_at<=%(cutoff)s",sql)
        self.assertIn("i.impressions>0",sql)
        self.assertNotIn("AND (i.impressions>0",sql.split("JOIN lx_source.product_day_item")[1])
        self.assertEqual((args["campaign"],args["grp"],args["profile"]),(CID,GID,PROFILE))
        for rows in ([],self.proof[:1],[self.proof[0],(LAST,CID,GID,False,[CHILD],[CHILD])],
                     [self.proof[0],(LAST,CID,GID,True,[CHILD,OUTSIDE],[CHILD])],
                     [self.proof[0],(LAST,CID,GID,True,[CHILD,None],[CHILD])],
                     [self.proof[0],(LAST,CID,GID,True,[CHILD],None)]):
            self.db.execute.return_value=rows
            self.denied(self.group)

    def test_product_browse_bounds_candidates_without_discarding_unknown_or_idle_siblings(self):
        for child,expected in [(None,sorted(focus.members(PARENT))),(CHILD,[CHILD])]:
            opts=campaigns.Options(ad_type="SP",parent_asin=PARENT,child_asin=child)
            self.db.execute.return_value=[self.proof[0],(LAST,CID,GID,False,[CHILD,OUTSIDE],[CHILD])]
            missing=set()
            chosen,_,_=linked.focus_links(self.db,FOCUSED,PROFILE,DATES,opts,blocked_days=missing)
            self.assertEqual(list(chosen),[(FIRST,CID,GID)])
            self.assertEqual(missing,{LAST})
            sql,args=self.db.execute.call_args.args
            self.assertEqual(args["requested"],expected)
            self.assertIn("SELECT DISTINCT day,cid,gid FROM product_ads",sql)
            self.assertIn("SELECT a.* FROM product_ads a JOIN candidate",sql)
            self.assertIn("FROM relevant_ads d",sql)
            self.assertIn("LEFT JOIN daily_roster p",sql)
            self.assertIn("LEFT JOIN verified_batches b",sql)
            self.assertIn("bool_and((d.valid",sql)
            self.assertIn("f.batch_id=r.batch_id AND f.report_date=r.report_date",sql)
            self.assertNotIn("requested",sql.split("relevant_ads AS MATERIALIZED")[1])
            self.assertIn("requested",args)
            scoped=replace(opts,campaign_id=CID,ad_group_id=GID)
            self.assertEqual(linked.focus_links(self.db,FOCUSED,PROFILE,DATES,scoped,campaign_wide=True)[0],{})
            self.assertNotIn("candidate AS MATERIALIZED",self.db.execute.call_args.args[0])

    def test_foreign_profile_group_campaign_and_channel_cannot_escape_scope(self):
        for changed in (dict(profile="1"),dict(group_id=None),dict(campaign_id=None),dict(ad_type="SB"),
                        dict(ad_type="ALL"),dict(first=FIRST-timedelta(days=1))):
            self.denied(self.group,**changed)
        self.db.execute.assert_not_called()
        self.denied(self.group,group_id="88")
        self.denied(self.group,campaign_id="89")
        self.reports.side_effect=InvalidEvidence("product_manifest_invalid")
        self.denied(self.group)

    def test_same_group_without_current_product_cannot_open_product_timeline(self):
        product=dict(parent_asin=PARENT,child_asin=CHILD,category="faucet")
        self.assertEqual(self.group(product=product),PROFILE)
        sql,args=self.db.execute.call_args.args
        self.assertEqual((args["child_asin"],args["parent_asin"],args["category"]),(CHILD,PARENT,"faucet"))
        self.assertIn("p.child_asin=%(child_asin)s",sql)
        self.assertIn("p.parent_asin=%(parent_asin)s",sql)
        self.db.execute.return_value=[self.proof[0],(LAST,CID,GID,True,[CHILD],None)]
        self.denied(self.group,product=product)

    def test_campaign_wide_requires_all_siblings_and_does_not_union_costs(self):
        self.inventory.return_value={(d,ad.PRODUCT,""):source(d,"captured") for d in DATES}
        self.db.execute.return_value=[*self.proof,(LAST,CID,"45",False,[OUTSIDE],None)]
        self.denied(self.group,campaign_wide=True)
        sql,params=self.db.execute.call_args.args
        self.assertIn("UNION ALL",sql)
        self.assertNotIn("grp",params)
        self.assertNotIn("sum(",sql.lower())
        self.assertNotIn('"preferred":true',params["mcp"])
        self.db.execute.return_value=self.proof
        self.assertEqual(self.group(campaign_wide=True),PROFILE)
        self.inventory.return_value={(d,ad.PRODUCT,""):source(d,"conflict") for d in DATES}
        self.denied(self.group)

    def test_campaign_actions_and_group_terms_must_pass_the_same_authorization(self):
        q=ad.Scope(FIRST,LAST,PROFILE,CID,GID,SHOP,60)
        with patch.object(campaigns,"require_focus_group",side_effect=HTTPException(403)) as guard:
            for mode,expected in (("group",True),("terms",False),("term-days",False),
                                  ("timeline",True),("daypart",True),("negatives",True)):
                self.denied(ad._read,self.db,CTX,mode,q)
                self.assertEqual(guard.call_args.kwargs["campaign_wide"],expected)
            self.denied(ad._read,self.db,CTX,"archive-plan",q)
            self.denied(ad._read,self.db,CTX,"timeline",q,include_campaign=False)
            self.assertFalse(guard.call_args.kwargs["campaign_wide"])

    def test_independent_daily_rows_keep_only_the_valid_product_pair(self):
        opts=campaigns.Options(parent_asin=PARENT,child_asin=CHILD)
        self.db.execute.return_value=[(FIRST,CHILD,PARENT,CTX["batches"][FIRST],Decimal(2),bounds(FIRST)[1],True)]
        members,prices=promo._members(self.db,CTX,opts,FIRST,LAST)
        self.assertEqual(members,{(FIRST,CHILD):PARENT})
        self.assertEqual(prices[FIRST,CHILD][-1],2)
        self.assertIn(focus.SQL_FOCUS("p"),self.db.execute.call_args.args[0])
        self.db.execute.return_value=[(FIRST,CHILD,OTHER,CTX["batches"][FIRST],Decimal(3),bounds(FIRST)[1],True)]
        with self.assertRaises(InvalidEvidence):
            promo._members(self.db,CTX,replace(opts,parent_asin=None),FIRST,LAST)

    def test_sp_forged_campaign_id_is_not_treated_as_unfiltered_product(self):
        with patch.object(promo,"bound",return_value=SCOPE),patch.object(promo,"_selected",return_value={}), \
                patch.object(promo,"_members",return_value=({},{})), \
                patch.object(promo,"_configurations",return_value=({},{})):
            opts=campaigns.Options(parent_asin=PARENT,campaign_id="91",ad_group_id="92")
            self.denied(promo._read,self.db,CTX,DATES,"groups",opts,1,10,None,None)

    def test_product_term_cardinality_and_detail_only_follow_qualified_days(self):
        selected={d:(digest(str(d)),"sig",bounds(d)[1],4100,"ready") for d in DATES}
        self.db.execute.return_value=[(FIRST,1)]
        links={(FIRST,CID,GID):([CHILD],[CHILD])}
        scoped=terms._focus_counts(self.db,SHOP,selected,links)
        self.assertEqual(scoped[FIRST][3:],(1,"ready"))
        self.assertEqual(scoped[LAST][3:],(0,"empty"))
        term=dict(term_id="shown",campaign_id=CID,group_id=GID,linked_dates=[str(FIRST)],
                  source_rows=1,metrics=dict(cost=Decimal("1")))
        daily=dict(items=[dict(day=FIRST,source_rows=1,metrics=term["metrics"]),
                          dict(day=LAST,source_rows=0,metrics=None)])
        products=dict(product=dict(child_asin=CHILD,parent_asin=PARENT,unassigned=False,
                       category="ALL",search_mode="contains"),refs={d:source(d,"captured") for d in DATES},
                      links=links)
        result=dict(days=[dict(day=d) for d in DATES],status="ready",ad_type="SP")
        params=dict(prefix="prefix",limit=20,offset=0,dates=DATES,ids=[selected[d][0] for d in DATES])
        with patch.object(linked,"_listing",return_value=[(1,"mock")]), \
                patch.object(linked,"_decorate",return_value=term), \
                patch.object(terms,"_details",return_value=daily) as details:
            linked.lookup(self.db,result,params,scoped,PROFILE,"shown",LAST,products)
            query,allowed=details.call_args.args[2:4]
            self.assertEqual((query["dates"],query["ids"]),([FIRST],[selected[FIRST][0]]))
            self.assertEqual(set(allowed),{FIRST})

    def test_directory_discloses_no_sibling_budget_group_or_out_of_scope_marker(self):
        import test_v6_campaigns as fixture
        opts=campaigns.Options(parent_asin=PARENT,child_asin=CHILD,ad_type="SP")
        sources={(PROFILE,i,""):fixture.source(i,PROFILE) for i in (48,49,50)}
        entities=[(PROFILE,"SP",48,CID,"",dict(name="name "+OUTSIDE,daily_budget=999999)),
                  (PROFILE,"SP",49,CID,GID,dict(name="group",default_bid=8888)),
                  (PROFILE,"SP",49,CID,"999",dict(name="other group"))]
        sales=[(PROFILE,CID,GID,CHILD,"sku",PARENT,[FIRST],1,20,3,Decimal(2),1,1,8)]
        report=[fixture.receipt(d,profile=PROFILE) for d in DATES]
        with patch.object(campaigns,"current",return_value=CTX),patch.object(campaigns,"snapshots",return_value=sources), \
             patch.object(campaigns,"_entities",return_value=entities),patch.object(campaigns,"_parents",return_value={}), \
             patch.object(campaigns,"_report_rows",return_value=(sales,[],report)), \
             patch.object(campaigns,"_combined_counts",side_effect=AssertionError("unscoped target lookup")):
            data=campaigns.directory(self.db,"campaigns",opts)
            self.assertEqual(data["items"][0]["ad_group_count"],1)
            self.assertEqual(data["items"][0]["metrics"]["spend"],2)
            self.assertIsNone(data["items"][0]["snapshot"]["budget"]["amount"])
            self.assertTrue(all(r.get("records") is None for r in data["coverage"]["settings"]))
            for forbidden in (OUTSIDE,"other group","999999","8888"):
                self.assertNotIn(forbidden,str(data))
            self.denied(campaigns.directory,self.db,"groups",replace(opts,campaign_id="8383"))
