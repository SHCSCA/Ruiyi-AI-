"""Exercise the real V5 PG adapter with synthetic matrix, drawer and chat responses."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node.js is required to exercise the V5 adapter")
class AssignmentUi(unittest.TestCase):
    def test_daily_membership_and_evidence_link(self):
        adapter = (ROOT / "static/v5-workbench.js").read_text("utf-8").split("PilotV5.start();")[0]
        adapter = adapter.replace(
            "return {start, openProducts,",
            "return {setPage(s,m){store=s;matrix=m;},assignmentPeriods,showAssignments,ratioStrip,evidenceLink,"
            "publishContext,openProducts,")
        harness = r"""
const assert = require('node:assert/strict');
const nodes = {};
class Element {
  constructor(tag) {
    this.tag=tag;this.children=[];this.attrs={};this.style={};this.classList={remove(){},add(){}};
  }
  append(...parts){for(const p of parts){p.parentElement=this;this.children.push(p);}}
  before(node){
    const list=this.parentElement.children;
    list.splice(list.indexOf(this),0,node);
    node.parentElement=this.parentElement;
    nodes[node.id]=node;
  }
  remove(){
    if(this.id) delete nodes[this.id];
    if(this.parentElement) this.parentElement.children=this.parentElement.children.filter(x=>x!==this);
  }
  setAttribute(key,value){this.attrs[key]=value;}
  set textContent(value){this._text=String(value);this.children=[];}
  get textContent(){return (this._text||'')+this.children.map(x=>x.textContent).join('');}
  get lastElementChild(){return this.children.at(-1);}
  find(test){return test(this)?this:this.children.map(x=>x.find(test)).find(Boolean);}
}
const document = {
  documentElement:{dataset:{v6Pg:'',pilotStart:'2026-01-01',pilotToday:'2026-12-01'}},
  getElementById(id){return id==='drawerAssignmentHistory'?nodes[id]:(nodes[id]??=new Element('div'));},
  createElement(tag){return new Element(tag);},querySelector(){return new Element('button');}
};
const outer=new Element('div'),base=new Element('div');
outer.append(base);base.append(document.getElementById('waterfallList'));
const location={origin:'https://workbench.example'},window={dispatchEvent(){}};
class CustomEvent {}
let closed=0;
function closeAsinDrawer(){closed++;}
const state={dateStart:'2026-03-07',dateEnd:'2026-03-12',globalCategory:'ALL',activeTab:'daily',dailyParent:'P000000001'};
const MATRIX_COLS=[{key:'directAcos'},{key:'beAcos'}];
const requestLog=[];
const fetch=(path,options)=>new Promise(resolve=>requestLog.push({path,options,
  finish:data=>resolve({ok:true,status:200,json:async()=>data})}));
const fmtMoney=String,fmtQuantity=String,renderDrawerKeywordRanks=()=>{};
"""
        assertions = r"""
const owner=state.dailyParent,other='P000000002',asin='C000000001';
const account={store_id:'fixture',stage:'preview',release_id:9};
const range={store_id:'fixture',release_stage:'preview',release_id:9,sales_start_date:state.dateStart,
  sales_end_date:state.dateEnd,assignment_basis:'release_business_day'};
const periods=[
  {start_date:'2026-03-07',end_date:'2026-03-08',parent_asin:owner,category:'shower'},
  {start_date:'2026-03-10',end_date:'2026-03-11',parent_asin:other,category:'faucet'},
  {start_date:'2026-03-12',end_date:'2026-03-12',parent_asin:null,category:'unclassified'}];
const profile={child_asin:asin,parent_asin:null,parent_asins:[owner,other,null],assignment_history:periods};
const advertising={observed_days:5,expected_days:6};
const child={...profile,parent_asins:[owner],assignment_history:[periods[0]],advertising:{...advertising,observed_days:2}};
const family={parent_asin:owner,children:[child]};
const page={...range,parents:[family]};
const data={...range,profile,advertising,status:'ready'};
const strip=PilotV5.ratioStrip({acos_pct:'100.0000',tacos_pct:null,roas:'0.0000',
  ratio_sources:{acos:'lingxing',tacos:'zero_denominator',roas:'ratio_of_sums'}});
assert.match(strip.textContent,/ACOS100\.00%领星直返TACOS—分母为零ROAS0\.00金额汇总/);
assert.match(PilotV5.ratioStrip({acos_pct:'100.00',ad_sales:'0',ratio_sources:{acos:'lingxing'}}).textContent,
  /ACOS100\.00%领星直返 · 分母为零/);
assert.ok(!PilotV5.ratioStrip({acos_pct:'9.00'}).textContent.includes('9.00%'));
const report=PilotV5.assignmentPeriods(range,profile,advertising);
assert.equal(report.expected,6);
assert.equal(report.observed,5);
assert.equal(report.missing,1);
assert.equal(report.periods[1].start,'2026-03-09');
assert.equal(report.periods[3].parent,null);
assert.ok(report.mixed && report.unassigned);
for (const spans of [[],[periods[0],periods[0]],[periods[1],periods[0]],
    [{...periods[0],start_date:'2026-02-30'}],[{...periods[0],parent_asin:'<img onerror>'}]]) {
  assert.equal(PilotV5.assignmentPeriods(range,{...profile,assignment_history:spans},advertising),null);
}
assert.equal(PilotV5.assignmentPeriods(range,profile,{...advertising,observed_days:6}),null);
const incomplete=PilotV5.assignmentPeriods(range,child,child.advertising);
assert.equal(incomplete.mixed,false);
assert.equal(incomplete.periods[1].end,state.dateEnd);
const tr=()=>({anchor:new Element('div'),actions:new Element('div'),
  querySelector(key){return key==='[data-child-identity]'?this.anchor:this.actions;}});
PilotV5.setPage(account,page);
const row=tr();
PilotV5.rowLinks(row,owner,asin);
assert.ok(row.anchor.textContent.includes('本组 2/6 天'));
assert.ok(!row.anchor.textContent.includes('归属有变'));
PilotV5.setPage(account,{...page,parents:[family,{parent_asin:other,children:[{...child,
  parent_asins:[other],assignment_history:[periods[1]]}]}]});
const moved=tr();
PilotV5.rowLinks(moved,owner,asin);
assert.ok(moved.anchor.textContent.includes('归属有变'));
const settle=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  moved.anchor.children[0].onclick({stopPropagation(){}});
  const first=requestLog.at(-1);
  assert.ok(first.path.includes('/asins/'+asin+'/detail'));
  assert.ok(first.path.includes('release_id=9'));
  first.finish(data);
  await settle();
  const card=nodes.drawerAssignmentHistory;
  assert.ok(card);
  assert.equal(outer.children[0],card);
  for(const value of ['本行计入 2/6 天','子体有记录的 5 天','归属有变','未计入本行',
      '2026-03-09','未返回子体记录','父体待核','面盆水龙头类',other]) assert.ok(card.textContent.includes(value),value);
  assert.ok(!nodes.drawerAsinSub.textContent.includes('null'));
  PilotV5.showAssignments({...data,profile:{...profile,assignment_history:[]}},state.editingTarget);
  assert.match(nodes.drawerAssignmentHistory.textContent,/暂无法确认/);
  assert.equal(outer.children.length,2);
  const stale=PilotV5.openDetail(owner,asin);
  const staleRequest=requestLog.at(-1);
  assert.equal(nodes.drawerAssignmentHistory,undefined);
  const fresh=PilotV5.openDetail(other,asin);
  requestLog.at(-1).finish(data);
  await fresh;
  staleRequest.finish({...data,profile:{...profile,assignment_history:[]}});
  await stale;
  assert.ok(nodes.drawerAssignmentHistory.textContent.includes('归属有变'));
  const rejected=PilotV5.openDetail(owner,asin);
  requestLog.at(-1).finish({...data,release_id:8});
  await rejected;
  assert.equal(nodes.drawerAssignmentHistory,undefined);
  assert.match(nodes.drawerAsinSub.textContent,/范围或版本已变化/);
  const valid=PilotV5.openDetail(owner,asin);
  requestLog.at(-1).finish(data);
  await valid;
  state.dateStart='2026-03-08';
  PilotV5.publishContext();
  assert.equal(nodes.drawerAssignmentHistory,undefined);
  assert.equal(closed,1);
  state.dateStart=range.sales_start_date;
  const pending=PilotV5.ask('查询子体 '+asin+' 的父体归属变化');
  const q=requestLog.at(-1);
  const sent=JSON.parse(q.options.body);
  assert.equal(sent.context.parent_asin,owner);
  assert.equal(sent.context.child_asin,asin);
  const hash='e'.repeat(64);
  const scope={store_id:account.store_id,release_id:account.release_id,category:'ALL',paired:'true',
     start_date:state.dateStart,end_date:state.dateEnd,parent_asin:owner,child_asin:asin,membership_hash:hash};
  const path='/api/v1/overview/summary-cards?'+new URLSearchParams(scope);
  q.finish({data:{...account,evidence_url:path,answer_markdown:'归属已核对',scope}});
  await pending;
  const link=nodes.mcpChatBody.find(node=>node.tag==='a');
  assert.ok(link);
  const checked=new URL(link.href);
  assert.equal(checked.pathname,'/api/v1/overview/summary-cards');
  for(const [key,value] of Object.entries(scope)) assert.equal(checked.searchParams.get(key),String(value));
  assert.equal(PilotV5.evidenceLink(path,{...account,release_id:10}),null);
  assert.equal(PilotV5.evidenceLink(path,{...account,store_id:'wrong-store'}),null);
  assert.equal(PilotV5.evidenceLink('https://other.example'+path,account),null);
  assert.equal(PilotV5.evidenceLink(path+'&release_id=9',account),null);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        result = subprocess.run(["node", "-"], input=harness + adapter + assertions,
                                capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
