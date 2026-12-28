"""The desktop stays open after finite transport failure. A click starts one new budget."""
import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
import threading
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

import httpx

from v6_pc_relay import DesktopGateway
import v6_pc_test as hosted
from v6_pc_direct import Reconnect, SSHExit

NAV={"Sec-Fetch-Mode":"navigate","Sec-Fetch-Dest":"document","Accept":"text/html"}
ACTION={"Sec-Fetch-Site":"same-origin","Origin":"http://127.0.0.1:18766","X-Ruiyi-Retry":"1"}


class Manual(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gateway=DesktopGateway(18766)
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(self.gateway),base_url=ACTION["Origin"])
        self.addAsyncCleanup(self.client.aclose)
        self.worker=threading.Thread(target=self.gateway.wait_for_retry,daemon=True)
        self.worker.start()
        self.addCleanup(self.cleanup_wait)
        for i in range(200):
            if self.gateway._manual():
                break
            await asyncio.sleep(.001)
        self.assertTrue(self.gateway._manual())

    def cleanup_wait(self):
        with self.gateway._lock:
            if self.gateway._retry is not None:
                self.gateway._retry.set()
        self.worker.join(2)
        self.assertFalse(self.worker.is_alive())

    async def test_no_scripted_get_or_wrong_origin_can_wake_a_session(self):
        for _ in range(2):
            probe=await self.client.get("/_pc/ready")
            self.assertEqual(probe.status_code,503)
            self.assertEqual(probe.headers["X-Ruiyi-Reconnect"],"manual")
            r=await self.client.get("/workbench?view=products",headers=NAV)
            self.assertIn("<body data-manual>",r.text)
            self.assertFalse("view=products" in r.text)
        invalid=[("GET","/_pc/reconnect",ACTION,None),("POST","/_pc/reconnect?q=1",ACTION,None),
                 ("POST","/_pc/%72econnect",ACTION,None),("POST","/_pc/reconnect",ACTION,b"x"),
                 ("POST","/_pc/reconnect",{},None)]
        for name,val in [("Origin","http://localhost:18766"),("Origin","null"),("Origin","https://untrusted.invalid"),
                         ("Host","localhost:18767"),("Sec-Fetch-Site","cross-site"),("X-Ruiyi-Retry","no"),
                         ("Cookie","untrusted=1"),("Authorization","untrusted"),
                         ("Transfer-Encoding","chunked")]:
            invalid.append(("POST","/_pc/reconnect",{**ACTION,name:val},None))
        invalid.append(("POST","/_pc/reconnect",[*ACTION.items(),("Origin",ACTION["Origin"])],None))
        for method,path,h,body in invalid:
            r=await self.client.request(method,path,headers=h,content=body)
            self.assertEqual(r.status_code,403)
            self.assertFalse("text/html" in r.headers.get("Content-Type",""))
        self.assertTrue(self.worker.is_alive())
        self.assertTrue(self.gateway._manual())

    async def test_one_intent_one_retry_never_forwarded(self):
        with patch("httpx.AsyncHTTPTransport",side_effect=AssertionError("network")):
            first=await self.client.post("/_pc/reconnect",headers=ACTION)
            self.assertEqual(first.status_code,202)
            self.worker.join(2)
            self.assertFalse(self.worker.is_alive())
            self.assertFalse(self.gateway._manual())
            second=await self.client.post("/_pc/reconnect",headers=ACTION)
            self.assertEqual(second.status_code,409)
            self.assertNotIn("X-Ruiyi-Reconnect",(await self.client.get("/_pc/ready")).headers)
            self.assertNotIn("<body data-manual>",(await self.client.get("/",headers=NAV)).text)
        control,forward=Mock(),Mock()
        control.poll.return_value=forward.poll.return_value=None
        with self.gateway.connected(52000,control,forward):
            with patch("httpx.AsyncHTTPTransport",side_effect=AssertionError("no relay")):
                self.assertEqual((await self.client.post("/_pc/reconnect",headers=ACTION)).status_code,409)
            with self.assertRaisesRegex(RuntimeError,"invalid_reconnect_state"):
                self.gateway.wait_for_retry()


class Launcher(TestCase):
    def run_client(self,events,review=False):
        cfg=SimpleNamespace(read_text=lambda **kw:'{"user":"test","endpoint":"test"}')
        work=Mock()
        work.__truediv__=Mock(return_value=cfg)
        self.gateway=Mock()
        with patch("v6_pc_lifetime.bind_child_lifetime"),patch.object(hosted,"private_dir",return_value=work),\
             patch.object(hosted,"_base",return_value=[]),patch.object(hosted,"_desktop",return_value=nullcontext(self.gateway)),\
             patch.object(hosted,"_host_session",side_effect=events) as session,patch.object(hosted.time,"sleep") as wait:
            self.sessions,self.wait=session,wait
            hosted.client(local_code=True,review=review)

    def test_joins_previous_children_before_rearming_after_exhaustion(self):
        self.run_client([SSHExit(255) for _ in range(len(Reconnect.delays)+2)]+[None])
        self.gateway.wait_for_retry.assert_called_once_with()
        self.assertEqual([c.args[0] for c in self.wait.call_args_list],[*Reconnect.delays,1])
        original=self.sessions.call_args_list[0].args[-1]
        self.assertEqual(original.attempt,len(Reconnect.delays))
        self.assertIsNot(self.sessions.call_args_list[-1].args[-1],original)

    def test_never_rearms_review_or_non_transport_exits(self):
        for status,review in [(255,True),(1,False),(2,False)]:
            with self.assertRaises(SSHExit):
                self.run_client([SSHExit(status)],review)
            self.gateway.wait_for_retry.assert_not_called()
            self.wait.assert_not_called()
        self.run_client([SSHExit(0)])
        self.gateway.wait_for_retry.assert_not_called()
        with self.assertRaises(RuntimeError):
            self.run_client([RuntimeError('database_identity')])
        self.gateway.wait_for_retry.assert_not_called()
