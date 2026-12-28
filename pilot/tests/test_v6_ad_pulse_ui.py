"""Offline checks for the PC ad capture strip, executing the actual JS in a synthetic DOM."""
from pathlib import Path
import shutil
import subprocess
import unittest


ASSETS=Path(__file__).resolve().parents[1]/'static'/'v6'
FIXTURE=r"""
const assert=require('node:assert/strict');
const window={};
class Element {
  constructor(tag){this.tag=tag;this.children=[];this.parent=null;this.attrs={};}
  get isConnected(){return !!this.root||!!this.parent?.isConnected}
  setAttribute(k,v){this.attrs[k]=String(v)}
  append(...xs) {
    for(const x of xs){
      if(x instanceof Element){
        if(x.parent)x.parent.children=x.parent.children.filter(y=>y!==x);
        x.parent=this;
      }
      this.children.push(x);
    }
  }
  replaceChildren(...xs){
    for(const child of this.children){if(child instanceof Element)child.parent=null;}
    this.children=[];
    this.append(...xs);
  }
  all(k){return [this.attrs['data-pulse']===k?[this]:[],...this.children.filter(x=>x instanceof Element).map(x=>x.all(k))].flat();}
  get textContent(){return this.children.map(x=>x instanceof Element?x.textContent:String(x)).join(' ')}
  set textContent(s){this.replaceChildren(s)}
  set innerHTML(x){throw Error("unsafe html")}
}
const document={createElement:tag=>new Element(tag)};
const host=document.createElement('div');
host.root=true;
const at=k=>host.all(k)[0];
const press=k=>{const b=at(k);assert.ok(b&&!b.disabled);return b.onclick()};
const day="2026-12-14", start=day+"T16:00:00-08:00", received=day+"T16:02:50-08:00";
const success={day,started_at:start,received_at:received,committed_at:day+'T16:03:00-08:00',
 timing_campaigns:198,budget_shards:5,timing_budget_events:396,bid_events:3,pages:7};
const yesterday={day:"2026-12-13",status:"checked",received_at:day+"T00:05:28-08:00",timing_budget_events:0,bid_events:1};
const state={store_id:"GOTONOVO-US",stage:"preview",release_id:222,independent_snapshot:true,
 day,timezone:"America/Los_Angeles",server_time:day+"T16:27:50-08:00",
 status:"ready",pending:false,worker_online:true,last_heartbeat:day+"T16:27:29-08:00",
 may_refresh:true,interval_minutes:60,last_success:success,last_error:null,request_state:null,yesterday};
const cmd=()=>({...state,pending:true,status:"pending",request_state:"queued",may_refresh:false});
const calls=[];
let response=state, submitted=0, loads=0;
const opts={store:state.store_id,stage:state.stage,release:state.release_id,role:"admin",current:()=>true,
 request:async(...args)=>{calls.push(args);return response;},
 refreshAds:async()=>{submitted++;return cmd()},reloadData:async()=>{loads++}};
const mount=(x=state,o={})=>{response=x;return window.PilotAdPulse.mount(host,{...opts,...o})};
const pending=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {resolve,promise}};
"""


@unittest.skipUnless(shutil.which('node'),'requires Node.js')
class AdPulseUI(unittest.TestCase):
    def run_js(self,body):
        code=FIXTURE+(ASSETS/'ad-pulse.js').read_text("utf8")
        code+="\n(async()=>{\n"+body+"\n})().catch(e=>{console.error(e);process.exitCode=1});"
        p=subprocess.run(['node','-'],input=code,capture_output=True,encoding='utf8',timeout=12)
        self.assertEqual(p.returncode,0,p.stderr)

    def test_read_status_reloads_only_the_status_and_preserves_open_detail(self):
        self.run_js(r"""
await mount();
assert.deepEqual(calls,[['ads/capture-status',{}]]);
assert.equal(at('status').textContent,'整轮已核对');
assert.ok(!/true|false|undefined|null/.test(at('details').textContent));
assert.ok(host.textContent.includes('美西接收 2026-12-14 16:02:50 · 距查询 25 分钟'));
assert.ok(host.textContent.includes('源更新时间未提供'));
assert.ok(at('last').textContent.includes('分时活动 198 个'));
assert.ok(at('last').textContent.includes('预算执行 396 条'));
assert.ok(at('last').textContent.includes('出价操作 3 条'));
assert.ok(at('yesterday').textContent.includes('预算执行 0 条'));
at('details').open=true;
await press('reload');
assert.equal(at('details').open,true);
assert.deepEqual(calls[1],['ads/capture-status',{}]);
assert.equal(loads,0);assert.equal(submitted,0);
await press('data');
assert.equal(loads,1);assert.equal(calls.length,2);assert.equal(submitted,0);
""")

    def test_no_partial_or_yesterday_data_upgraded_to_current(self):
        self.run_js(r"""
for(const status of ['failed','no_roster','pending']){
 await mount({...state,status:'unavailable',last_success:null,yesterday:{...yesterday,status}});
 assert.ok(at('status').textContent.includes('暂无完整'));
 assert.ok(!at('yesterday').textContent.includes('预算执行'));
 assert.ok(!at('last').textContent.includes('198'));
}
await mount({...state,last_success:null});assert.equal(at('status').textContent,'状态待核');
await mount({...state,status:'stale',worker_online:false});
assert.ok(host.textContent.includes('采集端离线'));
assert.ok(at('last').textContent.includes('198'));
assert.equal(at('request'),undefined);
""")

    def test_online_heartbeat_only_describes_timing_and_bid_collection(self):
        self.run_js(r"""
await mount(state);
assert.match(at('details').textContent,/分时与出价 整轮已核对/);
assert.match(at('worker').textContent,/分时与出价采集端 在线 计划每 60 分钟采集一次/);
assert.match(at('details').textContent,/在线仅表示近期收到心跳.*商品表现和广告日报请看各自的接收时间/);
assert.equal(at('request').textContent,'采集分时与出价');
await mount({...state,status:'stale',last_success:null});
assert.match(at('worker').textContent,/在线/);
assert.equal(at('status').textContent,'待更新');
assert.match(at('last').textContent,/暂无完整轮次/);
assert.deepEqual(calls,[['ads/capture-status',{}],['ads/capture-status',{}]]);
""")

    def test_admin_cannot_submit_twice_or_under_a_viewer_session(self):
        self.run_js(r"""
for (const role of ['viewer','operator',undefined]){
 await mount(state,{role});assert.equal(at('request'),undefined);
}
await mount(state,{refreshAds:undefined});assert.equal(at('request'),undefined);
await mount({...state,may_refresh:false});assert.equal(at('request'),undefined);
await mount({...state,status:'pending',pending:true});assert.equal(at('request'),undefined);
const send=pending();
await mount(state,{refreshAds:async()=>{submitted++;return send.promise}});
const handler=at('request').onclick;
const done=press('request');
assert.ok(at('reload').disabled&&at('data').disabled&&at('request').disabled);
await handler();assert.equal(submitted,1);
send.resolve(cmd());await done;
assert.equal(at('request'),undefined);assert.ok(at('message').textContent.includes('已提交'));
await handler();assert.equal(submitted,1);
await press('data');assert.equal(loads,1);assert.equal(submitted,1);
""")

    def test_post_failures_and_coalescing_do_not_suggest_repeat_submissions(self):
        self.run_js(r"""
for(const [decision,label] of [['coalesced','已合并'],['cooldown','暂未新增任务'],[null,'未确认']]){
 await mount(state,{refreshAds:async()=>({...cmd(),request_state:decision})});await press('request');
 assert.ok(at('message').textContent.includes(label));
 assert.equal(at('request'),undefined);
}
await mount(state,{refreshAds:async()=>{throw Error('private-secret')}});
await press('request');
assert.equal(at('request'),undefined);
assert.ok(!host.textContent.includes('private-secret'));
assert.ok(at('message').textContent.includes('避免重复提交'));
await press('reload');
assert.ok(at('request'));assert.equal(submitted,0);
""")

    def test_failure_evidence_keeps_last_success_but_never_displays_raw_diagnostics(self):
        self.run_js(r"""
const failed={...state,status:'failed',pending:true,may_refresh:false,
 last_error:{day,reason:'network',at:day+'T16:27:41-08:00',retry_at:day+'T16:30:30-08:00',detail:'private-secret'}};
await mount(failed);
assert.equal(at('status').textContent,'采集失败');
assert.ok(at('last').textContent.includes('198'));
assert.ok(at('error').textContent.includes('网络连接异常'));
assert.ok(at('error').textContent.includes('预计重试 2026-12-14 16:30:30'));
assert.ok(!host.textContent.includes('private-secret'));assert.equal(at('request'),undefined);
await mount({...failed,last_error:{...failed.last_error,reason:'<private-secret>'}});
assert.equal(at('status').textContent,'状态待核');assert.ok(!host.textContent.includes('private-secret'));
""")

    def test_invalid_receipt_does_not_render_numbers_or_actions(self):
        self.run_js(r"""
for(const delta of [{store_id:'FOREIGN'},{stage:'verified'},{release_id:223},{timezone:'UTC'},
  {independent_snapshot:false},{day:'2026-12-13'},{last_success:{...success,bid_events:'3'}},
  {last_success:{...success,timing_campaigns:-1}},{last_success:{...success,pages:6}},
  {last_success:{...success,committed_at:start}},{last_success:{...success,received_at:'2026-12-14 16:03:00'}},
  {yesterday:{...yesterday,day:'2026-12-12'}},{yesterday:{...yesterday,bid_events:null}}]){
 await mount({...state,...delta});assert.equal(at('status').textContent,'状态待核');
 assert.equal(at('request'),undefined);assert.ok(!host.textContent.includes('198'));
}
assert.equal(submitted,0);
""")

    def test_dst_fall_back_is_elapsed_time_spring_gap_is_rejected(self):
        self.run_js(r"""
const f='2026-11-01',s='2026-03-08', pt=t=>f+'T01:'+t;
const fold={...state,day:f,server_time:pt('30:00-08:00'),last_heartbeat:pt('29:50-08:00'),
 yesterday:{day:'2026-10-31',status:'pending'},
 last_success:{...success,day:f,started_at:pt('44:01-07:00'),received_at:pt('45:00-07:00'),
 committed_at:pt('46:00-07:00')}};
await mount(fold);
assert.ok(host.textContent.includes('距查询 45 分钟'));
await mount({...fold,day:s,server_time:s+'T02:30:00-08:00',last_heartbeat:null,
 yesterday:{day:'2026-03-07',status:'no_roster'},last_success:null,status:'unavailable'});
assert.equal(at('status').textContent,'状态待核');
""")

    def test_detach_replacement_and_stale_context_ignore_late_callbacks(self):
        self.run_js(r"""
const a=pending();
const first=mount(state,{request:async()=>a.promise});
await mount({...state,status:'unavailable',last_success:null});
a.resolve(state);await first;
assert.ok(!host.textContent.includes('198'));
let live=true;
await mount(state,{current:()=>live});
const oldClick=at('request').onclick;
live=false;await oldClick();assert.equal(submitted,0);
const b=pending();
const second=mount(state,{request:async()=>b.promise});
host.replaceChildren();b.resolve(state);await second;
assert.equal(host.textContent,'');
""")
