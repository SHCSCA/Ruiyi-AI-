"""Read-only PC scenarios for rolling product-day receipts and OpenAPI scope labels."""
import shutil
import unittest

import test_v6_window_checks_ui as windows


ROLL = r"""
const rolling={first:'2026-11-02',last:'2026-11-04',service_day:'2026-11-04',
  fixed_through:'2026-11-01',single_receipt_days:3,carried_days:1,recent_single_receipts:[],
  observations:[{day:'2026-11-04',received_at:testTime},{day:'2026-11-03',received_at:'2026-11-03T23:00:00-08:00'},
    {day:'2026-11-02',received_at:'2026-11-04T05:58:30-08:00'}]};
const pending=(days,n=2,c=1)=>record(days,'pending',{single_receipt_days:n,carried_days:c});
const dates=Array.from({length:60},(_,i)=>new Date(Date.parse('2026-11-03')-i*86400000).toISOString().slice(0,10));
const fixture=(release,patch={})=>snapshots(release,{server_today:'2026-12-10',rolling_window:rolling,
  start_date:'2025-11-01',closed_coverage:{days:368,native:368,matched:365},
  window_checks:[pending(1,1),pending(7),pending(30,3)],...patch});
const dataRows=()=>dates.map((day,i)=>({day,age:i+1,
  status:['carried','single','conflict','extracted','unavailable','unconfirmed','fresh'][i]||'earlier',
  received_at:day+'T23:00:00-08:00',source_release:396-i,reason:i?'manual':'intraday',
  changed_fields:i===1?3:0,fields:i>=6?18:null,children:i>=6?1659:null,checked_at:testTime,other_received_at:testTime}));
const apiRead=fetch;
let records=dataRows();
const settings={configured:false,registered_profiles:0};
fetch=async(url,opt)=>{
  const path=url.pathname.slice('/api/v2/'.length);
  const payload=path==='sync/rechecks'?{items:records,as_of:pinned.published_at,service_day:rolling.service_day}:
    path==='audit/interfaces'?{authorization:settings,items:[],as_of:pinned.published_at,contract_verified_count:66,contract_complete:true}:
    path==='audit/campaign-coverage'?settings:null;
  if(!payload)return apiRead(url,opt);
  assert.equal(opt.method,'GET');
  assert.equal(url.searchParams.get('release_id'),String(pinned.release_id));
  return {ok:true,status:200,json:async()=>({...payload,release_id:pinned.release_id})};
};
document.querySelectorAll=()=>[];
globalThis.matchMedia=()=>({matches:false});
const table=()=>nodes['ry-table'].innerHTML;
const dayPanel=()=>nodes['ry-day-detail'].innerHTML;
pinned=fixture(397);
"""


@unittest.skipUnless(shutil.which('node'), 'Requires Node.js for receipt presentation')
class SyncReceipts(unittest.TestCase):
    run_js = windows.WindowChecks.run_js

    def test_historical_windows_use_pinned_counts_after_the_live_clock_has_moved(self):
        self.run_js(ROLL + r"""
await load();
status(1,'carried');status(7,'single');status(30,'single');
assert.equal(badge().textContent,'单批');
assert.match(badge().title,/含 3 天单批/);
assert.doesNotMatch(badge().title,/待核对/);
assert.match(html(),/对应滚动期 2026-11-02 至 2026-11-04/);
assert.match(html(),/最近 3 天计划按小时更新/);
assert.match(html(),/2026-11-01 及以前只读已存版本/);
assert.match(html(),/其中 1 天沿用盘中快照/);
assert.match(html(),/双回执一致 365 天/);
assert.match(html(),/368 \/ 368 天/);
assert.match(nodes.headerLastSync.textContent,/2026-11-04 回包/);
assert.doesNotMatch(nodes.headerLastSync.textContent,/今日回包/);
assert.ok(!html().includes('data-ry="window-check"'));
pinned=fixture(404,{server_today:'2026-11-04',window_checks:[pending(1,1,0),pending(7,2,0),pending(30,2,0)]});
await load();
assert.match(nodes.headerLastSync.textContent,/今日回包 11-04 06:00:12/);
assert.equal(badge().textContent,'单批');
""")

    def test_independent_conflict_and_invalid_counts_cannot_be_replaced_by_single_badges(self):
        self.run_js(ROLL + r"""
pinned=fixture(398,{window_checks:[pending(1,1),record(7,'different',{single_receipt_days:2}),pending(30)]});
await load();status(7,'different');assert.equal(badge().textContent,'有差异');
assert.equal((html().match(/data-ry="window-check"/g)||[]).length,1);
for(const [n,c] of [[1,2],[1,-1],[31,0],['2',0],[null,null]]) {
  pinned=fixture(399,{window_checks:[record(1,'matched'),pending(7),pending(30,n,c)]});
  await load();status(30,'invalid');assert.equal(badge().textContent,'需复核');
}
pinned=fixture(400,{rolling_window:{...rolling,recent_single_receipts:[until]},
  window_checks:[pending(1,0,0),record(7),record(30)]});
await load();status(1,'pending');assert.equal(badge().textContent,'待核');
pinned=fixture(401,{window_checks:[pending(1,1),pending(7,1),pending(30,1)]});
await load();assert.equal(badge().textContent,'快照');
""")

    def test_calendar_starts_on_yesterday_and_discloses_only_real_evidence(self):
        self.run_js(ROLL + r"""
await load();
await click('tab','rechecks');
assert.match(table(),/<h3>2026-11-03<\/h3>/);
assert.match(table(),/最后一次成功发布的盘中快照/);
assert.doesNotMatch(table(),/待核或有差异|当日双核 0|双份原包未核对一致|data-ry="pair-day"/);
assert.equal((table().match(/data-ry="calendar-day"/g)||[]).length,60);
for(const [i,label] of [[1,'滚动单批'],[2,'回执有差异'],[3,'仅有提取件'],[4,'原包未通过校验'],[5,'无有效独立核对']]){
  await click('calendar-day',dates[i]);
  assert.ok(dayPanel().includes(label));
  assert.ok(!dayPanel().includes('data-ry="pair-day"'));
  if(i===1)assert.ok(dayPanel().includes('较上版 3 项字段变化')&&dayPanel().includes('未做独立对账'));
}
await click('calendar-day',dates[6]);
assert.match(dayPanel(),/发布日双核/);assert.match(dayPanel(),/data-ry="pair-day"/);
pinned=fixture(398);await load();
assert.match(table(),/<h3>2026-11-03<\/h3>/);
records=dataRows().map(x=>({...x,status:'single'}));
await click('tab','rechecks');
assert.doesNotMatch(table(),/双核一致 0|当日双核 0/);
assert.match(table(),/滚动单批 58 天/);
""")

    def test_openapi_registration_is_not_a_claim_about_the_independent_feed(self):
        self.run_js(ROLL + r"""
await load();await click('tab','coverage');
assert.match(table(),/OpenAPI 广告调度登记未就绪/);
assert.match(table(),/独立 MCP 采集另行核对/);
assert.doesNotMatch(table(),/当前账号授权未核准/);
await click('roster');
assert.match(dialog.innerHTML,/OpenAPI 广告调度登记未就绪/);
assert.doesNotMatch(dialog.innerHTML,/自动调度不采集该店广告/);
await click('close');settings.configured=true;settings.registered_profiles=1;
await click('tab','coverage');
assert.match(table(),/OpenAPI 广告调度已登记 1 个档案/);
""")
