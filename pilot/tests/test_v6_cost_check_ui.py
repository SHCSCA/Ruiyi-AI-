"""No external services. Run the production store-day control with synthetic PG evidence."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

import test_v6_single_day_ui as overview


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Requires Node.js")
class CostCheckUI(unittest.TestCase):
    def test_workbench_deferred_read_retry_same_snapshot_and_scope_boundaries(self):
        if subprocess.run([NODE, "-e", "require('playwright')"], capture_output=True, timeout=10).returncode:
            self.skipTest("Requires Playwright")
        data = overview.SingleDayUI.payload(self)
        result = subprocess.run([NODE, "-e", BROWSER], input=json.dumps(data, ensure_ascii=False), cwd=ROOT,
                                capture_output=True, encoding="utf8", timeout=40)
        if result.returncode == 77:
            self.skipTest("Requires local Chromium")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


    def component(self, script):
        import test_v6_ad_cost_check as api

        case = api.CostCheck("test_day_scope_amounts_and_times")
        self.addCleanup(case.doCleanups)
        case.setUp()
        day = api.DAY
        samples = dict(real=case.read())
        case.product[9:] = [api.D("0.00"), api.D("100.0001"), api.D("48.79"), None]
        case.ads[-1] = api.D(0)
        samples["tiny"] = case.read()
        case.campaigns[-1] = api.brand.row(day, "3", kind="MIXED", cost="0.01", ordinal=4)
        samples["unsplit"] = case.read()
        case.campaigns = case.campaigns[:1]
        case.brands[day] = api.sp.seal(day, 1)
        case.product[9] = None
        samples["single"] = case.read()
        case.product[9] = api.D("920.36")
        case.sp.clear()
        case.brands.clear()
        samples["missing"] = case.read()
        case.sp[day] = api.sp.pending(day, api.sp.identity(), live=True)
        case.brands[day] = api.sp.pending(day, api.brand.entity(), live=True)
        samples["pending"] = case.read()
        case.sp[day] = api.sp.partial(day, api.sp.conversion(), api.sp.priced(child=None, cost="920.36"))
        case.brands[day] = api.brand.partial(day, api.brand.exposure(), api.brand.priced("82"))
        samples["partial"] = case.read()
        source = (ROOT / "static/v6/cost-check.js").read_text("utf8")
        code = "const sample=" + json.dumps(samples) + ";\n" + HARNESS + source + "\n(async()=>{\n" + script
        result = subprocess.run([NODE, "-"], input=code + "\n})().catch(e=>{console.error(e); process.exitCode=1;});",
                                capture_output=True, encoding="utf8", timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_actual_serialization_cents_partial_and_separate_no_report_states(self):
        self.component(r"""
await show(sample.real);
assert.match(row('SP').text,/\$920.36.*\$1,141.47.*−\$221.11/);
assert.match(row('SBV').text,/\+\$12\.88/);
assert.match(row('SD').text,/无独立日报/);
assert.match(at('content').text,/产品表现接收.*04:00:00/);
assert.match(row('SP').text,/00:00:45/);
await show(sample.tiny);
assert.match(row('SP').text,/\$0.00.*\$0.00.*\$0.00.*一致/);
assert.match(row('SB').text,/\+\$0.0001/);
assert.doesNotMatch(row('SD').text,/\$/);
await show(sample.unsplit);
for(const ch of ['SB','SBV'])assert.match(row(ch).text,/—.*—.*类型未拆分/);
await show(sample.single);
assert.match(row('SP').text,/—.*\$0.00.*—.*金额不全/);
assert.match(row('SBV').text,/无日报明细/);
assert.doesNotMatch(row('SBV').text,/盘中/);
for(const [key,label] of [['missing','缺日报'],['pending','指标待返回'],['partial','部分回包']]){
  await show(sample[key]);
  for(const ch of ['SP','SB','SBV']){
    assert.ok(row(ch).text.includes(label));assert.doesNotMatch(row(ch).text,/一致|有差异/);
    assert.ok(row(ch).children.at(-1).text.startsWith('—'));
  }
}
assert.match(row('SP').text,/\$920.36.*\$920.36.*—.*部分回包/);
assert.equal(row('SB').children[2].text.startsWith('—'),true);
""")

    def test_wrong_pin_invalid_temporal_evidence_bad_amounts_and_cross_channel_values(self):
        self.component(r"""
for(const change of [
 d=>d.release_id++,d=>d.store_id='foreign',d=>d.stage='verified',d=>d.day='2026-12-14',
 d=>d.timezone='UTC',d=>d.scope='product',d=>d.currency='CNY',
 d=>d.product_received_at='2026-12-15T04:00:01-08:00',
 d=>d.channels.pop(),d=>d.channels[1]=d.channels[2],d=>d.channels.reverse(),
 d=>d.channels[0].difference='221.11',d=>d.channels[0].report_cost='1141.471',
 d=>d.channels[0].product_cost=920.36,d=>d.channels[0].difference=null,
 d=>{d.channels[0].product_cost='920.35';d.channels[0].difference='-221.12';},
 d=>d.channels[0].status='matched',d=>d.channels[0].status='partial',d=>d.channels[3].report_cost='0',
 d=>d.channels[0].report_received_at='2026-12-15T00:00:45-07:00',
 d=>d.channels[0].report_received_at='2026-12-14T23:59:59-08:00',
 d=>d.channels[1].report_received_at='2026-12-15T00:01:45-08:00',
 d=>d.channels[0].status='<private>',d=>d.channels[0].report_cost='Infinity'
]){
  const bad=structuredClone(sample.real);change(bad);
  await show(bad,sample.real);
  assert.ok(at('retry')&&!at('table'),String(change));assert.doesNotMatch(host.text,/private|1141/);
}
for(const [key,change] of [
 ['partial',d=>d.channels[1].report_cost='1'],['partial',d=>d.channels[2].status='pending'],
 ['missing',d=>d.channels[0].report_cost='0'],['pending',d=>d.channels[0].difference='0'],
 ['unsplit',d=>d.channels[0].status='unsplit'],['tiny',d=>d.channels[0].status='different']
]){
 const copy=structuredClone(sample[key]);change(copy);await show(copy,sample[key]);
 assert.ok(at('retry')&&!at('table'),String(change));
}
""")

    def test_abort_stale_response_and_remount_same_host(self):
        self.component(r"""
let done,signal,alive=true;
function hold(s){signal=s;return new Promise(resolve=>{done=resolve;});}
const first=attach(sample.real,hold,()=>alive);
open();assert.equal(signal.aborted,false);
alive=false;done(sample.real);await wait();assert.ok(!at('table')&&!at('retry'));
first();alive=true;
attach(sample.real,hold);
open();const oldSignal=signal,oldReply=done;
await show(sample.tiny);
assert.equal(oldSignal.aborted,true);
oldReply(sample.real);await wait();
assert.match(row('SP').text,/一致/);assert.doesNotMatch(host.text,/221.11/);
const stop=attach(sample.real,hold);open();stop();
assert.equal(signal.aborted,true);done(sample.real);await wait();
assert.ok(!at('table'));
""")


    def test_today_uses_three_channels_and_never_nets_away_a_difference(self):
        self.component(r"""
const paid=structuredClone(sample.real);
function fill(input,i,product,report,delta){
  Object.assign(input.channels[i],{product_cost:product,report_cost:report,difference:delta,
    status:delta==='0'?'matched':'different'});
}
fill(paid,0,'1800.00','2000.00','-200.00');
fill(paid,1,'50.00','100.00','-50.00');
fill(paid,2,'63.28','79.32','-16.04');
paid.channels[3].product_cost='874.22';
const render=async(data,pin=data)=>{
  attach(pin,async()=>data,()=>true,true);
  await wait();
};
await render(paid);
assert.equal(at('root').attrs['data-check-state'],'different');
assert.match(at('toggle').text,/\$1,913\.28.*\$2,179\.32.*−\$266\.04/);
assert.ok(!row('SD'));assert.doesNotMatch(host.text,/874\.22/);
for(const ch of ['SP','SB','SBV'])assert.ok(row(ch));
const equal=structuredClone(paid);
for(let i=0;i<3;i++)fill(equal,i,'0','0.00','0');
await render(equal);
assert.equal(at('root').attrs['data-check-state'],'matched');
assert.match(at('toggle').text,/一致/);
assert.doesNotMatch(at('toggle').text,/有差异|差额/);
const offset=structuredClone(equal);
fill(offset,0,'0.001','0','0.001');fill(offset,1,'0','0.001','-0.001');
await render(offset);
assert.equal(at('root').attrs['data-check-state'],'different');
assert.match(at('toggle').text,/渠道差额相抵/);
assert.doesNotMatch(at('toggle').text,/一致/);
assert.match(row('SP').text,/\+\$0\.001/);
assert.match(row('SB').text,/−\$0\.001/);
for(const [kind,status] of [['missing','缺日报'],['pending','指标待返回'],['unsplit','类型未拆分'],
                           ['partial','部分回包']]){
  await render(sample[kind]);
  assert.equal(at('root').attrs['data-check-state'],'incomplete');
  assert.ok(at('toggle').text.includes(status));
  assert.match(at('toggle').text,/合计暂不可比/);
  assert.doesNotMatch(at('toggle').text,/一致/);
  assert.ok(!row('SD'));
}
const limited=structuredClone(paid);
Object.assign(limited.channels[1],{status:'empty',report_cost:null,difference:null});
await render(limited);
assert.match(at('toggle').text,/SP 差额 −\$200\.00.*SBV 差额 −\$16\.04.*SB 无日报明细/);
assert.doesNotMatch(at('toggle').text,/2,179|1,913/);
for(const change of [
  d=>d.release_id++,d=>d.product_received_at='2026-12-15T04:00:05-08:00',
  d=>d.channels[0].report_received_at='2026-12-16T00:01:00-08:00',
  d=>d.channels[1].product_cost='50.11',d=>d.channels[2].difference='0'
]){
  const bad=structuredClone(paid);change(bad);
  await render(bad,paid);
  assert.equal(at('root').attrs['data-check-state'],'unavailable');
  assert.match(at('toggle').text,/未能核实/);
  assert.ok(at('retry')&&!at('table'));
}
""")


HARNESS = r"""
const assert=require('node:assert/strict'),window={};
class Element {
 constructor(tag){this.tag=tag;this.attrs={};this.children=[];}
 get isConnected(){return this===host||!!this.parent?.isConnected;}
 append(...xs){for(const x of xs){if(x instanceof Element)x.parent=this;this.children.push(x);}}
 replaceChildren(...xs){for(const x of this.children)if(x instanceof Element)x.parent=null;this.children=[];this.append(...xs);}
 closest(){return null;}
 get text(){return this.children.map(x=>x instanceof Element?x.text:x).join(' ');}
 set textContent(x){this.replaceChildren(x);}
 setAttribute(k,v){this.attrs[k]=v;}
 set innerHTML(x){throw Error('unexpected HTML');}
 find(k,v){if(this.attrs[k]===v)return this;for(const child of this.children)if(child instanceof Element){
   const found=child.find(k,v);if(found)return found;
 }}
}
const document={createElement:t=>new Element(t)},host=document.createElement('div');
const at=k=>host.find('data-cost-check',k),row=k=>host.find('data-channel',k);
const wait=()=>new Promise(resolve=>setImmediate(resolve));
const requestAnimationFrame=fn=>queueMicrotask(fn);
function attach(data,request,current=()=>true,today=false){
 const {store_id,release_id,stage,day,product_received_at,channels}=data;
 const [ads_sp_cost,shared_ads_sb_cost,shared_ads_sbv_cost,ads_sd_cost]=channels.map(c=>c.product_cost);
 return window.PilotAdCostCheck.mount(host,{store_id,release_id,stage,day,product_received_at,today,
   ad_costs:{ads_sp_cost,shared_ads_sb_cost,shared_ads_sbv_cost,ads_sd_cost},request,current});
}
const open=()=>{const d=at('root');d.open=true;d.ontoggle();};
async function show(data,pin=data){attach(pin,async()=>data);open();await wait();}
"""


BROWSER = r"""
const {chromium}=require('playwright'), fs=require('fs'), assert=require('node:assert/strict');
const {html,assets,responses}=JSON.parse(fs.readFileSync(0,'utf8'));
const origin='https://offline.invalid', reads=[], errors=[], day='2026-11-30';
const summary=responses[day];
const {store_id,release_id,stage,timezone,currency}=summary;
const at='2026-11-30T22:14:05-08:00';
const payload={store_id,release_id,stage,day,timezone,currency,scope:'store',
 product_received_at:summary.receipts[0].captured_at,
 channels:[
  ['SP','300.0000','521.11','-221.11',at,'different'],
  ['SB','0','0.00','0',at,'matched'],['SBV','0',null,null,at,'empty'],['SD','0',null,null,null,'unavailable']
 ].map(([channel,product_cost,report_cost,difference,report_received_at,status])=>
    ({channel,product_cost,report_cost,difference,report_received_at,status}))};
const today='2026-12-01',live=responses[today];
const current={...payload,day:today,product_received_at:live.receipts[0].captured_at,
 channels:payload.channels.map(r=>({...r,report_received_at:r.channel==='SD'?null:'2026-12-01T02:16:04-08:00'}))};
Object.assign(current.channels[0],{product_cost:'200',report_cost:'205.001',difference:'-5.001'});
Object.assign(current.channels[2],{status:'matched',report_cost:'0.00',difference:'0'});
let fail=true,delayed,release;
async function serve(route){
  const req=route.request(),u=new URL(req.url()),p=u.pathname,q=Object.fromEntries(u.searchParams);
  const json=data=>route.fulfill({json:data});
  if(u.origin!==origin||req.method()!=='GET'){errors.push(p);return route.abort();}
  if(p==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
  if(assets[p])return route.fulfill({body:assets[p],contentType:p.endsWith('.js')?'text/javascript':'text/css'});
  if(/^\/v5-assets\/workbench-\w+\.css$/.test(p))
    return route.fulfill({body:fs.readFileSync('static/v5-vendor/workbench.css'),contentType:'text/css'});
  if(p==='/v5-assets/chart-4.4.1.js')
    return route.fulfill({body:fs.readFileSync('static/v5-vendor/chart-4.4.1.js'),contentType:'text/javascript'});
  if(p.endsWith('/summary-cards'))return json({...responses[q.start_date===q.end_date?q.start_date:'7d'],category:q.category});
  if(p==='/api/v2/ads/store-cost-check'){
    reads.push(q);
    if(delayed)await delayed;
    if(fail)return route.fulfill({status:503,json:{detail:'private diagnostic'}});
    return json(q.day===today?current:payload);
  }
  return json({data:{},status:'unavailable'});
}
(async()=>{
 let browser;
 try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
   args:['--disable-background-networking']});}
 catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
 try{
   const ctx=await browser.newContext({offline:true,locale:'zh-CN',timezoneId:'Asia/Shanghai',serviceWorkers:'block',
     viewport:{width:1280,height:900}});
   await ctx.route('**/*',serve);
   const page=await ctx.newPage();
   page.setDefaultTimeout(4400);
   page.on('pageerror',e=>errors.push(e.message));
   const part=k=>page.locator('[data-cost-check="'+k+'"]');
   const open=()=>page.locator('.lx-metric-card .pilot-metric-i[aria-label="查看ACOS口径"]').click();
   const close=()=>page.locator('#pilotMetricBasis [aria-label="关闭指标口径"]').click();
   const compare=page.locator('#storeCostCheck');
   await page.goto(origin+'/workbench?view=overview&preset=yesterday');
   await open();await part('toggle').waitFor();
   const card=page.locator('#pilotBasisBody tr.is-focus');
   const before=await card.innerText();
   assert.equal(reads.length,0);
   assert.equal(await page.locator('.released-costs + #storeCostCheck').count(),1);
   await part('toggle').press('Enter');await part('retry').waitFor();
   assert.doesNotMatch(await compare.innerText(),/private diagnostic/);
   assert.equal(reads.length,1);
   fail=false;
   delayed=new Promise(r=>{release=r});
   const request=page.waitForRequest(r=>r.url().includes('/store-cost-check?'));
   await part('retry').click();await request;
   assert.equal(await part('content').getAttribute('aria-busy'),'true');
   await part('toggle').click();await part('toggle').click();
   release();delayed=null;await part('table').waitFor();
   assert.equal(reads.length,2);
   assert.deepEqual(reads[1],{store_id,release_id:String(release_id),day});
   const row=channel=>compare.locator('tr[data-channel="'+channel+'"]');
   assert.match(await row('SP').innerText(),/\$300\.00[\s\S]*\$521\.11[\s\S]*−\$221\.11/);
   assert.match(await row('SP').innerText(),/盘中.*22:14:05/);
   assert.match(await row('SB').innerText(),/一致/);
   assert.match(await row('SBV').innerText(),/无日报明细/);
   assert.match(await row('SD').innerText(),/无独立日报/);
   assert.match(await compare.innerText(),/差异原因尚未核实/);
   assert.match(await compare.innerText(),/独立日报不参与 ACOS、TACOS、ROAS/);
   assert.equal(await card.innerText(),before);
   for(const width of [500,560]){
     await page.locator('#pilotMetricBasis').evaluate((el,n)=>{el.style.width=n+'px'},width);
     assert.ok(await compare.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
     assert.ok(await part('table').locator('td').evaluateAll(items=>items.every(x=>x.scrollWidth<=x.clientWidth+1)));
   }
   await part('toggle').click();await part('toggle').click();await part('table').waitFor();
   assert.equal(reads.length,2);
   await close();
   await page.locator('#lxDatePresets button[data-preset="7d"]').click();
   await page.waitForFunction(()=>window.Chart?.getChart('trendChart')?.data.labels.length===7);
   await open();
   assert.equal(await compare.count(),0);
   await close();
   await page.locator('#lxDatePresets button[data-preset="yesterday"]').click();
   await page.locator('#pilotDayComparison .ov-day-row').first().waitFor();
   await page.locator('#globalCategoryFilter').selectOption('shower');
   await open();
   assert.equal(await compare.count(),0);
   assert.equal(reads.length,2);
   await close();
   const inline=page.locator('#overviewStoreCostCheck');
   const main=inline.locator('[data-cost-check=root]');
   const preset=id=>page.locator('#lxDatePresets button[data-preset="'+id+'"]').click();
   await preset('today');
   await page.locator('#pilotDayComparison .ov-day-value[data-day="'+today+'"]').first().waitFor();
   assert.equal(await inline.count(),0);
   assert.equal(reads.length,2);
   delayed=new Promise(r=>{release=r});
   const start=page.waitForRequest(r=>r.url().includes('/store-cost-check?'));
   await page.locator('#globalCategoryFilter').selectOption('ALL');
   await start;
   await main.waitFor();
   const original=await page.locator('#lxMetricCardsGrid').innerText();
   assert.match(original,/\$200\.00/);
   assert.equal(reads.length,3);
   assert.deepEqual(reads.at(-1),{store_id,release_id:String(release_id),day:today});
   await preset('yesterday');
   release();delayed=null;
   await page.locator('.ov-day-value[data-day="'+day+'"]').first().waitFor();
   assert.equal(await inline.count(),0);
   fail=true;
   await preset('today');
   await inline.locator('[data-check-state=unavailable]').waitFor();
   assert.match(await main.innerText(),/未能核实/);
   assert.doesNotMatch(await main.innerText(),/一致|private/);
   fail=false;
   await main.locator('summary').click();
   await inline.locator('[data-cost-check=retry]').click();
   await inline.locator('[data-check-state=different]').waitFor();
   assert.match(await main.locator('summary').innerText(),/\$200\.00.*\$205\.001.*−\$5\.001/);
   assert.equal(await main.locator('tr[data-channel]').count(),3);
   assert.equal(await main.locator('tr[data-channel=SD]').count(),0);
   assert.match(await main.innerText(),/01:02:03/);
   assert.match(await main.innerText(),/02:16:04/);
   assert.equal(await page.locator('#lxMetricCardsGrid').innerText(),original);
   const total=reads.length;
   await open();await compare.locator('summary').click();
   await compare.locator('[data-cost-check=table]').waitFor();
   assert.equal(await compare.locator('tr[data-channel]').count(),4);
   assert.equal(reads.length,total);
   await close();
   await page.locator('#globalCategoryFilter').selectOption('shower');
   await page.waitForFunction(()=>!document.querySelector('#overviewStoreCostCheck'));
   assert.equal(reads.length,total);
   assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e.stack,reads,errors);process.exitCode=1;});
"""
