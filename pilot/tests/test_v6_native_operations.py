"""OpenAPI #1 group ledger: source rows, scope and seven-shard completeness."""
from dataclasses import replace
from datetime import date, datetime, timedelta
import os
import unittest
from unittest.mock import Mock, patch

import v6_ad_facts as facts
import v6_ad_routes as ads
from v6_data_routes import public
from v6_execution_routes import _select
import v6_focus as focus
from v6_metrics import InvalidEvidence, PT, bounds
import v6_native_operations as native
from v6_store import Page, canonical, connect, digest, ingest, install, inspect_batch


SCOPE = ("GOTONOVO-US",6508,"98765432")
CAMPAIGN,GROUP = "81","82"
DAY = date(2026,12,6)
NEXT = DAY+timedelta(days=1)
STAMP = bounds(DAY)[1]+timedelta(hours=2)
CTX = dict(store_id=SCOPE[0],sid=SCOPE[1],scope_id=focus.data_scope(SCOPE[1]),
           stage="preview",release_kind="focus",release_id=focus.MIN_RELEASE,
           first=DAY-timedelta(days=360),last=NEXT,published=STAMP)
ROLES = ads.VARIANTS[ads.LOG]
DSN = os.getenv("RUIYI_V6_INTEGRATION_DSN")


def field(code,value):
    return dict(code=code,value=value)


def operation(role="campaigns",**args):
    code="BUDGET_AMOUNT" if role=="campaigns" else "BID_AMOUNT"
    record=dict(profile_id=SCOPE[2],sponsored_type="sp",campaign_id=CAMPAIGN,
                ad_group_id=None if role=="campaigns" else GROUP,
                object_id={"campaigns":CAMPAIGN,"adGroups":GROUP}.get(role,"83"),
                campaign_name="Shower",ad_group_name="Black",object_name="faucet",
                user_name="Private Operator",user_id="4563217",
                operate_time=str(DAY)+" 13:02:01",operate_type=role,
                change_type="update",function_name="TimingTactics",
                operate_before=[field(code,"12.00")],operate_after=[field(code,"18.00")])
    if role.startswith("negative"):
        record.update(change_type="create",function_name="history",operate_before=[],
                      operate_after=[field("NAME","faucet"),field("STATUS","CREATED")])
    record.update(args)
    return record


def batches(day=DAY,empty=False,stamp=STAMP):
    return {(day,ads.LOG,role):ads.Batch(day,ads.LOG,role,
            state="empty" if empty else "captured",batch_id=digest(str(day)+role),
            scope_id=digest(role),received_at=stamp,first_received_at=stamp,
            contract_version="fixture",source="response",rows=0 if empty else 10,
            reason="intraday_as_of_release" if day==stamp.astimezone(PT).date() else None)
            for role in ROLES}


def projected(record,page=1,row=1,day=DAY,refs=None):
    role=record["operate_type"]
    ref=(refs or batches(day))[day,ads.LOG,role]
    rows=[]
    for i,(business,x) in enumerate(facts._events(record,{"operate_type":role},ref.batch_id,page,row),1):
        rows.append((business,ref.batch_id,ref.scope_id,role,x["event_id"],
                     datetime.fromisoformat(x["occurred_at"]),ref.received_at,str(record["campaign_id"]),
                     x["ad_group_id"],x["object_type"],x["object_id"],x["action_type"],
                     x["execution_source"],x["field_changed"],x["before_value"],x["after_value"],
                     x["context_note"],x["negative_match_type"],True,canonical(record) if i==1 else None))
    return rows


def page(role,entries,*,first=DAY,last=DAY):
    ids={"profile_id","campaign_id","ad_group_id","object_id","user_id"}
    entries=[{k:int(v) if k in ids and v is not None else v for k,v in row.items()} for row in entries]
    request=dict(sid=SCOPE[1],offset=0,length=1000,start_date=str(first),end_date=str(last),
                 sponsored_type="sp",operate_type=role,log_source="all")
    body=canonical(dict(code=0,data=entries,total=len(entries))).encode()
    return Page.parse(dict(endpoint=ads.LOG,request=request,profile_id=SCOPE[2],
                           total=len(entries),records=len(entries),page=1,sha256=digest(body),
                           observed=STAMP.isoformat()),body)


class NativeOperations(unittest.TestCase):
    def test_incomplete_authorized_day_keeps_only_seven_receipt_states(self):
        db=Mock()
        refs=batches(empty=True)
        missing=NEXT,ads.LOG,"negativeTargets"
        refs.update(batches(NEXT))
        refs[missing]=ads.Batch(*missing)
        role=NEXT,ads.LOG,"campaigns"
        first=STAMP-timedelta(hours=1)
        refs[role]=replace(refs[role],first_received_at=first,received_at=first)
        db.execute.return_value=[(r.batch_id,r.scope_id,r.variant,DAY,DAY,r.state,r.received_at,r.contract_version)
                                 for r in refs.values() if r.day==DAY]
        with patch.object(focus,"independent",return_value=True),patch.object(native,"bound",return_value=SCOPE), \
             patch.object(ads,"select_batches",return_value=refs) as read, \
             patch.object(native,"_originals",return_value=[]) as originals:
            for start in (DAY,NEXT):
                coverage=[]
                data=native.read(db,CTX,SCOPE,start,NEXT,CAMPAIGN,GROUP,campaign_access=True,
                                 withheld_days=[],receipt_days=coverage)
                if start==DAY:
                    self.assertEqual(data["days"],[str(DAY)])
                    self.assertTrue(data["receipts"][0]["empty"])
                    self.assertTrue(all(p["status"]=="empty" for p in coverage[0]["parts"]))
                else:
                    self.assertIsNone(data)
                self.assertEqual(coverage[-1]["day"],str(NEXT))
                parts=coverage[-1]["parts"]
                self.assertEqual([p["part"] for p in parts],list(ROLES))
                self.assertEqual(parts[-1],dict(status="missing",part="negativeTargets",received_at=None))
                self.assertEqual(parts[0]["received_at"],first)
                self.assertEqual(sum(p["status"]=="captured" for p in parts),6)
                self.assertNotRegex(str(parts),"batch_id|scope_id|profile_id|rows|private")
            self.assertEqual(read.call_count,2)
            self.assertEqual(originals.call_count,1)
            self.assertEqual(originals.call_args.args[2],{})
            with self.assertRaises(InvalidEvidence):
                native.read(db,CTX,SCOPE,DAY,NEXT,CAMPAIGN,GROUP,campaign_access=False,receipt_days=[])

    def read(self,rows=(),*,refs=None,start=DAY,end=DAY,wide=True,ctx=CTX,group=GROUP,periods=None,alter=None):
        self.db=Mock()
        refs=refs if refs is not None else batches()
        by_id={r.batch_id:r for r in refs.values()}
        def execute(sql,args):
            if sql==native._ROWS:
                return rows
            self.assertEqual(sql,native._PERIODS)
            self.assertEqual((args["store"],args["sid"],args["profile"]),SCOPE)
            self.assertEqual((args["endpoint"],args["published"]),(ads.LOG,ctx["published"]))
            self.assertEqual(args["bids"],sorted(set(args["bids"])))
            result=[]
            for bid in args["bids"]:
                r=by_id[bid]
                first,last=(periods or {}).get(bid,(r.day,r.day))
                result.append((bid,r.scope_id,r.variant,first,last,r.state,r.received_at,r.contract_version))
            return alter(result) if alter else result
        self.db.execute.side_effect=execute
        with patch.object(focus,"independent",return_value=True), patch.object(native,"bound",return_value=SCOPE), \
             patch.object(ads,"select_batches",return_value=refs) as select:
            result=native.read(self.db,ctx,SCOPE,start,end,CAMPAIGN,group,campaign_access=wide)
            select.assert_called_once_with(self.db,ctx,start,end,SCOPE[2],[ads.LOG])
            return result

    def test_unchanged_log_is_visible_without_creating_a_budget_delta(self):
        row=operation(operate_after=[field("BUDGET_AMOUNT","12.00")])
        result=self.read(projected(row))
        self.assertEqual((result["unique_events"],result["total"]),(1,0))
        item=result["operations"]["items"][0]
        self.assertEqual((item["log_note"],item["action_types"]),("unchanged",["OTHER"]))
        self.assertIsNone(self.read(projected(operation()))["items"][0]["log_note"])

    def test_categories_do_not_count_context_as_a_different_edit(self):
        for old,new in (("ENABLED","ENABLED"),("enabled","ENABLED"),("ENABLED",None),
                        (None,"PAUSED"),("ENABLED","UNKNOWN"),("ENABLED","PAUSED")):
            with self.subTest(old=old,new=new):
                raw=operation("adGroups",function_name="WebPage",
                    operate_before=[field("DEFAULT_BID_AMOUNT","1.00"),field("STATUS",old)],
                    operate_after=[field("DEFAULT_BID_AMOUNT","1.10"),field("STATUS",new)])
                result=self.read(projected(raw),wide=False)
                bid,=result["items"]
                detail,=result["operations"]["items"]
                self.assertEqual((result["unique_events"],bid["event_id"]),(1,detail["event_id"]))
                self.assertEqual(detail["categories"],["bid","state"] if old=="ENABLED" and
                                 new=="PAUSED" else ["bid"])
                self.assertEqual((detail["fields"][1]["before"],detail["fields"][1]["after"]),(old,new))
                self.assertTrue(all(x["changed"] is None for x in detail["fields"]))
                self.assertIsNone(bid["success"])

    def test_only_comparable_update_values_change_placement_filters(self):
        for change,a,b,valid in (("create",None,"10",False),("delete","10",None,False),
                ("archive","10","0",False),("update","010.0","10.000",False),
                ("update","10%","15",False),("update",None,"15%",False),
                ("update","0%",None,False),("update","5","6",True),
                ("update","1%","1.000000000001%",True)):
            with self.subTest(change=change,a=a,b=b):
                raw=operation(change_type=change,
                    operate_before=[field("PLACEMENT_TOP",a)] if a else [],
                    operate_after=[field("PLACEMENT_TOP",b)] if b else [])
                detail,=self.read(projected(raw))["operations"]["items"]
                self.assertEqual("placement" in detail["categories"],valid)
                self.assertEqual(detail["source_change"],change)
                self.assertEqual((detail["fields"][0]["before"],detail["fields"][0]["after"]),(a,b))

    def test_budget_flag_is_not_a_budget_amount_and_history_keeps_its_name(self):
        raw=operation(function_name="history",operate_before=[field("IN_BUDGET","false")],
                      operate_after=[field("IN_BUDGET","true")])
        output=self.read(projected(raw))
        self.assertEqual(output["total"],0)
        item,=output["operations"]["items"]
        self.assertEqual(item["source"],"历史记录")
        self.assertEqual(item["categories"],["budget_state"])
        self.assertEqual(item["fields"],[dict(label="预算内标记",before="false",after="true",changed=None)])
        self.assertIsNone(item["success"])

    def test_dates_and_portfolio_are_bounded_to_authorized_campaigns(self):
        row=operation(function_name="WebPage",operate_before=[],
                      operate_after=[field("PORTFOLIO_ID","9007199254740993"),field("START_DATE","20261101")])
        item,=self.read(projected(row))["operations"]["items"]
        self.assertEqual([(x['label'],x['before'],x['after']) for x in item['fields']],
                         [("广告组合 ID",None,"9007199254740993"),("开始日期",None,"20261101")])
        self.assertFalse(native._fields(row,[])[0])
        row["operate_after"]=[field('PORTFOLIO_ID',SCOPE[2]),field('IN_BUDGET','private'),
                              field('PORTFOLIO_ID','12@13'),field('START_DATE','20261301')]
        self.assertFalse(native._fields(row,[SCOPE[2]],campaign=True)[0])

    def test_multi_field_row_shared_once_and_identical_second_distinct(self):
        raw=operation()
        for code in ("PLACEMENT_TOP","PLACEMENT_REST_OF_SEARCH","PLACEMENT_PRODUCT_PAGE"):
            raw["operate_before"].append(field(code,"0"))
            raw["operate_after"].append(field(code,"20"))
        rows=projected(raw)+projected(operation(function_name="WebPage"),row=2)
        result=self.read(rows[::-1])
        self.assertEqual((result["source"],result["status"],result["unique_events"],result["total"]),
                         ("lingxing-openapi","ready",2,2))
        self.assertEqual(result,self.read(rows))
        item=next(x for x in result["items"] if x["row"]==1)
        self.assertEqual((item["kind"],item["before"],item["after"],item["source"]),
                         ("budget","12.00","18.00","分时策略"))
        self.assertIsNone(item["success"])
        self.assertIsNone(item["changed"])
        self.assertIsNone(item["group_id"])
        self.assertEqual(public(item)["occurred_at"],str(DAY)+"T13:02:01-08:00")
        self.assertEqual(len({x["event_id"] for x in result["items"]}),2)
        self.assertRegex(item["event_id"],"^[a-f0-9]{64}$")
        detail,=result["operations"]["items"]
        self.assertEqual((detail["event_id"],detail["shared_event"],detail["categories"],len(detail["fields"])),
                         (item["event_id"],True,["budget","placement"],4))
        self.assertEqual(detail["action_types"],["DAYPART_BUDGET","PLACEMENT_ADJUST"])
        exposed=canonical(public(result))
        for secret in (SCOPE[2],rows[0][1],rows[0][2],raw["user_name"],raw["user_id"],"user_name","user_id"):
            self.assertNotIn(secret,exposed)

    def test_authorized_group_bids_select_as_existing_projection(self):
        rows=projected(operation("adGroups",ad_group_id=None))+projected(operation("keywords"))
        rows+=projected(operation("targets",function_name="WebPage",operate_before=[]))
        result=self.read(rows,wide=False)
        args=self.db.execute.call_args.args[1]
        self.assertEqual((args["wide"],args["group"],args["profile"]),(False,GROUP,SCOPE[2]))
        self.assertEqual(result["items"],_select(result["items"],DAY,DAY,"SP",CAMPAIGN,GROUP,
                                               campaign_access=False))
        by_kind={i["object_type"]:i for i in result["items"]}
        self.assertEqual(set(by_kind),{"keyword","group","product_target"})
        self.assertEqual(by_kind["keyword"]["action_types"],["DAYPART_BID"])
        self.assertIsNone(by_kind["product_target"]["before"])
        self.assertEqual(by_kind["product_target"]["action_types"],["BID_CHANGE"])
        self.assertEqual(result["operations"]["total"],0)

    def test_negative_never_infers_historical_match_or_success(self):
        raw=operation("negativeKeywords",object_name=None)
        detail,=self.read(projected(raw),wide=False)["operations"]["items"]
        self.assertEqual((detail["target_label"],detail["source_change"],detail["action_types"]),
                         ("faucet","create",["NEGATIVE_ADD"]))
        self.assertIn("negative",detail["categories"])
        self.assertIsNone(detail["match_type"])
        self.assertIsNone(detail["success"])
        for code,expected in (("negativeExact","否定精准"),("negativePhrase","否定词组"),("exact",None)):
            pair=field("MATCH_TYPE",code)
            record={**raw,"operate_after":raw["operate_after"]+[pair]}
            self.assertEqual(self.read(projected(record))["operations"]["items"][0]["match_type"],expected)
        removed=operation("negativeTargets",change_type="update",operate_before=[field("STATUS","ENABLED")],
                          operate_after=[field("STATUS","ARCHIVED")])
        self.assertEqual(self.read(projected(removed))["operations"]["items"][0]["action_types"],
                         ["NEGATIVE_REMOVE"])

    def test_suppress_personnel_unknown_fields_and_private_labels(self):
        raw=operation("negativeKeywords",campaign_name="Private Operator",ad_group_name="label 4563217",
                      object_name="https://example.invalid",operate_after=[field("NAME",SCOPE[2]),
                      field("STATUS","ENABLED"),field("REMARK","non-public")])
        detail,=self.read(projected(raw))["operations"]["items"]
        self.assertIsNone(detail["target_label"])
        self.assertIsNone(detail["campaign_name"])
        self.assertIsNone(detail["group_name"])
        self.assertEqual(detail["omitted_fields"],2)
        self.assertEqual([item["label"] for item in detail["fields"]],["状态"])
        self.assertNotIn("non-public",canonical(public(detail)))

    def test_missing_shard_does_not_claim_empty_or_complete(self):
        for kind in ROLES:
            refs=batches()
            key=(DAY,ads.LOG,kind)
            for updates in (dict(state="missing"),dict(state="intraday_only"),dict(source="extracted")):
                missing={**refs,key:replace(refs[key],**updates)}
                self.assertIsNone(self.read(refs=missing))
                self.db.execute.assert_not_called()
                result=self.read(refs=missing|batches(NEXT,empty=True),end=NEXT)
                self.assertEqual(result["status"],"partial")
                self.assertEqual(result["days"],[str(NEXT)])
                self.assertEqual(result["intraday_days"],[str(NEXT)])
                self.assertEqual(result["first_day"],str(NEXT))
                self.assertEqual(result["last_day"],str(NEXT))
                self.assertEqual(result["receipts"],[dict(day=str(NEXT),received_at=STAMP,intraday=True,
                                                            basis="daily",empty=True)])
        result=self.read(refs=batches(empty=True))
        self.db.execute.assert_called_once()
        self.assertEqual(self.db.execute.call_args.args[0],native._PERIODS)
        self.assertTrue(result["receipts"][0]["empty"])
        self.assertEqual((result["status"],result["total"],result["operations"]["items"]),("no_record",0,[]))

    def test_reject_conflicts_out_of_release_wrong_scope_and_missing_projection(self):
        key=(DAY,ads.LOG,"keywords")
        refs=batches()
        for updates in (dict(state="conflict"),dict(state="unprojected"),dict(rows=0),
                        dict(received_at=STAMP+timedelta(seconds=1)),dict(first_received_at=bounds(DAY)[0]),
                        dict(day=NEXT),dict(source=None),dict(batch_id=refs[DAY,ads.LOG,"campaigns"].batch_id)):
            with self.subTest(updates=updates),self.assertRaises(InvalidEvidence):
                self.read(refs={**refs,key:replace(refs[key],**updates)})
        for ctx in ({**CTX,"stage":"live"},{**CTX,"release_kind":"legacy"},
                    {**CTX,"scope_id":digest("other")},{**CTX,"first":NEXT}):
            with self.assertRaises(InvalidEvidence):
                self.read(ctx=ctx)
        with self.assertRaises(InvalidEvidence):
            self.read(group=None)
        with self.assertRaises(InvalidEvidence):
            self.read(wide=1)

    def test_one_contract_per_day_including_empty_shards(self):
        refs=batches(empty=True)
        key=(DAY,ads.LOG,"negativeTargets")
        for version in (None,""," ","v2"):
            bad={**refs,key:replace(refs[key],contract_version=version)}
            with self.subTest(version=version),self.assertRaises(InvalidEvidence):
                self.read(refs=bad)
        with self.assertRaises(InvalidEvidence):
            self.read(refs={k:replace(r,contract_version="") for k,r in refs.items()})
        other={k:replace(r,contract_version="v2") for k,r in batches(NEXT,empty=True).items()}
        self.assertEqual(self.read(refs=refs|other,end=NEXT)["intraday_days"],[str(NEXT)])

    def test_multiday_batch_can_span_pt_midnight_but_not_close_same_day(self):
        refs=batches(DAY)
        periods={r.batch_id:(DAY,NEXT) for r in refs.values()}
        refs.update({(NEXT,ads.LOG,r.variant):replace(r,day=NEXT,reason="intraday_as_of_release")
                     for r in list(refs.values())})
        result=self.read(refs=refs,end=NEXT,periods=periods)
        self.assertEqual(result["days"],[str(DAY),str(NEXT)])
        self.assertEqual(result["intraday_days"],[str(NEXT)])
        self.assertEqual([r["basis"] for r in result["receipts"]],["range","range"])
        key=(DAY,ads.LOG,"negativeKeywords")
        mixed=replace(refs[key],first_received_at=bounds(DAY)[1]-timedelta(seconds=1))
        with self.assertRaises(InvalidEvidence):
            self.read(refs={**refs,key:mixed},end=NEXT,periods=periods)
        unresolved=replace(mixed,state="intraday_only",reason="post_close_recapture_required")
        self.assertEqual(self.read(refs={**refs,key:unresolved},end=NEXT,periods=periods)["days"],[str(NEXT)])

    def test_two_through_seven_day_originals_keep_unique_rows_and_each_actual_pt_day(self):
        for length in range(2,8):
            with self.subTest(length=length):
                first=DAY-timedelta(days=length-1)
                originals=batches(first)
                refs={(d,ads.LOG,r.variant):replace(r,day=d)
                      for d in native.days(first,DAY) for r in originals.values()}
                periods={r.batch_id:(first,DAY) for r in originals.values()}
                a=operation("keywords",operate_time=str(first)+" 23:59:59")
                b=operation("keywords",operate_time=str(DAY)+" 00:00:00")
                rows=projected(a,day=first,refs=refs)+projected(b,day=DAY,refs=refs,row=2)
                result=self.read(rows[::-1],refs=refs,periods=periods,start=first)
                self.assertEqual(result["unique_events"],2)
                self.assertEqual([x["day"] for x in result["items"]],[str(DAY),str(first)])
                self.assertEqual(len({x["event_id"] for x in result["items"]}),2)
                self.assertEqual(result["days"],list(map(str,native.days(first,DAY))))
                self.assertTrue(all(r["basis"]=="range" and not r["empty"] for r in result["receipts"]))
                self.assertEqual(result["receipts"],result["operations"]["receipts"])
                self.assertEqual(len(self.db.execute.call_args_list),2)
                self.assertEqual(len(self.db.execute.call_args_list[0].args[1]["bids"]),7)
                self.assertIn("d.event_date_pst=p.day",self.db.execute.call_args_list[1].args[0])
                # A reused original position cannot describe two distinct dates.
                with self.assertRaises(InvalidEvidence):
                    self.read(rows[:1]+projected(b,day=DAY,refs=refs),refs=refs,periods=periods,start=first)

    def test_single_selected_day_uses_actual_bounds_without_disclosing_other_days(self):
        first=DAY-timedelta(days=6)
        for empty in (False,True):
            refs=batches(empty=empty)
            periods={r.batch_id:(first,DAY) for r in refs.values()}
            data=self.read(refs=refs,periods=periods,wide=False)
            self.assertEqual(data["receipts"],[dict(day=str(DAY),basis="range",empty=False,
                                                      received_at=STAMP,intraday=False)])
            self.assertEqual(data["status"],"no_record")
            self.assertEqual(data["unique_events"],0)
            encoded=canonical(public(data))
            for private in (str(first),SCOPE[2],"scope_id","batch_id","account_rows","received_rows"):
                self.assertNotIn(private,encoded)
            single=self.read(refs=refs)["receipts"][0]
            self.assertEqual((single["basis"],single["empty"]),("daily",empty))
            mixed=self.read(refs=refs,periods={next(iter(periods)):(first,DAY)})
            self.assertEqual((mixed["receipts"][0]["basis"],mixed["receipts"][0]["empty"]),("mixed",False))

    def test_daily_override_and_missing_role_never_reopen_a_multiday_neighbour(self):
        first=DAY-timedelta(days=2)
        previous=DAY-timedelta(days=1)
        originals=batches(first)
        refs={(d,ads.LOG,r.variant):replace(r,day=d)
              for d in native.days(first,DAY) for r in originals.values()}
        periods={r.batch_id:(first,DAY) for r in originals.values()}
        refs[DAY,ads.LOG,"keywords"]=batches(empty=True)[DAY,ads.LOG,"keywords"]
        ref=refs[previous,ads.LOG,"targets"]
        refs[previous,ads.LOG,"targets"]=replace(ref,state="missing")
        data=self.read(refs=refs,start=first,periods=periods)
        self.assertEqual(data["days"],[str(first),str(DAY)])
        self.assertEqual(data["status"],"partial")
        self.assertEqual([x["basis"] for x in data["receipts"]],["range","mixed"])
        args=self.db.execute.call_args.args[1]
        self.assertNotIn(previous,args["days"])
        self.assertNotIn((DAY,"keywords"),set(zip(args["days"],args["roles"])))
        self.assertIn((first,"keywords"),set(zip(args["days"],args["roles"])))
        unselected=projected(operation("keywords"),day=DAY,refs=originals|batches(DAY))
        with self.assertRaises(InvalidEvidence):
            self.read(unselected,refs=refs,start=first,periods=periods)

    def test_period_evidence_must_cover_each_day_and_match_the_entire_pinned_identity(self):
        for i,value in ((0,digest("wrong")),(1,digest("wrong")), (2,"other"),(3,None),(4,DAY-timedelta(days=1)),
                        (3,NEXT),(4,NEXT+timedelta(days=1)),(5,"empty"),(6,STAMP-timedelta(seconds=1)),(7,"other")):
            def alter(rows):
                rows[0]=(*rows[0][:i],value,*rows[0][i+1:])
                return rows
            with self.subTest(index=i),self.assertRaises(InvalidEvidence):
                self.read(alter=alter)
        for alter in (lambda rows:rows[:-1],lambda rows:rows+rows[:1]):
            with self.assertRaises(InvalidEvidence):
                self.read(alter=alter)
        for predicate in ("b.store_id=%(store)s","b.sid=%(sid)s","b.endpoint=%(endpoint)s",
                          "b.source_kind='response'","b.verified_at<=%(published)s","b.scope->>'profile_id'=%(profile)s"):
            self.assertIn(predicate,native._PERIODS)

    def test_multiday_requests_pass_real_selector_even_for_one_authorized_day(self):
        first=DAY-timedelta(days=4)
        headers,pages,periods=[],[],[]
        for role in ROLES:
            p=page(role,[],first=first,last=DAY)
            _,_,_,_,state,issues=inspect_batch([p],SCOPE[1])
            self.assertEqual(state,"empty",issues)
            request=p.meta["request"]
            scope=dict(ads.scope_of(ads.LOG,request),profile_id=SCOPE[2])
            bid,key=digest(role),digest(canonical(scope))
            headers.append((bid,ads.LOG,key,scope,SCOPE[1],"USD","fixture",STAMP,"response","empty",
                            True,0,0,1,False,first,DAY))
            pages.append((bid,1,request,0,0,STAMP))
            periods.append((bid,key,role,first,DAY,"empty",STAMP,"fixture"))
        db=Mock()
        def query(sql,args):
            if sql==native._PERIODS:
                return periods
            if "FROM v6.ods_response" in sql:
                return pages
            self.assertIn("FROM v6.sys_batch",sql)
            return headers
        db.execute.side_effect=query
        with patch.object(focus,"independent",return_value=True),patch.object(native,"bound",return_value=SCOPE):
            def read():
                return native.read(db,CTX,SCOPE,DAY,DAY,CAMPAIGN,GROUP,campaign_access=True)
            self.assertEqual(read()["receipts"],[dict(day=str(DAY),received_at=STAMP,intraday=False,
                                                      basis="range",empty=False)])
            pages[0][2]["start_date"]=str(DAY)
            with self.assertRaises(InvalidEvidence):
                read()

    def test_repeated_pt_hour_keeps_two_source_offsets_in_instant_order(self):
        day=date(2026,11,1)
        refs=batches(day)
        early=operation(operate_time="2026-11-01T01:55:00-07:00")
        late=operation(operate_time="2026-11-01T01:05:00-08:00")
        rows=projected(early,day=day,refs=refs)+projected(late,row=2,day=day,refs=refs)
        items=public(self.read(rows,start=day,end=day,refs=refs))["items"]
        self.assertEqual([x["occurred_at"] for x in items],[late["operate_time"],early["operate_time"]])
        bad=list(rows[0])
        bad[-1]=canonical(operation(operate_time="2026-11-01 01:55:00"))
        with self.assertRaises(InvalidEvidence):
            self.read([bad],start=day,end=day,refs=refs)

    def test_reject_cross_group_cross_profile_and_disallowed_campaign(self):
        for op,wide in [(operation(),False),(operation(object_id="91"),True),
                        (operation("keywords",ad_group_id="92"),True),
                        (operation("negativeKeywords",ad_group_id=None),True),
                        (operation("adGroups",object_id="92"),False),
                        (operation("targets",profile_id="93"),False),
                        (operation("productAds",campaign_id="95"),False),
                        (operation(sid=0),True),(operation(currency_code="EUR"),True),
                        (operation(report_date=str(NEXT)),True)]:
            with self.subTest(op=op),self.assertRaises(InvalidEvidence):
                self.read(projected(op),wide=wide)

    def test_detect_original_field_mismatch_ordinal_loss_and_timestamp_rewrite(self):
        raw=operation(operate_after=[field("BUDGET_AMOUNT","1.23"),field("STRATEGY","fixed")])
        rows=projected(raw)
        for invalid in (rows[:1],rows[1:],rows+rows[:1]):
            with self.assertRaises(InvalidEvidence):
                self.read(invalid)
        for index,value in ((0,NEXT),(1,digest("other")),(2,digest("wrong")),(3,"keywords"),
                            (4,rows[0][4]+":1"),(5,STAMP),(5,rows[0][5]+timedelta(seconds=1)),
                            (6,STAMP+timedelta(seconds=1)),(11,"OTHER"),(15,"999.99"),
                            (18,False),(19,canonical(operation()))):
            row=list(rows[0])
            row[index]=value
            with self.subTest(index=index),self.assertRaises(InvalidEvidence):
                self.read([row,rows[1]])

    def test_truncate_only_whole_originals(self):
        first=operation(operate_after=[field("BUDGET_AMOUNT","4.50"),field("STRATEGY","fixed")])
        second=operation(operate_time=str(DAY)+" 13:01:00")
        with patch.object(native,"_LIMIT",1):
            result=self.read(projected(first)+projected(second,row=2))
        self.assertEqual((result["status"],result["total"],result["truncated"]),("partial",2,True))
        self.assertEqual(result["items"][0]["event_id"],result["operations"]["items"][0]["event_id"])
        self.assertFalse(result["operations"]["truncated"])

    def test_real_envelope_contract_for_all_shards(self):
        for role in ROLES:
            source=page(role,[operation(role)])
            *_,state,issues=inspect_batch([source],SCOPE[1])
            self.assertEqual(state,"captured",issues)


@unittest.skipUnless(DSN,"requires isolated local test PostgreSQL")
class LedgerPostgres(unittest.TestCase):
    def test_real_ods_selection_scoped_query_replay_and_rollback(self):
        from test_v6_focus_schema import _target
        expected=_target(DSN)
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),(expected,None))
            install(db,*SCOPE[:2])
            for role in ROLES:
                records=[operation(role)]
                if role=="keywords":
                    records.append(operation(role,ad_group_id="94",object_id="95"))
                if role=="negativeKeywords":
                    records.append(operation(role,ad_group_id=None,object_id="96"))
                result=ingest(db,*SCOPE[:2],[page(role,records)])
                self.assertEqual(result["state"],"captured",result)
                projection=facts.project(db,result["batch"])
                self.assertEqual(projection["status"],"projected",projection)
            published=max(STAMP,db.execute("SELECT clock_timestamp()").fetchone()[0])
            ctx={**CTX,"published":published,"last":published.astimezone(PT).date()}
            with patch.object(focus,"independent",return_value=True),patch.object(native,"bound",return_value=SCOPE):
                def read(wide):
                    return native.read(db,ctx,SCOPE,DAY,DAY,CAMPAIGN,GROUP,campaign_access=wide)
                self.assertEqual(read(True)["unique_events"],7)
                coverage=[]
                result=native.read(db,ctx,SCOPE,DAY,DAY,CAMPAIGN,GROUP,campaign_access=True,
                                   receipt_days=coverage,withheld_days=[])
                self.assertEqual(result["unique_events"],7)
                self.assertEqual(coverage,[dict(day=str(DAY),parts=[
                    dict(part=role,status="captured",received_at=STAMP) for role in ROLES])])
                result=read(False)
                self.assertEqual(result["unique_events"],6)
                self.assertTrue(all(x["group_id"]==GROUP for x in result["items"]+result["operations"]["items"]))
                db.execute("""UPDATE v6.dwd_ad_operation_timeline SET after_value='999.99'
                              WHERE ad_group_id=%s AND object_type='KEYWORD'""",(GROUP,))
                with self.assertRaises(InvalidEvidence):
                    read(False)
