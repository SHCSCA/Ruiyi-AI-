"""One verified SP group in a disposable offline PC browser. Synthetic events only."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "requires Node")
class GroupTimeline(unittest.TestCase):
    def run_browser(self, scenario):
        result = subprocess.run([NODE, "-"], input=SETUP + scenario + FINISH, encoding="utf-8",
                                cwd=ROOT, capture_output=True, timeout=40)
        if result.returncode == 77:
            self.skipTest("requires a local Playwright Chromium headless shell")
        self.assertEqual(result.returncode, 0, result.stderr[:2800] + result.stdout[:300])

    def test_event_identity_filters_and_both_receipts(self):
        self.run_browser(FILTERS)

    def test_permissions_missing_and_stale_result(self):
        self.run_browser(SCOPE)

    def test_filtered_csv_across_pages(self):
        self.run_browser(EXPORT)

    def test_verdict_by_selected_field_and_missing_coverage(self):
        self.run_browser(BY_FIELD)


SETUP = r"""
const fs=require('node:fs'),assert=require('node:assert/strict');
let chromium;
try{({chromium}=require('playwright'));}catch(e){if(e.code==='MODULE_NOT_FOUND')process.exit(77);throw e;}
const store='synthetic',release=1000000098,stage='preview';
const first='2025-02-03',last='2025-02-04',at='2025-02-05T08:04:10-08:00';
const group='9100000000000000111',campaign='9200000000000000222';
const parent='P000000001',child='B000000001';
const identity={store_id:store,release_id:release,stage,ad_type:'SP',campaign_id:campaign,group_id:group,
  start_date:first,end_date:last,product_scope:{parent_asin:parent,child_asin:child,category:'shower'}};
const key=n=>n.toString(16).padStart(64,'0');
const row=(n,patch={})=>({
  event_id:key(n),day:last,local_time:last+' 09:04:'+String(n%60).padStart(2,'0'),time_ambiguous:false,
  campaign_id:campaign,campaign_name:'Fixture campaign',group_id:group,group_name:'Fixture group',ad_type:'SP',
  object_type:'keyword',object_id:String(9300000000000000000n+BigInt(n)),target_label:'Fixture-'+n,
  match_type:'词组匹配',source:'网页操作',success:true,page:2,row:1+n%90,received_at:'2025-02-05T08:02:06-08:00',...patch});
const whole={object_type:'campaign',object_id:campaign,group_id:null,group_name:null,match_type:null,target_label:null};
const primary=(n,patch={})=>row(n,{kind:'bid',before:'1.12',after:'1.20',before_basis:null,after_basis:null,
  changed:true,...patch});
const supplement=(n,patch={})=>row(n,{page:7,row:3+n%90,received_at:at,shared_event:false,
  categories:['negative','state'],object_type:'negative_keyword',match_type:'否定词组',
  fields:[{label:'否定关键词',before:null,after:'Fixture-'+n,changed:null},
          {label:'状态',before:null,after:'启用',changed:null}],omitted_fields:0,...patch});
function fixture(){
  const items=[
    primary(1,{...whole,kind:'budget',source:'分时策略',before:'20',after:'10'}),
    primary(2,{...whole,kind:'budget',source:'分时策略',before:'10.00',after:'10',changed:false,
      day:first,local_time:first+' 23:04:02'}),
    primary(3,{target_label:'Orbit-Blue'}),
    primary(4,{target_label:'Orbit-Lime',local_time:last+' 09:04:03'}),
    primary(5,{before:null,before_basis:'group_default',changed:null}),
    primary(6,{success:false,changed:null}),
    primary(7,{success:null,changed:null})];
  const other=[
    supplement(3,{shared_event:true,object_type:'keyword',target_label:'Orbit-Blue',match_type:'词组匹配',
      categories:['bid','state'],fields:[{label:'竞价',before:'1.12',after:'1.20',changed:true},
        {label:'状态',before:'暂停',after:'启用',changed:true}]}),
    supplement(8),
    supplement(9,{match_type:'否定精准',fields:[{label:'状态',before:'启用',after:'归档',changed:true}]}),
    supplement(10,{...whole,categories:['placement'],fields:[{label:'商品页面',before:'30%',after:'40%',changed:true}]}),
    supplement(11,{...whole,categories:['placement'],fields:[{label:'商品页面',before:'20%',after:null,changed:null}]}),
    supplement(12,{object_type:'ad_group',object_id:group,match_type:null,target_label:null,
      categories:['state'],fields:[{label:'状态',before:'启用',after:'暂停',changed:true}]})];
  return {...identity,timezone:'America/Los_Angeles',source:'lingxing-mcp',independent_snapshot:true,
    historical_metrics:false,campaign_access:true,first_day:first,last_day:last,observed_at:items[0].received_at,
    published_at:'2025-02-04T12:30:00-08:00',after_release:true,status:'ready',total:items.length,
    amount_receipts:[{day:first,budget:items[1].received_at,bid:null},
      {day:last,budget:items[0].received_at,bid:items[2].received_at}],
    truncated:false,items,operations:{days:[last],intraday_days:[],observed_at:at,total:other.length,
      receipts:[{day:last,received_at:at,intraday:false}],truncated:false,items:other}};
}
function onlyGroup(){
  const f=fixture();
  f.campaign_access=false;
  f.amount_receipts.forEach(d=>d.budget=null);
  f.items=f.items.filter(x=>x.group_id===group);
  f.first_day=last;f.total=f.items.length;
  f.operations.items=f.operations.items.filter(x=>x.group_id===group);
  f.operations.total=f.operations.items.length;
  return f;
}
(async()=>{
  let browser;
  try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    args:['--disable-background-networking','--disable-component-update']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))process.exit(77);throw e;}
  try{
    const ctx=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN',timezoneId:'Asia/Shanghai',
      acceptDownloads:true,viewport:{width:1440,height:920}});
    const errors=[];
    await ctx.route('**/*',r=>{errors.push('unexpected network request');return r.abort();});
    const page=await ctx.newPage();page.setDefaultTimeout(3000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.setContent('<!doctype html><meta charset="utf-8"><main id="panel"></main>');
    await page.addStyleTag({content:fs.readFileSync('static/v6/execution.css','utf8')});
    await page.addScriptTag({content:fs.readFileSync('static/v6/execution.js','utf8')});
    await page.evaluate(({store,release,stage,parent,child})=>{
      window.RuiyiFocus={enabled:true,release_kind:'focus',parents:[parent],children:[child]};
      const panel=document.getElementById('panel');
      window.calls=[];window.exports=0;
      const create=URL.createObjectURL.bind(URL);
      URL.createObjectURL=blob=>{window.exports++;return create(blob);};
      window.mount=(data,options={})=>{
        const {ad_type,campaign_id,group_id,start_date,end_date}=data;
        const initial={ad_type,campaign_id,group_id,start_date,end_date};
        const ticket=window.ticket=(window.ticket||0)+1;
        const promise=window.PilotExecution.mount(panel,{store,release,stage,fromReport:true,
          current:()=>ticket===window.ticket,directoryCalendar:!!options.directoryCalendar,
          request:async(path,args)=>{
            window.calls.push([path,args]);
            if(options.hold)await new Promise(resolve=>window.resume=resolve);
            return structuredClone(data);
          }},initial);
        if(options.hold){window.waiting=promise;return;}
        return promise;
      };
    },{store,release,stage,parent,child});
    const at=k=>page.locator('[data-exec="'+k+'"]'),events=at('event');
    const mount=(sample,opts)=>page.evaluate(([s,o])=>window.mount(s,o),[sample,opts]);
    const text=()=>page.locator('#panel').textContent();
    const ids=()=>events.evaluateAll(nodes=>nodes.map(n=>n.dataset.eventId||n.textContent.match(/[a-f0-9]{64}/)?.[0]));
    const expected=async (...list)=>{
      const found=await ids();
      assert.deepEqual([...found].sort(),list.map(key).sort(),(await text()).slice(0,550));
    };
    const select=(key,value)=>at(key).selectOption(value);
    const filter=async(k,v,...matches)=>{
      await at('reset').click();await select(k,v);
      await expected(...matches);
    };
    const download=async()=>{
      const [file]=await Promise.all([page.waitForEvent('download'),at('export').click()]);
      const chunks=[];for await(const chunk of await file.createReadStream())chunks.push(chunk);
      assert.match(file.suggestedFilename(),/\.csv$/i);
      return Buffer.concat(chunks).toString('utf8').replace(/^\ufeff/,'').trimEnd().split(/\r?\n/);
    };
"""

FILTERS = r"""
    const f=fixture();
    await mount(f);
    await expected(1,2,3,4,5,6,7,8,9,10,11,12);
    assert.equal((await ids()).at(-1),key(2));
    assert.ok(await at('summary').isVisible());assert.ok(await at('coverage').isVisible());
    assert.match(await at('summary').textContent(),/12 条.*双回执 1/);
    assert.ok((await at('coverage').textContent()).includes(f.operations.observed_at));
    await select('order','asc');assert.equal((await ids())[0],key(2));
    await at('query').fill('ORBIT-');
    await expected(3,4); // two IDs at exactly the same second
    const dual=events.filter({hasText:'Orbit-Blue'});
    assert.equal(await dual.count(),1);
    assert.match(await dual.textContent(),/2\s*页.*4\s*行/);
    assert.match(await dual.textContent(),/7\s*页.*6\s*行/);
    await filter('level','group',3,4,5,6,7,8,9,12);
    await filter('level','campaign',1,2,10,11);
    await filter('kind','budget',1,2);await filter('kind','bid',3,4,5,6,7);
    await filter('kind','negative',8,9);await filter('kind','negative_phrase',8);
    await select('change','changed');await expected();
    await filter('kind','negative_exact',9);
    await filter('kind','placement_changed',10);
    await filter('kind','state_changed',3,9,12);
    await filter('source','分时策略',1,2);
    await filter('source','网页操作',3,4,5,6,7,8,9,10,11,12);
    await filter('change','changed',1,3,4,9,10,12);
    await filter('change','same',2);
    await filter('change','failed',6);
    await filter('change','pending',7);
    await filter('change','unknown',5,8,11);
    await at('reset').click();
    await at('day').fill(first);await expected(2);
    assert.doesNotMatch(await at('summary').textContent(),/否定\s*0/);
    await at('reset').click();await expected(1,2,3,4,5,6,7,8,9,10,11,12);
    assert.equal(await page.evaluate(()=>window.calls.length),1);
    await mount(f,{directoryCalendar:true});
    assert.equal(await at('day').count(),0);
    const one=fixture();
    one.start_date=one.first_day=last;
    one.amount_receipts.shift();
    one.items=one.items.filter(r=>r.day===last);one.total=one.items.length;
    await mount(one);
    assert.equal(await at('day').count(),0);
"""

SCOPE = r"""
    const narrow=onlyGroup();
    await mount(narrow);await expected(3,4,5,6,7,8,9,12);
    assert.equal(await at('level').locator('option[value="campaign"]').count(),0);
    assert.ok(!await at('level').count()||await at('level').isDisabled());
    const wrong=onlyGroup();
    wrong.items.push(fixture().items[0]);wrong.total++;
    await mount(wrong);await expected();
    assert.equal(await at('export').count(),0);
    for(const change of [
      o=>o.items.push(fixture().operations.items[3]),
      o=>o.items[1].categories=['budget'],
      o=>o.items[1].fields.push({label:'每日预算',before:'Secret-1',after:'Secret-2',changed:true}),
      o=>o.items[1].fields.push({label:'商品页面',before:'30%',after:'40%',changed:true}),
      o=>o.items[1].group_id='99',
      o=>o.items[0].shared_event=false,
      o=>o.items[0].object_id='100',
      o=>o.items[0].source='分时策略',
      o=>o.intraday_days={},
      o=>o.items[0].local_time=last+' 01:02:03',
      o=>o.items[1].campaign_id='123',
      o=>o.items[1].day='2024-01-01'
    ]){
      const bad=onlyGroup();
      change(bad.operations);bad.operations.total=bad.operations.items.length;
      await mount(bad);
      assert.equal(await events.filter({hasText:'Fixture-8'}).count(),0,String(change));
      assert.doesNotMatch(await text(),/30%|40%|Secret-/);
    }
    const separated=fixture();delete separated.operations;
    await mount(separated);await expected(1,2,3,4,5,6,7);
    assert.match(await at('coverage').textContent(),/未取得|尚未|缺少|未核|未接入/);
    assert.doesNotMatch(await at('summary').textContent(),/否定\s*0/);
    const missing={...separated,status:'unavailable',reason:'missing_execution_receipts',observed_at:null,
      after_release:null,first_day:null,last_day:null,items:[],total:0,
      amount_receipts:[first,last].map(day=>({day,budget:null,bid:null}))};
    await mount(missing);await expected();
    assert.match(await text(),/未取得|尚未|缺少|未核|未接入/);
    assert.doesNotMatch(await text(),/共\s*0\s*条|执行成功\s*0\s*条/);
    const opOnly={...missing,operations:{...fixture().operations,
      items:fixture().operations.items.filter(x=>!x.shared_event),total:5}};
    await mount(opOnly);
    await expected(8,9,10,11,12);
    // Mount another scope while the first response is still being decoded.
    await mount(fixture(),{hold:true});await mount(narrow);
    await page.evaluate(async()=>{window.resume();await window.waiting;});
    await expected(3,4,5,6,7,8,9,12);
    const old=await at('export').elementHandle();
    await page.evaluate(()=>window.ticket++);
    await old.evaluate(b=>b.click());
    assert.equal(await page.evaluate(()=>window.exports),0);
"""

BY_FIELD = r"""
    const f=fixture(),ops=f.operations;
    ops.items[0].match_type=null;
    ops.items[0].target_label=null;
    ops.items.push(supplement(13,{...whole,categories:['budget','placement'],fields:[
      {label:'每日预算',before:'10',after:'50',changed:true},
      {label:'商品页面',before:'25%',after:'25%',changed:false}]}));
    ops.total=ops.items.length;
    await mount(f);
    assert.match(await at('summary').textContent(),/否定 2（小计）/);
    assert.doesNotMatch(await events.first().textContent(),/Orbit-Blue/);
    await at('query').fill('Orbit-Blue');await expected();
    await filter('kind','placement',10,11,13);
    assert.doesNotMatch(await at('summary').textContent(),/否定 0/);
    await select('change','changed');await expected(10);
    await select('change','same');await expected(13);
    const placement=await download();
    assert.equal(placement.length,2);assert.match(placement[1],/"广告位","前后相同",""/);
    await select('kind','budget');await select('change','changed');await expected(1,13);
    const budget=await download();
    assert.ok(budget.some(line=>line.includes('"预算","已变更","每日预算"')));
    await at('reset').click();
    const raw=await download();
    assert.doesNotMatch(raw.find(line=>line.includes(key(3))),/Orbit-Blue|词组匹配/);
    assert.match(await at('kind').textContent(),/已确认状态变化/);
    await at('day').fill(last);await select('kind','placement');
    assert.match(await at('summary').textContent(),/否定 0/);
    ops.truncated=true;ops.total++;await mount(f);await at('day').fill(last);
    await select('kind','placement');assert.doesNotMatch(await at('summary').textContent(),/否定 0/);
    f.amount_receipts[0].budget='2025-02-04T12:30:00-07:00';
    await mount(f);assert.match(await at('coverage').textContent(),/分时预算 待核/);
"""

EXPORT = r"""
    const f=fixture();
    const extra=Array.from({length:58},(_,i)=>supplement(i+30));
    f.operations.items.push(...extra);f.operations.total=f.operations.items.length;
    await mount(f);
    assert.ok(await at('prev').isDisabled());assert.ok(await at('next').isEnabled());
    await at('next').click();assert.ok(await at('prev').isEnabled());
    const all=await download();
    assert.equal(all.length,71); // 70 unique events and one header, on all pages
    assert.match(all[0],/事件核验码/);
    const allowed=new Set([...f.items,...f.operations.items].map(x=>x.event_id));
    for(const id of allowed)assert.equal(all.slice(1).filter(line=>line.includes(id)).length,1,id);
    await filter('kind','negative_exact',9);
    const exact=await download();
    assert.equal(exact.length,2);assert.ok(exact[1].includes(key(9)));
    await select('kind','negative_phrase');await at('next').click();
    const phrases=await download();
    const wanted=[key(8),...extra.map(x=>x.event_id)];
    assert.equal(phrases.length,wanted.length+1);
    for(const k of wanted)assert.equal(phrases.slice(1).filter(s=>s.includes(k)).length,1);
    await at('reset').click();
    await at('query').fill('Orbit-Blue');
    await expected(3);
    const only=await download();assert.equal(only.length,2);
    assert.ok(only[1].includes(key(3))&&only[1].includes('Orbit-Blue')&&!only[1].includes('Orbit-Lime'));
    assert.ok(only[1].includes(f.items[2].received_at)&&only[1].includes(f.operations.items[0].received_at));
    assert.equal(await page.evaluate(()=>window.calls.length),1);
"""

FINISH = r"""
    assert.deepEqual(errors,[]);
    assert.ok(await page.evaluate(()=>window.calls.every(([route])=>route==='ads/execution-evidence')));
  }finally{await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
"""
