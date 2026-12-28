"""Synthetic navigation and timer tests for the PC relay's standalone 50x page."""
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from starlette.responses import HTMLResponse

from v6_pc_recovery import recovery_response


NAV = [(b"sec-fetch-mode", b"navigate"), (b"sec-fetch-dest", b"document"),
       (b"accept", b"text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")]


def navigation(path="/workbench", **patch):
    return dict({"type":"http", "method":"GET", "path":path, "raw_path":path.encode(),
                 "headers":NAV, "query_string":b"next=confidential-test-query"}, **patch)


class Recovery(unittest.TestCase):
    def test_exact_document_navigation_only(self):
        for path in ("/", "/workbench", "/login"):
            for status in (502, 503):
                response = recovery_response(navigation(path),status)
                self.assertIsInstance(response, HTMLResponse)
                self.assertEqual(response.status_code,status)
                self.assertIn("text/html", response.media_type)
        self.assertIsNotNone(recovery_response(navigation(headers=NAV[:2]+[(b"Accept", b"TEXT/HTML; q=0.8")])))
        for code in (200, 301, 401, 403, 404, 500, 504):
            self.assertIsNone(recovery_response(navigation(),code))
        invalid = [navigation(s) for s in ("/workbench/", "/login/", "/WORKBENCH", "/login.html",
            "/_pc/ready", "/api/v1/auth/session", "/api/v1/asins", "/pc-static/data.js", "/export.csv")]
        invalid.extend(navigation(method=m) for m in ("POST", "PATCH", "HEAD", "OPTIONS", "CONNECT", "PUT"))
        invalid.extend(navigation(raw_path=p) for p in (b"/%77orkbench", b"//workbench", b"/login"))
        invalid.append(navigation(type="websocket"))
        invalid.extend(navigation(headers=NAV[:i]+NAV[i+1:]) for i in range(3))
        for token in (b"*/*",b"application/json",b"text/html;q=0, */*",b"text/html;q=0.00",b"text/html;q=bad"):
            invalid.append(navigation(headers=NAV[:2]+[(b"accept",token)]))
        for header in ((b"sec-fetch-mode",b"cors"), (b"sec-fetch-dest",b"iframe"), (b"range",b"bytes=0-1"),
                       (b"content-length",b"1"),(b"sec-purpose",b"prefetch"),(b"purpose",b"prefetch")):
            invalid.append(navigation(headers=[h for h in NAV if h[0]!=header[0]]+[header]))
        invalid.append(navigation(headers=NAV+[NAV[0]]))
        for scope in invalid:
            self.assertIsNone(recovery_response(scope),scope)

    def test_no_reflection_cache_forms_or_external_content(self):
        response = recovery_response(navigation("/login",headers=NAV+[
            (b"cookie",b"session=private-test-value"),(b"authorization",b"Bearer confidential-test-token")]))
        self.assertEqual(response.status_code,503)
        self.assertEqual(response.body,recovery_response(navigation()).body)
        self.assertEqual(response.headers["cache-control"],"no-store")
        self.assertEqual(response.headers["referrer-policy"],"no-referrer")
        self.assertEqual(response.headers["x-content-type-options"],"nosniff")
        self.assertEqual(response.headers["x-frame-options"],"DENY")
        html=response.body.decode()
        self.assertNotRegex(html,r"private-test|confidential-test|/workbench|/login|/api/|https?:|<form|<input|href=|src=")
        self.assertIn("手动重试",html)
        policy=response.headers["content-security-policy"]
        for directive in ("default-src 'none'","form-action 'none'","frame-ancestors 'none'",
                          "base-uri 'none'","connect-src 'self'"):
            self.assertIn(directive,policy)
        self.assertNotIn("unsafe",policy)
        for kind in ("script","style"):
            text,=re.findall(f"<{kind}>(.*?)</{kind}>",html,re.S)
            encoded=base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()
            self.assertIn(f"{kind}-src 'sha256-{encoded}'",policy)

    @unittest.skipUnless(shutil.which("node"),"requires Node")
    def test_offline_browser_probes_and_reload_limits(self):
        response=recovery_response(navigation())
        content=dict(status=response.status_code,body=response.body.decode(),headers=dict(response.headers))
        result=subprocess.run(["node","-e",BROWSER],input=json.dumps(content),encoding="utf-8",
                              cwd=Path(__file__).resolve().parents[1],capture_output=True,timeout=35)
        if result.returncode==77:
            self.skipTest("requires Playwright and a local Chromium headless shell")
        self.assertEqual(result.returncode,0,result.stderr[:2200])


BROWSER = r"""
const assert=require('node:assert/strict'),fs=require('node:fs');
const response=JSON.parse(fs.readFileSync(0,'utf8'));
let chromium;
try{({chromium}=require('playwright'));}catch(e){if(e.code==='MODULE_NOT_FOUND')process.exit(77);throw e;}
(async()=>{
  let browser;
  try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    args:['--disable-background-networking','--disable-component-update']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))process.exit(77);throw e;}
  try{
    const ctx=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN'});
    const origin='https://offline.invalid',path='/login?next=private-test-target',target=origin+path;
    await ctx.addCookies([{name:'fixture',value:'synthetic',url:origin}]);
    const page=await ctx.newPage(),requests=[],errors=[];
    page.setDefaultTimeout(3000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript(()=>{
      let next=0,now=Date.now();
      const timers=new Map();
      Date.now=()=>now;
      window.setTimeout=(fn,ms)=>{timers.set(++next,{fn,ms});return next;};
      window.clearTimeout=id=>timers.delete(id);
      window.advance=ms=>{
        const pair=[...timers].find(([,task])=>task.ms===ms);
        if(!pair)throw Error('missing timer '+ms);
        timers.delete(pair[0]);now+=ms;return pair[1].fn();
      };
      window.pending=()=>[...timers.values()].map(t=>t.ms);
    });
    let code=503;
    await page.route('**/*',async route=>{
      const r=route.request(),url=r.url(),headers=await r.allHeaders();
      requests.push([r.method(),url,headers]);
      if(r.method()!=='GET')return route.abort();
      if(url===target)return route.fulfill(response);
      if(url!==origin+'/_pc/ready')return route.abort();
      if(code==='hold')return;
      if(code==='fail')return route.abort();
      return route.fulfill({status:code,headers:code===302?{location:'/other'}:{}});
    });
    const timer=ms=>page.evaluate(ms=>window.advance(ms),ms);
    const documents=()=>requests.filter(([,url])=>url===target).length;
    const reload=async act=>{
      const before=documents();
      await Promise.all([page.waitForEvent('framenavigated'),act()]);
      await page.waitForLoadState('load');
      assert.equal(documents(),before+1);
      assert.equal(page.url(),target);
    };
    const retry=page.locator('#pcRetry'),status=page.locator('#pcStatus');
    await page.goto(target);
    assert.ok(await retry.isVisible());assert.doesNotMatch(await page.locator('body').innerText(),/private-test/);
    for(const [i,reply] of [503,200,302,'fail'].entries()){
      code=reply;await timer(i===0?1000:3000);
      assert.equal(documents(),1);
    }
    code=204;
    await reload(()=>timer(3000));
    // The second 503 page must not keep refreshing while the probe says 204.
    await timer(1000);
    assert.equal(documents(),2);
    assert.match(await status.innerText(),/手动重试/);
    assert.deepEqual(await page.evaluate(()=>window.pending()),[]);
    await reload(()=>retry.click());
    // Blocked session storage cannot turn a 204 into a refresh loop.
    await page.evaluate(()=>Object.defineProperty(window,'sessionStorage',{get(){throw Error('unavailable');}}));
    await timer(1000);
    assert.equal(documents(),3);assert.deepEqual(await page.evaluate(()=>window.pending()),[]);
    await reload(()=>retry.click());
    // Stall one probe, time it out and prove the total deadline still wins.
    code='hold';
    await page.evaluate(()=>{void window.advance(1000);});
    await timer(4000);await timer(120000);
    assert.match(await status.innerText(),/停止自动检查/);
    assert.ok(await retry.isEnabled());assert.deepEqual(await page.evaluate(()=>window.pending()),[]);
    assert.equal(documents(),4);
    await reload(()=>retry.click());
    assert.ok(requests.every(([method,url])=>method==='GET'&&(url===target||url===origin+'/_pc/ready')));
    for(const [,url,h] of requests){
      if(url!==target){assert.equal(h.cookie,undefined);assert.equal(h.referer,undefined);}
    }
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
"""
