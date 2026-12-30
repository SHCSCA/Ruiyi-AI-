"""Entirely offline. Generated identities, HTTPX mocks, and a fail-closed network fence."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import threading
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import httpx

import m2_dingtalk as wire


def random_value():
    return uuid4().hex


class Transport(TestCase):
    def setUp(self):
        # Even an accidental loss of the injected fake must never leave this process.
        fence=patch.object(httpx.AsyncHTTPTransport,"handle_async_request",
                           side_effect=AssertionError("network disabled"))
        self.network=fence.start()
        self.addCleanup(fence.stop)
        self.config={k:random_value() for k in ("appKey","appSecret","robotCode","corpId")}
        self.actor="u"+random_value()[:8]
        self.address=random_value()
        self.settings=dict(self.config,selfActor=self.actor,selfUserId=self.address)
        self.host=wire.Host("SELF",self.settings)
        self.key,=self.host.targets
        self.identity=random_value()
        self.token=random_value()
        self.receipt=random_value()
        self.fact=dict(id=self.identity,rule="spend",product="测试产品",object="测试活动",
                       actual="$18",standard="$20")
        self.token_result=lambda:httpx.Response(200,json=dict(accessToken=self.token,expireIn=900))
        self.send_result=lambda:httpx.Response(200,json=dict(processQueryKey=self.receipt))
        self.requests=[]
        self.transport=httpx.MockTransport(self.reply)
        self.client=wire.DingTalk(self.host,mock=self.transport)

    def tearDown(self):
        self.network.assert_not_called()

    def reply(self,request):
        self.requests.append(request)
        if str(request.url)==wire.BASE+wire.TOKEN:
            return self.token_result()
        return self.send_result()

    def send(self):
        return self.client.deliver("SELF",self.key,"p0","summary",self.fact)

    def check_status(self,result,status,reason):
        self.assertEqual((result.status,result.reason),(status,reason))
        if status!="accepted":
            self.assertIsNone(result.receipt)
        for secret in (*self.config.values(),self.token,self.address,self.receipt):
            self.assertFalse(secret in repr(result))

    def company(self,mode):
        row=dict(actors=[self.actor],address=self.address,label="仅用于隔离验证")
        return wire.Host(mode,dict(self.config,routes=[row]))

    def test_personal_request_shape_and_obfuscated_receipt(self):
        result=self.send()
        self.check_status(result,"accepted","accepted")
        self.assertTrue(result.receipt==sha256(self.receipt.encode()).hexdigest())
        self.assertEqual(len(self.requests),2)
        token,send=self.requests
        self.assertEqual(str(token.url),"https://api.dingtalk.com/v1.0/oauth2/accessToken")
        self.assertEqual(str(send.url),"https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend")
        for req in self.requests:
            self.assertEqual(req.method,"POST")
            self.assertEqual(req.url.query,b"")
            self.assertEqual(req.extensions["timeout"]["connect"],3)
            self.assertLessEqual(req.extensions["timeout"]["read"],10)
        header="x-acs-dingtalk-access-token"
        self.assertNotIn(header,token.headers)
        self.assertTrue(send.headers.get(header)==self.token)
        self.assertTrue(json.loads(token.content)=={k:self.config[k] for k in ("appKey","appSecret")})
        payload=json.loads(send.content)
        self.assertEqual(set(payload),{"robotCode","msgKey","msgParam","userIds"})
        self.assertTrue(payload["userIds"]==[self.address] and payload["robotCode"]==self.config["robotCode"])
        self.assertEqual(payload["msgKey"],"sampleMarkdown")
        msg=json.loads(payload["msgParam"])
        self.assertTrue(msg["text"].endswith("("+wire.LINK+"/"+self.identity+")"))
        for key in ("object","product","actual","standard"):
            self.assertIn(self.fact[key],msg["text"])

    def test_explicit_rejection_rate_limits_and_unknown_replies(self):
        for code,data,status,reason in [
            (400,{},"failed","rejected"),(401,{},"failed","rejected"),
            (403,{},"failed","rejected"),(429,{},"retry_wait","rate"),
            (408,{},"unknown","uncertain"),(425,{},"unknown","uncertain"),
            (500,{},"unknown","uncertain"),(503,{},"unknown","uncertain"),
            (200,{},"unknown","uncertain"),(200,[],"unknown","uncertain"),
            (200,{"processQueryKey":" "},"unknown","uncertain"),
            (200,{"processQueryKey":"x"*1025},"unknown","uncertain"),
            (201,{"processQueryKey":self.receipt},"unknown","uncertain"),
            (200,{"processQueryKey":self.receipt,"success":False},"unknown","uncertain"),
            (200,{"processQueryKey":self.receipt,"code":"Bad"},"unknown","uncertain"),
            (200,{"invalidStaffIdList":[self.address],"processQueryKey":self.receipt},"failed","invalid"),
            (200,{"flowControlledStaffIdList":[self.address],"processQueryKey":self.receipt},"retry_wait","rate"),
            (200,{"invalidStaffIdList":True},"unknown","uncertain"),
            (200,{"invalidStaffIdList":[self.address],"flowControlledStaffIdList":[self.address]},
             "unknown","uncertain"),
        ]:
            with self.subTest(http_status=code,verdict=status,reason=reason):
                self.requests.clear()
                self.send_result=lambda:httpx.Response(code,json=data)
                self.check_status(self.send(),status,reason)
                self.assertEqual(sum(r.url.path.endswith(wire.SINGLE) for r in self.requests),1)

    def test_empty_truncated_or_oversized_never_means_delivered(self):
        for content in (b"",b"{",b"not json",b"x"*65537):
            self.send_result=lambda:httpx.Response(200,content=content)
            self.check_status(self.send(),"unknown","uncertain")
        self.assertEqual(len(self.requests),5)

    def test_redirect_does_not_escape_the_approved_host(self):
        self.send_result=lambda:httpx.Response(307,headers={"location":"https://invalid.example"})
        self.check_status(self.send(),"unknown","uncertain")
        self.assertEqual(len(self.requests),2)
        self.assertTrue(all(r.url.host=="api.dingtalk.com" for r in self.requests))
        with self.assertRaises(ValueError):
            asyncio.run(self.client._post("https://invalid.example",{}))

    def test_network_classification_no_blind_retry(self):
        for fault,status,reason in [
            (httpx.ConnectError,"retry_wait","connect"),(httpx.ConnectTimeout,"retry_wait","connect"),
            (httpx.ReadTimeout,"unknown","timeout"),(TimeoutError,"unknown","timeout"),
            (httpx.ReadError,"unknown","uncertain"),(httpx.RemoteProtocolError,"unknown","uncertain")
        ]:
            with self.subTest(fault=fault.__name__):
                def fail():
                    raise fault(self.token)
                self.requests.clear()
                self.send_result=fail
                self.check_status(self.send(),status,reason)
                self.assertEqual(sum(r.url.path.endswith(wire.SINGLE) for r in self.requests),1)

    def test_token_error_stops_before_message(self):
        for code,data in [(401,{}),(429,{}),(500,{}),(200,{}),
                          (200,{"accessToken":self.token,"expireIn":True}),
                          (200,{"accessToken":self.token,"expireIn":-1}),
                          (200,{"accessToken":"\r\n","expireIn":60})]:
            self.token_result=lambda:httpx.Response(code,json=data)
            self.check_status(self.send(),"retry_wait","token")
        self.assertEqual(len(self.requests),7)
        self.assertTrue(all(r.url.path.endswith(wire.TOKEN) for r in self.requests))

    def test_token_cache_and_early_refresh_are_serialized(self):
        def concurrent_reads():
            barrier=threading.Barrier(8)
            def read(_):
                barrier.wait(timeout=10)
                return self.client.token()==self.token
            with ThreadPoolExecutor(max_workers=8) as pool:
                self.assertTrue(all(pool.map(read,range(8))))
        with patch.object(wire,"monotonic",return_value=1) as clock:
            concurrent_reads()
            clock.return_value=810
            self.assertTrue(self.client.token()==self.token)
            self.assertEqual(len(self.requests),1)
            clock.return_value=811
            self.token=random_value()
            concurrent_reads()
            self.assertEqual(len(self.requests),2)

    def test_unauthorized_response_invalidates_token_without_replaying_that_send(self):
        self.send_result=lambda:httpx.Response(401)
        self.check_status(self.send(),"failed","rejected")
        self.assertEqual(len(self.requests),2)
        self.token=random_value()
        self.send_result=lambda:httpx.Response(200,json={"processQueryKey":self.receipt})
        self.check_status(self.send(),"accepted","accepted")
        self.assertEqual(len(self.requests),4)
        self.assertTrue(self.requests[-1].headers["x-acs-dingtalk-access-token"]==self.token)

    def test_default_transport_configuration_with_mocked_factory(self):
        with patch.object(httpx,"AsyncHTTPTransport",return_value=self.transport) as factory:
            client=wire.DingTalk(self.host)
            self.check_status(client.deliver("SELF",self.key,"test","minimal",{}),"accepted","accepted")
            self.assertEqual(factory.call_count,2)
            for call in factory.call_args_list:
                self.assertEqual(call.kwargs,dict(retries=0,verify=True,trust_env=False))
        with self.assertRaises(ValueError):
            wire.DingTalk(self.host,mock=object())

    def test_protected_target_and_trial_restrictions(self):
        off=wire.Host("OFF",{})
        for host,mode,key in ((off,"SELF",self.key),(off,"OFF",self.key),
                              (self.host,"TEAM_DM",self.key),(self.host,"GROUP",self.key),
                              (self.host,"SELF",random_value())):
            client=wire.DingTalk(host,mock=self.transport)
            self.check_status(client.deliver(mode,key,"p0","summary",self.fact),"failed","config")
        self.assertFalse(self.requests)
        for extra in ({"routes":[]},{"openConversationId":random_value()},{"webhook":"https://invalid.example"},
                      {"selfUserId":self.address+",second"},{"selfUserId":""}):
            with self.assertRaises(ValueError):
                wire.Host("SELF",{**self.settings,**extra})
        request=str(uuid4())
        trial=wire.Host("SELF",dict(self.settings,trialRequest=request))
        self.assertTrue(trial.allows("SELF",self.key,"test",request))
        self.assertFalse(trial.allows("SELF",self.key,"test",str(uuid4())))
        self.assertFalse(trial.allows("SELF",self.key,"p0",request))
        self.assertNotEqual(trial.version,self.host.version)
        for private in (*self.config.values(),self.address):
            self.assertFalse(private in repr(self.host.targets))

    def test_company_and_minimal_payloads_do_not_leak_personal_details(self):
        for mode in ("TEAM_DM","GROUP","SELF"):
            host=self.host if mode=="SELF" else self.company(mode)
            key,=host.targets
            if mode=="TEAM_DM":
                self.assertEqual(key,self.key)
            if mode=="GROUP":
                self.assertNotEqual(key,self.key)
            if mode!="SELF":
                with self.assertRaises(ValueError):
                    host.payload(mode,key,"test","summary",self.fact,"")
            for kind in ("p0","digest","brief"):
                path,payload=host.payload(mode,key,kind,"minimal" if mode=="SELF" else "summary",self.fact,"")
                self.assertEqual(path,wire.GROUP if mode=="GROUP" else wire.SINGLE)
                self.assertEqual("openConversationId" in payload,mode=="GROUP")
                self.assertEqual("userIds" in payload,mode!="GROUP")
                body=json.loads(payload["msgParam"])["text"]
                self.assertTrue(body.endswith("("+wire.LINK+")"))
                self.assertFalse(any(v in body for v in self.fact.values()))

    def test_injection_truncation_and_fixed_test_template(self):
        long="T"*95
        product="产品\n[打开](https://invalid.example/) @all ** "+long
        _,doc=self.host.payload("SELF",self.key,"p0","summary",dict(self.fact,product=product),"")
        body=json.loads(doc["msgParam"])["text"]
        self.assertEqual(body.count("https://"),1)
        self.assertNotIn("invalid.example",body)
        self.assertNotIn("@all",body)
        self.assertNotIn(long,body)
        with self.assertRaises(ValueError):
            wire.message("SELF","p0","summary",dict(self.fact,id="../not-an-id"))
        fixed=wire.message("SELF","test","summary",self.fact)
        self.assertEqual(fixed,wire.message("SELF","test","minimal",{}))
        self.assertFalse(any(v in str(fixed) for v in self.fact.values()))

    def test_brief_marks_partial_data_honestly(self):
        _,partial,_=wire.message("SELF","brief","summary",dict(complete=False))
        self.assertIn("暂缓判断",partial)
        _,summary,_=wire.message("SELF","brief","summary",dict(complete=True,p0=2,p1=3,sync=4,growth=1))
        self.assertIn("数据待同步 4 项",summary)
        self.assertIn("相关判断已暂缓",summary)
