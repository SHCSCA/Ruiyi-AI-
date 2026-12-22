"""Offline desktop OpenAPI operation ledger and the host MCP adapter."""
from datetime import date,datetime
import json
from pathlib import Path
import shutil
import subprocess
from unittest import TestCase,skipUnless
from unittest.mock import patch

from v6_data_routes import public
import v6_native_operations as native
import test_v6_term_report_ui as dom

ROOT=Path(__file__).resolve().parents[1]/"static"/"v6"
NODE=shutil.which("node")
SCOPE=("GOTONOVO-US",41,"90123456789012345678")
C,G="9200000000000000001","9300000000000000002"
START,END=date(2026,10,31),date(2026,11,2)
STAMP=datetime.fromisoformat("2026-11-02T12:00:00-08:00")


def origin(index,at,role,change,fields,*,source="WebPage"):
    bid="a"*64
    obj={"campaigns":C,"adGroups":G}.get(role,str(110+index))
    row=dict(operate_type=role,object_id=obj,sponsored_type="sp",operate_time=at,function_name=source,
             change_type=change,ad_group_id=None if role=="campaigns" else G,
             object_name="淋浴 "+str(index),campaign_name="灯具试点",ad_group_name="关键词广告组",
             operate_before=[dict(code=code,value=a) for code,a,b in fields if a is not None],
             operate_after=[dict(code=code,value=b) for code,a,b in fields if b is not None])
    changes=[x for _,x in native.facts._events(row,{"operate_type":role},bid,1,index)]
    when=datetime.fromisoformat(at)
    return (when.date(),role,when,STAMP,obj,1,index,native.digest(str(index)),row,changes)


def sample():
    ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",release_kind="focus",
             release_id=1000000012,published=STAMP,scope_id=native.focus.data_scope(SCOPE[1]),first=START,last=END)
    receipts=[dict(day=str(day),received_at=STAMP,intraday=day==END) for day in (date(2026,11,1),END)]
    originals=[
        origin(1,"2026-11-02T11:10:03-08:00","campaigns","update",
               [("BUDGET_AMOUNT","20.00","30.01"),("PLACEMENT_TOP","0","5")],source="TimingTactics"),
        origin(2,"2026-11-01T01:10:01-08:00","negativeKeywords","create",
               [("NEGATIVE_MATCH_TYPE",None,"NEGATIVE_PHRASE")]),
        origin(3,"2026-11-01T01:50:01-07:00","keywords","update",[("BID_AMOUNT","0.61","0.62")]),
        origin(4,"2026-11-02T08:05:03-08:00","adGroups","update",
               [("DEFAULT_BID_AMOUNT","1.00","1.02"),("STATUS","ENABLED","PAUSED")]),
    ]
    with patch.object(native.focus,"independent",return_value=True),patch.object(native,"bound",return_value=SCOPE),\
         patch.object(native,"_calendar",return_value=(receipts,{})),patch.object(native,"_originals",return_value=originals):
        model=public(native.read(object(),ctx,SCOPE,START,END,C,G,campaign_access=True))
    return model


SETUP=r"""
const source=()=>structuredClone(real);
const scope=({ad_type,campaign_id,group_id,start_date,end_date})=>({ad_type,campaign_id,group_id,start_date,end_date});
const envelope=n=>({...scope(real),stage:real.stage,release_id:real.release_id,store_id:real.store_id,
  timezone:real.timezone,source:'lingxing-mcp',campaign_access:true,independent_snapshot:true,historical_metrics:false,
  published_at:real.published_at,items:[],total:0,truncated:false,status:'unavailable',
  reason:'missing_execution_receipts',native_operations:n});
let active=true;
const panel=()=>{const p=document.createElement('div');p.append('MCP fixture 45');return p;};
function render(n=source(),overrides={}){
  const p=panel();
  host.replaceChildren(window.PilotNativeOperations.render({...envelope(n),...overrides},p,()=>active));
  return p;
}
const ids=()=>host.all('event').map(x=>x.attrs['data-event-id']);
const eventId=i=>require('node:crypto').createHash('sha256').update(String(i)).digest('hex');
const key=x=>x.toString(16).padStart(64,'0');
function none(n){
  Object.assign(n,{items:[],total:0,unique_events:0});
  Object.assign(n.operations,{items:[],total:0});
  return n;
}
"""


@skipUnless(NODE,"requires Node.js")
class NativeOperationsUi(TestCase):
    def records(self,changes,body):
        data=sample()
        data["items"]=[];data["operations"]["items"]=[]
        data["unique_events"]=len(changes)
        for i,(role,change,fields) in enumerate(changes,1):
            item=origin(i,"2026-11-02T11:05:03-08:00",role,change,fields,source="TimingTactics")
            amount,detail=native._event(SCOPE,C,G,True,item)
            if amount:data["items"].append(public(amount))
            if detail:data["operations"]["items"].append(public(detail))
        for scope in (data,data["operations"]):
            scope["total"]=len(scope["items"])
        with patch(__name__+".sample",return_value=data):
            self.scene(body)

    def test_bid_only_cannot_count_a_carried_status_and_reverse(self):
        self.records([
           ("adGroups","update",[("DEFAULT_BID_AMOUNT","1.00","1.10"),("STATUS","ENABLED","ENABLED")]),
           ("adGroups","update",[("DEFAULT_BID_AMOUNT","1.0","01.000"),("STATUS","ENABLED","PAUSED")]),
           ("adGroups","update",[("DEFAULT_BID_AMOUNT",None,"1.40"),("STATUS","enabled","ENABLED")]),
           ("campaigns","update",[("PLACEMENT_TOP","10.00%","10%"),("BUDGET_AMOUNT","1","21")]),
           ("campaigns","update",[("PLACEMENT_TOP","0%","15%"),("BUDGET_AMOUNT","10.00","10")]),
        ],r"""
render();
assert.equal(ids().length,5,host.textContent);
for(const [kind,item,label,exclude] of [
  ['state',2,/状态调整.*ENABLED.*PAUSED/,/分时调价/],
  ['bid',1,/分时调价.*\$1\.00.*\$1\.10/,/状态调整/],
  ['budget',4,/分时预算.*\$1\.00.*\$21\.00/,/广告位调整/],
  ['placement',5,/广告位调整.*0%.*15%/,/分时预算/],
  ['unknown',3,/前后值待核.*前值未返回.*\$1\.40/,/分时调价|状态调整/]
]){
  change('kind',kind);
  assert.deepEqual(ids(),[eventId(item)]);
  const row=at('event').nodes[0].textContent;
  assert.match(row,label);assert.doesNotMatch(row,exclude);
  assert.match(row,/结果未知/);
}
change('kind','bid');
assert.match(text('event'),/实际 CPC.*状态.*ENABLED.*ENABLED/);
change('kind','same');assert.equal(ids().length,0);
press('reset');assert.equal(ids().length,5);
""")

    def test_same_timed_price_missing_values_and_lifecycle_events_stay_separate(self):
        self.records([
          ("campaigns","update",[("BUDGET_AMOUNT","01.00","1")]),
          ("adGroups","update",[("DEFAULT_BID_AMOUNT","1.00","1.00")]),
          ("campaigns","update",[("PLACEMENT_TOP","20%",None)]),
          ("adGroups","create",[("STATUS",None,"ENABLED"),("DEFAULT_BID_AMOUNT",None,"1")]),
          ("campaigns","archive",[("BUDGET_AMOUNT","5",None)]),
          ("campaigns","update",[("PLACEMENT_TOP","20%","30")]),
          ("campaigns","update",[("IN_BUDGET","true","true")]),
          ("campaigns","update",[("BUDGET_AMOUNT","1000000000000000.000000000001",
                                                    "1000000000000000.000000000002")]),
        ],r"""
render();
assert.match(text('summary'),/已载入 8 条操作.*其中分时 8 条.*前后值相同 3 条/);
for(const k of ['state','bid','placement','budget_state']){
  change('kind',k);assert.equal(ids().length,0);
}
change('kind','budget');assert.deepEqual(ids(),[eventId(8)]);
change('kind','same');assert.deepEqual(new Set(ids()),new Set([1,2,7].map(eventId)));
assert.doesNotMatch(text('results'),/预算调整|分时调价|执行成功/);
assert.match(text('results'),/\$01\.00/);
change('kind','unknown');assert.deepEqual(new Set(ids()),new Set([3,6].map(eventId)));
assert.match(text('results'),/后值未返回/);
change('kind','create');assert.deepEqual(ids(),[eventId(4)]);assert.match(text('event'),/创建/);
change('kind','remove');assert.deepEqual(ids(),[eventId(5)]);assert.match(text('event'),/归档/);
press('reset');assert.equal(ids().length,8);
""")

    def scene(self,body):
        head=dom.HEAD.split('const c=')[0].replace('data-trp','data-native-op')
        scripts="\n".join((ROOT/name).read_text("utf8") for name in ("native-operations.js","execution.js"))
        text=head+scripts+"\nconst real="+json.dumps(sample())+";\n"+SETUP+"\n(async()=>{"+body+"\n})();"
        proc=subprocess.run([NODE,"-"],input=text,capture_output=True,encoding="utf8",timeout=20)
        self.assertEqual(proc.returncode,0,proc.stderr[:1600])

    def test_real_serializer_dedup_dst_and_scope_filters(self):
        self.scene(r"""
const p=render();
assert.ok(at('panel'),host.textContent);
assert.match(text('coverage'),/已核回执 2 \/ 3 天.*盘中 1 天.*缺完整回执 1 天/);
assert.deepEqual(ids(),[1,4,2,3].map(eventId));
assert.match(text('summary'),/已载入 4 条操作.*其中分时 1 条/);
assert.match(text('event'),/分时策略.*\$20\.00.*\$30\.01.*结果未知.*广告位调整.*搜索结果顶部/);
assert.match(at('event',2).textContent,/否定词组.*新增否定.*-08:00/);
assert.match(at('event',3).textContent,/01:50:01.*-07:00/);
assert.doesNotMatch(text('results'),/执行成功|已生效|MCP fixture/);
assert.equal(p.parent,at('mcp'));assert.ok(!at('mcp').open);
assert.match(at('mcp').textContent,/次数不相加.*MCP fixture/);
change('source','分时策略');assert.deepEqual(ids(),[eventId(1)]);
change('level','group');assert.deepEqual(ids(),[]);
change('source','');assert.equal(ids().length,3);
change('kind','state');assert.deepEqual(ids(),[eventId(4)]);
assert.match(at('event').nodes[0].textContent,/状态.*ENABLED.*PAUSED/);
press('reset');change('kind','negative');assert.deepEqual(ids(),[eventId(2)]);
change('kind','negative_phrase');assert.deepEqual(ids(),[eventId(2)]);
change('kind','negative_exact');assert.deepEqual(ids(),[]);
change('kind','placement');assert.deepEqual(ids(),[eventId(1)]);
assert.match(at('event').nodes[0].textContent,/搜索结果顶部.*0.*5/);
press('reset');at('search').value='淋浴 3';at('search').oninput();assert.deepEqual(ids(),[eventId(3)]);
press('reset');press('pick-day',1);
assert.equal(at('day').value,'2026-11-01');assert.deepEqual(ids(),[eventId(2),eventId(3)]);
change('day','2026-10-31');
assert.match(text('empty'),/缺少完整 OpenAPI 回执/);
assert.doesNotMatch(text('summary'),/0 条/);
press('reset');active=false;change('source','其他来源');assert.equal(ids().length,4);
""")

    def test_mcp_only_legacy_and_broken_native_do_not_discard_the_original_panel(self):
        self.scene(r"""
const legacy=envelope();delete legacy.native_operations;
const p=panel();
assert.strictEqual(window.PilotNativeOperations.render(legacy,p),p);
for(const alter of [
  n=>n.stage='release',n=>n.campaign_access=false,n=>n.end_date='2026-11-03',
  n=>n.source='lingxing-mcp',n=>n.store_id='foreign',n=>n.group_id='unknown',
  n=>n.days.reverse(),n=>n.receipts[0].intraday=true,n=>n.operations.days.pop(),
  n=>n.operations.receipts[0].received_at='2026-11-02T12:00:01-08:00',
  n=>n.intraday_days=[],n=>n.total++,n=>n.unique_events++,n=>n.truncated=true,
  n=>n.items[0].success=true,n=>n.items[0].changed=false,n=>n.items[0].object_id='400',
  n=>n.items[1].group_id='111',n=>n.items[0].source='其他来源',
  n=>n.items[2].day='2026-10-31',n=>n.items[0].occurred_at='2026-11-02T11:10:03-07:00',
  n=>n.operations.items[0].shared_event=false,n=>n.operations.items[0].page++,
  n=>n.operations.items[0].fields[0].changed=true,n=>n.operations.items[1].event_id=n.items[0].event_id,
  n=>n.operations.items[0].fields[0].label='操作人员',n=>n.operations.items[0].target_label='different',
  n=>n.items.at(-1).object_id=null,n=>n.operations.items[1].categories=['state'],
  n=>n.operations.items[1].group_id='111',n=>n.operations.items[1].action_types=['unknown']
]){
  const n=source();alter(n);
  const original=render(n);
  assert.ok(at('error')&&original.isConnected&&!at('mcp')&&ids().length===0,String(alter));
  assert.doesNotMatch(host.textContent,/淋浴/);
}
render(source(),{native_operations_error:'private-reason'});
assert.ok(at('error'));assert.doesNotMatch(host.textContent,/private-reason/);
""")

    def test_known_empty_group_only_and_missing_coverage_differ(self):
        self.scene(r"""
const n=none(source());
n.start_date=n.days[0];n.status='no_record';n.campaign_access=false;
const control={start_date:n.start_date,campaign_access:false};
render(n,control);
assert.match(text('coverage'),/仅组内/);assert.ok(!at('level'));
assert.match(text('empty'),/没有匹配项.*不能据此判断/);
assert.doesNotMatch(text('coverage'),/缺完整回执/);
assert.doesNotMatch(text('kind'),/广告位|预算/);
const x=structuredClone(real.operations.items.at(-1));
n.status='ready';n.unique_events=n.operations.total=1;n.operations.items=[x];
render(n,control);
assert.deepEqual(ids(),[x.event_id]);assert.ok(!at('error'));
x.fields.push({label:'每日预算',before:'1',after:'2',changed:null});
render(n,control);assert.ok(at('error')&&!at('event'));
""")

    def test_bounded_local_pagination_and_truncation(self):
        self.scene(r"""
const n=none(source());
n.items=Array.from({length:5000},(_,i)=>({...real.items.at(-1),row:i+1,event_id:key(i+10)}));
n.total=n.unique_events=5024;n.truncated=true;
render(n);
assert.match(text('truncated'),/5,000 \/ 5,024/);assert.equal(ids().length,25);
assert.equal(text('page'),'1 / 200');
const first=ids();press('next');assert.equal(text('page'),'2 / 200');
assert.ok(ids().every(k=>!first.includes(k)));
press('prev');assert.deepEqual(ids(),first);
change('kind','negative');assert.equal(ids().length,0);
press('reset');assert.equal(text('page'),'1 / 200');
""")

    def test_real_execution_adapter_accepts_verified_native_when_mcp_lacks_receipts(self):
        self.scene(r"""
window.RuiyiFocus={enabled:true,release_kind:'focus'};
const data=envelope(source());
let calls=0;
await window.PilotExecution.mount(host,{store:data.store_id,stage:data.stage,release:data.release_id,
  request:async(path,args)=>{assert.equal(path,'ads/execution-evidence');calls++;return data;}
},scope(real));
assert.equal(calls,1);assert.equal(ids().length,4,host.textContent);
assert.ok(at('mcp')&&!at('mcp').open);
assert.match(text('mcp'),/尚未取得领星预算与出价回执/);
press('pick-day');assert.equal(calls,1);
""")
