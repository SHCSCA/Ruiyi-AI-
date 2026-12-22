"""Product terms from independently verified group rosters and term receipts."""
import shutil
import unittest

import test_v6_term_report_ui as terms


SETUP = r"""
const child='B000000001',parent='P000000002';
const select={child_asin:child,parent_asin:parent,unassigned:false,category:'ALL'};
window.RuiyiFocus={enabled:true,release_kind:'focus',parents:[parent],children:[child]};
const product={...select,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',
  covered_days:6,matched_days:6,available_days:5,openapi_days:1,mcp_days:1,mcp_intraday_days:1,
  mcp_after_release_days:1,group_days:4,term_group_days:3};
const query=term(1,{shared:false,product_count:1,child_asins:[child],linked_dates:dates.slice(4,6),
  match_types:['BROAD']});
function sample(q,fixed=false){
  const data=serve(q);
  data.product={...product};data.published_at='2026-11-03T15:20:00-08:00';
  data.days=days.map((r,i)=>{
    const product_source=['group',null,'group','group','openapi','group','mcp'][i];
    const directed=i===2||i===3||i===4;
    const marked=product_source==='group'||directed;
    const expected=fixed?1:i===3||i===4?2:1;
    return {...r,product_source,product_status:i===1?'missing':'captured',product_matched:i!==1,
      product_intraday:i===6,product_after_release:i!==1&&i!==4,
      product_observed_at:i===1?null:i===4?'2026-11-03T12:00:00-08:00':atTime,
      ...(directed?{term_source:'group'}:{}),
      ...(marked?{product_incomplete:true,term_expected_groups:expected,
        term_received_groups:i===0?0:i===3?expected-1:expected}:{}),
      ...(fixed&&i===3?{rows:0,status:'empty'}:{})};
  });
  if(!q.term_id)data.items=[structuredClone(query)];
  else {
    data.daily_basis='whole_group';data.term=structuredClone(query);
    data.items=data.items.map((r,i)=>{
      const proof=data.days[i],linked=proof.product_matched;
      return {...r,linked,product_source:proof.product_source,product_count:linked?1:null,
        child_asins:linked?[child]:[],
        ...(fixed&&i===3?{status:'empty'}:{}),
        ...(proof.term_expected_groups&&linked?{term_group_received:i!==0&&i!==3}:{})};
    });
  }
  return data;
}
const groupTime='2026-11-03T12:01:09-08:00';
function precise(d,q){
  if(!q.term_id)return;
  for(const [i,row] of d.items.entries()){
    if(row.term_group_received===true)row.term_group_received_at=i===5?atTime:groupTime;
    if(row.term_group_received===false)Object.assign(row,{
      term_group_received_at:null,received_at:null,status:'missing',source_rows:null,metrics:null
    });
  }
}
function confirmedEmpty(d,q){
  // Day 2 only has the empty receipt. On day 3 one other verified group
  // returned words; the selected group's distinct receipt was empty.
  d.days[2].term_empty_groups=1;
  Object.assign(d.days[3],{term_empty_groups:1,term_received_groups:2});
  if(!q.term_id)return;
  for(const i of [2,3])Object.assign(d.items[i],{term_group_received:true,term_group_empty:true,
    status:'empty',source_rows:0,metrics:null});
  precise(d,q);
}
let action;
function mount(change=()=>{},fixed=false){
  const initial={ad_type:'SP',start_date:dates[0],end_date:dates.at(-1),
    ...(fixed?{campaign_id:c,group_id:g}:{})};
  return window.PilotTermReport.mount(host,{...opts,product:select,
    request:async(path,q)=>{
      assert.equal(path,'ads/product-terms');
      if(fixed)assert.deepEqual([q.ad_type,q.campaign_id,q.group_id],['SP',c,g]);
      const d=sample(q,fixed);calls.push(q);change(d,q);return d;
    },
    join:()=>{},groupDay:(_,term,day)=>{action={term,day};}
  },initial);
}
"""


@unittest.skipUnless(shutil.which('node'), 'Requires Node.js')
class ScopedWords(unittest.TestCase):
    def scene(self, body):
        terms.DailySearchReport.run_js(self,SETUP+body)

    def test_empty_day_and_comparison_from_actual_offline_serializer(self):
        import json
        import test_v6_empty_group_terms as api
        from v6_data_routes import public

        case=api.EmptyGroupTerms()
        self.addCleanup(case.doCleanups)
        case.setUp()
        result=case.read()
        paired=case.read(compare_group=True,evidence_id=result['evidence_id'])
        module=terms.SCRIPT.with_name('group-compare.js').read_text('utf8')
        terms.DailySearchReport.run_js(self,module+'\nconst [blank,paired]='+json.dumps(public([result,paired]))+';\n'+r"""
const {store_id,stage,release_id,product,campaign_id,group_id,start_date,end_date,ad_type}=blank;
window.RuiyiFocus={enabled:true,release_kind:'focus',parents:[],children:[product.child_asin]};
await window.PilotTermReport.mount(host,{store:store_id,stage,release:release_id,product,
  request:async(path,q)=>{calls.push(q);return q.compare_group?paired:blank;},join:()=>{}},
  {ad_type,campaign_id,group_id,start_date,end_date});
assert.match(text('receipts'),/定向组空回执.*已取 1 \/ 1 组.*1 组空回执/);
assert.match(text('empty'),/定向组原词回执为空/);
assert.doesNotMatch(text('results'),/0 个组词组合|已取得的原词报表均为空|\$0\.00/);
assert.ok(!at('term')&&!at('join')&&!at('targets')&&!at('export'));
const panel=host.all('results')[0].nodes.find(n=>n.attrs['data-cmp']==='panel');
assert.equal(calls.length,1);
panel.open=true;await panel.ontoggle();
assert.match(panel.textContent,/可比 0 \/ 1 天.*推广\s+—.*原词\s+—.*差额\s+—.*定向组空回执/);
assert.doesNotMatch(panel.textContent,/未能核实|\$0\.00/);
assert.equal(calls[1].evidence_id,blank.evidence_id);
""")

    def test_empty_group_day_is_not_zero_or_an_account_wide_empty(self):
        self.scene(r"""
await mount(confirmedEmpty);
assert.match(text('empty-groups'),/空回执.*2.*天.*不代表其他组为空/);
assert.match(text('receipts'),/已取 2 \/ 2 组.*其中 1 组空回执/);
await press('term');
for(const i of [2,3]){
  await press('day',i);
  assert.match(at('day',i).textContent,/本组空回执/);
  assert.match(text('selected'),/本组空回执.*12:01:09.*定向组空回执/);
  assert.doesNotMatch(text('selected'),/无匹配|没有点击|16:08:14|\$0\.00|0 条原始行/);
  assert.ok(!at('join')&&!at('targets')&&!at('term-log'));
}
await press('day',4);assert.ok(at('term-log')&&at('join'));
await mount((d,q)=>{
  confirmedEmpty(d,q);d.items=[];d.total=0;
  Object.assign(d.days[3],{rows:0,status:'empty',term_received_groups:1});
});
assert.match(text('empty'),/未取齐/);
assert.doesNotMatch(text('results'),/0 个组词组合|已取得的原词报表均为空/);
""")

    def test_empty_receipts_must_bind_to_the_group_and_survive_detail_changes(self):
        self.scene(r"""
for(const tamper of [
  d=>d.days[0].term_empty_groups=1,d=>d.days[2].term_empty_groups=0,
  d=>d.days[3].term_empty_groups=2,d=>d.days[2].term_empty_groups='1',
  d=>d.days[2].term_empty_groups=2,d=>d.days[4].term_group_empty=true,
  d=>d.days[5].term_empty_groups=1
]){
  await mount((d,q)=>{confirmedEmpty(d,q);tamper(d);});
  assert.ok(at('retry')&&!at('empty-groups'),String(tamper));
}
for(const tamper of [
  d=>delete d.items[2].term_group_empty,d=>d.items[3].status='no_record',
  d=>d.items[3].term_group_received=false,d=>d.items[3].term_group_empty=false,
  d=>d.items[3].term_group_received_at=null,d=>d.items[3].metrics=metric,
  d=>d.items[3].source_rows=1,d=>d.items[4].term_group_empty=true,
  d=>d.items[3].term_empty_groups=1,d=>delete d.days[3].term_empty_groups
]){
  await mount((d,q)=>{confirmedEmpty(d,q);if(q.term_id)tamper(d);});
  await press('term');assert.ok(at('retry')&&!at('join')&&!at('selected'),String(tamper));
}
await mount((d,q)=>{
  confirmedEmpty(d,q);
  if(q.detail_date===dates[4]){delete d.items[3].term_group_empty;d.items[3].status='no_record';}
});
await press('term');await press('day',4);assert.ok(at('retry')&&!at('term-log'));
""")

    def test_group_days_and_word_days_are_distinct_and_not_additive(self):
        self.scene(r"""
await mount();
assert.ok(at('term'),text('results'));
assert.match(text('group-scope'),/定向组名册\s+4\s+天.*定向组原词\s+3\s+天.*已取小计.*不能代表整店/);
assert.match(text('partial-scope'),/仅含已核实/);
assert.match(text('receipts'),/已取 1 \/ 2 组/);
assert.match(text('receipts'),/共用原词回执/);
assert.match(text('receipts'),/定向组名册/);
assert.doesNotMatch(text('receipts'),/全店原始行数/);
await press('term');assert.equal(calls.at(-1).detail_date,dates[5]);
assert.match(text('selected'),/定向组名册.*共用原词回执/);
assert.match(text('group-aggregate'),/当日汇总美西接收 2026-11-03 16:08:14.*未单列本组接收时刻/);
assert.equal(at('group-time'),undefined);
assert.ok(at('term-log')&&at('targets'));
const n=calls.length;
await press('day',3);assert.equal(calls.length,n);
assert.match(at('day',3).textContent,/本组缺回执/);
assert.equal(at('day',3).attrs['data-term-received'],'false');
assert.match(text('group-missing'),/原词回执未取得/);
assert.doesNotMatch(text('selected'),/已核无匹配|08:00|16:08:14|0 条原始行/);
assert.ok(!at('targets')&&!at('term-log')&&!at('join'));
await press('day',0);assert.match(text('selected'),/本组缺回执/);
await press('day',2);assert.match(text('selected'),/已核无匹配/);
assert.equal(at('day',2).attrs['data-term-received'],'true');
assert.ok(!at('term-log')&&!at('group-missing'));
await press('day',4);
assert.equal(calls.at(-1).detail_date,dates[4]);assert.equal(calls.at(-1).evidence_id,fingerprint);
assert.match(text('selected'),/商品关联日 · OpenAPI.*定向组原词/);
await press('term-log');assert.equal(action.day,dates[4]);assert.equal(action.term.group_id,g);
await press('term-return');assert.match(text('selected'),/定向组原词/);
await press('back');assert.ok(at('group-scope')&&at('term'));
""")

    def test_group_stamp_precedes_latest_day_card_and_missing_does_not_borrow_it(self):
        self.scene(r"""
await mount(precise);
assert.match(text('receipts'),/当日汇总接收（美西）/);
await press('term');
assert.match(text('group-time'),/共用原词回执.*本组美西接收 2026-11-03 16:08:14 -08:00/);
await press('day-prev');
assert.equal(calls.at(-1).detail_date,dates[4]);
assert.match(text('group-time'),/定向组原词.*本组美西接收 2026-11-03 12:01:09 -08:00/);
assert.doesNotMatch(text('selected'),/16:08:14|汇总美西接收/);
assert.match(at('day',4).attrs['aria-label'],/本组美西接收 2026-11-03 12:01:09/);
assert.ok(at('term-log')&&at('join')&&at('targets'));
await press('term-log');await press('term-return');
assert.match(text('group-time'),/12:01:09/);
const n=calls.length;
for(const i of [3,0]){
  await press('day',i);
  assert.equal(at('day',i).attrs['data-status'],'missing');
  assert.equal(at('day',i).attrs['data-term-received'],'false');
  assert.match(text('selected'),/本组缺回执.*该组当日原词回执未取得/);
  assert.doesNotMatch(text('selected'),/12:01:09|16:08:14|无匹配|未匹配到|0 条原始行/);
  assert.ok(!at('group-time')&&!at('group-aggregate')&&!at('join')&&!at('term-log')&&!at('targets'));
}
await press('day',2);assert.equal(calls.length,n);
assert.match(text('group-time'),/12:01:09/);
assert.match(text('selected'),/已核无匹配/);
""")

    def test_bad_group_stamps_missing_shape_and_clock_drift_fail_closed(self):
        self.scene(r"""
for(const tamper of [
  d=>d.days[4].term_group_received_at=groupTime,
  d=>d.items[6].term_group_received_at=groupTime,
  d=>d.items[4].term_group_received_at=null,
  d=>d.items[4].term_group_received_at=groupTime.slice(0,19),
  d=>d.items[4].term_group_received_at=groupTime.replace('-08:00','-07:00'),
  d=>d.items[4].term_group_received_at='2026-11-03T16:08:15-08:00',
  d=>d.items[4].term_group_received_at='2026-10-31T12:00:00-07:00',
  d=>d.items[4].received_at=groupTime,
  d=>d.items[3].received_at=atTime,
  d=>d.items[3].term_group_received_at=groupTime,
  d=>d.items[3].source_rows=0,
  d=>d.items[3].metrics=metric,
  d=>d.items[3].status='no_record',
  d=>delete d.items[3].term_group_received_at,
]){
  await mount((d,q)=>{precise(d,q);if(q.term_id)tamper(d);});
  await press('term');assert.ok(at('retry')&&!at('selected')&&!at('join')&&!at('term-log'),String(tamper));
}
for(const drift of [r=>r.term_group_received_at='2026-11-03T12:01:10-08:00',r=>delete r.term_group_received_at]){
  await mount((d,q)=>{precise(d,q);if(q.detail_date===dates[4])drift(d.items[4]);});
  await press('term');assert.ok(at('group-time'));await press('day-prev');
  assert.ok(at('retry')&&!at('group-time')&&!at('term-log'));
}
""")

    def test_fixed_group_with_no_matching_receipt_has_no_zero_or_monitor(self):
        self.scene(r"""
await mount(undefined,true);await press('term');await press('day',3);
assert.match(text('selected'),/本组缺回执/);
assert.doesNotMatch(text('selected'),/空回执|已核无匹配|该日报表为空/);
assert.ok(!at('term-log')&&!at('targets')&&!at('join'));
await mount((d,q)=>{
  d.total=0;d.items=[];
  if(q.traffic&&!q.include_partial)d.metric_filter_blocked=true;
},true);
assert.ok(!at('all-groups'));assert.match(text('empty'),/原词回执尚未取齐/);
assert.doesNotMatch(text('results'),/0 个组词组合|整店原始行数/);
change('traffic','CLICKS_NO_ORDERS');await press('apply');
assert.match(text('metric-blocked'),/定向组.*允许按已取得小计筛选/);
at('include_partial').checked=true;await press('apply');
assert.ok(at('metric-partial')&&at('group-scope'));
""")

    def test_mixed_and_stale_scope_metadata_are_rejected(self):
        self.scene(r"""
for(const change of [
  d=>delete d.product.group_days,d=>d.product.term_group_days++,d=>d.product.openapi_days++,
  d=>d.product.mcp_after_release_days=2,d=>delete d.product.mcp_intraday_days,
  d=>delete d.days[2].product_incomplete,d=>d.days[2].product_status='empty',
  d=>d.days[3].product_intraday=true,d=>d.days[0].product_after_release=false,
  d=>d.days[2].product_observed_at=dates[2]+'T11:00:00-07:00',
  d=>d.days[2].product_observed_at='2026-11-03T16:08:14-07:00',
  d=>d.days[4].term_source='invalid',d=>d.days[4].term_received_groups=3,
  d=>d.days[2].term_expected_groups=-1,d=>d.days[4].term_received_groups='1',
  d=>d.days[0].term_received_groups=1,d=>d.days[5].term_received_groups=0,
  d=>d.days[4].term_expected_groups=2.5,d=>delete d.days[4].term_expected_groups,
  d=>d.days[6].term_received_groups=0,d=>d.days[1].term_group_received=false,
  d=>d.days[4].received_at='2026-11-03T15:56:11-07:00'
]){
  await mount(change);
  assert.ok(at('retry')&&!at('list')&&!at('group-scope'),String(change));
}
for(const change of [
  d=>delete d.items[2].term_group_received,d=>d.items[6].term_group_received=false,
  d=>d.items[0].term_group_received=true,d=>d.items[4].term_group_received=false,
  d=>d.items[2].term_group_received=false,d=>d.items[3].term_group_received=0,
  d=>d.items[3].term_source='group',d=>d.days[3].term_received_groups=2,
  d=>d.days[5].product_observed_at='2026-11-03T16:08:10-08:00'
]){
  await mount((d,q)=>{if(q.term_id)change(d);});
  await press('term');
  assert.ok(at('retry')&&!at('join')&&!at('term-log')&&!at('targets'),String(change));
}
await mount((d,q)=>{
  if(q.detail_date===dates[4])d.items[3].term_group_received=true;
});
await press('term');assert.ok(at('term-log'));await press('day',4);
assert.ok(at('retry')&&!at('join')&&!at('term-log')&&!at('targets'));
""")

    def test_roster_without_words_and_word_receipts_without_targeted_roster(self):
        self.scene(r"""
await mount(d=>{
  Object.assign(d,{items:[],total:0,status:'unavailable',covered_days:0,closed_days:0,intraday_days:0,
    observed_at:null,after_release:null});
  Object.assign(d.product,{term_group_days:0,group_days:7,openapi_days:0,mcp_days:0,
    mcp_after_release_days:0,mcp_intraday_days:0,covered_days:7,matched_days:6,available_days:0});
  d.days=d.days.map((r,i)=>({day:r.day,status:'missing',received_at:null,rows:null,
    product_source:'group',product_incomplete:true,product_status:'captured',product_observed_at:'2026-11-05T12:15:12-08:00',
    product_intraday:false,product_after_release:true,product_matched:i!==0,
    term_expected_groups:i===0?0:1,term_received_groups:0}));
});
assert.ok(!at('retry'));assert.match(text('group-scope'),/定向组名册\s+7\s+天.*定向组原词\s+0\s+天/);
assert.match(text('empty'),/没有可用回执/);
assert.match(text('receipts'),/无可核实来源组/);
assert.doesNotMatch(text('results'),/0 个组词组合|无匹配原词|已核范围无匹配/);
await mount(d=>{
  Object.assign(d.product,{group_days:0,openapi_days:5});
  for(const r of d.days)if(r.product_source==='group'){
    r.product_source='openapi';r.product_after_release=false;r.product_observed_at=d.published_at;
    if(!r.term_source){delete r.term_expected_groups;delete r.term_received_groups;}
  }
});
assert.match(text('group-scope'),/定向组名册\s+0\s+天.*定向组原词\s+3\s+天/);
assert.equal(text('term'),query.query);
""")
