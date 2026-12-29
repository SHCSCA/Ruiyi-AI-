"""Synthetic, read-only PG inputs for the annual OpenAPI day calendar."""
from datetime import date, timedelta
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import v6_annual_native as native
from v6_metrics import InvalidEvidence, bounds
from v6_store import digest


SCOPE=("GOTONOVO-US",67231,"18765432980234128999")
LAST=date(2026,12,14)
DAY=timedelta(days=1)
FIRST=LAST-364*DAY
STAMP=bounds(LAST)[1]+timedelta(hours=1)
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",release_id=541,
         first=FIRST,last=LAST+DAY,closed_through=LAST,published=STAMP)
LOG=("campaigns","adGroups","productAds","keywords","targets","negativeKeywords","negativeTargets")


def roles(i):
    return LOG if i==1 else ("keyword","target") if i in (10,15) else ("",)


class AnnualNative(unittest.TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.readonly=True
        self.options={}
        self.hourly={}
        self.omissions=set()
        self.queries=[]
        self.hidden=set()
        self.enterContext(patch.object(native,"bound",return_value=SCOPE))
        self.select=self.enterContext(patch.object(native.ads,"select_batches",side_effect=self.projected))
        self.daily=self.enterContext(patch.object(native.archive,"daily",side_effect=self.archived))
        self.hours=self.enterContext(patch.object(native.hours,"_headers",side_effect=self.headers))

        def query(sql,args=None):
            self.queries.append((sql,args))
            if sql==native._READ_ONLY:
                return SimpleNamespace(fetchone=lambda:(self.readonly,))
            self.assertEqual(sql,native._LOG_DAYS)
            self.assertEqual(args[1:4],SCOPE)
            picked=json.loads(args[0])
            return [(x["bid"],date.fromisoformat(x["day"]),x["kind"]) for x in picked
                    if (x["day"],x["kind"]) not in self.hidden]
        self.db.execute.side_effect=query

    def put(self,channel,i,state="captured",day=LAST,variant="",**extra):
        self.options[channel,i,day,variant]=dict(state=state,**extra)

    def refs(self,channel,first,last,ids):
        for day in native.days(first,last):
            for endpoint in ids:
                for variant in roles(endpoint):
                    key=channel,endpoint,day,variant
                    if key in self.omissions:
                        continue
                    options=self.options.get(key,{})
                    if options:
                        options=dict(dict(batch_id=digest(str(key)),scope_id=digest(str((channel,endpoint,variant))),
                                          source="response",received_at=STAMP,first_received_at=STAMP,
                                          rows=0 if options["state"]=="empty" else 1),**options)
                    yield native.ads.Batch(day,native.PATHS[endpoint],variant,**options)

    def projected(self,db,ctx,first,last,profile,paths):
        self.assertEqual(profile,SCOPE[2])
        self.assertEqual(set(paths),{native.PATHS[i] for i in (1,4,6,10)})
        return {(r.day,r.endpoint,r.variant):r for r in self.refs("SP",first,last,[1,4,6,10])}

    def archived(self,db,ctx,q,ids):
        self.assertEqual((q.store_id,q.profile_id,q.release_id),(SCOPE[0],SCOPE[2],ctx["release_id"]))
        self.assertEqual(set(ids),{"SP":{3,5,7,8,9},"SB":{1,11,12,13,14,15,16,17},
                                  "SD":{1,19,20,21,22,23,24}}[q.ad_type])
        return list(self.refs(q.ad_type,q.start,q.end,ids))

    def headers(self,db,ctx,i,first,last,profile):
        self.assertEqual(profile,SCOPE[2])
        self.assertIn(i,(26,27,29,34))
        return self.hourly.get(i,{})

    def read(self,first=FIRST,last=LAST,ctx=CTX,scope=SCOPE,now=STAMP):
        return native.calendar(self.db,ctx,scope,first,last,now)

    def state(self,result,key,index=0):
        return next(f for f in result["feeds"] if f["key"]==key)["days"][index]["state"]

    def test_one_year_exact_keys_closed_days_only_and_no_private_identifiers(self):
        result=self.read()
        self.assertEqual(set(result),{"day_count","feeds"})
        self.assertEqual((result["day_count"],len(result["feeds"])),(365,28))
        self.assertEqual(len({x["key"] for x in result["feeds"]}),28)
        for f in result["feeds"]:
            self.assertEqual(set(f),{"key","label","endpoint_id","channel","days"})
            self.assertEqual(f["key"],f["channel"].lower()+"_"+str(f["endpoint_id"]))
            self.assertEqual(f["days"],[dict(day=LAST-i*DAY,state="missing") for i in range(365)])
        names={f["key"]:f["label"] for f in result["feeds"]}
        self.assertEqual(names["sp_3"],"SP 活动日报")
        self.assertIn("创意",names["sb_17"])
        self.assertIn("匹配目标",names["sd_24"])
        self.assertFalse(any(k.startswith("sd_") and "搜索词" in v for k,v in names.items()))
        for k in ("sp_9","sb_16","sd_23"):
            self.assertIn("购买",names[k])
            self.assertNotIn("推广",names[k])
        for k in ("sp_26","sp_27","sp_29","sd_34"):
            self.assertIn("小时回包",names[k])
        self.select.assert_called_once()
        self.assertEqual(self.daily.call_count,3)
        self.assertEqual(self.hours.call_count,4)
        self.assertEqual(len(self.queries),1)
        for value in (*map(str,SCOPE),"rows","amount","profile","batch_id","release_id"):
            self.assertNotIn(value,json.dumps(result,default=str))

    def test_each_log_requires_all_seven_roles_multiday_projection_never_reused(self):
        multi=digest("many days")
        for index in range(3):
            for channel in ("SP","SB","SD"):
                for role in LOG:
                    state="captured" if role=="campaigns" else "empty"
                    self.put(channel,1,state,LAST-index*DAY,role,
                             **({"batch_id":multi,"rows":2} if channel=="SP" and role=="campaigns" else {}))
        self.hidden.add((str(LAST-DAY),"CAMPAIGN"))
        self.options.pop(("SB",1,LAST,"negativeKeywords"))
        self.put("SD",1,"conflict",LAST,"targets")
        result=self.read(LAST-2*DAY)
        self.assertEqual([self.state(result,"sp_1",i) for i in range(3)],["captured","partial","captured"])
        self.assertEqual(self.state(result,"sb_1"),"partial")
        self.assertEqual(self.state(result,"sb_1",1),"captured")
        self.assertEqual(self.state(result,"sd_1"),"conflict")
        self.assertEqual(self.state(result,"sd_1",1),"captured")
        self.assertEqual(len(self.queries),2)
        query,args=self.queries[1]
        self.assertIn("d.event_date_pst=p.day",query)
        self.assertIn("d.scope_id=p.scope",query)
        self.assertIn("d.object_type=p.kind",query)
        self.assertEqual(len(json.loads(args[0])),3)
        self.assertNotIn(multi,json.dumps(result,default=str))

    def test_both_query_roles_required_and_no_fallback_to_other_channels(self):
        for channel,endpoint in (("SP",10),("SB",15)):
            self.put(channel,endpoint,variant="keyword")
            for role in ("keyword","target"):
                self.put(channel,endpoint,"empty",LAST-DAY,role)
            self.put(channel,endpoint,"empty",LAST-2*DAY,"target")
            self.put(channel,endpoint,"captured",LAST-2*DAY,"keyword")
            self.put(channel,endpoint,"captured",LAST-3*DAY,"target")
            self.put(channel,endpoint,"unprojected",LAST-3*DAY,"keyword")
        self.put("SD",24)
        self.put("SP",6)
        self.put("SB",17)
        self.put("SD",21,"empty")
        result=self.read(LAST-3*DAY)
        for key in ("sp_10","sb_15"):
            self.assertEqual([self.state(result,key,i) for i in range(4)],["partial","empty","captured","unprojected"])
        self.assertEqual(self.state(result,"sp_5"),"missing")
        self.assertEqual(self.state(result,"sd_21"),"empty")
        self.assertEqual(self.state(result,"sd_24"),"captured")
        self.assertEqual(self.state(result,"sb_17"),"captured")
        self.assertEqual(self.state(result,"sb_11"),"missing")

    def test_intraday_extraction_conflict_and_true_empty_on_dst_business_date(self):
        fold=date(2026,11,1)
        first,end=bounds(fold)
        self.assertEqual(end-first,timedelta(hours=25))
        self.put("SP",3,day=fold,received_at=end,first_received_at=end)
        self.put("SP",4,day=fold,first_received_at=end-timedelta(minutes=1),received_at=end-timedelta(seconds=1))
        self.put("SP",5,day=fold,first_received_at=first,received_at=end)
        self.put("SB",13,day=fold,source="extracted")
        self.put("SB",12,"empty",day=fold)
        self.put("SD",20,"missing",day=fold,reason="empty_profile_unproven")
        result=self.read(fold,fold)
        self.assertEqual([self.state(result,k) for k in ("sp_3","sp_4","sp_5","sb_13","sb_12","sd_20")],
                         ["captured","intraday_only","conflict","extracted_only","empty","conflict"])

    def test_hours_only_record_observed_campaign_requests(self):
        def mark(i,campaign,status):
            self.hourly.setdefault(i,{})[LAST,SCOPE[2],campaign]=dict(endpoint_id=i,day=str(LAST),
                request_ids=(campaign,),received_at=STAMP.isoformat(),batch_id=digest(campaign),state=status)
        mark(26,"84","captured")
        mark(26,"85","conflict")
        mark(27,"84","captured")
        mark(29,"84","intraday_only")
        mark(34,"84","empty")
        result=self.read(LAST-DAY)
        self.assertEqual([self.state(result,k) for k in ("sp_26","sp_27","sp_29","sd_34")],
                         ["conflict","captured","intraday_only","empty"])
        self.assertEqual(self.state(result,"sp_27",1),"missing")
        self.assertEqual(self.state(result,"sp_5"),"missing")
        for f in result["feeds"]:
            self.assertEqual(set(f["days"][0]),{"day","state"})

    def test_no_date_widening_outside_release_or_before_first_close(self):
        result=self.read(LAST-2*DAY,LAST+DAY,ctx={**CTX,"first":LAST-DAY})
        self.assertEqual(self.select.call_args.args[2:4],(LAST-DAY,LAST))
        for f in result["feeds"]:
            self.assertEqual([item["state"] for item in f["days"]],["outside","missing","missing","outside"])
        self.select.reset_mock()
        self.daily.reset_mock()
        self.hours.reset_mock()
        result=self.read(LAST,LAST,ctx={**CTX,"closed_through":None})
        self.assertTrue(all(f["days"][0]["state"]=="outside" for f in result["feeds"]))
        self.select.assert_not_called()
        self.daily.assert_not_called()
        self.hours.assert_not_called()

    def test_missing_selector_slot_or_same_daily_receipt_reused_is_invalid(self):
        self.omissions.add(("SB",1,LAST,"targets"))
        with self.assertRaises(InvalidEvidence):
            self.read(LAST,LAST)
        self.omissions.clear()
        for day in (LAST,LAST-DAY):
            self.put("SP",3,day=day,batch_id=digest("collision"))
        with self.assertRaises(InvalidEvidence):
            self.read(LAST-DAY)

    def test_invalid_profile_transaction_and_window(self):
        for kw in (dict(first=FIRST-DAY),dict(first=LAST,last=FIRST),
                   dict(scope=(*SCOPE[:2],"22")),dict(ctx={**CTX,"stage":"verified"}),
                   dict(ctx={**CTX,"sid":99}),dict(now=STAMP-timedelta(seconds=1)),
                   dict(now=STAMP.replace(tzinfo=None))):
            with self.assertRaises(InvalidEvidence):
                self.read(**kw)
        self.readonly=False
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.select.assert_not_called()
        self.daily.assert_not_called()
        self.hours.assert_not_called()


class SelectorContract(unittest.TestCase):
    def test_real_selectors_against_one_complete_synthetic_day(self):
        """Exercise all endpoint/variant filters with the actual PG selector code."""
        from dataclasses import astuple
        from lx_collect_routes import Job
        from v6_deployment import DATABASE
        from v6_store import canonical,scope_of

        db=MagicMock()
        db.info.dbname=DATABASE
        batches={}
        for channel in native._DAILY:
            for i in native._DAILY[channel]:
                for role in roles(i):
                    job=Job(i,SCOPE[1],str(LAST),SCOPE[2],
                            sponsored_type=channel.lower() if i==1 else "",
                            operate_type=role if i==1 else "",
                            target_type=role if i in (10,15) else "")
                    params=job.request(100,1,0,None)
                    scope={**scope_of(job.path,params),"profile_id":SCOPE[2]}
                    bid=digest(canonical([channel,i,role]))
                    header=native.ads.Candidate(bid,job.path,digest(canonical(scope)),scope,
                        SCOPE[1],"USD","fixture+ads/3",STAMP,"response","captured",True,1,1,1,False)
                    batches[bid]=(header,params)

        def execute(sql,args=None):
            self.assertRegex(sql.lstrip(),r"^(SELECT|WITH)\b")
            if sql==native._READ_ONLY:
                return SimpleNamespace(fetchone=lambda:(True,))
            if "FROM lx_source.binding" in sql:
                return SimpleNamespace(fetchall=lambda:[SCOPE])
            if "endpoint=ANY" in sql:
                self.assertEqual(args[:2],SCOPE[:2])
                self.assertEqual(args[-2:],(STAMP,STAMP))
                suffix=(LAST,) if "first_day=last_day" in sql else (LAST,LAST)
                return [(*astuple(b),*suffix) for b,_ in batches.values() if b.endpoint in args[2]]
            if "FROM v6.ods_response WHERE batch_id=ANY" in sql:
                return [(bid,1,batches[bid][1],1,1,STAMP) for bid in args[0]]
            if "FROM v6.ods_response p CROSS JOIN LATERAL" in sql:
                self.assertIn("WHERE p.batch_id=ANY(%s::text[])",sql)
                self.assertIn("o.batch_id=p.batch_id AND o.page_no=p.page_no",sql)
                self.assertIn("count(o.row_no)",sql)
                self.assertIn("max(o.row_no)",sql)
                return [(bid,1,batches[bid][1],1,1,STAMP,1,1) for bid in args[0]]
            if sql==native._LOG_DAYS:
                return [(x["bid"],LAST,x["kind"]) for x in json.loads(args[0])]
            if 'FROM v6.dwd_ad_' in sql:
                return [(x["bid"],1,True) for x in json.loads(args[0])]
            if 'FROM origin p GROUP BY p.bid' in sql:
                return [(x["bid"],1,True,True) for x in json.loads(args[0])]
            if 'b.scope->>' in sql and 'p.page_no=1' in sql:
                i=native.archive.ID[args[2]]
                job=Job(i,SCOPE[1],str(LAST),SCOPE[2],campaign_ids=(5678,))
                scope={**scope_of(job.path,job.filters),"profile_id":SCOPE[2]}
                return [(digest(str(i)),LAST,digest(canonical(scope)),scope,STAMP,1,"captured",
                         job.filters,1,1,1,STAMP,1,"response","USD",True,STAMP)]
            self.fail("unexpected query")
        db.execute.side_effect=execute
        with patch.object(native.hours,"eligible_batches",
                          side_effect=lambda db,ctx,i:[(digest(str(i)),1,1)]) as eligible:
            report=native.calendar(db,CTX,SCOPE,LAST-DAY,LAST,STAMP)
        self.assertEqual(eligible.call_count,4)
        for feed in report["feeds"]:
            self.assertEqual([r["state"] for r in feed["days"]],["captured","missing"],feed["key"])
