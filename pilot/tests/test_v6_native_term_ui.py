"""Product SP source selection and normalized OpenAPI positions in the actual DOM adapter."""
from unittest import TestCase, skipUnless
import shutil

import test_v6_term_report_ui as base


SCENE=r"""
const selected={parent_asin:'P000000001',child_asin:'B000000001',category:'ALL',unassigned:false};
window.RuiyiFocus={enabled:true,release_kind:'focus',parents:[selected.parent_asin],children:[selected.child_asin]};
const adjust=m=>({...m,basis:'ratio_of_sums'});
function sample(q,mixed){
  const d=serve(q);
  d.source=mixed?'lingxing-mixed':'lingxing-openapi';
  d.published_at='2026-11-03T17:00:00-08:00';
  d.days=days.map((r,i)=>({...r,product_matched:true,product_status:'captured',
    product_intraday:i===6,product_after_release:false,
    product_source:i===5?'mcp':'openapi',product_observed_at:atTime,
    term_provider:r.status==='missing'?null:(!mixed||i===5?'openapi':'mcp')}));
  d.product={...selected,supported:true,channel:'SP',metrics_basis:'group_on_linked_days',
    matched_days:7,covered_days:7,available_days:5,mcp_days:1,openapi_days:6,mcp_intraday_days:0,mcp_after_release_days:0};
  const word=term(1,{child_asins:[selected.child_asin],product_count:1,shared:false,
    linked_dates:dates.slice(4,6),match_types:['BROAD']});
  if(!q.term_id){d.items=[word];return d;}
  d.term=word;d.daily_basis='whole_group';
  d.items=d.items.map((row,i)=>({...row,linked:true,product_count:1,child_asins:[selected.child_asin],
    product_source:d.days[i].product_source,
    metrics:row.metrics&&d.days[i].term_provider==='openapi'?adjust(row.metrics):row.metrics}));
  if(d.days.find(r=>r.day===q.detail_date).term_provider==='openapi')
    d.targets=d.targets.map(x=>({...x,metrics:adjust(x.metrics)}));
  return d;
}
const mount=(mixed=false,change=()=>{})=>window.PilotTermReport.mount(host,{
  ...opts,product:selected,request:async(path,q)=>{
    assert.equal(path,'ads/product-terms');
    calls.push(q);
    const d=sample(q,mixed);change(d,q);return d;
  }
},{ad_type:'SP',start_date:dates[0],end_date:dates.at(-1)});
"""


@skipUnless(shutil.which('node'),'requires Node.js')
class NativeTermUi(TestCase):
    def scene(self,body):
        base.DailySearchReport.run_js(self,SCENE+body)

    def test_native_coverage_uses_explicit_report_source_not_roster_or_original_page(self):
        self.scene(r"""
await mount();
assert.ok(at('term'),text('results'));
assert.match(text('term-sources'),/原词 · OpenAPI 5 天/);
assert.doesNotMatch(text('term-sources'),/MCP/);
assert.match(text('receipts'),/OpenAPI · 有记录/);
assert.match(text('list'),/按金额汇总/);
assert.match(text('results'),/默认归因/);
await press('term');assert.ok(at('word'),text('results'));
assert.match(text('selected'),/商品关联日 · MCP.*原词 · OpenAPI/);
assert.equal(at('day',5).attrs['data-term-provider'],'openapi');
assert.match(at('day',5).attrs['aria-label'],/原词 OpenAPI/);
assert.match(text('targets'),/合并序号.*第\s+1\s+条/);
assert.doesNotMatch(text('targets'),/原包位置/);
await press('target-next');assert.match(text('targets'),/第\s+26\s+条/);
await press('day',2);assert.match(text('day-provider'),/OpenAPI/);
assert.match(text('selected'),/本组无匹配/);
assert.doesNotMatch(text('selected'),/报表为空/);
await press('day',0);assert.ok(!at('day-provider')&&!at('targets'));
assert.match(text('selected'),/缺回执/);
""")

    def test_mixed_daily_origins_and_group_receipts_stay_distinct(self):
        self.scene(r"""
await mount(true,(d,q)=>{
  Object.assign(d.days[2],{term_source:'group',term_empty_groups:1,term_expected_groups:1,
    term_received_groups:1,product_incomplete:true});
  Object.assign(d.product,{term_group_days:1,group_days:0});
  if(q.term_id)Object.assign(d.items[2],{term_group_empty:true,term_group_received:true,term_group_received_at:atTime});
});
assert.match(text('term-sources'),/原词 · OpenAPI 1 天 · MCP 4 天 · 缺回执 2 天/);
assert.match(text('receipts'),/MCP · 定向组空回执/);
await press('term');
assert.match(text('day-provider'),/原词 · OpenAPI/);
await press('day',4);
assert.match(text('selected'),/商品关联日 · OpenAPI.*原词 · MCP/);
assert.equal(at('day',4).attrs['data-term-provider'],'mcp');
assert.match(text('targets'),/原包位置/);
assert.doesNotMatch(text('targets'),/合并序号/);
await press('day',2);
assert.match(text('selected'),/本组空回执.*原词 · MCP/);
assert.ok(!at('targets'));
""")

    def test_invalid_provider_scope_or_receipt_must_stop(self):
        self.scene(r"""
for(const change of [
  d=>d.source='invalid',d=>d.source='lingxing-mcp',d=>d.source='lingxing-mixed',
  d=>d.attribution='7d',d=>d.days[0].term_provider='mcp',d=>delete d.days[0].term_provider,
  d=>d.days[4].term_provider='unknown',d=>d.days[4].term_provider='mcp',
  d=>delete d.days[4].term_provider,d=>d.days[4].product_source='group',
  d=>d.days[4].term_source='group',d=>d.published_at='2026-11-03T11:00:00-08:00',
  d=>d.days[4].product_matched=false,d=>d.items[0].metrics.basis='source'
]){
  await mount(false,change);
  assert.ok(at('retry')&&!at('term')&&!at('export'),String(change));
}
for(const change of [
  d=>d.days[3].term_provider='openapi',d=>d.days[4].term_provider='openapi',
  d=>d.items[4].term_provider='openapi',d=>d.items[5].metrics.basis='source',
  d=>d.targets[0].metrics.basis='source',d=>d.targets[0].target_type='other',
  d=>d.targets[0].row=1,d=>d.targets[0].row=202
]){
  await mount(true,(d,q)=>{if(q.term_id)change(d)});
  await press('term');assert.ok(at('retry')&&!at('targets')&&!at('selected'),String(change));
}
""")
