"""Offline directed-release checks in the real, authenticated PC shell."""
import unittest

import test_v6_pc_early_read as early


@unittest.skipUnless(early.NODE, "requires Node")
class SameDayUi(unittest.TestCase):
    def test_same_day_check_offers_without_switching_and_keeps_failed_matrix_locked(self):
        early.PcEarlyRead.check_js(self, BROWSER)


BROWSER = r"""
let chromium;
try{({chromium}=require('playwright'));}catch(e){if(e.code==='MODULE_NOT_FOUND')process.exit(77);throw e;}
const marker={enabled:true,release_kind:'focus',label:'四父体试点',scope_id:'b'.repeat(64),
  parents:Array.from({length:4},(_,i)=>'P'+String(i+1).padStart(9,'0')),
  children:Array.from({length:28},(_,i)=>'B'+String(i+1).padStart(9,'0'))};
const owner=marker.parents[0],child=marker.children[0];
marker.pairs=Object.fromEntries(marker.parents.map((p,i)=>[p,marker.children.slice(7*i,7*i+7)]));
const f=n=>1000000000+n;
function release(n,today='2026-12-14'){
  const scope=structuredClone(boot.scope),item=scope.stores[0];
  scope.today=today;scope.server_time=today+'T09:00:00-08:00';
  scope.closed_through=new Date(Date.parse(today)-86400000).toISOString().slice(0,10);
  scope.release_id=f(n);item.operating_window.end_date=today;
  Object.assign(item,{...item.operating_window,release_id:f(n),business_scope:marker,
    release_kind:'focus',scope_id:marker.scope_id,effective_day:'2026-12-14',legacy_release_id:91,
    product_received_at:today+'T08:0'+n+':02-08:00',published_at:today+'T08:0'+n+':09-08:00'});
  // F-3 simulates an older response where the last day's provider was not reported.
  if(n!==3)item.product_provider=n===1?'mcp':'openapi';
  scope.provider_retry_at=today+'T14:00:00-08:00';
  return scope;
}
const first=release(1);
let shell=html.replace('<head>','<head><script>window.RuiyiFocus='+JSON.stringify(marker)+'</script>')
  .replace('data-v6-release="91"','data-v6-release="'+f(1)+'"')
  .replace(block,JSON.stringify({...boot,scope:first,user:{...boot.user,role:'operator'}}));
const calls=[],errors=[];
let head=first,gate=null,badMatrix=false;
const count=p=>calls.filter(x=>x[0]===p).length;
const stores='/api/v1/stores';
const version=q=>({store_id:shop,status:'ready',release_id:+q.release_id,release_stage:'preview',
  sales_start_date:q.start_date,sales_end_date:q.end_date,assignment_basis:'release_business_day',
  scope_id:marker.scope_id,focus_active:true});
const ad={total_sales:'13.00',ad_sales:'11.00',spend:'2.00',observed_days:1,expected_days:1,
  acos_pct:null,tacos_pct:null,roas:null,ratio_sources:{}};
function profile(q){
  return {parent_asin:owner,child_asin:child,parent_asins:[owner],title:'子体版本 '+q.release_id,advertising:ad,
    seller_skus:['fixture'],profile_revision:3,variant_role:'NORMAL',rank_keywords:['fixture'],target_acos:'12.00',
    assignment_history:[{parent_asin:owner,start_date:q.start_date,end_date:q.end_date,category:'shower'}]};
}
async function respond(route){
  const req=route.request(),url=new URL(req.url()),p=url.pathname,q=Object.fromEntries(url.searchParams);
  if(url.origin!==origin||req.method()!=='GET'){errors.push('unexpected request');return route.abort();}
  if(p==='/workbench')return route.fulfill({body:shell,contentType:'text/html'});
  if(files[p])return route.fulfill({body:files[p],contentType:p.endsWith('.js')?'text/javascript':'text/css'});
  if(p.startsWith('/v5-assets/'))return route.fulfill({body:p.endsWith('.css')?
    fs.readFileSync('static/v5-vendor/workbench.css'):'',contentType:p.endsWith('.css')?'text/css':'text/javascript'});
  const reply=(json,status=200)=>route.fulfill({json,status});
  calls.push([p,q]);
  if(p==='/api/v1/user/preferences/columns')return reply({data:{revision:1,columns:['sales']}});
  if(p===stores){
    assert.deepEqual(q,{store_id:shop});
    const result=head;
    if(gate)await gate;
    return result?reply({data:result}):reply({status:'data_unavailable'},503);
  }
  if(p===matrix){
    if(badMatrix)return reply({status:'unavailable'},503);
    return reply({...version(q),view:'parent',total:1,page:1,page_size:+q.page_size,summary_only:true,
      parents:[{parent_asin:owner,group_key:'parent:'+owner,title:'父体',category:'shower',category_revision:1,
        advertising:ad,child_count:1,seller_skus:[],children:[profile(q)]}]});
  }
  if(p==='/api/v1/asins/'+child+'/detail')return reply({...version(q),profile:profile(q),profile_editable:true,
    advertising:ad,xiyou_top5_ranks:{status:'awaiting_snapshots',items:[],refresh_available:false}});
  if(p.startsWith('/api/v1/overview/')||p.startsWith('/api/v1/daily/')){
    const status=p===overview||p.endsWith('period-logs')?'ready':'awaiting_rule_evidence';
    const period={start_date:q.start_date,end_date:q.end_date,days:1,provisional:true,observed_days:1,
      metrics:[],sources:{},covered_days:{sales:1,spend:1},sales:'13.00',spend:'2.00'};
    return reply({...version(q),status,...period,stage:'preview',timezone:'America/Los_Angeles',
      sales_scope:'lingxing_asin',ad_scope:'lingxing_asin',currency:'USD',category:'ALL',parent_asin:'ALL',
      is_intraday:true,labels:[q.start_date],window_days:1,items:status==='ready'?[period]:[],
      cards:[{metric:'sales',value:'13.00',observed_days:1},{metric:'spend',value:'2.00',observed_days:1}],
      receipts:[{day:q.start_date,captured_at:q.start_date+'T08:01:02-08:00',is_intraday:true,child_count:1}],
      selected_period:period});
  }
  errors.push(p);return reply({},404);
}
(async()=>{
  let browser;
  try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    args:['--disable-background-networking','--disable-component-update']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))process.exit(77);throw e;}
  try{
    const ctx=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN',
      viewport:{width:1440,height:920}});
    const page=await ctx.newPage();
    page.setDefaultTimeout(3500);page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',respond);
    await page.addInitScript(()=>{
      const interval=window.setInterval,now=performance.now.bind(performance);
      let offset=0;
      Object.defineProperty(performance,'now',{value:()=>now()+offset});
      Object.defineProperty(document,'hidden',{get:()=>!!window.simulateHidden});
      window.setInterval=(task,ms,...rest)=>{
        if(task.name!=='pollPublished')return interval(task,ms,...rest);
        window.period=ms;window.installations=(window.installations||0)+1;
        window.tick=()=>{offset+=ms;return task();};
        return 919;
      };
    });
    const l=s=>page.locator(s),latest=l('#pilotFollowLatest'),stamp=l('#headerLastSync'),banner=l('#pilotDataWindow');
    const rows=l('#parentMatrixBody'),search=l('#asinSearchInput'),feedback=l('#mxState');
    const tick=()=>page.evaluate(()=>window.tick());
    const versionOf=()=>page.evaluate(()=>window.PilotV5.releaseContext());
    const follow=()=>page.evaluate(()=>window.PilotV5.followLatest());
    const nav=view=>l('.nav-btn[data-tab="'+view+'"]').click();
    const atVersion=n=>l('.mx-child .mx-title').filter({hasText:String(f(n))}).waitFor();
    await page.goto(origin+'/workbench?view=asin-matrix&preset=today');
    await atVersion(1);assert.ok(await latest.isVisible());
    assert.match(await stamp.innerText(),/本版商品接收.*08:01:02/);
    assert.match(await stamp.innerText(),/美西 · MCP/);
    assert.match(await stamp.getAttribute('title'),/2026-12-14 商品来源为领星 MCP/);
    assert.doesNotMatch(await stamp.getAttribute('title'),/限流|重试|滞后/);
    assert.equal(await stamp.evaluate(n=>n.classList.contains('mx-stale')),false);
    assert.doesNotMatch(await stamp.innerText(),/距接收/);
    assert.deepEqual(await page.evaluate(()=>[window.period,window.installations]),[300000,1]);
    assert.equal(count(stores),0);
    head=release(2);
    head.server_time='2026-12-14T10:02:00-08:00';
    const before=count(matrix);
    await tick();
    assert.match(await latest.innerText(),/新版 F-2 可用.*查看最新/);
    assert.equal(count(stores),1);assert.equal(count(matrix),before);
    assert.equal((await versionOf()).release_id,f(1));assert.match(await stamp.innerText(),/08:01:02.*距接收 2 小时/);
    assert.match(await stamp.innerText(),/美西 · MCP/);
    assert.doesNotMatch(await stamp.innerText(),/OpenAPI/);
    assert.match(await stamp.getAttribute('title'),/当前页为较早版本.*新版 F-2.*08:02:02/);
    assert.doesNotMatch(await stamp.getAttribute('title'),/延迟|滞后|限流/);
    assert.equal(await stamp.evaluate(n=>n.classList.contains('mx-stale')),false);
    // No polling in background, during manual selection, or in an open editor.
    await page.evaluate(()=>window.simulateHidden=true);await tick();
    await page.evaluate(()=>{window.simulateHidden=false;window.done=PilotV5.beginSelection();});
    await tick();await follow();await page.evaluate(()=>window.done());
    await l('.mx-child .mx-title').click();await l('#manageCoreKeywords').click();
    const input=l('#mxCoreEditor input');
    await input.fill('unsaved draft');await tick();await follow();
    assert.equal(await input.inputValue(),'unsaved draft');assert.equal(count(stores),1);
    await input.press('Escape');await l('#manageCoreKeywords').press('Escape');
    await l('#asinDrawerOverlay').waitFor({state:'hidden'});
    // A newer edition cannot displace a product opened during that request.
    let resume;
    gate=new Promise(done=>resume=done);
    const waiting=page.waitForRequest(r=>new URL(r.url()).pathname===stores);
    const checking=follow();await waiting;await tick();
    await l('.mx-child .matrix-row-actions button').nth(1).click();
    await l('[data-vp=core-list]').waitFor();
    resume();gate=null;await checking;
    await tick();await follow();
    assert.equal(count(stores),2);assert.equal((await versionOf()).release_id,f(1));
    await l('[data-vp=back-to-list]').click();
    // Changing an actual matrix filter also invalidates a late manual read.
    gate=new Promise(done=>resume=done);
    const second=page.waitForRequest(r=>new URL(r.url()).pathname===stores);
    const delayed=follow();await second;
    await search.fill(child);await search.press('Enter');
    await l('#subtab-matrix[aria-busy=false]').waitFor();
    resume();gate=null;await delayed;assert.equal((await versionOf()).release_id,f(1));
    await latest.click();await atVersion(2);
    assert.equal(await search.inputValue(),child);assert.equal((await versionOf()).start_date,first.today);
    assert.match(await stamp.innerText(),/本版商品接收.*08:02:02.*距接收 1 小时/);
    assert.match(await stamp.innerText(),/美西 · OpenAPI/);
    assert.match(await stamp.getAttribute('title'),/2026-12-14 商品来源为领星 OpenAPI.*其他日期和广告报表/);
    assert.equal(await stamp.evaluate(n=>n.classList.contains('mx-stale')),false);
    assert.doesNotMatch(await stamp.getAttribute('title'),/限流|MCP/);
    assert.match(await banner.getAttribute('title'),/领星 OpenAPI/);
    assert.match(await l('#headerBasisExtra').textContent(),/领星 OpenAPI/);
    assert.equal((await versionOf()).product_provider,'openapi');
    assert.match(await banner.innerText(),/四父体定向 F-2/);
    assert.equal(await latest.innerText(),'查看最新');
    const changedSource=release(2);changedSource.stores[0].product_provider='mcp';
    const invalidSource=release(3);invalidSource.stores[0].product_provider='invalid-private-label';
    for(const wrong of [null,{...release(3),closed_through:first.today},release(1),changedSource,invalidSource]){
      head=wrong;await tick();
      assert.match(await latest.innerText(),/版本待核.*保留本版/);
      assert.equal((await versionOf()).release_id,f(2));await atVersion(2);
      assert.match(await stamp.innerText(),/美西 · OpenAPI/);
      assert.doesNotMatch(await stamp.getAttribute('title'),/invalid-private-label|MCP/);
    }
    // Failed same-query matrix reloads must not silently unlock on re-entry.
    badMatrix=true;await search.press('Enter');
    await feedback.getByText('重试').waitFor();
    assert.match(await feedback.innerText(),/旧结果/);
    const attempts=count(matrix);
    await nav('overview');await l('#overviewSalesBasis').getByText(/F-2/).waitFor();
    head=release(3);await tick();assert.match(await latest.innerText(),/新版 F-3/);
    await nav('daily');await l('#dailySalesBasis').getByText(/F-2/).waitFor();await tick();
    assert.equal((await versionOf()).release_id,f(2));
    await nav('adsdata');await feedback.getByText('重试').waitFor();
    assert.match(await feedback.innerText(),/旧结果/);
    assert.equal(count(matrix),attempts+1);assert.equal(await rows.evaluate(n=>n.inert),true);
    assert.ok(await l('#subtab-matrix [onclick="exportParentCsv()"]').isDisabled());
    badMatrix=false;await feedback.getByText('重试').click();
    await l('#subtab-matrix[aria-busy=false]').waitFor();
    assert.equal(await rows.evaluate(n=>n.inert),false);
    const old={...first.stores[0],...first.stores[0].operating_window,last_closed:first.closed_through,
      server_today:first.today,server_time:first.server_time};
    await page.evaluate(d=>PilotV5.applyRelease(d,{mode:'history'}),old);
    await atVersion(1);assert.match(await banner.innerText(),/回看/);
    assert.deepEqual(new URL(page.url()).searchParams.getAll('release_id'),[String(f(1))]);
    assert.doesNotMatch(await stamp.innerText(),/距接收/);
    assert.match(await stamp.getAttribute('title'),/商品来源为领星 MCP/);
    assert.doesNotMatch(await stamp.getAttribute('title'),/OpenAPI|限流|滞后|较早版本/);
    const seen=count(stores);
    await tick();assert.equal(count(stores),seen);assert.equal((await versionOf()).release_id,f(1));
    await latest.click();await atVersion(3);
    assert.doesNotMatch(await stamp.innerText(),/MCP|OpenAPI/);
    assert.match(await stamp.getAttribute('title'),/美西 2026-12-14 商品来源未标注/);
    assert.doesNotMatch(await stamp.getAttribute('title'),/MCP|OpenAPI|限流/);
    assert.equal((await versionOf()).historyPinned,false);
    assert.equal(new URL(page.url()).searchParams.has('release_id'),false);
    assert.equal((await versionOf()).end_date,first.today);
    assert.equal(await page.evaluate(()=>window.installations),1);
    assert.ok(calls.filter(([p])=>p.startsWith('/api/v1/overview/')||p.startsWith('/api/v1/daily/'))
      .every(([,q])=>q.release_id===String(f(2))));

    // The first publication can come after all five short retries.
    // Intercept only the publication timeout, never a request deadline.
    await page.evaluate(()=>{
      const delay=window.setTimeout,clear=window.clearTimeout;
      let queued=null;
      window.setTimeout=(task,ms,...rest)=>{
        if(!String(task).includes('probeHead(false,step+1)'))return delay(task,ms,...rest);
        queued={task,ms};return 99001;
      };
      window.clearTimeout=id=>{if(id===99001)queued=null;else clear(id)};
      window.delayMs=()=>queued?.ms||0;
      window.fire=()=>{const {task,ms}=queued;queued=null;return task()};
    });
    const tomorrow='2026-12-15';
    head={...release(3),today:tomorrow,server_time:tomorrow+'T00:00:03-08:00',
      provider_retry_at:tomorrow+'T00:15:03-08:00'};
    await tick();
    const blank=l('#pilotEmptyRange'),prior=l('#pilotRecentDay');
    await prior.waitFor();
    assert.match(await blank.innerText(),/2026-12-15.*待接收/);
    assert.doesNotMatch(await blank.innerText(),/MCP|限流|00:15:03/);
    assert.match(await blank.innerText(),/最新商品数据接收滞后/);
    assert.match(await stamp.getAttribute('title'),/2026-12-14 商品来源未标注.*最新商品数据接收滞后/);
    assert.equal(await stamp.evaluate(n=>n.classList.contains('mx-stale')),true);
    assert.match(await prior.innerText(),/12\/14.*盘中/);
    assert.ok(!await rows.isVisible());
    await prior.click();await atVersion(3);
    assert.equal((await versionOf()).end_date,first.today);
    await l('#lxDatePresets [data-preset=today]').click();await prior.waitFor();
    const beforeRetry=count(matrix);
    for(const ms of [15000,30000,60000,120000,240000]){
      assert.equal(await page.evaluate(()=>window.delayMs()),ms);
      await page.evaluate(()=>window.fire());
    }
    assert.equal(await page.evaluate(()=>window.delayMs()),0);
    const afterRetry=count(stores);
    await tick();assert.equal(count(stores),afterRetry+1);
    assert.equal(await page.evaluate(()=>window.delayMs()),0);
    assert.equal(count(matrix),beforeRetry);
    await page.evaluate(()=>window.simulateHidden=true);
    await tick();assert.equal(count(stores),afterRetry+1);
    await page.evaluate(()=>window.simulateHidden=false);
    head=release(4,tomorrow);
    await tick();await atVersion(4);
    assert.equal((await versionOf()).end_date,tomorrow);
    assert.doesNotMatch(await stamp.getAttribute('title')||'',/限流|MCP|未标注/);
    assert.match(await stamp.getAttribute('title'),/2026-12-15 商品来源为领星 OpenAPI/);
    assert.equal(await blank.isVisible(),false);
    assert.equal(count(matrix),beforeRetry+1);
    assert.equal(await page.evaluate(()=>window.installations),1);
    // A later publication can retain an old product timestamp. Judge freshness
    // independently from both the edition number and the old MCP cooldown.
    head=release(5,tomorrow);
    head.server_time=tomorrow+'T12:00:00-08:00';
    await tick();
    assert.match(await stamp.getAttribute('title'),/较早版本.*新版 F-5.*接收滞后/);
    assert.doesNotMatch(await stamp.getAttribute('title'),/MCP|限流/);
    assert.equal(await stamp.evaluate(n=>n.classList.contains('mx-stale')),true);
    head=release(6,tomorrow);
    head.server_time=tomorrow+'T12:05:00-08:00';
    head.stores[0].product_received_at=tomorrow+'T12:01:02-08:00';
    head.stores[0].published_at=tomorrow+'T12:01:15-08:00';
    await tick();
    assert.equal((await versionOf()).release_id,f(4));
    assert.match(await stamp.getAttribute('title'),/较早版本.*新版 F-6.*12:01:02/);
    assert.doesNotMatch(await stamp.getAttribute('title'),/滞后|延迟|限流|MCP/);
    assert.equal(await stamp.evaluate(n=>n.classList.contains('mx-stale')),false);
    await latest.click();await atVersion(6);
    assert.doesNotMatch(await stamp.getAttribute('title'),/较早版本|滞后|延迟/);
    // Opening a pinned URL on the next PT day must use the pinned calendar
    // for the first row, not just re-label the date picker after fetching.
    const pinned={...release(2),today:tomorrow,server_time:head.server_time};
    shell=html.replace('<head>','<head><script>window.RuiyiFocus='+JSON.stringify(marker)+'</script>')
      .replace('data-v6-release="91"','data-v6-pinned="1" data-v6-release="'+f(2)+'"')
      .replace(/data-server-time="[^"]+"/,'data-server-time="'+pinned.server_time+'"')
      .replace(/data-pilot-today="[^"]+"/,'data-pilot-today="'+tomorrow+'"')
      .replace(block,JSON.stringify({...boot,scope:pinned}));
    for(const [params,from,to] of [['preset=today',first.today,first.today],
      ['preset=yesterday','2026-12-13','2026-12-13'],['preset=this_month','2026-12-01',first.today],
      ['preset=7d','2026-12-07','2026-12-13'],
      ['start_date=2026-12-10&end_date=2026-12-11','2026-12-10','2026-12-11']]){
      const priorCalls=calls.length;
      await page.goto(origin+'/workbench?view=asin-matrix&release_id='+f(2)+'&'+params);
      await atVersion(2);
      const intent=await versionOf();
      assert.deepEqual([intent.historyPinned,intent.start_date,intent.end_date],[true,from,to]);
      assert.equal(await blank.isVisible(),false);
      assert.equal(await latest.innerText(),'查看最新');
      assert.doesNotMatch(await stamp.getAttribute('title'),/滞后|延迟|较早版本|限流/);
      assert.deepEqual(calls.slice(priorCalls).filter(([p])=>p===matrix)
        .map(([,q])=>[q.start_date,q.end_date,q.release_id]),[[from,to,String(f(2))]]);
    }
    // The most recent release can still refer to yesterday. The operator may
    // leave a historical pin without overriding the explicit selected interval.
    head=null;
    await follow();
    assert.equal((await versionOf()).historyPinned,true);
    assert.match(await latest.innerText(),/版本待核.*保留本版/);
    head={...release(4),today:tomorrow,server_time:pinned.server_time,
      provider_retry_at:tomorrow+'T18:00:00-08:00'};
    await latest.click();
    await atVersion(4);
    assert.equal((await versionOf()).historyPinned,false);
    assert.equal((await versionOf()).start_date,'2026-12-10');
    assert.equal((await versionOf()).end_date,'2026-12-11');
    assert.equal(new URL(page.url()).searchParams.has('release_id'),false);
    assert.match(await latest.innerText(),/今日待接收/);
    await l('#lxDatePresets [data-preset=today]').click();
    await prior.waitFor();
    assert.match(await stamp.getAttribute('title'),/2026-12-14 商品来源为领星 OpenAPI/);
    assert.doesNotMatch(await blank.innerText(),/MCP|限流|18:00:00/);
    assert.doesNotMatch(await stamp.getAttribute('title'),/MCP|限流|18:00:00/);
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
"""
