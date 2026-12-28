"""Authenticated PC shell failures. Synthetic HTML, no account, network or live DB."""
import re
import unittest

import test_v6_pc_early_read as early
import v6_pc_assets as assets


class LoadFailure(unittest.TestCase):
    def test_guard_is_outside_hash_and_preserves_first_read_and_pack(self):
        source = early.document()
        page = source['html']
        self.assertEqual(page.count('id="pilotPcGuard"'), 1)
        self.assertLess(page.index('id="pilotBootData"'), page.index('id="pilotPcGuard"'))
        self.assertLess(page.index('id="pilotPcGuard"'), page.index('<link rel="stylesheet"'))
        self.assertEqual(page.count('<script src='), 1)
        guard, = re.findall(r'<script id="pilotPcGuard">(.*?)</script>', page, re.S)
        for path, content in source['files'].items():
            self.assertIn(path, guard)
            self.assertNotIn('pilotPcGuard', content)
            self.assertNotIn('fixture-reader', content)
        for text in ('fixture-reader', 'pilotBootData', 'GOTONOVO-US', '/api/', 'fetch(', 'POST'):
            self.assertNotIn(text, guard)
        simple = ('<head><meta charset="UTF-8" /><link rel="stylesheet" href="/v6-assets/products.css">'
                  '</head><body><script src="/v5-shell.js"></script><script src="/v5-workbench.js"></script></body>')
        self.assertNotIn('pilotPcGuard', assets.render(simple))

    @unittest.skipUnless(early.NODE, "requires Node")
    def test_download_retry_script_failure_stall_late_and_normal_start(self):
        early.PcEarlyRead.check_js(self, SCENARIOS)


SCENARIOS = r"""
let chromium;
try{({chromium}=require('playwright'));}catch(e){if(e.code==='MODULE_NOT_FOUND')process.exit(77);throw e;}
(async()=>{
  let browser;
  try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    args:['--disable-background-networking']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))process.exit(77);throw e;}
  try{
    const context=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN'});
    const js=Object.keys(files).find(path=>path.endsWith('.js'));
    const timer=()=>window.fireDeadline();
    async function check(mode){
      const page=await context.newPage(),requests=[];
      page.setDefaultTimeout(4000);
      // Control only the guard deadline. The parser, load/error dispatch and
      // pending requests remain real, including the speculative script preload.
      await page.addInitScript(()=>{
        const schedule=window.setTimeout;
        window.setTimeout=function(fn,ms,...args){
          if(fn.name==='pcLoadDeadline'){window.deadlineMs=ms;window.fireDeadline=fn;}
          return schedule.call(window,fn,ms,...args);
        };
      });
      let release;
      const hold=new Promise(done=>release=done);
      const shell="window.runs=(window.runs||0)+1;document.documentElement.setAttribute('data-pilot-shell-ready','');";
      await page.route('**/*',async route=>{
        const req=route.request(),url=new URL(req.url()),path=url.pathname;
        requests.push([req.method(),path+url.search]);
        if(url.origin!==origin||req.method()!=='GET')return route.abort();
        if(path==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
        if(path===js){
          const retry=url.search==='?retry=1';
          if(mode==='abort'||(['recover','real-recover','retry-stall'].includes(mode)&&!retry))return route.abort('failed');
          if(mode==='stall'||mode==='retry-stall'||mode==='late-error')await hold;
          if(mode==='late-error')return route.abort('failed');
          const body=mode==='broken'?"window.runs=1;throw Error('private diagnostic')":
            mode==='real-recover'?"window.runs=(window.runs||0)+1;\n"+files[path]:shell;
          return route.fulfill({body,contentType:'text/javascript'});
        }
        if(files[path]){
          if(mode==='css-fail')return route.abort('failed');
          if(mode==='css-stall')await hold;
          return route.fulfill({body:files[path],contentType:'text/css'});
        }
        if(path.startsWith('/v5-assets/'))return route.fulfill({
          body:fs.readFileSync('static/v5-vendor/workbench.css'),contentType:'text/css'});
        if(path===matrix)return route.fulfill({json:{data:{}}});
        return route.abort();
      });
      const fail=page.locator('#pilotPcLoadError');
      const isStalled=['stall','retry-stall','late-error','css-stall'].includes(mode);
      await page.goto(origin+direct,{waitUntil:isStalled?'commit':'load'});
      await page.waitForFunction(css=>window.fireDeadline&&document.querySelector(
        css?'link[rel=stylesheet][href^="/pc-static/"]':'body script[src]'),mode==='css-stall');
      assert.equal(await page.evaluate(()=>window.deadlineMs),15000);
      if(isStalled){
        if(mode==='retry-stall')await page.waitForFunction(()=>document.querySelector('script[src*="retry=1"]'));
        assert.equal(await fail.count(),0);
        if(mode!=='css-stall')assert.equal(await page.evaluate(()=>getComputedStyle(document.body).visibility),'hidden');
        if(mode==='late-error')await page.evaluate(()=>{
          document.documentElement.style.cssText='display:none;visibility:hidden;opacity:0';
          document.querySelector('body script[src]').dispatchEvent(new Event('error'));
        });
        await page.evaluate(timer);
      }
      if(['abort','broken','css-fail'].includes(mode)||isStalled){
        await fail.waitFor({state:'visible'});
        assert.match(await fail.innerText(),isStalled?/加载超时/:mode==='abort'?/程序下载失败/:mode==='broken'?/启动失败/:/样式下载失败/);
        assert.doesNotMatch(await fail.innerText(),/private|fixture|\/pc-static/);
        assert.equal(await page.locator('body').isVisible(),false);
        assert.equal(await page.locator('#pilotPcRefresh').isVisible(),true);
        assert.equal(await page.evaluate(()=>document.documentElement.hasAttribute('data-pilot-shell-ready')),
           mode==='css-fail');
        if(isStalled){release();await page.waitForLoadState('load');}
      }
      if(['normal','recover','real-recover','stall','retry-stall','css-stall'].includes(mode)){
        await page.waitForFunction(()=>document.documentElement.hasAttribute('data-pilot-shell-ready'));
        await page.evaluate(timer);
        assert.equal(await fail.count(),0);
        if(mode==='real-recover')await page.waitForFunction(()=>document.documentElement.hasAttribute('data-pilot-ready'));
        else assert.equal(await page.locator('#pilotBootStatus').isVisible(),true);
      }
      assert.equal(await page.evaluate(()=>window.runs||0),['abort','late-error'].includes(mode)?0:1,mode);
      assert.equal(requests.filter(([,p])=>p===js).length,1,mode);
      assert.equal(requests.filter(([,p])=>p===js+'?retry=1').length,
        ['abort','recover','real-recover','retry-stall'].includes(mode)?1:0,mode);
      assert.equal(requests.filter(([,p])=>p===matrixCall).length,1);
      if(mode!=='real-recover')assert.equal(requests.filter(([,p])=>p.startsWith('/api/')).length,1);
      assert.equal(requests.filter(([,p])=>p===direct).length,1);
      if(mode==='abort'){
        await Promise.all([page.waitForEvent('framenavigated'),page.locator('#pilotPcRefresh').click()]);
        await page.waitForLoadState('load');
        assert.equal(requests.filter(([,p])=>p===direct).length,2);
        assert.equal(page.url(),origin+direct);
      }
      assert.ok(requests.every(([method])=>method==='GET'));
      await page.close();
    }
    for(const mode of ['normal','recover','real-recover','abort','broken','stall','retry-stall','late-error','css-fail','css-stall']){
      try{await check(mode);}catch(e){console.error('scenario:',mode);throw e;}
    }
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
