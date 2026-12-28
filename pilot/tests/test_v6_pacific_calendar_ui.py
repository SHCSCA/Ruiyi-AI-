"""Offline V5 clock, date controls and pinned-release coordination in a synthetic DOM."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const assert=require('node:assert/strict');
const pilotMode=true, MATRIX_COLS=[], DATE_PRESETS={}, events=[], calls=[], syncLoads=[], notices=[];
const state={activeTab:'sync',dailyParent:'ALL',dailyGranularity:'day',globalCategory:'ALL'};
const account={store_id:'fixture',release_id:7,stage:'preview'};
const dataset={v6Pg:'',v6Release:'7',pilotStart:'2026-01-01',pilotClosed:'2026-12-30',pilotToday:'2026-12-31'};
let wall=1e6, monotone=0, tick, wait, directory=false, empty=false, retry;
Date.now=()=>wall;
const performance={now:()=>monotone};
function setTimeout(callback,ms){
  if(ms>1000){retry={callback,ms};return 2;}
  tick=callback;wait=ms;return 1;
}
function clearTimeout(id){if(id===1)tick=undefined;if(id===2)retry=undefined;}
function element(){
  const classes=new Set();
  return {classList:{contains:k=>classes.has(k),toggle(k,on){if(on)classes.add(k);else classes.delete(k);}},
    replaceChildren(){},close(){},options:[]};
}
const nodes={}, buttons=['today','yesterday','7d','30d','this_month','last_month','this_year','annual','custom']
  .map(preset=>({...element(),dataset:{preset}}));
const document={documentElement:{dataset,hasAttribute(name){return name==='data-v6-pg' && dataset.v6Pg!==undefined;},
    toggleAttribute(name,v){if(name==='data-pilot-empty-range')empty=v;}},
  getElementById(id){if(id==='vp-directory')return directory;return nodes[id]??=element();},
  querySelectorAll(selector){return selector==='#lxDatePresets button'?buttons:[];}};
document.getElementById('customDatePopover').classList.toggle('hidden',true);
class CustomEvent {constructor(type,options){this.type=type;this.detail=options.detail;}}
const window={dispatchEvent(e){assert.equal(e.type,'pilot-v6-context');events.push({...e.detail,directory});},
  PilotV6Products:{close(){directory=false;},open(){throw Error('Unexpected directory read');}},
  PilotV6Sync:{load(ctx){syncLoads.push(ctx);}}};
const location={search:''};
function switchTab(tab){state.activeTab=tab;}
function showToast(msg){notices.push(msg);}
function renderAll(){}
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const fetch=(path,opts)=>new Promise((resolve,reject)=>calls.push({path,opts,reject,
  finish:body=>resolve({status:200,ok:true,json:async()=>body})}));
const next={...account,release_id:8,start_date:'2026-01-01',end_date:'2027-01-01',
  last_closed:'2026-12-31',intraday:true,server_today:'2027-01-01'};
function latest(id=8,today='2027-01-01',last=today) {
  return {data:{today,server_time:today+'T09:00:00Z',timezone:'America/Los_Angeles',
    release_id:id,stage:'preview',closed_through:new Date(Date.parse(last)-86400000).toISOString().slice(0,10),
    stores:[{...account,release_id:id,operating_window:{start_date:'2026-01-01',end_date:last}}]}};
}
function expectDates(key,from,to){
  const c=PilotV5.releaseContext();
  assert.deepEqual([state.datePreset,c.start_date,c.end_date],[key,from,to]);
  assert.equal(nodes.dateRangeText.textContent,from+' - '+to);
  assert.deepEqual(buttons.filter(b=>b.classList.contains('active')).map(b=>b.dataset.preset),[key]);
}
"""


@unittest.skipUnless(shutil.which("node"), "Requires Node.js for the production UI scripts")
class PacificCalendarUi(unittest.TestCase):
    def run_js(self, scenario):
        html = (ROOT.parent / "prototype/index.html").read_text("utf-8")
        controls = html[html.index("function applyDatePreset("):
                        html.index("document.querySelectorAll('#lxDatePresets button')", html.index("function updateDateDisplayUI("))]
        shell = (ROOT / "static/v5-shell.js").read_text("utf-8")
        adapter = (ROOT / "static/v5-workbench.js").read_text("utf-8").split("PilotV5.start();")[0]
        adapter = adapter.replace(
            "return {start, openProducts,",
            "return {seed(){store={...account,operating_window:{start_date:pilotStart,end_date:pilotToday}};"
            "paintCalendar(false);},recheckClock,readView,selectInitialView,openProducts,")
        script = HARNESS + controls + shell + adapter + """
let done=false;
process.on('beforeExit',()=>{if(!done)throw Error('A mocked request did not complete');});
(async()=>{PilotV5.seed();
""" + scenario + """
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>{done=true;});
"""
        result = subprocess.run(["node", "-"], input=script, capture_output=True,
                                encoding="utf-8", timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_same_release_calendar_moves_without_relabeling_yesterday_as_today(self):
        self.run_js(r"""
applyDatePreset('today',false);
state.activeTab='overview';
directory=true;
toggleCustomDatePopover(true);
nodes.customStartInput.value='2026-11-02';nodes.customEndInput.value='2026-11-06';
let display=false, resolveView;
const stale=PilotV5.readView('overview',{release_id:7},()=>new Promise(resolve=>resolveView=resolve),()=>{display=true;});
await flush();
const receipt={...account,server_today:next.server_today};
for(const bad of [{release_id:8},{stage:'verified'},{store_id:'other'},{timezone:'UTC'},
    {server_today:'2027-02-30'},{server_today:'2026-11-11'},{server_today:'2027-01-01T00:00:00Z'}])
  assert.equal(PilotV5.syncCalendar({...receipt,...bad}),null);
assert.equal(events.length,0);
await PilotV5.applyRelease(receipt);
resolveView({});
await stale;
assert.equal(display,false);
assert.equal(dataset.pilotToday,'2027-01-01');
assert.equal(dataset.pilotClosed,'2026-12-30');
assert.equal(dataset.v6Release,'7');
assert.match(nodes.pilotDataWindow.textContent,/美西今天 2027-01-01/);
expectDates('today','2027-01-01','2027-01-01');
assert.equal(nodes.customStartInput.value,'2026-11-02');
assert.equal(nodes.customEndInput.value,'2026-11-06');
assert.equal(PilotV5.hasCoverage(),false);
assert.equal(empty,true);
assert.match(nodes.pilotEmptyRange.textContent,/2027-01-01 的首批商品数据待接收/);
assert.doesNotMatch(nodes.pilotEmptyRange.textContent,/请调整区间/);
assert.equal(events.length,1);
assert.equal(events[0].directory,false);
assert.equal(events[0].server_today,'2027-01-01');
assert.equal(events[0].end_date,'2027-01-01');
assert.equal(calls.length,0);
assert.equal(PilotV5.syncCalendar(receipt),null);
assert.equal(events.length,1);
""")

    def test_current_and_historical_windows_follow_the_selected_preset(self):
        self.run_js(r"""
const prior={...account,start_date:'2026-01-01',end_date:'2026-12-31',last_closed:'2026-12-30',
  intraday:true,server_today:'2026-12-31'};
for(const [key,start,end] of [
  ['today','2027-01-01','2027-01-01'],['yesterday','2026-12-31','2026-12-31'],
  ['7d','2026-12-25','2026-12-31'],['30d','2026-12-02','2026-12-31'],
  ['this_month','2027-01-01','2027-01-01'],['last_month','2026-12-01','2026-12-31'],
  ['this_year','2027-01-01','2027-01-01'],['annual','2026-01-01','2026-12-31']]){
  applyDatePreset(key,false);
  const n=events.length;
  await PilotV5.applyRelease(next);
  expectDates(key,start,end);
  assert.equal(PilotV5.hasCoverage(),true);
  assert.equal(events.length,n+1);
  assert.equal(events.at(-1).release_id,8);
  assert.equal(events.at(-1).end_date,end);
  assert.equal(events.at(-1).last_closed,'2026-12-31');
  await PilotV5.applyRelease(prior);
  assert.equal(dataset.pilotToday,'2027-01-01');
  assert.equal(dataset.pilotClosed,'2026-12-30');
  assert.equal(state.datePreset,key);
  if(key==='today')assert.equal(PilotV5.hasCoverage(),false);
  if(key==='7d')expectDates('7d','2026-12-24','2026-12-30');
}
assert.equal(syncLoads.length,0);
assert.equal(calls.length,0);
""")

    def test_annual_uses_365_closed_days_and_does_not_shorten_to_available_data(self):
        self.run_js(r"""
applyDatePreset('annual',false);
expectDates('annual','2025-12-31','2026-12-30');
assert.equal(state.days,365);
assert.equal(PilotV5.hasCoverage(),false);
state.activeTab='adsdata';
PilotV5.loadActive();
assert.match(nodes.pilotEmptyRange.textContent,/365 个已结美西日/);
assert.equal(calls.length,0);
assert.deepEqual(V5Shell.windows('2026-12-01','2026-12-14','2026-12-13').annual,
                 ['2025-12-14','2026-12-13']);
assert.deepEqual(V5Shell.windows('2023-01-01','2024-03-01','2024-02-29').annual,
                 ['2023-03-02','2024-02-29']);
delete dataset.v6Pg;
assert.deepEqual(V5Shell.windows('2026-12-01','2026-12-14','2026-12-13').annual,
                 ['2026-12-01','2026-12-14']);
""")

    def test_custom_and_evidence_links_remain_absolute(self):
        self.run_js(r"""
location.search='?view=sync&start_date=2026-12-31&end_date=2026-12-31';
PilotV5.selectInitialView();
expectDates('custom','2026-12-31','2026-12-31');
await PilotV5.applyRelease(next);
expectDates('custom','2026-12-31','2026-12-31');
nodes.customStartInput.value='2026-06-30';nodes.customEndInput.value='2026-07-02';
applyCustomDateRange();
await PilotV5.applyRelease({...next,release_id:10,start_date:'2026-12-01'});
expectDates('custom','2026-06-30','2026-07-02');
assert.equal(state.days,3);
assert.equal(PilotV5.hasCoverage(),false);
await PilotV5.applyRelease(next);
expectDates('custom','2026-06-30','2026-07-02');
assert.equal(PilotV5.hasCoverage(),true);
location.search='?view=sync&preset=today&start_date=2026-12-31&end_date=2026-12-31';
PilotV5.selectInitialView();
expectDates('today','2027-01-01','2027-01-01');
""")

    def test_late_store_responses_cannot_replace_newer_selection_or_clock(self):
        self.run_js(r"""
applyDatePreset('today',false);
const first=PilotV5.applyRelease({release_id:4});
await PilotV5.applyRelease(account);
calls[0].reject(Error('stale'));
await first;
const slow=PilotV5.applyRelease({release_id:5});
const wake=PilotV5.recheckClock();
await flush();
assert.equal(calls[2].path,'/api/v1/stores?store_id=fixture');
await PilotV5.applyRelease(next);
assert.equal(calls[2].opts.signal.aborted,true);
calls[1].finish({data:{today:'2027-02-01',stores:[]}});
calls[2].finish({data:{today:'2027-02-01',stores:[account]}});
await Promise.all([slow,wake]);
assert.equal(dataset.pilotToday,'2027-01-01');
assert.equal(events.length,1);
assert.equal(events[0].release_id,8);
const fresh=PilotV5.applyRelease({release_id:9});
calls[3].finish({data:{today:'2027-01-02',closed_through:'2027-01-01',stores:[{
  ...account,release_id:9,operating_window:{start_date:'2026-01-01',end_date:'2027-01-02'}}]}});
await fresh;
assert.equal(events.length,2);
expectDates('today','2027-01-02','2027-01-02');
await assert.rejects(PilotV5.applyRelease({...next,release_id:12,end_date:'2027-02-30'}),/日期范围无效/);
assert.equal(dataset.v6Release,'9');
assert.equal(notices.length,0);
""")

    def test_daily_requests_and_sync_event_use_the_same_window(self):
        self.run_js(r"""
applyDatePreset('yesterday',false);
state.activeTab='daily';
state.dailyParent='P000000001';
PilotV5.applyRelease(next);
await flush();
assert.equal(events.length,1);
assert.equal(events[0].parent_asin,state.dailyParent);
assert.equal(calls.length,2);
for(const call of calls){
  const u=new URL(call.path,'https://workbench.example');
  assert.equal(u.searchParams.get('release_id'),'8');
  assert.equal(u.searchParams.get('parent_asin'),state.dailyParent);
  if(u.pathname.endsWith('/period-logs')){
    assert.equal(u.searchParams.get('start_date'),'2026-12-31');
    assert.equal(u.searchParams.get('end_date'),events[0].end_date);
  }else assert.equal(u.searchParams.get('report_date'),'2026-12-31');
}
""")

    def test_midnight_waits_for_new_head_then_recovers_with_bounded_retries(self):
        self.run_js(r"""
applyDatePreset('today',false);
PilotV5.syncCalendar({...account,server_time:'2027-01-01T07:59:59Z',server_today:'2026-12-31'});
monotone+=1000;wall+=1000;tick();await flush();
assert.equal(calls.length,1);
const pending=latest(7,'2027-01-01','2026-12-31');
for(const ms of [15000,30000,60000,120000,240000]){
  calls.at(-1).finish(pending);await flush();
  assert.equal(PilotV5.hasCoverage(),false);
  assert.equal(dataset.v6Release,'7');
  assert.equal(retry.ms,ms);
  retry.callback();await flush();
}
calls.at(-1).finish(pending);await flush();
assert.equal(retry,undefined);
assert.equal(calls.length,6);
const manual=PilotV5.followLatest();
await flush();
calls.at(-1).finish(latest());await manual;await flush();
assert.equal(dataset.v6Release,'8');
assert.equal(dataset.pilotClosed,'2026-12-31');
assert.equal(PilotV5.hasCoverage(),true);
assert.equal(calls.length,7);
assert.ok(calls.every(x=>x.path==='/api/v1/stores?store_id=fixture' && x.opts.method==='GET'));
""")

    def test_foreground_probe_deduplicates_and_manual_history_is_stable(self):
        self.run_js(r"""
applyDatePreset('today',false);
document.hidden=true;PilotV5.recheckClock();assert.equal(calls.length,0);
document.hidden=false;
const stale=PilotV5.recheckClock();
assert.equal(PilotV5.recheckClock(),stale);await flush();
assert.equal(calls.length,1);
const releaseChoice=PilotV5.beginSelection();
assert.equal(releaseChoice.current(),true);
assert.equal(calls[0].opts.signal.aborted,true);
await PilotV5.applyRelease({...next,release_id:4,end_date:'2026-11-30',last_closed:'2026-11-29',
  server_today:'2026-12-31'},{mode:'history'});
releaseChoice();
calls[0].finish(latest());await stale;
assert.equal(PilotV5.releaseContext().historyPinned,true);
assert.match(nodes.pilotDataWindow.textContent,/回看/);
expectDates('custom','2026-11-30','2026-11-30');
const wake=PilotV5.recheckClock();await flush();
assert.match(calls[1].path,/release_id=4/);
calls[1].finish(latest(4,'2027-01-01','2026-11-30'));await wake;
assert.equal(dataset.pilotToday,'2027-01-01');
expectDates('custom','2026-11-30','2026-11-30');
assert.equal(dataset.v6Release,'4');
const resume=PilotV5.followLatest();await flush();
assert.equal(calls[2].path,'/api/v1/stores?store_id=fixture');
calls[2].finish(latest());await resume;await flush();
expectDates('today','2027-01-01','2027-01-01');
assert.equal(PilotV5.releaseContext().historyPinned,false);
assert.equal(dataset.v6Release,'8');
""")

    def test_rejects_wrong_scope_and_stale_or_incomplete_heads(self):
        self.run_js(r"""
applyDatePreset('7d',false);
const examples=[d=>d.stage='verified',d=>d.stores[0].stage='verified',
 d=>d.stores[0].store_id='other',d=>d.stores[0].release_id=2,d=>d.release_id=6,
 d=>d.timezone='UTC',d=>d.today='2027-01-03',d=>d.closed_through='2026-12-29',
 d=>d.stores[0].operating_window.end_date='2027-01-02'];
for(const change of examples) {
  const task=PilotV5.recheckClock();await flush();
  const head=latest();change(head.data);
  calls.at(-1).finish(head);await task;await flush();
  assert.equal(dataset.v6Release,'7');
}
const task=PilotV5.recheckClock();await flush();
applyDatePreset('30d',false);
calls.at(-1).finish(latest());
await task;
assert.equal(dataset.v6Release,'7');
expectDates('30d','2026-12-01','2026-12-30');
""")

    def test_editor_survives_rollover_and_newer_head_waits_for_release(self):
        self.run_js(r"""
applyDatePreset('today',false);
state.editingTarget={storeId:'fixture'};
directory=true;
nodes.customStartInput.value='2026-10-30';nodes.customEndInput.value='2026-11-02';
PilotV5.syncCalendar({...account,server_time:'2027-01-01T07:59:59Z',server_today:'2026-12-31'});
monotone+=1000;wall+=1000;tick();await flush();
calls[0].finish(latest());await flush();
assert.equal(state.editingTarget.storeId,'fixture');
assert.equal(directory,true);
assert.equal(dataset.v6Release,'7');
expectDates('custom','2026-12-31','2026-12-31');
assert.equal(nodes.customStartInput.value,'2026-10-30');
assert.equal(nodes.customEndInput.value,'2026-11-02');
state.editingTarget=null;
retry.callback();await flush();
calls[1].finish(latest());await flush();
assert.equal(dataset.v6Release,'8');
expectDates('today','2027-01-01','2027-01-01');
""")

    def test_server_clock_dst_midnight_and_resume_with_a_paused_monotonic_timer(self):
        self.run_js(r"""
for(const [stamp,expected] of [['2026-03-08T09:59:59Z','2026-03-08 03:00:00'],
    ['2026-11-01T08:59:59Z','2026-11-01 01:00:00']]){
  let days=0;
  V5Shell.syncClock(stamp,{onDay(){days++;}});
  assert.equal(wait,1000);
  monotone+=1000;wall+=1000;tick();
  assert.ok(nodes.sidebarPacificClock.textContent.endsWith(expected));
  assert.equal(wait,1000);
  monotone+=1000;wall+=1000;tick();
  assert.ok(nodes.sidebarPacificClock.textContent.endsWith(expected.slice(0,-1)+'1'));
  assert.equal(days,0);
}
applyDatePreset('today',false);
PilotV5.syncCalendar({...account,server_time:'2027-01-01T07:59:59+00:00',server_today:'2026-12-31'});
assert.equal(wait,1000);
monotone+=1000;wall+=1000;tick();
await flush();
expectDates('today','2027-01-01','2027-01-01');
assert.equal(events.length,1);
assert.equal(syncLoads.length,1);
assert.equal(calls.length,1);
assert.equal(calls[0].path,'/api/v1/stores?store_id=fixture');
calls[0].finish(latest(7,'2027-01-01','2026-12-31'));
await flush();
assert.equal(retry.ms,15000);
wall+=2*86400000;monotone+=50;tick();
await flush();
assert.equal(calls.length,2);
assert.equal(dataset.pilotToday,'2027-01-01');
assert.equal(calls[1].path,'/api/v1/stores?store_id=fixture');
const arrived=latest(9,'2027-01-02');
arrived.data.server_time='2027-01-02T19:34:00Z';
calls[1].finish(arrived);
await flush();
expectDates('today','2027-01-02','2027-01-02');
assert.ok(nodes.sidebarPacificClock.textContent.endsWith('2027-01-02 11:34:00'));
assert.equal(events.length,2);
assert.equal(syncLoads.length,2);
assert.equal(syncLoads[1].server_today,'2027-01-02');
assert.equal(syncLoads[1].release_id,9);
assert.equal(retry,undefined);
""")


if __name__ == "__main__":
    unittest.main()
