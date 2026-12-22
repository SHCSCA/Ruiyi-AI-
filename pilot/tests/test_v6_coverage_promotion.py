"""One product, account SP pages and exact child originals. Entirely offline."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import MagicMock, call, patch

import v6_ad_routes as ads
from test_v6_mcp_product import DAY as TODAY, NOW, SCOPE, make, row
from test_v6_mcp_product_routes import conversion, fact, identity, partial, pending, priced, seal
import v6_coverage_promotion as coverage
import v6_native_product as native
import v6_focus as focus
import v6_focus_sp_receipt as exact
from v6_campaigns import Options
from v6_metrics import InvalidEvidence, bounds
from v6_release import days, manifest_hash
from v6_store import canonical, digest


SHOP, SID, PROFILE = SCOPE
CHILD = row()["asin"]
PARENT = next(p for p in focus.PARENTS if CHILD in focus.members(p))
FAMILY = sorted(focus.members(PARENT))
SIBLING = next(c for c in FAMILY if c!=CHILD)
OTHER = next(p for p in focus.PARENTS if p!=PARENT)
DAY = timedelta(days=1)
OLD = TODAY-5*DAY
OPTIONS = Options(ad_type="SP",profile_id=PROFILE,parent_asin=PARENT,child_asin=CHILD)
CTX = dict(store_id=SHOP,sid=SID,scope_id=focus.data_scope(SID),release_id=focus.MIN_RELEASE+5,
           stage="preview",release_kind="focus",first=TODAY-365*DAY,last=TODAY,
           closed_through=TODAY-DAY,published=NOW,product_received_at=NOW,
           batches={d:digest(str(d)) for d in days(TODAY-365*DAY,TODAY)})
CTX["manifest_sha256"]=manifest_hash("preview",SHOP,CTX["scope_id"],CTX["batches"])
THROUGH = NOW+timedelta(minutes=2)


class Daily(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.side_effect=self.execute
        self.account={}
        self.native={}
        self.projected=[]
        self.amounts={}
        self.ads=[]
        self.receipts=[]
        self.members=[CHILD]
        self.membership_ok=True
        self.child_requests=[]
        self.independent=self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.bound=self.enterContext(patch.object(coverage,"bound",return_value=SCOPE))
        self.enterContext(patch.object(native,"bound",return_value=SCOPE))
        self.enterContext(patch.object(exact,"bound",return_value=SCOPE))
        self.selection=self.enterContext(patch.object(coverage.sp,"_selected",
            side_effect=lambda db,ctx,p,first,last:{k:v for k,v in self.account.items() if first<=k<=last}))
        self.native_select=self.enterContext(patch.object(ads,"select_batches",side_effect=self.batches))

    def batches(self,db,ctx,start,end,profile,endpoints):
        self.assertIs(db,self.db)
        self.assertIs(ctx,CTX)
        self.assertEqual((profile,endpoints),(PROFILE,[ads.PRODUCT]))
        return {(d,ads.PRODUCT,""):self.native.get(d,ads.Batch(d,ads.PRODUCT,"")) for d in days(start,end)}

    def primary(self,d=OLD,n=1,**overrides):
        stamp=bounds(d)[0 if d==TODAY else 1]+timedelta(seconds=1)
        ref=ads.Batch(d,ads.PRODUCT,"","captured" if n else "empty",digest("batch"+str(d)),
            digest("scope"),stamp,"fixture","response","intraday_as_of_release" if d==TODAY else None,n,stamp)
        self.native[d]=replace(ref,**overrides)
        return self.native[d]

    def promotion(self,d,child=CHILD,cost="3.60",ad="501",sku="sku",valid=True):
        ref=self.native[d]
        return (d,ref.batch_id,ref.scope_id,child,"100","200",ad,sku,ref.received_at,
                5,1,D(cost),0,D(0),0,"5","1",cost,"0","0","0",None,None,valid)

    def execute(self,sql,args):
        if "JOIN v6.dwd_ad_product_daily" in sql:
            self.assertEqual(args[4:7],SCOPE)
            self.assertIn("d.source_report='SP_PRODUCT_AD'",sql)
            self.assertIn("d.ad_type='SP'",sql)
            self.assertIn("(d.report_date,d.batch_id,d.scope_id,d.child_asin)",sql)
            self.assertIn("=(p.day,p.bid,p.scope,p.child)",sql)
            self.assertEqual(set(zip(*args[:3])),{(d,self.native[d].batch_id,self.native[d].scope_id)
                                                 for d in args[0]})
            self.assertEqual(set(args[3]),set(self.members))
            return self.projected
        if "p.ads_sp_cost" in sql:
            self.assertIn("v6.focus_release_day",sql)
            self.assertIn("v6.focus_product_daily",sql)
            self.assertEqual(args[:5],(NOW,CTX["release_id"],SHOP,CTX["scope_id"],SID))
            first,last=args[5:7]
            return [(d,c,PARENT,CTX["batches"][d],self.amounts.get((d,c),D(0)),
                     NOW if d==TODAY else bounds(d)[1],self.membership_ok)
                    for d in days(first,last) for c in self.members]
        if "JOIN lx_source.product_day_item" in sql:
            pairs=set(zip(*args[:2],strict=True))
            return [v for v in self.ads if (v[0],v[3]) in pairs]
        if "JOIN lx_source.receipt r" in sql:
            self.assertIn("r.received_at<=%s",sql)
            pairs=set(zip(*args[:2],strict=True))
            self.child_requests.append((pairs,args[-1]))
            return [v for v,seen in self.receipts if v[:2] in pairs and seen<=args[-1]]
        self.fail("unexpected SQL")

    def original(self,d,*,seen=NOW):
        # Use the actual historical parser, query, receipt hash and replay path.
        raw=make([row()])[0]
        args=exact.source.parameters(PROFILE,d,1,CHILD)
        pages,_=exact.source.replay(SCOPE,d,[(NOW,args,raw)],CHILD,D("1.23"))
        attrs,=exact._attributes(SCOPE,d,PARENT,CHILD,CTX["batches"][d],pages)
        sha=digest(raw)
        rid=digest(canonical([SHOP,"lingxing-mcp",exact.AD_PRODUCT,sha,attrs]))
        self.receipts.append(((str(d),CHILD,rid,NOW,sha,attrs,raw,True),seen))

    def read(self,dates,options=OPTIONS,through=THROUGH):
        return coverage.daily(self.db,CTX,SCOPE,dates,options,through=through)

    def test_missing_no_match_empty_identity_only_and_live_are_distinct(self):
        missing,none,empty,waiting,intraday=days(TODAY-4*DAY,TODAY)
        self.amounts.update({(d,CHILD):D("2.00") for d in (missing,none,waiting,intraday)})
        self.account.update({none:seal(none,2),empty:seal(empty,0),
                             waiting:pending(waiting,identity(child=CHILD),identity("2",child=SIBLING)),
                             intraday:partial(intraday,priced(cost="2.00",child=CHILD),conversion(child=SIBLING))})
        self.ads.append(fact(none,child=SIBLING))
        response=self.read(days(missing,intraday))
        self.assertEqual([(c["source"],c["status"],c["rows"],c["positive_missing"]) for c in response.values()],
            [(None,"missing",None,1),("account","no_record",0,1),("account","empty",0,0),
             ("account","pending",1,1),("account","intraday",1,0)])
        for d in (missing,none,empty,waiting):
            self.assertEqual((response[d]["compared"],response[d]["comparable_cost"],response[d]["report_cost"]),
                             (0,None,None))
        self.assertIsNone(response[missing]["received_at"])
        self.assertEqual(response[empty]["product_cost"],D(0))
        self.assertEqual(response[TODAY]["report_cost"],D("2.00"))
        self.assertEqual(self.child_requests,[({(str(missing),CHILD)},THROUGH)])

    def test_partial_parent_keeps_all_children_and_opposing_differences(self):
        self.members=FAMILY
        third,fourth=sorted(set(FAMILY)-{CHILD,SIBLING})[:2]
        self.amounts.update({(OLD,CHILD):D("1.000000000000000001"),
                             (OLD,SIBLING):D("1.999999999999999999"),
                             (OLD,third):D("8.39"),(OLD,fourth):D("0.01")})
        self.account[OLD]=seal(OLD,6)
        for n,(c,amount) in enumerate([(CHILD,"0.95"),(CHILD,"0.05"),(SIBLING,"2"),
                                        (third,"0.37"),(third,None)],2):
            self.ads.append(fact(OLD,n,c,metrics=(1,1,D(amount) if amount else None,1,D("2"),1,None,None,None)))
        item=self.read([OLD],replace(OPTIONS,child_asin=None))[OLD]
        self.assertEqual(item["children"],len(FAMILY))
        self.assertEqual((item["status"],item["rows"],item["compared"],item["different"],
                          item["positive_missing"]),("ready",5,2,2,2))
        self.assertEqual((item["product_cost"],item["comparable_cost"],item["report_cost"]),
                         (D("11.40"),D(3),D(3)))
        self.assertTrue(all(type(item[k]) is D for k in ("product_cost","comparable_cost","report_cost")))
        self.assertFalse(self.child_requests)

    def test_targeted_cutoff_omits_later_receipt_and_never_overrides_account(self):
        self.amounts[OLD,CHILD]=D("1.23")
        self.original(OLD,seen=THROUGH)
        self.assertEqual(self.read([OLD],through=NOW)[OLD]["status"],"missing")
        value=self.read([OLD],replace(OPTIONS,parent_asin=None))[OLD]
        self.assertEqual(value,dict(source="targeted",received_at=NOW,status="ready",rows=1,
            children=1,compared=1,different=0,positive_missing=0,product_cost=D("1.23"),
            comparable_cost=D("1.23"),report_cost=D("1.23")))
        self.members=FAMILY
        self.amounts[OLD,SIBLING]=D("5")
        self.amounts[OLD,CHILD]=D("1.24")
        partial_row=self.read([OLD],replace(OPTIONS,child_asin=None))[OLD]
        self.assertEqual((partial_row["children"],partial_row["compared"],partial_row["different"],
                          partial_row["positive_missing"]),(len(FAMILY),1,1,1))
        self.assertEqual((partial_row["product_cost"],partial_row["comparable_cost"],partial_row["report_cost"]),
                         (D("6.24"),D("1.24"),D("1.23")))
        self.members=[CHILD]
        self.account[OLD]=seal(OLD,1)
        self.ads.append(fact(OLD,child=CHILD))
        self.child_requests.clear()
        result=self.read([OLD])[OLD]
        self.assertEqual((result["source"],result["report_cost"],result["different"]),("account",D("3.60"),1))
        self.assertFalse(self.child_requests)

    def test_real_zero_is_comparable_but_absent_product_amount_is_not(self):
        self.account[OLD]=seal(OLD,1)
        self.ads.append(fact(OLD,child=CHILD,metrics=(0,0,D(0),0,D(0),0,None,None,None)))
        zero=self.read([OLD])[OLD]
        self.assertEqual((zero["compared"],zero["report_cost"],zero["positive_missing"]),(1,D(0),0))
        self.amounts[OLD,CHILD]=None
        unknown=self.read([OLD])[OLD]
        self.assertEqual((unknown["product_cost"],unknown["compared"],unknown["report_cost"]),(None,0,None))

    def test_annual_scope_and_boundaries(self):
        dates=days(TODAY-365*DAY,TODAY-DAY)
        data=self.read(dates)
        self.assertEqual(list(data),dates)
        self.selection.assert_called_once_with(self.db,CTX,PROFILE,dates[0],dates[-1])
        self.assertTrue(all(r["status"]=="missing" and r["rows"] is None for r in data.values()))
        self.db.execute.reset_mock()
        for opts in (dict(parent_asin=None,child_asin=None),dict(parent_asin=OTHER),dict(child_asin="B999999999"),
                     dict(ad_type="ALL"),dict(profile_id="12"),dict(store_id="wrong"),dict(unassigned=True),
                     dict(campaign_id="1"),dict(ad_group_id="2"),dict(release_id=99),dict(category="unknown")):
            with self.subTest(opts=opts),self.assertRaises(InvalidEvidence):
                self.read([OLD],replace(OPTIONS,**opts))
        for broken in ([],[OLD,OLD],[OLD,OLD+2*DAY],[OLD,TODAY],dates+[TODAY]):
            with self.assertRaises(InvalidEvidence):
                self.read(broken)
        with self.assertRaises(InvalidEvidence):
            self.read([OLD],through=NOW.replace(tzinfo=None))
        self.bound.return_value=(SHOP,SID,"wrong")
        with self.assertRaises(InvalidEvidence):
            self.read([OLD])
        self.db.execute.assert_not_called()

    def test_missing_member_future_or_repeated_detail_and_corrupt_receipts_fail(self):
        with self.assertRaises(InvalidEvidence):
            self.read([OLD],replace(OPTIONS,child_asin=None))
        self.membership_ok=False
        with self.assertRaises(InvalidEvidence):
            self.read([OLD])
        self.membership_ok=True
        self.account[OLD]=seal(OLD,2)
        self.ads.extend([fact(OLD,child=CHILD)]*2)
        with self.assertRaises(InvalidEvidence):
            self.read([OLD])
        self.ads.clear()
        self.account[OLD].update(first_seen=THROUGH,last_seen=THROUGH)
        with self.assertRaises(InvalidEvidence):
            self.read([OLD],through=NOW)
        self.account.clear()
        self.amounts[OLD,CHILD]=D("1.23")
        self.original(OLD)
        metadata,seen=self.receipts[0]
        self.receipts[0]=((*metadata[:6],metadata[6]+b"tampered",True),seen)
        with self.assertRaises(InvalidEvidence):
            self.read([OLD])

    def test_native_original_wins_over_corrupt_or_newer_mcp_even_when_empty(self):
        ready,none,empty,live_empty=OLD,OLD+DAY,OLD+2*DAY,TODAY
        for d in (ready,none,empty,live_empty):
            self.amounts[d,CHILD]=D("4.00")
            self.account[d]={"corrupt":True}
            self.primary(d,0 if d in (empty,live_empty) else 1)
        self.projected=[self.promotion(ready)]
        data=self.read([ready,none,empty])
        self.assertEqual([(r["source"],r["status"],r["rows"],r["positive_missing"])
                         for r in data.values()],[("openapi","ready",1,0),("openapi","no_record",0,1),
                                                 ("openapi","empty",0,1)])
        self.assertEqual(data[ready]["different"],1)
        self.assertEqual((data[ready]["product_cost"],data[ready]["report_cost"]),(D("4"),D("3.60")))
        self.assertEqual(data[ready]["received_at"],self.native[ready].received_at)
        self.assertIsNone(data[none]["report_cost"])
        self.assertIsNone(data[empty]["report_cost"])
        self.projected=[]
        latest=self.read([live_empty])[live_empty]
        self.assertEqual((latest["source"],latest["status"],latest["rows"]),("openapi","intraday",0))
        self.selection.assert_not_called()
        self.assertFalse(self.child_requests)

    def test_native_parent_includes_only_actual_pairs_and_keeps_cancelling_deltas(self):
        self.members=FAMILY
        third=next(c for c in FAMILY if c not in (CHILD,SIBLING))
        self.amounts.update({(OLD,CHILD):D("1.01"),(OLD,SIBLING):D("2.99"),(OLD,third):D("10")})
        self.primary(n=4)
        self.projected=[self.promotion(OLD,CHILD,"0.6"),self.promotion(OLD,CHILD,"0.4",sku="SKU-B"),
                        self.promotion(OLD,SIBLING,"3.00",ad="502")]
        item=self.read([OLD],replace(OPTIONS,child_asin=None))[OLD]
        self.assertEqual((item["source"],item["rows"],item["children"],item["compared"],item["different"],
                          item["positive_missing"]),("openapi",3,len(FAMILY),2,2,1))
        self.assertEqual((item["product_cost"],item["comparable_cost"],item["report_cost"]),(D(14),D(4),D(4)))

    def test_native_days_partition_secondary_reads_and_never_add_targeted_siblings(self):
        a,b,c,d,e=days(OLD,OLD+4*DAY)
        for date in (a,b,c,d,e):
            self.amounts[date,CHILD]=D("1.23")
        self.primary(a,source="extracted")
        self.account[a]=seal(a,1)
        self.primary(b)
        self.account[b]={"invalid":True}
        self.primary(c,state="intraday_only",reason="post_close_recapture_required")
        self.original(c)
        self.primary(d)
        self.account[e]=seal(e,1)
        self.ads=[fact(a),fact(e)]
        self.projected=[self.promotion(b),self.promotion(d)]
        result=self.read([a,b,c,d,e])
        self.assertEqual([r["source"] for r in result.values()],
                         ["account","openapi","targeted","openapi","account"])
        self.assertEqual(self.selection.call_args_list,[call(self.db,CTX,PROFILE,day,day) for day in (a,c,e)])
        self.assertEqual(self.child_requests,[({(str(c),CHILD)},THROUGH)])

    def test_live_original_and_partial_or_ambiguous_native_rejections(self):
        self.primary(TODAY)
        self.projected=[self.promotion(TODAY,cost="0")]
        item=self.read([TODAY])[TODAY]
        self.assertEqual((item["status"],item["compared"],item["report_cost"]),("intraday",1,D(0)))
        self.account[TODAY]=seal(TODAY,1,live=True)
        for override in (dict(state="conflict"),dict(state="unprojected"),dict(rows=0),
                         dict(first_received_at=None),dict(received_at=THROUGH),
                         dict(reason=None),dict(batch_id="tampered"),dict(scope_id="foreign")):
            self.primary(TODAY,**override)
            with self.subTest(fields=list(override)),self.assertRaises(InvalidEvidence):
                self.read([TODAY])
        self.primary(TODAY,n=2)
        row=self.promotion(TODAY)
        for bad in ([row,row],[self.promotion(TODAY,valid=False)],[self.promotion(TODAY,child=SIBLING)],
                    [(*row[:17],"2.22",*row[18:])],[(TODAY,digest("different"),*row[2:])]):
            self.projected=bad
            with self.assertRaises(InvalidEvidence):
                self.read([TODAY])
        self.selection.assert_not_called()
