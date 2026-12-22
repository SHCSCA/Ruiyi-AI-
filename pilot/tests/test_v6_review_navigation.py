"""Exercise the live PG shell with synthetic review panels, no account or network."""
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
import shutil
import subprocess
import unittest

import v5_workspace


ROOT = Path(__file__).resolve().parents[1]


class ReviewNavigation(unittest.TestCase):
    def test_review_navigation_is_separate_from_matrix_and_audit(self):
        self.run_shell(NAVIGATION)

    def test_quick_switch_does_not_refetch_columns_or_expand_a_hidden_family(self):
        self.run_shell(RAPID_RETURN)

    def test_version_button_and_historical_scope(self):
        self.run_shell(HISTORY)

    def run_shell(self, scenario):
        node = shutil.which("node")
        if not node or subprocess.run([node, "-e", "require('playwright')"], cwd=ROOT,
                                      capture_output=True, timeout=10).returncode:
            self.skipTest("Requires Node.js and Playwright")
        release = dict(first=date(2025, 12, 14), closed_through=date(2026, 12, 13),
                       stage="preview", release_id=92)
        # Keep the HTML bootstrap on the same Pacific day as the initial
        # /stores response, regardless of the wall clock of the test runner.
        now = datetime.fromisoformat('2026-12-14T12:00:00-08:00')
        with patch("v5_workspace.datetime") as clock, \
                patch("v6_context.enabled", return_value=True), patch("v6_store.connect"), \
                patch("v6_context.current", return_value=release):
            clock.now.side_effect = lambda zone: now.astimezone(zone)
            page = v5_workspace.workbench().body.decode("utf8")
        script = SHELL.replace("/* scenario */", scenario)
        result = subprocess.run([node, "-e", script], cwd=ROOT, input=page, encoding="utf-8",
                                timeout=50, capture_output=True)
        if result.returncode == 77:
            self.skipTest("Requires an installed Chromium headless shell")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


SHELL = r"""
const {chromium} = require('playwright'), fs = require('node:fs'), assert=require('node:assert/strict');
const html=fs.readFileSync(0,'utf8'), origin='https://offline.invalid',errors=[],matrices=[];
const session={store_id:'fixture',stage:'preview',release_id:92};
async function routeRequest(route) {
  const u=new URL(route.request().url()), path=u.pathname, json=body=>route.fulfill({json:body});
  if(u.origin!==origin)return route.abort();
  if(path==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
  if(path==='/v6-assets/data-center.js')return route.fulfill({body:fakeReview,contentType:'text/javascript'});
  if(/^\/v6-assets\/[\w.-]+\.(js|css)$/.test(path)||/^\/v5-(shell|workbench)\.js$/.test(path)||
      /^\/v5-assets\/workbench-[a-z0-9]+\.css$/.test(path)){
    const file=path.startsWith('/v5-assets')?'v5-vendor/workbench.css':path.slice(1).replace('v6-assets','v6');
    return route.fulfill({body:fs.readFileSync('static/'+file),contentType:path.endsWith('css')?'text/css':'text/javascript'});
  }
  if(path==='/api/v1/auth/me')return json({data:{user:{role:'viewer',user_id:'viewer'}}});
  if(path==='/api/v1/stores')return json({data:{stores:[{...session,
    categories:['faucet'],operating_window:{end_date:'2026-12-14'}}]}});
  if(path==='/api/v1/user/preferences/columns')return json({data:{revision:1,columns:['sales','vol','tacos']}});
  if(path==='/api/v1/ads/parent-matrix'){
    const q=Object.fromEntries(u.searchParams);
    matrices.push(q);
    return json({...session,status:'ready',release_stage:'preview',view:q.view,page:1,page_size:25,
      sales_start_date:q.start_date,sales_end_date:q.end_date,total:0,parents:[],summary_only:true});
  }
  return json({data:{},status:'ready'});
}
const fakeReview='window.seen=[];window.PilotV6Sync={'+
  'review(el,ctx){window.seen.push(ctx);el.textContent=ctx.view+" "+ctx.start_date+" "+ctx.end_date;},'+
  'leaveReview(){window.seen.push("leave")},'+
  'load(ctx){if(ctx.view==="sync")document.getElementById("tab-sync").textContent="Audit";}};';
(async()=>{
  let browser;
  try{
    browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
      args:['--disable-background-networking']});
  }catch(e){
    if(e.message.includes("Executable doesn't exist"))return process.exit(77);
    throw e;
  }
  try {
    const context=await browser.newContext({offline:true,locale:'zh-CN',viewport:{width:1280,height:820}});
    const page=await context.newPage();
    page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(3500);
    await page.route('**/*',routeRequest);
    const l=s=>page.locator(s),view=k=>l('#sidebar .nav-btn[data-tab="'+k+'"]');
    async function active(key){
      await l('#tab-'+key+':visible').waitFor();
      assert.equal(await l('.tab-panel:visible').count(),1);
      assert.equal(await l('#sidebar [aria-current=page]').count(),1);
      assert.equal(await view(key).getAttribute('aria-current'),'page');
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    }
    const open=async query=>{await page.goto(origin+'/workbench?'+query);await l('html[data-pilot-ready]').waitFor()};
    const matrix='adsdata', timeline='ad-timeline', terms='term-insights';
    /* scenario */
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e.stack,errors);process.exitCode=1});
"""


NAVIGATION = r"""
    await open('view=asin-matrix&category=faucet&search=ABC&preset=7d');
    await active(matrix);
    await l('#subtab-matrix[aria-busy=false]').waitFor();
    assert.equal(matrices.at(-1).category,'faucet');
    assert.equal(matrices.at(-1).search,'ABC');
    const labels=(await l('#sidebar nav>*').allInnerTexts()).map(x=>x.trim().replace(/\s+/g,' '));
    assert.deepEqual(labels.slice(3,8),['商品矩阵','广告复盘','广告时间轴','搜索词洞察','数据管理']);
    await page.evaluate(async()=>{
      document.querySelector('#tab-adsdata').style.minHeight='2400px';
      document.querySelector('main').scrollTop=800;
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
    });
    await view(timeline).click();
    await active(timeline);
    assert.equal(await l('main').evaluate(el=>el.scrollTop),0);
    assert.equal(await l('#globalCategoryFilter').isVisible(),false);
    assert.equal(await l('.ry-review-scope').innerText(),'全店广告');
    const first=await page.evaluate(()=>window.seen[0]);
    assert.deepEqual([first.view,first.release_id,first.store_id,first.category,first.canOperate,first.parent_asin],
      [timeline,92,'fixture','ALL',false,'ALL']);
    assert.equal(new URL(page.url()).searchParams.get('view'),timeline);
    assert.equal(new URL(page.url()).searchParams.has('category'),false);
    assert.equal(new URL(page.url()).searchParams.has('search'),false);
    await view(matrix).click();
    await active(matrix);
    assert.equal(await l('main').evaluate(el=>el.scrollTop),800);
    await view(timeline).click();
    await page.evaluate(()=>PilotV5.openReview('term-insights'));
    await active(terms);
    assert.equal(await page.evaluate(()=>window.seen[1]),'leave');
    await page.goBack();
    await active(timeline);
    await page.goForward();
    await active(terms);
    await l('#lxDatePresets [data-preset="30d"]').click();
    assert.equal(await l('#tab-term-insights').innerText(),'term-insights 2026-11-14 2026-12-13');
    assert.equal(new URL(page.url()).searchParams.get('preset'),'30d');
    await view(matrix).click();
    await active(matrix);
    await l('#subtab-matrix[aria-busy=false]').waitFor();
    assert.equal(await l('#globalCategoryFilter').inputValue(),'faucet');
    assert.equal(await l('#asinSearchInput').inputValue(),'ABC');
    assert.equal(matrices.at(-1).start_date,'2026-11-14');
    assert.equal(matrices.at(-1).end_date,'2026-12-13');
    const count=matrices.length;
    for(const [query,target] of [
      ['view=sync&panel=execution',timeline],['view=sync&panel=terms',terms],
      ['view=ad-timeline',timeline],['view=term-insights',terms],['view=searchterms',terms]
    ]){
      await open(query+'&preset=7d');
      await active(target);
      assert.equal(new URL(page.url()).searchParams.get('view'),target);
      assert.equal(matrices.length,count);
      assert.equal(await page.evaluate(()=>window.seen.length),1);
      assert.equal(await page.evaluate(()=>!!window.seen[0].executionOnly),query.includes('panel=execution'));
      assert.equal(await l('#tab-'+target).innerText(),target+' 2026-12-07 2026-12-13');
    }
    await view('sync').click();
    await active('sync');
    assert.equal(await l('#tab-sync').innerText(),'Audit');
    await open('view=ad-timeline&start_date=2026-12-06&end_date=2026-12-10');
    await active(timeline);
    assert.equal(await l('#tab-ad-timeline').innerText(),'ad-timeline 2026-12-06 2026-12-10');
    assert.equal(new URL(page.url()).searchParams.get('start_date'),'2026-12-06');
    assert.equal(new URL(page.url()).searchParams.get('end_date'),'2026-12-10');
    assert.equal(new URL(page.url()).searchParams.has('preset'),false);
"""

HISTORY = r"""
    const seen=[];
    await page.route('**/api/v1/stores*',async route=>{
      const req=new URL(route.request().url()),id=Number(req.searchParams.get('release_id'))||96;
      const first='2025-12-14', day=id===90?'2026-11-16':id===92?'2026-12-14':'2026-12-15';
      const today=id===92?'2026-12-14':'2026-12-15';
      seen.push(id);
      return route.fulfill({json:{data:{stores:[{...session,release_id:id,categories:[],
        operating_window:{start_date:first,end_date:day}}],
        stage:'preview',release_id:id,today,server_time:today+'T12:00:00-08:00',timezone:'America/Los_Angeles',
        closed_through:new Date(Date.parse(day)-86400000).toISOString().slice(0,10)}}});
    });
    await open('view=ad-timeline&preset=today');
    const button=l('#pilotFollowLatest');
    assert.equal(await button.isVisible(),false);
    await page.evaluate(()=>PilotV5.applyRelease({store_id:'fixture',stage:'preview',release_id:90,
      start_date:'2025-12-14',end_date:'2026-11-16',intraday:true,last_closed:'2026-11-15',
      server_today:'2026-12-14'}, {mode:'history'}));
    await button.waitFor();
    assert.match(await textOf('#pilotDataWindow'),/回看/);
    assert.equal(await textOf('#dateRangeText'),'2026-11-16 - 2026-11-16');
    const restored=page.waitForResponse(r=>r.url().includes('/api/v1/stores?'));
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
    await restored;
    await page.waitForFunction(()=>document.documentElement.dataset.pilotToday==='2026-12-15');
    assert.equal(await textOf('#dateRangeText'),'2026-11-16 - 2026-11-16');
    assert.equal(await l('html').getAttribute('data-v6-release'),'90');
    assert.equal(await page.evaluate(()=>PilotV5.releaseContext().historyPinned),true);
    await button.click();
    await page.waitForFunction(()=>document.documentElement.dataset.v6Release==='96');
    assert.equal(await textOf('#dateRangeText'),'2026-12-15 - 2026-12-15');
    assert.equal(await button.isVisible(),false);
    assert.deepEqual(seen,[92,90,96]);
    await active(timeline);
    function textOf(selector){return l(selector).innerText();}
"""


RAPID_RETURN = r"""
    // A slow server can return even after the user navigates away. Deliberately
    // ignore abort in the mock to test the client-side stale-response checks too.
    await page.addInitScript(()=>{
      const native=window.fetch.bind(window), log=window.log=[];
      const ok=body=>new Response(JSON.stringify(body),{status:200,headers:{'Content-Type':'application/json'}});
      window.fetch=(path,args={})=>{
        const url=new URL(path,location.href), q=Object.fromEntries(url.searchParams);
        const e={name:url.pathname.split('/').at(-1),q,signal:args.signal,method:args.method||'GET'};
        log.push(e);
        if(e.name==='parent-matrix' && !window.first){
          window.first=e;
          return new Promise(resolve=>{e.resolve=()=>resolve(ok({
            store_id:'fixture',status:'ready',release_id:92,release_stage:'preview',view:'parent',
            page:1,page_size:25,sales_start_date:q.start_date,sales_end_date:q.end_date,
            total:1,summary_only:true,parents:[{group_key:'parent:P000000001',parent_asin:'P000000001',
              child_count:2,title:'Obsolete',children:[],seller_skus:[],advertising:{}}]}));});
        }
        if(e.name==='columns' && e.method==='GET'){
          return new Promise(resolve=>{e.resolve=()=>resolve(ok({data:{revision:6,columns:['roas','sales']}}));});
        }
        if(e.name==='columns' && e.method==='PUT'){
          e.body=JSON.parse(args.body); e.version=args.headers['If-Match'];
          return Promise.resolve(ok({data:{revision:7,columns:e.body}}));
        }
        return native(path,args);
      };
    });
    await open('view=asin-matrix&preset=7d');
    await page.waitForFunction(()=>window.first && window.log.some(x=>x.name==='columns'));
    await view('sync').click();
    await active('sync');
    await page.evaluate(async()=>{
      window.first.resolve();
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
    });
    assert.equal(await page.evaluate(()=>window.log.filter(x=>x.q.family_key).length),0);
    assert.equal(await page.evaluate(()=>window.first.signal.aborted),true);
    await view(matrix).click();
    await active(matrix);
    await l('#subtab-matrix[aria-busy=false]').waitFor();
    assert.equal(await page.evaluate(()=>window.log.filter(x=>x.name==='columns').length),1);
    assert.equal(await page.evaluate(()=>window.log.filter(x=>x.name==='stores').length),1);
    assert.equal(await page.evaluate(()=>window.log.filter(x=>x.name==='me').length),1);
    await page.evaluate(()=>{
      toggleMatrixCol('roas',false);
      window.log.find(r=>r.name==='columns').resolve();
    });
    await page.waitForFunction(()=>window.log.some(x=>x.method==='PUT'));
    assert.equal(await page.evaluate(()=>state.visibleCols.has('roas')),false);
    const write=await page.evaluate(()=>window.log.find(x=>x.method==='PUT'));
    assert.equal(write.version,'"6"');
    assert.ok(!write.body.includes('roas'));
    assert.equal(await page.evaluate(()=>window.log.filter(x=>x.q.family_key).length),0);
    assert.equal(await l('#parentMatrixBody').getByText('Obsolete').count(),0);
"""
