"""Offline tests for the actual PC receipt timeline. No browser, database or provider."""
from pathlib import Path
import shutil
import subprocess
import unittest


ASSETS = Path(__file__).resolve().parents[1] / "static" / "v6"
HEADER = r"""
const assert=require('node:assert/strict');
const window={};
class Element {
  constructor(tag) {this.tag=tag;this.attrs={};this.children=[];this.value='';this.parent=null;}
  get isConnected() {return this.root || !!this.parent?.isConnected}
  setAttribute(k,v){this.attrs[k]=String(v)}
  removeAttribute(k){delete this.attrs[k]}
  append(...args){
    for(const n of args){
      if(n instanceof Element){
        if(n.parent)n.parent.children=n.parent.children.filter(x=>x!==n);
        n.parent=this;
      }
      this.children.push(n);
    }
  }
  replaceChildren(...args) {
    this.children.forEach(n=>{if(n instanceof Element)n.parent=null;});
    this.children=[];
    this.append(...args);
  }
  get textContent(){return this.children.map(n=>typeof n==='string'?n:n.textContent).join(' ')}
  set textContent(value){this.replaceChildren(value)}
  querySelectorAll(selector) {
    assert.equal(selector,'[data-exec="select-group"]');
    return this.all('select-group');
  }
  all(k){return [this.attrs['data-exec']===k ? [this] : [],
          ...this.children.filter(n=>n instanceof Element).map(n=>n.all(k))].flat();}
  set innerHTML(x){throw Error('unexpected HTML from receipt')}
}
const document={createElement:tag=>new Element(tag)};
const host=document.createElement('div');host.root=true;
const at=k=>host.all(k)[0];
const text=()=>host.textContent;
const set=(k,v)=>{const el=at(k);el.value=v;return (el.oninput||el.onchange)()};
const press=k=>{const b=at(k);assert.ok(!b.disabled);return b.onclick()};
const events=()=>host.all('event').map(x=>x.textContent);
const eventIds=()=>events().map(s=>s.match(/event-(\d+)/)[1]);
const d='2026-12-14', prev='2026-12-13';
const c='1234567891234567891', sibling='1234567891234567892', g='12345678912345678';
const meta={store_id:'GOTONOVO-US',release_id:137,stage:'preview',source:'lingxing-mcp',
  independent_snapshot:true,historical_metrics:false,timezone:'America/Los_Angeles',
  after_release:true,truncated:false,observed_at:d+'T17:00:30-08:00',status:'ready',
  first_day:prev,last_day:d};
const event=(n,fields={})=>({
  event_id:'event-'+n,day:d,local_time:d+' 06:05:'+String(n%60).padStart(2,'0'),
  kind:'budget',object_type:'campaign',ad_type:'SP',source:'分时策略',campaign_id:c,campaign_name:'海盐',
  group_id:null,group_name:null,before:'8.80',after:'1',changed:true,success:true,
  page:2,row:n+1,received_at:d+'T17:00:20-08:00',target_label:null,match_type:null,...fields
});
const bid=(n,fields={})=>event(n,{kind:'bid',object_type:'keyword',source:'网页操作',group_id:g,
 group_name:'短语组',before:'1.8',after:'2.0',match_type:'词组匹配',target_label:'<img src=x>',...fields});
const base=[event(1),bid(2),event(3,{day:prev,local_time:prev+' 20:33:05',before:'1.00',changed:false}),
 event(4,{campaign_id:sibling,campaign_name:'森林',ad_type:'SB'}),
 bid(5,{group_id:'126',group_name:'另一组',before:null,changed:null}),
 bid(6,{group_id:'126',group_name:'另一组',success:false,changed:null})];
const payload=(items=base,extra={})=>({...meta,items,total:items.length,...extra});
const period={start_date:prev,end_date:d};
const operation=(n,extra={})=>({
  ...bid(n),event_id:n.toString(16).padStart(64,'0'),time_ambiguous:false,object_type:'negative_keyword',
  object_id:'17356872730015496',target_label:'bathroom faucet',match_type:'否定词组',page:1+Math.floor(n/100),row:1+n%100,
  shared_event:false,categories:['negative'],fields:[{label:'否定关键词',before:null,after:'bathroom faucet',changed:null}],
  omitted_fields:0,...extra
});
const supplement=(items,patch={})=>({days:[d],intraday_days:[d],observed_at:meta.observed_at,
  total:items.length,truncated:false,items,...patch});
const ops=()=>host.all('ops-event').map(x=>x.textContent);
const scopedDay=day=>({start_date:day,end_date:day,ad_type:'SP',campaign_id:c,group_id:g});
const observation=(at,patch={})=>({observed_at:at,phase:'hour',page:1,row:9,is_open_hour:false,
  campaign_state:'enabled',serving_status:'CAMPAIGN_STATUS_ENABLED',daily_budget:'22.50',base_budget:'21.25',
  placements:{top:'15',product:null,rest:'0',business:'3.5'},
  templates:[{name:'工作日',status:1,template_type:2,start_date:'2026-12-01 00:00:00',
    end_date:'2026-12-31 23:59:59',timezone:'America/Los_Angeles',base_budget:'21.25'}],...patch});
const timing=(day=d,patch={})=>({day,timezone:meta.timezone,ad_type:'SP',campaign_id:c,group_id:g,
  basis:'campaign_snapshot',status:'partial',expected_hours:17,covered_hours:3,observed_hours:1,
  observations:[observation(day+'T11:03:21-08:00'),observation(day+'T17:03:11-08:00',
    {phase:'refresh',is_open_hour:true,daily_budget:null,budget:'0.00',budget_type:'daily',
     serving_status:'CAMPAIGN_OUT_OF_BUDGET',placements:{top:'0',product:'-5',rest:null,business:'3.50'}})],...patch});
const calls=[];
const open=(response=payload(),initial={},extra={})=>window.PilotExecution.mount(host,{
 store:meta.store_id,release:meta.release_id,stage:meta.stage,current:()=>true,
 request:async (path,args)=>{calls.push([path,args]);return response},...extra
},initial);
"""


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class OperationTimeline(unittest.TestCase):
    def run_js(self, body):
        script = HEADER + (ASSETS / "execution.js").read_text(encoding="utf8")
        script += "\n(async()=>{\n" + body + "\n})().catch(e=>{console.error(e);process.exitCode=1});"
        result = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf8", timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_single_day_has_no_duplicate_date_control(self):
        self.run_js(r"""
await open(payload([event(1),bid(2)],{first_day:d,last_day:d,start_date:d,end_date:d}));
assert.equal(at('day'),undefined);
assert.equal(events().length,2);
assert.ok(at('group'));
""")

    def test_scope_validation_and_failed_or_truncated_receipts(self):
        self.run_js(r"""
await open(payload(base,{release_id:138}));
assert.ok(text().includes('已停止显示'));assert.equal(events().length,0);
for(const override of [{store_id:'other'}, {timezone:'UTC'}, {stage:'verified'},
  {independent_snapshot:false},{historical_metrics:true},{total:1},{start_date:'2026-12-14'}]){
  await open(payload(base,override));assert.ok(text().includes('已停止显示'));assert.equal(events().length,0);
}
for(const bad of [[event(1),event(1)],[event(2,{campaign_id:1234})],[event(3,{before:'1e30'})],
  [event(4,{local_time:d+' 24:56:00'})],[event(1,{day:prev})]]){
  await open(payload(bad));assert.ok(text().includes('已停止显示'));assert.equal(events().length,0);
}
await open(payload(base,{status:'partial',truncated:true,total:1032}));
assert.ok(text().includes('6 / 1,032 条'));assert.equal(events().length,6);
await open(payload([],{status:'unavailable',reason:'invalid_execution_receipt'}));
assert.ok(text().includes('完整性核验'));assert.equal(events().length,0);
await open(payload([],{status:'unavailable',reason:'missing_execution_receipts'}));
assert.ok(text().includes('尚未取得'));assert.ok(!text().includes('执行成功'));
await open(payload([],{first_day:null,last_day:null,start_date:d,end_date:d}));
assert.ok(text().includes(d));assert.ok(text().includes('没有可展示'));assert.ok(!at('summary'));
""")

    def test_precise_money_time_evidence_and_non_numeric_status(self):
        self.run_js(r"""
await open(payload([bid(2,{before:'9007199254740993.005',after:'2.345'}),...base.slice(2)]));
assert.ok(text().includes('$9,007,199,254,740,993.01'));assert.ok(text().includes('$2.35'));
assert.ok(text().includes('9007199254740993.005'));assert.ok(text().includes('06:05:02'));
assert.ok(text().includes('20:33:05'));assert.ok(text().includes('17:00:20'));
assert.ok(text().includes('版本发布后采集'));assert.ok(text().includes('实际 CPC'));
assert.ok(text().includes('词组匹配'));assert.ok(text().includes('<img src=x>'));
assert.equal(at('evidence').tag,'summary');assert.equal(at('event').tag,'details');
set('change','failed');assert.deepEqual(eventIds(),['6']);assert.ok(at('summary').textContent.includes('失败 1'));
set('change','unknown');assert.deepEqual(eventIds(),['5']);assert.ok(text().includes('未返回'));
set('change','same');assert.deepEqual(eventIds(),['3']);assert.ok(text().includes('金额未变'));
""")

    def test_all_local_filters_order_and_exact_numeric_ids(self):
        self.run_js(r"""
await open();
assert.deepEqual(eventIds(),['6','5','4','2','1','3']);
set('order','asc');assert.deepEqual(eventIds(),['3','1','2','4','5','6']);
set('day',d);set('campaign',c);set('source','网页操作');set('change','changed');
assert.deepEqual(eventIds(),['2']);set('kind','budget');assert.equal(events().length,0);
assert.ok(text().includes('没有匹配记录'));press('reset');
set('campaign','森林');assert.deepEqual(eventIds(),['4']);set('ad-type','SP');assert.equal(events().length,0);
press('reset');set('campaign',sibling);assert.deepEqual(eventIds(),['4']);
press('reset');set('campaign',c.slice(0,-1));assert.equal(events().length,0);
press('reset');set('ad-type','SB');assert.deepEqual(eventIds(),['4']);
assert.deepEqual(calls,[['ads/execution-evidence',{}]]);
""")

    def test_target_expression_default_bid_and_unknown_result_remain_distinct(self):
        self.run_js(r"""
const target='7999199922220043391';
const fold='2026-11-01';
const auto=bid(1,{object_type:'auto_target',object_id:target,target_label:'紧密匹配',
  before:null,before_basis:'group_default',changed:null,match_type:null,
  day:fold,local_time:fold+' 01:05:01',time_ambiguous:true});
const product=bid(2,{object_type:'product_target',object_id:null,target_label:'asin="B0DMNL6PGS"',
  success:null,changed:null,match_type:null,after:null,after_basis:'group_default'});
const lost=bid(3,{object_id:'271',before:null,after:null,changed:null,success:false});
const keyword=bid(4,{object_id:'9123456789012345678',source:'分时策略',time_ambiguous:false});
await open(payload([auto,product,lost,keyword],{first_day:fold}));
assert.equal(events().length,4);
assert.match(at('summary').textContent,/4 条.*失败 1.*结果待核 1.*出价执行成功 2 条.*变更 1.*待核 1.*分时策略执行成功 1 条/);
set('change','unknown');assert.deepEqual(eventIds(),['1']);
assert.match(at('evidence').textContent,/01:05:01.*时刻待核.*自动投放.*紧密匹配.*广告组默认竞价.*变动待核/);
assert.ok(events()[0].includes(target));assert.match(events()[0],/夏令时.*出现两次/);
assert.doesNotMatch(events()[0],/未返回|执行失败|其他对象|加价|降价/);
set('change','pending');assert.deepEqual(eventIds(),['2']);
assert.match(at('evidence').textContent,/商品投放.*asin="B0DMNL6PGS".*广告组默认竞价.*结果待核/);
assert.doesNotMatch(events()[0],/未返回|失败|其他对象|已变更|时刻待核|null/);
set('change','failed');assert.deepEqual(eventIds(),['3']);assert.match(events()[0],/未返回.*未返回/);
assert.doesNotMatch(events()[0],/广告组默认竞价|\$0\.00/);
set('change','changed');assert.deepEqual(eventIds(),['4']);
assert.match(events()[0],/关键词.*对象 ID 9123456789012345678/);
for (const bad of [bid(1,{object_id:123}),bid(2,{time_ambiguous:'false'}),bid(3,{success:null}),
  bid(4,{success:false,changed:false}),bid(5,{before_basis:'group_default'}),
  bid(6,{after:null,changed:null,after_basis:'fallback'}),bid(7,{before:null}),
  event(8,{after_basis:'group_default',after:null,changed:null}),event(9,{group_id:g})]) {
    await open(payload([bad]));assert.ok(at('retry'));assert.equal(events().length,0);
}
""")

    def test_campaign_bid_is_not_a_budget_or_a_group_bid(self):
        self.run_js(r"""
const scope={campaign_id:c,group_id:g,ad_type:'SP'};
const campaignBid=event(7,{kind:'bid',object_id:c});
const rows=[event(1),bid(2),campaignBid,bid(3,{group_id:'99'}),event(4,{campaign_id:sibling,kind:'bid'}),
  event(5,{ad_type:'SB',kind:'bid'})];
await open(payload(rows),scope);
assert.deepEqual(eventIds(),['7','2','1']);
assert.match(events()[0],/所属活动出价.*活动级出价/);
assert.doesNotMatch(events()[0],/共享预算|广告组 ID/);
assert.match(at('summary').textContent,/3 条.*预算执行成功 1 条.*出价执行成功 2 条/);
set('level','group');assert.deepEqual(eventIds(),['2']);
set('level','both');set('kind','bid');assert.deepEqual(eventIds(),['7','2']);
await open(payload([campaignBid]),scope);assert.deepEqual(eventIds(),['7']);
set('level','group');assert.equal(events().length,0);
await open(payload(rows));set('group',g);assert.deepEqual(eventIds(),['7','2','1']);
set('level','group');assert.deepEqual(eventIds(),['2']);
""")

    def test_group_browser_keeps_scope_across_sources_and_rejects_late_replies(self):
        self.run_js(r"""
const profile='11111',second='9988';
const group={profile_id:profile,ad_type:'SP',campaign_id:c,ad_group_id:g,name:'词组',campaign_name:'活动'};
const scoped={profile_id:profile,ad_type:'SP',campaign_id:c,group_id:g};
let hold=false,resume,corrupt='';
const toolbar=document.createElement('div'),caption=document.createElement('span');
const opts={store:meta.store_id,release:meta.release_id,stage:meta.stage,start:prev,end:d,today:d,
  current:()=>true,toolbar,caption,openTerms:()=>{},request:async(path,q)=>{
    calls.push([path,q]);
    if(path==='ads/groups')return {meta:{...q,level:'groups'},page:1,page_size:20,total:2,
      items:[group,{...group,name:'另一组',ad_group_id:second}]};
    const dates=[prev,d].filter(day=>day>=q.start_date&&day<=q.end_date);
    if(path==='ads/timeline'){
      const items=q.end_date===prev?[]:[{day:d,event_id:'raw-op',batch_id:'op',level:'group',
        occurred_at:d+'T12:00:00-08:00',action_type:'STATE_TOGGLE',object_type:'AD_GROUP',object_id:q.ad_group_id}];
      return {...q,timezone:meta.timezone,currency:'USD',status:items.length?'partial':'unavailable',
        evidence_id:'a'.repeat(64),total:items.length,items,
        coverage:dates.map(day=>({day,required:7,available:Number(day===d)}))};
    }
    assert.equal(path,'ads/execution-evidence');
    if(hold)await new Promise(yes=>{resume=yes});
    const day=q.end_date,at={day,local_time:day+' 03:04:05'};
    const {profile_id,...scope}=q;
    const operations=supplement([operation(11,{...at,group_id:q.group_id}),
      operation(12,{...at,object_type:'campaign',group_id:null,group_name:null,object_id:c,
        match_type:null,target_label:null,categories:['placement'],fields:[]})],
        {days:[day],intraday_days:day===d?[day]:[]});
    return payload([bid(day===d?7:9,{...at,group_id:corrupt==='sibling'?second:q.group_id}),
      event(6,{...at,kind:'bid'}),event(5,at)],{...scope,first_day:day,last_day:day,operations,
      end_date:corrupt==='range'?d:q.end_date});
  }};
await window.PilotExecution.review(host,opts);
assert.ok(at('log-row'));assert.equal(at('group-execution').textContent,'本组预算与出价');
assert.equal(calls.filter(([k])=>k.endsWith('execution-evidence')).length,0);
await set('log-day',prev);assert.ok(!at('log-row'));assert.ok(at('group-execution'));
await set('log-level','group');await press('group-execution');
assert.deepEqual(calls.at(-1),['ads/execution-evidence',{...scoped,start_date:prev,end_date:prev}]);
assert.deepEqual(eventIds(),['9']);assert.ok(!at('level'));assert.ok(!at('day'));
assert.equal(ops().length,1);assert.match(ops()[0],/否定词组/);
assert.equal(at('log-action').hidden,true);assert.ok(!at('log-coverage'));
const reads=calls.length;
await set('log-level','both');assert.deepEqual(eventIds(),['5','6','9']);assert.equal(calls.length,reads);
assert.equal(ops().length,2);assert.match(ops()[1],/所属活动的操作/);
await press('group-execution');assert.equal(calls.at(-1)[0],'ads/timeline');
assert.equal(calls.at(-1)[1].start_date,prev);assert.equal(calls.at(-1)[1].end_date,prev);
assert.equal(at('log-action').hidden,false);assert.equal(events().length,0);
corrupt='range';await press('group-execution');assert.ok(at('retry'));assert.equal(events().length,0);
corrupt='sibling';await press('retry');assert.ok(at('retry'));assert.equal(events().length,0);
corrupt='';await press('retry');assert.deepEqual(eventIds(),['5','6','9']);
await press('whole-span');assert.deepEqual(calls.at(-1)[1],{...scoped,start_date:prev,end_date:d});
hold=true;
const first=set('log-day',prev);hold=false;
await set('log-day',d);resume();await first;
assert.deepEqual(eventIds(),['5','6','7']);
assert.equal(ops().length,2);assert.ok(ops().every(s=>s.includes(d)&&!s.includes(prev)));
hold=true;
const old=set('log-day',prev);hold=false;
await host.all('select-group')[1].onclick();resume();await old;
assert.ok(at('log-row'));assert.equal(events().length,0);assert.equal(ops().length,0);
assert.equal(calls.at(-1)[1].ad_group_id,second);
await press('group-execution');assert.equal(calls.at(-1)[1].group_id,second);
hold=true;
const pending=set('log-day',d);hold=false;
await press('group-execution');resume();await pending;
assert.ok(at('log-row'));assert.equal(events().length,0);assert.ok(!at('retry'));
""")

    def test_group_context_keeps_shared_budget_and_resolves_membership_before_filters(self):
        self.run_js(r"""
await open();set('group','短语组');
assert.deepEqual(eventIds(),['2','1','3']);assert.ok(text().includes('共享预算'));
set('day',prev);set('kind','budget');assert.deepEqual(eventIds(),['3']);
press('reset');set('group',g);assert.deepEqual(eventIds(),['2','1','3']);
set('group','98765');assert.equal(events().length,0);
press('reset');set('kind','bid');set('change','changed');press('only-group');
assert.deepEqual(eventIds(),['2','1','3']);
assert.equal(at('group').value,g);assert.equal(at('campaign').value,c);
press('only-campaign');assert.deepEqual(eventIds(),['6','5','2','1','3']);
assert.equal(calls.length,1);
""")

    def test_external_scope_is_fixed_even_when_no_bid_was_observed_in_the_group(self):
        self.run_js(r"""
const scope={campaign_id:c,group_id:g,ad_type:'SP'};
await open(payload(base,scope),scope);
assert.ok(text().includes('限定范围'));assert.ok(text().includes(g));
assert.deepEqual(eventIds(),['2','1','3']);assert.ok(!at('only-campaign'));assert.ok(!at('group'));
set('kind','bid');assert.deepEqual(eventIds(),['2']);press('reset');
assert.deepEqual(eventIds(),['2','1','3']);
await open(payload([event(1),event(4,{campaign_id:sibling})]),scope);
assert.deepEqual(eventIds(),['1']);assert.ok(text().includes('共享预算'));
await open(payload([bid(1,{group_id:'999'})]),scope);
assert.equal(events().length,0);assert.ok(text().includes('仅展示已归档'));
await open(payload(base,{campaign_id:sibling}),scope);
assert.ok(text().includes('已停止显示'));
await open(payload(),{campaign_id:123});assert.equal(events().length,0);assert.equal(calls.length,4);
""")

    def test_operations_are_independent_searchable_and_count_each_id_only_once(self):
        self.run_js(r"""
const primary=Array.from({length:4},(_,i)=>bid(i+1,{event_id:operation(i+1).event_id}));
const items=Array.from({length:123},(_,i)=>{
  const shared=i<4;
  if(i<77)return operation(i+1,{shared_event:shared,categories:shared?['negative','bid']:['negative']});
  return operation(i+1,{object_type:'ad_group',object_id:g,categories:['state'],target_label:'开关广告组',match_type:null,
    fields:[{label:'状态',before:'enabled',after:'paused',changed:true}]});
});
await open(payload(primary,{...period,first_day:d,operations:supplement(items)}),period);
assert.equal(at('operations').tag,'details');assert.equal(at('operations-toggle').tag,'summary');
assert.match(at('operations-toggle').textContent,/启停、否定与广告位.*已核 1 \/ 2 天.*其中 1 天仅盘中.*123 条.*4 条也见/);
assert.match(text(),/部分日期取得补充回执/);
assert.match(at('summary').textContent,/筛选结果 4 条/);
assert.equal(ops().length,25);assert.equal(events().length,4);
assert.match(ops()[0],/仅盘中.*否定.*否定词组.*同一操作.*17356872730015496/);
assert.match(ops()[0],/原值\s+未返回.*后值\s+bathroom faucet.*变动待核.*美西接收.*原包第\s+1\s+页第\s+2\s+行/);
assert.doesNotMatch(ops()[0],/新增|前后值不同/);
set('ops-kind','negative');assert.match(at('ops-count').textContent,/77 条/);
press('ops-next');press('ops-next');press('ops-next');assert.equal(ops().length,2);assert.ok(at('ops-next').disabled);
set('ops-kind','bid');assert.equal(ops().length,4);assert.equal(events().length,4);
set('ops-search','BaThRoOm');assert.equal(ops().length,4);
set('ops-search','海盐');assert.equal(ops().length,4);
set('ops-search',g);assert.equal(ops().length,4);
set('ops-search',c);assert.equal(ops().length,4);
set('ops-search','17356872730015496');assert.equal(ops().length,4);
set('ops-search','1735687273001549');assert.equal(ops().length,0);assert.equal(events().length,4);
press('ops-reset');set('ops-kind','state');assert.match(at('ops-count').textContent,/46 条/);
assert.match(ops()[0],/前后值不同/);
set('day',prev);assert.equal(ops().length,0);assert.match(at('ops-count').textContent,/当日未取得补充回执/);
assert.equal(events().length,0);set('day',d);assert.equal(events().length,4);
set('campaign',sibling);assert.equal(ops().length+events().length,0);
press('reset');set('group',g);assert.equal(ops().length,25);
assert.equal(calls.length,1);
""")

    def test_confirmed_filter_is_per_field_not_per_operation(self):
        self.run_js(r"""
const f=(label,before,after,changed)=>({label,before,after,changed});
const items=[
  operation(1,{categories:['negative','state'],fields:[f('状态',null,'启用',null)]}),
  operation(2,{categories:['negative','state'],match_type:'否定精准',fields:[f('状态','启用','归档',true)]}),
  operation(3,{categories:['placement','budget'],fields:[f('每日预算','60','70',true),f('SPV视频','0%','0%',false)]}),
  operation(4,{categories:['placement','state'],fields:[f('状态','启用','暂停',true),f('商品页面','30%','40%',true)]}),
  operation(5,{categories:['placement'],fields:[f('商品页面','50%',null,null)]})];
await open(payload([],{...period,status:'no_record',first_day:null,last_day:null,operations:supplement(items)}),period);
set('ops-kind','state_changed');assert.equal(ops().length,2);
set('ops-kind','placement');assert.equal(ops().length,3);
set('ops-kind','placement_changed');assert.equal(ops().length,1);
assert.match(at('ops-evidence').textContent,/商品页面.*30%.*40%/);
set('ops-kind','negative_phrase');assert.equal(ops().length,1);
set('ops-kind','negative_exact');assert.equal(ops().length,1);
assert.equal(calls.length,1);
""")

    def test_supplement_keeps_its_dates_and_level_without_any_bid_receipts(self):
        self.run_js(r"""
const scope={...period,ad_type:'SP',campaign_id:c,group_id:g};
const prior=operation(2,{day:prev,local_time:prev+' 11:00:00',object_type:'campaign',group_id:null,group_name:null,
  object_id:c,target_label:null,match_type:null,categories:['placement'],fields:[
    {label:'搜索结果顶部（首页）',before:'0',after:null,changed:null}],omitted_fields:2});
const operations=supplement([prior,operation(1,{success:null})],{days:[prev,d]});
const unavailable={...scope,first_day:null,last_day:null,status:'unavailable',reason:'missing_execution_receipts',
  observed_at:null,after_release:null,operations};
await open(payload([],unavailable),scope);
assert.match(text(),/尚未取得领星预算与出价回执/);assert.ok(at('retry'));assert.equal(at('summary'),undefined);
assert.equal(ops().length,2);assert.match(ops()[0],/活动级.*原值\s+0.*后值\s+未返回.*2.*字段未展开/);
assert.match(ops()[1],/结果待核/);
set('level','group');assert.equal(ops().length,1);assert.doesNotMatch(ops()[0],/活动级/);
set('level','both');set('ops-kind','placement');assert.equal(ops().length,1);
assert.equal(calls.length,1);
await open(payload([],{...scope,status:'no_record',first_day:null,last_day:null,
  operations:supplement([],{days:[prev],intraday_days:undefined})}),scope);
assert.ok(at('operations'));assert.match(text(),/缺少记录不能证明没有操作/);
assert.doesNotMatch(at('operations').textContent,/仅盘中|共 0 条/);
await open(payload([bid(3)],{...scope,first_day:d,operations:supplement([prior],{days:[prev],
  intraday_days:[],total:99,truncated:true})}),scope);
assert.equal(ops().length,1);assert.match(at('operations').textContent,/仅载入 1 \/ 99 条/);
set('day',prev);assert.equal(events().length,0);assert.equal(ops().length,1);
await open(payload([],{...unavailable,reason:'outside_profile'}),scope);
assert.ok(!at('operations'));assert.equal(ops().length,0);
""")

    def test_bad_supplement_isolated_from_the_verified_bid_feed(self):
        self.run_js(r"""
const scope={...period,ad_type:'SP',campaign_id:c,group_id:g};
const valid=operation(1),show=delta=>open(payload([bid(2)],{...scope,...delta}),scope);
for(const patch of [{campaign_id:sibling},{ad_type:'SB'},{group_id:'99'},{group_id:null},{day:prev},
  {received_at:prev+'T23:59:59-08:00'},{object_id:1234},{success:1},{event_id:'unhashed'},
  {object_type:'unknown'},{fields:[{label:'否定关键词',before:null,after:3,changed:true}]},
  {categories:['negative','negative']},{categories:['bad']},{shared_event:true},{row:0},{time_ambiguous:'false'}]){
  await show({operations:supplement([{...valid,...patch}])});
  assert.match(text(),/其他操作回执未通过核验/);assert.equal(events().length,1);
  assert.equal(ops().length,0);assert.doesNotMatch(text(),/bathroom faucet/);
}
for(const operations of [supplement([valid,valid]),supplement([valid],{days:[d,prev]}),
  supplement([valid],{days:['2024-11-13',d]}),supplement([valid],{intraday_days:[prev]}),
  supplement([valid],{total:2}),supplement([valid],{truncated:true})]){
  await show({operations});assert.ok(!at('operations'));assert.equal(events().length,1);
}
await show({operations_error:'range_too_large'});assert.match(text(),/区间操作过多，请缩短日期/);
assert.equal(events().length,1);assert.ok(!at('operations'));
await show({operations_error:'invalid_operation_receipt'});assert.match(text(),/其他操作回执未通过核验/);
const shared=bid(1,{event_id:valid.event_id});
await open(payload([shared],{...scope,operations:supplement([valid])}),scope);
assert.equal(events().length,1);assert.ok(!at('operations'));
await open(payload([],{...scope,status:'unavailable',reason:'missing_execution_receipts',operations_error:'range_too_large'}),scope);
assert.match(text(),/区间操作过多，请缩短日期/);assert.ok(at('retry'));assert.ok(!at('operations'));
""")

    def test_paging_and_same_second_events_are_retained(self):
        self.run_js(r"""
const repeated=Array.from({length:51},(_,i)=>event(i+1,{local_time:d+' 01:55:57'}));
await open(payload(repeated));
assert.equal(at('page').textContent,'1 / 3');assert.ok(at('prev').disabled);
assert.equal(events().length,25);assert.equal(eventIds()[0],'1');assert.equal(eventIds().at(-1),'25');
assert.equal(at('heading').children.length,6);
assert.ok(at('heading').children.every(x=>x.tag==='span'));
press('next');assert.equal(eventIds()[0],'26');press('next');assert.deepEqual(eventIds(),['51']);
assert.ok(at('next').disabled);press('prev');assert.equal(at('page').textContent,'2 / 3');
set('change','changed');assert.equal(at('page').textContent,'1 / 3');assert.equal(calls.length,1);
""")

    def test_single_product_day_snapshot_separate_from_execution_and_optional_receipts(self):
        self.run_js(r"""
window.RuiyiFocus={enabled:true};
const q=scopedDay(d),metaDay={...q,first_day:d,last_day:d,campaign_access:true,timing_observations:timing()};
await open(payload([event(1),bid(2)],metaDay),q);
assert.ok(at('timing'),text());
const summary=at('timing-summary').textContent;
assert.match(summary,/活动快照.*部分观测.*预算已用尽.*活动预算字段（日） \$0\.00.*基准预算.*\$21\.25/);
assert.match(summary,/17:03:11 -08:00.*未结束.*搜索顶部 0%.*商品页面 -5%.*企业购 3.50%/);
assert.match(summary,/已结束 17 小时.*已核 3 小时.*有本活动观测 1 小时.*未提供完整排期/);
assert.equal(at('timing').tag,'details');assert.equal(host.all('timing-observation').length,2);
assert.equal(host.all('timing-slot').length,2);
assert.equal(host.all('timing-gap').length,22);
const stamps=host.all('timing-slot');
assert.equal(stamps[1].attrs['aria-pressed'],'true');
stamps[0].onclick();
assert.match(at('timing-summary').textContent,/所选时点/);
assert.doesNotMatch(at('timing-summary').textContent,/17:03:11/);
assert.equal(stamps[0].attrs['aria-pressed'],'true');
assert.equal(stamps[1].attrs['aria-pressed'],'false');
assert.equal(host.all('timing-observation')[1].open,true);
assert.equal(host.all('timing-observation')[0].hidden,true);
stamps[1].onclick();
assert.match(at('timing-summary').textContent,/最近观测.*17:03:11/);
assert.equal(host.all('timing-observation')[0].open,true);
assert.equal(at('timing-observation').tag,'details');
assert.match(at('timing-observation').textContent,/刷新.*原包第\s+1\s+页第\s+9\s+行.*日预算原值\s+未返回/);
assert.match(at('timing-template').textContent,/工作日.*状态码.*1.*类型码.*2.*有效期.*2026-12-31.*21\.25 USD/);
assert.match(at('summary').textContent,/筛选结果 2 条/);
assert.deepEqual(eventIds(),['2','1']);
set('level','campaign');assert.deepEqual(eventIds(),['1']);assert.ok(!at('timing').hidden);
set('level','group');assert.deepEqual(eventIds(),['2']);assert.ok(at('timing').hidden);
press('reset');assert.deepEqual(eventIds(),['2','1']);assert.ok(!at('timing').hidden);
assert.equal(calls.length,1);
const empty={...metaDay,status:'unavailable',reason:'missing_execution_receipts',first_day:null,last_day:null,
  observed_at:null,after_release:null};
await open(payload([],empty),q);
assert.ok(at('timing-summary')&&at('retry'));assert.ok(!at('summary'));
const absent=timing(d,{status:'unavailable',observations:[],expected_hours:null,covered_hours:0,observed_hours:0});
await open(payload([bid(7)],{...metaDay,timing_observations:absent}),q);
assert.match(at('timing-summary').textContent,/未取得可核对的活动快照/);
assert.doesNotMatch(at('timing-summary').textContent,/null|\$0\.00/);
assert.deepEqual(eventIds(),['7']);
const unknown=timing();
Object.assign(unknown.observations[1],{budget_type:null,budget:'9',base_budget:null,
  templates:[],placements:{top:null,product:null,rest:null}});
await open(payload([bid(2)],{...metaDay,timing_observations:unknown}),q);
assert.match(at('timing-summary').textContent,/日预算未返回.*基准预算.*—.*广告位加价.*未返回/);
assert.doesNotMatch(at('timing-summary').textContent,/\$9|\$0\.00/);
""")

    def test_manual_template_snapshot_does_not_certify_a_run_or_operation(self):
        self.run_js(r"""
const q=scopedDay(d),metaDay={...q,first_day:d,last_day:d,campaign_access:true,
  published_at:d+'T17:05:11-08:00'};
const snap=observation(d+'T13:48:02-08:00',{phase:'snapshot',page:3,row:17});
const proof=timing(d,{observations:[snap],covered_hours:0,observed_hours:0});
await open(payload([],{...metaDay,status:'unavailable',reason:'missing_execution_receipts',
  first_day:null,last_day:null,observed_at:null,after_release:null,timing_observations:proof}),q);
assert.ok(at('timing')&&at('retry')&&!at('summary'),text());
assert.match(at('timing-summary').textContent,/补充快照.*已核 0 小时.*有本活动观测 0 小时.*不计入小时覆盖.*不能证明策略已执行/);
assert.match(at('timing-observation').textContent,/13:48:02.*补充快照.*原包第\s+3\s+页第\s+17\s+行/);
assert.doesNotMatch(at('timing-observation').textContent,/刷新/);
assert.match(at('timing-slot').attrs['aria-label'],/补充快照/);
assert.equal(events().length,0);
const full=observation(d+'T11:00:00-08:00'),live=observation(d+'T17:03:11-08:00',{phase:'snapshot',is_open_hour:true});
await open(payload([bid(8)],{...metaDay,timing_observations:timing(d,{observations:[live,full]})}),q);
assert.match(at('timing-summary').textContent,/补充快照.*未结束.*已核 3 小时.*有本活动观测 1 小时/);
assert.deepEqual(eventIds(),['8']);
host.all('timing-slot')[0].onclick();
assert.match(at('timing-summary').textContent,/部分观测.*所选时点.*11:00:00/);
assert.doesNotMatch(at('timing-summary').textContent,/不能证明策略已执行/);
for(const bad of [{observed_hours:1,covered_hours:1},{covered_hours:17},{status:'ready',expected_hours:0,
  observations:[observation(d+'T00:01:00-08:00',{phase:'snapshot',is_open_hour:true})]},
  {observations:[snap,{...snap,phase:'hour'}],observed_hours:1,covered_hours:1},
  {observations:[{...live,observed_at:d+'T17:05:12-08:00'}]}]){
  await open(payload([bid(8)],{...metaDay,timing_observations:{...proof,...bad}}),q);
  assert.ok(at('timing-error')&&!at('timing'));assert.deepEqual(eventIds(),['8']);
}
""")

    def test_group_only_scope_never_restores_campaign_costs_or_supplement(self):
        self.run_js(r"""
window.RuiyiFocus={enabled:true};
const q=scopedDay(d);
const groupOnly={...q,first_day:d,last_day:d,campaign_access:false,timing_observations:timing(),
  operations:supplement([operation(4)])};
await open(payload([bid(2)],groupOnly),q);
assert.ok(at('group-only')&&!at('timing-summary')&&!at('kind'));
assert.ok(at('level').disabled);assert.equal(at('level').value,'group');
assert.doesNotMatch(text(),/工作日|预算执行成功|预算已用尽|仅所属活动/);
assert.deepEqual(eventIds(),['2']);assert.equal(ops().length,1);
set('level','both');press('reset');assert.equal(at('level').value,'group');
for(const wrong of [event(1),bid(1,{group_id:'99'}),bid(2,{kind:'budget'}),bid(2,{object_type:'other'})]){
  await open(payload([wrong],groupOnly),q);
  assert.equal(events().length,0);assert.ok(at('retry')&&!at('timing-summary'));
}
await open(payload([bid(2)],{...groupOnly,operations:supplement([operation(4,{categories:['placement']})])}),q);
assert.deepEqual(eventIds(),['2']);assert.equal(ops().length,0);
assert.match(text(),/其他操作回执未通过核验/);
""")

    def test_later_confirmed_campaign_budget_only_not_a_daily_final_or_duplicated_event(self):
        self.run_js(r"""
window.RuiyiFocus={enabled:true};
const q=scopedDay(d),info={...q,first_day:d,last_day:d,campaign_access:true,timing_observations:timing()};
const receipt=(i,stamp,args={})=>event(i,{local_time:d+' '+stamp,time_ambiguous:false,
  received_at:d+'T23:20:00-08:00',...args});
const one=receipt(1,'18:00:04',{before:'20',after:'13'});
const unrelated=[bid(6),receipt(2,'18:00:15',{time_ambiguous:true}),
  receipt(3,'19:10:04',{before:'1',after:'1',changed:false}),receipt(4,'20:00:04',{changed:null,success:false})];
await open(payload([one,...unrelated],info),q);
assert.match(at('timing-later').textContent,/已核\s+1\s+条.*18:00:04.*\$20\.00.*\$13\.00/);
assert.equal(host.all('event').length,5);
await open(payload([one,receipt(5,'18:00:04')],info),q);
assert.match(at('timing-later').textContent,/同秒多条/);
assert.doesNotMatch(at('timing-later').textContent,/\$13/);
await open(payload(unrelated,info),q);assert.ok(!at('timing-later'));
""")

    def test_wrong_scope_and_bad_snapshot_never_hide_valid_bids_or_duplicate_dst(self):
        self.run_js(r"""
window.RuiyiFocus={enabled:true};
async function dayView(day,proof,other={}){
  const q=scopedDay(day);
  const item=bid(7,{day,local_time:day+' 04:00:00'});
  await open(payload([item],{...q,campaign_access:true,first_day:day,last_day:day,timing_observations:proof,...other}),q);
  assert.deepEqual(eventIds(),['7']);
}
for(const wrong of [t=>t.group_id='9',t=>t.campaign_id=sibling,t=>t.day=prev,t=>t.covered_hours=18,
    t=>t.observed_hours=2,t=>t.observations[0].daily_budget='-0.01',t=>t.observations[1].phase='close',
    t=>t.observations[0].templates[0].status='1',t=>t.observations[0].row=0,
    t=>t.observations[1].observed_at=d+'T11:04:03-08:00',t=>t.observations[0].observed_at=d+'T11:04:03-07:00',
    t=>t.observations[1].placements.rest='5%',t=>t.observations[1].is_open_hour=false]){
  const proof=timing();wrong(proof);await dayView(d,proof);
  assert.ok(at('timing-error')&&!at('timing')&&!text().includes('工作日'),String(wrong));
}
await dayView(d,null,{timing_error:'invalid_timing_receipt'});assert.ok(at('timing-error'));
const fold='2026-11-01',proof=timing(fold,{expected_hours:25,covered_hours:2,observed_hours:2,
  observations:[observation(fold+'T01:00:01-07:00'),observation(fold+'T01:00:01-08:00',{daily_budget:'0'})]});
await dayView(fold,proof);
assert.equal(host.all('timing-slot').length+host.all('timing-gap').length,25);
assert.match(host.all('timing-slot')[0].textContent,/01①/);
assert.match(host.all('timing-slot')[1].textContent,/01②/);
assert.match(host.all('timing-slot')[1].textContent,/\$0/);
assert.match(at('timing-summary').textContent,/日预算 \$0\.00.*01:00:01 -08:00.*已结束 25 小时/);
assert.equal(host.all('timing-observation').length,2);
const spring='2026-03-08',gap=timing(spring,{expected_hours:24,covered_hours:1,observed_hours:1,
  observations:[observation(spring+'T03:00:02-07:00')]});
await dayView(spring,gap);assert.ok(at('timing-error'));
gap.expected_hours=23;await dayView(spring,gap);assert.match(at('timing-summary').textContent,/已结束 23 小时/);
assert.equal(host.all('timing-slot').length+host.all('timing-gap').length,23);
assert.ok(!host.all('timing-gap').some(x=>x.textContent.startsWith('02')));
""")

    def test_stale_replies_cannot_replace_later_views_and_retry_is_scoped(self):
        self.run_js(r"""
let resume;
const first=open(new Promise(done=>{resume=done}));assert.equal(host.attrs['aria-busy'],'true');
await open(payload([bid(7)]));resume(payload());await first;
assert.deepEqual(eventIds(),['7']);assert.equal(host.attrs['aria-busy'],undefined);
let live=true;
const second=open(new Promise(done=>{resume=done}),{},{current:()=>live});
live=false;resume(payload());await second;assert.equal(events().length,0);
let attempts=0;
await open(null,{campaign_id:c},{request:async()=>{if(!attempts++)throw Error('private diagnostic');return payload()}});
assert.ok(text().includes('读取失败'));assert.ok(!text().includes('private diagnostic'));
await press('retry');assert.equal(events().length,5);assert.ok(!text().includes('森林'));
const last=open(new Promise(done=>{resume=done}));host.replaceChildren('other tab');resume(payload());await last;
assert.equal(text(),'other tab');
""")
