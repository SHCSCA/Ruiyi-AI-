"""PC budget evidence is scoped by campaign, selected day and original source."""
from unittest import TestCase,skipUnless
from test_v6_native_operations_ui import NODE
import test_v6_execution_ui as mcp
import test_v6_budget_pair_ui as budgets


@skipUnless(NODE,"requires Node.js")
class TimingDisplay(TestCase):
    def test_success_is_limited_to_separately_verified_daily_mcp_receipts(self):
        budgets.ledger.NativeOperationsUi().scene(r"""
const n=source(),day=n.end_date;
n.start_date=day;n.days=[day];n.receipts=[n.receipts[1]];
n.operations.days=[day];n.operations.receipts=n.receipts;
n.first_day=day;n.items=[n.items[0],n.items[1]];
n.operations.items=n.operations.items.filter(x=>x.day===day);
n.total=n.items.length;n.operations.total=n.operations.items.length;
n.unique_events=2;n.status='ready';
const event={day,ad_type:'SP',kind:'budget',source:'分时策略',campaign_id:n.campaign_id,
  object_id:n.campaign_id,group_id:null,object_type:'campaign',time_ambiguous:false,
  received_at:n.observed_at,event_id:'one',success:true,changed:true};
const opts={start_date:day,status:'ready',observed_at:n.observed_at,total:2,truncated:false,
  items:[event,{...event,event_id:'two',changed:false}]};
render(n,opts);
assert.ok(at('mcp-budget-results'),host.textContent);
assert.match(text('mcp-budget-results'),/成功 2.*金额变动 1 条.*未变 1 条/);
assert.match(text('event'),/结果未知/);
for(const wrong of [{truncated:true},{items:[event,event]},{status:'unavailable'},
  {items:[event,{...event,event_id:'three',campaign_id:'1'}]},
  {items:[event,{...event,event_id:'four',time_ambiguous:true}]}]){
 render(n,{...opts,...wrong});assert.ok(!at('mcp-budget-results'));
}
""")

    def test_budget_extrema_never_sum_or_fill_null_and_follow_filters(self):
        budgets.BudgetPairUi().scene([
            budgets.budget(1,"TimingTactics","045.00","1.00"),
            budgets.budget(2,"history","45.0","1"),
            budgets.budget(3,"TimingTactics",None,"0.00001",at="2026-11-02T09:27:15-08:00")],r"""
render();
assert.match(text('budget-range'),/日志所见.*\$0\.00001 – \$45\.00.*仅含已取得的数值/);
change('day','2026-11-01');
assert.match(text('budget-range'),/\$1\.00 – \$45\.00/);
press('budget-only');
assert.equal(at('kind').value,'budget');
assert.equal(ids().length,2);
press('budget-only');
assert.equal(at('kind').value,'');
change('source','网页操作');
assert.ok(!at('budget-range'));
press('reset');change('level','group');assert.ok(!at('budget-range'));
press('reset');change('day','2026-10-31');assert.ok(!at('budget-range'));
""")

    def test_exact_hourly_remaining_budget_and_isolated_openapi_ad_settings(self):
        settings=(mcp.ASSETS/"focus-settings.js").read_text(encoding="utf8")
        mcp.OperationTimeline().run_js(settings+r"""
window.RuiyiFocus={enabled:true,release_kind:'focus'};
const q=scopedDay(d), x=timing(), published=d+'T17:35:00-08:00';
const facts={start_date:'2026-11-09',end_date:null,last_over_budget_at:'2026-12-10 23:02:10',
  audience_adjustments:[{type:'AUDIENCE_SEGMENT',segments:['BEHAVIOR_DYNAMIC'],percentage:'20'}]};
const point={ad_type:'SP',source:'lingxing-openapi',basis:'day_snapshot',day:d,
  campaign_id:c,group_id:g,release_id:meta.release_id,timezone:meta.timezone,currency:'USD',
  observed_at:d+'T09:08:03-08:00',group_observed_at:d+'T09:08:01-08:00',
  roster_observed_at:d+'T09:08:02-08:00',rule_definition:null,campaign_facts:facts,
  state:'enabled',group_state:'enabled',strategy:'manual',daily_budget:'19.00',default_bid:'0.36',
  placement_adjustments:[{placement:'placementTop',percentage:'25'}]};
Object.assign(x.observations[1],{campaign_facts:{...facts,strategy:'manual',snapshot_spend:'1.72',
  remaining_budget:'-0.72',over_budget:true}});
Object.assign(x.observations[0],{campaign_facts:{...facts,snapshot_spend:'0',remaining_budget:'0',over_budget:false}});
const show=()=>open(payload([event(1),bid(2)],{...q,campaign_access:true,timing_observations:x,
  day_budget:point,published_at:published,first_day:d,last_day:d}),q);
await show();
const primary=at('openapi-day-budget').textContent;
assert.match(primary,/搜索首页顶部 25%.*受众竞价.*\+20%/);
assert.doesNotMatch(primary,/快照已花费|剩余预算/);
const [late,early]=host.all('timing-observation').map(v=>v.textContent);
assert.match(late,/固定竞价.*快照已花费.*\$1\.72.*快照剩余预算.*−\$0\.72.*已超预算/);
assert.match(early,/快照已花费.*\$0\.00.*快照剩余预算.*\$0\.00.*未超预算/);
assert.doesNotMatch(early,/1\.72|0\.72/);
x.observations[1].campaign_facts={snapshot_spend:'not-money',remaining_budget:'--1',over_budget:'false'};
await show();
assert.doesNotMatch(host.all('timing-observation')[0].textContent,/快照已花费|剩余预算|未超预算|not-money/);
""")

    def test_real_adapters_reject_other_dates_and_show_template_zeros(self):
        mcp.OperationTimeline().run_js(r"""
window.RuiyiFocus={enabled:true,release_kind:'focus'};
const q=scopedDay(d), x=timing(), published=d+'T17:35:00-08:00';
const point={ad_type:'SP',source:'lingxing-openapi',basis:'day_snapshot',day:d,
  campaign_id:c,group_id:g,release_id:meta.release_id,timezone:meta.timezone,currency:'USD',
  observed_at:d+'T09:08:03-08:00',group_observed_at:d+'T09:08:01-08:00',
  roster_observed_at:d+'T09:08:02-08:00',rule_definition:null,
  state:'enabled',group_state:'enabled',strategy:'manual',daily_budget:'19.00',default_bid:'0.36',
  placement_adjustments:[{placement:'placementTop',percentage:'25'}]};
Object.assign(x.observations[1].templates[0],{is_valid:1,base_value_type:1,base_strategy:0,range_type:1,
  base_bid:'0.0000',base_top_percentage:'0.0000',base_product_page_percentage:'15.0',
  base_rest_search_percentage:null});
const show=day_budget=>open(payload([event(1),bid(2)],{...q,campaign_access:true,timing_observations:x,
  day_budget,published_at:published,first_day:d,last_day:d}),q);
await show(point);
assert.ok(at('openapi-day-budget'),text());
assert.match(at('openapi-day-budget').textContent,/日预算.*\$19\.00.*默认出价.*\$0\.36.*搜索首页顶部 25%/);
assert.match(at('template-facts').textContent,/有效性码.*1.*基准策略码.*0.*0\.0000 USD.*15\.0%.*其余搜索位置.*—/);
for(const patch of [{day:prev},{campaign_id:sibling},{group_id:'99'},{ad_type:'SB'},{currency:'GBP'},
    {release_id:meta.release_id+1},{rule_definition:{}},{state:'<tag>'},{daily_budget:'19<script>'},
    {observed_at:prev+'T23:50:00-08:00'},{roster_observed_at:d+'T17:35:01-08:00'},
    {group_observed_at:null,default_bid:'22'}]){
  await show({...point,...patch});
  assert.ok(!at('openapi-day-budget')&&at('openapi-day-error')&&at('timing'));
}
""")
