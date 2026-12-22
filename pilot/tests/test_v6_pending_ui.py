"""PC midnight snapshots. Synthetic API output only, no upstream request or DB access."""
from decimal import Decimal
import json
from pathlib import Path
import shutil
import subprocess
import unittest

import test_v6_brand_ui as brand
import test_v6_product_daily_ui as product
import test_v6_products_ui as ui
import test_v6_term_report_ui as terms


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def sp_receipts(test):
    import test_v6_mcp_product_routes as m
    case=m.ProductEvidence()
    test.addCleanup(case.doCleanups)
    case.setUp()
    case.members=[(day,m.CHILD,m.PARENT) for day in (m.FIRST,m.LAST)]
    scope=dict(parent_asin=m.PARENT,category="faucet")
    def read(**more):
        return case.read(**scope,**more)
    def report():
        one=read()
        pin=dict(evidence_id=one["evidence_id"])
        detail=read(detail_id=one["items"][0]["id"],**pin)
        args=dict(level="groups",campaign_id="81",**pin)
        groups=read(**args)
        by_group=read(detail_id=groups["items"][0]["id"],**args)
        return dict(one=one,detail=detail,groups=groups,by_group=by_group)

    case.selected[m.LAST]=m.pending(m.LAST,m.identity(),m.identity('2'),live=True)
    mixed=report()
    case.selected.pop(m.FIRST)
    case.configs()
    held=report()
    case.selected[m.LAST]=m.pending(m.LAST,m.identity('3',m.SIBLING),live=True)
    outside=read()
    case.selected[m.LAST]=m.seal(m.LAST,1)
    case.facts=[m.fact(m.LAST,metrics=(0,0,Decimal('0'),0,Decimal('0'),0,None,None,None))]
    zero=report()
    return dict(**mixed,held=held,outside=outside,zero=zero)


def brand_receipts(test):
    import test_v6_brand_routes as b
    import test_v6_mcp_product_routes as m
    case=b.BrandEvidence()
    test.addCleanup(case.doCleanups)
    case.setUp()
    case.products=[b.product(day,selected=('3.50','7.00','10.00','14.00')) for day in (b.FIRST,b.LAST)]
    entity=('81','品牌活动','paused','SB',['PRODUCT_COLLECTION'],[b.CHILD,b.SIBLING],2)
    case.selected[b.LAST]=m.pending(b.LAST,entity,live=True)
    def read(**more):
        return case.read(parent_asin=b.PARENT,category="faucet",**more)
    def report():
        first=read()
        detail=read(detail_id=first["items"][0]["id"],evidence_id=first["evidence_id"])
        return dict(first=first,detail=detail)
    mixed=report()
    # A previously observed day can still have a pending snapshot. It is not
    # intraday or a missing receipt merely because it contributes no spend.
    case.selected[b.FIRST]=m.pending(b.FIRST,entity)
    held=report()
    case.selected[b.FIRST]=m.seal(b.FIRST,1)
    case.rows=[b.row(b.FIRST,cost="0",sales="0",units=0)]
    zero=report()
    return dict(**mixed,held=held,zero=zero)


@unittest.skipUnless(NODE,"Node.js is required")
class PendingPerformance(unittest.TestCase):
    _run_ui=ui.ProductUiTests._run_ui

    def sp(self,scenario):
        data=sp_receipts(self)
        script=(ROOT/'static/v6/term-report.js').read_text('utf8')
        self._run_ui(script+'\nconst sample='+json.dumps(data)+';\n'+product.ENTRY+scenario)

    def brands(self,scenario):
        data=brand_receipts(self)
        scripts='\n'.join((ROOT/'static/v6'/file).read_text('utf8') for file in ('term-report.js','brand.js'))
        self._run_ui(scripts+'\nconst sample='+json.dumps(data)+';\n'+brand.FLOW+scenario)

    def test_sp_pinned_campaign_and_group_subtotal_uses_only_priced_rows(self):
        self.sp(r"""
await enter();
await send(sample.one);
assert.match(frame().text,/1 天有指标 · 1 天待返回/);
assert.match(frame().text,/已取小计/);
assert.match(frame().text,/\$3\.60/);
assert.match(frame().text,/29\.99%/);
assert.doesNotMatch(frame().text,/30\.00%|区间合计/);
press('promo-days',frame());
await send(sample.detail);
assert.match(frame().text,/已匹配 · 指标待返回/);
assert.match(frame().text,/29\.99%/);
assert.doesNotMatch(frame().text,/\$0\.00/);
press('promo-back');press('promo-groups',frame());
await send(sample.groups);
assert.match(frame().text,/1 天有指标 · 1 天待返回/);
assert.match(frame().text,/29\.99%/);
press('promo-days',frame());
await send(sample.by_group);
assert.match(frame().text,/已匹配 · 指标待返回/);
assert.match(frame().text,/\$3\.60/);
""")

    def test_sp_pending_preserves_identities_and_configuration_and_true_zeros(self):
        self.sp(r"""
await enter();
await send(sample.held.one);
assert.match(frame().text,/已关联 2 条推广记录/);
assert.match(frame().text,/仅配置/);
assert.match(frame().text,/待指标 1 天/);
assert.doesNotMatch(frame().text,/区间合计|已取小计|\$0\.00|有指标 0 天/);
press('promo-days',frame());await send(sample.held.detail);
assert.match(frame().text,/已匹配 · 指标待返回/);
assert.match(frame().text,/缺回执/);
assert.doesNotMatch(frame().text,/\$0\.00|0\.00%/);
press('promo-back');press('promo-groups',frame());await send(sample.held.groups);
assert.match(frame().text,/已关联 2 条推广记录/);
press('promo-days',frame());await send(sample.held.by_group);
assert.match(frame().text,/已匹配 · 指标待返回/);
press('promo-refresh');await send(sample.outside);
assert.match(frame().text,/待指标 1 天/);
assert.match(frame().text,/仅配置/);
assert.doesNotMatch(frame().text,/已关联 \d+ 条推广记录/);
press('promo-refresh');await send(sample.zero.one);
assert.match(frame().text,/\$0\.00/);
assert.doesNotMatch(frame().text,/待指标/);
const legacy=structuredClone(sample.zero.one);
delete legacy.pending_days;
for(const row of legacy.items){delete row.pending_days;delete row.pending_rows;}
press('promo-refresh');await send(legacy);
assert.match(frame().text,/\$0\.00/);
""")

    def test_sp_reject_mixed_counts_false_zero_or_reclassified_days(self):
        self.sp(r"""
await enter();
const rejected=()=>assert.ok(frame().find(x=>x.attrs.role==='alert'),frame().text.slice(0,160));
for(const bad of [
  x=>x.pending_days=0,x=>x.pending_days=null,x=>x.pending_days='1',x=>x.intraday_days++,
  x=>x.closed_days++,x=>x.status='ready',x=>x.items[0].pending_days=2,
  x=>x.items[0].pending_rows=1,x=>x.items[0].pending_rows=-1,x=>x.items[0].metrics.basis='ratio_of_sums',
  x=>x.days[1].received_at='2020-01-01T00:00:00-08:00'
]){
  const z=structuredClone(sample.one);bad(z);await send(z);rejected();press('promo-refresh');
}
const forged=structuredClone(sample.held.one);
forged.items[0].metrics=sample.zero.one.items[0].metrics;
await send(forged);rejected();press('promo-refresh');
await send(sample.one);press('promo-days',frame());
const wrong=structuredClone(sample.detail);
wrong.items[0].days.at(-1).metrics=sample.zero.one.items[0].metrics;
await send(wrong);rejected();
""")

    def test_brand_associations_and_product_shares_survive_pending_receipts(self):
        self.brands(r"""
await send(sample.first);
assert.match(target('campaigns').text,/已返回小计 · 1 天待指标/);
assert.match(target('campaigns').text,/\$3\.60/);
assert.match(target('product').text,/\$7\.00/);
btn('campaign');await send(sample.detail);
assert.match(target('campaign-days').text,/有关联 · 待指标/);
assert.match(target('campaign-days').text,/已暂停/);
assert.match(target('campaign-days').text,/商品集/);
btn('back');btn('reload');await send(sample.held.first);
assert.match(target('product').text,/\$7\.00/);
assert.match(target('product').text,/\$14\.00/);
assert.match(target('campaigns').text,/共享 2 款/);
assert.match(target('campaigns').text,/指标待返回/);
assert.doesNotMatch(target('campaigns').text,/缺活动日报|已返回小计|\$0\.00/);
target('store').open=true;target('store').ontoggle();
assert.match(target('store').text,/活动指标待返回/);
assert.match(target('store').text,/\$5\.60/);
assert.doesNotMatch(target('store').text,/\$0\.00/);
btn('campaign');await send(sample.held.detail);
assert.match(target('campaign-days').text,/2 个模板/);
assert.doesNotMatch(target('campaign-days').text,/\$0\.00|0 \/ 0/);
btn('back');btn('reload');await send(sample.zero.first);
assert.match(target('campaigns').text,/\$0\.00/);
assert.match(target('campaigns').text,/已返回小计/);
""")

    def test_brand_reject_fabricated_comparison_pending_amounts_and_mismatches(self):
        self.brands(r"""
for(const bad of [
  x=>x.pending_days=null,x=>x.pending_days=0,x=>x.closed_days++,x=>x.intraday_days++,
  x=>x.items[0].pending_days=0,x=>x.items[0].pending_rows=0,
  x=>x.days[1].store_comparison.campaign=x.days[0].store_comparison.campaign,
  x=>x.days[1].store_comparison.difference=x.days[0].store_comparison.difference
]){
  const z=structuredClone(sample.first);bad(z);await send(z);assert.ok(target('retry'));btn('retry');
}
const forged=structuredClone(sample.held.first);
forged.items[0].metrics=sample.zero.first.items[0].metrics;
await send(forged);assert.ok(target('retry'));btn('retry');
await send(sample.first);btn('campaign');
const wrong=structuredClone(sample.detail);
wrong.items[0].days.at(-1).metrics=sample.zero.first.items[0].metrics;
await send(wrong);assert.ok(target('retry'));
""")

    def test_intraday_empty_receipt_beats_no_matching_product_and_no_hits(self):
        terms.DailySearchReport.run_js(self,r"""
const empty=q=>({...payload(q),total:0,items:[],covered_days:1,closed_days:0,intraday_days:1,
  days:dates.map(day=>day===dates[6]?{day,status:'intraday',rows:0,received_at:atTime}:
    {day,status:'missing',received_at:null,rows:null})});
await open(empty);
assert.match(text('empty'),/盘中空回执/);assert.match(text('empty'),/暂未返回客户搜索原词/);
assert.match(text('empty'),/其余日期缺回执/);assert.doesNotMatch(text('empty'),/没有匹配/);
const child='B000000001',product={child_asin:child,parent_asin:null,unassigned:false,category:'ALL'};
await window.PilotTermReport.mount(host,{...opts,product,request:async(path,q)=>{
  const d=empty(q);
  d.days=d.days.map(day=>({...day,product_status:'missing',product_matched:false}));
  return {...d,product:{...product,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',
    covered_days:0,matched_days:0,available_days:0}};
}},{ad_type:'SP'});
assert.match(text('empty'),/盘中空回执/);assert.doesNotMatch(text('empty'),/缺少可核对的关联日/);
await open(q=>{const d=empty(q);d.days.at(-1).rows=100;return d;});
assert.doesNotMatch(text('empty'),/盘中空回执/);
await open(q=>{const d=serve(q);d.days=d.days.map((r,i)=>i===6?{...r,rows:0}:r);return d;});
await press('term');await press('day-next');
assert.match(text('selected'),/盘中空回执/);
assert.match(at('day',6).textContent,/盘中空回执/);
""")

    def test_pc_template_navigation_with_only_identity_and_empty_keyword_receipts(self):
        if subprocess.run([NODE,"-e","require('playwright')"],capture_output=True,timeout=10).returncode:
            self.skipTest("Requires Playwright")
        from datetime import date
        from unittest.mock import patch
        import os
        import v5_workspace

        sp=sp_receipts(self)
        sb=brand_receipts(self)
        self.assertEqual(sp['one']['store_id'],sb['first']['store_id'])
        head=sp['one']
        release=dict(stage=head['stage'],release_id=head['release_id'],first=date.fromisoformat(head['start_date']),
                     closed_through=date.fromisoformat(head['end_date']))
        with patch('v6_context.enabled',return_value=True),patch('v6_store.connect'), \
                patch('v6_context.current',return_value=release),patch.dict(os.environ,RUIYI_V6_PC_FAST='0'):
            template=v5_workspace.workbench().body.decode("utf8")
        test=subprocess.run([NODE,'-e',PC],input=json.dumps([template,sp,sb]),cwd=ROOT,
                            encoding='utf8',capture_output=True,timeout=50)
        if test.returncode==77:
            self.skipTest('Requires local Chromium headless shell')
        self.assertEqual(test.returncode,0,test.stderr+test.stdout)


PC = r"""
const fs=require('node:fs'),assert=require('node:assert/strict'),{chromium}=require('playwright');
const [html,sp,sb]=JSON.parse(fs.readFileSync(0,'utf8')),origin='https://offline.invalid';
const {store_id,release_id,stage,start_date,end_date,parent_asin,child_asin,category,published_at}=sp.one;
const pin={store_id,stage,release_id},meta={...pin,start_date,end_date,category,parent_asin,child_asin};
const requests=[],errors=[];
let mode='held';
async function respond(route) {
  const u=new URL(route.request().url()),p=u.pathname,q=Object.fromEntries(u.searchParams);
  const json=data=>route.fulfill({json:data});
  if(u.origin!==origin)return route.abort();
  if(p==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
  if(/^\/v6-assets\/[\w.-]+\.(js|css)$/.test(p)||/^\/v5-(shell|workbench)\.js$/.test(p)||
     /^\/v5-assets\/workbench-[a-z0-9]+\.css$/.test(p)){
    const fn=p.startsWith('/v5-assets')?'v5-vendor/workbench.css':p.slice(1).replace('v6-assets','v6');
    return route.fulfill({body:fs.readFileSync('static/'+fn),contentType:p.endsWith('css')?'text/css':'text/javascript'});
  }
  if(p==='/api/v1/auth/me')return json({data:{user:{role:'viewer',username:'fixture'}}});
  if(p==='/api/v1/stores')return json({data:{stores:[{...pin,categories:[category],operating_window:{start_date,end_date}}]}});
  if(p==='/api/v1/user/preferences/columns')return json({data:{revision:1,columns:['sales']}});
  if(p==='/api/v1/ads/parent-matrix')return json({...meta,release_stage:stage,status:'ready',parents:[],
    page:1,total:0,page_size:25,summary_only:true,sales_start_date:start_date,sales_end_date:end_date});
  if(p==='/api/v2/products')return json({meta,page:1,total:1,level:'child',items:[{child_asin,parent_asin,
    title:'哑光黑瀑布面盆龙头',assignment:'assigned',values:{shared_ads_sb_cost:'7.00',shared_ads_sbv_cost:'14'},
    display:{},sources:{},seller_skus:['fixture']}]});
  if(p==='/api/v2/sync')return json({...meta,rows:1660,published_at,received_at:published_at,audit_history:[],
    last_closed:end_date,closed_coverage:{days:2,native:2,matched:2},intraday:false});
  if(p==='/api/v2/ads/campaigns')return json({page:1,page_size:25,items:[],total:0,coverage:{profiles:[],settings:[],reports:[]},
    meta:{...meta,window:7,ad_type:'ALL',unassigned:false,metric_scope:'complete',coverage_status:'ALL',summary_only:true,
      timezone:'America/Los_Angeles',currency:'USD',published_at,level:'campaigns'}});
  if(p.startsWith('/api/v2/ads/'))requests.push([p,q]);
  if(p.endsWith('/product-performance-evidence')){
    const data=sp[mode]||sp;
    return json(q.detail_id?data.detail:data.one);
  }
  if(p.endsWith('/brand-allocation')){
    const data=sb[mode]||sb;
    return json(q.detail_id?data.detail:data.first);
  }
  if(p.endsWith('/product-terms')){
    const stamp=end_date+'T00:01:01-08:00';
    return json({...meta,independent_snapshot:true,source:'lingxing-mcp',ad_type:'SP',timezone:'America/Los_Angeles',
      currency:'USD',attribution:'provider_default',evidence_id:'e'.repeat(64),page:1,page_size:25,
      total:0,items:[],search:'',start_date,end_date,covered_days:1,expected_days:2,closed_days:0,intraday_days:1,
      status:'partial',observed_at:stamp,published_at,after_release:false,product:{category,child_asin,parent_asin,
        unassigned:false,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',covered_days:0,matched_days:0,
        available_days:0},days:[{day:start_date,status:'missing',rows:null,received_at:null,product_status:'missing',
        product_matched:false},{day:end_date,status:'intraday',rows:0,received_at:stamp,product_status:'missing',product_matched:false}]});
  }
  return json({status:'ready',data:{}});
}
(async()=>{
 let b;
 try{b=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
   args:['--disable-background-networking']});}
 catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
 const p=await b.newPage({offline:true,viewport:{width:1280,height:880},locale:'zh-CN'});
 p.setDefaultTimeout(3400);
 p.on('pageerror',e=>errors.push(e.message));
 const first=key=>p.locator(key+':visible').first(),vp=k=>first('[data-vp="'+k+'"]');
 const br=k=>first('[data-brand="'+k+'"]');
 const shot=async k=>{
   if(process.env.PENDING_PC_SCREEN)await p.screenshot({path:process.env.PENDING_PC_SCREEN+'-'+k+'.png'});
   assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
 };
 try{
   await p.route('**/*',respond);
   await p.goto(origin+'/workbench?view=products&category='+category+'&parent_asin='+parent_asin+'&child_asin='+
      child_asin+'&start_date='+start_date+'&end_date='+end_date);
   await vp('product-daily').click();await vp('promo-days').waitFor();
   assert.ok((await vp('promo-report').innerText()).includes('待指标 1 天'));
   await shot('sp');
   await vp('promo-days').click();
   await first('[aria-label="日报日期筛选"]').selectOption('pending');
   assert.equal(await p.locator('.vp-promo-page:visible tbody tr').count(),1);
   assert.match(await vp('promo-report').innerText(),/已匹配 · 指标待返回/);
   mode='mixed';await vp('promo-refresh').click();await vp('promo-days').waitFor();
   assert.match(await vp('promo-report').innerText(),/\$3\.60/);
   await shot('mixed');
   await vp('promo-back').click();mode='held';
   await first('.vp-performance summary').click();await vp('brand-allocation').click();
   await br('campaign').waitFor();
   assert.match(await br('product').innerText(),/\$7\.00/);
   assert.doesNotMatch(await br('campaigns').innerText(),/\$0\.00/);
   await br('store').locator('summary').first().click();
   await br('store').locator('tbody').waitFor();
   await shot('sb');
   assert.match(await br('store').innerText(),/活动指标待返回/);
   await br('campaign').click();await br('campaign-days').waitFor();
   await first('[aria-label="逐日范围"]').selectOption('pending');
   assert.match(await br('campaign-days').innerText(),/有关联 · 待指标/);
   await shot('sb-detail');
   await p.keyboard.press('Escape');
   await vp('product-terms').click();
   await first('[data-trp=empty]').waitFor();
   assert.match(await first('[data-trp=empty]').innerText(),/盘中空回执/);
   await shot('terms');
   assert.ok(requests.every(([,q])=>q.parent_asin===parent_asin&&q.child_asin===child_asin&&
     q.store_id===store_id&&q.release_id===String(release_id)));
   assert.deepEqual(errors,[]);
 }catch(e){console.error((await p.locator('body').innerText()).slice(-400),errors);throw e;}
 finally{await b.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
"""
