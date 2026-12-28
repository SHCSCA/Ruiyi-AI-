import unittest
from contextlib import nullcontext
from unittest.mock import Mock,patch

import httpx
import v6_pc_test as hosted
import v6_pc_relay as relay
from v6_pc_public_code import _bundle


def wire(status,body=b"",headers=None):
    return httpx.Response(status,stream=httpx.ByteStream(body),headers=headers)


class TestRelay(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.body,digest=_bundle("js")
        self.path="/pc-static/"+digest+".js"
        self.tag='W/"'+digest+'.js"'
        self.sent=[]

    async def request(self,upstream,path=None,*,method="GET",content=None,headers=None,owned=lambda:True):
        async def handler(req):
            self.sent.append(req)
            return upstream(req)
        app=relay.Relay(18767,50512,owned)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://localhost:18767") as client:
            with patch.object(httpx,"AsyncHTTPTransport",return_value=httpx.MockTransport(handler)):
                return await client.request(method,path or self.path,headers=headers,content=content)

    async def test_precise_match_auth_and_hash(self):
        received=await self.request(lambda _:wire(304,headers={"etag":self.tag}),headers={"Cookie":"role=qa"})
        self.assertEqual(received.status_code,200)
        self.assertEqual(self.body,received.content)
        self.assertEqual(received.headers["etag"],self.tag)
        self.assertIn("text/javascript",received.headers["content-type"])
        self.assertEqual(self.sent[0].headers["cookie"],"role=qa")
        self.assertEqual(self.sent[0].headers["if-none-match"],self.tag)
        self.assertEqual(self.sent[0].url.host,"127.0.0.1")
        self.assertEqual(self.sent[0].url.port,50512)

    async def test_denied_not_replaced(self):
        for code in [303,401,403,404,429,502,503,200]:
            reply=await self.request(lambda r:wire(code,b"from server",{"location":"/login"}))
            self.assertEqual((reply.status_code,reply.content),(code,b"from server"))
            self.assertEqual(reply.headers["location"],"/login")
        for tags in [[],[("etag",'W/"wrong.js"')],[("etag",self.tag)]*2]:
            reply=await self.request(lambda r:wire(304,headers=tags))
            self.assertEqual(reply.status_code,502)
            self.assertNotEqual(reply.content,self.body)
        self.assertEqual(len(self.sent),11)

    async def test_lost_tunnel(self):
        reply=await self.request(lambda r:wire(304),owned=lambda:False)
        self.assertEqual(reply.status_code,503)
        self.assertFalse(self.sent)
        reply=await self.request(lambda r:wire(304,headers={"etag":self.tag}),owned=Mock(side_effect=[True,False]))
        self.assertEqual(reply.status_code,502)

    async def test_conditional_range_other_version_and_queries(self):
        for path,headers in [(self.path,{"If-None-Match":"other"}),(self.path,{"Range":"bytes=0-39"}),
                              (self.path+"?t=1",{}),("/pc-static/"+"0"*64+".js",{}),("/api/list",{})]:
            reply=await self.request(lambda r:wire(304,headers={"ETag":self.tag}),path,headers=headers)
            self.assertEqual(self.sent[-1].headers.get("if-none-match"),headers.get("If-None-Match"))
            self.assertEqual((reply.status_code,reply.content),(304,b""))
        with patch.object(relay,"lookup",return_value=(b"edited",self.tag,"text/javascript")):
            reply=await self.request(lambda r:wire(200,b"origin"))
            self.assertTrue("if-none-match" not in self.sent[-1].headers)
            self.assertEqual(reply.content,b"origin")

    async def test_login_and_dynamic_data(self):
        hdr={"Origin":"http://localhost:18767","cookie":"name=abc","x-csrf-token":"xyz"}
        reply=await self.request(lambda r:wire(200,b"received",[("set-cookie","a=1"),("set-cookie","b=2")]),
                "/api/changes?q=two%20words&q=three",method="POST",content=b'{"ok":false}',headers=hdr)
        self.assertEqual(reply.headers.get_list("set-cookie"),["a=1","b=2"])
        self.assertEqual(reply.content,b"received")
        sent=self.sent[0]
        self.assertEqual(sent.url.raw_path,b"/api/changes?q=two%20words&q=three")
        self.assertEqual(sent.headers["host"],"localhost:18767")
        self.assertEqual((sent.method,sent.content),("POST",b'{"ok":false}'))
        for name,v in hdr.items():
            self.assertEqual(sent.headers[name],v)
        await self.request(lambda r:wire(200,b"[]"),"/api/list")
        self.assertNotIn("cookie",self.sent[1].headers)
        self.assertEqual(len(self.sent),2)

    async def test_no_replay(self):
        def gone(req):
            raise httpx.ReadError("private_details")
        reply=await self.request(gone,"/login",method="POST",content=b"name=qa")
        self.assertEqual(len(self.sent),1)
        self.assertEqual(reply.status_code,502)
        self.assertNotIn("private_details",reply.text)
        self.assertEqual(reply.headers["cache-control"],"no-store")

    async def test_never_public(self):
        for port,dest in [(18765,50964),(18766,18766),(18767,80)]:
            with self.assertRaises(ValueError):
                relay.Relay(port,dest,lambda:True)
        for headers in [{"Host":"elsewhere.test:18767"},{"Host":"127.0.0.1:18766"},{"Connection":"cookie"}]:
            reply=await self.request(lambda r:wire(200),headers=headers)
            self.assertGreaterEqual(reply.status_code,400)
        self.assertFalse(self.sent)

    def test_pc_uses_one_private_link(self):
        gateway=Mock()
        gateway.connected.return_value=nullcontext()
        candidate=Mock()
        candidate.getsockname.return_value=("127.0.0.1",56401)
        control=Mock()
        control.poll.return_value=None
        forward=Mock()
        forward.poll.return_value=0
        reconnect=Mock(review=True)
        with patch.object(hosted,"local_socket",return_value=nullcontext(candidate)) as allocate, \
             patch.object(hosted,"forward_link",return_value=nullcontext(forward)) as link,patch("builtins.print"):
            with self.assertRaises(hosted.SSHExit) as ended:
                hosted._forward_session([],"srv",18767,control,55933,reconnect,gateway=gateway)
            self.assertEqual(ended.exception.code,0)
            allocate.assert_called_once_with(0)
            link.assert_called_once_with([],"srv",56401,"127.0.0.1:55933",control=control)
            gateway.connected.assert_called_once_with(56401,control,forward)
