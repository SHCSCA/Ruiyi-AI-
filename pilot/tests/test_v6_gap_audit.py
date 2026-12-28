"""Synthetic original bytes only. No live reader, PG connection or credentials."""
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal as D
import gzip
import hashlib
import json
import unittest
from unittest.mock import Mock, patch

import v6_gap_audit as a
from test_v6_mcp_product import NOW,DAY,SCOPE,make,row,reader
from test_v6_mcp_brand import sample,payload
from v6_data_routes import public
from v6_metrics import InvalidEvidence
from v6_release import product_scope
from v6_store import digest


GAP=DAY-timedelta(days=4)
CHILD="B0QA000014"
OTHER="B987654321"
PRODUCT=dict(ads_sp_cost=D("2.46"),shared_ads_sb_cost=D("2.50"),shared_ads_sbv_cost=D("2.50"))
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",scope_id=product_scope(SCOPE[1]),
         release_id=52,published=NOW-timedelta(days=1),first=GAP,last=GAP,
         closed_through=GAP,batches={GAP:digest("immutable")})


class Rows(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


class Evidence:
    def __init__(self,is_brand,day=GAP,*,empty=False):
        module=a.brand if is_brand else a.sp
        self.tool=a.brand.CAMPAIGN if is_brand else a.sp.AD_PRODUCT
        recovered=(DAY-day).days>2
        if is_brand:
            data=payload([] if empty else [sample(),sample(2,ad_group_creative_type=["PRODUCT_COLLECTION"])])
        else:
            data=make([] if empty else [row(),row(2)])
        pages,header=module.collect(SCOPE,day,reader(data),lambda:NOW,_recovery=recovered)
        (at,q,raw,rows),=pages
        body=gzip.compress(raw,mtime=0)
        zsha=hashlib.sha256(body).digest()
        sha=digest(raw)
        typed=digest("stored projection")
        self.page=[1,len(rows),at,q,body,zsha,sha,typed]
        key=a.sp._identity(SCOPE,day,[[a.sp._instant(at),q,sha]],self.tool)
        manifest=a.sp._manifest(SCOPE,day,key,[[1,len(rows),zsha.hex(),typed]],header,self.tool)
        self.entry=dict(capture_id=key,first_seen=at,last_seen=at,row_count=len(rows),manifest_sha256=manifest)
        self.meta=[recovered,NOW+timedelta(seconds=1),header,1]
        self.items=[(SCOPE[0],key,1,num,*r) for num,r in enumerate(rows,2)]

    def execute(self,sql,args):
        if "_day_batch" in sql:
            return Rows([self.meta])
        if "_day_page" in sql:
            return Rows([self.page])
        if "_day_item" in sql:
            return Rows(self.items)
        raise AssertionError("unexpected query")


def spend(child,cost):
    return a.sp._line(SCOPE,GAP,row(asin=child,spends=str(cost)))


class GapAudit(unittest.TestCase):
    def test_normal_and_recovered_replay_use_original_clock_even_a_year_later(self):
        for day in (GAP,DAY-timedelta(days=2),DAY):
            for is_brand in (False,True):
                with self.subTest(day=day,is_brand=is_brand):
                    db=Evidence(is_brand,day)
                    info,rows=a._replay(db,SCOPE,day,db.entry,NOW+timedelta(days=400),is_brand=is_brand)
                    self.assertEqual(info["recovered"],day==GAP)
                    self.assertEqual((len(rows),info["pages"]),(2,1))
                    self.assertEqual(info["status"],"intraday" if day==DAY else "ready")

    def test_unselected_and_sealed_empty_are_not_zero_dollar_evidence(self):
        day=DAY-timedelta(days=2)
        for is_brand in (False,True):
            db=Evidence(is_brand,day,empty=True)
            for entry,state,count in ((None,"missing",None),(db.entry,"empty",0)):
                info,rows=a._replay(db,SCOPE,day,entry,NOW+timedelta(minutes=1),is_brand=is_brand)
                self.assertEqual((info["status"],info["rows"],rows),(state,count,[]))
        self.assertEqual(a._compare(D(0),[])["status"],"no_rows")
        self.assertEqual(a._compare(D(0),[D(0)])["status"],"matched")

    def test_bad_archive_time_or_projection_never_reaches_cost_comparison(self):
        for is_brand in (False,True):
            for issue in ("body","compressed","sha","totals","projection","ordinal","manifest",
                          "recovered","future","query","page"):
                with self.subTest(is_brand=is_brand,issue=issue):
                    db=Evidence(is_brand)
                    if issue=="body": db.page[4]=db.page[4][:-1]
                    if issue=="compressed":
                        db.page[4]=b"not gzip"
                        db.page[5]=hashlib.sha256(db.page[4]).digest()
                    if issue=="sha": db.page[6]=digest("altered")
                    if issue=="totals": db.meta[2]["spends"]=D("9")
                    if issue=="projection":
                        item=list(db.items[0])
                        item[-7]=D("1.2299")
                        db.items[0]=tuple(item)
                    if issue=="ordinal": db.items.reverse()
                    if issue=="manifest": db.entry["manifest_sha256"]=digest("wrong")
                    if issue=="recovered": db.meta[0]=False
                    if issue=="future": db.meta[1]=NOW+timedelta(hours=1)
                    if issue=="query":
                        db.page[3]=dict(db.page[3],report_date=f"{DAY} - {DAY}")
                        # Rehash so only the exact query replay can detect the bad date.
                        db.entry["capture_id"]=a.sp._identity(SCOPE,GAP,
                            [[a.sp._instant(NOW),db.page[3],db.page[6]]],db.tool)
                    if issue=="page": db.page[0]=2
                    with self.assertRaises(InvalidEvidence):
                        a._replay(db,SCOPE,GAP,db.entry,NOW+timedelta(minutes=1),is_brand=is_brand)

    def test_sp_children_do_not_cancel_or_infer_a_row_from_zero(self):
        products={CHILD:D("3"),OTHER:D("2")}
        rows=[spend(CHILD,1),spend(CHILD,1),spend(OTHER,3)]
        self.assertEqual(a._compare(D("5"),[r[-7] for r in rows])["status"],"matched")
        diff=a._children(products,rows)
        self.assertEqual((diff["status"],diff["different"],diff["compared_absolute_delta"]),("different",2,2))
        missing=a._children({CHILD:D("2")},[spend(OTHER,2)])
        self.assertEqual((missing["status"],missing["missing_product"],missing["missing_ad"]),("incomplete",1,1))
        zero=a._children({CHILD:D(0),"B000000003":D(0)},[spend(OTHER,0),spend(CHILD,0),spend(None,0)])
        self.assertEqual([zero[k] for k in ("zero_both","zero_without_product","zero_without_ad",
                                            "unassigned_zero_rows","assessed")],[1,1,1,1,0])
        self.assertNotEqual(zero["status"],"matched")
        self.assertEqual(a._children({CHILD:None},[spend(CHILD,1)])["status"],"incomplete")

    def test_unassigned_or_unclassified_spend_must_not_net_to_zero(self):
        children=a._children({CHILD:D(1)},[spend(CHILD,1),spend(None,1),spend(None,-1)])
        self.assertEqual((children["status"],children["unassigned_spent_rows"]),("incomplete",2))
        brands=[a.brand._project(SCOPE,GAP,sample(i+1,ad_group_creative_type=[kind],spends=cost))
                for i,(kind,cost) in enumerate([("VIDEO","2.50"),("PRODUCT_COLLECTION","2.50"),
                                                 ("BRAND_VIDEO","1"),("BRAND_VIDEO","-1")])]
        costs=a._costs(PRODUCT,[],brands)
        self.assertEqual(costs["SB+SBV"]["status"],"matched")
        for kind in ("SB","SBV"):
            self.assertEqual(costs[kind]["status"],"unsplit")
            self.assertIsNone(costs[kind]["difference"])

    def test_snapshot_pinned_release_and_output_are_aggregate_only(self):
        reports={True:Evidence(True),False:Evidence(False)}
        db=Mock()
        def execute(sql,args=None):
            if "clock_timestamp" in sql:
                return Rows([(NOW+timedelta(minutes=1),)])
            if "FROM v6.dwd_product" in sql:
                self.assertEqual(args[-1],CTX["batches"][GAP])
                return Rows([(CHILD,D("2.46"))])
            return reports["brand_day" in sql].execute(sql,args)
        db.execute.side_effect=execute
        with patch.object(a,"snapshot",return_value=nullcontext()) as snap, \
                patch.object(a,"current",return_value=CTX),patch.object(a,"bound",return_value=SCOPE), \
                patch.object(a,"_products",return_value=(CTX["published"],PRODUCT)), \
                patch.object(a.sp,"selected",return_value={GAP:reports[False].entry}), \
                patch.object(a.brand,"selected",return_value={GAP:reports[True].entry}):
            result=a.audit(db,CTX,SCOPE,GAP,GAP)
            snap.assert_called_once_with(db)
            self.assertEqual((result["version"],result["status"]),(52,"matched"))
            self.assertEqual(result["days"][0]["sp_children"]["matched"],1)
            output=json.dumps(public(result))
            for private in (CHILD,SCOPE[0],SCOPE[2],CTX["batches"][GAP],reports[True].entry["capture_id"]):
                self.assertNotIn(private,output)
            with self.assertRaises(InvalidEvidence):
                a.audit(db,dict(CTX,batches={GAP:digest("other")}),SCOPE,GAP,GAP)
            with self.assertRaises(InvalidEvidence):
                a.audit(db,CTX,(*SCOPE[:2],"77"),GAP,GAP)

    def test_reject_unbounded_or_reversed_dates_before_database(self):
        with patch.object(a,"snapshot") as snap:
            for offset in (-1,7):
                with self.assertRaisesRegex(InvalidEvidence,"audit_date_range"):
                    a.audit(None,CTX,SCOPE,GAP,GAP+timedelta(days=offset))
            snap.assert_not_called()
