"""Offline PC checks for the full product's two SP spend receipts."""
from datetime import date, timedelta
from decimal import Decimal as D
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import test_v6_products_ui as ui

ROOT=Path(__file__).resolve().parents[1]
NODE=shutil.which('node')


def receipts(test):
    import test_v6_mcp_product_routes as m
    case=m.ProductEvidence()
    test.addCleanup(case.doCleanups)
    case.setUp()
    case.members=[(day,m.CHILD,m.PARENT) for day in (m.FIRST,m.LAST)]
    case.received_at[m.FIRST]=m.bounds(m.FIRST)[1]+timedelta(minutes=9)
    def fact(day,cost,child=m.CHILD,pos=2,cid='81'):
        price=D(cost) if cost is not None else None
        return m.fact(day,pos,child,cid=cid,metrics=(1,1,price,0,D(0),0,None,None,None),
                      cname='厨房龙头 · 手动词组',gname='亮银 · 精准词')
    def read(**kw):
        return case.read(parent_asin=m.PARENT,category='faucet',**kw)
    case.facts=[fact(m.FIRST,'2068.31'),fact(m.LAST,'3.60')]
    case.product_costs[m.FIRST,m.CHILD]=D('2245.44')
    one=read()
    pin=dict(evidence_id=one['evidence_id'])
    campaign=read(detail_id=one['items'][0]['id'],**pin)
    groups=read(level='groups',campaign_id='81',**pin)
    detail=read(level='groups',campaign_id='81',detail_id=groups['items'][0]['id'],**pin)
    out=dict(one=one,campaign=campaign,groups=groups,detail=detail)
    for k,v in [('same','2068.31'),('small','2068.311'),('negative','2068.309'),('absent',None)]:
        case.product_costs[m.FIRST,m.CHILD]=D(v) if v is not None else None
        out[k]=read()
    case.product_costs[m.FIRST,m.CHILD]=D('2245.44')
    case.product_costs[m.LAST,m.CHILD]=D('0')
    out['multiple']=read()
    case.facts[-1]=fact(m.LAST,'0')
    out['realZero']=read()
    case.selected.pop(m.LAST)
    out['missing']=read()
    case.selected[m.LAST]=m.pending(m.LAST,m.identity(),live=True)
    out['pending']=read()
    case.selected[m.LAST]=m.seal(m.LAST,0)
    out['empty']=read()
    case.selected[m.LAST]=m.seal(m.LAST,1)
    case.facts=case.facts[:1]
    out['noRow']=read()
    case.members=[(m.FIRST,m.CHILD,m.PARENT),(m.FIRST,m.SIBLING,m.PARENT)]
    case.product_costs={(m.FIRST,m.CHILD):D('3'),(m.FIRST,m.SIBLING):D('1')}
    case.facts=[fact(m.FIRST,'1'),fact(m.FIRST,'3',m.SIBLING,3)]
    out['offset']=read(child_asin=None)
    case.facts.pop()
    out['incomplete']=read(child_asin=None)
    case.members.append((m.LAST,m.CHILD,m.PARENT))
    case.product_costs[m.LAST,m.CHILD]=D('6')
    case.facts.append(fact(m.LAST,'4'))
    out['mixedCompleteness']=read(child_asin=None)
    case.product_costs[m.FIRST,m.CHILD]=D('1')
    out['partialEqual']=read(child_asin=None)
    case.product_costs[m.FIRST,m.CHILD]=D('3')
    case.members.append((m.LAST,m.SIBLING,m.PARENT))
    out['twoIncomplete']=read(child_asin=None)
    case.members=[(m.FIRST,m.CHILD,m.PARENT)]
    case.facts=[fact(m.FIRST,'1',m.CHILD,i+2,cid=str(500+i)) for i in range(21)]
    case.selected[m.FIRST]=m.seal(m.FIRST,21)
    out['pageOne']=read()
    out['pageTwo']=read(page=2,evidence_id=out['pageOne']['evidence_id'])
    return out


SCENE=r"""
const marked=(k,root=main)=>root.find(x=>x.attrs['data-vp']===k&&!x.hidden);
const press=(k,root)=>{const b=marked(k,root);assert.ok(b&&!b.disabled,k+' unavailable');b.handlers.click();};
const frame=()=>marked('promo-report').childNodes.find(x=>x.className==='vp-promo-page'&&!x.hidden);
const at=k=>marked(k,frame());
const trouble=()=>frame().find(x=>x.attrs.role==='alert');
const peek=()=>{
 const disclosure=frame().find(x=>x.tag==='details'&&x.className==='vp-promo-evidence');
 assert.ok(disclosure,frame().text.slice(0,210));disclosure.open=true;disclosure.ontoggle();
 return disclosure.text;
};
async function show(result,productSpend){
 const {store_id,stage,release_id,start_date,end_date,child_asin,parent_asin,category}=result;
 const pin={store_id,stage,release_id,start_date,end_date,category,asin:child_asin||parent_asin,
   level:child_asin?'child':'parent',boundParent:parent_asin,tab:'campaigns'};
 window.PilotV6Products.open(pin);
 await send({meta:pin,page:1,total:1,level:pin.level,items:[{title:'龙头',child_asin,parent_asin,
   values:{ads_sp_cost:productSpend},display:{},sources:{}}]});
 await sendAds('campaigns',{meta:{...pin,child_asin,parent_asin},page:1,page_size:25,total:0,items:[]});
 press('product-daily');await send(result);
}
"""


@unittest.skipUnless(NODE,'Node.js required')
class Reconciliation(unittest.TestCase):
    _run_ui=ui.ProductUiTests._run_ui

    def scene(self,script):
        raw=(ROOT/'static/v6/term-report.js').read_text('utf8')
        self._run_ui(raw+'\nconst sample='+json.dumps(receipts(self))+';\n'+SCENE+script)

    def test_disclosure_is_lazy_scoped_and_preserves_both_receipt_stamps(self):
        self.scene(r"""
await show(sample.one,'2249.0400');
assert.match(at('spend-alert').text,/SP 花费有差异 · 1 天/);
assert.ok(!at('spend-proof'));
const before=requests.length,proof=peek();
for(const text of ['$2,245.44','$2,068.31','$177.13','2026-12-07 00:09:00','2026-12-07 00:00:45',
 '1 个子体需核实','差异原因待核实'])assert.ok(proof.includes(text),text);
assert.equal(requests.length,before);
press('promo-days',frame());await send(sample.campaign);
assert.ok(!trouble()&&!at('spend-alert')&&!at('spend-proof'));
press('promo-back');press('promo-groups',frame());await send(sample.groups);
assert.ok(!trouble()&&!at('spend-alert'));assert.doesNotMatch(peek(),/商品表现 SP 花费|\$177\.13/);
press('promo-days',frame());await send(sample.detail);
assert.ok(!trouble()&&!at('spend-alert')&&!at('spend-proof'));
press('promo-back');press('promo-back');
assert.ok(at('spend-proof'));
""")

    def test_per_day_incomplete_zero_signed_subcent_and_offsetting_children(self):
        self.scene(r"""
await show(sample.same);assert.ok(!at('spend-alert'));assert.match(peek(),/一致/);
await show(sample.small);assert.ok(at('spend-alert'));
assert.match(peek(),/\$0\.001/);
await show(sample.negative);assert.match(peek(),/−\$0\.001/);
await show(sample.multiple);assert.match(at('spend-alert').text,/2 天/);
await show(sample.realZero);assert.match(peek(),/\$0\.00/);assert.ok(at('spend-matched'));
for(const [key,state] of [['pending','pending'],['missing','missing'],['empty','no_match'],['noRow','no_match']]){
 await show(sample[key]);assert.match(at('spend-alert').text,/1 天/);peek();
 assert.ok(at('spend-'+state));
}
await show(sample.absent);assert.ok(!at('spend-alert'));assert.match(peek(),/未完全可比/);
await show(sample.offset);assert.match(at('spend-alert').text,/2 个子体需核实/);
const zero=peek();assert.match(zero,/子体差额相抵/);assert.match(zero,/\$0\.00/);
await show(sample.incomplete);assert.ok(!at('spend-alert'));assert.match(peek(),/可比 1 \/ 2 个子体/);
assert.ok(!at('spend-matched'));assert.match(at('spend-incomplete').text,/1 个子体需核实/);
assert.match(at('spend-partial-alert').text,/部分可比日期.*1 个子体日有差异/);
await show(sample.mixedCompleteness);
assert.match(at('spend-alert').text,/SP 花费有差异 · 1 天$/);
assert.match(at('spend-partial-alert').text,/部分可比日期.*1 个子体日有差异/);
assert.ok(!at('spend-proof'));
peek();
const incomplete=at('spend-proof').find(x=>x.tag==='tr'&&x.text.includes('未完全可比'));
// Product total remains $4. Only one of its two children has a report.
// The separate $3/$1 pair may not become the whole-day amount or delta.
const [product,report,delta]=incomplete.childNodes.slice(2,5).map(cell=>cell.childNodes[0]);
assert.equal(product.childNodes[0].text,'$4.00');
assert.equal(report.childNodes[0],'—');
assert.equal(delta.childNodes[0],'—');
assert.equal(product.find(x=>x.attrs['data-vp']==='subset-product_cost').text,'可比 1/2 子体小计 $3.00');
assert.equal(report.find(x=>x.attrs['data-vp']==='subset-report_cost').text,'可比 1/2 子体小计 $1.00');
assert.equal(delta.find(x=>x.attrs['data-vp']==='subset-difference').text,'可比 1/2 子体小计 $2.00');
assert.match(at('spend-subset').text,/1 个可比子体日.*日报小计 \$1\.00/);
assert.match(at('spend-comparable').text,/同日可比 1 天.*商品 \$6\.00.*日报 \$4\.00/);
const legacy=structuredClone(sample.mixedCompleteness);
legacy.days.forEach(d=>delete d.sibling_check);
await show(legacy);peek();
const prior=at('spend-proof').find(x=>x.tag==='tr'&&x.text.includes('未完全可比'));
assert.equal(prior.childNodes[4].text,'—');
assert.equal(prior.childNodes[3].text.includes('$'),false);
assert.ok(!at('spend-subset')&&!at('subset-difference'));
await show(sample.partialEqual);assert.ok(at('spend-alert')&&!at('spend-partial-alert'));
await show(sample.twoIncomplete);assert.ok(!at('spend-alert'));
assert.match(at('spend-partial-alert').text,/已确认 2 个子体日有差异/);
await show(sample.offset);assert.ok(at('spend-alert')&&!at('spend-partial-alert'));
const old=structuredClone(sample.one);
old.days.forEach(r=>delete r.spend_check);
await show(old);assert.ok(!trouble()&&!at('spend-alert'));assert.match(peek(),/来源行数/);
assert.ok(!at('spend-proof'));
""")

    def test_refuse_invalid_scope_amounts_counters_and_late_proof_drift(self):
        self.scene(r"""
for(const change of [
  c=>c.scope='campaign', c=>c.children=2, c=>c.compared_children=0, c=>c.different_children=0,
  c=>c.different_children='1', c=>c.difference=null, c=>c.difference='177.13001', c=>c.product_cost=2245.44,
  c=>c.report_cost='2,068.31', c=>c.report_cost=null, c=>c.product_received_at=null, c=>c.status='matched',
  c=>c.product_received_at='2026-12-07T02:09:00-08:00', c=>c.product_received_at='2026-12-04T01:00:00-08:00',
  c=>{c.report_cost='2068.30';c.difference='177.14';}, c=>{c.report_cost=c.product_cost;c.difference='0';}
]){
 const bad=structuredClone(sample.one);change(bad.days[0].spend_check);
 await show(bad);assert.ok(trouble(),String(change));assert.ok(!at('spend-alert'));
}
await show(sample.one,'0.00');assert.ok(trouble());
const bad=structuredClone(sample.pending);
bad.days[1].spend_check.report_cost='0';
await show(bad);assert.ok(trouble());
for(const mutate of [
 r=>delete r.spend_check,
 r=>r.spend_check.product_received_at='2026-12-06T01:12:33-08:00',
 r=>{r.spend_check.product_cost='4';r.spend_check.difference='-17';}
]){
 await show(sample.pageOne);press('next',frame());
 const next=structuredClone(sample.pageTwo);mutate(next.days[0]);await send(next);
 assert.ok(trouble());assert.ok(!at('spend-alert'));
}
await show(sample.pageOne);press('next',frame());await send(sample.pageTwo);
assert.ok(!trouble()&&at('spend-alert'));
""")

    def test_pc_alert_expands_existing_receipts_without_another_api_call(self):
        if subprocess.run([NODE,'-e',"require('playwright')"],capture_output=True,timeout=10).returncode:
            self.skipTest('Playwright required')
        import v5_workspace
        data=receipts(self)
        pin=data['one']
        release=dict(stage=pin['stage'],release_id=pin['release_id'],first=date.fromisoformat(pin['start_date']),
                     closed_through=date.fromisoformat(pin['end_date']))
        with patch('v6_context.enabled',return_value=True),patch('v6_store.connect'), \
                patch('v6_context.current',return_value=release),patch.dict(os.environ,RUIYI_V6_PC_FAST='0'):
            page=v5_workspace.workbench().body.decode('utf8')
        run=subprocess.run([NODE,'-e',BROWSER],input=json.dumps([page,data]),cwd=ROOT,encoding='utf8',
                           capture_output=True,timeout=38)
        if run.returncode==77:
            self.skipTest('Local Chromium not installed')
        self.assertEqual(run.returncode,0,run.stderr+run.stdout)


BROWSER=r"""
const {chromium}=require('playwright'),fs=require('node:fs'),assert=require('node:assert/strict');
const [html,samples]=JSON.parse(fs.readFileSync(0,'utf8')),domain='https://offline.invalid';
const {store_id,stage,release_id,start_date,end_date,category,parent_asin,child_asin,published_at}=samples.one;
const pin={store_id,stage,release_id},scope={...pin,start_date,end_date},errors=[],reads=[];
let current='one';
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
    assignment:'assigned',title:'瀑布龙头（合成测试）',seller_skus:['test'],values:{},display:{},sources:{}}]});
  if(p==='/api/v2/ads/campaigns'){
    const meta={...scope,parent_asin,child_asin,category:q.category||'ALL',unassigned:false,level:'campaigns',
        published_at,timezone:'America/Los_Angeles',currency:'USD',window:+q.window,ad_type:q.ad_type,
        metric_scope:'complete',coverage_status:'ALL',summary_only:true};
    return send({meta,total:0,items:[],page:1,page_size:25,coverage:{profiles:[],settings:[],reports:[]}});
  }
  if(p==='/api/v2/ads/product-performance-evidence'){
    reads.push(q);
    return send(q.level==='groups'?samples.groups:samples[current]);
  }
  if(p==='/api/v2/sync')return send({...scope,closed_through:end_date,intraday:false,
    rows:100,received_at:published_at,last_closed:end_date,audit_history:[]});
  return send({status:'ready',data:{}});
}
(async()=>{
 let b;
 try{b=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
   args:['--disable-background-networking']});}
 catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
 const p=await b.newPage({offline:true,viewport:{width:1280,height:880},locale:'zh-CN'});
 p.on('pageerror',e=>errors.push(e.message));
 p.setDefaultTimeout(3500);
 const vp=k=>p.locator('[data-vp="'+k+'"]:visible').first();
 const proof=p.locator('.vp-promo-page:visible .vp-promo-evidence');
 const shot=async k=>{
    if(process.env.SPEND_SCREEN)await p.screenshot({path:process.env.SPEND_SCREEN+'-'+k+'.png'});
    assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    assert.ok(await p.locator('.vp-promo-evidence .vp-scroll:visible').evaluateAll(items=>items.every(e=>e.scrollWidth-e.clientWidth<=1)));
 };
 try{
  await p.route('**/*',route);
  await p.goto(domain+'/workbench?view=products&category='+category+'&parent_asin='+parent_asin+
               '&child_asin='+child_asin+'&start_date='+start_date+'&end_date='+end_date);
  await vp('product-daily').click();
  await vp('spend-alert').waitFor();
  assert.equal(await proof.count(),1);
  assert.equal(await proof.locator('tbody tr').count(),0);
  await shot('badge');
  await vp('spend-alert').click();
  await vp('spend-proof').waitFor();
  assert.equal(await proof.locator('tbody tr').count(),2);
  assert.equal(await proof.locator('[data-vp=spend-different]').count(),1);
  assert.match(await proof.innerText(),/\$177\.13/);
  assert.equal(reads.length,1);
  await shot('compare');
  await vp('promo-groups').click();
  await vp('promo-days').waitFor();
  assert.equal(await vp('spend-alert').count(),0);
  await proof.locator('summary').click();
  await proof.locator('tbody').waitFor();
  assert.doesNotMatch(await proof.innerText(),/商品表现 SP|177\.13/);
  await vp('promo-back').click();
  await vp('spend-proof').waitFor();
  current='same';
  await vp('promo-refresh').click();await vp('promo-groups').waitFor();
  assert.equal(await vp('spend-alert').count(),0);
  await proof.locator('summary').click();await vp('spend-proof').waitFor();
  assert.equal(await proof.locator('[data-vp=spend-matched]').count(),2);
  assert.equal(reads.length,3);
  assert.deepEqual(errors,[]);
 }catch(e){console.error((await p.locator('main').innerText()).slice(-600),errors);throw e;}
 finally{await b.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
"""
