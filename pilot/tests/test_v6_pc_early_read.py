"""Authenticated PC startup in a synthetic DOM and an entirely offline Chromium context."""
from contextlib import nullcontext
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from fastapi import Request

from pilot_auth import Principal
import v5_workspace as workspace
import v6_pc_assets as assets


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def document():
    release = dict(store_id="GOTONOVO-US", first=date(2025, 12, 14), last=date(2026, 12, 14),
                   closed_through=date(2026, 12, 13), stage="preview", release_id=91)
    principal = Principal("fixture-reader", "viewer", "not-in-the-html")
    request = Request({"type":"http", "state":{"principal":principal}})
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = (datetime(2026,12,14,17,tzinfo=timezone.utc), ["shower"])
    with patch.dict(os.environ, RUIYI_V6_PC_FAST="1"), patch("v6_context.enabled",return_value=True), \
            patch("v6_context.current",return_value=release), patch("v6_store.connect",return_value=nullcontext(db)):
        page = workspace.workbench(request).body.decode()
    block, = re.findall(r'<script type="application/json" id="pilotBootData">(.*?)</script>', page, re.S)
    names = set(re.findall(r'/pc-static/([0-9a-f]{64}\.(?:js|css))',page))
    return dict(html=page, block=block, startup=(ROOT/"static/v6/pc-startup.js").read_text("utf8"),
                files={"/pc-static/"+key:assets._ASSETS[key].decode() for key in names})


@unittest.skipUnless(NODE, "requires Node")
class PcEarlyRead(unittest.TestCase):
    def check_js(self, script):
        source = document()
        self.assertNotIn("not-in-the-html",source["html"])
        self.assertIn("<script>"+source["startup"]+"</script>",source["html"])
        result = subprocess.run([NODE,"-e",COMMON+script],cwd=ROOT,encoding="utf-8",
                                input=json.dumps(source,ensure_ascii=False),capture_output=True,timeout=65)
        if result.returncode == 77:
            self.skipTest("requires Playwright with a local Chromium headless shell")
        self.assertEqual(result.returncode,0,result.stderr[:3500]+result.stdout[:500])

    def test_one_shot_gate_rejects_wrong_document_scopes_and_query_shapes(self):
        self.check_js(GATE)

    def test_real_pc_shell_exact_request_reuse_fallback_and_late_responses(self):
        self.check_js(BROWSER)

    def test_directed_release_and_scope_across_early_read_and_version_changes(self):
        self.check_js(FOCUS)


COMMON = r"""
const assert=require('node:assert/strict'), fs=require('node:fs');
const {html,block,startup,files}=JSON.parse(fs.readFileSync(0,'utf8'));
const boot=JSON.parse(block), shop='GOTONOVO-US', origin='https://offline.invalid';
const overview='/api/v1/overview/summary-cards', matrix='/api/v1/ads/parent-matrix';
const defaultCall=overview+'?store_id=GOTONOVO-US&release_id=91&category=ALL&metric_mode=orders'+
  '&start_date=2026-11-14&end_date=2026-12-13&paired=true&include_parent_index=false';
const matrixCall=matrix+'?store_id=GOTONOVO-US&start_date=2026-12-07&end_date=2026-12-13&release_id=91'+
  '&category=ALL&search=&stage=ALL&alert_filter=ALL&sort_by=sales_desc&view=parent&page=1&page_size=25'+
  '&summary_only=true&first_family=true';
const direct='/workbench?view=asin-matrix&preset=7d';
"""


GATE = r"""
const vm=require('node:vm');
function run(address='/workbench',change=()=>{}){
  const raw=JSON.parse(block), scope=raw.scope, store=scope.stores[0];
  const root={v6Pg:'',v6Store:shop,v6Stage:'preview',v6Release:'91',pilotToday:scope.today,
    serverTime:scope.server_time,pilotClosed:scope.closed_through,pilotStart:store.operating_window.start_date};
  change(root,scope,store,raw);
  const calls=[], events={}, data={type:'application/json',textContent:JSON.stringify(raw),remove(){}};
  const ctx={location:new URL(address,origin),URL,URLSearchParams,AbortController,
    document:{getElementById:id=>id==='pilotBootData'?data:null,documentElement:{dataset:root}},
    addEventListener:(name,f)=>events[name]=f,
    fetch:(url,init)=>{calls.push({url,init});return Promise.resolve({url});}};
  ctx.window=ctx;
  vm.runInNewContext(startup,ctx);
  return {ctx,calls,events};
}
(async()=>{
  for(const [address,target] of [['/workbench',defaultCall],[direct,matrixCall],
      ['/workbench?view=asin-matrix&start_date=2026-12-07&end_date=2026-12-13',matrixCall]]){
    const {ctx,calls}=run(address);
    assert.deepEqual(calls.map(c=>c.url),[target]);
    const {method,cache,credentials}=calls[0].init;
    assert.deepEqual([method,cache,credentials],['GET','no-store','same-origin']);
    const first=ctx.PilotInitialRead();
    assert.equal(ctx.PilotInitialRead,undefined);
    assert.equal((await first.consume(target)).url,target);
    assert.equal(first.consume(target),null);
  }
  for(const address of ['/login','/other?view=asin-matrix','/workbench#product/B000000001/terms',
      '/workbench?view=', '/workbench?preset=',direct+'&start_date=2026-12-07&end_date=2026-12-13',
      direct+'&view=overview', direct+'&preset=7d',direct+'&category=shower',direct+'&search=faucet',
      direct+'&store_id=OTHER',direct+'&release_id=11',direct+'&stage=preview',direct+'&role=admin',
      '/workbench?view=sync','/workbench?view=daily','/workbench?view=products','/workbench?view=rules',
      '/workbench?view=asin-matrix%26preset%3D7d','/workbench?view=ad-timeline','/workbench?view=term-insights',
      '/workbench?preset=custom','/workbench?start_date=2026-12-07',
      '/workbench?start_date=2026-02-29&end_date=2026-04-10',
      '/workbench?start_date=2026-12-13&end_date=2026-12-07',
      '/workbench?start_date=2025-12-14&end_date=2026-12-14',
      '/workbench?start_date=2026-12-13&end_date=2026-12-15']){
    assert.equal(run(address).calls.length,0,address);
  }
  for(const change of [
    root=>delete root.v6Pg,root=>root.v6Stage='verified',root=>root.v6Release='92',
    (r,s)=>s.release_id=90,(r,s,t)=>t.stage='verified',(r,s,t)=>t.release_id=92,
    (r,s,t)=>t.store_id='OTHER',(r,s,t)=>r.v6Store=t.store_id='OTHER',(r,s,t)=>s.stores.push(t),
    (r,s)=>s.multi_store_enabled=true,(r,s,t)=>t.currency='EUR',(r,s,t)=>t.marketplace='CA',
    (r,s)=>s.timezone='Asia/Shanghai',(r,s)=>r.serverTime=s.server_time='2026-12-14T01:20:00Z',
    (r,s)=>s.closed_through='2026-12-05',(r,s,t)=>t.operating_window.end_date='2026-12-15',
    (r,s,t,b)=>b.version=2,(r,s,t,b)=>b.user.role='super',(r,s,t,b)=>b.user.user_id='user<script>'
  ]){
    const {ctx,calls}=run(direct,change);
    assert.equal(calls.length,0,String(change));
    assert.equal(ctx.PilotInitialRead,undefined);
  }
  const stale=run(direct);
  stale.ctx.location.search='?view=overview';
  assert.equal(stale.ctx.PilotInitialRead(),null);
  assert.equal(stale.calls[0].init.signal.aborted,true);
  const wrong=run(direct);
  assert.equal(wrong.ctx.PilotInitialRead().consume(matrixCall+'&page=2'),null);
  assert.equal(wrong.calls[0].init.signal.aborted,true);
  const hidden=run();
  hidden.events.pagehide();
  assert.equal(hidden.ctx.PilotInitialRead(),null);
  assert.equal(hidden.calls[0].init.signal.aborted,true);
  const cancel=run(),ctrl=new AbortController();
  cancel.ctx.PilotInitialRead().consume(defaultCall,ctrl.signal);
  ctrl.abort();
  assert.equal(cancel.calls[0].init.signal.aborted,true);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


FOCUS = r"""
const vm=require('node:vm');
const marker={enabled:true,release_kind:'focus',label:'四父体试点',scope_id:'a'.repeat(64),
  parents:Array.from({length:4},(_,i)=>'P'+String(i+1).padStart(9,'0')),
  children:Array.from({length:28},(_,i)=>'B'+String(i+1).padStart(9,'0'))};
function release(id=1000000001){
  const sample=structuredClone(boot.scope);
  sample.release_id=id;
  Object.assign(sample.stores[0],{release_id:id,business_scope:structuredClone(marker),release_kind:'focus',
    scope_id:marker.scope_id,effective_day:sample.today,legacy_release_id:91,
    product_received_at:sample.today+'T08:01:02-08:00',published_at:sample.today+'T08:03:04-08:00'});
  return sample;
}
const first=release(),other='b'.repeat(64);
function early(change){
  const sample=release(),store=sample.stores[0],RuiyiFocus=structuredClone(marker);
  change(store,RuiyiFocus,sample);
  const dataset={v6Pg:'',v6Store:shop,v6Stage:'preview',v6Release:String(sample.release_id),pilotToday:sample.today,
    serverTime:sample.server_time,pilotClosed:sample.closed_through,pilotStart:store.operating_window.start_date};
  const node={type:'application/json',textContent:JSON.stringify({...boot,scope:sample}),remove(){}};
  const calls=[],ctx={URL,URLSearchParams,RuiyiFocus,location:new URL(direct,origin),AbortController,
    document:{documentElement:{dataset},getElementById:()=>node},addEventListener(){},
    fetch(url){calls.push(url);return Promise.resolve({url})}};
  ctx.window=ctx;
  vm.runInNewContext(startup,ctx);
  return calls;
}
assert.deepEqual(early(()=>{}),[matrixCall.replace('release_id=91','release_id=1000000001')]);
for(const corrupt of [
  i=>delete i.release_kind,i=>delete i.business_scope,i=>i.business_scope.parents.pop(),
  i=>i.business_scope.children[0]='X000000002',i=>i.business_scope.scope_id=other,i=>i.scope_id=other,
  i=>i.effective_day='2026-02-29',i=>i.effective_day='2026-12-15',i=>i.legacy_release_id=1000000001,
  i=>i.product_received_at=i.published_at.slice(0,10)+'T08:31:04-08:00',i=>i.product_received_at=null,
  i=>i.published_at='2026-12-16T22:40:01-08:00',(i,m)=>m.scope_id=other,
  i=>i.effective_day=i.operating_window.start_date,i=>i.product_received_at='2026-12-13T23:59:59-08:00',
  (i,m,s)=>s.release_id=i.release_id=91,(i,m,s)=>s.release_id=i.release_id=2000000000,
  (i,m,s)=>s.release_id=i.release_id=Number.MAX_SAFE_INTEGER+1
])assert.deepEqual(early(corrupt),[],String(corrupt));

let chromium;
try{({chromium}=require('playwright'));}catch(e){if(e.code==='MODULE_NOT_FOUND')process.exit(77);throw e;}
(async()=>{
  let browser;
  try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    args:['--disable-background-networking']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
  try{
    const context=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN',
      viewport:{width:1440,height:920}});
    const page=await context.newPage(),errors=[],calls=[];
    page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(3500);
    let head=first,cold=false,badMatrix=false;
    const shell=()=>html.replace('<head>','<head><script>window.RuiyiFocus='+JSON.stringify(marker)+'</script>')
      .replace('data-v6-release="91"','data-v6-release="1000000001"')
      .replace(block,JSON.stringify({...boot,scope:cold?boot.scope:first}));
    await page.route('**/*',route=>{
      const u=new URL(route.request().url()),path=u.pathname,q=Object.fromEntries(u.searchParams);
      if(u.origin!==origin)return route.abort();
      if(path==='/workbench')return route.fulfill({body:shell(),contentType:'text/html'});
      if(files[path])return route.fulfill({body:files[path],contentType:path.endsWith('.js')?'text/javascript':'text/css'});
      if(!path.startsWith('/api/'))return route.abort();
      calls.push([path,q]);
      const reply=json=>route.fulfill({json});
      if(path==='/api/v1/stores')return reply({data:head});
      if(path==='/api/v1/auth/me')return reply({data:{user:boot.user}});
      if(path==='/api/v1/user/preferences/columns')return reply({data:{revision:1,columns:['sales']}});
      if(path===matrix)return reply({store_id:shop,status:'ready',release_id:+q.release_id,release_stage:'preview',
        scope_id:badMatrix?other:marker.scope_id,focus_active:true,view:'parent',total:0,page:1,parents:[],
        page_size:25,summary_only:true,sales_start_date:q.start_date,sales_end_date:q.end_date});
      errors.push(path);return reply({});
    });
    const view=page.locator('#pilotDataWindow'),receipt=page.locator('#headerLastSync');
    const load=async()=>{await page.goto(origin+direct);await page.waitForLoadState('networkidle');};
    await load();
    assert.deepEqual(calls.filter(x=>x[0]===matrix).map(x=>x[1].release_id),['1000000001']);
    assert.equal(calls.filter(x=>x[0]==='/api/v1/stores').length,0);
    assert.match(await view.innerText(),/四父体定向 F-1.*生效 2026-12-14.*广告独立/);
    assert.match(await view.getAttribute('title'),/1000000001.*08:03:04.*#91/);
    assert.match(await receipt.innerText(),/本版商品接收.*08:01:02/);
    const contextOf=()=>page.evaluate(()=>window.PilotV5.releaseContext());
    assert.equal((await contextOf()).scope_id,marker.scope_id);
    const follow=()=>page.evaluate(()=>window.PilotV5.followLatest());
    head=release(1000000002);head.stores[0].business_scope.children.shift();
    await follow();assert.equal((await contextOf()).release_id,1000000001);
    head=release(1000000002);head.stores[0].product_received_at='2026-12-14T08:02:33-08:00';
    await follow();assert.equal((await contextOf()).release_id,1000000002);
    assert.match(await receipt.innerText(),/08:02:33/);assert.match(await view.innerText(),/F-2/);
    const switchVersion=data=>page.evaluate(async data=>{
      try{await window.PilotV5.applyRelease(data,{mode:'history'});return 'ok';}
      catch{return 'invalid';}
    },data);
    const full={...head.stores[0],...head.stores[0].operating_window,last_closed:head.closed_through,
      server_time:head.server_time,server_today:head.today};
    assert.equal(await switchVersion({...full,scope_id:other}),'invalid');
    assert.equal(await switchVersion({...full,product_received_at:first.stores[0].product_received_at}),'invalid');
    assert.equal(await switchVersion({...full,release_id:91}),'invalid');
    head=first;
    assert.equal(await switchVersion({release_id:first.release_id}),'ok');
    assert.match(await view.innerText(),/回看.*F-1/);assert.match(await receipt.innerText(),/08:01:02/);
    assert.equal((await contextOf()).product_received_at,first.stores[0].product_received_at);
    cold=true;calls.length=0;await load();
    assert.equal(calls.filter(x=>x[0]==='/api/v1/stores').length,1);
    assert.equal(calls.filter(x=>x[0]===matrix).length,1);
    head=release();head.stores[0].scope_id=other;calls.length=0;await load();
    assert.equal(calls.filter(x=>x[0]===matrix).length,0);
    assert.match(await page.locator('#pilotBootStatus').textContent(),/无法核实四父体定向版本/);
    head=first;cold=false;badMatrix=true;await load();
    assert.match(await page.locator('#mxState').textContent(),/商品数据加载失败/);
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
"""


BROWSER = r"""
let chromium;
try{({chromium}=require('playwright'));}catch(e){if(e.code==='MODULE_NOT_FOUND')process.exit(77);throw e;}
const owner='P000000001', product='B000000001';
function listing(q){
  const week=q.start_date==='2026-12-07',title=week?'Seven day faucet':'Thirty day faucet';
  const advertising={total_sales:week?'77.0000':'333.0000',spend:'3.6000',ad_sales:'12.0000',
    ad_clicks:3,acos_pct:'30.00',roas:'3.33',ratio_sources:{acos:'ratio_of_sums',roas:'ratio_of_sums'},
    observed_days:week?7:30,expected_days:week?7:30};
  const child={child_asin:product,parent_asins:[owner],seller_skus:['X1'],profile_revision:1,title,advertising,
    assignment_history:[{parent_asin:owner,start_date:q.start_date,end_date:q.end_date,category:'shower'}]};
  return {status:'ready',store_id:shop,release_id:91,release_stage:'preview',view:'parent',
    sales_start_date:q.start_date,sales_end_date:q.end_date,summary_only:q.summary_only==='true',
    assignment_basis:'release_business_day',total:1,page:1,page_size:Number(q.page_size),parents:[
      {group_key:'parent:'+owner,parent_asin:owner,category:'shower',category_revision:4,child_count:1,
       title,advertising,seller_skus:['X1'],children:q.first_family||q.family_key?[child]:[]}]};
}
(async()=>{
  let browser;
  try{
    browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
      args:['--disable-background-networking']});
  }catch(e){if(e.message.includes("Executable doesn't exist"))process.exit(77);throw e;}
  try{
    const context=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN',
      viewport:{width:1440,height:920}});
    async function check(address,mode){
      const page=await context.newPage(),errors=[];
      page.on('pageerror',e=>errors.push(e.message));
      page.setDefaultTimeout(4000);
      // Delay delivery even after AbortSignal to exercise the stale-render guard.
      await page.addInitScript(mode=>{
        const send=window.fetch.bind(window);
        window.calls=[];
        window.fetch=async (input,init={})=>{
          const url=new URL(input,location.href),early=!window.PilotV5;
          window.calls.push({url:url.pathname+url.search,early});
          if(early&&mode.startsWith('late')){
            init.signal.addEventListener('abort',()=>window.cancelled=true,{once:true});
            const gate=new Promise(done=>window.answer=done);
            const reply=await send(input,{...init,signal:undefined});
            await gate;
            window.delivered=true;
            return reply;
          }
          return send(input,init);
        };
      },mode);
      const scope=boot.scope;
      let served=0;
      await page.route('**/*',route=>{
        const url=new URL(route.request().url()),p=url.pathname,q=Object.fromEntries(url.searchParams);
        const reply=body=>route.fulfill({json:body});
        if(url.origin!==origin)return route.abort();
        if(p==='/login')return route.fulfill({body:'<main>Login</main>',contentType:'text/html'});
        if(p==='/workbench'){
          let body=html;
          if(mode==='fallback')body=html.replace(block,'{bad');
          if(mode==='fallback-store')body=html.replace('data-v6-store="GOTONOVO-US"','data-v6-store="OTHER"');
          if(mode==='admin')body=html.replace(block,JSON.stringify({...boot,user:{user_id:'fixture-admin',role:'admin'}}));
          return route.fulfill({body,contentType:'text/html'});
        }
        if(Object.hasOwn(files,p))return route.fulfill({body:files[p],contentType:p.endsWith('js')?'text/javascript':'text/css'});
        if(p.startsWith('/v5-assets/'))return route.fulfill(p.endsWith('.css')?
          {body:fs.readFileSync('static/v5-vendor/workbench.css'),contentType:'text/css'}:
          {body:'/* no charts in offline tests */',contentType:'text/javascript'});
        if(p==='/api/v1/auth/me')return reply({data:{user:{role:'operator',user_id:'fallback-user'}}});
        if(p==='/api/v1/stores')return reply({data:scope});
        if(p==='/api/v1/user/preferences/columns')return reply({data:{revision:0,columns:[]}});
        if(p===matrix){
          served++;
          if(mode==='network'&&served===1)return route.abort('failed');
          if(mode==='expired')return route.fulfill({status:401,json:{detail:'Session expired'}});
          const data=listing(q);
          if(mode==='wrong-release')data.release_id=87;
          if(mode==='wrong-store')data.store_id='OTHER';
          if(mode==='wrong-stage')data.release_stage='verified';
          if(mode==='wrong-date')data.sales_start_date='2026-12-06';
          if(mode==='wrong-count')data.parents[0].child_count=2;
          return reply(data);
        }
        if(p===overview)return reply({status:'ready',store_id:shop,stage:'preview',release_id:91,
          timezone:'America/Los_Angeles',sales_scope:'lingxing_asin',ad_scope:'lingxing_asin',category:'ALL',
          window_days:30,start_date:q.start_date,end_date:q.end_date,cards:[
          {metric:'sales',value:'963.42',observed_days:30},{metric:'spend',value:'8.32',observed_days:30}]});
        return reply({status:'unavailable',data:{}});
      });
      if(mode==='expired'){
        await page.goto(origin+address,{waitUntil:'commit'});
        await page.waitForURL(url=>url.pathname==='/login');
        assert.equal(new URL(page.url()).searchParams.get('next'),address);
        assert.equal(served,1);
        await page.close();
        return;
      }
      await page.goto(origin+address);
      await page.locator('html[data-pilot-ready]').waitFor({state:'attached'});
      const first=address===direct?matrixCall:defaultCall;
      const get=()=>page.evaluate(()=>window.calls);
      const {role,store_id,release_id,stage}=await page.evaluate(()=>PilotV5.releaseContext());
      const fallback=mode.startsWith('fallback');
      assert.deepEqual([role,store_id,release_id,stage],
        [fallback?'operator':mode==='admin'?'admin':'viewer',shop,91,'preview']);
      assert.equal(await page.locator('#editCategories').evaluate(el=>el.hidden),role==='viewer');
      const child=page.locator('#parentMatrixBody .mx-child'),cards=page.locator('#lxMetricCardsGrid');
      if(mode==='late-page'){
        await page.locator('.nav-btn[data-tab=overview]').click();
        await cards.getByText('$963.42',{exact:true}).first().waitFor();
      }else if(mode==='late-date'){
        await page.locator('#lxDatePresets [data-preset="30d"]').click();
        await child.getByText('Thirty day faucet',{exact:false}).first().waitFor();
      }else if(mode.startsWith('wrong-')){
        await page.getByText('商品数据加载失败。',{exact:false}).first().waitFor();
        assert.equal(await child.count(),0);
      }else if(first===matrixCall){
        await child.waitFor();
        assert.match(await child.innerText(),/Seven day faucet/);
      }else{
        await cards.getByText('$963.42',{exact:true}).first().waitFor();
      }
      if(mode.startsWith('late')){
        await page.evaluate(()=>window.answer());
        await page.waitForFunction(()=>window.delivered);
        await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
        assert.equal(await page.evaluate(()=>window.cancelled),true);
        assert.doesNotMatch(await page.locator('#parentMatrixBody').textContent(),/Seven day faucet/);
        if(mode==='late-date')assert.match(await child.innerText(),/Thirty day faucet/);
        else assert.equal(await page.evaluate(()=>PilotV5.releaseContext().view),'overview');
      }
      const calls=await get();
      if(mode==='late-date'){
        const changed=calls.filter(c=>c.url.startsWith(matrix+'?')&&c.url.includes('start_date=2026-11-14'));
        assert.equal(changed.length,1,JSON.stringify(calls));
        assert.equal(new URL(changed[0].url,origin).searchParams.get('first_family'),'true');
      }
      assert.deepEqual(calls.filter(r=>r.early).map(r=>r.url),fallback?[]:[first],mode);
      for(const p of ['/api/v1/stores','/api/v1/auth/me']){
        assert.equal(calls.filter(r=>r.url.split('?')[0]===p).length,fallback?1:0,mode);
      }
      if(!fallback)assert.equal(calls.filter(r=>r.url===first).length,mode==='network'?2:1,mode);
      if(!fallback&&!mode.startsWith('late')){
        assert.equal(calls.filter(r=>[matrix,overview].includes(r.url.split('?')[0])).length,
          mode==='network'?2:1,JSON.stringify(calls));
      }
      assert.deepEqual(errors,[],mode);
      await page.close();
    }
    await check('/workbench','overview');
    for(const mode of ['viewer','admin','network','expired','fallback','fallback-store','wrong-release',
                      'wrong-store','wrong-stage','wrong-date','wrong-count','late-date','late-page'])
      await check(direct,mode);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
