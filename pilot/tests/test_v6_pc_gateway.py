"""Loopback gateway. Only the pre-authentication recovery document is local."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase,TestCase
from unittest.mock import Mock,patch
import httpx

from v6_pc_relay import DesktopGateway
import v6_pc_test as hosted

NAV={"Sec-Fetch-Mode":"navigate","Sec-Fetch-Dest":"document","Accept":"text/html"}


class Gateway(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app=DesktopGateway(18766)
        self.web=httpx.AsyncClient(transport=httpx.ASGITransport(self.app),base_url="http://127.0.0.1:18766")
        self.addAsyncCleanup(self.web.aclose)
        self.control=Mock()
        self.forward=Mock()
        self.control.poll.return_value=None
        self.forward.poll.return_value=None
        self.owns=self.enterContext(patch("v6_pc_direct._forward_ready",return_value=True))
        self.requests=[]
        self.before=None

        async def origin(req):
            self.requests.append(req)
            if self.before:
                self.before()
            return httpx.Response(200,stream=httpx.ByteStream(b"online"))

        self.enterContext(patch.object(httpx,"AsyncHTTPTransport",side_effect=lambda **kw:httpx.MockTransport(origin)))

    async def test_recovery_is_only_a_document(self):
        for url in ("/","/workbench?child_asin=unknown","/login?next=secret"):
            response=await self.web.get(url,headers=NAV)
            self.assertEqual(response.status_code,503)
            self.assertIn("pcRecovery",response.text)
            self.assertNotIn("secret",response.text)
            self.assertNotIn("unknown",response.text)
        for method,path in (("GET","/api/list"),("GET","/pc-static/red.js"),("POST","/login"),
                            ("PATCH","/api/profile"),("GET","/workbench%2f"),("GET","/_pc/ready?test=1")):
            r=await self.web.request(method,path,headers=NAV)
            self.assertGreaterEqual(r.status_code,400)
            self.assertNotIn("text/html",r.headers.get("content-type",""))
        self.assertEqual((await self.web.get("/_pc/ready")).status_code,503)
        self.assertFalse(self.requests)

    async def test_swapping_forward_does_not_repeat_post_or_return_old_cookies(self):
        with self.app.connected(50005,self.control,self.forward):
            old=self.app.current
            self.assertEqual((await self.web.get("/_pc/ready")).status_code,204)
            self.assertEqual((await self.web.get("/login")).text,"online")
            with self.assertRaises(RuntimeError):
                with self.app.connected(50006,self.control,self.forward):
                    self.fail("second channel")
            self.before=lambda:setattr(self.forward.poll,"return_value",255)
            r=await self.web.post("/login",content=b"once",headers={"cookie":"test=check"})
            self.assertEqual(r.status_code,502)
            self.assertNotIn("pcRecovery",r.text)
            self.assertEqual((await self.web.get("/_pc/ready")).status_code,503)
        self.assertIsNone(self.app.current)
        self.assertEqual((await self.web.get("/workbench",headers=NAV)).status_code,503)
        self.before=None
        self.forward.poll.return_value=None
        with self.app.connected(50006,self.control,self.forward):
            self.assertFalse(old.owned())
            self.assertEqual((await self.web.get("/_pc/ready")).status_code,204)
            self.assertEqual((await self.web.get("/workbench")).text,"online")
        self.assertEqual([(r.url.port,r.method) for r in self.requests],[(50005,"GET"),(50005,"POST"),(50006,"GET")])
        self.assertNotIn("cookie",self.requests[-1].headers)
        self.assertEqual(self.requests[1].content,b"once")

    async def test_forward_ownership_and_host(self):
        with self.app.connected(50006,self.control,self.forward):
            for host in ("localhost:18767","example.org:18766"):
                self.assertEqual((await self.web.get("/_pc/ready",headers={"Host":host})).status_code,403)
            self.assertEqual((await self.web.post("/_pc/ready")).status_code,404)
            self.owns.return_value=False
            self.assertEqual((await self.web.get("/_pc/ready")).status_code,503)
            self.assertEqual((await self.web.get("/api/products")).status_code,503)
            self.owns.side_effect=RuntimeError("wrong owner")
            self.assertEqual((await self.web.get("/_pc/ready")).status_code,503)
            self.assertIn("pcRecovery",(await self.web.get("/workbench",headers=NAV)).text)
        self.assertEqual(len(self.requests),0)

    async def test_error_is_not_treated_as_completed_stream(self):
        class Broken(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"first"
                raise OSError("dropped")
        async def receive(req):
            return httpx.Response(200,stream=Broken())
        with self.app.connected(50006,self.control,self.forward),patch.object(
                httpx,"AsyncHTTPTransport",return_value=httpx.MockTransport(receive)):
            with self.assertRaisesRegex(RuntimeError,"interrupted_test_server_response"):
                await self.web.get("/api/download")

    async def test_partial_login_is_replaced_before_an_http_success_is_sent(self):
        class HTML(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"<form id='unsafe'>"
                raise httpx.ReadError("dropped")
        calls=[]
        async def origin(req):
            calls.append(req.url.path)
            return httpx.Response(200,headers={"content-type":"text/html; charset=utf-8","content-length":"22"},
                                  stream=HTML() if req.url.path=="/login" else httpx.ByteStream(b"<h1>"))
        with self.app.connected(50006,self.control,self.forward),patch.object(
                httpx,"AsyncHTTPTransport",side_effect=lambda **k:httpx.MockTransport(origin)):
            for path in ("/login?next=hidden","/workbench"):
                r=await self.web.get(path,headers=NAV)
                self.assertEqual(r.status_code,502)
                self.assertIn("pcRecovery",r.text)
                self.assertNotIn("unsafe",r.text)
                self.assertNotIn("hidden",r.text)
        self.assertEqual(calls,["/login","/workbench"])

    async def test_complete_login_keeps_server_headers_and_exact_body(self):
        body=b"<html><form>original from the test server</form></html>"
        async def origin(req):
            return httpx.Response(200,headers={"content-type":"text/html","content-length":str(len(body)),
                     "cache-control":"no-store","x-frame-options":"DENY"},stream=httpx.ByteStream(body))
        with self.app.connected(50006,self.control,self.forward),patch.object(
                httpx,"AsyncHTTPTransport",return_value=httpx.MockTransport(origin)):
            reply=await self.web.get("/login",headers=NAV)
            self.assertEqual(reply.content,body)
            self.assertEqual(reply.headers["x-frame-options"],"DENY")
            self.assertEqual(reply.headers["cache-control"],"no-store")


class Guest(TestCase):
    def test_reconnect_reuses_one_listener_and_only_retries_ssh_exits(self):
        relay=Mock()
        cfg=SimpleNamespace(read_text=lambda **kw:'{"user":"test","endpoint":"test"}')
        work=Mock()
        work.__truediv__=Mock(return_value=cfg)
        with patch("v6_pc_lifetime.bind_child_lifetime"),patch.object(hosted,"private_dir",return_value=work),\
             patch.object(hosted,"_base",return_value=[]),patch.object(hosted,"_desktop",return_value=nullcontext(relay)) as start,\
             patch.object(hosted,"_host_session",side_effect=[hosted.SSHExit(255),hosted.SSHExit(255),None]) as use,\
             patch.object(hosted.time,"sleep") as delay:
            hosted.client(local_code=True)
        start.assert_called_once_with(18766)
        self.assertEqual([call.kwargs.get("gateway") for call in use.call_args_list],[relay]*3)
        self.assertEqual([c.args[0] for c in delay.call_args_list],[1,2])
