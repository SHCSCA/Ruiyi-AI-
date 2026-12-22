"""Focused SP group hourly API, with synthetic receipts and real route validation only."""
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from v6_ad_routes import Batch,PRODUCT,Scope
from v6_metrics import PT,bounds
from v6_release import manifest_hash
from v6_store import canonical,digest,scope_of
import v6_focus as focus
import v6_focus_group_hours as view
import v6_ad_hours as hours


PATH="/api/v2/ads/focus-group-hours"
SHOP,SID,PROFILE="GOTONOVO-US",27,"30247168234567891"
CID,GID="99000441234567890","98000441234567890"
OTHER_CID,OTHER_GID="99000441234567899","98123441234567890"
PARENT,CHILD="B0QA000018","B0QA000014"
SIBLING=min(focus.members(PARENT)-{CHILD})
FOREIGN="B0ZZZZZZZZ"
DAY=date(2026,12,20)
LIVE=DAY+timedelta(days=1)
AT=bounds(LIVE)[0]+timedelta(minutes=10)
PIN=focus.MIN_RELEASE+50
PARAMS=dict(store_id=SHOP,release_id=PIN,ad_type="SP",start_date=str(DAY),end_date=str(DAY),
            profile_id=PROFILE,campaign_id=CID,ad_group_id=GID,parent_asin=PARENT,child_asin=CHILD)


def raw(h=1,day=DAY,**updates):
    result=dict(hour=h,profile_id=int(PROFILE),campaign_id=int(CID),group_id=int(GID),
                report_date=str(day),clicks=4,impressions=20,cost=D("1.25"),orders=1,
                sales=D("5"),units=1,same_orders=0,same_units=0,same_sales=0,
                acos=D("0.25"),roas=D("4"),cpc=D("0.3125"),ctr=D("0.20"),cvr=D("0.25"),cpa=D("1.25"))
    return dict(result,**updates)


def header(n=1,day=DAY,at=AT,batch="selected",state="captured",ids=(int(CID),)):
    job=hours.Job(27,SID,str(day),PROFILE,campaign_ids=ids)
    scope=dict(scope_of(job.path,job.filters),profile_id=PROFILE)
    return [digest(batch),day,digest(canonical(scope)),scope,at,n,state,job.filters,n,n,1,at,n,"response","USD",True,at]


class GroupHours(TestCase):
    def setUp(self):
        self.active=self.enterContext(patch.object(focus,"active",return_value=True))
        self.independent=self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(view.settings,"bound",return_value=(SHOP,SID,PROFILE)))
        self.info=SimpleNamespace(dbname=view.settings.DATABASE)
        self.ctx=dict(store_id=SHOP,stage="preview",sid=SID,release_id=PIN,scope_id=focus.data_scope(SID),
            release_kind="focus",first=DAY,last=LIVE,closed_through=DAY,intraday=True,
            published=AT+timedelta(seconds=8),batches={day:digest(str(day)) for day in (DAY,LIVE)})
        self.sign()
        self.current=self.enterContext(patch.object(view,"current",return_value=self.ctx))
        self.connect=self.enterContext(patch.object(view,"connect",return_value=nullcontext(self)))
        self.links=self.enterContext(patch.object(view.settings,"focus_links",side_effect=self.roster))
        self.extend=self.enterContext(patch("v6_group_sources.extend",side_effect=AssertionError("targeted roster")))
        self.linked=True
        self.members=([CHILD,SIBLING],[CHILD])
        self.supplement=None
        self.receipt_state="captured"
        self.rowset=[raw()]
        self.headers=[header()]
        self.daily=self.enterContext(patch.object(hours,"daily",side_effect=self.days))
        self.eligible=self.enterContext(patch.object(hours,"eligible_batches",return_value=[("reference",1,1)]))
        self.daily_row=None
        self.registry=None
        self.calls=[]
        app=FastAPI()
        app.include_router(view.router)
        self.http=self.enterContext(TestClient(app))

    def sign(self):
        self.ctx["manifest_sha256"]=manifest_hash("preview",SHOP,self.ctx["scope_id"],self.ctx["batches"])

    def transaction(self):
        return nullcontext()

    def roster(self,db,ctx,profile,days,q,*,campaign_wide):
        day,=days
        self.assertEqual((db,ctx,profile,q.campaign_id,q.ad_group_id),(self,self.ctx,PROFILE,CID,GID))
        choices={(day,CID,GID):self.members} if self.linked else {}
        receipt=Batch(day,PRODUCT,"",self.receipt_state,digest("membership"),digest("product-scope"),
                        AT,"v3","response",None,2,AT)
        return choices,{day:receipt},({day:self.supplement} if self.supplement else {})

    def days(self,db,ctx,q,ids):
        self.assertEqual((q.profile_id,q.campaign_id,q.ad_group_id,q.start,ids),(PROFILE,CID,GID,q.end,[5]))
        at=AT-timedelta(seconds=10)
        return [Batch(q.start,hours.PATHS[5],"","captured" if self.daily_row else "missing",
                      "reference",digest("ref-scope"),at,"v3","response",None,1,at)]

    def execute(self,sql,args=()):
        if sql.startswith("SET TRANSACTION"):
            self.assertIn("REPEATABLE READ READ ONLY",sql)
            self.calls.append("snapshot")
            return
        if "FROM evidence e" in sql:
            self.assertIn("category='empty'",sql)
            self.assertIn("NOT EXISTS",sql)
            self.assertEqual(args[:5],(27,SHOP,SID,self.ctx["published"],self.ctx["published"]))
            self.calls.append("registry")
            return [(r[0],r[5]) for r in self.headers] if self.registry is None else self.registry
        if "FROM v6.sys_batch b" in sql:
            self.calls.append("hourly")
            self.assertEqual(args[:3],(SHOP,SID,hours.PATHS[27]))
            self.assertEqual(args[3],args[4])
            self.assertEqual(args[-2:],(PROFILE,PROFILE))
            self.assertEqual(args[5:7],(self.ctx["published"],self.ctx["published"]))
            return self.headers
        if "SELECT row_no,raw_payload FROM v6.ods_record" in sql:
            self.assertEqual(args,(self.headers[0][0],))
            self.calls.append("rows")
            return list(enumerate(self.rowset,1))
        if "SELECT raw_payload FROM v6.ods_record" in sql:
            self.assertEqual(args,("reference",PROFILE,CID,GID))
            return [(self.daily_row,)]
        raise AssertionError(sql[:160])

    def get(self,**updates):
        args={**PARAMS,**updates}
        return self.http.get(PATH,params={k:v for k,v in args.items() if v is not None})

    def data(self,**updates):
        reply=self.get(**updates)
        self.assertEqual(reply.status_code,200,reply.text)
        self.assertEqual(reply.headers["cache-control"],"no-store")
        return reply.json()

    def test_single_selected_group_excludes_neighbours_and_private_envelope(self):
        self.headers=[header(3,ids=(int(CID),int(OTHER_CID)))]
        self.rowset+=[raw(group_id=int(OTHER_GID),cost=D("8933.00")),
                      raw(campaign_id=int(OTHER_CID),cost=D("4499.00"))]
        d=self.data(category="shower")
        self.assertEqual(self.calls,["snapshot","registry","hourly","rows"])
        self.assertEqual(self.links.call_args.args[-1].category,"shower")
        self.assertEqual(set(d),set(PARAMS)|{"category","stage","published_at","source","endpoint_id",
            "basis","timezone","source_timezone","attribution_window","currency","evidence_id",
            "received_at","status","intraday","pt_hours","observed_hours","items","group_observed",
            "group_daily","daily_received_at","hourly_minus_daily"})
        self.assertEqual(tuple(d[k] for k in PARAMS),tuple(PARAMS.values()))
        self.assertEqual((d["stage"],d["category"],d["source"],d["endpoint_id"],d["basis"]),
                         ("preview","shower","lingxing-openapi",27,"whole_group"))
        self.assertEqual((d["timezone"],d["source_timezone"],d["attribution_window"],d["currency"]),
                         (PT.key,None,None,"USD"))
        self.assertEqual((d["status"],d["observed_hours"],d["pt_hours"],d["intraday"]),("partial",1,24,False))
        self.assertEqual((d["published_at"],d["received_at"]),("2026-12-21T00:10:08-08:00","2026-12-21T00:10:00-08:00"))
        self.assertEqual([x["hour"] for x in d["items"]],list(range(24)))
        self.assertTrue(all(x["clock_issue"] is None for x in d["items"]))
        self.assertIsNone(d["items"][2]["metrics"])
        metrics=d["items"][1]["metrics"]
        self.assertEqual(metrics["values"]["cost"],"1.25")
        self.assertEqual(metrics["display"],dict(acos="25.00",roas="4.00",cpc="0.31",ctr="20.00",cvr="25.00"))
        self.assertEqual(metrics["sources"]["acos"],"lingxing")
        self.assertEqual(d["group_observed"]["values"]["cost"],"1.25")
        self.assertEqual(d["group_observed"]["sources"]["acos"],"ratio_of_sums")
        self.assertEqual((d["group_daily"],d["hourly_minus_daily"],d["daily_received_at"]),(None,None,None))
        self.assertRegex(d["evidence_id"],"^[a-f0-9]{64}$")
        self.assertNotEqual(self.data()["evidence_id"],d["evidence_id"])
        for secret in (OTHER_CID,OTHER_GID,"8933.00","4499.00",SIBLING,"batch_rows","request_ids",
                       "batch_id","scope_id",self.headers[0][0]):
            self.assertNotIn(secret,str(d))

    def test_no_evidence_no_record_and_explicit_zero_are_distinct(self):
        self.headers=[]
        self.assertEqual(self.data()["status"],"missing")
        self.headers=[header(0,state="empty")]
        empty=self.data()
        self.assertEqual((empty["status"],empty["observed_hours"]),("empty",0))
        self.assertTrue(empty["received_at"])
        self.headers=[header()]
        self.rowset=[raw(group_id=int(OTHER_GID))]
        self.assertEqual(self.data()["status"],"no_record")
        self.rowset=[raw(**dict.fromkeys(hours.BASE,0),acos=None,cpc=None,roas=None)]
        seen=self.data()
        self.assertEqual(seen["observed_hours"],1)
        self.assertEqual(seen["group_observed"]["values"]["cost"],"0")
        self.assertIsNone(seen["group_observed"]["display"]["acos"])
        self.assertIsNone(seen["items"][1]["metrics"]["display"]["roas"])

    def test_live_and_old_intraday_are_not_closed_days(self):
        day=dict(start_date=str(LIVE),end_date=str(LIVE))
        self.headers=[header(day=LIVE)]
        self.rowset=[raw(day=LIVE)]
        self.daily_row=raw(day=LIVE)
        live=self.data(**day)
        self.assertEqual((live["status"],live["intraday"],live["observed_hours"]),("intraday",True,1))
        self.assertIsNone(live["hourly_minus_daily"])
        self.headers=[header(0,day=LIVE,state="empty")]
        live=self.data(**day)
        self.assertEqual((live["status"],live["intraday"]),("empty",True))
        self.headers=[header(at=bounds(DAY)[0]+timedelta(hours=12))]
        old=self.data()
        self.assertEqual((old["status"],old["intraday"],old["received_at"]),("missing",False,None))
        self.assertIsNone(old["group_observed"])
        self.headers=[header(at=bounds(DAY)[0]-timedelta(seconds=1))]
        self.assertEqual(self.data()["status"],"conflict")
        self.headers=[header(day=LIVE,at=AT+timedelta(hours=1))]
        self.assertEqual(self.data(**day)["status"],"conflict")

    def test_ties_damaged_empty_headers_and_bad_rows_do_not_fall_back(self):
        self.headers=[header(),header(batch="tied")]
        self.assertEqual(self.data()["status"],"conflict")
        prior=header(at=AT-timedelta(seconds=30),batch="older")
        self.headers=[header(0,state="empty"),prior]
        self.registry=[(prior[0],1)]
        self.assertEqual(self.data()["status"],"conflict")
        self.registry=None
        self.headers=[header(),prior]
        for row in [raw(group_id=0),raw(profile_id=31),raw(hour=24),raw(clicks=D("1.3")),
                    raw(units=True),raw(group_id=GID),raw(clicks="2"),raw(cost=None),raw(sales=D("-4")),
                    raw(cpa="invalid"),raw(day=LIVE),raw(campaign_id=int(OTHER_CID))]:
            self.rowset=[row]
            bad=self.data()
            self.assertEqual((bad["status"],bad["received_at"],bad["group_observed"]),("conflict",None,None))
        self.headers=[header(2)]
        self.rowset=[raw(),raw()]
        self.assertEqual(self.data()["status"],"conflict")
        self.rowset=[raw(),raw(group_id=int(OTHER_GID),clicks=-3)]
        self.assertEqual(self.data()["status"],"conflict")
        self.assertTrue(all(item["metrics"] is None for item in self.data()["items"]))

    def test_traffic_control_only_for_full_closed_labels_and_independent_matching_summary(self):
        self.rowset=[raw(h) for h in range(24)]
        self.headers=[header(24)]
        self.daily_row=raw(cost=D("30.10"),impressions=478,clicks=98,sales=D("900"))
        d=self.data()
        self.assertEqual((d["status"],d["pt_hours"],d["observed_hours"]),("ready",24,24))
        self.assertEqual(d["group_observed"]["values"]["cost"],"30.00")
        self.assertEqual(d["group_daily"]["values"]["cost"],"30.10")
        self.assertEqual(d["daily_received_at"],"2026-12-21T00:09:50-08:00")
        self.assertEqual(d["hourly_minus_daily"],dict(cost="-0.10",impressions="2",clicks="-2"))
        self.eligible.return_value=[]
        d=self.data()
        self.assertIsNone(d["group_daily"])
        self.assertIsNone(d["hourly_minus_daily"])
        self.eligible.return_value=[("reference",1,1)]
        self.headers=[header(23)]
        self.rowset.pop()
        self.assertIsNone(self.data()["hourly_minus_daily"])
        self.headers=[]
        d=self.data()
        self.assertEqual(d["status"],"missing")
        self.assertTrue(d["group_daily"])

    def test_clocks_on_23_and_25_hour_days_never_claim_a_full_day(self):
        for day,expected,h,issue in [(date(2026,3,8),23,2,"nonexistent_spring_hour"),
                                      (date(2026,11,1),25,1,"ambiguous_fall_hour")]:
            self.ctx["first"]=day
            self.ctx["batches"][day]=digest(str(day))
            self.sign()
            self.headers=[header(24,day=day)]
            self.rowset=[raw(k,day) for k in range(24)]
            self.daily_row=raw(day=day)
            result=self.data(start_date=str(day),end_date=str(day))
            self.assertEqual((result["status"],result["pt_hours"],result["items"][h]["clock_issue"]),
                             ("partial",expected,issue))
            self.assertIsNone(result["hourly_minus_daily"])

    def test_scope_and_version_cannot_be_broadened_by_query_or_targeted_supplements(self):
        for opts in (dict(profile_id="444"),dict(store_id="another"),dict(parent_asin=None,child_asin=None),
                     dict(child_asin=FOREIGN),dict(parent_asin="B0QA000032"),
                     dict(campaign_id=PROFILE),dict(ad_group_id=PROFILE)):
            self.assertEqual(self.get(**opts).status_code,403,opts)
        self.linked=False
        self.assertEqual(self.get().status_code,403)
        self.linked=True
        self.members=([CHILD,FOREIGN],[CHILD])
        self.assertEqual(self.get().status_code,403)
        self.members=([CHILD,SIBLING],[SIBLING])
        self.assertEqual(self.get().status_code,403)
        self.members=([CHILD],[CHILD])
        self.receipt_state='missing'
        self.supplement=dict(targeted_children=1,capture_id=digest("id"),manifest_sha256=digest("proof"),
                             first_seen=AT,last_seen=AT,row_count=1)
        self.assertEqual(self.get().status_code,403)
        self.supplement.update(targeted_children=None,last_seen=AT+timedelta(hours=1))
        self.assertEqual(self.get().status_code,403)
        self.assertNotIn('registry',self.calls)
        self.supplement.update(last_seen=AT)
        self.assertEqual(self.data(child_asin=None)["parent_asin"],PARENT)
        self.assertEqual(self.data(parent_asin=None)["child_asin"],CHILD)
        self.extend.assert_not_called()

    def test_reject_extra_duplicate_empty_numeric_and_unpinned_inputs(self):
        for change in [dict(extra="field"),dict(parent_asin=""),dict(category="other"),
                       dict(ad_type="SB"),dict(start_date=str(LIVE)),dict(start_date="20261220"),
                       dict(release_id="0"+str(PIN)),dict(profile_id=None),dict(profile_id="1.1"),
                       dict(profile_id=["17","18"]),dict(ad_group_id="0"),dict(window=7)]:
            self.assertEqual(self.get(**change).status_code,422,change)
        self.independent.return_value=False
        self.assertEqual(self.get().status_code,403)
        self.connect.assert_not_called()
        self.independent.return_value=True
        self.ctx["release_id"]+=1
        self.assertEqual(self.get().status_code,403)
        self.assertNotIn("registry",self.calls)

    def test_no_grant_from_an_adjacent_day_or_campaign_only_even_for_internal_callers(self):
        from fastapi import HTTPException
        args=dict(PARAMS,start_date=DAY,end_date=LIVE)
        for values in (args,dict(args,ad_group_id=None,end_date=DAY),dict(args,profile_id=None,end_date=DAY)):
            with self.assertRaises(HTTPException) as error:
                view.read(self,self.ctx,view.campaigns.Options(**values))
            self.assertEqual(error.exception.status_code,422)
        self.links.assert_not_called()
        self.assertEqual(self.calls,[])

    def test_no_live_recognition_on_old_legacy_routes_or_other_hour_sources(self):
        self.headers=[header(day=LIVE)]
        self.eligible.return_value=[(digest('selected'),1,1)]
        result=hours._headers(self,self.ctx,27,LIVE,LIVE,PROFILE,CID)
        self.assertEqual(result[LIVE,PROFILE,CID]['state'],'intraday_only')
        for endpoint in (26,29):
            with self.assertRaises(view.InvalidEvidence):
                hours._headers(self,self.ctx,endpoint,LIVE,LIVE,PROFILE,CID,live_group=True)

    def test_mismatched_cpc_and_roas_keep_raw_values_and_withhold_display(self):
        point=view._point(raw(roas=D("99"),cpc=D("77.23")))
        for key,x in (("roas",D("99")),("cpc",D("77.23"))):
            self.assertEqual(point["sources"][key],"unverified_rate")
            self.assertEqual(point["raw_rates"][key],x)
            self.assertIsNone(point["display"][key])
        self.assertIsNone(view._point(raw(sales=0,roas=None))["display"]["roas"])
        self.assertEqual(view._point(raw(roas=D("4.005")))["display"]["roas"],"4.01")
        self.assertIsNone(view._point(raw(cost=0,roas=1))["display"]["roas"])

    def test_rounding_of_hourly_ratios_never_drives_the_subtotal(self):
        self.headers=[header(2)]
        self.rowset=[raw(0,cost=D("1.005"),sales=D("3.00"),acos=D("33.5")),
                     raw(1,cost=D("1.006"),sales=D("1.00"),acos=None)]
        result=self.data()
        self.assertEqual(result["items"][0]["metrics"]["sources"]["acos"],"unverified_scale")
        self.assertIsNone(result["items"][0]["metrics"]["display"]["acos"])
        self.assertIsNone(result["items"][1]["metrics"]["display"]["acos"])
        self.assertEqual(result["group_observed"]["values"]["cost"],"2.011")
        self.assertEqual(result["group_observed"]["display"]["acos"],"50.28")
        self.assertEqual(result["group_observed"]["display"]["roas"],"1.99")
        self.assertEqual(result["group_observed"]["display"]["cpc"],"0.25")
        self.assertIsNone(result["hourly_minus_daily"])


class GroupHoursPostgres(TestCase):
    def test_real_registered_hour_batches_reject_duplicates_and_stale_live_results(self):
        import test_v6_settings_reuse as fixtures
        from lx_contract import V3_VERSION
        from v6_store import Page
        import lx_collect as collect
        case=fixtures.SettingsPostgres()
        self.addCleanup(case.doCleanups)
        case.setUp()
        db=case.db
        clock=db.execute("SELECT clock_timestamp()").fetchone()[0]
        live=clock.astimezone(PT).date()
        day=live-timedelta(days=1)
        ctx=dict(store_id=SHOP,sid=fixtures.SID,first=day,last=live,
                 closed_through=day,intraday=True)
        def stamp():
            ctx["published"]=db.execute("SELECT clock_timestamp()").fetchone()[0]
        def q(d):
            return Scope(d,d,PROFILE,CID,GID,SHOP,PIN)
        def example(d):
            return raw(day=d,roas=D("4.00"),sales=D("5.00"),same_sales=D("0.00"))
        def save(ep,d,rows,at,*,duplicate=False):
            job=hours.Job(ep,fixtures.SID,str(d),PROFILE,campaign_ids=(int(CID),) if ep==27 else ())
            request=job.request(1000,1,0,None)
            body=canonical(dict(code=0,data=rows,total=len(rows))).encode()
            meta=collect._receipt(job,request,at.isoformat(),collect._Progress(),collect._safe_body(body),body,1000)
            page=Page.parse(dict(meta,capture_state="complete"),body)
            info=case.store.ingest(db,SHOP,fixtures.SID,[page],version=V3_VERSION)
            if duplicate:
                self.assertEqual(info["state"],"quarantine",info)
                self.assertIn("duplicate_record",info["issues"]["blocking"])
            else:
                self.assertEqual(info["state"],"captured" if rows else "empty",info)
            stamp()
            return info["batch"]
        save(27,day,[example(day)],bounds(day)[0]+timedelta(hours=10))
        self.assertEqual(view._hourly(db,ctx,q(day))[0],"missing")
        batch=save(27,day,[example(day)],clock)
        state,_,data,key=view._hourly(db,ctx,q(day))
        self.assertEqual((state,key,list(data)),("captured",batch,[1]))
        self.assertEqual(data[1]["cost"],D("1.25"))
        ref={k:v for k,v in example(day).items() if k in (*hours.BASE,"profile_id","campaign_id","report_date")}
        ref["ad_group_id"]=int(GID)
        for key in ("orders","sales","units","same_orders","same_sales","same_units"):
            for window in (1,7,14,30):
                ref[f"{key}_{window}d"]=ref[key]
        bid=save(5,day,[ref],clock)
        summary,received,day_id=view._reference(db,ctx,q(day))
        self.assertEqual((day_id,received,summary["values"]["cost"]),(bid,view.campaigns._pt(clock),D("1.25")))
        pin=ctx.copy()
        save(27,day,[example(day),example(day)],ctx["published"],duplicate=True)
        self.assertEqual(view._hourly(db,ctx,q(day))[0],"conflict")
        # Distinct JSON bodies can repeat the same logical group/hour key.
        save(27,day,[example(day),dict(example(day),clicks=7)],ctx["published"])
        self.assertEqual(view._hourly(db,ctx,q(day))[0],"conflict")
        self.assertEqual(view._hourly(db,pin,q(day))[3],batch)
        save(27,live,[],clock)
        self.assertEqual(view._hourly(db,ctx,q(live))[0],"empty")
        save(27,live,[example(live)],ctx["published"])
        self.assertEqual(view._hourly(db,ctx,q(live))[0],"captured")
        self.assertEqual(hours._headers(db,ctx,27,live,live,PROFILE,CID)[live,PROFILE,CID]["state"],"intraday_only")
