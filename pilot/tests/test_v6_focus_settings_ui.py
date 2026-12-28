"""Read-only PC SP settings with synthetic replies. No backend or provider."""
from pathlib import Path
import shutil
import subprocess
import unittest


ASSETS = Path(__file__).resolve().parents[1] / "static" / "v6"
DOM = r"""
const assert=require('node:assert/strict');
const window={};
class Element {
  constructor(tag){this.tag=tag;this.attrs={};this.children=[];this.parent=null;}
  get isConnected(){return this.root||!!this.parent?.isConnected}
  setAttribute(k,v){this.attrs[k]=String(v)}
  removeAttribute(k){delete this.attrs[k]}
  append(...nodes){
    for(const n of nodes){
      if(n instanceof Element)n.parent=this;
      this.children.push(n);
    }
  }
  replaceChildren(...nodes){
    for(const n of this.children)if(n instanceof Element)n.parent=null;
    this.children=[];this.append(...nodes);
  }
  get textContent(){return this.children.map(n=>n instanceof Element?n.textContent:String(n)).join(' ')}
  set innerHTML(x){throw Error('Unexpected HTML')}
  query(tag){return [this,...this.children.filter(n=>n instanceof Element).flatMap(n=>n.query(tag))]
    .filter(n=>n.tag===tag)}
}
const document={createElement:tag=>new Element(tag)};
const root=new Element('div');root.root=true;
const text=()=>root.textContent;
const click=label=>{
  const b=root.query('button').find(n=>n.textContent===label);
  assert.ok(b&&!b.disabled,label);
  return b.onclick();
};
"""
DATA = r"""
const day='2026-12-14',received=day+'T17:18:19-08:00',prev='2026-12-13';
const pin={store_id:'gotonovo-us',stage:'preview',release_id:1000000563,
  start_date:'2026-12-07',end_date:prev,published_at:day+'T17:21:00-08:00'};
const scope={ad_type:'SP',campaign_id:'1234567891234567891',ad_group_id:'1234567891234567892',
  parent_asin:'B0QA000018',child_asin:'B0QA000014',category:'ALL'};
window.RuiyiFocus={enabled:true,release_kind:'focus',parents:[scope.parent_asin],children:[scope.child_asin]};
const coverage=(states={},ids=[48,49,50,51,52])=>ids.map(endpoint_id=>{
  const state=states[endpoint_id]||'captured';
  return {endpoint_id,state,observed_at:['captured','empty','no_match'].includes(state)?received:null};
});
const fields={state:'enabled',serving_status:'CAMPAIGN_STATUS_ENABLED',observed_at:day+'T17:17:22-08:00'};
const campaign={...fields,daily_budget:'1200',strategy:'legacyForSales',targeting_type:'manual',
  placement_adjustments:[{placement:'placementTop',percentage:'15'},{placement:'placementProductPage',percentage:'0'},
  {placement:'placementRestOfSearch',percentage:'3.75'},{placement:'siteAmazonBusiness',percentage:null}],
  premium_bid_adjustment:'777'};
const keyword={...fields,kind:'keyword',target_id:'1111111111111111111',text:'black <img src=x> faucet',
  match_type:'phrase',resolved_text:null,state:'paused',serving_status:null,bid:'1.5855'};
const target={...fields,kind:'target',target_id:'1111111111111111112',text:'asinSameAs = B0QA000014',
  match_type:'manual',resolved_text:'categorySameAs = 123',bid:null};
const group={...fields,default_bid:'0.80'};
const fixture=(extra={})=>({...pin,...scope,basis:'snapshot',timezone:'America/Los_Angeles',currency:'USD',
  source:'lingxing-openapi',rule_definition:null,evidence_id:'a'.repeat(64),
  snapshot_date:day,outside_period:true,campaign_access:true,group_access:true,status:'ready',reason:null,
  campaign,group,items:[keyword,target],coverage:coverage(),total:2,has_more:false,page:1,page_size:25,...extra});
const calls=[];
const display=(data=fixture(),extra={})=>window.PilotFocusSettings.mount(root,{
  pin,scope,current:()=>true,request:async args=>{calls.push(args);return data;},...extra});
const many=()=>fixture({items:Array.from({length:25},(_,i)=>({...keyword,target_id:String(1000+i),text:'first '+i})),
  total:26,has_more:true,coverage:coverage({52:'empty'})});
const last=()=>fixture({...many(),page:2,items:[{...keyword,text:'last keyword'}],has_more:false});
"""


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class FocusSettingsUi(unittest.TestCase):
    def run_script(self, checks):
        script = DOM + (ASSETS / "focus-settings.js").read_text(encoding="utf8") + DATA
        script += "\n(async()=>{\n" + checks + "\n})().catch(e=>{console.error(e);process.exitCode=1});"
        result = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf8", timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_audience_adjustments_not_mixed_with_placements_or_implicit_times(self):
        self.run_script(r"""
const item={type:'AUDIENCE_SEGMENT',percentage:'20.0',segments:['BEHAVIOR_DYNAMIC']};
const facts={start_date:'2026-11-09',end_date:null,last_over_budget_at:'2026-12-20 23:02:10',
  audience_adjustments:[item]};
const sample=campaign_facts=>display(fixture({campaign:{...campaign,campaign_facts}}));
await sample(facts);
assert.match(text(),/活动开始.*2026-11-09/);
assert.match(text(),/最近超预算（原文，未标时区）.*2026-12-20 23:02:10/);
assert.match(text(),/广告位调幅.*\+15%.*受众竞价.*\+20\.0%.*BEHAVIOR_DYNAMIC/);
assert.doesNotMatch(text(),/\+35|活动结束/);
await sample({...facts,audience_adjustments:[{...item,percentage:'0'}]});
assert.match(text(),/受众竞价.* 0%/);
await sample({...facts,audience_adjustments:[]});assert.match(text(),/受众竞价.*本次返回空列表/);
await sample({...facts,audience_adjustments:null});assert.match(text(),/受众竞价.*未返回或无法核实/);
await sample({...facts,last_over_budget_at:'2026-02-30 10:00:00',
  audience_adjustments:[item,{...item,segments:['PRIVATE_SEGMENT']}]});
assert.doesNotMatch(text(),/PRIVATE_SEGMENT|2026-02-30|20\.0%/);
assert.match(text(),/受众竞价.*待核实/);
assert.ok(text().includes('$1,200.00'));
""")

    def test_exact_source_values_and_independently_dated_snapshot(self):
        self.run_script(r"""
await display();
assert.deepEqual(calls,[{...scope,page:1,page_size:25}]);
for(const value of ['只读','领星 OpenAPI','美西时间','快照在所选区间外',day,'17:17:22','17:18:19',
  '$1,200.00','动态竞价 · 只降低','搜索结果首页顶部','+15%','0%','+3.75%','企业购','未返回',
  '默认出价','$0.80','词组匹配','已暂停','black <img src=x> faucet','$1.5855','解析结果','categorySameAs = 123',
  '竞价调整原值','777','分时规则'])assert.ok(text().includes(value),value+' missing in '+text());
assert.ok(!text().includes('777%')&&!text().includes('$0.00')&&!text().includes('undefined'));
const rows=root.query('tbody')[0].query('tr');
assert.equal(rows.length,2);
assert.ok(rows[1].textContent.includes('未返回')&&!rows[1].textContent.includes('$0.80'));
assert.equal(root.query('img').length,0);
assert.equal(root.query('button').length,0);
assert.equal(root.children[0].attrs['aria-busy'],undefined);
""")

    def test_campaign_only_with_optional_profile_and_inside_period(self):
        self.run_script(r"""
const profile='15478755476546636';
const scoped={...scope,profile_id:profile,ad_group_id:undefined,child_asin:undefined,category:'faucet'};
const args={...pin,end_date:day};
const d=fixture({end_date:day,outside_period:false,ad_group_id:null,child_asin:null,category:'faucet',
  group_access:false,group:null,items:[],total:0,coverage:coverage({},[48,50])});
await display(d,{scope:scoped,pin:args});
assert.equal(calls[0].profile_id,profile);
assert.ok(!('ad_group_id' in calls[0])&&!('child_asin' in calls[0]));
assert.ok(text().includes('$1,200.00'));
for(const value of [profile,'默认出价','关键词','快照在所选区间外'])assert.ok(!text().includes(value));
""")

    def test_group_and_campaign_have_independent_permissions(self):
        self.run_script(r"""
const partial={status:'partial',reason:'partial_settings'};
await display(fixture({...partial,campaign_access:false,campaign:null,coverage:coverage({48:'restricted'})}));
assert.ok(text().includes('未开放')&&!text().includes('$1,200')&&!text().includes('日预算'));
assert.ok(text().includes('$0.80')&&text().includes('$1.5855'));
await display(fixture({...partial,group_access:false,group:null,total:0,items:[],
  coverage:coverage({49:'restricted',51:'restricted',52:'restricted'})}));
assert.ok(text().includes('$1,200.00')&&text().includes('未开放'));
for(const k of ['默认出价','单独出价','可见 0','$0.80','faucet'])assert.ok(!text().includes(k));
await display(fixture({...partial,group:null,items:[target],total:1,coverage:coverage({49:'no_match',51:'unverified'})}));
assert.ok(text().includes('未匹配')&&text().includes('待核实')&&text().includes('解析结果'));
await display(fixture({items:[],total:0,coverage:coverage({51:'empty',52:'no_match'})}));
assert.ok(text().includes('空回执')&&text().includes('未匹配')&&text().includes('不能证明'));
assert.equal(root.query('table').length,0);
""")

    def test_unconfirmed_roster_and_denied_access_never_disclose_prices(self):
        self.run_script(r"""
const states={48:'restricted',49:'restricted',50:'outdated',51:'restricted',52:'restricted'};
const d=fixture({status:'unavailable',reason:'snapshot_unverified',outside_period:null,snapshot_date:null,
  campaign_access:false,campaign:null,group_access:false,group:null,items:[],total:0,coverage:coverage(states)});
await display(d);
assert.ok(text().includes('尚未核实')&&text().includes('已过期')&&!text().includes('$'));
await display(fixture(),{request:async()=>{throw Object.assign(Error('internal-123'),{name:'FocusDenied'});}});
assert.ok(text().includes('未开放')&&!text().includes('internal-123')&&!text().includes('$'));
assert.equal(root.query('button').length,0);
""")

    def test_rejects_inconsistent_scope_dates_times_and_mixed_settings(self):
        self.run_script(r"""
const bad=[
  {campaign_id:'11'},{ad_group_id:null},{category:'shower'},{ad_type:'SB'},{store_id:'elsewhere'},
  {release_id:202},{stage:'published'},{source:'lingxing-mcp'},{basis:'history'},{outside_period:false},
  {parent_asin:null},{child_asin:'B000000000'},{end_date:day},{evidence_id:'too short'},
  {currency:'EUR'},{timezone:'Asia/Shanghai'},{published_at:received},{rule_definition:{}},
  {group_access:false},{campaign_access:false},{coverage:coverage({50:'restricted'})},
  {coverage:coverage({52:'no_match'})},{coverage:coverage({48:'missing'})},{total:8},{page_size:10},{has_more:true},
  {campaign:{...campaign,daily_budget:'n/a'}},{group:{...group,default_bid:0.8}},
  {campaign:{...campaign,observed_at:prev+'T11:32:00-08:00'}},{items:[keyword,keyword]},
  {items:[keyword,{...target,bid:'<i>0</i>'}]},{items:[keyword,{...target,observed_at:day+'T10:00:00-07:00'}]},
  {items:[keyword,{...target,observed_at:day+'T17:20:00-08:00'}]}];
for(const patch of bad){
  await display(fixture(patch));
  assert.ok(text().includes('重新读取')&&!text().includes('$'),JSON.stringify(patch)+' '+text());
}
const n=calls.length;
await display(fixture(),{scope:{...scope,child_asin:'B000000000'}});
assert.equal(calls.length,n);
""")

    def test_pagination_pins_evidence_and_retry_always_starts_over(self):
        self.run_script(r"""
let fail=false;
await display(many(),{request:async args=>{
  calls.push(args);
  return args.page===1?many():fail?{...last(),evidence_id:'b'.repeat(64)}:last();
}});
await click('下一页');
assert.equal(calls[1].page,2);
assert.equal(calls[1].evidence_id,many().evidence_id);
assert.ok(text().includes('last keyword')&&!text().includes('first 0'));
await click('上一页');
assert.equal(calls[2].page,1);
assert.equal(calls[2].evidence_id,many().evidence_id);
fail=true;
await click('下一页');
assert.ok(!text().includes('last keyword')&&!text().includes('first 0')&&!text().includes('$'));
await click('重新读取');
assert.equal(calls[4].page,1);
assert.ok(!('evidence_id' in calls[4]));
assert.ok(text().includes('first 0'));
""")

    def test_detached_and_late_replies_do_not_replace_current_product(self):
        self.run_script(r"""
let resume;
const pending=display(null,{request:()=>new Promise(resolve=>{resume=resolve;})});
await display(fixture({campaign:{...campaign,daily_budget:'32.00'}}));
resume(fixture());
await pending;
assert.ok(text().includes('$32.00')&&!text().includes('$1,200.00'));
let current=true;
const second=display(null,{request:()=>new Promise(resolve=>{resume=resolve;}),current:()=>current});
current=false;resume(fixture());await second;
assert.ok(!text().includes('$'));
const third=display(null,{request:()=>new Promise(resolve=>{resume=resolve;})});
scope.ad_group_id='3001';resume(fixture());await third;
assert.ok(!text().includes('$'));
""")


if __name__ == "__main__":
    unittest.main()
