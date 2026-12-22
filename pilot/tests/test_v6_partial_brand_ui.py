"""Offline PC checks for a brand day with known zero exposure and other metrics pending."""
from datetime import date
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import test_v6_brand_ui as brand
import test_v6_products_ui as ui

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def reports(case):
    import test_v6_brand_routes as api

    c = api.BrandEvidence()
    case.addCleanup(c.doCleanups)
    c.setUp()
    c.products = [api.product(day,selected=('3.50','7.00','10.00','14.00')) for day in (api.FIRST,api.LAST)]
    def read(**params):
        return c.read(parent_asin=api.PARENT,category='faucet',**params)

    def snapshot():
        first=read()
        detail={x['campaign_id']:read(detail_id=x['id'],evidence_id=first['evidence_id'])
                for x in first['items']}
        return dict(first=first,details=detail)

    zero = api.priced('82',cost='0',sales='0',orders=0,units=0,name='有效零花费')
    one = api.exposure('81',asins=[api.CHILD,api.SIBLING],name='两款共享的品牌活动')
    another = api.exposure('83',kind='SBV',templates=3,name='仅返回曝光的活动')
    unrelated = api.exposure('84',asins=[api.SIBLING])
    c.selected[api.LAST]=api.partial(api.LAST,one,another,zero,unrelated)
    mixed=snapshot()
    c.selected[api.LAST]=api.partial(api.LAST,zero,unrelated)
    unlinked=snapshot()
    c.selected[api.LAST]=api.partial(api.LAST,another,api.priced('84',asins=[api.SIBLING]))
    only=snapshot()
    c.selected[api.FIRST]=api.pending(api.FIRST,api.entity('81'))
    c.selected[api.LAST]=api.partial(api.LAST,one,zero)
    pending=snapshot()
    return dict(**mixed,unlinked=unlinked,only=only,pending=pending)


@unittest.skipUnless(NODE,'Node.js is required')
class PartialBrand(unittest.TestCase):
    _run_ui=ui.ProductUiTests._run_ui

    def scenario(self,script):
        sample=reports(self)
        js='\n'.join((ROOT/'static/v6'/name).read_text('utf8') for name in ('term-report.js','brand.js'))
        self._run_ui(js+'\nconst sample='+json.dumps(sample)+';\n'+brand.FLOW+script)

    def test_complete_and_pending_rows_within_same_day(self):
        self.scenario(r"""
await send(sample.first);
const list=()=>target('campaigns').text;
assert.match(target('product').text,/\$7\.00/);
assert.match(target('product').text,/\$14\.00/);
assert.match(list(),/盘中 · 部分指标待返回/);
assert.match(list(),/曝光 0 · 其余待返回/);
assert.match(list(),/已返回小计 · 1 天/);
assert.match(list(),/\$3\.60/);
assert.match(list(),/有效零花费/);assert.match(list(),/\$0\.00/);
assert.doesNotMatch(list(),/缺活动日报|未取得品牌活动日报/);
target('store').open=true;target('store').ontoggle();
assert.match(target('store').text,/部分指标待返回/);
assert.match(target('store').text,/\$5\.60/);
btn('campaign');assert.equal(last().params.detail_id,sample.details['81'].detail_id);
await send(sample.details['81']);
const detail=target('campaign-days').text;
assert.match(detail,/曝光 0 · 其余待返回/);assert.match(detail,/共享 2 款/);
assert.match(detail,/\$3\.60/);assert.doesNotMatch(detail,/\$0\.00/);
btn('back');
const select=name=>target('campaigns').find(b=>b.tag==='button'&&b.text===name).handlers.click();
select('有效零花费');await send(sample.details['82']);
assert.match(target('campaign-days').text,/\$0\.00/);
assert.doesNotMatch(target('campaign-days').text,/曝光 0 · 其余待返回/);
btn('back');select('仅返回曝光的活动');await send(sample.details['83']);
assert.match(target('campaign-days').text,/曝光 0 · 其余待返回/);
assert.match(target('campaign-days').text,/3 个模板/);
assert.doesNotMatch(target('campaign-days').text,/\$0\.00|0 \/ 0/);
""")

    def test_store_partial_does_not_make_every_linked_campaign_pending(self):
        self.scenario(r"""
await send(sample.unlinked.first);
assert.match(target('campaigns').text,/盘中 · 部分指标待返回/);
assert.doesNotMatch(target('campaigns').text,/曝光 0 · 其余待返回/);
assert.match(target('campaigns').text,/\$0\.00/);
btn('reload');await send(sample.only.first);
assert.match(target('campaigns').text,/曝光 0 · 其余待返回/);
assert.doesNotMatch(target('campaigns').text,/\$0\.00/);
btn('reload');await send(sample.pending.first);
assert.match(target('campaigns').text,/待指标 1 天/);
assert.match(target('campaigns').text,/盘中 · 部分指标待返回/);
assert.match(target('campaigns').text,/曝光 0 · 其余待返回/);
""")

    def test_malformed_counts_prevent_false_zero_and_store_differences(self):
        self.scenario(r"""
for (const change of [
  d=>d.partial_days=0, d=>d.partial_days=null, d=>d.days[1].partial_report='yes',
  d=>d.days[1].partial_report=false, d=>d.days[0].partial_report=true,
  d=>d.days[1].exposure_only_rows=155, d=>d.days[1].exposure_only_rows=-1,
  d=>d.days[1].store_comparison.campaign=d.days[0].store_comparison.campaign,
  d=>d.days[1].store_comparison.difference=d.days[0].store_comparison.difference,
  d=>d.items[0].exposure_only_days=0, d=>d.items[0].pending_days=0,
  d=>d.items.at(-1).metrics=d.items[1].metrics
]) {
 const bad=structuredClone(sample.first);change(bad);await send(bad);
 assert.ok(target('retry'),String(change));btn('retry');
}
for (const change of [
  d=>d.metrics=sample.details['82'].items[0].days[1].metrics,
  d=>d.exposure_only_rows=0, d=>d.exposure_only_rows=2, d=>d.partial_report=false
]) {
 await send(sample.first);btn('campaign');
 const bad=structuredClone(sample.details['81']);change(bad.items[0].days[1]);await send(bad);
 assert.ok(target('retry'),String(change));btn('retry');
}
""")

    def test_click_product_drawer_and_restore_each_day_without_replacing_real_zero(self):
        if subprocess.run([NODE,'-e',"require('playwright')"],capture_output=True,timeout=10).returncode:
            self.skipTest('Playwright is not installed')
        import v5_workspace
        data=reports(self)
        pin=data['first']
        release=dict(stage=pin['stage'],release_id=pin['release_id'],first=date.fromisoformat(pin['start_date']),
                     closed_through=date.fromisoformat(pin['end_date']))
        with patch('v6_context.enabled',return_value=True),patch('v6_store.connect'), \
                patch('v6_context.current',return_value=release),patch.dict(os.environ,RUIYI_V6_PC_FAST='0'):
            page=v5_workspace.workbench().body.decode('utf8')
        result=subprocess.run([NODE,'-e',BROWSER],input=json.dumps([page,data]),cwd=ROOT,encoding='utf8',
                              capture_output=True,timeout=38)
        if result.returncode==77:
            self.skipTest('Local Chromium not installed')
        self.assertEqual(result.returncode,0,result.stderr+result.stdout)


BROWSER=r"""
const {chromium}=require('playwright'),fs=require('node:fs'),assert=require('node:assert/strict');
const [html,sample]=JSON.parse(fs.readFileSync(0,'utf8')),domain='https://offline.invalid';
const {store_id,stage,release_id,start_date,end_date,category,parent_asin,child_asin,published_at}=sample.first;
const pin={store_id,stage,release_id},scope={...pin,start_date,end_date},errors=[],reads=[];
async function route(r){
  const u=new URL(r.request().url()),p=u.pathname,q=Object.fromEntries(u.searchParams);
  if(u.origin!==domain)return r.abort();
  if(p==='/workbench')return r.fulfill({body:html,contentType:'text/html'});
  if(/^\/v6-assets\/[\w.-]+\.(js|css)$/.test(p)||/^\/v5-(shell|workbench)\.js$/.test(p)||
    /^\/v5-assets\/workbench-[a-z0-9]+\.css$/.test(p)){
    const fn=p.startsWith('/v5-assets')?'v5-vendor/workbench.css':p.slice(1).replace('v6-assets','v6');
    return r.fulfill({body:fs.readFileSync('static/'+fn),contentType:p.endsWith('css')?'text/css':'text/javascript'});
  }
  const send=json=>r.fulfill({json});
  if(p==='/api/v1/auth/me')return send({data:{user:{role:'viewer'}}});
  if(p==='/api/v1/stores')return send({data:{stores:[{...pin,categories:[category],operating_window:{start_date,end_date}}]}});
  if(p==='/api/v1/user/preferences/columns')return send({data:{revision:1,columns:['sales']}});
  if(p==='/api/v1/ads/parent-matrix')return send({...scope,status:'ready',page:1,total:0,parents:[],
    sales_start_date:start_date,sales_end_date:end_date,release_stage:stage,summary_only:true});
  if(p==='/api/v2/products')return send({meta:{...scope,category},total:1,level:'child',items:[{child_asin,parent_asin,
    assignment:'assigned',title:'浴室龙头',seller_skus:['demo'],values:{shared_ads_sb_cost:'7',shared_ads_sbv_cost:'14'},display:{},sources:{}}]});
  if(p==='/api/v2/ads/campaigns'){
    const meta={...scope,parent_asin,child_asin,category:q.category||'ALL',unassigned:false,level:'campaigns',
        published_at,timezone:'America/Los_Angeles',currency:'USD',window:+q.window,ad_type:q.ad_type,
        metric_scope:'complete',coverage_status:'ALL',summary_only:true};
    return send({meta,total:0,items:[],page:1,page_size:25,coverage:{profiles:[],settings:[],reports:[]}});
  }
  if(p==='/api/v2/ads/brand-allocation'){
    reads.push(q);
    return send(q.detail_id?Object.values(sample.details).find(d=>d.detail_id===q.detail_id):sample.first);
  }
  if(p==='/api/v2/sync')return send({...scope,closed_through:end_date,intraday:false,
    rows:100,received_at:published_at,last_closed:end_date,audit_history:[]});
  return send({status:'ready',data:{}});
}
(async()=>{
 let browser;
 try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
   args:['--disable-background-networking']});}
 catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
 const page=await browser.newPage({offline:true,viewport:{width:1280,height:880},locale:'zh-CN'});
 page.on('pageerror',e=>errors.push(e.message));
 page.setDefaultTimeout(3500);
 const brand=k=>page.locator('[data-brand="'+k+'"]:visible').first();
 const capture=async k=>{
    if(process.env.BRAND_PARTIAL_SCREEN)await page.screenshot({path:process.env.BRAND_PARTIAL_SCREEN+'-'+k+'.png'});
    assert.equal(await page.locator('[data-vp=brand-drawer]').evaluate(e=>e.scrollWidth-e.clientWidth),0);
    assert.ok(await page.locator('.vp-brand .vp-scroll:visible').evaluateAll(items=>items.every(e=>e.scrollWidth-e.clientWidth<=1)));
 };
 try{
   await page.route('**/*',route);
   await page.goto(domain+'/workbench?view=products&category='+category+'&parent_asin='+parent_asin+
                   '&child_asin='+child_asin+'&start_date='+start_date+'&end_date='+end_date);
   await page.locator('.vp-performance summary').first().click();
   assert.equal(reads.length,0);
   await page.locator('[data-vp=brand-allocation]').click();
   await brand('campaign').waitFor();
   await capture('mixed');
   const rows=brand('campaigns').locator('tbody tr');
   assert.equal(await rows.count(),3);
   assert.match(await rows.nth(0).innerText(),/已返回小计/);
   assert.match(await rows.nth(1).innerText(),/\$0.00/);
   assert.doesNotMatch(await rows.nth(2).innerText(),/\$0.00/);
   await brand('campaign').click();
   await brand('campaign-days').waitFor();
   await capture('days');
   await page.locator('[aria-label="逐日范围"]:visible').selectOption('pending');
   const detail=brand('campaign-days').locator('tbody tr');
   assert.equal(await detail.count(),1);
   assert.match(await detail.innerText(),/曝光 0 · 其余待返回/);
   assert.doesNotMatch(await detail.innerText(),/\$0.00|0 \/ 0/);
   await brand('back').click();
   await brand('store').locator('summary').first().click();
   await brand('store').locator('tbody').waitFor();
   assert.match(await brand('store').innerText(),/部分指标待返回/);
   await page.keyboard.press('Escape');
   assert.equal(reads.length,2);
   assert.equal(reads[1].evidence_id,sample.first.evidence_id);
   assert.deepEqual(errors,[]);
 } finally {await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
"""
