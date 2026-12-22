"""SP product-term UI over partial, product-scoped evidence. No HTTP, DB or browser."""
import shutil
import unittest

import test_v6_term_report_ui as terms


FIXTURE = r"""
const child='B000000001',parent='P000000002',product={child_asin:child,parent_asin:parent,category:'ALL',unassigned:false};
window.RuiyiFocus={enabled:true,parents:[parent],children:[child]};
const fixed={ad_type:'SP',start_date:dates[0],end_date:dates[6],campaign_id:c,group_id:g};
const word=term(1,{linked_dates:[dates[4],dates[5]],product_count:1,child_asins:[child],shared:false,
  match_types:['BROAD']});
let joined,action;
function annotate(data,calendar){
  data.days=calendar;
  data.published_at=atTime;
  data.product={...product,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',
    covered_days:calendar.filter(d=>['captured','empty'].includes(d.product_status)).length,
    matched_days:calendar.filter(d=>d.product_matched).length,
    available_days:calendar.filter(d=>d.product_matched&&d.status!=='missing').length};
  return data;
}
function sample(q,{unlinked=false}={}){
  const data=serve(q);
  const calendar=days.map((r,i)=>{
    const known=i>=2&&i<=5;
    const product_matched=known&&i!==2&&!(i===3&&unlinked);
    const missing=i===0||i===2||i===4||i===6||i===3&&unlinked;
    return {...r,rows:i===6?0:r.rows,product_matched,product_status:known?'captured':'missing',
      product_source:known?'openapi':null,product_intraday:false,product_after_release:false,
      product_observed_at:known?atTime:null,...(missing?{product_incomplete:true}:{})};
  });
  annotate(data,calendar);
  if(!q.term_id)data.items=[structuredClone(word)];
  else{
    data.term=structuredClone(word);
    data.daily_basis='whole_group';
    data.items=data.items.map((row,i)=>{
      const {product_matched:linked,product_source}=calendar[i];
      return {...row,linked,product_source,child_asins:linked?[child]:[],product_count:linked?1:null};
    });
  }
  return data;
}
function mount(provide,initial=fixed) {
  return window.PilotTermReport.mount(host,{...opts,product,join:t=>joined=t,
    async request(path,q){
      assert.equal(path,'ads/product-terms');
      if(initial.group_id)assert.deepEqual([q.campaign_id,q.group_id,q.ad_type],[c,g,'SP']);
      calls.push(q);return provide(q);
    },
    groupDay:(slot,t,day,published)=>{action={t,day,published};return ()=>{};}
  },initial);
}
"""


@unittest.skipUnless(shutil.which("node"), "Requires Node.js")
class PartialTermScope(unittest.TestCase):
    def scene(self, scenario):
        terms.DailySearchReport.run_js(self, FIXTURE+scenario)

    def test_fixed_group_distinguishes_missing_unproven_and_verified_no_record(self):
        self.scene(r"""
await mount(sample);
assert.match(text('partial-scope'),/部分来源组未核实，以下仅含已核实的关联日/);
assert.match(text('receipts'),/部分来源组已核实/);
assert.match(text('receipts'),/已收原词回执.*来源组归属未核实/);
assert.doesNotMatch(text('receipts'),/全店原始行数/);
assert.equal(at('all-groups'),undefined);
assert.equal(text('term'),word.query);
await press('term');
assert.equal(calls.at(-1).detail_date,dates[5]);
assert.equal(calls.at(-1).evidence_id,fingerprint);
assert.ok(at('partial-scope')&&at('join')&&at('term-log')&&at('targets'));
const count=calls.length;
for(const i of [0,2,3,6]){
  await press('day',i);
  assert.equal(calls.length,count,'days with no metrics do not fetch target rows');
  assert.ok(!at('join')&&!at('term-log')&&!at('targets'));
  assert.ok(text('selected').includes(dates[i]));
  if(i===0){
    assert.match(at('day',i).textContent,/缺回执/);
    assert.match(text('selected'),/没有该日回执/);
  }else if(i===3){
    assert.match(at('day',i).textContent,/无匹配/);
    assert.match(text('selected'),/此组未匹配到这条原词/);
  }else{
    assert.match(at('day',i).textContent,/未核关联/);
    assert.match(text('selected'),/已收到当日原词回执.*不能判断是否有该原词/);
    assert.doesNotMatch(text('selected'),/无匹配|为空|无投放|0 个词|0 条原始行/);
  }
}
await press('day',4);
assert.equal(calls.at(-1).detail_date,dates[4]);
assert.ok(at('targets')&&at('join')&&at('term-log'));
await press('join');assert.deepEqual(joined.child_asins,[child]);
await press('term-log');
assert.equal(action.day,dates[4]);assert.equal(action.t.group_id,g);assert.equal(action.published,atTime);
await press('term-return');assert.ok(text('selected').includes(dates[4]));
await press('back');assert.ok(at('partial-scope'));assert.equal(text('term'),word.query);
""")

    def test_unlinked_no_record_is_not_a_verified_zero_even_with_received_terms(self):
        self.scene(r"""
await mount(q=>sample(q,{unlinked:true}));await press('term');
await press('day',3);
assert.match(at('day',3).attrs['aria-label'],/未核关联/);
assert.doesNotMatch(at('day',3).attrs['aria-label'],/无匹配|仅整组/);
assert.match(text('selected'),/未核商品关联/);
assert.doesNotMatch(text('selected'),/未匹配到|没有该日回执|无投放|0 个词/);
assert.ok(!at('join')&&!at('targets')&&!at('term-log'));
""")

    def test_empty_authorized_projection_is_not_an_empty_upstream_report(self):
        self.scene(r"""
function blank(q,mode){
  const none=mode==='unavailable',confirmed=mode==='confirmed';
  const cards=dates.map((day,i)=>({
    day,status:none?'missing':'empty',received_at:none?null:'2026-11-04T12:00:00-08:00',rows:none?null:0,
    product_matched:confirmed||mode==='mixed'&&i===2,
    product_status:confirmed?'captured':i===0?'missing':i===1?'empty':'captured',
    ...(!confirmed&&i!==2?{product_incomplete:true}:{})}));
  return annotate({...payload(q),items:[],total:0,status:none?'unavailable':confirmed?'empty':'partial',
    observed_at:cards[0].received_at,intraday_days:0,closed_days:none?0:7,covered_days:none?0:7},cards);
}
for(const mode of ['unverified','mixed','unavailable','confirmed']){
  await mount(q=>blank(q,mode));
  assert.ok(!at('term')&&!at('retry'));
  if(mode==='confirmed'){
    assert.ok(!at('partial-scope'));assert.match(text('empty'),/来源组没有匹配的原词/);continue;
  }
  assert.ok(at('partial-scope'));assert.doesNotMatch(text('results'),/0 个组词组合|已取得的原词报表均为空/);
  if(mode==='unverified')assert.match(text('empty'),/已收到原词回执.*未核实来源组/);
  if(mode==='mixed')assert.match(text('empty'),/已核实的关联日未匹配/);
  if(mode==='unavailable')assert.match(text('empty'),/没有可用回执/);
}
await mount(q=>{const d=blank(q,'mixed');d.status='ready';return d;});
assert.ok(at('retry')&&!at('partial-scope'));
""")

    def test_wrong_flag_unverified_detail_and_scope_drift_are_rejected(self):
        self.scene(r"""
for(const flag of [1,'true',null]){
  await mount(q=>{const d=sample(q);d.days[0].product_incomplete=flag;return d;});
  assert.ok(at('retry')&&!at('term'));
}
for(const change of [
  d=>delete d.days[0].product_incomplete,
  d=>d.days[1].product_incomplete=true,
  d=>d.group_id=sibling,
  d=>d.evidence_id=ident(21),
  d=>d.term.child_asins=['B000000009'],
  d=>{d.items[3].metrics=metric;d.items[3].status='ready';d.items[3].source_rows=1;}
]){
  await mount(q=>{const d=sample(q,{unlinked:true});if(q.term_id)change(d);return d;});
  await press('term');
  assert.ok(at('retry')&&!at('selected')&&!at('join')&&!at('term-log'),String(change));
}
await mount(q=>{
 const d=sample(q);d.days.forEach(x=>delete x.product_incomplete);
 return d;
});
assert.ok(!at('partial-scope')&&at('term'));
""")
