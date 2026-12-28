"""SP hourly evidence at its original grain. Synthetic rows only; never contact an upstream."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import v6_ad_hours as h
from v6_ad_routes import Batch, Scope
from v6_metrics import InvalidEvidence

DAY=date(2026,12,9)
PREV=DAY-timedelta(days=1)
STAMP=datetime(2026,12,10,11,tzinfo=timezone.utc)
CTX=dict(store_id="demo",sid=91,release_id=61,stage="preview",published=STAMP,first=PREV,last=DAY)
PROFILE="17"
CAMPAIGN="9007199254740993"
GROUP="9007199254740995"
QUERY=Scope(DAY,DAY,PROFILE,CAMPAIGN,GROUP,"demo",61)
ARGS=dict(store_id="demo",release_id="61",start_date=str(DAY),end_date=str(DAY))
OBJECT=dict(profile_id=PROFILE,campaign_id=CAMPAIGN,ad_group_id=GROUP)


def wire(hour=1,i=27,**changes):
    v=dict(profile_id=int(PROFILE),report_date=str(DAY),hour=hour,campaign_id=int(CAMPAIGN),
           cost=D("2.00"),clicks=2,impressions=20,orders=1,units=2,sales=D("8.00"),
           same_orders=0,same_units=0,same_sales=D(0))
    if i in (27,29):
        v.update(group_id=int(GROUP))
    if i in (26,29):
        v.update(placement="TOP")
    if i==29:
        v.update(targeting_id=600,ad_id=321,match_type="exact",targeting="sample",asin="B012345678")
    return {**v,**changes}


def series(i,**params):
    return [wire(hour,i,**params) for hour in range(24)]


def config(i=27, *, day=DAY, bid="source", campaigns=(CAMPAIGN,), rows=1, state="captured"):
    return dict(endpoint_id=i,day=str(day),batch_id=bid,state=state,request_ids=campaigns,
                received_at=STAMP.astimezone(h.PT).isoformat(),batch_rows=rows)


def build(groups=(),*,placements=(),targets=(),day=DAY,reference=None,hour=None,page=1,size=50,configs=None):
    data={i:list(enumerate(rows,1)) for i,rows in ((26,placements),(27,groups),(29,targets))}
    refs=configs or [config(i,rows=len(r),state="captured" if r else "missing") for i,r in data.items()]
    return h.build(day,PROFILE,CAMPAIGN,GROUP,data,refs,reference,hour,page,size)


def header(*,day=DAY,stamp=STAMP,bid="source",state="captured",ids=(int(CAMPAIGN),),n=1,i=27):
    job=h.Job(i,CTX["sid"],str(day),PROFILE,campaign_ids=ids)
    scope={**h.scope_of(job.path,job.filters),"profile_id":PROFILE}
    return [bid,day,h.digest(h.canonical(scope)),scope,stamp,n,state,job.filters,n,n,1,
            stamp,n,"response","USD",True,stamp]


def select_headers(rows,eligible=None,ctx=CTX):
    db=MagicMock()
    db.execute.return_value=rows
    approved=[(r[0],r[5],1) for r in rows] if eligible is None else eligible
    with patch.object(h,"eligible_batches",return_value=approved):
        refs=h._headers(db,ctx,27,PREV,DAY)
    text,args=db.execute.call_args.args
    assert "b.received_at<=%s" in text and "b.verified_at<=%s" in text
    assert args[:3]==("demo",91,h.PATHS[27]) and args.count(ctx["published"])==2
    return refs


class HourlyArithmetic(unittest.TestCase):
    def test_complete_day_and_hourly_minus_daily_only_comparable_traffic(self):
        groups=series(27,cost=D("1.005"))
        reference=h.summarize([wire(cost=D("24.13"),clicks=47,impressions=480,sales=0)])
        result=build(groups,reference=reference)
        self.assertEqual([r["hour"] for r in result["items"]],list(range(24)))
        self.assertEqual((result["status"],result["pt_hours"],result["observed_hours"]),("ready",24,24))
        self.assertTrue(result["full_hour_labels"])
        self.assertEqual(result["missing_hours"],[])
        self.assertEqual(result["group_observed"]["values"]["cost"],D("24.120"))
        self.assertEqual(result["hourly_minus_daily"],dict(cost=D("-0.01"),clicks=1,impressions=0))
        self.assertEqual(result["group_daily"],reference)

    def test_zero_traffic_is_an_observation_absence_is_not(self):
        traffic=wire(3,**dict.fromkeys(h.BASE,0))
        result=build([traffic],reference=h.summarize([traffic]))
        self.assertEqual((result["status"],result["observed_hours"]),("partial",1))
        self.assertNotIn(3,result["missing_hours"])
        self.assertIn(4,result["missing_hours"])
        self.assertIsNone(result["items"][4]["group"])
        self.assertIsNone(result["hourly_minus_daily"])
        self.assertEqual(result["items"][3]["group"]["values"]["cost"],0)
        self.assertTrue(all(x is None for x in result["group_observed"]["display"].values()))
        missing=build()
        self.assertEqual(missing["status"],"no_record")
        self.assertIsNone(missing["group_observed"])
        self.assertIsNone(missing["hourly_minus_daily"])

    def test_group_target_and_campaign_placement_aligned_by_hour_not_by_list_order(self):
        result=build([wire(7,cost=D("6")),wire(1,cost=D("2")),wire(7,group_id=42,cost=D("9"))],
                     targets=[wire(1,29,cost=D("1")),wire(7,29,cost=D("3")),
                              wire(7,29,group_id=42,cost=D("8")),wire(7,29,placement="OTHER",cost=D("2"))],
                     placements=[wire(7,26,cost=D("13")),wire(1,26,cost=D("2")),wire(7,26,placement="OTHER",cost=D("1"))])
        bucket=result["items"][7]
        self.assertEqual([bucket[k]["values"]["cost"] for k in
                          ("group","targets","all_groups","campaign_placements")],[6,5,15,14])
        self.assertEqual(bucket["group_minus_target"]["cost"],1)
        self.assertEqual(bucket["all_groups_minus_placement"]["cost"],1)
        self.assertEqual(result["items"][1]["group_minus_target"]["cost"],1)
        self.assertEqual(result["items"][1]["all_groups_minus_placement"]["cost"],0)
        self.assertIsNone(result["items"][2]["group_minus_target"])
        self.assertEqual(result["group_observed"]["values"]["cost"],8)
        self.assertEqual(result["detail"]["hour"],7)
        self.assertEqual(len(result["detail"]["placements"]),2)
        self.assertEqual(result["detail"]["total"],2)

    def test_unknown_group_cannot_borrow_campaign_or_sibling_evidence(self):
        result=build([wire(group_id=42)],placements=[wire(i=26)],targets=[wire(i=29,group_id=42)])
        self.assertEqual(result["status"],"no_record")
        self.assertTrue(all(result["items"][1][k] is None for k in (*h.NAMES.values(),"all_groups")))
        self.assertEqual(result["detail"]["placements"],[])
        self.assertEqual(result["detail"]["targets"],[])

    def test_mismatched_hour_labels_leave_gaps_blank_instead_of_pairing_next_row(self):
        result=build([wire(3),wire(5)],placements=[wire(4,26)],targets=[wire(4,29)],hour=4)
        for hour in (3,4,5):
            item=result["items"][hour]
            self.assertIsNone(item["group_minus_target"])
            self.assertIsNone(item["all_groups_minus_placement"])
        self.assertIsNone(result["items"][4]["group"])
        self.assertEqual(result["detail"]["total"],1)
        self.assertEqual(result["items"][4]["targets"]["values"]["cost"],2)

    def test_provider_null_not_coerced_to_zero_or_a_derived_rate(self):
        item=h.summarize([wire(acos=None,cvr=None,roas=None)],direct=True)
        for key in ("acos","cvr","roas"):
            self.assertIsNone(item["raw_rates"][key])
            self.assertIsNone(item["display"][key])

    def test_ambiguous_percentage_scale_keeps_source_values_without_inventing_display(self):
        points=dict(acos=D("25.00"),ctr=D("10.0"),cvr=D("50"))
        raw=wire(**points)
        result=h.summarize([raw],direct=True)
        for key,value in points.items():
            self.assertEqual(result["raw_rates"][key],value)
            self.assertIsNone(result["display"][key])
            self.assertEqual(result["sources"][key],"unverified_scale")
        for args,key in ((dict(impressions=None,ctr=D(".1")),"ctr"),
                         (dict(sales=0,acos=1),"acos"),(dict(clicks=0,cvr=0),"cvr")):
            result=h.summarize([wire(**args)],direct=True)
            self.assertIsNone(result["display"][key])
            self.assertEqual(result["sources"][key],"unverified_scale")
            self.assertEqual(result["raw_rates"][key],args[key])
        checked=h.summarize([wire(acos=D(".25"),ctr=D(".1"),cvr=D(".5"))],direct=True)
        for key,value in points.items():
            self.assertEqual(checked["sources"][key],"lingxing")
            self.assertEqual(D(checked["display"][key]),value)

    def test_partial_traffic_fields_do_not_turn_an_unknown_gap_into_zero(self):
        complete=series(27)
        daily=h.summarize(complete)
        for key in ("cost","impressions","clicks"):
            for on_daily in (False,True):
                with self.subTest(key=key,on_daily=on_daily):
                    missing=series(27)
                    del missing[12][key]
                    result=(build(complete,reference=h.summarize(missing)) if on_daily
                            else build(missing,reference=daily))
                    self.assertEqual(result["observed_hours"],24)
                    gap=result["hourly_minus_daily"]
                    self.assertIsNone(gap[key])
                    self.assertTrue(all(v==0 for k,v in gap.items() if k!=key))

    def test_single_source_preserves_direct_rate_and_multiple_sources_use_sums(self):
        r=wire(cost=D("2"),sales=D("7"),acos=D("0.2857"),roas=D("3.51"))
        direct=h.summarize([r],direct=True)
        self.assertEqual(direct["raw_rates"]["acos"],r["acos"])
        self.assertEqual(direct["sources"]["roas"],"lingxing")
        self.assertEqual(direct["display"]["roas"],"3.51")
        mixed=h.summarize([r,wire(cost=8,sales=33,roas=0)],direct=True)
        self.assertEqual(mixed["display"]["roas"],"4.00")
        self.assertEqual(mixed["display"]["acos"],"25.00")
        self.assertEqual(mixed["sources"]["acos"],"ratio_of_sums")

    def test_unavailable_impressions_are_not_zero_and_no_division_by_zero(self):
        r=h.summarize([wire(impressions=None),wire(cost=1)])
        self.assertIsNone(r["values"]["impressions"])
        self.assertIsNone(r["display"]["ctr"])
        self.assertEqual(r["display"]["cpc"],"0.75")
        self.assertIsNone(h._gap(r,h.summarize([wire()]))["impressions"])
        only=h.summarize([wire(sales=0,clicks=0)])
        self.assertIsNone(only["display"]["acos"])
        self.assertIsNone(only["display"]["cpc"])
        self.assertIsNone(only["display"]["cvr"])
        self.assertEqual(only["display"]["roas"],"0.00")
        self.assertIsNone(h.summarize([]))

    def test_malformed_and_fractional_counts_not_rounded(self):
        for k,v in (("clicks",D("2.1")),("orders",D("1.1")),("units","NaN"),("cost",True)):
            with self.subTest(k=k),self.assertRaises(InvalidEvidence):
                h.summarize([wire(**{k:v})])

    def test_dst_never_claims_24_hour_coverage_or_daily_comparability(self):
        for day,length,bad,label in ((date(2026,3,8),23,2,"nonexistent_spring_hour"),
                                     (date(2026,11,1),25,1,"ambiguous_fall_hour")):
            records=series(27,report_date=str(day))
            result=build(records,day=day,reference=h.summarize(records))
            self.assertEqual(result["pt_hours"],length)
            self.assertEqual(result["items"][bad]["clock_issue"],label)
            self.assertFalse(result["full_hour_labels"])
            self.assertNotEqual(result["status"],"ready")
            self.assertIsNone(result["hourly_minus_daily"])

    def test_focus_pagination_keeps_original_ordinal_and_placement_grain(self):
        targets=[wire(13,29,targeting_id=10**18+i) for i in range(105)]
        pages=[build([wire(13)],placements=[wire(13,26)],targets=targets,
                     page=n,hour=13,size=50)["detail"] for n in (1,2,3,4)]
        self.assertTrue(all(p["total"]==105 and len(p["placements"])==1 for p in pages))
        self.assertEqual([len(p["targets"]) for p in pages],[50,50,5,0])
        self.assertEqual([r["row_no"] for p in pages for r in p["targets"]],list(range(1,106)))
        self.assertEqual([r["target_id"] for p in pages for r in p["targets"]],
                         [str(10**18+i) for i in range(105)])


class HourlyReceipts(unittest.TestCase):
    def test_eligible_latest_only_no_fallback_to_older_non_empty_batch(self):
        old=header(stamp=STAMP-timedelta(seconds=10),bid="old")
        for status,latest in (("empty",header(state="empty",n=0)),("conflict",header(state="quarantine")),
                              ("conflict",header(state="partial")),("conflict",header(bid="unregistered")),
                              ("conflict",header(state="checked"))):
            with self.subTest(state=latest[6]):
                refs=select_headers([latest,old],eligible=[("old",1,1)])
                self.assertEqual(refs[DAY,PROFILE,CAMPAIGN]["state"],status)
        tied=select_headers([header(),header(bid="tie")])
        self.assertEqual(tied[DAY,PROFILE,CAMPAIGN]["state"],"conflict")
        late=header(stamp=datetime(2026,12,10,7,59,59,tzinfo=timezone.utc))
        self.assertEqual(select_headers([late])[DAY,PROFILE,CAMPAIGN]["state"],"intraday_only")

    def test_header_binds_scope_and_single_page_contract(self):
        base=header()
        self.assertEqual(select_headers([base])[DAY,PROFILE,CAMPAIGN]["state"],"captured")
        for col,value in [(2,"unrelated"),(7,dict(base[7],offset=20)),(8,2),(9,0),(10,2),
                          (11,STAMP-timedelta(minutes=1)),(12,7),(13,"extracted"),(14,"CAD"),
                          (15,False),(16,STAMP-timedelta(seconds=1))]:
            row=base[:]
            row[col]=value
            with self.subTest(col=col):
                self.assertEqual(select_headers([row])[DAY,PROFILE,CAMPAIGN]["state"],"conflict")

    def test_every_row_must_match_receipt_including_neighbouring_campaigns(self):
        cases=[[(1,wire()),(2,wire())],[(1,wire()),(3,wire(2))],[(1,wire())]]
        for delta in (dict(hour=24),dict(hour=-1),dict(hour=True),dict(hour="2"),
                      dict(report_date=str(PREV)),dict(profile_id=18),dict(group_id=None),
                      dict(campaign_id=49),dict(group_id=""),dict(group_id="4.2")):
            cases.append([(1,wire()),(2,wire(**{"campaign_id":42,"hour":2,**delta}))])
        for ordinal,rows in enumerate(cases):
            db=MagicMock()
            db.execute.return_value=rows
            ref=config(rows=2,campaigns=(CAMPAIGN,"42"))
            with self.subTest(ordinal=ordinal):
                self.assertEqual(h._rows(db,ref,PROFILE),[])
                self.assertEqual(ref["state"],"conflict")

    def test_placement_and_target_natural_keys_and_auto_zero(self):
        for i,fields in ((26,dict(placement="  ")),(29,dict(ad_id=True)),
                         (29,dict(targeting_id=-1)),(29,dict(targeting_id="12.5"))):
            with self.subTest(i=i,fields=fields):
                ref=config(i)
                db=MagicMock()
                db.execute.return_value=[(1,wire(i=i,**fields))]
                self.assertEqual(h._rows(db,ref,PROFILE),[])
                self.assertEqual(ref["state"],"conflict")
        db=MagicMock()
        rows=[(1,wire(i=29,targeting_id=0)),(2,wire(i=29,targeting_id=0,placement="OTHER"))]
        db.execute.return_value=rows
        self.assertEqual(h._rows(db,config(29,rows=2),PROFILE),rows)
        db.execute.return_value=rows+[(3,wire(i=29,targeting_id=0,cost=D("342")))]
        self.assertEqual(h._rows(db,config(29,rows=3),PROFILE),[])

    def test_invalid_sibling_metric_cannot_be_hidden_by_a_group_filter(self):
        ref=config(27,rows=2,campaigns=(CAMPAIGN,"42"))
        db=MagicMock()
        db.execute.return_value=[(1,wire()),(2,wire(2,campaign_id=42,orders=D("0.5")))]
        self.assertEqual(h._rows(db,ref,PROFILE),[])
        self.assertEqual(ref["state"],"conflict")

    def test_daily_control_uses_native_account_campaign_and_group_only(self):
        db=MagicMock()
        daily=Batch(DAY,h.PATHS[5],"","captured","daily","scope",STAMP,"contract","response",rows=1)
        with patch.object(h,"daily",return_value=[daily]),patch.object(h,"eligible_batches",return_value=[("daily",1,1)]):
            db.execute.return_value=[(wire(),)]
            receipt,summary=h._day_report(db,CTX,QUERY)
            self.assertEqual(receipt["endpoint_id"],5)
            self.assertEqual(summary["values"]["clicks"],2)
            self.assertEqual(tuple(db.execute.call_args.args[1]),("daily",PROFILE,CAMPAIGN,GROUP))
            db.execute.return_value=[(wire(),),(wire(),)]
            receipt,summary=h._day_report(db,CTX,QUERY)
            self.assertEqual(receipt["state"],"conflict")
            self.assertIsNone(summary)
        for status,source in (("captured","extracted"),("empty","response"),("conflict","response")):
            db.reset_mock()
            with patch.object(h,"daily",return_value=[replace(daily,state=status,source=source)]):
                self.assertIsNone(h._day_report(db,CTX,QUERY)[1])
                db.execute.assert_not_called()

    def test_day_control_conflict_is_not_ready(self):
        refs=[config(i) for i in h.NAMES]+[config(5,state="conflict")]
        result=build(series(27),configs=refs)
        self.assertNotEqual(result["status"],"ready")
        self.assertIsNone(result["hourly_minus_daily"])

    def test_day_control_without_eligible_receipt_is_a_conflict_not_a_zero_day(self):
        db=MagicMock()
        day=Batch(DAY,h.PATHS[5],"","captured","not-selected","s",STAMP,"contract","response",rows=1)
        with patch.object(h,"daily",return_value=[day]),patch.object(h,"eligible_batches",return_value=[]):
            evidence,summary=h._day_report(db,CTX,QUERY)
        db.execute.assert_not_called()
        self.assertEqual(evidence["state"],"conflict")
        self.assertIsNone(summary)
        result=build(series(27),configs=[config(i) for i in h.NAMES]+[evidence],reference=summary)
        self.assertEqual(result["status"],"conflict")
        self.assertIsNone(result["hourly_minus_daily"])
        self.assertEqual(result["group_observed"]["values"]["cost"],48)


class HourlyIndex(unittest.TestCase):
    def test_single_batch_deduplicated_group_pagination_and_conflicted_rows(self):
        db=MagicMock()
        calls={};records={}
        def make(bid,profile,values):
            ids=tuple(sorted({str(x["campaign_id"]) for x in values}))
            for cid in ids:
                calls[DAY,profile,cid]=config(campaigns=ids,bid=bid,rows=len(values))
            records[bid]=list(enumerate(values,1))
        make("A",PROFILE,[wire(group_id=14),wire(2,group_id=14),wire(group_id=11),wire(campaign_id=41)])
        make("B","9",[wire(profile_id=9,campaign_id=41)])
        make("C","12",[wire(profile_id=12,campaign_id=52),wire(2,profile_id=13,campaign_id=52)])
        db.execute.side_effect=lambda sql,params:records[params[0]]
        with patch.object(h,"_headers",return_value=calls):
            page=h.directory(db,CTX,PREV,DAY,None,1,3)
            self.assertEqual(page["day"],str(DAY))
            self.assertEqual(page["days"],[str(DAY)])
            self.assertEqual(page["total"],4)
            self.assertEqual(page["invalid_batches"],1)
            self.assertEqual(db.execute.call_count,3)
        # The production reader fetches fresh header dictionaries on every request.
        calls[DAY,"12","52"]["state"]="captured"
        with patch.object(h,"_headers",return_value=calls):
            second=h.directory(db,CTX,PREV,DAY,None,2,3,page["evidence_id"])
            self.assertEqual(second["total"],4)
            all_rows=page["items"]+second["items"]
            keys=[(r["profile_id"],r["campaign_id"],r["ad_group_id"]) for r in all_rows]
            self.assertEqual(keys,sorted(set(keys)))
            self.assertEqual(len(keys),4)
            self.assertTrue(all(k[0]!="12" for k in keys))
            g=next(x for x in all_rows if x["ad_group_id"]=="14")
            self.assertEqual(g["observed_hours"],2)
            self.assertEqual(g["metrics"]["values"]["cost"],4)
            self.assertTrue(all("request_ids" not in x for x in all_rows))

    def test_superseding_one_id_of_shared_batch_changes_paging_evidence(self):
        db=MagicMock()
        ids=(CAMPAIGN,"999")
        raw=[(1,wire()),(2,wire(campaign_id=999))]
        db.execute.return_value=raw
        index={(DAY,PROFILE,key):config(rows=2,campaigns=ids) for key in ids}
        with patch.object(h,"_headers",return_value=index):
            first=h.directory(db,CTX,DAY,DAY,DAY,1,1)
            self.assertEqual(first["total"],2)
            index[DAY,PROFILE,"999"]=config(rows=0,campaigns=("999",),state="empty",bid="new")
            newer=h.directory(db,CTX,DAY,DAY,DAY,1,1)
            self.assertEqual(newer["total"],1)
            self.assertNotEqual(first["evidence_id"],newer["evidence_id"])
            with self.assertRaises(HTTPException) as raised:
                h.directory(db,CTX,DAY,DAY,DAY,2,1,first["evidence_id"])
            self.assertEqual(raised.exception.status_code,409)

    def test_index_rejects_out_of_scope_day_and_unknown_identifiers(self):
        with patch.object(h,"_headers",return_value={}):
            result=h.directory(None,CTX,PREV,DAY,None,1,2)
            self.assertEqual((result["items"],result["total"],result["days"]),([],0,[]))
            with self.assertRaises(HTTPException) as exc:
                h.directory(None,CTX,PREV,DAY,DAY+timedelta(days=1),1,2)
            self.assertEqual(exc.exception.status_code,422)
            with self.assertRaises(InvalidEvidence):
                h.directory(None,CTX,PREV-timedelta(days=1),DAY,None,1,2)

    def test_index_day_selection_does_not_mix_reused_group_ids(self):
        index={(d,PROFILE,CAMPAIGN):config(day=d,bid=str(d)) for d in (PREV,DAY)}
        db=MagicMock()
        db.execute.side_effect=lambda _,args:[(1,wire(report_date=args[0],cost=4 if args[0]==str(DAY) else 9))]
        with patch.object(h,"_headers",return_value=index):
            recent=h.directory(db,CTX,PREV,DAY,None,1,20)
            older=h.directory(db,CTX,PREV,DAY,PREV,1,20)
            self.assertEqual(recent["days"],[str(DAY),str(PREV)])
            self.assertEqual(recent["items"][0]["metrics"]["values"]["cost"],4)
            self.assertEqual(older["items"][0]["metrics"]["values"]["cost"],9)
            with self.assertRaises(HTTPException) as exc:
                h.directory(db,CTX,PREV,DAY,PREV,1,20,recent["evidence_id"])
            self.assertEqual(exc.exception.status_code,409)


class HourlyRoutes(unittest.TestCase):
    def setUp(self):
        app=FastAPI()
        app.include_router(h.router)
        self.client=TestClient(app)
        self.db=MagicMock()
        self.open=self.enterContext(patch.object(h,"connect",return_value=nullcontext(self.db)))
        self.current=self.enterContext(patch.object(h,"current",return_value=CTX))
        self.headers=self.enterContext(patch.object(h,"_headers",return_value={}))
        self.day=self.enterContext(patch.object(h,"_day_report",return_value=(dict(endpoint_id=5,state="missing"),None)))

    def test_unknown_filters_and_duplicates_rejected_before_query(self):
        for route,params,deltas in [
                ("hours",{**ARGS,**OBJECT},[dict(hour=24),dict(hour=-1),dict(page_size=101),
                     dict(end_date=str(PREV)),dict(start_date=str(PREV)),dict(window=7),dict(ad_type="SB"),
                     dict(category="test"),dict(release_id=0),dict(ad_group_id=""),dict(campaign_id="-1"),
                     dict(evidence_id="short"),dict(page=0)]),
                ("hour-index",ARGS,[dict(search="x"),dict(profile_id="2"),dict(hour=1),dict(page_size=0),
                     dict(start_date="2024-01-01"),dict(release_id=-1),dict(evidence_id="z"*64)])]:
            path="/api/v2/ads/"+route
            for delta in deltas:
                with self.subTest(path=path,value=delta):
                    self.assertEqual(self.client.get(path,params={**params,**delta}).status_code,422)
            duplicate=[*params.items(),("release_id","61")]
            self.assertEqual(self.client.get(path,params=duplicate).status_code,422)
            self.assertEqual(self.client.get(path,params={k:v for k,v in params.items() if k!="release_id"}).status_code,422)
        self.open.assert_not_called()

    def test_hour_or_page_changes_only_details_same_version_scope_and_proof_required(self):
        def select(db,ctx,i,*args):
            return {(DAY,PROFILE,CAMPAIGN):config(i,rows=2,bid=str(i))}
        self.headers.side_effect=select
        self.db.execute.side_effect=lambda sql,args=():(
            [(1,wire(1,int(args[0]))),(2,wire(5,int(args[0])))] if args else MagicMock())
        def get(**kwargs):
            return self.client.get("/api/v2/ads/hours",params={**ARGS,**OBJECT,**kwargs})
        response=get(hour=1,page_size=1)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers["cache-control"],"no-store")
        first=response.json()
        self.current.assert_called_once_with(self.db,"demo",release_id=61)
        self.assertEqual(first["release_id"],61)
        self.assertIsNone(first["attribution_window"])
        self.assertEqual(first["detail"]["hour"],1)
        token=first["evidence_id"]
        self.assertEqual(len(token),64)
        self.assertTrue(all("request_ids" not in r for r in first["evidence"]))
        comparison=get(hour=5,page_size=1,evidence_id=token)
        self.assertEqual(comparison.status_code,200)
        other=comparison.json()
        self.assertEqual(other["detail"]["hour"],5)
        self.assertEqual(first["items"],other["items"])
        self.assertEqual(other["evidence_id"],token)
        self.assertEqual(get(hour=5,page=2,page_size=1,evidence_id=token).json()["detail"]["targets"],[])
        for delta in (dict(page_size=2),dict(ad_group_id="41"),dict(campaign_id="1"),dict(profile_id="1")):
            with self.subTest(delta=delta):
                self.assertEqual(get(**{**dict(page_size=1,evidence_id=token),**delta}).status_code,409)
        self.current.return_value=dict(CTX,release_id=62)
        self.assertEqual(get(page_size=1,release_id=62,evidence_id=token).status_code,409)
        self.assertIn("REPEATABLE READ READ ONLY",self.db.execute.call_args_list[0].args[0])

    def test_index_has_independent_version_bound_proof(self):
        path="/api/v2/ads/hour-index"
        response=self.client.get(path,params=ARGS)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers["cache-control"],"no-store")
        pin=response.json()["evidence_id"]
        self.current.return_value=dict(CTX,release_id=62)
        self.assertEqual(self.client.get(path,params={**ARGS,"release_id":62,"evidence_id":pin}).status_code,409)


if __name__=="__main__":
    unittest.main()
