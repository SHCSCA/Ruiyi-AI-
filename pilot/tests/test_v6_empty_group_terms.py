"""Offline exact SP empty receipts, with the real group archive and report chain."""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException
import test_v6_group_cutoff as frozen
from test_v6_group_archive import CHILD, CID, DAY, GID, NOW, PROFILE, SCOPE, packet
import v6_ad_routes as ad
import v6_group_archive as archive
import v6_group_review as review
import v6_group_sources as sources
import v6_mcp_terms as terms
import v6_product_terms as products
from v6_campaigns import Options
from v6_metrics import InvalidEvidence
from v6_release import manifest_hash
from v6_store import digest


EMPTY, MISSING = "91","92"
NEXT = DAY+timedelta(days=1)
WORD = "  Mixed Case Term "
LINK = ([CHILD],[CHILD])
EARLY = NOW-timedelta(minutes=1)
METRICS = (20,3,Decimal("3.6001"),1,Decimal("59.49"),2,Decimal("1.20"),Decimal("6.05"),Decimal("16.52"))


class EmptyGroupTerms(TestCase):
    def setUp(self):
        fx = self.fx = frozen.FrozenDates()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.ctx=fx.ctx
        self.ctx.update(published=NOW,closed_through=NEXT)
        self.ctx["batches"][NEXT]=digest("another business day")
        self.ctx["manifest_sha256"]=manifest_hash("preview",SCOPE[0],self.ctx["scope_id"],self.ctx["batches"])
        self.db=SimpleNamespace(info=SimpleNamespace(dbname=terms.DATABASE), execute=self.execute,
                                transaction=fx.db.transaction)
        self.enterContext(patch.object(terms,"bound",return_value=SCOPE))
        self.account=self.enterContext(patch.object(terms,"_period",return_value={}))
        self.enterContext(patch("v6_mcp_product.selected",return_value={}))
        self.enterContext(patch.object(products,"focus_links",side_effect=self.links))
        # These fixtures cover an account roster and only MCP group words.
        self.enterContext(patch.object(ad,"select_batches",return_value={}))
        self.enterContext(patch("v6_native_product.build",return_value=(
            {DAY:dict(capture_id=digest("ad"+str(DAY)),last_seen=NOW)},
            [(DAY,CID,EMPTY,None,None,dict(impressions=1,clicks=1,cost=Decimal("1"),
                                         orders=0,units=0,sales=Decimal("0")))],
            {(DAY,CHILD):[("openapi","4",CID,EMPTY,Decimal("1"))]})))
        self.keys={(DAY,CID,EMPTY)}
        self.queries=[]
        self.listing=[(0,None)]
        self.daily=[]
        self.receipt=self.add(DAY,EMPTY,EARLY,empty=True)

    def add(self,day,gid,at,*,empty=False,cut=frozen.CUT):
        raw,_=packet(day,text=WORD,empty=empty,ad_group_id=gid)
        query=archive.words.parameters(PROFILE,day,1,CID,gid)
        pages,head=archive.words.replay(SCOPE,day,[(at,query,raw)],CID,gid)
        if empty:
            self.assertEqual(head,dict.fromkeys(archive.words.FIELDS))
        rid,=archive.persist(self.fx.case.db,self.ctx,archive.WORDS,(day,CID,gid),pages)
        self.fx.db.stamps[rid]=(cut,len(self.fx.db.stamps)+100)
        return rid

    def links(self,db,ctx,profile,dates,options,**kwargs):
        self.assertEqual(profile,PROFILE)
        links={key:LINK for key in self.keys if key[0] in dates
               and (not options.campaign_id or key[1]==options.campaign_id)
               and (not options.ad_group_id or key[2]==options.ad_group_id)}
        refs={d:ad.Batch(d,ad.PRODUCT,"","captured",batch_id=digest("ad"+str(d)),
                         scope_id=digest("scope"),source="response",rows=1,first_received_at=NOW,
                         received_at=NOW) for d in dates}
        return links,refs,{}

    def execute(self,sql,args=None):
        if sql==terms._SCHEMA:
            return SimpleNamespace(fetchone=lambda:(True,))
        if "SELECT receipt_id,acquired_at" in sql:
            return self.fx.db.execute(sql,args)
        if "FROM aggregated WHERE" in sql or "ROLLUP(report_day)" in sql:
            self.queries.append(args)
            return SimpleNamespace(fetchall=lambda:self.listing if "FROM aggregated WHERE" in sql else self.daily)
        if "SELECT w.day,count(*)" in sql:
            return iter([])
        raise AssertionError("unexpected table or target detail request")

    def read(self,*,group=EMPTY,end=DAY,through=frozen.LATER,filters=None,**kwargs):
        opts=dict(parent_asin=None,child_asin=CHILD,unassigned=False,category="ALL",
                  campaign_id=CID,ad_group_id=group,search_mode="contains",match_type="ALL",shared="ALL")
        return terms.read(self.db,self.ctx,DAY,end,ad_type="SP",campaign_id=CID,group_id=group,
                          through=through,product={**opts,**(filters or {})},**kwargs)

    def test_empty_query_counts_coverage_but_no_traffic_amount_or_target(self):
        data=self.read()
        self.assertEqual((data["status"],data["total"],data["covered_days"],data["items"]),("partial",0,1,[]))
        self.assertEqual(data["product"]["available_days"],1)
        card,=data["days"]
        self.assertEqual((card["day"],card["status"],card["rows"],card["received_at"]),
                         (DAY,"empty",0,EARLY))
        self.assertEqual((card["term_expected_groups"],card["term_received_groups"],card["term_empty_groups"]),
                         (1,1,1))
        self.assertTrue(card["product_incomplete"])
        self.assertEqual(card["term_source"],"group")
        self.assertNotIn(self.receipt,str(data))
        self.assertTrue(self.read(filters={"orders_max":0})["metric_filter_blocked"])
        with self.assertRaises(HTTPException) as absent:
            self.read(evidence_id=data["evidence_id"],term_id=digest("missing"),detail_date=DAY)
        self.assertEqual(absent.exception.status_code,404)
        self.assertFalse(self.queries)

    def test_empty_does_not_grant_group_access_and_account_always_wins(self):
        self.keys.clear()
        with self.assertRaises(HTTPException) as denied:
            self.read()
        self.assertEqual(denied.exception.status_code,403)
        self.assertFalse(self.fx.db.calls)
        self.keys.add((DAY,CID,EMPTY))
        self.account.return_value={DAY:(digest("account"),digest("control"),NOW,0,"empty")}
        result=self.read()
        self.assertNotIn("term_source",result["days"][0])
        self.assertNotIn("term_empty_groups",result["days"][0])
        self.assertEqual((result["days"][0]["received_at"],result["status"]),(NOW,"empty"))
        self.assertFalse(self.fx.db.calls)

    def test_cutoff_does_not_substitute_an_empty_proof_for_a_missing_group(self):
        self.keys.update(((DAY,CID,GID),(DAY,CID,MISSING)))
        before=self.read(group=None,through=frozen.CUT)
        day,=before["days"]
        self.assertEqual((day["status"],day["rows"],day["term_empty_groups"],day["term_received_groups"],
                          day["term_expected_groups"],before["status"]),("empty",0,1,1,3,"partial"))
        after=self.read(group=None)
        card,=after["days"]
        self.assertEqual((card["status"],card["rows"],card["term_empty_groups"],
                          card["term_received_groups"],card["term_expected_groups"],card["received_at"]),
                         ("ready",201,1,2,3,NOW))
        self.assertNotEqual(before["evidence_id"],after["evidence_id"])
        self.assertEqual(self.read(group=None,through=frozen.CUT,evidence_id=before["evidence_id"]),before)
        with self.assertRaises(HTTPException) as stale:
            self.read(group=None,evidence_id=before["evidence_id"])
        self.assertEqual(stale.exception.status_code,409)
        missing=self.read(group=MISSING)
        self.assertEqual((missing["days"][0]["status"],missing["days"][0]["rows"]),("missing",None))

    def test_term_drill_distinguishes_empty_and_missing_siblings_on_a_nonempty_day(self):
        self.keys.update(((DAY,CID,GID),(DAY,CID,MISSING)))
        for gid in (EMPTY,MISSING):
            self.keys.add((NEXT,CID,gid))
            self.add(NEXT,gid,NOW)
            row=("SP",CID,gid,WORD,1,1,NEXT,NEXT,None,None,*METRICS)
            self.listing=[(1,*row,[NEXT],["EXACT"],False)]
            self.daily=[(None,*row),(NEXT,*row)]
            original=self.read(group=None,end=NEXT)
            chosen=original["items"][0]
            data=self.read(group=None,end=NEXT,evidence_id=original["evidence_id"],
                           term_id=chosen["term_id"],detail_date=DAY)
            blank,known=data["items"]
            self.assertIsNone(blank["metrics"])
            self.assertEqual((data["target_total"],data["targets"]),(0,[]))
            self.assertEqual(self.queries[-1]["dates"],[NEXT])
            self.assertEqual(chosen["linked_dates"],[str(NEXT)])
            self.assertEqual(known["metrics"],chosen["metrics"])
            if gid==EMPTY:
                self.assertEqual((blank["status"],blank["source_rows"],blank["term_group_empty"],
                                  blank["term_group_received"],blank["term_group_received_at"],blank["received_at"]),
                                 ("empty",0,True,True,EARLY,NOW))
            else:
                self.assertNotIn("term_group_empty",blank)
                self.assertEqual((blank["status"],blank["source_rows"],blank["term_group_received"],
                                  blank["term_group_received_at"],blank["received_at"]),
                                 ("missing",None,False,None,None))

    def test_only_verified_active_group_days_gain_the_empty_review_hint(self):
        self.keys.add((DAY,CID,MISSING))
        opts=Options(profile_id=PROFILE,ad_type="SP",campaign_id=CID,child_asin=CHILD)
        items=[dict(campaign_id=CID,ad_group_id=g,configuration_only=False) for g in (EMPTY,MISSING)]
        grouped={(CID,g):[(DAY,dict(clicks=2))] for g in (EMPTY,MISSING)}
        def hints(at):
            return [i["review"] for i in review.attach(self.db,self.ctx,PROFILE,[DAY],opts,items,grouped,
                                                      {DAY:dict(row_count=2)},through=at)]
        one,two=hints(frozen.CUT)
        self.assertEqual(one["term_dates"],one["empty_term_dates"])
        self.assertEqual(one["empty_term_dates"],[str(DAY)])
        self.assertEqual(two["term_dates"],[])
        self.assertNotIn("empty_term_dates",two)
        early=hints(frozen.CUT-frozen.TICK)[0]
        self.assertNotIn("empty_term_dates",early)
        self.assertFalse(early["term_dates"])
        grouped[CID,EMPTY]=[(DAY,dict(clicks=0))]
        idle=hints(frozen.CUT)[0]
        self.assertFalse(idle["linked_dates"] or idle["term_dates"])

    def test_compare_excludes_empty_group_from_sums_and_breakdown(self):
        proof=self.read()["evidence_id"]
        result=self.read(compare_group=True,evidence_id=proof)["comparison"]
        entry,=result["days"]
        self.assertEqual(entry["product"]["source"],"openapi")
        self.assertEqual(entry["terms"],dict(status="empty",source="group",rows=0,values=None,received_at=EARLY))
        self.assertTrue(all(v is None for v in entry["difference"].values()))
        self.assertTrue(all(r["comparable_days"]==0 and r["terms"] is None for r in result["summary"].values()))
        with self.assertRaises(HTTPException) as failure:
            self.read(compare_group=True,evidence_id=proof,attribution_date=DAY)
        self.assertEqual(failure.exception.status_code,409)

    def test_empty_shape_cannot_be_supplied_by_a_hold_or_a_numeric_total(self):
        rec=archive._read(self.db,self.ctx,archive.WORDS,[DAY],CID,EMPTY)[DAY,CID,EMPTY]
        self.assertTrue(sources.empty_words(rec))
        for fake in (SimpleNamespace(rows=[]),archive.Record(rec.pages,{},rec.ids),
                     archive.Record(rec.pages,rec.totals,()),archive.Record(rec.pages*2,rec.totals,rec.ids*2)):
            with self.assertRaises(InvalidEvidence):
                sources.empty_words(fake)
