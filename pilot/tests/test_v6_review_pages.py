"""Offline PC acceptance for the real navigation, pinned timelines and independent term reports."""
from datetime import date
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import v5_workspace


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


class ReviewPages(unittest.TestCase):
    def test_full_workbench_with_intercepted_requests(self):
        if not NODE or subprocess.run(
            [NODE, "-e", "require('playwright')"], capture_output=True, timeout=10
        ).returncode:
            self.skipTest("Requires Node.js and Playwright")
        release = dict(first=date(2025, 12, 14), closed_through=date(2026, 12, 13),
                       stage="preview", release_id=79)
        with patch("v6_context.enabled", return_value=True), patch("v6_store.connect"), \
                patch("v6_context.current", return_value=release):
            html = v5_workspace.workbench().body.decode("utf8")
        result = subprocess.run([NODE, "-e", RUN], cwd=ROOT, input=html,
                                encoding="utf-8", timeout=40, capture_output=True)
        if result.returncode == 77:
            self.skipTest("Requires an installed Chromium headless shell")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


RUN = r"""
const {chromium}=require('playwright'),fs=require('fs'),assert=require('node:assert/strict');
const html=fs.readFileSync(0,'utf8'),domain='https://offline.invalid';
const key={store_id:'fixture',release_id:79,stage:'preview'};
const store={...key,categories:['faucet'],operating_window:{start_date:'2025-12-14',end_date:'2026-12-14'}};
const group={profile_id:'100002',ad_type:'SP',campaign_id:'1234567890123456',ad_group_id:'45678901234567890',
  name:'手动词组 · 哑光黑',campaign_name:'面盆龙头｜核心词',state:'enabled'};
const calls=[],errors=[],hash='b'.repeat(64),at='2026-12-14T15:30:02-08:00';
const metric={basis:'source',impressions:390,clicks:10,cost:'4.505',cpc:'0.451',orders:1,units:1,sales:'21.3',acos:'21.15',roas:'4.73'};
let mismatched=false,hang=false,unblock;
let corrupt='';
const originalType='PLACEMENT_BEFORE_ONLY';
const fragment=(code,value,source_index,occurrence=1)=>({code,value,source_index,occurrence,
  code_truncated:false,value_truncated:false});
const context=(...fields)=>({before_only:fields,before_only_total:fields.length,initial_fields:[],
  initial_fields_total:0,truncated:false,oversized:false});
const places=[fragment('PLACEMENT_REST_OF_SEARCH','0.00',1),fragment('PLACEMENT_TOP','35%',2),
  fragment('PLACEMENT_PRODUCT_PAGE','15',3),fragment('PLACEMENT_TOP_OF_SEARCH',null,4),
  fragment('PLACEMENT_PRODUCT_PAGES','3.4',5),fragment('PLACEMENT_TOP','0',6,2)];
const fetchDays=q=>Array.from({length:1+(Date.parse(q.end_date)-Date.parse(q.start_date))/86400000},
  (_,i)=>new Date(Date.parse(q.start_date)+i*86400000).toISOString().slice(0,10));
async function respond(route){
 const req=route.request(),u=new URL(req.url()),p=u.pathname,args=Object.fromEntries(u.searchParams);
 const json=body=>route.fulfill({json:body});
 if(u.origin!==domain)return route.abort();
 if(p==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
 if(/^\/v6-assets\/[\w.-]+\.(js|css)$/.test(p)||/^\/v5-(shell|workbench)\.js$/.test(p)||
    /^\/v5-assets\/workbench-[a-z0-9]+\.css$/.test(p)){
   const file=p.startsWith('/v5-assets')?'v5-vendor/workbench.css':p.slice(1).replace('v6-assets','v6');
   return route.fulfill({body:fs.readFileSync('static/'+file),contentType:p.endsWith('css')?'text/css':'text/javascript'});
 }
 if(p==='/api/v1/stores')return json({data:{stores:[store]}});
 if(p==='/api/v1/auth/me')return json({data:{user:{role:'viewer'}}});
 if(p==='/api/v1/user/preferences/columns')return json({data:{revision:1,columns:['sales']}});
 if(!p.startsWith('/api/v2/ads/'))return json({status:'ready',data:{}});
 calls.push([p,args]);
 const days=fetchDays(args),base={...key,start_date:args.start_date,end_date:args.end_date,
  timezone:'America/Los_Angeles',currency:'USD',page:+args.page,page_size:+args.page_size,
  ad_type:args.ad_type,evidence_id:hash,campaign_id:args.campaign_id||null,group_id:args.group_id||null};
 if(p.endsWith('/groups')){
   if(hang)await new Promise(resolve=>{unblock=resolve});
   const rows=args.ad_group_id?[group]:[group,...Array.from({length:6},(_,i)=>({...group,
     ad_group_id:'100'+i,name:['花洒套装','金色龙头','黑色瀑布','抽拉龙头','浴缸龙头','长款龙头'][i]}))];
   if(!args.ad_group_id&&args.ad_type==='ALL')rows[1].ad_type='SB';
   return json({meta:{...base,level:'groups',profile_id:args.profile_id||null,
     ad_group_id:args.ad_group_id||null,window:7},page:1,page_size:20,total:rows.length,items:rows});
 }
 if(p.endsWith('/timeline')){
   if(args.placement_before==='true'){
     const all=args.include_campaign==='true';
     const rows=Array.from({length:all?26:1},(_,i)=>({
       action_type:originalType,context_note:'before_only',source_kind:'response',day:days.at(-1),level:all?'campaign':'group',
       object_type:all?'CAMPAIGN':'AD_GROUP',object_id:all?group.campaign_id:group.ad_group_id,
       event_id:hash+':1:'+(i+1)+':1',batch_id:hash,occurred_at:days.at(-1)+'T11:08:30-08:00',
       execution_source:'MANUAL',function_name:'WebPage',
       source_context:i===1?{...context(),oversized:true,truncated:true,before_only_total:null,initial_fields_total:null}:
         i===2?{...context({...places[1],value:'limited',value_truncated:true}),before_only_total:50,truncated:true}:
         i===3?{...context({...places[1],code:null,value:null,code_truncated:true,value_truncated:true}),truncated:true}:
         context(...places)
     }));
     const data={...base,profile_id:group.profile_id,ad_group_id:args.ad_group_id,window:7,
       placement_before:true,record_kind:'placement_before',include_campaign:all,status:'partial',
       total:rows.length,items:rows.slice((+args.page-1)*25,+args.page*25),
       coverage:days.map(day=>({day,required:all?7:6,available:day===days.at(-1)?2:0}))};
     const first=data.items[0];
     if(corrupt==='missing-flag')delete data.placement_before;
     if(corrupt==='kind')data.record_kind='events';
     if(corrupt==='scope')data.include_campaign=!all;
     if(corrupt==='action')first.action_type='PLACEMENT_ADJUST';
     if(corrupt==='new-value')first.after_value='0';
     if(corrupt==='wrong-code')first.source_context=context(fragment('BUDGET_AMOUNT','10',1));
     if(corrupt==='wrong-page')data.evidence_id='a'.repeat(64);
     if(corrupt==='sibling')data.ad_group_id='7777';
     return json(data);
   }
   const items=['NEGATIVE_ADD','STATE_TOGGLE','PLACEMENT_ADJUST','BID_CHANGE','DAYPART_BUDGET'].map((kind,i)=>({
     event_id:'event-'+i,batch_id:'batch',level:i===2||i===4?'campaign':'group',action_type:kind,day:days.at(-1),
     occurred_at:days.at(-1)+'T1'+(5-i)+':15:33-08:00',object_type:i?'OTHER':'NEGATIVE_KEYWORD',
     object_name:['waterfall bathroom faucet','黑色词组','搜索结果首位','关键词 black faucet','每日预算'][i],
     negative_match_type:i?null:'negativePhrase',execution_source:i===4?'DAYPARTING':'MANUAL',
     before_value:[null,'paused','10%','1.51','20'][i],after_value:[null,'enabled','25%','1.7','27'][i]
   })).filter(x=>(args.include_campaign!=='false'||x.level==='group')&&(!args.action_type||x.action_type===args.action_type));
   const budget=items.find(x=>x.action_type==='DAYPART_BUDGET');
   if(budget)budget.source_context=context(...places,fragment('OTHER','do-not-render',7));
   if(corrupt==='wrong-mode')items[0].action_type=originalType;
   if(args.start_date===args.end_date&&args.start_date==='2026-12-12')
     return json({...base,profile_id:group.profile_id,window:7,ad_group_id:args.ad_group_id,
       status:'unavailable',total:0,items:[],coverage:[{day:args.start_date,required:7,available:0}]});
   return json({...base,profile_id:group.profile_id,window:7,ad_group_id:mismatched?'90':args.ad_group_id,
     status:'partial',total:items.length,items,coverage:days.map(day=>({day,required:7,available:day===days.at(-1)?2:0}))});
 }
 if(p.endsWith('/mcp-terms')){
   const latest=days.at(-1),rows=days.map(day=>({day,received_at:day===latest?at:null,
     status:day===latest?'ready':'missing',rows:day===latest?12:null}));
   const word=i=>({query:['black  faucet','waterfall bathroom sink faucet','brushed nickel faucet'][i]||'test word '+i,
     term_id:String(i+1).padStart(64,'0'),ad_type:'SP',campaign_id:group.campaign_id,group_id:group.ad_group_id,
     group_name:group.name,campaign_name:group.campaign_name,metrics:metric,observed_days:1,source_rows:1,
     first_observed:latest,last_observed:latest});
   const output={...base,search:args.search||'',attribution:'provider_default',independent_snapshot:true,
     source:'lingxing-mcp',after_release:false,status:'partial',observed_at:at,days:rows,
     covered_days:1,expected_days:days.length};
   if(args.search==='test'&&!args.term_id)return json({...output,total:53,
     items:Array.from({length:53},(_,i)=>word(i)).slice((+args.page-1)*25,+args.page*25)});
   if(!args.term_id)return json({...output,items:[word(0),word(1),word(2)],total:3});
   return json({...output,term:word(+args.term_id-1),detail_date:latest,total:days.length,target_total:1,
     items:rows.map(x=>({...x,source_rows:x.day===latest?1:null,metrics:x.day===latest?metric:null})),
     targets:[{target_type:'keyword',target_text:'black faucet',match_type:'broad',metrics:metric,page:1,row:2}]});
 }
 if(p.endsWith('/execution-evidence'))return json({...base,status:'unavailable',reason:'missing_execution_receipts'});
 if(p.endsWith('/capture-status'))return json({...key});
 errors.push(p);return json({});
}
(async()=>{
 let b;
 try{
   b=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,headless:true,
     args:['--disable-background-networking']});
 }catch(e){
   if(e.message.includes("Executable doesn't exist"))return process.exit(77);
   throw e;
 }
 const ctx=await b.newContext({offline:true,locale:'zh-CN',viewport:{width:1280,height:880}});
 const p=await ctx.newPage();
 p.setDefaultTimeout(3200);
 p.on('pageerror',e=>errors.push(e.message));
 await p.route('**/*',respond);
 const ex=k=>p.locator('[data-exec="'+k+'"]:visible').first(),tr=k=>p.locator('[data-trp="'+k+'"]:visible').first();
 const step=async name=>{
   if(process.env.REVIEW_TEST_BASENAME)await p.screenshot({path:process.env.REVIEW_TEST_BASENAME+'-'+name+'.png'});
   const overflow=await p.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
   assert.equal(overflow,0);
   assert.equal(await p.locator('.ry-stats:visible,.ry-tabs:visible,.lsh-nav:visible,.vp-sections:visible').count(),0);
 };
 try{
   await p.goto(domain+'/workbench?view=ad-timeline&preset=7d');
   await ex('log-row').waitFor();
   await step('timeline');
   assert.match(await ex('log-row').innerText(),/词组否定/);
   assert.match(await ex('log-coverage').innerText(),/仅 12\/13 有操作日志，另 6 天未取得/);
   await ex('log-coverage').locator('summary').click();
   assert.equal(await ex('log-coverage').locator('.rev-proof>.lsh-line').count(),7);
   assert.match(await ex('log-coverage').innerText(),/部分类别/);
   assert.match(await ex('log-coverage').innerText(),/未取得日志/);
   await ex('log-coverage').locator('summary').click();
   assert.equal(calls.at(-1)[1].start_date,'2026-12-07');
   const ordinary=p.locator('[data-exec=log-row]:visible').last();
   await ordinary.locator('summary').click();
   const extra=ordinary.locator('[data-exec=placement-originals]');
   assert.match(await extra.innerText(),/仅记录操作前/);
   assert.match(await extra.innerText(),/其余搜索结果/);
   assert.doesNotMatch(await ordinary.innerText(),/do-not-render/);
   assert.match(await ordinary.innerText(),/分时预算/);
   assert.match(await p.locator('.rev-log-host:visible').innerText(),/5 条字段记录/);
   await ex('log-action').selectOption({label:'广告位原值待核'});
   await ex('log-row').waitFor();
   const query=calls.at(-1)[1];
   assert.equal(query.placement_before,'true');
   assert.equal(query.action_type,undefined);
   assert.equal(query.include_campaign,'true');
   assert.equal(query.profile_id,group.profile_id);
   assert.equal(query.ad_group_id,group.ad_group_id);
   assert.equal(query.campaign_id,group.campaign_id);
   assert.equal(query.ad_type,'SP');
   assert.equal(query.start_date,'2026-12-07');
   assert.equal(query.end_date,'2026-12-13');
   assert.match(await p.locator('.rev-log-host:visible').innerText(),/26 条来源日志/);
   const logs=p.locator('[data-exec=log-row]:visible');
   assert.equal(await logs.count(),25);
   await ex('log-row').locator('summary').click();
   const original=await ex('log-row').innerText();
   for(const word of ['所属活动','广告位原值待核','原始回包','搜索结果顶部','商品详情页','其余搜索结果','新值未返回',
                      '第 2 次','0.00','35%','原值未返回'])assert.ok(original.includes(word),word);
   assert.doesNotMatch(original,/广告位调幅|15%|0\.00%|→|PLACEMENT_/);
   assert.deepEqual(await ex('placement-originals').locator('.lsh-line strong').allTextContents(),
     ['0.00','35%','15','原值未返回','3.4','0']);
   await logs.nth(1).locator('summary').click();
   assert.match(await logs.nth(1).innerText(),/未展开/);
   await logs.nth(2).locator('summary').click();
   assert.match(await logs.nth(2).innerText(),/未完整展开/);
   assert.doesNotMatch(await logs.nth(2).innerText(),/limited/);
   await logs.nth(3).locator('summary').click();
   assert.match(await logs.nth(3).innerText(),/未完整展开/);
   assert.doesNotMatch(await logs.nth(3).innerText(),/null|0%/);
   await ex('events-next').click();
   await ex('log-row').waitFor();
   assert.equal(await logs.count(),1);
   assert.equal(calls.at(-1)[1].evidence_id,hash);
   assert.equal(calls.at(-1)[1].placement_before,'true');
   assert.equal(calls.at(-1)[1].page,'2');
   await ex('log-level').selectOption('group');
   await ex('log-row').waitFor();
   assert.equal(calls.at(-1)[1].page,'1');
   assert.equal(calls.at(-1)[1].include_campaign,'false');
   assert.equal(calls.at(-1)[1].evidence_id,undefined);
   assert.match(await ex('log-row').innerText(),/广告组内/);
   await ex('log-day').selectOption('2026-12-13');
   await ex('log-row').waitFor();
   assert.equal(calls.at(-1)[1].start_date,'2026-12-13');
   assert.equal(calls.at(-1)[1].end_date,'2026-12-13');
   assert.equal(calls.at(-1)[1].placement_before,'true');
   await ex('whole-span').click();
   await ex('log-row').waitFor();
   await ex('log-level').selectOption('both');
   await ex('log-row').waitFor();
   corrupt='wrong-page';
   await ex('events-next').click();
   await ex('retry').waitFor();
   assert.equal(await logs.count(),0);
   for(const invalid of ['missing-flag','kind','scope','action','new-value','wrong-code','sibling']){
     corrupt=invalid;
     await ex('retry').click();
     await ex('retry').waitFor();
     assert.equal(await logs.count(),0,invalid);
   }
   corrupt='wrong-mode';
   await ex('log-action').selectOption('');
   await ex('retry').waitFor();
   assert.equal(await logs.count(),0);
   corrupt='';
   await p.locator('[data-exec=select-group]:visible').nth(1).click();
   await ex('log-row').waitFor();
   assert.equal(await ex('log-action').locator('option[value="'+originalType+'"]').count(),0);
   await p.locator('[data-exec=select-group]:visible').first().click();
   await ex('log-row').waitFor();
   await ex('log-action').selectOption('PLACEMENT_ADJUST');
   await ex('log-row').waitFor();
   assert.equal(calls.at(-1)[1].placement_before,undefined);
   assert.equal(calls.at(-1)[1].action_type,'PLACEMENT_ADJUST');
   assert.match(await ex('log-row').innerText(),/10%/);
   await ex('to-terms').click();
   await tr('term').waitFor();
   assert.equal(calls.at(-1)[1].group_id,group.ad_group_id);
   assert.equal(calls.at(-1)[1].profile_id,group.profile_id);
   assert.equal(await tr('from').count(),0);
   await step('terms');
   assert.match(await tr('results').innerText(),/3 个组词组合/);
   await p.locator('[data-review-return]:visible').click();
   await ex('log-row').waitFor();
   assert.equal(await ex('log-action').inputValue(),'PLACEMENT_ADJUST');
   await ex('to-terms').click();
   await tr('term').click();
   await tr('calendar').waitFor();
   assert.equal(calls.at(-1)[1].evidence_id,hash);
   await step('word');
   await tr('day-prev').click();
   assert.match(await tr('term-log').innerText(),/12\/12/);
   await tr('term-log').click();
   await ex('whole-span').waitFor();
   await p.locator('.rev-empty:visible').waitFor();
   assert.equal(calls.at(-1)[1].start_date,'2026-12-12');
   assert.equal(calls.at(-1)[1].end_date,'2026-12-12');
   assert.equal(await ex('log-row').count(),0);
   assert.doesNotMatch(await p.locator('.rev-log-host:visible').innerText(),/0 条字段记录/);
   await step('gap');
   await ex('whole-span').click();
   await ex('log-row').waitFor();
   assert.equal(calls.at(-1)[1].start_date,'2026-12-07');
   assert.equal(calls.at(-1)[1].end_date,'2026-12-13');
   const reads=calls.length;
   await p.locator('[data-review-return]:visible').click();
   await tr('calendar').waitFor();
   assert.match(await tr('selected').innerText(),/2026-12-12/);
   assert.equal(calls.length,reads);
   await tr('day-next').click();
   await tr('term-log').click();
   await ex('log-row').waitFor();
   assert.equal(calls.at(-1)[1].start_date,'2026-12-13');
   assert.equal(calls.at(-1)[1].end_date,'2026-12-13');
   assert.equal(calls.filter(([k])=>k.endsWith('/groups')).at(-1)[1].ad_group_id,group.ad_group_id);
   mismatched=true;
   await ex('log-level').selectOption('group');
   await ex('retry').waitFor();
   assert.equal(await ex('log-row').count(),0);
   mismatched=false;
   await ex('by-execution').click();
   await ex('retry').waitFor();
   assert.ok(calls.find(([k,q])=>k.endsWith('execution-evidence')&&q.start_date==='2026-12-07'&&q.end_date==='2026-12-13'));
   await p.goto(domain+'/workbench?view=term-insights&preset=annual');
   await tr('term').waitFor();
   const fields=await tr('segment').locator('option').allTextContents();
   assert.equal(fields.length,7);
   assert.equal(await tr('segment').inputValue(),'all');
   assert.equal(calls.at(-1)[1].start_date,'2025-12-14');
   assert.equal(calls.at(-1)[1].end_date,'2026-12-13');
   await tr('segment').selectOption('0');
   await tr('term').waitFor();
   assert.equal(calls.at(-1)[1].start_date,'2026-10-13');
   await tr('segment').selectOption('all');
   await tr('term').waitFor();
   assert.equal(calls.at(-1)[1].start_date,'2025-12-14');
   assert.equal(calls.at(-1)[1].end_date,'2026-12-13');
   await tr('segment').selectOption('5');
   await tr('term').waitFor();
   assert.equal(calls.at(-1)[1].start_date,'2025-12-14');
   assert.ok(!calls.at(-1)[1].group_id);
   await step('annual');
   await tr('search').fill('test');
   await tr('apply').click();
   await tr('next').click();
   await tr('list').waitFor();
   assert.match(await tr('page').innerText(),/2 \/ 3/);
   await tr('list').evaluate(el=>el.scrollTop=500);
   const offset=await tr('list').evaluate(el=>el.scrollTop);
   assert.ok(offset>0);
   await p.locator('[data-trp=term]:visible').nth(8).click();
   await tr('calendar').waitFor();
   await tr('metric').selectOption('clicks');
   const day=await tr('selected').innerText();
   await tr('term-log').click();
   await ex('log-row').waitFor();
   assert.equal(calls.at(-1)[1].start_date,'2026-02-06');
   await ex('whole-span').click();
   await ex('log-row').waitFor();
   assert.equal(calls.at(-1)[1].start_date,'2025-12-14');
   assert.equal(calls.at(-1)[1].end_date,'2026-02-06');
   await p.goBack();
   await tr('calendar').waitFor();
   assert.equal(await tr('selected').innerText(),day);
   assert.equal(await tr('metric').inputValue(),'clicks');
   assert.equal(await tr('segment').inputValue(),'5');
   await tr('back').click();
   assert.equal(await tr('list').evaluate(el=>el.scrollTop),offset);
   assert.equal(await tr('search').inputValue(),'test');
   assert.match(await tr('page').innerText(),/2 \/ 3/);
   await p.goto(domain+'/workbench?view=sync&panel=execution&preset=7d');
   await ex('by-execution').waitFor();
   assert.equal(await ex('by-execution').getAttribute('aria-pressed'),'true');
   await ex('retry').waitFor();
   await p.locator('.nav-btn[data-tab="term-insights"]').click();
   await tr('term').waitFor();
   hang=true;
   await p.locator('.nav-btn[data-tab="ad-timeline"]').click();
   await ex('group-query').waitFor();
   await p.locator('.nav-btn[data-tab="term-insights"]').click();
   await tr('term').waitFor();
   unblock?.();
   await p.waitForLoadState('networkidle');
   assert.equal(await ex('log-row').count(),0);
   assert.ok(calls.every(([,q])=>q.release_id==='79'&&q.store_id===key.store_id));
   assert.deepEqual(errors,[]);
 }catch(e){
   console.error((await p.locator('main').innerText()).slice(-750),calls.at(-1),errors);
   throw e;
 }finally{await b.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
"""
