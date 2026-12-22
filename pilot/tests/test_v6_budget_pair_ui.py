"""Offline PC rendering of paired SP budget records and campaign-only fields."""
from unittest import TestCase, skipUnless
from unittest.mock import patch

import test_v6_native_operations_ui as ledger


WALL = "2026-11-01T01:33:44"
AT = WALL + "-08:00"


def budget(n, source="history", before="20", after="30.00", *, at=AT, extra=()):
    return ledger.origin(n, at, "campaigns", "update",
                         [("BUDGET_AMOUNT", before, after), *extra], source=source)


@skipUnless(ledger.NODE, "requires local Node.js")
class BudgetPairUi(TestCase):
    def scene(self, records, script):
        # The projection and value redaction are the same as in the desktop API.
        data = ledger.sample()
        data["items"], data["operations"]["items"] = [], []
        data["unique_events"] = len(records)
        for entry in records:
            amount, detail = ledger.native._event(ledger.SCOPE, ledger.C, ledger.G, True, entry)
            if amount:
                data["items"].append(ledger.public(amount))
            if detail:
                data["operations"]["items"].append(ledger.public(detail))
        for part in (data, data["operations"]):
            part["total"] = len(part["items"])
        with patch.object(ledger, "sample", return_value=data):
            ledger.NativeOperationsUi().scene(script)

    def test_keeps_both_originals_and_recomputes_visible_pair_count(self):
        self.scene([budget(1, "TimingTactics", "020.00", "30.0"), budget(2)], r"""
render();
assert.equal(ids().length,2,host.textContent);
assert.deepEqual(new Set(ids()),new Set([eventId(1),eventId(2)]));
assert.match(text('summary'),/已载入 2 条操作.*其中分时 1 条.*同秒同额 1 对/);
for(const [index,e] of host.all('event').entries()){
  const timed=e.attrs['data-event-id']===eventId(1);
  assert.match(e.nodes[0].textContent,/\$20\.00.*\$30\.00/);
  if(timed)assert.match(e.nodes[1].textContent,/\$020\.00.*\$30\.0/);
  assert.match(e.nodes[0].textContent,timed ? /分时策略.*同秒同额/ : /历史记录.*同秒同额/);
  assert.match(e.nodes[1].textContent,timed ? /另一来源.*历史记录.*第\s*2\s*行/ : /另一来源.*分时策略.*第\s*1\s*行/);
  assert.match(e.textContent,/两条原始日志保留.*执行次数待核/);
  assert.doesNotMatch(e.textContent,/已生效|执行成功/);
}
for(const [s,id] of [['分时策略',1],['历史记录',2]]){
  change('source',s);
  assert.deepEqual(ids(),[eventId(id)]);
  assert.doesNotMatch(text('results'),/同秒同额|另一来源/);
}
press('reset');
change('kind','budget');
assert.match(text('summary'),/同秒同额 1 对/);
at('search').value='淋浴 1';at('search').oninput();
assert.deepEqual(ids(),[eventId(1)]);
assert.doesNotMatch(text('results'),/同秒同额|另一来源/);
press('reset');assert.match(text('summary'),/同秒同额 1 对/);
""")

    def test_no_guess_on_fold_missing_values_or_ambiguous_candidates(self):
        self.scene([budget(1, "TimingTactics"),budget(2)], r"""
const badPair=n=>{
  render(n);
  assert.ok(!at('error'),host.textContent);
  assert.equal(ids().length,n.unique_events);
  assert.doesNotMatch(text('results'),/同秒同额|另一来源/);
};
for(const edit of [
  x=>x.occurred_at=x.occurred_at.replace('-08:00','-07:00'),
  x=>{x.local_time=x.local_time.replace(':44',':45');x.occurred_at=x.occurred_at.replace(':44',':45');},
  x=>x.before=null,x=>x.after=null,x=>x.before='19.999999999999',x=>x.after='30.000000000001',
  x=>x.source='网页操作',x=>x.source='其他来源',x=>x.source_change='create',
  x=>x.action_types.push('PLACEMENT_ADJUST'),
  x=>{x.source='分时策略';x.action_types=['DAYPART_BUDGET'];}
]){
  const n=source();edit(n.items[1]);badPair(n);
}
for(const which of [0,1]){
  const n=source();
  n.items.push({...n.items[which],event_id:eventId(3),row:3,target_label:'third'});
  n.total++;n.unique_events++;
  badPair(n);
  at('search').value='淋浴';at('search').oninput();
  assert.equal(ids().length,2);
  assert.doesNotMatch(text('results'),/同秒同额|另一来源/);
}
const identical=source();identical.items.forEach(x=>x.after='20.000');
badPair(identical);
const wrongCampaign=source();
wrongCampaign.items[1].campaign_id=wrongCampaign.items[1].object_id='104';
render(wrongCampaign);
assert.ok(at('error')&&!at('event'));
const noRights=source();noRights.campaign_access=false;
render(noRights,{campaign_access:false});
assert.ok(at('error')&&!at('event'));
""")

    def test_decimal_equality_is_exact_and_a_multi_field_row_is_not_a_peer(self):
        same_second = "2026-11-02T09:27:15-08:00"
        self.scene([
            budget(1, "TimingTactics", "0", "1000000000000000.000000000001"),
            budget(2, "history", "0.00", "1000000000000000.000000000002"),
            budget(3, "TimingTactics", "0.00", "15.030", at=same_second),
            budget(4, "history", "0", "15.03", at=same_second,extra=[("IN_BUDGET","true","false")]),
        ], r"""
render();
assert.equal(ids().length,4,host.textContent);
assert.doesNotMatch(text('results'),/同秒同额|另一来源/);
change('kind','budget_state');
assert.deepEqual(ids(),[eventId(4)]);
assert.match(text('results'),/预算内标记.*是（true）.*否（false）/);
change('kind','budget');
assert.equal(ids().length,4);
assert.doesNotMatch(text('results'),/同秒同额/);
""")

    def test_large_portfolio_and_budget_state_are_not_currency_or_totals(self):
        def field(n, name, before, after):
            return ledger.origin(n, AT, "campaigns", "update", [(name, before, after)],source="history")
        self.scene([
            field(1, "IN_BUDGET", "false", "true"),
            field(2, "PORTFOLIO_ID", "9007199254740993", "9007199254740994"),
            field(3, "START_DATE", "20261031", "20261101"),
        ], r"""
render();
assert.equal(ids().length,3,host.textContent);
assert.match(text('results'),/预算内标记.*否（false）.*是（true）/);
assert.match(text('results'),/广告组合 ID.*9007199254740993.*9007199254740994/);
assert.match(text('results'),/开始日期.*2026-10-31.*2026-11-01/);
assert.doesNotMatch(text('results'),/同秒同额|\$|预算调整|分时预算/);
change('kind','budget_state');
assert.deepEqual(ids(),[eventId(1)]);
assert.match(text('results'),/IN_BUDGET.*不参与预算金额统计/);
change('kind','budget');assert.equal(ids().length,0);
change('kind','other');assert.deepEqual(new Set(ids()),new Set([eventId(2),eventId(3)]));
for(const [label,value] of [['预算内标记','1'],['广告组合 ID','12@3'],['开始日期','2026-11-01']]){
  const n=source(),e=n.operations.items.find(e=>e.fields[0].label===label);
  e.fields[0].after=value;render(n);assert.ok(at('error')&&!at('event'));
}
const n=source(),e=n.operations.items[0];
Object.assign(e,{object_type:'keyword',object_id:'876',group_id:n.group_id});
render(n);assert.ok(at('error')&&!at('event'));
""")

    def test_truncated_ledger_cannot_establish_a_unique_pair(self):
        self.scene([budget(1,"TimingTactics"),budget(2)],r"""
const n=source();
for(let i=3;i<=5000;i++){
  n.items.push({...n.items[0],event_id:eventId(i),row:i,before:String(i+100)});
}
n.unique_events=n.total=5001;n.truncated=true;render(n);
assert.ok(at('truncated')&&!at('error'));
at('search').value='淋浴 2';at('search').oninput();
assert.deepEqual(ids(),[eventId(2)]);
assert.doesNotMatch(text('results'),/同秒同额|另一来源/);
assert.doesNotMatch(text('panel'),/同秒同额的预算日志/);
""")
