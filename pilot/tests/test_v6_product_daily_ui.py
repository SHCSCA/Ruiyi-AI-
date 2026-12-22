"""Verify PC product report navigation using only in-process, synthetic receipts."""
from decimal import Decimal
import json
from pathlib import Path
import shutil
import subprocess
import unittest

import test_v6_products_ui as products
import test_v6_term_report_ui as terms

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def fixtures(case):
    """Use the endpoint serializer for list, page, group, detail and missing days."""
    import test_v6_mcp_product_routes as m
    api = m.ProductEvidence()
    case.addCleanup(api.doCleanups)
    api.setUp()
    start = m.FIRST - m.DAY * 5
    api.ctx["first"] = start
    api.members = [(start+i*m.DAY,m.CHILD,m.PARENT) for i in range(7)]
    api.ctx["batches"]={d:m.digest(str(d)) for d,_,_ in api.members}
    api.received_at={d:m.bounds(d)[0] for d,_,_ in api.members}
    api.configs()
    api.selected.update({
        start+m.DAY:m.seal(start+m.DAY,0),
        start+2*m.DAY:m.seal(start+2*m.DAY,10),
        m.FIRST:m.seal(m.FIRST,60),
        m.LAST:m.seal(m.LAST,30,live=True)
    })
    api.facts = [
        m.fact(m.FIRST,metrics=(200,5,Decimal("5.625"),0,Decimal(0),0,Decimal("1.125"),Decimal(99999999),Decimal(0)),
               cname="面盆龙头 · 黑色",gname="黑色瀑布 · 精准词"),
        m.fact(m.LAST,cname="面盆龙头 · 黑色",gname="黑色瀑布 · 精准词"),
        m.fact(m.FIRST,3,cname="面盆龙头 · 黑色",gname="手动词组",gid="83")
    ] + [m.fact(m.FIRST,i+4,cid=str(710+i),gid=str(800+i),cname="淋浴花洒 "+str(i)) for i in range(19)]

    def read(**kwargs):
        return api.read(**dict(dict(parent_asin=m.PARENT,start_date=str(start),category="faucet"),**kwargs))

    one=read()
    qs=dict(evidence_id=one["evidence_id"])
    two=read(page=2,**qs)
    groups=read(level="groups",campaign_id="81",**qs)
    campaign=read(detail_id=one["items"][0]["id"],**qs)
    detail=read(level="groups",campaign_id="81",detail_id=groups["items"][0]["id"],**qs)
    config=read(page=2,detail_id=two["items"][0]["id"],**qs)
    configured=read(level="groups",campaign_id=two["items"][0]["campaign_id"],**qs)
    api.selected.clear()
    api.facts.clear()
    missing=read()
    return dict(one=one,two=two,groups=groups,campaign=campaign,detail=detail,
                config=config,configured=configured,missing=missing)


ENTRY = r"""
const trigger=(k,root=main)=>root.find(x=>x.attrs['data-vp']===k&&!x.hidden);
const press=(k,root)=>{const b=trigger(k,root);assert.ok(b&&!b.disabled,k+' unavailable');b.handlers.click();};
const frame=()=>trigger('promo-report').childNodes.find(x=>x.className==='vp-promo-page'&&!x.hidden);
const payload=sample.one;
const {store_id,stage,release_id,start_date,end_date,child_asin,parent_asin,category}=payload;
const pin={store_id,stage,release_id,start_date,end_date,category,asin:child_asin,
  level:'child',boundParent:parent_asin,tab:'campaigns'};
const page={page:1,page_size:25,total:0,items:[]};
async function enter(){
  window.PilotV6Products.open(pin);
  await send({meta:pin,page:1,total:1,level:"child",items:[{title:'黑色面盆龙头',child_asin,parent_asin,
    values:{spend:'31.14',ad_sales_amount:'88.99'},display:{acos:'35.00'},sources:{}}]});
  assert.equal(last().path,'/api/v2/ads/campaigns');
  await sendAds('campaigns',{...page,meta:{...pin,child_asin,parent_asin}});
  assert.equal(last().path,'/api/v2/ads/campaigns');
  press('product-daily');
  assert.equal(last().path,'/api/v2/ads/product-performance-evidence');
  assert.equal(last().params.window,undefined);
  assert.deepEqual(last().params,{store_id,release_id:String(release_id),start_date,end_date,
    category,child_asin,parent_asin,unassigned:'false',ad_type:'SP',level:'campaigns',page:'1',page_size:'20'});
}
"""


@unittest.skipUnless(NODE, "Requires Node.js")
class ProductDaily(unittest.TestCase):
    _run_ui = products.ProductUiTests._run_ui

    def play(self, flow, payload=None, entry=ENTRY):
        report = '\n'.join((ROOT / 'static/v6' / name).read_text('utf8')
                           for name in ('term-report.js','execution.js'))
        self._run_ui(report + '\nconst sample=' + json.dumps(payload or fixtures(self)) + ';\n' + entry + flow)

    def test_pinned_report_navigation_null_and_zero(self):
        self.play(r"""
await enter();
await send(sample.one);
assert.match(frame().text,/21 个活动/);
assert.ok(frame().text.includes('缺 3 天回执')&&frame().text.includes('盘中 1 天'));
press('promo-groups',frame());
assert.equal(last().params.evidence_id,payload.evidence_id);
assert.equal(last().params.campaign_id,'81');
assert.equal(last().params.level,'groups');
await send(sample.groups);
assert.match(frame().text,/黑色瀑布/);
press('promo-days',frame());
assert.equal(last().params.evidence_id,payload.evidence_id);
assert.equal(last().params.detail_id,sample.groups.items[0].id);
await send(sample.detail);
for(const value of ['$5.63','$1.13','空报表','盘中有记录','缺回执','无匹配','零分母','领星原值 99999999%'])
  assert.ok(frame().text.includes(value),value+' missing '+frame().text.slice(-250));
const count=requests.length;
press('promo-back');assert.ok(frame().text.includes('手动词组'));
press('promo-back');assert.match(frame().text,/21 个活动/);assert.equal(requests.length,count);
press('promo-groups',frame());
const wrong=structuredClone(sample.groups);
wrong.items[0].metrics.sales='1000';
await send(wrong);
assert.ok(frame().find(node=>node.attrs.role==='alert'));
press('promo-back');
press('next',frame());
assert.equal(last().params.page,'2');
assert.equal(last().params.evidence_id,payload.evidence_id);
await send(sample.two);assert.match(frame().text,/仅配置/);
press('promo-days',frame());
assert.equal(last().params.page,'2');assert.equal(last().params.detail_id,sample.two.items[0].id);
await send(sample.config);assert.match(frame().text,/无匹配/);assert.doesNotMatch(frame().text,/\$0\.00/);
press('promo-back');press('promo-back');
assert.ok(!trigger('promo-report'));
press('product-daily');
await send(sample.missing);
assert.match(frame().text,/仅配置/);assert.doesNotMatch(frame().text,/\$0\.00/);
""")

    def test_focus_only_first_empty_catalog_opens_product_report_without_replacing_filters(self):
        self.play(r"""
window.RuiyiFocus={enabled:true,parents:[parent_asin],children:[child_asin]};
const catalog=async(overrides={})=>{
  const launch={...pin,...overrides};
  window.PilotV6Products.open(launch);
  await send({meta:launch,page:1,total:1,level:'child',
    items:[{title:'试点商品',child_asin,parent_asin,values:{},display:{},sources:{}}]});
  assert.equal(last().path,'/api/v2/ads/campaigns');
  return {...page,meta:{...launch,level:'campaigns',child_asin,parent_asin,ad_type:'SP'}};
};
const reportReads=()=>requests.filter(x=>x.path.endsWith('product-performance-evidence')).length;
const empty=await catalog();await sendAds('campaigns',empty);
assert.equal(reportReads(),1);
assert.deepEqual(last().params,{store_id,release_id:String(release_id),start_date,end_date,category,
  child_asin,parent_asin,unassigned:'false',ad_type:'SP',level:'campaigns',page:'1',page_size:'20'});
await send(sample.one);
assert.match(frame().text,/21 个活动/);
assert.match(trigger('promo-auto').text,/OpenAPI.*SP 推广商品日报/);
press('promo-back');assert.equal(trigger('promo-report'),undefined);
assert.equal(document.activeElement,trigger('product-daily'));
const search=main.find(x=>x.className==='vp-search');search.firstElementChild.value='no hits';
search.onsubmit({preventDefault(){}});assert.equal(last().params.search,'no hits');
await sendAds('campaigns',{...empty,meta:{...empty.meta,summary_only:false}});
assert.equal(reportReads(),1);assert.equal(trigger('promo-report'),undefined);
click('重置');await sendAds('campaigns',empty);
assert.equal(reportReads(),1);
press('product-daily');assert.equal(reportReads(),2);assert.ok(!trigger('promo-auto'));
press('promo-back');
await catalog();const slow=last();
press('product-daily');press('promo-back');slow.finish({...empty,meta:{...empty.meta,window:7,unassigned:false,
  timezone:'America/Los_Angeles',currency:'USD',published_at:payload.published_at,
  coverage_status:'ALL',metric_scope:'complete',summary_only:true},coverage:{profiles:[],settings:[],reports:[]}});
await step();assert.equal(reportReads(),3);assert.ok(!trigger('promo-report'));
await catalog();click('重置');await sendAds('campaigns',empty);
assert.equal(reportReads(),3);assert.ok(!trigger('promo-report'));
const tooWide=await catalog({start_date:'2024-01-01'});
await sendAds('campaigns',tooWide);
assert.equal(reportReads(),3);assert.ok(!trigger('promo-report'));
const closed=await catalog({operating_window:{start_date,end_date:start_date}});
await sendAds('campaigns',closed);
assert.equal(reportReads(),3);assert.ok(!trigger('promo-report'));
""")

    def test_reject_wrong_product_day_amounts_attribution_or_changed_proof(self):
        self.play(r"""
await enter();
const failure=()=>assert.ok(frame().find(n=>n.attrs.role==='alert'),frame().text.slice(-230));
const changes=[{unassigned:true},{child_asin:'A000000008'},{parent_asin:null},{attribution:'7d'},
 {category:'ALL'},{ad_type:'SB'},{independent_snapshot:false},{covered_days:7},{page_size:10},
 {items:sample.one.items.slice(1)},{days:[...payload.days.slice(0,-1),payload.days[0]]}];
for(const patch of changes){
 await send({...payload,...patch});failure();
 press('promo-refresh');
}
await send(payload);
press('promo-days',frame());
const detail=structuredClone(sample.campaign);
detail.items[0].days.find(x=>x.metrics).metrics.cost='999.00';
await send(detail);failure();assert.doesNotMatch(frame().text,/999\.00/);
press('promo-back');press('next',frame());
await send({...sample.two,evidence_id:'f'.repeat(64)});failure();
press('promo-refresh');
const stale=last();
press('promo-back');assert.equal(stale.signal.aborted,true);
stale.finish(payload);await step();
assert.ok(!trigger('promo-report'));
""")

    def test_independent_group_execution_rejects_wrong_context_and_ignores_stale_replies(self):
        self.play(r"""
await enter();await send(sample.one);
assert.ok(!trigger('promo-execution',frame()));
press('next',frame());await send(sample.two);
press('promo-groups',frame());await send(sample.configured);
assert.match(frame().text,/仅配置/);
assert.ok(!trigger('promo-execution',frame()));
press('promo-back');press('prev',frame());await send(sample.one);
press('promo-groups',frame());await send(sample.groups);
const origin=trigger('promo-execution',frame());
const exec=k=>frame().find(n=>n.attrs['data-exec']===k);
const q={store_id,release_id:String(release_id),start_date,end_date,ad_type:'SP',campaign_id:'81',group_id:'82'};
const at=end_date+'T13:40:38-08:00';
const event={event_id:'op-1',day:end_date,local_time:end_date+' 11:00:03',kind:'bid',object_type:'keyword',
  ad_type:'SP',source:'分时策略',campaign_id:'81',group_id:'82',object_id:'1122334455667788991',success:true,
  changed:true,before:'1.21',after:'1.23',target_label:'faucet',page:1,row:1,received_at:at};
const receipt={...q,stage,release_id,published_at:payload.published_at,source:'lingxing-mcp',independent_snapshot:true,
  historical_metrics:false,timezone:'America/Los_Angeles',after_release:true,truncated:false,observed_at:at,
  status:'ready',first_day:end_date,last_day:end_date,total:1,items:[event]};
for(const patch of [{stage:'other'},{release_id:release_id+1},{published_at:'2026-08-10T13:40:38-07:00'},
  {store_id:'other'},{start_date:end_date},{group_id:'83'},{campaign_id:'80'},{ad_type:'SB'},
  {source:'other'},{items:[{...event,group_id:'83'}]},{items:[{...event,campaign_id:'88'}]}]){
  press('promo-execution',frame());assert.equal(last().path,'/api/v2/ads/execution-evidence');
  assert.deepEqual(last().params,q);
  await send({...receipt,...patch});
  assert.ok(exec('retry')&&!exec('event'),JSON.stringify(patch));
  press('promo-back');
}
main.scrollTop=810;origin.focus();press('promo-execution',frame());
const stale=last();press('promo-back');assert.ok(stale.signal.aborted);
assert.equal(document.activeElement,origin);assert.equal(main.scrollTop,810);
stale.finish(receipt);await step();assert.ok(!exec('event'));
press('promo-days',frame());await send(sample.detail);
const days=frame();press('promo-day-execution',days);
assert.deepEqual(last().params,{...q,start_date:end_date});
await send({...receipt,start_date:end_date});
assert.match(exec('event').text,/1122334455667788991/);
assert.match(frame().text,/当日有该商品的推广记录.*整组及所属活动.*不能据此认定/);
assert.doesNotMatch(frame().text,/广告组逐日表现|7 天归因/);
const n=requests.length;
press('promo-back');assert.equal(frame(),days);
press('promo-back');assert.equal(requests.length,n);assert.equal(trigger('promo-execution',frame()),origin);
""")

    def test_campaign_origin_keeps_its_verified_profile(self):
        import test_v6_campaign_report_links_ui as links
        self.play(r"""
await enter();press('campaign-daily');await send(sample.one);await send(sample.groups);
press('promo-execution',frame());
assert.equal(last().path,'/api/v2/ads/execution-evidence');
assert.deepEqual(last().params,{store_id,release_id:String(release_id),start_date,end_date,
  ad_type:'SP',profile_id:sample.profile,campaign_id,group_id:sample.groups.items[0].ad_group_id});
press('promo-back');assert.ok(last().signal.aborted);
assert.match(frame().text,/黑色龙头精准/);
""", links.targeted(self),links.ENTRY)

    def test_pending_identity_grants_group_navigation_without_claiming_delivery(self):
        import test_v6_pending_ui as pending
        self.play(r"""
await enter();await send(sample.one);press('promo-groups',frame());await send(sample.groups);
press('promo-execution',frame());
assert.match(frame().text,/待指标记录仅用于确认关联/);
assert.doesNotMatch(frame().text,/\$0\.00/);
press('promo-back');press('promo-days',frame());await send(sample.by_group);
press('promo-day-execution',frame());
assert.equal(last().params.start_date,end_date);assert.equal(last().params.end_date,end_date);
assert.match(frame().text,/待指标记录仅用于确认关联/);
press('promo-back');
""", pending.sp_receipts(self)['held'])

    def test_term_membership_by_day_uses_distinct_nonmonetary_sources(self):
        import test_v6_product_term_sources as source
        api=source.ProductEvidence()
        self.addCleanup(api.doCleanups)
        api.setUp()
        first=api.fixture.get().json()
        daily={day:api.fixture.get(term_id=first["items"][0]["term_id"],evidence_id=first["evidence_id"],
                                   detail_date=day).json() for day in [first["start_date"],first["end_date"]]}
        terms.DailySearchReport.run_js(self,"const [first,daily]="+json.dumps([first,daily])+";\n"+r"""
const scope={store:first.store_id,stage:first.stage,release:first.release_id,product:first.product,
  request:async(path,q)=>q.term_id?daily[q.detail_date]:first};
await window.PilotTermReport.mount(host,scope,{start_date:first.start_date,end_date:first.end_date,ad_type:'SP'});
assert.match(text('results'),/OpenAPI\s+1\s+天/);
assert.match(text('results'),/MCP 补充\s+1\s+天/);
assert.match(text('list'),/\$7\.20/);
await press('term');assert.match(text('selected'),/商品关联日 · MCP/);
await press('day-prev');assert.match(text('selected'),/商品关联日 · OpenAPI/);
await press('back');
first.product.mcp_days=2;
await press('apply');
assert.ok(!at('list')&&at('retry'));
""")

    def test_real_template_daily_report_is_lazy_and_preserves_openapi_filters(self):
        if subprocess.run([NODE, "-e", "require('playwright')"], capture_output=True,
                          timeout=10).returncode:
            self.skipTest("Requires Playwright")
        import os
        from datetime import date
        from unittest.mock import patch
        import v5_workspace

        payload=fixtures(self)
        result=payload['one']
        release=dict(first=date.fromisoformat(result['start_date']), closed_through=date.fromisoformat(result['end_date']),
                     stage=result['stage'],release_id=result['release_id'])
        with patch("v6_context.enabled",return_value=True),patch("v6_store.connect"), \
                patch("v6_context.current",return_value=release),patch.dict(os.environ,RUIYI_V6_PC_FAST='0'):
            html=v5_workspace.workbench().body.decode("utf8")
        case=subprocess.run([NODE,'-e',PC],cwd=ROOT,input=json.dumps([html,payload]),encoding='utf8',
                            capture_output=True,timeout=38)
        if case.returncode==77:
            self.skipTest("Chromium not installed")
        self.assertEqual(case.returncode,0,case.stderr+case.stdout)


PC = r"""
const {chromium}=require('playwright'),fs=require('fs'),assert=require('node:assert/strict');
const [html,samples]=JSON.parse(fs.readFileSync(0,'utf8')),domain='https://offline.invalid';
const {store_id,stage,release_id,start_date,end_date,category,parent_asin,child_asin,published_at}=samples.one;
const pin={store_id,stage,release_id},scope={...pin,start_date,end_date};
const errors=[],reads=[],operations=[];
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
    assignment:'assigned',title:'黑色浴室龙头',seller_skus:['B-13'],values:{},display:{},sources:{}}]});
  if(p==='/api/v2/ads/campaigns'){
    const meta={...scope,parent_asin,child_asin,category:q.category||'ALL',unassigned:false,level:'campaigns',
        published_at,timezone:'America/Los_Angeles',currency:'USD',window:+q.window,ad_type:q.ad_type,
        metric_scope:'complete',coverage_status:'ALL',summary_only:true};
    return json({meta,total:0,items:[],page:1,page_size:25,coverage:{profiles:[],settings:[],reports:[]}});
  }
  if(p==='/api/v2/ads/product-performance-evidence'){
    reads.push(q);
    if(!q.detail_id)return json(q.level==='groups'?samples.groups:q.page==='2'?samples.two:samples.one);
    return json(q.level==='groups'?samples.detail:q.page==='2'?samples.config:samples.campaign);
  }
  if(p==='/api/v2/ads/execution-evidence'){
    operations.push(q);
    const at=end_date+'T16:22:34-08:00';
    const group={ad_type:'SP',campaign_id:'81',group_id:'82'};
    const bid={...group,event_id:'bid',day:end_date,local_time:end_date+' 13:05:01',kind:'bid',object_type:'auto_target',
      source:'分时策略',before:null,before_basis:'group_default',after:'1.39',success:true,changed:null,
      target_label:'紧密匹配',object_id:'1112931000200340391',page:1,row:1,received_at:at};
    return json({...pin,...group,start_date:q.start_date,end_date:q.end_date,published_at,source:'lingxing-mcp',
      independent_snapshot:true,historical_metrics:false,timezone:'America/Los_Angeles',after_release:true,
      truncated:false,observed_at:at,status:'ready',first_day:end_date,last_day:end_date,total:2,
      items:[bid,{...bid,event_id:'campaign',group_id:null,object_type:'campaign',object_id:'81',row:2,
        before:'1.37',before_basis:null,target_label:null,changed:true}]});
  }
  if(p==='/api/v2/sync')return json({...scope,closed_through:end_date,intraday:false,
    rows:100,received_at:published_at,last_closed:end_date,published_at,audit_history:[]});
  return json({status:'ready',data:{}});
}
(async()=>{
  let b;
  try{b=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    args:['--disable-background-networking']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
  const p=await b.newPage({offline:true,viewport:{width:1280,height:880},locale:'zh-CN'});
  p.setDefaultTimeout(3600);p.on('pageerror',e=>errors.push(e.message));
  const vp=k=>p.locator('[data-vp="'+k+'"]:visible').first();
  const action=async k=>vp(k).click();
  const snap=async k=>{
    if(process.env.PROMO_SNAPSHOT)await p.screenshot({path:process.env.PROMO_SNAPSHOT+'-'+k+'.png'});
    assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
  };
  try{
    await p.route('**/*',intercept);
    await p.goto(domain+'/workbench?view=products&category='+category+'&parent_asin='+parent_asin+
      '&child_asin='+child_asin+'&start_date='+start_date+'&end_date='+end_date);
    await vp('product-daily').waitFor();
    await action('filter-ads');
    const unknown=vp('spend-state').locator('option[value=UNKNOWN]');
    assert.equal(await unknown.textContent(),'缺完整区间花费');
    await vp('spend-state').selectOption('UNKNOWN');
    await vp('observed-metrics').check();
    assert.equal(await unknown.textContent(),'无可用花费');
    assert.equal(await vp('spend-state').inputValue(),'UNKNOWN');
    await vp('observed-metrics').uncheck();
    assert.equal(await unknown.textContent(),'缺完整区间花费');
    await p.keyboard.press('Escape');
    await p.getByText('14 天',{exact:true}).first().click();
    await p.locator('.vp-standard .vp-pager').first().waitFor();
    await snap('start');
    assert.equal(reads.length,0);
    await action('product-daily');
    await vp('promo-groups').waitFor();
    await snap('list');
    assert.equal(await p.locator('.vp-standard:visible').count(),0);
    assert.match(await vp('promo-report').innerText(),/21 个活动/);
    const proof=p.locator('.vp-promo-page:visible .vp-promo-evidence');
    assert.equal(await proof.locator('tbody tr').count(),0);
    await proof.locator('summary').click();await proof.locator('tbody').waitFor();
    assert.equal(await proof.locator('tbody tr').count(),7);
    await proof.locator('summary').click();
    await action('promo-groups');
    await vp('promo-days').waitFor();
    assert.equal(operations.length,0);
    await action('promo-execution');
    const event=p.locator('[data-exec=event]:visible');
    await event.first().waitFor();
    assert.deepEqual(operations,[{store_id,release_id:String(release_id),start_date,end_date,
      ad_type:'SP',campaign_id:'81',group_id:'82'}]);
    assert.equal(await event.count(),2);
    assert.match(await vp('promo-report').innerText(),/2 \/ 7 天的推广记录/);
    assert.match(await vp('promo-execution-view').innerText(),/紧密匹配.*\n.*广告组默认竞价/s);
    assert.match(await event.nth(1).innerText(),/所属活动出价/);
    await p.locator('[data-exec=level]:visible').selectOption('group');
    assert.equal(await event.count(),1);
    await snap('operations');
    await action('promo-back');
    await action('promo-days');
    await p.locator('.vp-promo-page:visible tbody').first().waitFor();
    await snap('rows');
    assert.match(await vp('promo-report').innerText(),/广告组逐日表现/);
    assert.match(await vp('promo-report').innerText(),/组 ID 82 · 活动 ID 81/);
    assert.doesNotMatch(await vp('promo-report').innerText(),/99999999|14 天归因/);
    assert.equal(await p.locator('[data-vp=promo-day-execution]:visible').count(),2);
    await action('promo-day-execution');await event.first().waitFor();
    assert.deepEqual(operations[1],{...operations[0],start_date:end_date});
    await action('promo-back');
    await p.locator('[aria-label="日报日期筛选"]').selectOption('missing');
    assert.equal(await p.locator('.vp-promo-page:visible tbody tr').count(),3);
    assert.equal(await vp('promo-day-execution').count(),0);
    await action('promo-back');await action('promo-back');await action('promo-back');
    assert.equal(await p.locator('.vp-standard .vp-tabs button[aria-pressed=true]').innerText(),'14 天');
    assert.equal(reads.length,3);
    assert.ok(reads.every(q=>q.store_id===store_id&&q.category===category&&q.child_asin===child_asin&&
      q.parent_asin===parent_asin&&q.window==null));
    assert.deepEqual(errors,[]);
  }catch(e){console.error((await p.locator('main').innerText()).slice(-620),reads.at(-1),errors);throw e;}
  finally{await b.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
"""
