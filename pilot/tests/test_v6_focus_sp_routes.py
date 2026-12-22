"""In-process SP product drill tests. All target receipts and cursors are synthetic."""
from datetime import timedelta
from decimal import Decimal as D
import json
from unittest import TestCase
from unittest.mock import Mock,patch

from fastapi import HTTPException

import test_v6_mcp_product as wire
import test_v6_mcp_product_routes as fixture
import v6_ad_routes as ad
import v6_campaigns as campaigns
import v6_focus as focus
import v6_focus_sp as target
import v6_focus_sp_receipt as archive
import v6_lingxing_pg as pg
import v6_mcp_product as product
import v6_product_terms as terms
from v6_metrics import bounds
from v6_store import canonical,digest


SHOP,SID,PROFILE=SCOPE=wire.SCOPE
DAY=wire.DAY-timedelta(days=4)
NEXT=DAY+timedelta(days=1)
PARENT="B0QA000018"
CHILD="B0QA000014"
CID="93000000000013"
GROUP="82"


def line(child=CHILD,*,ad_id=1,campaign=CID,group=GROUP,cost="1.23",waiting=False):
    item=wire.row(ad_id,asin=child,campaign_id=campaign,ad_group_id=group,spends=cost)
    if waiting:
        item.update(impressions=0,clicks=0,spends="0",sales=None,orders=None,ad_units=None,
                    cpc="0",acos="0",roas="0")
    return item


class TargetedProducts(TestCase):
    def setUp(self):
        case=self.case=fixture.ProductEvidence()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.addCleanup(case.client.close)
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(pg,"bound",return_value=SCOPE))
        self.enterContext(patch.object(archive,"bound",return_value=SCOPE))
        self.enterContext(patch.object(archive,"Reader",side_effect=AssertionError("no collection")))
        case.binding.return_value=SCOPE
        case.ctx.update(store_id=SHOP,sid=SID,first=DAY,last=NEXT,closed_through=NEXT,
                        stage="preview",release_kind="focus",scope_id=focus.data_scope(SID),
                        release_id=focus.MIN_RELEASE,published=bounds(NEXT)[1]+timedelta(minutes=30),
                        batches={d:digest("products/"+str(d)) for d in (DAY,NEXT)})
        self.candidates={}
        self.prices={}
        self.queries=[]
        self.clock=wire.NOW+timedelta(seconds=1)
        case.selected.clear()
        case.facts=[]
        original=case.db.execute.side_effect
        def execute(sql,args=None):
            if sql=="SELECT transaction_timestamp()":
                return Mock(fetchone=lambda:(self.clock,))
            if "FROM v6.focus_release_day" in sql:
                self.assertIn("v6.focus_product_daily",sql)
                self.assertIn("v6.focus_batch",sql)
                self.assertEqual(args[1:5],(case.ctx["release_id"],SHOP,case.ctx["scope_id"],SID))
                return [(day,child,p,case.ctx["batches"][day],self.prices.get((day,child),D(0)),
                         bounds(day)[1],True)
                        for day in (DAY,NEXT) if args[5]<=day<=args[6]
                        for p in sorted(focus.PARENTS) if "p.parent_asin=%s" not in sql or p in args[9:]
                        for child in sorted(focus.members(p)) if "p.child_asin=%s" not in sql or child in args[9:]]
            if "JOIN lx_source.receipt r" in sql:
                self.assertEqual(args[2:6],(SHOP,"lingxing-mcp",archive.AD_PRODUCT,archive.KIND))
                if len(args)==7:
                    self.assertIn("AND r.received_at<=%s",sql)
                keys=set(zip(args[0],args[1]))
                self.queries.append(keys)
                return [r for k,records in self.candidates.items() if k in keys for r in records
                        if len(args)==6 or r[3]<=args[6]]
            return original(sql,args)
        case.db.execute.side_effect=execute

    def store(self,child=CHILD,*,day=DAY,lines=None,expected="1.23",shift=0):
        parent,=[p for p in focus.PARENTS if child in focus.members(p)]
        lines=[line(child)] if lines is None else lines
        at=wire.NOW+timedelta(seconds=shift)
        response=json.loads(wire.make(lines)[0])
        header=response["data"]["data"][0]
        for field in ("impressions","clicks","spends","sales","orders","ad_units"):
            total=sum(D(x[field]) for x in lines if x[field] is not None)
            header[field]=str(total) if field in ("spends","sales") else int(total)
        raw=canonical(response).encode()
        params=target.parameters(PROFILE,day,1,child)
        pages=[(at,params,raw,[])]
        metadata,=archive._attributes(SCOPE,day,parent,child,self.case.ctx["batches"][day],pages)
        sha=digest(raw)
        receipt=digest(canonical([SHOP,"lingxing-mcp",archive.AD_PRODUCT,sha,metadata]))
        self.candidates[str(day),child]=[(str(day),child,receipt,at,sha,metadata,raw,True)]
        self.prices[day,child]=D(expected)
        return receipt

    def request(self,**changes):
        options=dict(store_id=SHOP,start_date=str(DAY),end_date=str(DAY),release_id=self.case.ctx["release_id"],
                     child_asin=None if changes.get("parent_asin") else CHILD)
        return self.case.request(**{**options,**changes})

    def read(self,**changes):
        reply=self.request(**changes)
        self.assertEqual(reply.status_code,200,reply.text[:160])
        self.assertEqual(reply.headers["cache-control"],"no-store")
        return reply.json()

    def test_filtered_pages_export_and_drill_hold_their_own_target_receipt_cutoff(self):
        import csv,io
        self.store(lines=[line(ad_id=i,campaign=str(100+i),group=str(200+i),cost=str(i)) for i in range(1,25)],
                   expected="300")
        self.prices[NEXT,CHILD]=D("2.00")
        control=dict(page_size=5,end_date=str(NEXT),order_by="cost_asc",min_cost="3.00",amount_basis="observed")
        result=self.read(**control,targeted_as_of="latest")
        self.assertEqual((result["total"],result["unfiltered_total"]),(22,24))
        self.assertEqual(D(result["selection_totals"]["cost"]),D(297))
        self.assertEqual(result["days"][0]["spend_check"]["report_cost"],"300")
        proof={k:result[k] for k in ("selection_id","targeted_as_of","evidence_id")}
        self.store(day=NEXT,shift=3,lines=[line(ad_id=5,campaign="105",group="205",cost="2.00")],expected="2.00")
        self.clock+=timedelta(seconds=5)
        second=self.read(**control,**proof,page=2)
        self.assertEqual(second["days"],result["days"])
        self.assertEqual(second["items"][0]["campaign_id"],"108")
        detail=self.read(**control,**proof,page=2,detail_id=second["items"][0]["id"])
        self.assertEqual(detail["items"][0]["days"][1]["status"],"missing")
        download=self.request(**control,**proof,export="csv")
        self.assertEqual(download.status_code,200)
        records=list(csv.DictReader(io.StringIO(download.content.decode("utf-8-sig"))))
        self.assertEqual([r["活动 ID"] for r in records],[str(100+i) for i in range(3,25)])
        self.assertEqual([D(r["花费 USD"]) for r in records],list(range(3,25)))
        new=self.read(**control,targeted_as_of="latest")
        self.assertNotEqual(new["evidence_id"],result["evidence_id"])
        self.assertEqual(D(new["selection_totals"]["cost"]),D(299))
        for changes,code in ((dict(min_cost="4"),409),(dict(order_by="cost_desc"),409),
                             (dict(targeted_as_of=new["targeted_as_of"]),409),
                             (dict(targeted_as_of="latest"),422),(dict(selection_id=None),422),
                             (dict(selection_id="0"*64),409),(dict(page=2),422)):
            reply=self.request(**{**control,**proof,"export":"csv",**changes})
            self.assertEqual(reply.status_code,code)
            self.assertNotIn("text/csv",reply.headers["content-type"])

    def test_group_name_finds_whole_campaign_without_carrying_campaign_filter_into_group(self):
        self.store(lines=[dict(line(ad_id=1,group="701",cost="7.00"),ad_group_name="ceiling"),
                          dict(line(ad_id=2,group="702",cost="4.00"),ad_group_name="fixture"),
                          line(ad_id=3,campaign="88",group="703",cost="3.00")],expected="14.00")
        campaign=self.read(keyword="ceiling",min_cost="10",targeted_as_of="latest")
        self.assertEqual(campaign["total"],1)
        self.assertEqual(campaign["items"][0]["metrics"]["cost"],"11.00")
        self.assertEqual(campaign["days"][0]["spend_check"]["report_cost"],"14.00")
        group_query=dict(level="groups",campaign_id=CID,**{k:campaign[k] for k in ("targeted_as_of","evidence_id")})
        groups=self.read(**group_query)
        self.assertEqual(groups["total"],2)
        one=self.read(**group_query,keyword="fixture")
        self.assertEqual(one["items"][0]["metrics"]["cost"],"4.00")
        self.assertEqual(one["days"][0]["spend_check"]["report_cost"],"14.00")
        self.assertEqual(self.request(**group_query,selection_id=campaign["selection_id"]).status_code,409)

    def test_incomplete_parent_subtotal_has_only_exactly_paired_child_days(self):
        self.store()
        second,third=sorted(focus.members(PARENT)-{CHILD})[:2]
        self.store(second,lines=[line(second,ad_id=2,cost="2.00")],expected="2.25")
        self.prices[DAY,third]=D("4.00")
        data=self.read(parent_asin=PARENT)
        day,=data["days"]
        self.assertEqual(day["spend_check"]["product_cost"],"7.48")
        self.assertIsNone(day["spend_check"]["report_cost"])
        self.assertIsNone(day["spend_check"]["difference"])
        self.assertEqual(day["sibling_check"],dict(product_cost="3.48",report_cost="3.23",difference="0.25"))
        self.assertNotIn("sibling_check",self.read()["days"][0])

    def test_child_day_replays_actual_envelope_and_never_authorizes_a_group(self):
        receipt=self.store()
        result=self.read(end_date=str(NEXT))
        self.assertEqual((result["status"],result["covered_days"],result["closed_days"]),("partial",1,1))
        active,gap=result["days"]
        self.assertEqual((active["targeted_children"],active["source_rows"],active["status"]),(1,1,"ready"))
        self.assertEqual((gap["status"],gap["source_rows"],gap["spend_check"]["product_cost"]),("missing",None,"0"))
        self.assertIsNone(gap["spend_check"]["report_cost"])
        self.assertEqual(active["spend_check"]["status"],"matched")
        self.assertEqual(result["items"][0]["metrics"]["cost"],"1.23")
        self.assertEqual(self.queries,[{(str(DAY),CHILD)}])
        self.assertFalse(self.case.selected)
        self.assertNotIn(receipt,str(result))
        self.assertNotIn(PROFILE,str(result))
        groups=self.read(end_date=str(NEXT),level="groups",campaign_id=CID,evidence_id=result["evidence_id"])
        self.assertEqual(groups["items"][0]["ad_group_id"],GROUP)
        self.assertEqual(groups["days"],result["days"])
        self.assertEqual(self.request(level="groups",campaign_id="77").status_code,403)
        self.assertEqual(self.request(level="groups",campaign_id=CID,ad_group_id="999").status_code,403)
        # Even when it exposes a product-level group row, the targeted
        # receipt is never an exclusive roster for terms/logs or a campaign.
        refs={(DAY,ad.PRODUCT,""):ad.Batch(DAY,ad.PRODUCT,"","missing")}
        with patch.object(terms,"select_batches",return_value=refs),patch.object(product,"selected",return_value={}), \
             patch.object(archive,"supplement",side_effect=AssertionError("not ownership evidence")):
            for wide in (False,True):
                with self.assertRaises(HTTPException) as denied:
                    campaigns.require_focus_group(self.case.db,self.case.ctx,PROFILE,CID,GROUP,DAY,DAY,
                                                  ad_type="SP",campaign_wide=wide)
                self.assertEqual(denied.exception.status_code,403)

    def test_all_four_parent_denominators_include_siblings_without_positive_spend(self):
        for parent,n in (("B0QA000018",8),("B0QA000032",10),("B0QA000031",3),("B0QA000029",7)):
            child=sorted(focus.members(parent))[0]
            self.store(child)
            data=self.read(parent_asin=parent)
            self.assertEqual((data["covered_days"],data["closed_days"],data["status"]),(1,0,"partial"))
            day,=data["days"]
            self.assertEqual((day["targeted_children"],day["partial_report"]),(1,False))
            check=day["spend_check"]
            self.assertEqual((check["children"],check["compared_children"],check["status"]),(n,1,"incomplete"))
            self.assertEqual((check["product_cost"],check["report_cost"],check["difference"]),("1.23",None,None))
            self.assertEqual(self.queries[-1],{(str(DAY),child)})
            row,=data["items"]
            self.assertEqual((row["source_rows"],row["metrics"]["cost"]),(1,"1.23"))
            child_result=self.read(child_asin=child,parent_asin=parent)
            self.assertEqual((child_result["status"],child_result["closed_days"]),("ready",1))
            self.assertNotEqual(child_result["evidence_id"],data["evidence_id"])
            self.assertEqual(self.request(child_asin=child,evidence_id=data["evidence_id"]).status_code,409)
            detail=self.read(parent_asin=parent,evidence_id=data["evidence_id"],detail_id=row["id"])
            self.assertEqual(detail["items"][0]["days"][0]["targeted_children"],1)
            self.assertNotIn("spend_check",detail["items"][0]["days"][0])

    def test_opposite_differences_never_cancel_and_same_ad_identity_cannot_repeat(self):
        parent="B0QA000031"
        children=sorted(focus.members(parent))
        for i,(child,cost) in enumerate(zip(children,("1.22","1.24","1.23"),strict=True),1):
            self.store(child,lines=[line(child,ad_id=i,cost=cost)],shift=i)
        data=self.read(parent_asin=parent)
        day,=data["days"]
        self.assertEqual((data["status"],data["closed_days"],day["targeted_children"]),("ready",1,3))
        self.assertEqual(day["spend_check"]["different_children"],2)
        self.assertEqual(day["spend_check"]["status"],"different")
        self.assertEqual(D(day["spend_check"]["difference"]),0)
        self.assertEqual(data["items"][0]["metrics"]["cost"],"3.69")
        self.store(children[-1],lines=[line(children[-1],ad_id=1)])
        self.assertEqual(self.request(parent_asin=parent).status_code,503)

    def test_account_source_wins_including_empty_pending_and_partial_receipts(self):
        self.store()
        self.case.facts=[fixture.fact(DAY,child=CHILD)]
        for entry,status,cost in (
            (fixture.seal(DAY,1),"ready","3.60"),(fixture.seal(DAY,0),"empty",None),
            (fixture.pending(DAY,fixture.identity(child=CHILD)),"pending",None),
            (fixture.partial(DAY,fixture.priced(child=CHILD),fixture.conversion(child=CHILD)),"intraday","3.60")):
            self.case.selected[DAY]=entry
            result=self.read()
            day,=result["days"]
            self.assertEqual(day["status"],status)
            self.assertNotIn("targeted_children",day)
            if cost:
                self.assertEqual(result["items"][0]["metrics"]["cost"],cost)
            self.assertFalse(self.queries)
            self.assertIs(self.case.selected[DAY],entry)

    def test_mixed_window_uses_only_the_missing_date_and_same_ad_may_recur_next_day(self):
        self.store()
        self.store(day=NEXT)
        self.case.selected[DAY]=fixture.seal(DAY,1)
        self.case.facts=[fixture.fact(DAY,child=CHILD,cid=CID,gid=GROUP)]
        self.prices[DAY,CHILD]=D("3.60")
        data=self.read(end_date=str(NEXT))
        self.assertEqual(self.queries,[{(str(NEXT),CHILD)}])
        self.assertEqual(set(self.case.selected),{DAY})
        self.assertEqual((data["covered_days"],data["matched_days"],data["closed_days"]),(2,2,2))
        self.assertEqual([d.get("targeted_children") for d in data["days"]],[None,1])
        row,=data["items"]
        self.assertEqual((row["observed_days"],row["source_rows"],row["metrics"]["cost"]),(2,2,"4.83"))
        detail=self.read(end_date=str(NEXT),detail_id=row["id"],evidence_id=data["evidence_id"])
        self.assertEqual([d["metrics"]["cost"] for d in detail["items"][0]["days"]],["3.60","1.23"])

    def test_nonpositive_or_unreported_product_cost_cannot_initiate_a_targeted_lookup(self):
        self.store()
        for amount in (None,D(0)):
            self.prices[DAY,CHILD]=amount
            data=self.read()
            self.assertEqual((data["status"],data["covered_days"],data["total"]),("unavailable",0,0))
            self.assertEqual(data["days"][0]["spend_check"]["status"],"missing")
            self.assertNotIn("targeted_children",data["days"][0])
        self.assertFalse(self.queries)
        self.assertEqual(self.request(parent_asin="B0QA000031",child_asin=CHILD).status_code,403)
        self.assertEqual(self.request(profile_id="12223").status_code,403)
        self.assertEqual(self.request(child_asin="B0ZZZZZZZZ").status_code,403)
        self.assertFalse(self.queries)

    def test_pagination_drill_receipt_and_release_are_locked(self):
        items=[line(),line(ad_id=2,campaign="123456"),line(ad_id=3,campaign="1234567")]
        opts=dict(page_size=1)
        self.store(lines=items,expected="3.69")
        first=self.read(**opts)
        options=dict(opts,evidence_id=first["evidence_id"],page=2)
        second=self.read(**options)
        self.assertNotEqual(first["items"][0]["id"],second["items"][0]["id"])
        self.assertEqual(first["days"],second["days"])
        drill=dict(options,detail_id=second["items"][0]["id"])
        self.assertEqual(self.read(**drill)["items"][0]["source_rows"],1)
        self.assertEqual(self.request(**dict(drill,page=1)).status_code,404)
        self.case.ctx["release_id"]+=1
        for query in (options,drill):
            self.assertEqual(self.request(**query).status_code,409)
        self.case.ctx["release_id"]-=1
        self.store(lines=items,expected="3.69",shift=1)
        for query in (options,drill):
            self.assertEqual(self.request(**query).status_code,409)
        self.case.selected[DAY]=fixture.seal(DAY,0)
        self.assertEqual(self.request(**options).status_code,409)

    def test_malformed_duplicates_and_changed_product_batch_are_not_treated_as_missing(self):
        self.store()
        key=(str(DAY),CHILD)
        record,=self.candidates[key]
        for records in ([record,record],[(*record[:-1],False)],[(*record[:-2],b"{}",True)]):
            self.candidates[key]=records
            self.assertEqual(self.request().status_code,503)
        self.candidates[key]=[record]
        self.case.ctx["batches"][DAY]=digest("another batch")
        self.assertEqual(self.request().status_code,503)

    def test_closed_targeted_conversion_gap_keeps_cost_without_intraday_status(self):
        self.store(lines=[line(),line(ad_id=2,group="83",waiting=True)])
        data=self.read()
        day,=data["days"]
        self.assertEqual((day["status"],day["conversion_pending_rows"],day["partial_report"]),("ready",1,False))
        self.assertEqual((data["partial_days"],data["intraday_days"],data["pending_days"]),(0,0,0))
        self.assertEqual((day["spend_check"]["status"],day["spend_check"]["report_cost"]),("matched","1.23"))
        activity,=data["items"]
        self.assertEqual((activity["conversion_pending_rows"],activity["conversion_pending_days"]),(1,1))
        self.assertEqual((activity["metrics"]["impressions"],activity["metrics"]["clicks"],
                          activity["metrics"]["cost"]),(10,2,"1.23"))
        for name in ("orders","sales","units","acos","roas"):
            self.assertIsNone(activity["metrics"][name])
        groups=self.read(level="groups",campaign_id=CID,evidence_id=data["evidence_id"])
        held,=[r for r in groups["items"] if r["ad_group_id"]=="83"]
        self.assertEqual(held["pending_rows"],0)
        self.assertEqual(held["conversion_pending_rows"],1)
        detail=self.read(level="groups",campaign_id=CID,evidence_id=data["evidence_id"],detail_id=held["id"])
        observation,=detail["items"][0]["days"]
        self.assertEqual((observation["conversion_pending_rows"],observation["partial_report"]),(1,False))
        self.assertEqual(D(observation["metrics"]["cost"]),0)
        self.assertEqual((observation["metrics"]["impressions"],observation["metrics"]["clicks"]),(0,0))
        for name in ("orders","sales","units","acos","roas","cpc"):
            self.assertIsNone(observation["metrics"][name])
