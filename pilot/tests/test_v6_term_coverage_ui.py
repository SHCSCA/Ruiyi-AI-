"""Coverage of fixed and mixed product term receipts in the real offline DOM adapter."""
import shutil
import unittest

import test_v6_scoped_words_ui as scoped
import test_v6_term_report_ui as terms


SETUP=scoped.SETUP+r"""
const selectedDay='2026-07-20',selection={start_date:selectedDay,end_date:selectedDay,ad_type:'SP',
  campaign_id:c,group_id:g};
const published='2026-12-16T08:00:00-08:00',productsAt='2026-12-16T07:39:50-08:00',
  wordsAt='2026-12-16T07:39:55-08:00';
const visible=node=>node instanceof Node?
  (node.tag==='details'&&!node.open?visible(node.nodes[0]):node.nodes.map(visible).join(' ')):String(node);
async function single(productSource='group',wordSource='group'){
  await window.PilotTermReport.mount(host,{...opts,release:1000000044,product:select,request:async(path,q)=>{
    assert.equal(path,'ads/product-terms');
    calls.push({...q});
    const received=wordSource!=='missing',group=wordSource==='group',exact=productSource==='group';
    const card={day:selectedDay,product_source:productSource,product_matched:true,
      product_observed_at:productsAt,product_after_release:false,product_intraday:false,product_status:'captured',
      status:received?'ready':'missing',rows:received?11:null,received_at:received?wordsAt:null,
      ...(group?{term_source:'group'}:{}),
      ...(group||exact?{product_incomplete:true,term_expected_groups:1,term_received_groups:received?1:0}:{})};
    const p={...select,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',covered_days:1,
      matched_days:1,available_days:received?1:0,openapi_days:Number(productSource==='openapi'),
      mcp_days:Number(productSource==='mcp'),mcp_intraday_days:0,mcp_after_release_days:0,
      ...(group||exact?{group_days:Number(exact),term_group_days:Number(group)}:{})};
    return {...payload(q),release_id:1000000044,product:p,published_at:published,after_release:false,
      status:!received?'unavailable':group||exact?'partial':'ready',days:[card],expected_days:1,
      covered_days:Number(received),closed_days:Number(received),intraday_days:0,observed_at:card.received_at,
      items:received?[{...query,source_rows:1,observed_days:1,linked_dates:[selectedDay],
        first_observed:selectedDay,last_observed:selectedDay}]:[],total:Number(received)};
  }},selection);
  assert.ok(at('coverage')&&!at('retry'),text('results'));
}
"""


@unittest.skipUnless(shutil.which("node"),"requires Node.js")
class TermCoverage(unittest.TestCase):
    def scene(self,code):
        terms.DailySearchReport.run_js(self,SETUP+code)

    def test_fixed_one_day_does_not_warn_about_absent_account_feeds(self):
        self.scene(r"""
await single();
const summary=visible(at('scope-summary'));
assert.match(summary,/SP 本组回执.*商品已关联 1 \/ 1 天.*推广商品 · 定向 1 天.*原词 · 定向 1 天.*逐日回执/);
assert.doesNotMatch(summary,/OpenAPI|MCP|未取齐|缺回执|未核实|整店|推广商品发布后/);
assert.ok(!at('scope-summary').nodes.some(n=>n.className?.includes('warn')));
assert.equal(host.all('partial-scope').length,1);
assert.match(text('partial-scope'),/已核实关联日.*组内原词小计.*默认归因.*不分摊给子体/);
assert.doesNotMatch(text('results'),/OpenAPI 0 天|MCP 补充 0 天|本组含定向回执/);
assert.equal(at('group-scope').parent,at('coverage'));
assert.match(text('receipts'),/2026-07-20.*07:39:55.*定向组名册.*07:39:50.*本组已关联.*定向组原词.*已取 1 \/ 1 组/);
assert.doesNotMatch(text('receipts'),/全店原始行数/);
assert.equal(text('term'),query.query);
assert.equal(calls.length,1);
assert.deepEqual([calls[0].campaign_id,calls[0].group_id,calls[0].start_date,calls[0].end_date],
                 [c,g,selectedDay,selectedDay]);
""")

    def test_receipt_origins_are_independent_and_zero_source_counts_are_omitted(self):
        self.scene(r"""
for(const source of ['openapi','mcp']){
  await single(source,'group');
  assert.equal(text('product-sources'),'推广商品 · 共用 1 天');
  assert.equal(text('term-sources'),'原词 · 定向 1 天');
  assert.match(text('coverage'),source==='openapi'?/OpenAPI 1 天/:/MCP 补充 1 天/);
  assert.doesNotMatch(text('results'),/OpenAPI 0 天|MCP 补充 0 天/);
}
await single('group','common');
assert.equal(text('product-sources'),'推广商品 · 定向 1 天');
assert.equal(text('term-sources'),'原词 · 共用 1 天');
assert.match(text('receipts'),/共用原词回执/);
await single('mcp','common');
assert.ok(!at('group-scope')&&!at('partial-scope'));
assert.match(text('results'),/共用 · MCP 补充 1 天/);
assert.doesNotMatch(text('results'),/OpenAPI 0 天/);
""")

    def test_missing_terms_are_distinct_from_no_activity(self):
        self.scene(r"""
await single('group','missing');
assert.equal(text('term-sources'),'原词 · 缺回执 1 天');
assert.match(at('term-sources').className,/warn/);
assert.match(text('receipts'),/缺原词回执.*已取 0 \/ 1 组/);
assert.match(text('empty'),/没有可用回执/);
assert.doesNotMatch(text('empty'),/没有搜索|零花费|无匹配原词/);
assert.ok(!at('term')&&!at('targets'));
""")

    def test_mixed_interval_keeps_live_and_incomplete_group_hints_and_daily_evidence(self):
        self.scene(r"""
await mount(d=>{d.days[6].product_incomplete=true;});
assert.equal(text('product-sources'),'推广商品 · 定向 4 天 · 共用 2 天 · 缺回执 1 天');
assert.equal(text('term-sources'),'原词 · 定向 3 天 · 共用 2 天 · 缺回执 2 天');
const summary=visible(at('scope-summary'));
assert.match(summary,/来源组原词未取齐 1 天.*商品关联待核 1 天.*推广商品盘中 1 天.*原词盘中 1 天/);
assert.match(text('receipts'),/已取 1 \/ 2 组/);
assert.match(text('coverage'),/OpenAPI 1 天.*MCP 补充 1 天.*版本发布后采集/);
assert.equal(at('coverage').tag,'details');
assert.equal(calls.length,1);
await press('term');
assert.ok(at('scope-summary')&&at('targets')&&at('word'));
await press('back');
assert.equal(text('term'),query.query);
""")
