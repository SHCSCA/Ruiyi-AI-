"""Offline checks for single-store MCP reads and safe pagination."""
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
from io import BytesIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,Mock,patch
from urllib.error import HTTPError
from v6_metrics import InvalidEvidence
import v6_lingxing_read as lx

DAY=date(2026,11,29)
PROFILE="410"
SHOP="GOTONOVO-US"
TRACE="a"*32+".1797583745105"
REQUEST="e44751fa-19de-4e54-8102-788fef07aac9"


class Throttle(unittest.TestCase):
    def setUp(self):
        self.events=[]
        def limited(delay,*,diagnostic):
            self.events.append((delay,*diagnostic()))
            raise InvalidEvidence("mcp_rate_limited") from None
        self.cooldown=SimpleNamespace(check=Mock(),limited=Mock(side_effect=limited))
        self.enterContext(patch.dict("sys.modules",v6_mcp_cooldown=self.cooldown))
        self.reader=lx.Reader.__new__(lx.Reader)
        self.reader._headers={}
        self.reader._seq=0
        self.reader._client=Mock()

    def response(self,doc,*,sse=False,retry=None):
        raw=json.dumps(doc,ensure_ascii=False).encode()
        stream=MagicMock(status=200)
        stream.headers={"Content-Type":"text/event-stream" if sse else "application/json",
                        "Retry-After":retry}
        stream.__enter__.return_value=stream
        stream.__iter__.return_value=[b"data: "+raw+b"\n"]
        stream.read.return_value=raw
        self.reader._client.open.return_value=stream

    def tool(self,payload,*,failed=False,retry=None):
        value=payload if isinstance(payload,str) else json.dumps(payload)
        self.response(dict(id=self.reader._seq+1,result=dict(isError=failed,
            content=[dict(type="text",text=value)])),retry=retry)
        return self.reader._tool("help",{})

    def test_delay_or_utc_date_only(self):
        now=datetime(2026,12,18,8,22,30,123456,tzinfo=timezone.utc)
        for header,expected in [("  060 ",60),("0",0),("Fri, 18 Dec 2026 08:23:00 GMT",30),
                                ("Fri, 18 Dec 2026 08:22:00 GMT",0),("Fri, 18 Dec 2026 08:23:00",None),
                                (None,None),("-14",None),("1.5",None),("2"*5000,None),("not a date",None)]:
            self.assertEqual(lx.retry_after_seconds(header,now=now),expected)

    def test_cooldown_before_constructor_and_between_rpcs(self):
        self.cooldown.check.side_effect=InvalidEvidence("mcp_rate_limited")
        with patch.object(lx,"_credential") as credential,patch.object(lx.Reader,"_rpc") as rpc:
            with self.assertRaisesRegex(InvalidEvidence,"^mcp_rate_limited$"):
                lx.Reader()
            rpc.assert_not_called()
            credential.assert_not_called()
        with self.assertRaisesRegex(InvalidEvidence,"^mcp_rate_limited$"):
            self.reader._rpc("tools/list",{})
        self.reader._client.open.assert_not_called()
        self.cooldown.limited.assert_not_called()

    def test_http_429_and_rpc_error_json_and_sse(self):
        client=self.reader._client
        client.open.side_effect=HTTPError(lx.URL,429,"private",{"Retry-After":"123"},None)
        with self.assertRaisesRegex(InvalidEvidence,"^mcp_rate_limited$"):
            self.reader._rpc("initialize",{})
        self.assertEqual(self.events,[(123,"initialize",None,None,None,None)])
        client.open.side_effect=None
        for sse in (True,False):
            self.cooldown.limited.reset_mock()
            self.response(dict(id=self.reader._seq+1,error=dict(code=429,message="private")),sse=sse,retry="90")
            with self.assertRaisesRegex(InvalidEvidence,"^mcp_rate_limited$"):
                self.reader._rpc("tools/list",{})
            self.assertEqual(self.events[-1],(90,"tools/list",None,None,None,None))

    def test_error_wrapper_and_business_rejection_with_no_stale_delay(self):
        error='call failed, status: 429, response: {"code":429,"msg":"认证请求过于频繁，请稍后重试"}'
        for payload,failed,retry in [(error,True,"45"),({"code":429,"success":False},False,None),
                                     ({"code":"429"},True,"33")]:
            self.cooldown.limited.reset_mock()
            with self.assertRaisesRegex(InvalidEvidence,"^mcp_rate_limited$"):
                self.tool(payload,failed=failed,retry=retry)
            self.assertEqual(self.events[-1],(int(retry) if retry else None,"tools/call","help",None,None,None))

    def test_wrapped_error_ids_are_extracted_without_message_request_body_or_name(self):
        payload=dict(code=429,msg="认证请求过于频繁，请稍后重试",traceId=TRACE,
                     requestId=REQUEST,operator="private",remark="private")
        message='call failed, status: 429, response: '+json.dumps(payload,ensure_ascii=False)
        for name,args,target in (("help",{"query":lx.TERM},lx.TERM),
                                 ("search",{"toolId":lx.LOG},lx.LOG),
                                 ("action",{"toolId":lx.CAMPAIGN,"params":{"user":"private"}},lx.CAMPAIGN),
                                 ("help",{"query":"private"},None)):
            result=dict(isError=True,content=[dict(type="text",text=message)])
            self.response(dict(id=self.reader._seq+1,result=result),retry="20")
            with self.assertRaisesRegex(InvalidEvidence,"^mcp_rate_limited$") as error:
                self.reader._tool(name,args)
            self.assertEqual(self.events[-1],(20,"tools/call",name,target,TRACE,REQUEST))
            self.assertNotIn("private",str(error.exception))
        self.assertNotIn("private",str(self.events))
        self.assertNotIn("认证请求",str(self.events))

    def test_http_error_with_header_ids_confirmed_json_and_missing_or_invalid_body(self):
        for raw,headers,expected in (
            (b"bad",{"X-Trace-ID":TRACE,"request-id":REQUEST},(TRACE,REQUEST)),
            (json.dumps(dict(code=429,trace_id=TRACE,requestId=REQUEST)).encode(),{},(TRACE,REQUEST)),
            (json.dumps(dict(code=101,traceId=TRACE)).encode(),{},(None,None)),
            (b"b"*65537,{"x-request-id":REQUEST},(None,REQUEST)),
            (b"bad",{"X-Trace-Id":TRACE,"trace-id":"f"*32+".1234567890123"},(None,None))):
            self.reader._client.open.side_effect=HTTPError(lx.URL,429,"private",headers,BytesIO(raw))
            with self.assertRaisesRegex(InvalidEvidence,"^mcp_rate_limited$"):
                self.reader._rpc("tools/list",{})
            self.assertEqual(self.events[-1],(None,"tools/list",None,None,*expected))

    def test_only_the_confirmed_error_can_supply_an_identifier(self):
        success=dict(code=1,success=True,data={"traceId":TRACE,"code":429})
        self.response(dict(id=1,result=dict(content=[dict(text=json.dumps(success))])))
        self.reader._client.open.return_value.headers.update({"X-Trace-Id":TRACE})
        self.reader._tool("help",{})
        self.assertFalse(self.events)
        with self.assertRaises(InvalidEvidence):
            self.tool(dict(code=429,data={"traceId":TRACE}))
        self.assertEqual(self.events[-1][-2:],(None,None))
        for error in ({"code":429,"msg":"traceId="+TRACE},{"code":429,"traceId":"Bearer "+TRACE},
                      {"code":429,"requestId":"1"*64},{"code":429,"trace_id":"a"*32},
                      {"code":429,"traceId":TRACE+"\\n"},{"code":429,"requestId":"ordinary text"},
                      {"code":429,"traceId":TRACE,"trace_id":"f"*32+".1234567890123"}):
            with self.assertRaises(InvalidEvidence):
                self.tool(error)
            self.assertEqual(self.events[-1][-2:],(None,None))
        self.reader._headers={"X-Mcp-Key":TRACE,"Authorization":"Bearer "+REQUEST}
        with self.assertRaises(InvalidEvidence):
            self.tool(dict(code=429,traceId=TRACE,requestId=REQUEST))
        self.assertEqual(self.events[-1][-2:],(None,None))
        self.reader._headers={}
        for text in ('call failed, status: 429, response: {"code":500,"traceId":"'+TRACE+'"}',
                     'call failed, status: 429, response: {"code":429,"code":429,"traceId":"'+TRACE+'"}',
                     'call failed, status: 429, response: {"code":429,"traceId":"'+TRACE+'"} garbage'):
            with self.assertRaises(InvalidEvidence):
                self.tool(text,failed=True)
            self.assertEqual(self.events[-1][-2:],(None,None))

    def test_only_error_object_fields_or_response_headers_not_rpc_id(self):
        self.response(dict(id=1,error=dict(code=429,traceId=TRACE)),sse=True)
        self.reader._client.open.return_value.headers["X-Request-ID"]=REQUEST
        with self.assertRaises(InvalidEvidence):
            self.reader._rpc("initialize",{})
        self.assertEqual(self.events[-1],(None,"initialize",None,None,TRACE,REQUEST))
        self.response(dict(id=2,error=dict(code=429,message=TRACE),requestId=REQUEST))
        with self.assertRaises(InvalidEvidence):
            self.reader._rpc("initialize",{})
        self.assertEqual(self.events[-1][-2:],(None,None))

    def test_ordinary_values_and_unrelated_failures_never_set_cooldown(self):
        record=dict(code=429,status=429,query="call failed, status: 429, response: ...",clicks=429)
        _,data=self.tool(dict(success=True,code=1,data=record))
        self.assertEqual(data,record)
        for payload,reason in [("429","mcp_tool_unavailable"),("call failed, status: 4290","mcp_tool_unavailable"),
                               (dict(code=500,msg="429"),"mcp_query_rejected")]:
            with self.assertRaisesRegex(InvalidEvidence,"^"+reason+"$"):
                self.tool(payload,failed=isinstance(payload,str))
        self.cooldown.limited.assert_not_called()


class MarketingRead(unittest.TestCase):
    def record(self):
        return dict(profile_id=PROFILE,store_name=SHOP,store_country="US",
                    campaign_id="99",ad_group_id="10",target_id="40")

    def test_filter_scope(self):
        for kind in [lx.GROUP,lx.LOG,lx.TARGET]:
            self.assertEqual(lx.request(kind,PROFILE,DAY,DAY,campaign_id=["99"])["campaign_id"],["99"])
            for ids in ([],["1","1"],["01"],["x"],[1],["1"]*101,None):
                with self.assertRaises(InvalidEvidence):
                    lx.request(kind,PROFILE,DAY,DAY,campaign_id=ids)
        for kind in [lx.CAMPAIGN,lx.KEYWORD,"edit_campaign","ad_auth_shops"]:
            with self.assertRaises(InvalidEvidence):
                lx.request(kind,PROFILE,DAY,DAY,campaign_id=["99"])
        with self.assertRaises(InvalidEvidence):
            lx.request(lx.TARGET,PROFILE,DAY,DAY,profile_ids=[PROFILE,"91"])

    def test_bad_scope_or_unstable_pages_never_start_import(self):
        for change,ids,expected in [({},["97"],"unexpected_campaign"),
                                    ({"profile_id":"411"},["99"],"mcp_profile_mismatch"),
                                    ({"store_name":"other"},["99"],"mcp_profile_mismatch"),
                                    ({"store_country":"CA"},["99"],"mcp_profile_mismatch"),
                                    ({},["99"],"non_unique_ad_page")]:
            db=Mock()
            reader=Mock()
            reader.fetch.return_value=(b"{}",dict(success=True,code=1,recordsFiltered=2,data=[{**self.record(),**change}]))
            with patch.object(lx,'bound',return_value=(SHOP,1,PROFILE)),patch.object(lx.time,'sleep'):
                with self.assertRaisesRegex(InvalidEvidence,expected):
                    lx.capture(db,reader,lx.TARGET,DAY,DAY,campaign_id=ids,max_pages=2)
            db.transaction.assert_not_called()

    def test_reject_secret_keys_in_nested_response(self):
        for key in ["access_token","refresh_token","Authorization","Cookie","password","X-Mcp-Key"]:
            self.assertFalse(lx.clean_keys({"data":[{key:"test"}]}))
        self.assertTrue(lx.clean_keys({"data":[self.record()]}))


class OperationLogs(unittest.TestCase):
    def report(self,*,start=DAY,end=DAY,**changes):
        item=dict(id=122,log_type="api_log",local_time=f"{start} 00:01:02",
                  operate_object="new_event_class",campaignId="81",adGroupId="82")
        item.update(changes)
        data=dict(success=True,code=1,recordsFiltered=1,data=[item])
        return lx.business(data,lx.LOG,SHOP,PROFILE,start,end)[0]

    def test_bound_multiday_filter_and_real_calendar_only(self):
        earlier=DAY-timedelta(days=2)
        q=lx.request(lx.LOG,PROFILE,earlier,DAY,operate_type=["bid","newEvent"],
                     module_name=["TimingTactics"],campaign_id=["100"])
        self.assertEqual(q["report_date"],f"{earlier} - {DAY}")
        lx.verify_filter(lx.LOG,q,PROFILE)
        self.report(start=earlier,local_time=f"{DAY} 23:59:59")
        for name in ("report_date","profile_id","page","log_type","order"):
            with self.subTest(missing=name),self.assertRaises(InvalidEvidence):
                lx.verify_filter(lx.LOG,{k:v for k,v in q.items() if k!=name},PROFILE)
        for value in ("2026-02-29 - 2026-03-01","2024-03-01 - 2024-02-29",
                      "2026-11-29 - 2026-12-32","20261129 - 20261129",str(DAY),"",{},None):
            with self.subTest(period=value),self.assertRaises(InvalidEvidence):
                lx.verify_filter(lx.LOG,dict(q,report_date=value),PROFILE)
        with self.assertRaises(InvalidEvidence):
            lx.request(lx.LOG,PROFILE,DAY,DAY,report_date=f"{earlier} - {DAY}")
        leap=date(2024,2,29)
        self.assertEqual(lx.request(lx.LOG,PROFILE,leap,leap)["report_date"],f"{leap} - {leap}")

    def test_filter_types_do_not_restrict_unknown_operation_names(self):
        q=lx.request(lx.LOG,PROFILE,DAY,DAY)
        for k in ("module_name","operate_type"):
            lx.verify_filter(lx.LOG,{**q,k:["NewCategory","其他操作"]},PROFILE)
            for value in (1,True,None,{},[],"bid",[1],["  "],["a\x00b"],[["bid"]]):
                with self.subTest(field=k,value=value),self.assertRaises(InvalidEvidence):
                    lx.verify_filter(lx.LOG,{**q,k:value},PROFILE)
        for value in ("0","1"):
            lx.verify_filter(lx.LOG,dict(q,show_child=value),PROFILE)
        for value in (True,False,1,0,2,-1,"true",0.0,[],None):
            with self.subTest(flag=value),self.assertRaises(InvalidEvidence):
                lx.verify_filter(lx.LOG,dict(q,show_child=value),PROFILE)
        for overrides in (dict(profile_id=410),dict(profile_id="411"),dict(profile_ids=[PROFILE]),
                          dict(log_type="other"),dict(order=["time"]),dict(page=True)):
            with self.assertRaises(InvalidEvidence):
                lx.verify_filter(lx.LOG,{**q,**overrides},PROFILE)

    def test_valid_wall_clock_without_guessing_which_fold(self):
        spring=date(2026,3,8)
        autumn=date(2026,11,1)
        for day,text in ((spring,"01:59:59"),(spring,"03:00:00"),(autumn,"01:30:00")):
            when=f"{day} {text}"
            record=self.report(start=day,end=day,local_time=when)
            self.assertEqual(record[-1]["local_time"],when)
        for text in ("02:00:00","02:30:30","02:59:59"):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_log_scope"):
                self.report(start=spring,end=spring,local_time=f"{spring} {text}")
        for value in (None,str(DAY),f"{DAY} 24:00:00",f"{DAY} 8:00:00",f"{DAY} 00:70:00",
                      f"{DAY} 00:30:60",f"{DAY} 00:00:00Z",f"{DAY} 00:00:00junk",
                      "2026-11-28 23:59:59","2026-11-30 00:00:00","2026-11-31 12:00:00"):
            with self.subTest(raw=value),self.assertRaises(InvalidEvidence):
                self.report(local_time=value)

    def test_event_identifier_is_lossless_and_shared_across_representations(self):
        value=9876543210123456789012345678901
        numeric=self.report(id=value)
        as_text=self.report(id=str(value))
        self.assertEqual(numeric[1],as_text[1])
        self.assertEqual(numeric[1],lx.digest(lx.canonical([str(value)])))
        self.assertEqual(numeric[2:4],("81","82"))
        for value in (""," ","0001","0"," 12","1\n","+1","1.0","１２","1"*32,
                      True,False,0,-1,1.0,Decimal(1),None,[1],{}):
            with self.subTest(raw=value),self.assertRaises(InvalidEvidence):
                self.report(id=value)

    def test_legacy_missing_fields_are_allowed_but_conflicts_are_rejected(self):
        self.report()
        self.report(profile_id=None,store_country=None,store_name=None)
        self.report(profile_id=int(PROFILE),store_country="US",store_name=SHOP.lower(),unknown="new")
        for changes in (dict(profile_id="411"),dict(profile_id=False),dict(store_country="CA"),
                        dict(store_name="second store"),dict(profile_id=PROFILE,profileId="411"),
                        dict(store_name=SHOP,storeName="other"),dict(store_country="US",storeCountry="UK")):
            with self.subTest(changes=changes),self.assertRaisesRegex(InvalidEvidence,"mcp_profile_mismatch"):
                self.report(**changes)
        data=dict(success=True,code=1,recordsFiltered=0,data=[])
        for bad in ("",None,"0","410,411"):
            with self.assertRaises(InvalidEvidence):
                lx.business(data,lx.LOG,SHOP,bad,DAY,DAY)
