"""Offline SP receipt calendar: render the production execution path, no API calls."""
import unittest

import test_v6_native_operations_ui as ui


SCENE = r"""
const roles=['campaigns','adGroups','productAds','keywords','targets','negativeKeywords','negativeTargets'];
const issue=(at='2026-11-02T11:57:31-08:00')=>({code:102,at,page:1,reason:'parameter'});
const received=(day,at=real.published_at)=>({day,
  parts:roles.map(part=>({part,status:'captured',received_at:at}))});
const absent=day=>({day,parts:roles.map(part=>({part,status:'missing',received_at:null}))});
const mixed=()=>{
  const start=received(real.start_date);
  start.parts[1].status='empty';
  Object.assign(start.parts[6],{status:'missing',received_at:null,rejection:issue()});
  const prev=received(real.days[0]);
  prev.parts[2].received_at='2026-11-02T02:31:41-08:00';
  prev.parts[2].latest_failed_refresh=issue();
  return [start,prev,received(real.end_date)];
};
const standalone=(days,extra={})=>{
  const d={...envelope(),start_date:days[0].day,end_date:days.at(-1).day,native_receipt_days:days,...extra};
  delete d.native_operations;
  return d;
};
const show=d=>{
  const p=panel();
  host.replaceChildren(window.PilotNativeOperations.render(d,p,()=>active));
  return p;
};
"""


@unittest.skipUnless(ui.NODE,"requires Node.js")
class ReceiptUI(unittest.TestCase):
    def scene(self, body):
        ui.NativeOperationsUi().scene(SCENE+body)

    def test_no_openapi_rows_still_explain_rejections_without_hiding_mcp(self):
        self.scene(r"""
window.RuiyiFocus={enabled:true,release_kind:'focus'};
const today=absent(real.end_date);
for(const p of today.parts)p.rejection=issue();
for(const reason of ['missing_execution_receipts','missing_source_schema']){
  const data=standalone([today],{reason});
  let calls=0;
  await window.PilotExecution.mount(host,{store:data.store_id,stage:data.stage,release:data.release_id,
    request:async path=>{assert.equal(path,'ads/execution-evidence');calls++;return data;}
  },scope(data));
  assert.ok(at('coverage').open);
  assert.match(text('coverage'),/OpenAPI 操作日志.*已核回执 0 \/ 1 天.*缺完整回执 1 天/);
  assert.match(text('date-row'),/已收 0 \/ 7 类.*7 类返回 102/);
  assert.equal(host.all('receipt-part').length,7);
  assert.deepEqual(host.all('receipt-part').map(p=>p.attrs['data-part']),roles);
  for(const part of host.all('receipt-part'))
    assert.match(part.textContent,/缺回执.*返回 102.*参数错误.*第 1 页.*拒绝登记\s+2026-11-02 11:57:31 -08:00/);
  assert.doesNotMatch(text('coverage'),/0 条操作|当日无匹配/);
  assert.equal(ids().length,0);assert.equal(host.all('pick-day').length,0);
  assert.match(host.textContent,/MCP 补充记录/);
  assert.match(host.textContent,/投放快照只说明当时的设置/);
  assert.match(text('receipt-part'),/参数错误 · 第 1 页/);
  assert.equal(window.PilotNativeOperations.fieldSelection(data).native,false);
  press('receipt-toggle');assert.equal(host.all('receipt-part').length,0);
  press('receipt-toggle');assert.equal(host.all('receipt-part').length,7);
  assert.equal(calls,1);
}
""")

    def test_partial_day_and_post_receipt_rejection_preserve_the_ledger(self):
        self.scene(r"""
const d={...envelope(source()),native_receipt_days:mixed()};
const p=show(d);
assert.equal(ids().length,4,host.textContent);
assert.match(text('coverage'),/已核回执 2 \/ 3 天.*缺完整回执 1 天.*刷新被拒 · 1 天/);
assert.match(text('date-row'),/盘中.*已收 7 \/ 7 类/);
assert.match(at('date-row',1).textContent,/已收 7 \/ 7 类.*1 类刷新被拒.*2026-11-02 12:00:00/);
assert.match(at('date-row',2).textContent,/已收 6 \/ 7 类.*空表 1 类.*1 类返回 102/);
assert.match(text('receipt-parts'),/2026-11-01.*推广商品.*02:31:41 -08:00.*刷新被拒 102.*11:57:31 -08:00/);
assert.equal(at('receipt-toggle',1).attrs['aria-expanded'],'true');
press('receipt-gaps');assert.ok(at('date-row').hidden);
assert.ok(!at('date-row',1).hidden&&!at('date-row',2).hidden);
press('receipt-toggle',2);
assert.match(text('receipt-parts'),/2026-10-31.*广告组.*空表.*否定投放.*缺回执/);
assert.equal(at('receipt-toggle',1).attrs['aria-expanded'],'false');
assert.equal(at('receipt-toggle',2).attrs['aria-expanded'],'true');
assert.equal(ids().length,4);
change('day','2026-11-01');assert.equal(ids().length,2);
press('inspect-day');assert.match(text('receipt-parts'),/2026-11-01.*刷新被拒/);
change('day','2026-10-31');
assert.equal(ids().length,0);assert.match(text('summary'),/缺完整回执/);
assert.doesNotMatch(text('summary'),/0 条操作/);
press('inspect-day');assert.match(text('receipt-parts'),/2026-10-31.*缺回执/);
press('receipt-gaps');assert.ok(!at('date-row').hidden);
press('pick-day',0);assert.equal(at('day').value,real.end_date);
assert.equal(ids().length,2);assert.ok(p.isConnected);
assert.equal(window.PilotNativeOperations.fieldSelection(d).day,real.end_date);
active=false;
const before=text('receipt-parts');press('receipt-toggle',0);assert.equal(text('receipt-parts'),before);
""")

    def test_recovered_parts_do_not_increase_gaps_or_hide_successful_empty_reports(self):
        self.scene(r"""
const parts=mixed();
delete parts[1].parts[2].latest_failed_refresh;
Object.assign(parts[2].parts[0],{recovered_after_rejection:{...issue(),private:'PRIVATE'}});
Object.assign(parts[2].parts[1],{status:'empty',recovered_after_rejection:{...issue(),page:2}});
render(source(),{native_receipt_days:parts});
assert.match(text('date-row'),/盘中.*已收 7 \/ 7 类.*空表 1 类/);
assert.doesNotMatch(text('date-row'),/102|刷新被拒/);
assert.equal(ids().length,4);
press('receipt-gaps');
assert.ok(at('date-row').hidden&&at('date-row',1).hidden&&!at('date-row',2).hidden);
press('receipt-gaps');press('receipt-toggle',0);
assert.equal(host.all('receipt-recovered').length,2);
assert.match(text('receipt-part'),/已收.*12:00:00 -08:00.*曾返回 102，后续已收.*参数错误.*拒绝登记.*11:57:31 -08:00/);
assert.match(at('receipt-part',1).textContent,/空表.*曾返回 102，后续已收空表.*第 2 页/);
assert.doesNotMatch(text('receipt-parts'),/PRIVATE|刷新被拒/);
change('day',real.end_date);
assert.equal(ids().length,2);
assert.ok(!at('inspect-day'));
""")

    def test_repeated_hour_displays_offsets_and_a_held_day_is_not_a_missing_day(self):
        self.scene(r"""
const n=source(),d='2026-11-01',parts=mixed();
render(n);
assert.match(at('event',2).nodes[0].textContent,/01:10:01 -08:00/);
assert.match(at('event',3).nodes[0].textContent,/01:50:01 -07:00/);
for(const section of [n,n.operations]){
  section.days=section.days.filter(x=>x!==d);
  section.receipts=section.receipts.filter(x=>x.day!==d);
  section.items=section.items.filter(x=>x.day!==d);
  section.total=section.items.length;
}
n.unique_events=2;n.first_day=n.days[0];
parts[1].parts[0]={part:'campaigns',status:'unverified',received_at:null};
delete parts[1].parts[2].latest_failed_refresh;
render(n,{native_withheld_days:[d],native_receipt_days:parts});
change('day',d);
assert.match(text('summary'),/时区待核.*核对回拨日回执/);
assert.doesNotMatch(text('summary'),/查看缺失类别|缺完整回执|0 条/);
press('inspect-day');assert.match(text('receipt-parts'),/11-01.*广告活动.*待核实/);
change('day',real.start_date);
assert.match(text('summary'),/缺完整回执.*查看缺失类别/);
""")

    def test_recovered_refresh_order_is_absolute_and_only_validated_fields_are_accepted(self):
        self.scene(r"""
const d=standalone([absent('2026-11-01')],{published_at:'2026-11-01T02:40:00-08:00'});
const item=d.native_receipt_days[0].parts[0];
Object.assign(item,{status:'captured',received_at:'2026-11-01T01:02:00-08:00',
  recovered_after_rejection:issue('2026-11-01T01:51:00-07:00')});
show(d);
assert.match(text('receipt-part'),/01:02:00 -08:00.*后续已收.*01:51:00 -07:00/);
assert.match(text('date-row'),/01:02:00 -08:00/);
for(const patch of [
  {rejection:issue()},{latest_failed_refresh:issue()},{status:'missing',received_at:null},
  {recovered_after_rejection:issue(item.received_at)},
  {recovered_after_rejection:issue('2026-11-01T01:50:00-08:00')},
  {recovered_after_rejection:issue('2026-10-31T23:30:00-07:00')},
  {recovered_after_rejection:{...item.recovered_after_rejection,reason:'PRIVATE'}}
]){
  const changed=structuredClone(d);
  Object.assign(changed.native_receipt_days[0].parts[0],patch);
  show(changed);
  assert.ok(at('receipt-error')&&!at('receipt-recovered'));
  assert.doesNotMatch(host.textContent,/PRIVATE|后续已收/);
}
d.campaign_access=false;
show(d);assert.ok(!at('coverage')&&!at('receipt-recovered'));
""")

    def test_empty_report_no_matching_event_and_missing_day_are_distinct(self):
        self.scene(r"""
const n=none(source()),r=mixed();
for(const x of [n,n.operations]){
  x.receipts[0].basis='daily';x.receipts[0].empty=true;
  x.receipts[1].basis='daily';x.receipts[1].empty=false;
}
for(const p of r[1].parts){p.status='empty';delete p.latest_failed_refresh}
render(n,{native_receipt_days:r});
assert.match(at('date-row',0).textContent,/当日无匹配/);
assert.match(at('date-row',1).textContent,/单日原件为空.*空表 7 类/);
assert.match(at('date-row',2).textContent,/缺完整回执/);
assert.doesNotMatch(at('date-row',2).textContent,/当日无匹配|单日原件为空/);
assert.ok(!at('error'));
""")

    def test_year_is_bounded_and_only_one_set_of_parts_is_rendered(self):
        self.scene(r"""
const year=Array.from({length:365},(_,i)=>absent(new Date(Date.parse(real.end_date)+(i-364)*86400000).toISOString().slice(0,10)));
year[0].parts[0].status='needs_close';
const d=standalone(year);
show(d);
assert.equal(host.all('date-row').length,365);
assert.equal(host.all('receipt-part').length,7);
assert.match(text('coverage'),/缺完整回执 365 天/);
press('receipt-toggle',364);
assert.match(text('receipt-parts'),/待闭日回执/);
assert.equal(host.all('receipt-part').length,7);
const held=standalone([absent('2026-11-01')],{native_withheld_days:['2026-11-01']});
show(held);assert.match(text('coverage'),/时区待核 1 天/);
assert.doesNotMatch(text('coverage'),/缺完整回执 1 天/);
assert.match(text('withheld'),/时钟回拨/);
""")

    def test_fold_rejections_order_by_absolute_time_group_only_has_no_account_hints(self):
        self.scene(r"""
const d=standalone([absent('2026-11-01')],{published_at:'2026-11-01T02:40:00-08:00'});
Object.assign(d.native_receipt_days[0].parts[0],{status:'captured',received_at:'2026-11-01T01:51:00-07:00',
  latest_failed_refresh:issue('2026-11-01T01:02:00-08:00')});
show(d);
assert.match(text('receipt-parts'),/01:51:00 -07:00.*刷新被拒 102.*01:02:00 -08:00/);
d.campaign_access=false;
const p=show(d);
assert.ok(p.isConnected);assert.ok(!at('coverage'));assert.doesNotMatch(host.textContent,/102|01:51/);
assert.deepEqual(window.PilotNativeOperations.fieldSelection(d),{native:false,campaign:false});
""")

    def test_invalid_explanations_cannot_expose_messages_or_unverified_days(self):
        self.scene(r"""
for(const bad of [
  r=>r.reverse(),r=>r.pop(),r=>r[0].parts.reverse(),r=>r[0].parts.pop(),
  r=>r[1].parts[0].part='PRIVATE',r=>r[1].parts[0].status='PRIVATE',
  r=>r[0].parts[6].rejection.reason='PRIVATE',r=>r[0].parts[6].rejection.page=0,
  r=>r[0].parts[6].rejection.code=429,r=>r[0].parts[6].rejection.at='2026-11-02T12:00:01-08:00',
  r=>r[0].parts[6].rejection.at='2026-10-31T11:01:01-07:00',
  r=>r[0].parts[6].latest_failed_refresh=issue(),
  r=>r[1].parts[2].latest_failed_refresh.at=r[1].parts[2].received_at,
  r=>r[1].parts[2].latest_failed_refresh.at='2026-11-02T12:01:00-08:00',
  r=>r[1].parts[2].rejection=issue(),r=>r[2].parts[0].received_at='2026-11-02T12:00:03-08:00',
  r=>r[0]=received(real.start_date),r=>r[1]=absent(real.days[0]),
  r=>r[1]=received(real.days[0],'2026-11-02T08:00:00-08:00')
]){
 const r=mixed();bad(r);
 const p=render(source(),{native_receipt_days:r});
 assert.ok(p.isConnected&&!at('receipt-part'),String(bad));
 assert.match(text('receipt-error'),/分项回执未能核实/);
 assert.equal(ids().length,4);
 assert.ok(!at('error'));
 assert.doesNotMatch(host.textContent,/PRIVATE/);
}
for(const changes of [{store_id:'PRIVATE'},{release_id:8},{campaign_id:''},{ad_type:'SB'},
 {timezone:'UTC'},{stage:'release'},{start_date:'2026-11-33'}]){
 const p=show(standalone([absent(real.end_date)],changes));
 assert.ok(p.isConnected&&!at('receipt-part'));
 assert.match(text('receipt-error'),/分项回执未能核实/);
}
const broken=source();broken.days.reverse();
const original=render(broken,{native_receipt_days:mixed()});
assert.ok(original.isConnected&&at('error')&&!at('receipt-part')&&!ids().length);
""")
