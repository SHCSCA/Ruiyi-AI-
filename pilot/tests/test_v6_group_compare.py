"""Pinned whole-group SP comparisons over synthetic receipts. No database or provider."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

from test_v6_group_archive import (BATCH,CHILD,CID,DAY,GID,KEY,NOW,OTHER,OUTSIDE,PROFILE,
                                   RID,SCOPE,ad,make,sample)
import v6_focus as focus
import v6_ad_routes as ads
import v6_group_archive as archive
import v6_group_compare as comparison
import v6_native_product as native
from v6_metrics import InvalidEvidence,bounds
from v6_release import manifest_hash
from v6_store import digest


DAY2=DAY+timedelta(days=1)
PARENT=next(p for p in focus.PARENTS if CHILD in focus.members(p))
VALUES=(100,2,D("3.6001"),1,2,D("59.49"))
EMPTY=dict(source=None,received_at=None,values=None,rows=None)


class GroupCompare(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(archive,"bound",return_value=SCOPE))
        scope=focus.data_scope(SCOPE[1])
        batches={DAY:BATCH,DAY2:digest("next")}
        self.ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],release_id=RID,scope_id=scope,batches=batches,
                      first=DAY,last=DAY2,stage="preview",release_kind="focus",closed_through=DAY2,
                      manifest_sha256=manifest_hash("preview",SCOPE[0],scope,batches))
        opts=dict(campaign_id=CID,ad_group_id=GID,parent_asin=PARENT,child_asin=CHILD,
                  search_mode="exact",search="unrelated",match_type="PHRASE",spend_min=D(9999))
        self.products=dict(product=opts,links={KEY:([CHILD,OTHER],[CHILD])},comparison_batches={},
                           common_terms={},group_roster={},group_words={})
        self.selected={}
        self.data={comparison._PRODUCT:{},comparison._TERMS:{}}
        self.sql=[]
        self.db=SimpleNamespace(execute=self.execute)

    def execute(self,sql,args):
        days,caps,*scope,cid,gid=args
        self.sql.append((sql,days))
        self.assertEqual((*scope,cid,gid),(*SCOPE,CID,GID))
        self.assertIn("unnest(%s::date[],%s::text[])",sql)
        self.assertIn("b.report_day=d.day AND b.capture_id=d.bid",sql)
        self.assertIn("i.campaign_id=%s AND i.group_id=%s",sql)
        self.assertIn("i.ad_type='SP'",sql)
        self.assertIn("b.sealed_at<=statement_timestamp()",sql)
        self.assertEqual(sql.count("=count(*) THEN sum("),6)
        for unwanted in ("LIMIT","OFFSET","query_raw","i.child_asin=","search_text","i.state"):
            self.assertNotIn(unwanted,sql)
        return [self.data[sql][day] for day,cap in zip(days,caps,strict=True)
                if day in self.data[sql] and self.data[sql][day][1]==cap]

    def compare(self,dates=(DAY,)):
        return comparison.compare(self.db,self.ctx,PROFILE,dates,self.products,self.selected,CID,GID)

    def account(self,product,*,day=DAY,n=2,total=999,children=(CHILD,OTHER),at=NOW,values=VALUES):
        cap=digest(str(day)+str(product))
        proof=digest("manifest"+cap)
        status="intraday" if at<bounds(day)[1] else "ready" if total else "empty"
        if product:
            self.products["comparison_batches"][day]=dict(capture_id=cap,manifest_sha256=proof,
                                        first_seen=at,last_seen=at,row_count=total)
        else:
            self.products["common_terms"][day]=(cap,proof,at,total,status)
            self.selected[day]=(cap,proof,at,n,status if n or status=="intraday" else "empty")
        sql=comparison._PRODUCT if product else comparison._TERMS
        self.data[sql][day]=(day,cap,proof,at,at,total,True,n,n,children if product and n else None,
                             *(values if n else [None]*6))

    def exact(self):
        q=archive.roster.parameters(PROFILE,DAY,1,CID,GID)
        body=make([ad(),ad(2,OTHER)])[0]
        seed=archive.roster.sp._line(SCOPE,DAY,ad())
        pages,head=archive.roster.replay(SCOPE,DAY,[(NOW,q,body)],CID,GID,[seed])
        self.products["group_roster"][KEY]=archive.Record(pages,head,(digest(body),))
        stamp=NOW+timedelta(seconds=8)
        packets=[(stamp,archive.words.parameters(PROFILE,DAY,i,CID,GID),raw)
                 for i,(raw,_) in enumerate(sample(),1)]
        pages,head=archive.words.replay(SCOPE,DAY,packets,CID,GID)
        self.products["group_words"][KEY]=archive.Record(pages,head,tuple(digest(p[2]) for p in pages))
        self.selected[DAY]=(digest("synthetic"),digest("trace"),stamp,201,"ready")

    def test_exact_roster_includes_shared_siblings_and_all_raw_words_before_search_or_paging(self):
        self.exact()
        result=self.compare()
        self.assertEqual((result["basis"],result["campaign_id"],result["group_id"]),("whole_group",CID,GID))
        card,=result["days"]
        self.assertTrue(card["linked"] and card["shared"])
        self.assertEqual(card["product"],dict(status="ready",source="group",received_at=NOW,rows=2,
            values=dict(impressions=20,clicks=4,cost=D("2.46"),orders=0,units=0,sales=D(0))))
        side=card["terms"]
        self.assertEqual((side["source"],side["rows"],side["received_at"]),("group",201,self.selected[DAY][2]))
        self.assertEqual(side["values"],dict(impressions=4020,clicks=603,cost=D("3.6001")*201,
                                             orders=201,units=402,sales=D("59.49")*201))
        self.assertEqual(self.sql,[])
        for token in (CHILD,OTHER,PROFILE,"shower"):
            self.assertNotIn(token,str(result))

    def test_nullable_historical_sibling_is_not_a_zero_or_a_reason_to_drop_the_known_spend(self):
        self.exact()
        record=self.products["group_roster"][KEY]
        items=record.pages[0][3]
        for exposure in (None,0):
            items[1]=(*items[1][:9],exposure,0,D("0.00"),None,None,None,None,None,None)
            values=self.compare()["days"][0]["product"]["values"]
            self.assertEqual(values,dict(impressions=None if exposure is None else 10,clicks=2,cost=D("1.23"),
                                         orders=None,units=None,sales=None))

    def test_sealed_account_wins_even_when_empty_or_without_group_rows(self):
        self.exact()
        for total,status in ((0,"empty"),(400,"no_record")):
            self.account(True,n=0,total=total)
            self.account(False,n=0,total=total)
            card=self.compare()["days"][0]
            for side in ("product","terms"):
                self.assertEqual(card[side],dict(source="account",status=status,received_at=NOW,rows=0,values=None))
        self.account(False,n=1,values=(0,0,D(0),0,0,D(0)))
        side=self.compare()["days"][0]["terms"]
        self.assertEqual((side["status"],side["rows"],side["values"]["cost"]),("ready",1,D(0)))

    def test_actual_group_timestamps_independent_across_legs_and_partial_values(self):
        self.account(True,at=NOW-timedelta(hours=2),values=(None,3,D("3.60001"),None,None,None))
        self.account(False,n=1)
        card=self.compare()["days"][0]
        self.assertEqual(card["product"]["received_at"],NOW-timedelta(hours=2))
        self.assertEqual(card["terms"]["received_at"],NOW)
        self.assertIsNone(card["product"]["values"]["impressions"])
        self.assertIsNone(card["product"]["values"]["orders"])
        self.assertEqual(card["terms"]["values"]["orders"],1)
        self.assertEqual(card["terms"]["values"]["sales"],D("59.49"))
        self.assertEqual(card["product"]["values"]["cost"],D("3.60001"))

    def test_cross_source_pairs_keep_the_actual_time_of_each_side(self):
        self.exact()
        self.account(True)
        card=self.compare()["days"][0]
        self.assertEqual((card["product"]["source"],card["terms"]["source"]),("account","group"))
        self.assertEqual(card["terms"]["received_at"],self.selected[DAY][2])
        self.products["comparison_batches"].clear()
        self.account(False,n=1,at=NOW+timedelta(hours=1))
        card=self.compare()["days"][0]
        self.assertEqual((card["product"]["source"],card["terms"]["source"]),("group","account"))
        self.assertEqual(card["product"]["received_at"],NOW)
        self.assertEqual(card["terms"]["received_at"],NOW+timedelta(hours=1))

    def test_summary_uses_per_field_intersection_and_preserves_offsetting_daily_differences(self):
        from v6_compare_totals import summarize
        self.products["links"][DAY2,CID,GID]=([CHILD],[CHILD])
        self.account(True,values=(None,5,D("1.2301"),None,None,None))
        self.account(False,values=(9,5,D("1.2300"),3,5,D("9.00")))
        self.account(True,day=DAY2,children=[CHILD],values=(22,8,D("2.0000"),1,1,D(8)))
        self.account(False,day=DAY2,values=(18,9,D("2.0001"),1,1,D(8)))
        report=dict(ad_type="SP",campaign_id=CID,group_id=GID,start_date=DAY,end_date=DAY2,
                    release_id=RID,store_id=SCOPE[0],stage="preview",evidence_id=digest("pin"),
                    timezone="America/Los_Angeles",currency="USD",targeted_as_of=NOW.isoformat())
        result=summarize(self.compare([DAY,DAY2]),report)
        self.assertEqual(result["summary"]["cost"],dict(comparable_days=2,different_days=2,
                         product=D("3.2301"),terms=D("3.2301"),difference=D(0)))
        self.assertEqual(result["summary"]["impressions"]["comparable_days"],1)
        self.assertEqual(result["summary"]["impressions"]["difference"],4)
        self.assertEqual(result["summary"]["sales"]["terms"],D(8))
        self.assertIsNone(result["days"][0]["difference"]["orders"])
        self.assertEqual(result["days"][1]["difference"]["cost"],D("-0.0001"))
        self.assertEqual(len(self.sql),2)

    def test_unlinked_dates_never_query_or_return_counts_amounts_or_receipt_times(self):
        for d in (DAY,DAY2):
            self.account(True,day=d)
            self.account(False,day=d)
        first,last=self.compare([DAY,DAY2])["days"]
        self.assertTrue(first["linked"])
        self.assertEqual(len(self.sql),2)
        self.assertTrue(all(dates==[DAY] for _,dates in self.sql))
        self.assertEqual(last,dict(day=DAY2,linked=False,shared=False,
                                  product=dict(EMPTY,status="unlinked"),terms=dict(EMPTY,status="unlinked")))

    def native_gap(self):
        dates=[DAY+timedelta(days=i) for i in range(4)]
        batches={day:digest("product"+str(day)) for day in dates}
        self.ctx.update(batches=batches,last=dates[-1],closed_through=dates[-1],published=NOW,
                        manifest_sha256=manifest_hash("preview",SCOPE[0],self.ctx["scope_id"],batches))
        refs={day:ads.Batch(day,ads.PRODUCT,"","captured",digest("ad"+str(day)),digest("scope"),
                            bounds(day)[1],"v3","response",None,2,bounds(day)[1]) for day in dates}
        self.products["refs"]=refs
        for day in dates[2:]:
            self.products["links"][day,CID,GID]=([CHILD,OTHER],[CHILD])
        self.products["links"][DAY2,CID,"888"]=([CHILD],[CHILD])
        self.picked=dict(refs)
        self.picked[DAY2]=replace(refs[DAY2],state="conflict")
        self.spans=[]
        self.read_dates=[]
        def select(db,ctx,first,last,profile,endpoints):
            self.assertEqual((db,ctx,profile,endpoints),(self.db,self.ctx,PROFILE,[ads.PRODUCT]))
            self.spans.append((first,last))
            return {(d,ads.PRODUCT,""):r for d,r in self.picked.items() if first<=d<=last}
        def execute(sql,args):
            if sql!=native._ROWS:
                return self.execute(sql,args)
            days,bids,scopes,children,*scope,lo,hi=args
            self.assertEqual((tuple(scope),lo,hi),(SCOPE,min(days),max(days)))
            self.read_dates.append(sorted(set(days)))
            rows=[]
            for day,bid,key,child in zip(days,bids,scopes,children,strict=True):
                ref=self.picked[day]
                self.assertEqual((bid,key),(ref.batch_id,ref.scope_id))
                values=(11,1,D("1.192310000000000001") if child==CHILD else D("0.08"),1,D("3.14"),2)
                rows.append((day,bid,key,child,CID,GID,"11" if child==CHILD else "12","sku",
                             ref.received_at,*values,*map(str,values),None,None,True))
            return rows
        self.enterContext(patch.object(native,"bound",return_value=SCOPE))
        self.enterContext(patch.object(ads,"select_batches",side_effect=select))
        self.db.execute=Mock(side_effect=execute)
        return dates

    def test_native_conflict_in_unlinked_hole_is_never_selected_or_aggregated(self):
        dates=self.native_gap()
        rows=self.compare(dates)["days"]
        self.assertEqual(self.spans,[(DAY,DAY),(dates[2],dates[3])])
        self.assertEqual(self.read_dates,[[DAY],dates[2:]])
        self.assertEqual([r["day"] for r in rows],dates)
        for i,row in enumerate(rows):
            if i==1:
                self.assertFalse(row["linked"])
                self.assertEqual(row["product"],dict(EMPTY,status="unlinked"))
                continue
            self.assertTrue(row["linked"] and row["shared"])
            self.assertEqual(row["product"],dict(status="ready",source="openapi",rows=2,
                received_at=bounds(dates[i])[1],values=dict(impressions=22,clicks=2,
                cost=D("1.272310000000000001"),orders=2,units=4,sales=D("6.28"))))

    def test_non_native_linked_day_keeps_its_separate_receipt_and_clock(self):
        dates=self.native_gap()
        self.products["links"][DAY2,CID,GID]=([CHILD],[CHILD])
        del self.products["refs"][DAY2]
        self.account(True,day=DAY2,children=[CHILD])
        rows=self.compare(dates)["days"]
        self.assertEqual(self.spans,[(DAY,DAY),(dates[2],dates[3])])
        self.assertEqual(self.read_dates,[[DAY],dates[2:]])
        self.assertEqual(rows[1]["product"]["source"],"account")
        self.assertEqual(rows[1]["product"]["received_at"],NOW)
        self.assertEqual(rows[1]["product"]["values"]["cost"],D("3.6001"))

    def test_conflicting_or_replaced_authorized_receipt_in_second_span_still_rejected(self):
        dates=self.native_gap()
        day=dates[-1]
        ref=self.picked[day]
        for changes in (dict(state="conflict"),dict(state="missing"),dict(batch_id=digest("other")),
                        dict(received_at=ref.received_at+timedelta(seconds=1))):
            with self.subTest(changes=changes),self.assertRaises(InvalidEvidence):
                self.picked[day]=replace(ref,**changes)
                self.compare(dates)

    def test_cross_span_duplicate_and_wrong_child_fail_before_any_read(self):
        dates=self.native_gap()
        day=dates[-1]
        refs=self.products["refs"]
        saved=refs[day]
        refs[day]=replace(saved,batch_id=refs[DAY].batch_id)
        with self.assertRaises(InvalidEvidence):
            self.compare(dates)
        refs[day]=saved
        self.products["links"][day,CID,GID]=([CHILD,OTHER],[OTHER])
        with self.assertRaises(InvalidEvidence):
            self.compare(dates)
        self.assertEqual(self.spans,[])
        self.db.execute.assert_not_called()

    def test_other_group_on_a_synthetic_day_never_supplies_this_groups_terms(self):
        self.exact()
        others=self.products["group_words"]
        others[DAY,CID,"999"]=others.pop(KEY)
        card=self.compare()["days"][0]
        self.assertEqual(card["terms"],dict(EMPTY,status="missing"))
        self.assertEqual(card["product"]["status"],"ready")

    def test_openapi_only_or_exclusively_other_children_do_not_supply_mcp_amounts(self):
        self.account(False)
        self.assertEqual(self.compare()["days"][0]["product"],dict(EMPTY,status="unavailable"))
        self.account(True,n=1,children=[OTHER])
        card=self.compare()["days"][0]
        self.assertTrue(card["linked"])
        self.assertEqual(card["product"],dict(EMPTY,status="unavailable"))
        self.assertEqual(card["terms"]["rows"],2)
        for tag in ("pending","partial","targeted_children"):
            self.products["comparison_batches"][DAY]={tag:True}
            self.assertEqual(self.compare()["days"][0]["product"],dict(EMPTY,status="unavailable"))

    def test_intraday_is_identified_by_received_pacific_date_even_if_zero_rows(self):
        stamp=bounds(DAY)[1]-timedelta(seconds=1)
        self.account(True,at=stamp)
        self.account(False,at=stamp,n=0)
        day=self.compare()["days"][0]
        self.assertEqual(day["terms"],dict(source="account",status="intraday",received_at=stamp,rows=0,values=None))
        self.assertEqual((day["product"]["status"],day["product"]["rows"]),("intraday",2))

    def test_malformed_authorization_duplicate_ads_dates_and_unpinned_sources_fail_closed(self):
        self.account(True)
        original=self.data[comparison._PRODUCT][DAY]
        for idx,value in ((2,digest("wrong")), (6,False), (8,1), (9,[None,CHILD]),(9,[OUTSIDE]),
                          (10,True),(11,-1),(12,3.14),(15,D("NaN"))):
            self.data[comparison._PRODUCT][DAY]=(*original[:idx],value,*original[idx+1:])
            with self.assertRaises(InvalidEvidence):
                self.compare()
        self.data[comparison._PRODUCT][DAY]=original
        for dates in ([],[DAY2,DAY],[DAY,DAY],[DAY-timedelta(days=1)]):
            with self.assertRaises(InvalidEvidence):
                self.compare(dates)
        for bad in (([CHILD,OUTSIDE],[CHILD]),([CHILD],[OTHER]),([CHILD],[])):
            self.products["links"][KEY]=bad
            with self.assertRaises(InvalidEvidence):
                self.compare()

    def test_wrong_group_day_query_or_selected_term_time_and_count_never_blend(self):
        self.exact()
        row=self.selected[DAY]
        for index,value in ((2,NOW),(3,999)):
            self.selected[DAY]=(*row[:index],value,*row[index+1:])
            with self.assertRaises(InvalidEvidence):
                self.compare()
        self.selected[DAY]=row
        self.products["group_roster"][KEY].pages[0][1]["report_date"]=str(DAY2)
        with self.assertRaises(InvalidEvidence):
            self.compare()
