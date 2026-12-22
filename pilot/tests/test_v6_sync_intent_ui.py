"""Race the production sync-center event handlers against controlled, offline responses."""
from pathlib import Path
import shutil
import subprocess
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "static/v6/data-center.js"
HARNESS = r"""
const assert = require('node:assert/strict');
const location = {origin:'https://fixture.invalid'};
const nodes = {}, notices = [], applications = [], calendars = [], requests = [];
const button = {};
function element() {
  return {listeners:{},isConnected:true,
    addEventListener(type,fn){this.listeners[type]=fn;},
    querySelector(selector){return selector==='[data-ry="refresh"]'?button:null;},
    setAttribute(){},close(){this.open=false;}};
}
const document = {body:{append(){}},createElement:element,
  getElementById(id){return nodes[id]??=element();}};
const today='2026-12-14', stamp='2026-12-14T00:03:50-08:00';
const snapshot = (release_id,options={}) => ({
  store_id:'fixture',stage:'preview',release_id,start_date:'2026-12-01',end_date:today,
  intraday:true,server_today:today,last_closed:'2026-12-13',received_at:stamp,server_time:stamp,
  rows:10,audit_history:[],...options
});
let active = {...snapshot(10),role:'admin',view:'sync'};
const listeners={};
const window = {addEventListener(name,fn){listeners[name]=fn;},showToast(message){notices.push(message);},PilotV5:{
  releaseContext(){return {...active};},
  syncCalendar(data){calendars.push(data.release_id);},
  async applyRelease(info,{mode}={}){
    applications.push(info);
    active={...active,...info,historyPinned:mode==='history'};
  }
}};
const checked = {release:12,status:'checked',stage:'preview',phase:'intraday',task:'a'.repeat(64),
  new_batch:'b'.repeat(64),visible_batch:'b'.repeat(64),last_success:stamp,attempt:1};
let result=checked;
const holds = [];
function hold(release) {
  let resolve,reject;
  const promise = new Promise((yes,no)=>{resolve=yes;reject=no;});
  const entry = {release,resolve,reject,promise};
  holds.push(entry);
  return entry;
}
async function fetch(url, options) {
  const route=url.pathname, id=Number(url.searchParams.get('release_id'));
  requests.push({route,id,method:options.method,store:url.searchParams.get('store_id')});
  let data;
  if(route==='/api/v2/sync/refresh') data=result;
  else if(route==='/api/v2/sync'){
    const idx = holds.findIndex(x=>x.release===id);
    data = idx<0?snapshot(id||12):await holds.splice(idx,1)[0].promise;
  }else if(route==='/api/v2/audit/checks') data={release_id:id,items:[],total:0,page_size:50,page:1};
  else throw Error('Unexpected request '+route);
  return {ok:true,status:200,json:async()=>data};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function click(ry,value='') {
  const target={dataset:{ry,value:String(value)},closest(){return this;}};
  return nodes['tab-sync'].listeners.click({target});
}
const select=id=>click('switch',id);
const applied=()=>applications.map(x=>x.release_id);
const load=()=>window.PilotV6Sync.load(window.PilotV5.releaseContext());
const refresh=()=>window.PilotV6Sync.refresh(window.PilotV5.releaseContext());
"""


@unittest.skipUnless(shutil.which("node"), "Requires Node.js for the sync center")
class SyncIntentUi(unittest.TestCase):
    def run_js(self, scenario):
        script = HARNESS + SCRIPT.read_text(encoding="utf-8") + """
let finished=false;
process.on('beforeExit',()=>{if(!finished)throw Error('Pending fixture response');});
(async()=>{
  await load();
  assert.deepEqual(calendars,[10]);
  assert.match(nodes['tab-sync'].innerHTML,/#10/);
  requests.length=0;
""" + scenario + """
  assert.equal(holds.length,0);
  assert.ok(requests.every(x=>x.store==='fixture'));
  assert.equal(button.disabled,false);
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>{finished=true;});
"""
        run = subprocess.run(["node", "-"], input=script, capture_output=True,
                             encoding="utf-8", timeout=12)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_late_success_and_error_cannot_replace_latest_choice(self):
        self.run_js(r"""
const a=hold(7), left=select(7);
const failed=hold(5), delayed=select(5);
await select(8);
a.resolve(snapshot(7));failed.reject(Error('stale response'));
await Promise.all([left,delayed]);
assert.deepEqual(applied(),[8]);
assert.deepEqual(calendars,[10,8]);
assert.equal(active.release_id,8);
assert.match(nodes['tab-sync'].innerHTML,/#8/);
assert.equal(notices.length,0);
assert.deepEqual(requests.filter(x=>x.route.endsWith('/checks')).map(x=>x.id),[8]);
""")

    def test_failed_latest_choice_does_not_restore_an_earlier_pending_choice(self):
        self.run_js(r"""
const a=hold(7), left=select(7);
const b=hold(8), right=select(8);
b.reject(Error('unavailable'));await right;
a.resolve(snapshot(7));await left;
assert.deepEqual(applied(),[]);
assert.deepEqual(calendars,[10]);
assert.equal(active.release_id,10);
assert.equal(notices.length,1);
""")

    def test_refresh_waiting_for_sync_cannot_undo_manual_switch(self):
        self.run_js(r"""
const newer=hold(12), task=refresh();
await flush();
assert.equal(button.disabled,true);
assert.deepEqual(requests.map(x=>[x.route,x.method,x.id]),[
  ['/api/v2/sync/refresh','POST',0],['/api/v2/sync','GET',12]]);
await select(7);
newer.resolve(snapshot(12));await task;
assert.deepEqual(applied(),[7]);
assert.deepEqual(calendars,[10,7]);
assert.equal(active.release_id,7);
assert.match(nodes['tab-sync'].innerHTML,/#7/);
""")

    def test_refresh_must_yield_even_before_delayed_version_choice_finishes(self):
        self.run_js(r"""
const newer=hold(12), task=click('refresh');
await flush();
const older=hold(7), choice=select(7);
newer.resolve(snapshot(12));await task;
assert.deepEqual(applied(),[]);
older.resolve(snapshot(7));await choice;
assert.deepEqual(applied(),[7]);
assert.equal(active.release_id,7);
""")

    def test_mismatched_and_failed_reads_keep_existing_context(self):
        self.run_js(r"""
for(const invalid of [{release_id:11},{store_id:'other'},{stage:'verified'},null]){
  for(const action of [refresh,()=>select(12)]){
    const held=hold(12), task=action();
    await flush();
    if(invalid)held.resolve(snapshot(12,invalid));
    else held.reject(Error('unavailable'));
    await task;
    assert.equal(active.release_id,10);
    assert.match(nodes['tab-sync'].innerHTML,/#10/);
    assert.equal(button.disabled,false);
  }
}
assert.deepEqual(applied(),[]);
assert.deepEqual(calendars,[10]);
""")

    def test_late_page_load_cannot_update_calendar_after_switch(self):
        self.run_js(r"""
const old=hold(10), stale=load();
await select(7);
old.resolve(snapshot(10,{server_today:'2027-01-01'}));await stale;
assert.deepEqual(applied(),[7]);
assert.deepEqual(calendars,[10,7]);
assert.match(nodes['tab-sync'].innerHTML,/#7/);
""")

    def test_refresh_on_manual_history_does_not_close_the_selected_version(self):
        self.run_js(r"""
let activeChoice=false;
window.PilotV5.beginSelection=()=>{
  activeChoice=true;
  const done=()=>{activeChoice=false;};
  done.current=()=>activeChoice;
  return done;
};
const old=hold(7),choosing=select(7);
assert.equal(activeChoice,true);
old.resolve(snapshot(7));await choosing;
assert.equal(activeChoice,false);
assert.equal(active.historyPinned,true);
await refresh();
assert.deepEqual(applied(),[7]);
assert.equal(active.release_id,7);
assert.match(notices.at(-1),/仍在回看/);
let follow=0;
window.PilotV5.followLatest=()=>follow++;
await click('latest',12);
assert.equal(follow,1);
""")

    def test_background_reads_must_yield_to_a_later_date_or_tab(self):
        self.run_js(r"""
for(const delta of [{view:'term-insights'},{category:'shower'},{start_date:'2026-12-07'},
    {end_date:'2026-12-13'},{parent_asin:'B000000001'},{role:'viewer'}]){
  const origin={...active};
  for(const choice of [true,false]){
    const id=choice?8:12;
    const a=hold(id),pending=choice?select(id):refresh();
    await flush();
    Object.assign(active,delta);
    a.resolve(snapshot(id));await pending;
    assert.deepEqual(applied(),[]);
    active={...origin};
  }
}
""")

    def test_switch_clears_previous_figures_before_live_status_and_reuses_checked_pin(self):
        self.run_js(r"""
const live=hold(0), work=select(7);
await flush();
assert.equal(active.release_id,7);
assert.doesNotMatch(nodes['tab-sync'].innerHTML,/#10/);
assert.match(nodes['tab-sync'].innerHTML,/#7/);
assert.match(nodes['tab-sync'].innerHTML,/aria-busy="true"/);
live.resolve(snapshot(12));await work;
assert.match(nodes['tab-sync'].innerHTML,/#7/);
assert.equal(requests.filter(x=>x.route==='/api/v2/sync'&&x.id===7).length,1);
assert.doesNotMatch(nodes['tab-sync'].innerHTML,/aria-busy="true"/);
""")

    def test_midnight_removes_yesterdays_today_label_even_before_new_release(self):
        self.run_js(r"""
assert.match(nodes.headerLastSync.textContent,/今日回包/);
active.server_today='2026-12-15';
listeners['pilot-v6-context']({detail:active});
assert.match(nodes['ry-progress'].textContent,/最新商品进度暂未核实/);
for(const name of ['headerLastSync','sidebarLastSync']){
  assert.doesNotMatch(nodes[name].textContent,/今日回包/);
  assert.match(nodes[name].textContent,/2026-12-14 回包/);
}
await load();
assert.doesNotMatch(nodes.headerLastSync.textContent,/今日回包/);
assert.doesNotMatch(nodes['tab-sync'].innerHTML,/最新版本 #12|距查询|今日最近商品任务/);
""")

    def test_history_keeps_its_own_stamp_and_live_uses_only_its_server_clock(self):
        self.run_js(r"""
active.historyPinned=true;
const live=hold(0), run=load();
live.resolve(snapshot(12,{received_at:today+'T04:10:05-08:00',server_time:today+'T07:13:35-08:00',
 latest_task:{status:'checked',last_success:today+'T07:13:31-08:00'}}));
await run;
const html=nodes['tab-sync'].innerHTML;
assert.match(html,/最新版本 #12.*商品接收 12-14 04:10:05 美西.*距查询 3 小时 3 分钟.*今日最近商品任务 · 已核批次/);
assert.match(html,/可查看「容量」/);
assert.doesNotMatch(html,/07:13:31|实时在线|已暂停采集/);
for(const key of ['headerLastSync','sidebarLastSync']){
  assert.match(nodes[key].textContent,/本版商品.*今日回包 12-14 00:03:50 美西/);
  assert.doesNotMatch(nodes[key].textContent,/04:10:05|07:13:31/);
}
assert.equal(active.release_id,10);
assert.ok(!requests.some(x=>x.route.includes('capacity')));
""")

    def test_missing_foreign_future_or_earlier_live_cannot_label_the_pinned_day_current(self):
        self.run_js(r"""
for(const patch of [null,{stage:'verified'},{release_id:8},{release_id:'99'},{store_id:'OTHER'},
                    {server_today:'2026-12-13'},{server_time:today+'T02:00:00-07:00'}]){
  const live=hold(0), next=load();
  if(!patch)live.reject(Error('sensitive error'));
  else live.resolve(snapshot(12,patch));
  await next;
  assert.match(nodes['tab-sync'].innerHTML,/最新商品进度暂未核实/);
  assert.doesNotMatch(nodes['tab-sync'].innerHTML,/距查询|查看最新 #|今日最近商品任务|sensitive error/);
  assert.match(nodes.headerLastSync.textContent,/本版商品.*00:03:50/);
}
for(const received_at of [null,'2026-12-13T23:58:00-08:00',today+'T08:30:00-08:00']){
  const live=hold(0), next=load();live.resolve(snapshot(12,{received_at}));await next;
  assert.match(nodes['tab-sync'].innerHTML,/商品接收时间待核/);
  assert.doesNotMatch(nodes['tab-sync'].innerHTML,/距查询|可查看「容量」/);
}
""")

    def test_pacific_age_accounts_for_the_repeated_hour_and_does_not_probe_for_operator(self):
        self.run_js(r"""
active={...active,server_today:'2026-11-01',role:'operator'};
const pinned=hold(10),live=hold(0),run=load();
const day={server_today:active.server_today,end_date:active.server_today,received_at:'2026-11-01T01:15:00-07:00',
  server_time:'2026-11-01T01:20:00-08:00',last_closed:'2026-10-31'};
pinned.resolve(snapshot(10,day));
live.resolve(snapshot(12,{...day,latest_task:{status:'pending',reason:'storage'}}));await run;
assert.match(nodes['tab-sync'].innerHTML,/距查询 1 小时 5 分钟.*今日最近商品任务 · 排队中/);
assert.doesNotMatch(nodes['tab-sync'].innerHTML,/容量|storage|保护线|MiB|GiB/);
assert.ok(!requests.some(x=>x.route.includes('capacity')));
""")

    def test_checked_refresh_uses_the_published_receipt_time(self):
        self.run_js(r"""
const pinned=hold(12),run=refresh();await flush();
pinned.resolve(snapshot(12,{received_at:today+'T00:02:30-08:00'}));await run;
assert.match(notices.at(-1),/复用已完成任务.*美西接收 2026-12-14 00:02:30/);
assert.deepEqual(applied(),[12]);
""")

    def test_latest_click_supersedes_inflight_history_selection(self):
        self.run_js(r"""
let valid=true;
window.PilotV5.beginSelection=()=>{
  const done=()=>{};
  done.current=()=>valid;
  return done;
};
const a=hold(5),pending=select(5);
valid=false;
a.resolve(snapshot(5));await pending;
assert.deepEqual(applied(),[]);
assert.equal(active.release_id,10);
""")

    def test_failed_refresh_and_unpublished_or_incomplete_batch_keep_old_release(self):
        self.run_js(r"""
for(const patch of [{status:'failed'},{visible_batch:'c'.repeat(64)},
    {new_batch:null,visible_batch:null},{new_batch:undefined,visible_batch:undefined},
    {release:-1},{release:'12'},{release:1.5}]){
  result={...checked,...patch};
  await refresh();
  assert.equal(active.release_id,10);
  assert.equal(button.disabled,false);
}
assert.deepEqual(applied(),[]);
assert.deepEqual(calendars,[10]);
""")

    def test_refresh_crossing_midnight_does_not_promote_yesterdays_task(self):
        self.run_js(r"""
for(const mismatch of [{server_today:'2026-12-15'},{intraday:false}]){
  const held=hold(12), task=refresh();
  await flush();
  held.resolve(snapshot(12,mismatch));await task;
  assert.equal(active.release_id,10);
}
assert.deepEqual(applied(),[]);
""")

    def test_delayed_pre_midnight_sync_cannot_rewind_a_newer_server_clock(self):
        self.run_js(r"""
const held=hold(12), task=refresh();
await flush();
// PT midnight passed locally after the server produced this internally valid response.
active.server_today='2026-12-15';
held.resolve(snapshot(12));await task;
assert.deepEqual(applied(),[]);
assert.equal(active.release_id,10);
assert.equal(active.server_today,'2026-12-15');
assert.deepEqual(calendars,[10]);
""")

    def test_newer_server_clock_is_valid_when_the_browser_has_not_ticked_yet(self):
        self.run_js(r"""
active.server_today='2026-12-13';
await refresh();
assert.deepEqual(applied(),[12]);
assert.equal(active.server_today,today);
""")

    def test_valid_refresh_applies_once_and_carries_server_calendar(self):
        self.run_js(r"""
const task=refresh();await refresh();await task;
assert.equal(requests.filter(x=>x.method==='POST').length,1);
assert.deepEqual(applied(),[12]);
assert.deepEqual(calendars,[10,12]);
assert.equal(applications[0].server_today,today);
assert.equal(applications[0].server_time,stamp);
assert.match(nodes['tab-sync'].innerHTML,/#12/);
""")


if __name__ == "__main__":
    unittest.main()
