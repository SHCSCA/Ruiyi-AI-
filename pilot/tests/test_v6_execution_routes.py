"""Synthetic raw receipts and API boundaries. No credentials or live data."""
from contextlib import nullcontext
from datetime import date, datetime, timezone, timedelta
from unittest.mock import MagicMock,patch
import os
from pathlib import Path
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient
import v6_execution_routes as ex
from v6_metrics import InvalidEvidence
from v6_store import canonical, digest

SHOP="GOTONOVO-US"
SCOPE=(SHOP,1,"987654321")
D=date(2026,12,14)
T=datetime(2026,12,15,2,28,51,tzinfo=timezone.utc)
CTX=dict(store_id=SHOP,sid=1,stage="preview",release_id=1,published=T-timedelta(days=1),
         first=D-timedelta(days=365),last=D)
PATH="/api/v2/ads/execution-evidence"
PARAMS=dict(store_id=SHOP,release_id=1)


def source(**kw):
    return {**dict(id=121,log_type="api_log",local_time="2026-12-14 01:22:33",campaignId="230",
                  adGroupId=None,sponsored_type="sb",operate_object="campaign",
                  from_source="分时策略",old_logs=["预算 : 1.0"],new_logs=["预算 : 1.00"],
                  code="SUCCESS",user_name="Private_Name",remark="Private_Remark",campaigns_name="demo"),**kw}


def sample(at=T,rows=None,*,kind="budget",day=D,outer=None,inner=None):
    if rows is None:rows=[source()]
    f=dict(profile_id=SCOPE[2],order=[],report_date=f"{day} - {day}",log_type="api_log",operate_type=[kind])
    if kind=="budget":
        f.update(campaign_id=["230"],module_name=["TimingTactics"])
    attrs=dict(query=dict(f,page=1),at=at.isoformat())
    body=dict(success=True,code=1,recordsFiltered=len(rows),data=rows)
    body.update(inner or {})
    raw=canonical({**dict(success=True,code=1,data=body),**(outer or {})}).encode()
    sha=digest(raw)
    oid=digest(canonical([SHOP,"lingxing-mcp",ex.LOG,sha,attrs]))
    key=digest(canonical([*SCOPE,ex.LOG,f,[[at.isoformat(),sha]]]))
    cap=(key,day,day,at,at,at,"checked" if rows else "empty",len(rows),1,f)
    page=(1,len(rows),oid,raw,sha,at,attrs)
    records=[(oid,*r) for r in ex.business(body,ex.LOG,SHOP,SCOPE[2],day,day)]
    return cap,[page],{1:records}


def bid(**fields):
    return source(**dict(dict(operate_object="keyword",adGroupId="61",keywordId="90071992547409930001",
                              expression="shower head",entity_type="词组匹配",
                              old_logs=["竞价 : 1.00"],new_logs=["竞价 : 2.00"]),**fields))


class Execution(unittest.TestCase):
    def test_explicit_scope_on_both_envelopes_and_rows_even_when_empty(self):
        valid=dict(sid=str(SCOPE[1]),profile_id=int(SCOPE[2]),currency_code="USD",report_date=str(D),
                   store_country="US",store_name=SHOP.lower())
        self.assertEqual(ex._verified(SCOPE,*sample(rows=[],outer=valid,inner=valid)),[])
        self.assertEqual(len(ex._verified(SCOPE,*sample(rows=[source(**valid)],
                         outer=dict(valid,report_date=f"{D} - {D}"),inner=valid))),1)
        for fields in (dict(report_date=str(D-timedelta(days=1))),dict(currency_code="EUR"),
                       dict(sid=2),dict(sid=True),dict(sid="01")):
            for layer in ("outer","inner","row"):
                proof=sample(rows=[source(**fields)]) if layer=="row" else sample(rows=[],**{layer:fields})
                with self.subTest(layer=layer,change=fields),self.assertRaises(InvalidEvidence):
                    ex._verified(SCOPE,*proof)
        for extra in (dict(profileId="5"),dict(profile_id="4"),dict(storeName="other"),dict(storeCountry="CA"),
                      dict(code=True)):
            with self.subTest(change=extra),self.assertRaises(InvalidEvidence):
                ex._verified(SCOPE,*sample(rows=[],outer=extra))

    def test_private_labels_are_suppressed_before_public_rendering(self):
        from v6_data_routes import public
        for field in ("user_name","operator","employee_name","remark","user_email","operator_email"):
            data=bid(expression="hidden label",ad_groups_name="group hidden label",campaigns_name="hidden label",
                     **{field:"hidden label"})
            item,=ex._verified(SCOPE,*sample(kind="bid",rows=[data]))
            self.assertEqual([item[k] for k in ("target_label","group_name","campaign_name")],[None]*3)
            self.assertNotIn("hidden label",str(public(item)))
            self.assertEqual(set(public(item)),set(item))
            self.assertNotIn("_facts",str(public(item)))
        row=bid(expression="https://invalid.example",campaigns_name="Private_Remark",ad_groups_name="name@example.com")
        item,=ex._verified(SCOPE,*sample(kind="bid",rows=[row]))
        self.assertEqual([item[k] for k in ("target_label","group_name","campaign_name")],[None]*3)

    def test_amount_aliases_do_not_hide_a_placeholder_or_repeat(self):
        from test_v6_operation_summary import render
        for kind,labels in (("budget",("每日预算","预算")),("bid",("竞价","出价")),("bid",("出价","默认竞价"))):
            first,second=labels
            for value in ("--","—","待核","","0","广告组默认竞价"):
                raw=dict(old_logs=[first+" : 20",second+"："+value],new_logs=[first+" : 40"])
                with self.subTest(kind=kind,labels=labels,value=value):
                    item,=ex._verified(SCOPE,*sample(kind=kind,rows=[source(**raw)]))
                    self.assertIsNone(item["before"])
                    self.assertIsNone(item["changed"])
                    self.assertTrue(all(f["changed"] is None for f in render(**raw)["fields"]))

    def test_repeated_receipt_cannot_erase_a_prior_field_or_invent_a_conflict(self):
        def read(minutes,lines):
            return ex._verified(SCOPE,*sample(T+timedelta(minutes=minutes),kind="bid",
                rows=[bid(new_logs=lines)]))[0]
        prior=read(0,["竞价 : 2","状态 : 暂停","商品页面 : 15.00%"])
        equal=read(1,["商品页面 : 15%","出价 : 2.00","状态 : 暂停"])
        brief=read(2,["竞价 : 2.0"])
        stored,=ex._merge([prior,equal,brief])
        self.assertEqual(stored,brief)
        for changed in ("状态 : 启用","商品页面 : 15","商品页面 : 16%"):
            with self.subTest(changed=changed),self.assertRaises(InvalidEvidence):
                ex._merge([stored,read(3,["竞价 : 2",changed])])

    def test_exact_keyword_auto_and_product_targets_with_inherited_bid(self):
        rows=[]
        for i in range(40):
            fields=dict(id=101+i)
            if i in (0,23,24,25,26):
                fields["old_logs"]=["竞价 : 广告组默认竞价"]
            if i>=23:
                auto=i<33
                fields.update(keywordId=None,targetId=str(90071992547409930100+i),
                              operate_object="auto_target" if auto else "product_target",
                              targeting_text="紧密匹配" if auto else 'asin="B0DMNL6PGS"',
                              exp_type="queryHighRelMatches" if auto else "asinSameAs",exp_value="private_value")
            rows.append(bid(**fields))
        events=ex._verified(SCOPE,*sample(rows=rows,kind="bid"))
        self.assertEqual([e["object_type"] for e in events],["keyword"]*23+["auto_target"]*10+["product_target"]*7)
        self.assertEqual([e["target_label"] for e in events],["shower head"]*23+["紧密匹配"]*10+['asin="B0DMNL6PGS"']*7)
        self.assertEqual([e["match_type"] for e in events],["词组匹配"]*23+[None]*17)
        self.assertEqual(events[0]["object_id"],"90071992547409930001")
        self.assertEqual(events[-1]["object_id"],str(90071992547409930139))
        self.assertNotIn("private_value",str(events))
        self.assertNotIn(SCOPE[2],str(events))
        self.assertEqual(sum(e["changed"] is True for e in events),35)
        self.assertEqual(sum(e["before_basis"]=="group_default" for e in events),5)
        for event in events:
            self.assertFalse(event["time_ambiguous"])
            self.assertIsNone(event["after_basis"])
            if event["before_basis"]=="group_default":
                self.assertIsNone(event["before"])
                self.assertIsNone(event["changed"])
        self.assertEqual(len(ex._merge(events+events)),40)

    def test_default_is_exact_unique_and_bid_only(self):
        default="竞价 : 广告组默认竞价"
        for lines in ([default,default],[default,"竞价 : 5"],["出价 : 1",default],
                      [default,"竞价：待确认"],["出价 : 广告组默认竞价"],["竞价 : 广告组默认竞价 1.20"],
                      ["广告组默认竞价"],["竞价 : 默认竞价"],[],None):
            with self.subTest(lines=lines):
                item,=ex._verified(SCOPE,*sample(rows=[bid(old_logs=lines)],kind="bid"))
                self.assertIsNone(item["before_basis"])
                self.assertIsNone(item["before"])
                self.assertIsNone(item["changed"])
        item,=ex._verified(SCOPE,*sample(rows=[bid(new_logs=["其他字段 : 已启用",default])],kind="bid"))
        self.assertEqual((item["after_basis"],item["after"],item["changed"]),("group_default",None,None))
        budget,=ex._verified(SCOPE,*sample(rows=[source(old_logs=[default])]))
        self.assertIsNone(budget["before_basis"])
        self.assertEqual(budget["object_id"],"230")

    def test_explicit_outcomes_only_and_non_numeric_old_price_remains_unknown(self):
        for code,expected in (("SUCCESS",True),("FAIL",False),("FAILURE",None),("FAILED",None),
                              ("PENDING",None),(0,None),("",None),(None,None)):
            raw=bid(code=code)
            if code is None:del raw["code"]
            event,=ex._verified(SCOPE,*sample(rows=[raw],kind="bid"))
            self.assertIs(event["success"],expected)
            self.assertIs(event["changed"],True if expected is True else None)
        event,=ex._verified(SCOPE,*sample(rows=[bid(old_logs=None)],kind="bid"))
        self.assertIsNone(event["changed"])
        self.assertIsNone(event["before_basis"])

    def test_wall_clock_causality_dst_and_both_fold_occurrences(self):
        def one(local,received):
            day=date.fromisoformat(local[:10])
            return ex._verified(SCOPE,*sample(at=datetime.fromisoformat(received),day=day,
                                rows=[source(local_time=local)]))[0]
        for local,received in [
            ("2026-12-14 23:59:59","2026-12-15T02:28:51+00:00"),
            ("2026-03-08 02:15:00","2026-03-08T18:00:00+00:00"),
            ("2026-11-01 01:30:00","2026-11-01T08:29:59+00:00")]:
            with self.subTest(local=local),self.assertRaises(InvalidEvidence):
                one(local,received)
        for received in ("2026-11-01T08:30:00+00:00","2026-11-01T09:45:00+00:00"):
            event=one("2026-11-01 01:30:00",received)
            self.assertTrue(event["time_ambiguous"])
            self.assertEqual(event["local_time"],"2026-11-01 01:30:00")
        self.assertFalse(one("2026-03-08 03:00:00","2026-03-08T10:00:00+00:00")["time_ambiguous"])

    def test_sbv_target_identity_redaction_and_conflict_protection(self):
        self.assertIn("WHEN 'sbv' THEN 'SB'",ex._CATALOG)
        for field in ("expression","targeting_text","entity_type","exp_type","exp_value","keywordId","targetId"):
            self.assertIn("raw_payload->",ex._CATALOG)
            self.assertIn("'"+field+"'",ex._CATALOG)
        row=bid(operate_object="product_target",keywordId=None,targetId=456,sponsored_type="sbv",
                targeting_text="authorization: private",exp_value="never echo")
        event,=ex._verified(SCOPE,*sample(kind="bid",rows=[row]))
        self.assertEqual((event["ad_type"],event["object_type"],event["object_id"]),("SB","product_target","456"))
        self.assertIsNone(event["target_label"])
        self.assertNotIn("private",str(event))
        self.assertEqual(ex._select([event],D,D,"SB","230","61"),[event])
        for field,value in (("object_id","66"),("object_type","auto_target"),("target_label","other"),
                            ("match_type","精准匹配"),("before_basis","group_default"),("after_basis","group_default"),
                            ("success",None)):
            with self.subTest(field=field),self.assertRaises(InvalidEvidence):
                ex._merge([event,{**event,field:value}])
        for invalid in (True,"01","other",SCOPE[2],-2):
            with self.subTest(invalid=invalid),self.assertRaises(InvalidEvidence):
                ex._verified(SCOPE,*sample(kind="bid",rows=[dict(row,targetId=invalid)]))
        for missing in (None,"","0",0):
            item,=ex._verified(SCOPE,*sample(kind="bid",rows=[dict(row,targetId=missing)]))
            self.assertIsNone(item["object_id"])

    def test_exact_verification_and_redaction(self):
        event,=ex._verified(SCOPE,*sample())
        self.assertEqual((event["before"],event["after"],event["changed"]),("1.0","1.00",False))
        self.assertNotIn("Private_",str(event))
        self.assertNotIn(SCOPE[2],str(event))
        self.assertEqual(ex._verified(SCOPE,*sample(rows=[])),[])

    def test_replay_and_conflict(self):
        a=ex._verified(SCOPE,*sample())
        b=ex._verified(SCOPE,*sample(at=T+timedelta(minutes=1)))
        self.assertEqual(ex._merge(a+b+a),b)
        with self.assertRaises(InvalidEvidence):
            ex._merge(a+[dict(b[0],after="9.99")])

    def test_payload_or_receipt_tamper_drops_capture(self):
        for i,v in [(0,2),(1,0),(2,"x"),(3,b'{}'),(4,"y"),(5,T-timedelta(days=1)),(6,{})]:
            cap,pages,rows=sample()
            page=list(pages[0]);page[i]=v
            with self.assertRaises(InvalidEvidence):
                ex._verified(SCOPE,cap,[page],rows)
        cap,pages,rows=sample()
        rows[1][0][-1]['old_logs']=['预算 : 3']
        with self.assertRaises(InvalidEvidence):
            ex._verified(SCOPE,cap,pages,rows)
        with self.assertRaises(InvalidEvidence):
            ex._verified(SCOPE,*sample(rows=[source(),source()]))

    def test_invalid_time_or_wrong_activity(self):
        for change in (dict(campaignId='999'),dict(local_time='2026-12-14 19:99:00'),
                       dict(adGroupId="61"),dict(from_source="网页操作")):
            with self.assertRaises((InvalidEvidence,ValueError)):
                ex._verified(SCOPE,*sample(rows=[source(**change)]))

    def test_numeric_equality_unknown_and_unsuccessful(self):
        for old,new,code,want in [(['每日预算 : 0'],['每日预算 : 1'],'SUCCESS',True),
                                   (['预算 : 99'],['预算 : 1'],'FAIL',None),
                                   (['出价 : 5'],['预算 : 1'],'SUCCESS',None),
                                   (['预算 : 1','预算 : 4'],[], 'SUCCESS',None)]:
            event,=ex._verified(SCOPE,*sample(rows=[source(old_logs=old,new_logs=new,code=code)]))
            self.assertIs(event['changed'],want)

    def test_group_filters_do_not_take_sibling_or_foreign_activity(self):
        item,=ex._verified(SCOPE,*sample())
        selected=dict(item,group_id="61",object_type="keyword")
        other=dict(selected,group_id="62")
        rows=[item,selected,other,dict(item,campaign_id="231"),dict(item,ad_type="SP")]
        self.assertEqual(ex._select(rows,D,D,"SB","230","61"),[item,selected])

    def test_query_filter_guards_and_pg_snapshot(self):
        app=FastAPI()
        app.include_router(ex.router)
        client=TestClient(app)
        db=MagicMock()
        with patch.object(ex,"connect",return_value=nullcontext(db)) as conn,patch.object(ex,"current",return_value=CTX),patch.object(ex,"read",return_value={"items":[]}):
            for change in [dict(release_id=[1,1]),dict(profile_id="0"),dict(start_date="2026-10-01"),
                           dict(start_date=D-timedelta(days=366),end_date=D),
                           dict(group_id="2"),dict(kind="bid"),dict(ad_type="sb")]:
                self.assertEqual(client.get(PATH,params={**PARAMS,**change}).status_code,422)
            self.assertEqual(client.get(PATH,params=dict(PARAMS,store_id="other")).status_code,403)
            conn.assert_not_called()
            self.assertEqual(client.get(PATH,params=PARAMS).headers['cache-control'],'no-store')
            db.execute.assert_called_once_with('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')

    def test_release_dates_guard_both_feeds_while_all_dates_keeps_null_echo(self):
        import v6_operation_view as view
        app=FastAPI()
        app.include_router(ex.router)
        client=TestClient(app)
        db=MagicMock()
        db.info.dbname=ex.DATABASE
        db.execute.return_value.fetchone.return_value=(True,)
        first,last=CTX["first"],CTX["last"]
        with patch.object(ex,"connect",return_value=nullcontext(db)),patch.object(ex,"current",return_value=CTX), \
             patch.object(ex,"bound",return_value=SCOPE),patch.object(view,"bound",return_value=SCOPE), \
             patch.object(ex,"_history",side_effect=lambda db,scope,base,*args:base) as history, \
             patch.object(view,"_dates",return_value=[]) as dates:
            for start,end in [(first-timedelta(days=1),first),(last,last+timedelta(days=1))]:
                response=client.get(PATH,params=dict(PARAMS,start_date=start,end_date=end))
                self.assertEqual(response.status_code,409)
                self.assertEqual(response.json()["detail"],"outside_release_scope")
            history.assert_not_called()
            dates.assert_not_called()
            result=client.get(PATH,params=PARAMS).json()
            self.assertEqual((result["start_date"],result["end_date"]),(None,None))
            self.assertEqual(history.call_args.args[3:5],(first,last))
            dates.assert_not_called()
            for start,end in [(first,last),(first,first),(last,last)]:
                response=client.get(PATH,params=dict(PARAMS,start_date=start,end_date=end))
                self.assertEqual(response.status_code,200)
                result=response.json()
                self.assertEqual((result["start_date"],result["end_date"]),(str(start),str(end)))
                self.assertEqual(history.call_args.args[3:5],(start,end))
                dates.assert_called_with(db,SCOPE,start,end)


def database(samples, catalog):
    import v6_operation_view as view
    db=MagicMock()
    db.info.dbname=ex.DATABASE
    index={item[0][0]:item for item in samples}
    def query(sql,params=None):
        result=MagicMock()
        if sql==ex._CATALOG:
            result.fetchall.return_value=catalog
        elif sql==ex._CAPTURES:
            result.fetchall.return_value=[index[k][0] for k in params[-1]]
        elif sql==ex._PAGES:
            return [(k,*page) for k in params[-1] for page in index[k][1]]
        elif sql==ex._ROWS:
            return [(k,n,*row) for k in params[-1] for n,rows in index[k][2].items() for row in rows]
        elif sql==view._UNVERIFIED_OVERLAP:
            keys=set(params[-1])
            result.fetchone.return_value=(any(r[2] in keys for _,_,records in samples
                                              for rows in records.values() for r in rows),)
        elif "to_regclass" in sql:
            result.fetchone.return_value=(True,)
        elif "lx_source.binding" in sql:
            result.fetchall.return_value=[SCOPE]
        else:
            raise AssertionError(sql)
        return result
    db.execute.side_effect=query
    return db


def choice(count,total,observed,rows,*samples):
    key=rows[2]
    return (count,True,samples[0][0][0],total,observed,key,rows[-1]['local_time'],True,
            [s[0][0] for s in samples],[s[0][7] for s in samples])


class Catalog(unittest.TestCase):
    def test_shared_id_conflict_stops_supplement_without_losing_primary(self):
        import v6_operation_view as view
        from test_v6_log_supplement import inspect,packet
        row=bid(adGroupId="61",sponsored_type="sp",old_logs=["竞价 : 0.90","状态 : 启用"],
                new_logs=["竞价 : 0.90","状态 : 启用","匹配方式 : 词组匹配"])
        proof=sample(kind="bid",rows=[row])
        db=database([proof],[choice(1,1,1,proof[2][1][0],proof)])
        base=ex.read(db,CTX,D,D,"SP","230","61",SCOPE[2],campaign_access=False)
        self.assertFalse(base["items"][0]["changed"])
        def supplement(**updates):
            capture=dict(inspect([packet([dict(row,**updates)])]),last=T)
            with patch.object(view,"_dates",return_value=[(D,1,True)]),patch.object(view,"_stored",return_value=capture):
                return view.attach(db,CTX,base,SCOPE[2])
        for update in (dict(new_logs=["竞价 : 0.90","状态 : 暂停"]),
                       dict(old_logs=["竞价 : 0.90","状态 : 暂停"]),
                       dict(new_logs=["竞价 : 0.90","匹配类型 : 精准匹配"])):
            with self.subTest(update=update):
                result=supplement(**update)
                self.assertEqual(result,dict(base,operations_error="invalid_operation_receipt"))
        ok=supplement(new_logs=["竞价 : 0.9","状态 : 启用","名称 : new"])
        item,=ok["operations"]["items"]
        self.assertTrue(item["shared_event"])
        self.assertEqual(ok["items"],base["items"])

    def test_timeout_rolls_back_optional_query_not_main_ledger_or_authorization(self):
        from psycopg.errors import QueryCanceled
        import v6_operation_view as view
        db=MagicMock()
        base=dict(start_date=D,end_date=D,store_id=SHOP,release_id=CTX["release_id"],items=[{"proof":"kept"}])
        with patch.object(view,"bound",return_value=SCOPE),patch.object(view,"_operations",
                side_effect=QueryCanceled("private SQL")) as operations:
            result=view.attach(db,CTX,base,SCOPE[2])
            self.assertEqual(result,dict(base,operations_error="operation_query_timeout"))
            self.assertIs(db.transaction.return_value.__exit__.call_args.args[0],QueryCanceled)
            with self.assertRaisesRegex(InvalidEvidence,"store_not_authorized"):
                view.attach(db,CTX,base,"42")
            operations.assert_called_once()

    def test_supplement_checks_the_same_id_before_cross_filter_reassignment(self):
        import v6_operation_view as view
        from test_v6_log_supplement import inspect,packet
        row=bid(from_source="网页操作",adGroupId="88",typeid="90071992547409930001",
                old_logs=["竞价 : 广告组默认竞价","状态 : 启用"],new_logs=["竞价 : 1.50","状态 : 暂停"])
        capture=dict(inspect([packet([row])]),last=T)
        key=capture["events"][0]["event_id"]
        def result(samples,catalog):
            db=database(samples,catalog)
            with patch.object(view,"_dates",return_value=[(D,1,True)]),patch.object(view,"_stored",return_value=capture):
                main=ex.read(db,CTX,D,D,"SB","230","88")
                value=view.attach(db,CTX,main,SCOPE[2])
            scans=[c.args[1] for c in db.execute.call_args_list if c.args[0]==view._UNVERIFIED_OVERLAP]
            self.assertEqual(scans,[] if main["items"] else [(*SCOPE,ex.LOG,[key])])
            return value
        missing=[(0,None,None,None,None,None,None,None,None,None)]
        supplement=result([],missing)
        self.assertEqual(supplement["reason"],"missing_execution_receipts")
        self.assertFalse(supplement["operations"]["items"][0]["shared_event"])
        shared=sample(kind="bid",rows=[row])
        selected=choice(1,1,1,shared[2][1][0],shared)
        correct=result([shared],[selected])
        self.assertTrue(correct["operations"]["items"][0]["shared_event"])
        self.assertEqual(correct["items"][0]["before_basis"],"group_default")
        # Matching provider ID but the primary was excluded by a different
        # group/campaign/channel or business day. No primary item is visible.
        prior=D-timedelta(days=1)
        for change in [dict(adGroupId="99"),dict(campaignId="231"),dict(sponsored_type="sp"),
                       dict(local_time=f"{prior} 23:59:59")]:
            day=prior if "local_time" in change else D
            other=sample(kind="bid",day=day,rows=[dict(row,**change)])
            catalog=missing if day==prior else [(1,True,other[0][0],None,None,None,None,None,None,None)]
            with self.subTest(change=change):
                data=result([other],catalog)
                self.assertEqual(data["items"],[])
                self.assertEqual(data["operations_error"],"invalid_operation_receipt")
                self.assertNotIn("operations",data)
        invalid=list(selected)
        invalid[7]=False
        bad=result([shared],[invalid])
        self.assertEqual(bad["reason"],"invalid_execution_receipt")
        self.assertNotIn("operations",bad)
        with patch.object(ex,"_MAX_INPUT",0):
            truncated=result([shared],[selected])
        self.assertEqual(truncated["reason"],"receipt_too_large")
        self.assertNotIn("operations",truncated)
        with patch.object(view,"_MAX_DISPLAY",0):
            db=database([],missing)
            with patch.object(view,"_dates",return_value=[(D,1,True)]),patch.object(view,"_stored",return_value=capture):
                base=ex.read(db,CTX,D,D)
                data=view.attach(db,CTX,base,None)
            self.assertTrue(data["operations"]["truncated"])
            self.assertNotIn(view._UNVERIFIED_OVERLAP,[c.args[0] for c in db.execute.call_args_list])

    def test_default_and_missing_amount_cannot_silently_merge(self):
        old=sample(kind="bid",rows=[bid(old_logs=[])])
        new=sample(at=T+timedelta(minutes=1),kind="bid",rows=[bid(old_logs=["竞价 : 广告组默认竞价"])])
        result=ex.read(database([old,new],[choice(2,1,2,new[2][1][0],new,old)]),CTX)
        self.assertEqual((result["status"],result["reason"]),("unavailable","invalid_execution_receipt"))
        self.assertEqual(result["items"],[])
        result=ex.read(database([new],[choice(2,1,2,new[2][1][0],new)]),CTX)
        self.assertEqual((result["total"],result["repeated_observations"]),(1,1))
        self.assertEqual(result["items"][0]["before_basis"],"group_default")

    def test_hourly_repeats_do_not_displace_disappeared_events_or_force_page_replay(self):
        both=sample(rows=[source(),source(id=201,local_time='2026-12-14 18:00:00')])
        latest=sample(at=T+timedelta(hours=7))
        rows=[choice(600,2,30000,both[2][1][1],both),choice(600,2,30000,latest[2][1][0],latest)]
        with patch.object(ex,"_MAX_INPUT",3),patch.object(ex,"_MAX_CAPTURES",2):
            result=ex.read(database([both,latest],rows),CTX)
        self.assertEqual(result["status"],"ready")
        self.assertEqual((result["total"],result["repeated_observations"]),(2,29998))
        self.assertEqual((result["captures"],result["verified_captures"]),(600,2))
        self.assertEqual([x["received_at"] for x in result["items"]],[T,T+timedelta(hours=7)])
        self.assertEqual(result["last_day"],str(D))
        self.assertFalse(result["truncated"])

    def test_same_receipt_costs_once_and_over_limit_batch_cannot_leak_extra_rows(self):
        both=sample(rows=[source(),source(id=201)])
        older=sample(at=T-timedelta(minutes=1),rows=[source(id=202)])
        chosen=[choice(2,3,3,row,both) for row in both[2][1]]
        with patch.object(ex,"_MAX_INPUT",2):
            result=ex.read(database([both,older],chosen+[choice(2,3,3,older[2][1][0],older)]),CTX)
            self.assertEqual((result['status'],result['total'],len(result['items'])),('partial',3,2))
        with patch.object(ex,"_MAX_ITEMS",1):
            result=ex.read(database([both],chosen[:1]),CTX)
            self.assertEqual((result['status'],result['total'],len(result['items'])),('partial',3,1))
            self.assertEqual(result['items'][0]['event_id'],chosen[0][5])
        with patch.object(ex,"_MAX_INPUT",1),patch.object(ex,"_MAX_ITEMS",1):
            result=ex.read(database([both],chosen[:1]),CTX)
            self.assertTrue(result['truncated'])
            self.assertEqual(result['reason'],'receipt_too_large')

    def test_non_equivalent_or_corrupt_variants_never_pass(self):
        before=sample()
        for price,status in [('1.000','ready'),('3.00','unavailable')]:
            newer=sample(at=T+timedelta(minutes=1),rows=[source(new_logs=['预算 : '+price])])
            picked=choice(2,1,2,newer[2][1][0],newer,before)
            result=ex.read(database([before,newer],[picked]),CTX)
            self.assertEqual(result['status'],status)
            if status=='ready':
                self.assertEqual(result['items'][0]['after'],price)
                self.assertEqual(result['verified_captures'],2)
        for idx,value in [(1,False),(7,False),(6,'2026-12-14 00:00:00')]:
            row=list(choice(1,1,1,before[2][1][0],before))
            row[idx]=value
            result=ex.read(database([before],[row]),CTX)
            self.assertEqual(result['reason'],'invalid_execution_receipt')
            self.assertEqual(result['items'],[])
        row=choice(1,1,1,before[2][1][0],before)
        before[2][1][0][-1]['old_logs']=['预算 : 10000']
        self.assertEqual(ex.read(database([before],[row]),CTX)['reason'],'invalid_execution_receipt')

    def test_scoping_before_limit_and_empty_evidence(self):
        empty=sample(rows=[])
        # No matching ID must not expose unrelated receipts to the application.
        db=database([empty],[(1,True,empty[0][0],None,None,None,None,None,None,None)])
        result=ex.read(db,CTX,D,D,"SB","230","61")
        self.assertEqual((result["status"],result["total"]),("ready",0))
        sql,args=next(call.args for call in db.execute.call_args_list if call.args[0]==ex._CATALOG)
        self.assertEqual((args['start'],args['end'],args['channel'],args['campaign'],args['group']),
                         (D,D,'SB','230','61'))
        self.assertLess(sql.index("WHERE selected"),sql.index("LIMIT %(limit)s"))
        db=database([],[(0,None,None,None,None,None,None,None,None,None)])
        self.assertEqual(ex.read(db,CTX)['reason'],'missing_execution_receipts')
        db=database([],[])
        self.assertEqual(ex.read(db,CTX,profile="123")['reason'],'outside_profile')
        self.assertNotIn(ex._CATALOG,[c.args[0] for c in db.execute.call_args_list])


@unittest.skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"dedicated PG rollback database required")
class PgCatalog(unittest.TestCase):
    def test_filters_before_limits_conflict_screening_and_preservation(self):
        sql=Path(ex.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8")
        with ex.connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
            self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
            db.execute(sql)
            db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                        VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
            def add(n,rows):
                cap,pages,entries=sample(T+timedelta(hours=n),rows)
                key,start,end,first,last,reviewed,state,expected,count,filters=cap
                db.execute("""INSERT INTO lx_source.ad_capture
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s)""",
                       (*SCOPE,key,ex.LOG,start,end,canonical(filters),state,expected,count,first,last,reviewed))
                for page,size,receipt,raw,sha,ts,attrs in pages:
                    db.execute("""INSERT INTO lx_source.receipt
                         (store_id,receipt_id,origin,object_name,acquired_at,content,byte_sha256,attrs)
                         VALUES (%s,%s,'lingxing-mcp',%s,%s,%s,%s,%s::jsonb)""",
                         (SHOP,receipt,ex.LOG,ts,raw,sha,canonical(attrs)))
                    db.execute("INSERT INTO lx_source.ad_page VALUES (%s,%s,%s,%s,%s)",(SHOP,key,receipt,page,size))
                    for oid,num,event,cid,gid,body in entries[page]:
                        db.execute("""INSERT INTO lx_source.ad_row
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                           (SHOP,key,oid,page,num,event,cid,gid,canonical(body)))
            def group(gid,num):
                return source(adGroupId=gid,operate_object="group",id=num)
            add(0,[group('62',88),source()])
            for n in range(1,411):
                add(n,[source()])
            add(411,[group('63',91)])
            with patch.object(ex,"DATABASE",db.info.dbname),patch.object(ex,"bound",return_value=SCOPE), \
                    patch.object(ex,'_MAX_CAPTURES',2),patch.object(ex,'_MAX_INPUT',3):
                result=ex.read(db,CTX,D,D,'SB','230','62')
                self.assertEqual((result['status'],result['total'],result['verified_captures']),('ready',2,2))
                self.assertEqual(result['repeated_observations'],410)
                self.assertEqual(result['captures'],412)
                self.assertEqual(max(x['received_at'] for x in result['items']),T+timedelta(hours=410))
                self.assertEqual(ex.read(db,CTX,D,D,'SP','230')['total'],0)
                self.assertEqual(ex.read(db,CTX,channel='SB',campaign='77')['items'],[])
                self.assertEqual(ex.read(db,CTX)['status'],'partial')
                add(412,[group('64',88)])
                self.assertEqual(ex.read(db,CTX,D,D,'SB','230','62')['reason'],'invalid_execution_receipt')
