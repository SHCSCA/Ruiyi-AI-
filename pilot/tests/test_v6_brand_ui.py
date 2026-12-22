"""Offline PC tests using public API serialization and synthetic brand receipts."""
from datetime import date, timedelta
from decimal import Decimal as D
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import test_v6_products_ui as products


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')


def responses():
    from v6_metrics import bounds
    from v6_data_routes import public
    import v6_brand_routes as service

    shop='GOTONOVO-US'
    child,parent='B123456789','P000000001'
    dates=[date(2026,12,7)+timedelta(days=i) for i in range(7)]
    pin={'store_id':shop,'sid':41,'stage':'preview','release_id':88,
         'published':bounds(dates[-1])[1]+timedelta(hours=1),'closed_through':dates[-1]}
    picked=service.Options(child_asin=child,parent_asin=parent,category='faucet')
    def amounts(*values):
        return dict(zip(service._FIELDS,map(D,values),strict=True))

    selected={}
    reports={}
    product={}
    for i,day in enumerate(dates):
        product[day]=dict(batch='product-'+str(i),members={child},received=bounds(day)[1],
                          allocation=amounts(1,2,8,4),store=amounts(120,70,800,400))
        if i<2:
            continue
        selected[day]=dict(capture_id='cap'+str(i),manifest_sha256='sha'+str(i),row_count=0,
                           last_seen=bounds(day)[1]+timedelta(hours=2))
        reports[day]={}
        if i==2:
            continue
        def sample(name,kind,asins,spend):
            return dict(campaign_name=name,state='enabled',kind=kind,template_count=2,
                        asins=set(asins),creative_types=['video' if kind=='SBV' else 'product_collection'],
                        metrics=service._metrics(1,(110,17,D(spend),3,D('123.456'),7,D('1.04'),D('3.14'),D('1.87'))))
        reports[day]['811']=sample('品牌龙头 · 三款共享','SB',[child,'B222222222','B333333333'],'108.125')
        reports[day]['812']=sample('花洒视频','SBV',['B222222222'],'70')
        if i==3:
            reports[day]['811']['asins'].discard(child)
        if i==4:
            reports[day]['814']=sample('混合 · 费用未拆','MIXED',[child],'2.04')
        if i==6:
            for num in range(19):
                reports[day][str(910+num)]=sample('系列视频 '+str(num),'SBV',[child],'1.00')
        selected[day]['row_count']=len(reports[day])

    with patch.object(service,'bound',return_value=(shop,41,'1205581')), \
            patch.object(service,'_held_reviews',return_value={},create=True), \
            patch.object(service,'_selected',return_value=selected), \
            patch.object(service,'_product_days',return_value=product), \
            patch.object(service,'_campaign_days',return_value=reports):
        def query(page=1,proof=None,item=None):
            return public(service._read(None,pin,dates,picked,page,20,proof,item))
        first=query()
        second=query(2,first['evidence_id'])
        detail=query(1,first['evidence_id'],first['items'][0]['id'])
        selected.clear()
        reports.clear()
        missing=query()
    return dict(first=first,second=second,detail=detail,missing=missing,review=held(first["days"][0]["day"]))


def held(day):
    def pairs(*values):
        return {k:dict(campaign=a,group=b) for k,(a,b) in zip(
            ("impressions","clicks","spends","sales","orders","ad_units"),values,strict=True)}
    return dict(day=day,checked_at="2026-12-17T01:01:05-08:00",product_spend="190.00",
                campaign_count=154,group_count=155,matched=152,different_count=2,
                metrics=pairs((29381,29403),(168,169),("188.06","190.00"),("1039.45","849.46"),(12,11),(15,14)),
                items=[
                    dict(campaign_id="9923372036854775809",campaign_name="差异样例甲",
                         group_ids=["9923372036854775811","9923372036854775812"],linked=True,
                         metrics=pairs((1,23),(0,1),("0.0001","1.9400"),("189.99","0.00"),(1,0),(None,0))),
                    dict(campaign_id="9923372036854775808",campaign_name="差异样例乙",
                         group_ids=["9923372036854775813"],linked=False,
                         metrics=pairs((0,0),(0,0),("0","0.0001"),("0","0.00"),(0,0),(None,None)))])


FLOW = r"""
const {store_id,stage,release_id,start_date,end_date,category,child_asin,parent_asin}=sample.first;
const scope={store_id,stage,release_id,start_date,end_date,category};
const pin={...scope,asin:child_asin,level:'child',tab:'campaigns',boundParent:parent_asin};
const report=()=>body.find(x=>x.attrs['data-vp']==='brand-drawer');
const target=k=>report()?.find(x=>x.attrs['data-brand']===k);
const launch=()=>body.find(x=>x.attrs['data-vp']==='brand-allocation').handlers.click();
const btn=k=>target(k).handlers.click();
const stop=()=>report().find(n=>n.attrs['aria-label']==='关闭品牌分摊依据').handlers.click();
const item={child_asin,parent_asin,assignment:'assigned',seller_skus:['B-01'],title:'面盆龙头',
  values:{amount:'500',spend:'99',shared_ads_sb_cost:'7.0000',shared_ads_sbv_cost:'14.00'},sources:{},display:{}};
window.PilotV6Products.open(pin);
await send({meta:scope,page:1,total:1,items:[item]});
await sendAds('campaigns',{meta:{...scope,parent_asin,child_asin},page:1,total:0,page_size:25,items:[]});
assert.equal(requests.length,2);
launch();
assert.equal(last().path,'/api/v2/ads/brand-allocation');
assert.deepEqual(last().params,{store_id,release_id:String(release_id),start_date,end_date,
  category,parent_asin,child_asin,unassigned:'false',page:'1',page_size:'20'});
"""


@unittest.skipUnless(NODE,'Node.js required')
class BrandDrawer(unittest.TestCase):
    _run_ui = products.ProductUiTests._run_ui

    def play(self,scenario):
        modules='\n'.join((ROOT/'static/v6'/name).read_text('utf8') for name in ('term-report.js','brand.js'))
        self._run_ui(modules+'\nconst sample='+json.dumps(responses())+';\n'+FLOW+scenario)

    def test_campaign_spend_never_fills_product_or_missing_days(self):
        self.play(r"""
await send(sample.first);
assert.equal(target('held-review'),undefined);
assert.match(target('product').text,/\$7\.00/);assert.match(target('product').text,/\$14\.00/);
assert.match(target('campaigns').text,/\$324\.38/);
assert.match(target('campaigns').text,/共享 3 款/);
assert.doesNotMatch(target('product').text,/\$324\.38/);
assert.match(target('campaigns').text,/5 \/ 7 天/);
btn('campaign');
assert.equal(last().params.detail_id,sample.first.items[0].id);
assert.equal(last().params.evidence_id,sample.first.evidence_id);
await send(sample.detail);
assert.match(target('campaign-days').text,/2 个模板/);
assert.match(target('campaign-days').text,/空报表/);
assert.match(target('campaign-days').text,/无匹配创意/);
assert.match(target('campaign-days').text,/缺活动日报/);
assert.doesNotMatch(target('campaign-days').text,/\$0\.00/);
const size=requests.length;btn('back');assert.equal(requests.length,size);
stop();
launch();await send(sample.missing);
assert.match(target('product').text,/\$7\.00/);
assert.ok(target('campaigns').text.includes('本期未取得品牌活动日报'));
assert.doesNotMatch(target('campaigns').text,/\$324\.38/);
stop();
""")

    def test_whole_store_review_is_separate_from_the_missing_day_and_linked_creatives(self):
        self.play(r"""
const d=structuredClone(sample.missing);
d.days[0].held_review=sample.review;
await send(d);
const held=target('held-review');
assert.ok(held&&held.tag==='details');
assert.match(held.text,/全店品牌差异待核 · 2026-12-07/);
assert.doesNotMatch(held.text,/差异样例甲/);
assert.match(target('campaigns').text,/本期未取得品牌活动日报/);
assert.match(target('product').text,/\$7\.00/);
const before=requests.length;
held.open=true;held.ontoggle();
assert.equal(requests.length,before);
for(const expected of ['差异样例甲','差异样例乙','未计入正式日报','全店','创意关联所选商品','未见与所选商品的创意关联',
  '复核接收时间（美西）','2026-12-17 01:01:05-08:00','可比指标一致','SB + SBV','154','155',
  '9923372036854775809','9923372036854775808','9923372036854775811','9923372036854775812',
  '29,381','29,403','$190.00','$188.06','$1,039.45','$849.46','$0.0001','$0.00'])
  assert.ok(held.text.includes(expected),expected);
assert.doesNotMatch(held.text,/ROAS|ACOS|undefined|null/);
assert.doesNotMatch(target('product').text,/\$188\.06|\$190\.00/);
assert.doesNotMatch(target('campaigns').text,/差异样例甲|差异样例乙/);
const a=held.find(x=>x.tag==='tr'&&x.text.includes('差异样例甲'));
const b=held.find(x=>x.tag==='tr'&&x.text.includes('差异样例乙'));
assert.equal(a.lastElementChild.text,'—0');
assert.equal(b.lastElementChild.text,'——');
stop();launch();
const unlinked=structuredClone(d);
unlinked.days[0].held_review.items[0].linked=false;
await send(unlinked);
const other=target('held-review');
other.open=true;other.ontoggle();
assert.match(other.text,/其中 0 个与所选商品有创意关联/);
assert.match(other.text,/9923372036854775809/);
assert.match(target('campaigns').text,/本期未取得品牌活动日报/);
assert.doesNotMatch(target('product').text,/\$188\.06|\$190\.00/);
""")

    def test_reject_changed_review_scope_counts_invalid_time_and_inexact_numbers(self):
        self.play(r"""
for(const mutate of [
  h=>h.day='2026-12-08', h=>h.checked_at='2026-12-08T00:30:00-07:00',
  h=>h.checked_at='2026-12-06T22:30:00-08:00',h=>h.checked_at='2026-12-14T09:55:00',
  h=>h.matched--,h=>h.group_count=153,h=>h.different_count++,h=>h.campaign_count='154',
  h=>h.items.pop(),h=>h.items[1].campaign_id=h.items[0].campaign_id,
  h=>h.items[1].campaign_id=Number(h.items[1].campaign_id),h=>h.items[1].linked=0,
  h=>h.items[1].group_ids=[],h=>h.items[1].group_ids=['2','2'],h=>h.items[1].group_ids=[99],
  h=>h.metrics.sales.group=89,h=>h.metrics.orders.group='1',h=>delete h.metrics.impressions,
  h=>h.product_spend='190.00000001',h=>h.items[0].metrics.sales.campaign=null,
  h=>h.items[1].metrics.spends.campaign='0.00010',h=>delete h.items[0].metrics.ad_units.group,
  h=>h.items[1].metrics.orders.campaign=Number.MAX_SAFE_INTEGER+1
]){
  const d=structuredClone(sample.first);
  d.days[0].held_review=structuredClone(sample.review);mutate(d.days[0].held_review);
  await send(d);assert.ok(target('retry'),String(mutate));assert.ok(!target('held-review'));btn('retry');
}
const conflict=structuredClone(sample.first);
conflict.days[6].held_review={...sample.review,day:conflict.days[6].day};
await send(conflict);assert.ok(target('retry'));btn('retry');
const first=structuredClone(sample.first);
first.days[0].held_review=sample.review;
await send(first);btn('campaign');
await send(sample.detail);assert.ok(target('retry'));
""")

    def test_template_snapshot_separate_from_report_and_guarded_by_campaign(self):
        self.play(r"""
await send(sample.first);
btn("campaign");
await send(sample.detail);
const reqs=requests.length;
btn('read-timing');
assert.equal(last().path,'/api/v2/ads/timing-evidence');
assert.equal(requests.length,reqs+1);
assert.deepEqual(last().params,{store_id,release_id:String(release_id),ad_type:'SB',campaign_id:'811'});
const template={name:'scope-only',start_date:'2026-09-08 00:00:00',end_date:'2047-09-30 23:59:59',
   ad_types:['SB'],campaign_count:1,base_value:'30.0000',timezone:'America/Los_Angeles'};
const data={store_id,release_id,stage,ad_type:'SB',campaign_id:'811',source:'lingxing-mcp',
  timezone:'America/Los_Angeles',basis:'independent_snapshot',historical_metrics:false,status:'ready',
  observed_at:'2026-12-13T09:30:00-08:00',campaign_count:1,template_count:1,items:[template]};
await send({...data,campaign_id:'812'});
assert.doesNotMatch(report().text,/scope-only/);
assert.match(report().text,/未能核实该活动模板/);
btn('read-timing');await send(data);
assert.match(report().text,/scope-only/);assert.match(report().text,/\$30\.00/);
assert.match(report().text,/基准预算不代表分时实际预算/);
btn('read-timing');const stale=last();btn('back');
stale.finish(data);await step();assert.doesNotMatch(report().text,/scope-only/);
""")

    def test_blocked_fields_label_only_the_affected_subtotals(self):
        self.play(r"""
const d=structuredClone(sample.first);
const c=d.days[4].store_comparison;
// An unclassified charge can block the cost comparison without blocking sales.
c.blocked_fields=['shared_ads_sb_cost','shared_ads_sbv_cost'];
c.unsplit_sales='0.00';
for(const k of ['shared_ads_sb_sales','shared_ads_sbv_sales']){
  c.difference[k]=d.days[5].store_comparison.difference[k];
}
await send(d);
const store=target('store');store.open=true;store.ontoggle();
const day=i=>store.find(x=>x.tag==='tr'&&x.text.includes(d.days[i].day));
const mixed=day(4),normal=day(5);
assert.match(mixed.childNodes[1].text,/活动金额/);
assert.doesNotMatch(mixed.text,/活动合计/);
for(const i of [2,3]){
  const cell=mixed.childNodes[i].childNodes[0];
  assert.match(cell.text,/已分类小计，另有未拆分活动/);
  assert.equal(cell.childNodes[2].text,'—');
}
assert.match(mixed.childNodes[2].text,/108\.125/);
for(const i of [4,5]){
  assert.doesNotMatch(mixed.childNodes[i].text,/已分类小计|未拆分/);
  assert.equal(mixed.childNodes[i].text,normal.childNodes[i].text);
}
assert.match(normal.text,/活动合计/);
assert.doesNotMatch(normal.text,/已分类小计/);
""")

    def test_wrong_scope_and_campaign_replacement_are_rejected(self):
        self.play(r"""
const rejected=()=>assert.ok(target('retry'));
for(const patch of [{child_asin:null},{parent_asin:null},{ad_type:'SP'},{stage:'wrong'},
   {unassigned:true},{category:'ALL'},{after_release:false},{independent_snapshot:false},
   {allocation:{...sample.first.allocation,shared_ads_sb_cost:'324.38'}}]){
  await send({...sample.first,...patch});rejected();btn('retry');
}
const wrong=structuredClone(sample.first);
wrong.days[2].store_comparison.scope='product';
await send(wrong);rejected();btn('retry');
const gap=structuredClone(sample.first);
gap.days[6].store_comparison.difference.shared_ads_sb_cost='123';
await send(gap);rejected();btn('retry');
await send(sample.first);btn('campaign');
const swapped=structuredClone(sample.detail);
swapped.items[0].days.at(-1).metrics.cost='7777.00';
await send(swapped);rejected();assert.doesNotMatch(report().text,/7777/);
btn('retry');const race=last();stop();assert.ok(race.signal.aborted);
race.finish(sample.first);await step();assert.equal(report(),undefined);
""")

    def test_real_pc_under_original_channel_disclosure(self):
        if subprocess.run([NODE,'-e',"require('playwright')"],capture_output=True,timeout=10).returncode:
            self.skipTest('Playwright required')
        import v5_workspace
        data=responses()
        for result in ('first','second','detail'):
            data[result]['days'][0]['held_review']=data['review']
        pin=data['first']
        release=dict(stage=pin['stage'],release_id=pin['release_id'],first=date.fromisoformat(pin['start_date']),
                     closed_through=date.fromisoformat(pin['end_date']))
        with patch('v6_context.enabled',return_value=True),patch('v6_store.connect'), \
                patch('v6_context.current',return_value=release),patch.dict(os.environ,RUIYI_V6_PC_FAST='0'):
            page=v5_workspace.workbench().body.decode('utf8')
        result=subprocess.run([NODE,'-e',BROWSER],input=json.dumps([page,data]),cwd=ROOT,encoding='utf8',
                              capture_output=True,timeout=40)
        if result.returncode==77:
            self.skipTest('Local headless shell unavailable')
        self.assertEqual(result.returncode,0,result.stderr+result.stdout)

    def test_actual_fastapi_response_includes_unattributed_campaign_comparison(self):
        import test_v6_brand_routes as api
        case=api.BrandEvidence()
        self.addCleanup(case.doCleanups)
        case.setUp()
        first=case.read(parent_asin=api.PARENT,category='faucet')
        detail=case.read(parent_asin=api.PARENT,category='faucet',detail_id=first['items'][0]['id'],
                         evidence_id=first['evidence_id'])
        modules='\n'.join((ROOT/'static/v6'/name).read_text('utf8') for name in ('term-report.js','brand.js'))
        flow=FLOW.replace("shared_ads_sb_cost:'7.0000',shared_ads_sbv_cost:'14.00'",
                          "shared_ads_sb_cost:'4.06',shared_ads_sbv_cost:'2.00'")
        self._run_ui(modules+'\nconst sample='+json.dumps(dict(first=first,detail=detail))+';\n'+flow+r"""
await send(sample.first);
assert.match(target('product').text,/\$4\.06/);
assert.match(target('campaigns').text,/共享 2 款/);
assert.match(target('campaigns').text,/\$10\.60/);
assert.ok(!target('product').text.includes('$10.60'));
assert.ok(!target('store').text.includes('$5.60'));
btn('campaign');await send(sample.detail);
assert.match(target('campaign-days').text,/已暂停/);
assert.match(target('campaign-days').text,/商品集/);
assert.match(target('campaign-days').text,/1 个模板/);
assert.match(target('campaign-days').text,/0 \/ —/);
""")


BROWSER = r"""
const {chromium}=require('playwright'),fs=require('fs'),assert=require('node:assert/strict');
const [html,samples]=JSON.parse(fs.readFileSync(0,'utf8')),domain='https://offline.invalid';
const {store_id,stage,release_id,start_date,end_date,category,parent_asin,child_asin,published_at}=samples.first;
const pin={store_id,stage,release_id},scope={...pin,start_date,end_date};
const errors=[],reads=[];
async function intercept(route){
  const req=route.request(),u=new URL(req.url()),p=u.pathname,q=Object.fromEntries(u.searchParams);
  if(u.origin!==domain)return route.abort();
  if(p==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
  if(/^\/v6-assets\/[\w.-]+\.(js|css)$/.test(p)||/^\/v5-(shell|workbench)\.js$/.test(p)||
    /^\/v5-assets\/workbench-[a-z0-9]+\.css$/.test(p)){
    const fn=p.startsWith('/v5-assets')?'v5-vendor/workbench.css':p.slice(1).replace('v6-assets','v6');
    return route.fulfill({body:fs.readFileSync('static/'+fn),contentType:p.endsWith('css')?'text/css':'text/javascript'});
  }
  const json=body=>route.fulfill({json:body});
  if(p==='/api/v1/auth/me')return json({data:{user:{role:'viewer'}}});
  if(p==='/api/v1/stores')return json({data:{stores:[{...pin,categories:[category],operating_window:{start_date,end_date}}]}});
  if(p==='/api/v1/user/preferences/columns')return json({data:{revision:1,columns:['sales']}});
  if(p==='/api/v1/ads/parent-matrix')return json({...scope,status:'ready',page:1,total:0,parents:[],
    sales_start_date:start_date,sales_end_date:end_date,release_stage:stage,summary_only:true});
  if(p==='/api/v2/products')return json({meta:{...scope,category},total:1,level:'child',items:[{child_asin,parent_asin,
    assignment:'assigned',title:'黑色浴室龙头',seller_skus:['B-13'],values:{shared_ads_sb_cost:'7',shared_ads_sbv_cost:'14'},display:{},sources:{}}]});
  if(p==='/api/v2/ads/campaigns'){
    const meta={...scope,parent_asin,child_asin,category:q.category||'ALL',unassigned:false,level:'campaigns',
        published_at,timezone:'America/Los_Angeles',currency:'USD',window:+q.window,ad_type:q.ad_type,
        metric_scope:'complete',coverage_status:'ALL',summary_only:true};
    return json({meta,total:0,items:[],page:1,page_size:25,coverage:{profiles:[],settings:[],reports:[]}});
  }
  if(p==='/api/v2/ads/brand-allocation'){
    reads.push(q);
    return json(q.detail_id?samples.detail:q.page==='2'?samples.second:samples.first);
  }
  if(p==='/api/v2/sync')return json({...scope,closed_through:end_date,intraday:false,
    rows:100,received_at:published_at,last_closed:end_date,audit_history:[]});
  return json({status:'ready',data:{}});
}
(async()=>{
  let b;
  try{b=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    args:['--disable-background-networking']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
  const p=await b.newPage({offline:true,viewport:{width:1280,height:880},locale:'zh-CN'});
  p.setDefaultTimeout(3500);p.on('pageerror',e=>errors.push(e.message));
  const vp=k=>p.locator('[data-vp="'+k+'"]:visible').first();
  const brand=k=>p.locator('[data-brand="'+k+'"]:visible').first();
  const snap=async k=>{
    if(process.env.BRAND_SNAPSHOT)await p.screenshot({path:process.env.BRAND_SNAPSHOT+'-'+k+'.png'});
    assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    if(k!=='entry')assert.equal(await vp('brand-drawer').evaluate(n=>n.scrollWidth-n.clientWidth),0);
  };
  try{
    await p.route('**/*',intercept);
    await p.goto(domain+'/workbench?view=products&category='+category+'&parent_asin='+parent_asin+
      '&child_asin='+child_asin+'&start_date='+start_date+'&end_date='+end_date);
    await vp('product-daily').waitFor();
    assert.equal(await vp('brand-allocation').isVisible(),true);
    assert.equal(await p.locator('[data-vp=brand-allocation]').count(),1);
    assert.equal(await p.locator('[data-vp=brand-from-list]').count(),0);
    assert.equal(await p.locator('.vp-performance[open]').count(),0);
    await snap('entry');
    assert.equal(reads.length,0);
    await vp('brand-allocation').click();
    await brand('product').waitFor();
    await snap('default');
    const held=brand('held-review');
    assert.match(await held.innerText(),/全店品牌差异待核 · 2026-12-07/);
    await held.locator('summary').click();
    await held.locator('table').first().waitFor();
    assert.equal(await held.locator('table').count(),2);
    assert.match(await held.innerText(),/9923372036854775809/);
    assert.match(await held.innerText(),/\$0\.0001/);
    assert.match(await held.innerText(),/未计入正式日报/);
    assert.equal(reads.length,1);
    await held.locator('summary').click();
    assert.equal(await brand('allocation-days').locator('tbody tr').count(),0);
    await brand('allocation-days').locator('summary').first().click();
    await brand('allocation-days').locator('tbody').waitFor();
    assert.equal(await brand('allocation-days').locator('tbody tr').count(),7);
    await brand('allocation-days').locator('summary').first().click();
    await brand('campaign').click();
    await brand('campaign-days').waitFor();
    await snap('days');
    assert.match(await brand('campaign-days').innerText(),/模板/);
    await brand('back').click();
    const list=brand('campaigns');
    await list.locator('[data-vp=next]').click();
    await list.getByText('系列视频 18',{exact:true}).waitFor();
    assert.equal(reads.at(-1).page,'2');
    assert.equal(reads.at(-1).evidence_id,samples.first.evidence_id);
    const check=brand('store');
    await check.locator('summary').first().click();
    await check.locator('tbody').waitFor();
    await check.scrollIntoViewIfNeeded();
    await snap('store');
    assert.match(await check.innerText(),/全店分摊/);
    assert.match(await check.innerText(),/未拆分/);
    const businessRow=i=>check.locator('tbody tr').filter({has:p.getByText(samples.first.days[i].day,{exact:true})});
    const blocked=businessRow(4);
    assert.doesNotMatch(await blocked.innerText(),/活动合计/);
    assert.equal(await blocked.getByText('已分类小计，另有未拆分活动',{exact:true}).count(),4);
    assert.equal(await blocked.locator('.br-difference').count(),0);
    assert.match(await businessRow(5).innerText(),/活动合计/);
    assert.equal(reads.length,3);
    await p.keyboard.press('Escape');
    await p.locator('[data-vp=brand-drawer]').waitFor({state:'detached'});
    assert.ok(await vp('brand-allocation').isVisible());
    assert.ok(reads.every(q=>q.store_id===store_id&&q.category===category&&q.child_asin===child_asin&&
      q.parent_asin===parent_asin&&q.window==null));
    assert.deepEqual(errors,[]);
  }catch(e){
    console.error((await p.locator('body').innerText()).slice(-520),reads.at(-1),errors);throw e;
  }finally{await b.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
"""
