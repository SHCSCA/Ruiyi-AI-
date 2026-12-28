"""Run annual sync controls with synthetic receipts, no browser, network or database."""
import shutil
import unittest

import test_v6_window_checks_ui as windows


SCENARIO = r"""
const annualPath='/api/v2/audit/annual-coverage',annualReads=[],files=[],downloads=[];
const sourcePath='/api/v2/audit/annual-evidence',sourceReads=[];
let reply,screen='sync';
const original=fetch,initialCreate=document.createElement;
const pageURL=new URL(location.search||'?view=sync&preset=7d',location.origin+'/workbench');
window.location=pageURL;
window.history={state:{reviewNavigation:true},replaceState(state,title,url){
 assert.equal(state.reviewNavigation,true);pageURL.href=url.href;
}};
window.PilotV5.releaseContext=()=>({...context(),view:screen,category:'faucet',role:'operator'});
const data=()=>nodes['ry-table'].innerHTML;
const list=()=>nodes['ry-annual-list'].innerHTML;
const evidence=()=>nodes['ry-annual-sources'].innerHTML;
const change=(key,value)=>nodes['tab-sync'].listeners.change({target:{dataset:{rySelect:key},value}});
const csv=()=>click('annual-export');
const tab=()=>click('tab','annual');
const query=()=>pageURL.searchParams.get('panel');
const day=i=>new Date(Date.parse(until)-i*86400000).toISOString().slice(0,10);
function receipt(i,state='ready'){
 const d=day(i);
 if(state.startsWith('held_')||['invalid','missing','outside','unavailable'].includes(state))
   return {day:d,state,rows:null,received_at:null};
 return {day:d,state,rows:state==='empty'?0:38,
   received_at:state==='intraday'?d+'T13:00:00-08:00':testTime};
}
const model=(n=pinned.release_id)=>({
 store_id:pinned.store_id,stage:pinned.stage,release_id:n,first:day(364),last:day(0),expected:365,
 timezone:'America/Los_Angeles',checked_at:'2026-11-04T09:00:00-08:00',
 feeds:['product','sp','brand','terms'].map(key=>({key,days:Array.from({length:365},(_,i)=>receipt(i))}))
});
const sample=model();
const setRows=(index,items)=>items.forEach((state,i)=>{sample.feeds[index].days[i]=receipt(i,state)});
setRows(1,['missing','missing','missing','ready','missing','pending','partial','invalid','intraday','empty']);
sample.feeds[1].days[8].received_at=day(8)+'T13:00:00-07:00';
setRows(2,['outside','unavailable','extracted','empty','empty']);
setRows(3,['empty','empty','empty']);
const sourceStatus=['captured','captured','partial','empty','intraday_only','extracted_only','missing',
                    'conflict','unprojected','outside','unavailable'];
function sourceData(section){
  const names={
    reports:[['sp_6','SP 推广商品日报','SP',6],['sb_11','SB 活动日报','SB',11],['sd_19','SD 活动日报','SD',19]],
    settings:[['sp_53_keyword','SP 否定关键词','SP',53],['sp_53_target','SP 否定商品','SP',53]],
    timing:[['timing','分时配置','ALL',null],['inventory','库存','ALL',null]]
  };
  for(const [channel,reports,settings] of [
    ['SP',[1,3,4,5,7,8,9,10,26,27,29],[48,49,50]],
    ['SB',[1,12,13,14,15,16,17],[54,55,57,58,59]],
    ['SD',[1,20,21,22,23,24,34],[60,61,62,64]]
  ])for(const [scope,ids] of [['reports',reports],['settings',settings]])
    for(const id of ids)names[scope].push([channel.toLowerCase()+'_'+id,channel+' 来源 '+id,channel,id]);
  return {store_id:pinned.store_id,release_id:pinned.release_id,stage:pinned.stage,
    timezone:sample.timezone,day_count:365,first:day(364),last:day(0),checked_at:sample.checked_at,
    product_published_at:pinned.published_at,section,
    feeds:names[section].map(([key,label,channel,endpoint_id])=>({key,label,channel,endpoint_id,
      days:Array.from({length:365},(_,i)=>{
        const d=day(i);
        if(key==='timing'){
          const n=d==='2026-11-01'?25:d==='2026-03-08'?23:24;
          const v=i===0?null:i===1?0:i===2?23:n;
          return {day:d,state:v===null?'unavailable':v===0?'missing':v<n?'partial':'captured',
            expected_hours:n,verified_hours:v,missing_hours:v===null?null:n-v};
        }
        if(key==='inventory')return {day:d,state:i===1?'partial':'unavailable'};
        return {day:d,state:sourceStatus[i]||'missing'};
      })
    }))
  };
}
let sourceReply;
const api=async(url,opts)=>{
 if(url.pathname===sourcePath){
   const args=Object.fromEntries(url.searchParams);
   assert.equal(opts.method,'GET');assert.equal(opts.cache,'no-store');
   assert.deepEqual(args,{store_id:pinned.store_id,release_id:String(pinned.release_id),section:args.section});
   sourceReads.push({...args,signal:opts.signal});
   const response=await (sourceReply??sourceData(args.section));
   if(response==='fail')return {ok:false,status:503,json:async()=>({detail:'private diagnostic'})};
   return {ok:true,status:200,json:async()=>response};
 }
 if(url.pathname!==annualPath)return original(url,opts);
 assert.equal(opts.method,'GET');
 assert.deepEqual(Object.fromEntries(url.searchParams),{store_id:pinned.store_id,release_id:String(pinned.release_id)});
 assert.equal(opts.cache,'no-store');
 annualReads.push(opts);
 const result=await reply;
 if(result==='fail')return {ok:false,status:503,json:async()=>({detail:'SECRET diagnostic'})};
 return {ok:true,status:200,json:async()=>result};
};
fetch=api;reply=sample;
URL.createObjectURL=blob=>{files.push(blob);return 'blob:annual-'+files.length;};
URL.revokeObjectURL=u=>{};
const realTimeout=globalThis.setTimeout;
globalThis.setTimeout=(fn,ms)=>ms===1000?fn():realTimeout(fn,ms);
document.createElement=t=>t!=='a'?initialCreate(t):{click(){downloads.push([this.href,this.download]);}};
const flush=()=>new Promise(r=>setImmediate(r));
"""


@unittest.skipUnless(shutil.which("node"), "Requires Node.js")
class AnnualUI(unittest.TestCase):
    def scene(self, case, query=""):
        # Install the context-event stub before loading the production module.
        with_hook = windows.DOM + "\nwindow.addEventListener=(key,fn)=>{window[key]=fn;};\n"
        from unittest.mock import patch
        with patch.object(windows, "DOM", with_hook):
            windows.WindowChecks.run_js(self, SCENARIO + case, query=query)

    def test_lazy_entry_scope_ranges_paging_and_exit(self):
        self.scene(r"""
await load();assert.equal(annualReads.length,0);
assert.match(html(),/年度覆盖/);
await tab();
assert.equal(annualReads.length,1);
assert.equal(query(),'annual');assert.equal(pageURL.searchParams.get('preset'),'7d');
assert.match(data(),/全店年度覆盖.*2025-11-04 至 2026-11-03/);
assert.match(data(),/商品表现按版本 #304.*原始行数含占位/);
assert.match(data(),/不随商品版本冻结/);
assert.match(data(),/不代表每个子体或小时都有数据/);
assert.match(data(),/357 \/ 365/);
assert.match(data(),/查看 8 天/);
assert.match(data(),/2026-11-01 至 2026-11-03.*?未取得.*?3 天/);
assert.match(data(),/共 9 段/);
assert.equal((data().match(/>已收齐</g)||[]).length,2);
assert.equal((data().match(/2026-11-01 至 2026-11-03/g)||[]).length,1);
await click('annual-show','sp');
assert.match(list(),/共 6 段/);
assert.doesNotMatch(list(),/<td>商品表现<\/td>|<td>品牌活动<\/td>/);
await click('annual-mode','days');
assert.match(list(),/共 8 条/);
change('annual-filter','empty');
assert.match(list(),/共 1 条/);
assert.match(list(),/明确空表<\/span><\/td><td>0<\/td>/);
change('annual-feed','all');
change('annual-filter','all');
assert.match(list(),/共 1,460 条/);
assert.match(list(),/1 \/ 59/);
await click('annual-page','59');
assert.match(list(),/59 \/ 59/);assert.match(list(),/2025-11-04/);
change('annual-filter','gaps');
assert.match(list(),/共 11 条/);
assert.equal(annualReads.length,1);
await click('retry');assert.equal(annualReads.length,2);
await click('tab','checks');assert.equal(query(),null);
assert.equal(annualReads.length,2);
assert.equal(requests.filter(([k])=>k==='audit/interfaces').length,0);
await csv();assert.equal(files.length,0);
""")

    def test_held_receipts_are_other_review_only_and_match_every_output(self):
        self.scene(r"""
setRows(1,['held_incomplete','held_incomplete','held_conflict','held_review']);
setRows(2,['held_conflict','held_incomplete','held_review']);
setRows(3,['held_empty','held_empty','held_review','empty','missing']);
await load();await tab();
const summary=data().split('ry-year-summary')[1].split('ry-year-foot')[0];
assert.equal((summary.match(/<th>/g)||[]).length,6);
assert.match(summary,/<th>其他待核<\/th>/);
for(const [feed,complete,empty,missing,review] of [
  ['SP 推广商品',356,1,1,8],['品牌活动',362,2,0,3],['搜索词',361,1,1,3]
]){
  const row=summary.split('<tr>').find(r=>r.includes('<b>'+feed+'</b>'));
  assert.ok(row.includes('<strong>'+complete+' / 365</strong>'),row);
  assert.ok(row.includes('</div></td><td>'+empty+'</td><td>'+missing+'</td><td>'+review+'</td>'),row);
}
const cases=[
 ['held_empty','空回包待核','空页已归档，尚未形成正式日报',2],
 ['held_incomplete','待核/字段不全','必要汇总字段未返回，原件保留，金额留空',3],
 ['held_conflict','待核/字段不全','活动与广告组汇总冲突，保留两份原件',2],
 ['held_review','补采待核','核对已留存的补采依据',3]
];
await click('annual-show','terms');
assert.match(list(),/2026-11-02 至 2026-11-03.*?空回包待核.*?2 天/);
assert.match(list(),/共 3 段/);
change('annual-feed','all');
change('annual-filter','held_incomplete');
assert.match(list(),/共 2 段/);
await click('annual-mode','days');
for(const [state,label,tip,n] of cases){
  change('annual-filter',state);
  assert.ok(list().includes('共 '+n+' 条'));
  assert.equal(list().split('</thead>')[1].split('>'+label+'</span></td><td>—</td><td>—</td><td>'+tip+'</td>').length-1,n);
}
change('annual-filter','missing');
assert.match(list(),/共 2 条/);
change('annual-filter','empty');
assert.match(list(),/共 4 条/);
await csv();
const lines=(await files[0].text()).trimEnd().split('\r\n');
assert.equal(lines.length,1461);
assert.ok(lines.every(line=>line.split('","').length===6));
for(const [,label,tip,n] of cases){
  assert.equal(lines.filter(line=>line.endsWith('","'+label+'","","","'+tip+'"')).length,n);
}
assert.equal(annualReads.length,1);
assert.deepEqual(requests.map(x=>x[0]),['sync','sync','audit/checks']);
""")

    def test_held_records_require_ad_feed_and_no_receipt_amounts_or_time(self):
        self.scene(r"""
await load();reply='fail';await tab();
for(const [feed,state,change] of [
 [0,'held_review'],[0,'held_empty'],[0,'held_incomplete'],[0,'held_conflict'],
 [1,'held_empty'],[2,'held_empty'],[3,'held_conflict'],[3,'held_incomplete'],
 [1,'held_incomplete',{rows:0}],[2,'held_conflict',{received_at:testTime}],
 [3,'held_empty',{rows:0}],[3,'held_review',{rows:11}],[1,'held_review',{received_at:testTime}]
]){
 reply=structuredClone(sample);
 reply.feeds[feed].days[2]={...receipt(2,state),...change};
 await click('annual-retry');
 assert.match(data(),/年度回执未能核实/,state+' / '+feed);
 assert.doesNotMatch(data(),/annual-export/);
 await csv();
}
assert.equal(files.length,0);
""")

    def test_load_sources_on_demand_ranges_daily_states_paging_and_unchanged_primary(self):
        self.scene(r"""
await load();await tab();
assert.match(data(),/分来源核验/);
assert.equal(sourceReads.length,0);
await click('annual-show','sp');
const primary=list();
await click('annual-sources');
assert.equal(sourceReads.length,1);
assert.equal(sourceReads[0].section,'reports');
assert.match(evidence(),/SP 推广商品日报/);
assert.match(evidence(),/OpenAPI 截至经营版本发布时间 2026-11-04 06:00:13/);
assert.match(evidence(),/空表或缺回执不能推断为零投放/);
assert.match(evidence(),/2026-11-02 至 2026-11-03.*?有回执.*?2 天/);
for(const name of ['有回执 2 天','明确空表 1 天','部分回执 1 天','仅盘中 1 天','仅提取件 1 天',
                   '未取得 355 天','核验冲突 1 天','未完成入库核验 1 天','本版范围外 1 天','不能核实 1 天'])
  assert.ok(evidence().includes(name),name);
assert.doesNotMatch(evidence(),/已收齐/);
await change('annual-source-feed','sd_19');
await change('annual-source-state','partial');
await click('annual-source-mode','days');
assert.match(evidence(),/<td>2026-11-01<\/td><td>部分回执<\/td>/);
assert.doesNotMatch(evidence(),/<td>有回执<\/td>/);
await change('annual-source-state','all');
assert.match(evidence(),/1 \/ 15/);
await click('annual-source-page','15');
assert.match(evidence(),/15 \/ 15/);
assert.match(evidence(),/2025-11-04/);
assert.equal(sourceReads.length,1);
await change('annual-source-section','settings');
await change('annual-source-feed','sp_53_target');
assert.match(evidence(),/SP 否定商品/);
assert.match(evidence(),/配置及清单按接收日记录/);
assert.deepEqual(sourceReads.map(r=>r.section),['reports','settings']);
assert.equal(annualReads.length,1);assert.equal(list(),primary);
await click('annual-source-close');assert.equal(evidence(),'');
await click('annual-source-export');assert.equal(files.length,0);
await csv();assert.equal(files.length,1);
assert.equal((await files[0].text()).trimEnd().split('\r\n').length,1461);
assert.deepEqual(requests.map(r=>r[0]),['sync','sync','audit/checks']);
""")

    def test_timing_dst_inventory_unknown_and_category_wide_download(self):
        self.scene(r"""
await load();await tab();await click('annual-sources');await change('annual-source-section','timing');
assert.match(evidence(),/分时按核验时间 2026-11-04 09:00:00 美西/);
assert.match(evidence(),/FBA 库存/);
assert.match(evidence(),/<td>2026-11-01<\/td><td>部分回执<\/td><td>1 天<\/td><td>25<\/td><td>23<\/td><td>2<\/td>/);
await click('annual-source-mode','days');
assert.match(evidence(),/<td>2026-11-03<\/td><td>不能核实<\/td><td>24<\/td><td>—<\/td><td>—<\/td>/);
assert.match(evidence(),/<td>2026-11-02<\/td><td>未取得<\/td><td>24<\/td><td>0<\/td><td>24<\/td>/);
await change('annual-source-feed','inventory');
assert.match(evidence(),/部分观测 1 天/);assert.match(evidence(),/不能核实 364 天/);
assert.doesNotMatch(evidence(),/应有小时|缺失小时/);
await change('annual-source-state','partial');
await click('annual-source-export');
const lines=(await files[0].text()).trimEnd().split('\r\n');
assert.equal(lines.length,731);assert.ok(lines.every(line=>line.split('","').length===11));
assert.match(downloads[0][1],/分来源核验-分时与库存-2025-11-04至2026-11-03-版本304\.csv/);
assert.match(lines[1],/"分时配置","ALL","","不能核实","24","",""/);
assert.match(lines[2],/"FBA 库存","ALL","","不能核实","","",""/);
assert.ok(lines.some(line=>line.includes('"2026-03-08"')&&line.includes('"有回执","23","23","0"')));
assert.ok(lines.some(line=>line.includes('"部分回执","25","23","2"')));
assert.ok(lines.some(line=>line.includes('"FBA 库存","ALL","","部分观测"')));
assert.equal(sourceReads.length,2);
""")

    def test_reject_scope_injection_wrong_feed_invalid_dst_or_counter_before_export(self):
        self.scene(r"""
await load();await tab();sourceReply='fail';await click('annual-sources');
assert.match(evidence(),/暂时无法核实/);assert.doesNotMatch(evidence(),/private/);
for(const edit of [
 x=>x.store_id='wrong',x=>x.stage='verified',x=>x.release_id++,
 x=>x.timezone='UTC',x=>x.day_count--,x=>x.section='settings',x=>x.first=day(365),x=>x.last=day(1),
 x=>x.checked_at='2026-11-04T09:00:00-07:00',x=>x.product_published_at=testTime,
 x=>x.checked_at=testTime,x=>x.feeds.pop(),x=>x.feeds[0].key='sd_6',x=>x.feeds[0].key='sp_6" onclick="foo',
 x=>x.feeds[0].label='SB 投放',x=>x.feeds[0].label='=TEST("text")',x=>x.feeds[0].key='sp_6_unknown',
 x=>x.feeds[0].label='<img>',x=>x.feeds[0].endpoint_id=67,x=>x.feeds[0].channel='ALL',
 x=>x.feeds[0].days.pop(),x=>x.feeds[0].days[0].day=day(1),x=>x.feeds[0].days[2].state='ready',
 x=>x.feeds[0].days[0].verified_hours=0,x=>x.feeds[1]=x.feeds[0]
]){
 sourceReply=sourceData('reports');edit(sourceReply);await click('annual-source-retry');
 assert.match(evidence(),/暂时无法核实/,String(edit));await click('annual-source-export');
}
for(const edit of [
 x=>x.feeds.pop(),x=>x.feeds[0].endpoint_id=1,x=>x.feeds[1].channel='SP',
 x=>x.feeds[0].days[0].verified_hours=0,x=>x.feeds[0].days[2].expected_hours=24,
 x=>x.feeds[0].days[2].verified_hours=24,x=>x.feeds[0].days[2].state='captured',
 x=>x.feeds[0].days[1].state='partial',x=>x.feeds[0].days[10].missing_hours=null
]){
 sourceReply=sourceData('timing');edit(sourceReply);await change('annual-source-section','timing');
 assert.match(evidence(),/暂时无法核实/,String(edit));await click('annual-source-export');
}
assert.equal(files.length,0);
sourceReply=sourceData('settings');sourceReply.feeds[0].label='SP "测试"';
await change('annual-source-section','settings');await click('annual-source-export');
const settingsFile=await files[0].text();
assert.ok(settingsFile.includes('"SP ""测试""'+'"'));
assert.equal(settingsFile.trimEnd().split('\r\n').length,1+365*14);
assert.equal(annualReads.length,1);
""")

    def test_stale_source_replies_cannot_cross_section_view_or_publication(self):
        self.scene(r"""
await load();await tab();
let done;
const later=()=>{sourceReply=new Promise(r=>done=r);return click('annual-sources');};
const slow=later();await flush();const first=sourceReads.at(-1);
sourceReply=sourceData('settings');await change('annual-source-section','settings');
assert.ok(first.signal.aborted);const good=evidence();done(sourceData('reports'));await slow;
assert.equal(evidence(),good);assert.match(good,/SP 否定关键词/);
const switched=later();await flush();const old=sourceReads.at(-1);
const previous=sourceData('reports');
pinned=snapshots(305);reply=model(305);await load();
assert.ok(old.signal.aborted);done(previous);await switched;
assert.match(data(),/版本 #305/);await click('annual-source-export');assert.equal(files.length,0);
const departed=later();await flush();screen='overview';
window['pilot-v6-context']({detail:window.PilotV5.releaseContext()});
assert.ok(sourceReads.at(-1).signal.aborted);done(sourceData('reports'));await departed;
await click('annual-source-export');assert.equal(files.length,0);
""")

    def test_direct_link_uses_pinned_year_and_ignores_live_dates(self):
        self.scene(r"""
live=snapshots(409,{end_date:'2026-12-02',server_today:'2026-12-02',last_closed:'2026-12-01'});
await load();
assert.equal(annualReads.length,1);assert.deepEqual(requests.map(x=>x[0]),['sync','sync']);
assert.match(data(),/2025-11-04 至 2026-11-03/);
assert.match(data(),/商品表现按版本 #304/);
await click('tab','checks');assert.equal(query(),null);
pinned={...pinned,last_closed:null};
await load();await tab();
assert.match(nodes['ry-table'].textContent,/本版没有已结束/);
assert.equal(annualReads.length,1);
""", query="?view=sync&panel=annual&preset=7d")

    def test_export_all_dates_even_when_filtered_only_six_columns_bom_and_safe_filename(self):
        self.scene(r"""
sample.feeds[0].days[0].private='=HYPERLINK("diagnostic")';
sample.feeds[1].name='@PAYLOAD';sample.notes='<private>';
await load();await tab();await click('annual-show','sp');change('annual-filter','empty');await csv();
assert.deepEqual(downloads,[['blob:annual-1','年度覆盖-2025-11-04至2026-11-03-版本304.csv']]);
const bytes=Buffer.from(await files[0].arrayBuffer());
assert.equal(bytes.subarray(0,3).toString('hex'),'efbbbf');
const text=bytes.subarray(3).toString('utf8');
assert.doesNotMatch(text,/HYPERLINK|PAYLOAD|diagnostic|private|TEST-US|profile|<script>/);
const lines=text.trimEnd().split('\r\n');
assert.equal(lines.length,1461);
assert.equal(lines[0],'"日期","报表","状态","行数","接收时间（美西）","补采建议"');
assert.ok(lines.every(line=>line.split('","').length===6));
assert.match(lines[1],/^"2026-11-03","商品表现","已核入库","38","2026-11-04 06:00:12-08:00"/);
assert.match(lines[2],/^"2026-11-03","SP 推广商品","未取得","",""/);
assert.match(lines[4],/^"2026-11-03","搜索词","明确空表","0"/);
assert.match(lines.at(-1),/^"2025-11-04","搜索词"/);
assert.equal(annualReads.length,1);
""")

    def test_wrong_version_scope_count_dates_receipts_and_formula_payload_fail_closed(self):
        self.scene(r"""
await load();reply='fail';await tab();
assert.match(data(),/年度回执未能核实/);assert.doesNotMatch(data(),/SECRET|导出全年/);
const corrupt=[
 d=>d.store_id='wrong',d=>d.stage='verified',d=>d.release_id++,d=>d.timezone='UTC',
 d=>d.expected=366,d=>d.first=day(365),d=>d.last=day(1),
 d=>d.feeds.pop(),d=>d.feeds[2].key='sp',d=>d.feeds[0].key='=HYPERLINK("x")',
 d=>d.checked_at='2026-11-04T00:30:10-07:00',d=>d.checked_at='2026-11-04T00:30:10-08:00',
 d=>d.feeds[0].days.pop(),d=>d.feeds[0].days.reverse(),d=>d.feeds[0].days[0].day=day(1),
 d=>d.feeds[0].days[0].rows=0,d=>d.feeds[0].days[0].rows='=cmd',d=>d.feeds[0].days[0].state='@cmd',
 d=>d.feeds[0].days[0].received_at=day(0)+'T12:30:00-08:00',d=>d.feeds[0].days[0].received_at=null,
 d=>d.feeds[1].days[0].rows=0,d=>d.feeds[1].days[1].received_at=testTime,
 d=>d.feeds[1].days[8].received_at=testTime,d=>d.feeds[1].days[9].rows=1,
 d=>d.feeds[1].days[6].rows=-3,d=>d.feeds[2].days[2].received_at='2026-10-01T12:15:45-07:00'
];
for(const op of corrupt){
  reply=structuredClone(sample);op(reply);await click('annual-retry');
  assert.match(data(),/年度回执未能核实/,String(op));
  assert.doesNotMatch(data(),/annual-export|cmd|365 个美西业务日/);await csv();
}
assert.equal(files.length,0);
reply=sample;await click('annual-retry');assert.match(data(),/导出全年逐日 CSV/);
""")

    def test_late_results_do_not_replace_a_new_tab_different_release_or_departed_screen(self):
        self.scene(r"""
await load();
let done;
const later=()=>{reply=new Promise(r=>{done=r;});return tab();};
const slow=later();await flush();
assert.match(data(),/正在核对 365 天/);
await click('tab','checks');
assert.ok(annualReads.at(-1).signal.aborted);
const old=data();done(sample);await slow;assert.equal(data(),old);
const switching=later();await flush();
const oldPin=annualReads.at(-1);
pinned=snapshots(305);reply=model(305);await load();
assert.ok(oldPin.signal.aborted);done(sample);await switching;
assert.match(data(),/商品表现按版本 #305/);assert.doesNotMatch(data(),/版本 #304/);
const leaving=later();await flush();
screen='overview';
window['pilot-v6-context']({detail:window.PilotV5.releaseContext()});
assert.ok(annualReads.at(-1).signal.aborted);
done(model(305));await leaving;
assert.doesNotMatch(data(),/导出全年/);
await csv();assert.equal(files.length,0);
""")
