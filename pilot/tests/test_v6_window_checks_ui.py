"""Exercise the PC sync page against isolated window and history responses."""
from pathlib import Path
import shutil
import subprocess
import unittest


ASSET = Path(__file__).resolve().parents[1] / 'static' / 'v6' / 'data-center.js'
DOM = r"""
const assert=require('node:assert/strict');
const location={origin:'https://fixture.invalid',search:''};
const nodes={}, requests=[];
let dialog, detailsOverride, late, ledgerFail=false, merchant;
function element(){
  return {listeners:{},attrs:{},isConnected:true,
    setAttribute(k,v){this.attrs[k]=String(v)},
    addEventListener(k,fn){this.listeners[k]=fn},
    querySelector(){return null},showModal(){this.open=true},close(){this.open=false}};
}
const document={createElement:element,body:{append(d){dialog=d}},
  getElementById(id){return nodes[id]??=element()}};
const ids={1:'a'.repeat(64),7:'b'.repeat(64),30:'c'.repeat(64)};
const until='2026-11-03';  // windows cross the US fall-back clock change
const starts={1:until,7:'2026-10-28',30:'2026-10-05'};
const testTime='2026-11-04T06:00:12-08:00';
function record(days,status='matched',extra={}){
  const proof=['matched','different'].includes(status);
  return {days,first:starts[days],last:until,status,check_id:proof?ids[days]:null,
    difference_count:proof?(status==='matched'?0:2):null,checked_at:proof?testTime:null,...extra};
}
const snapshots=(release_id,extra={})=>({release_id,store_id:'TEST-US',stage:'preview',
 start_date:'2026-09-15',end_date:'2026-11-04',last_closed:until,server_today:'2026-11-04',
 intraday:true,received_at:testTime,published_at:'2026-11-04T06:00:13-08:00',rows:100,
 audit_history:[{kind:'period_v1',outcome:'different',checks:19},{kind:'sp_campaign_reports_v1',outcome:'insufficient',checks:2}],
 window_checks:[record(7),record(30),record(1)],...extra});
let pinned=snapshots(304),live=snapshots(405,{window_checks:[record(1,'different')]});
const context=()=>({store_id:pinned.store_id,stage:pinned.stage,release_id:pinned.release_id,view:'sync',
 start_date:'2026-11-02',end_date:'2026-11-04'});
const window={location,PilotV5:{releaseContext:context},PilotSourceHub:{mount(host,options){merchant=options}}};
const history={id:'d'.repeat(64),kind:'period_v1',outcome:'different',same_inputs:false,
 first:starts[30],last:until,checked_at:testTime,summary:{rows:509,difference_count:1}};
const totals={amount:'1685.25',spend:'22.01',ad_sales_amount:'150.00',acos:'14.67',tacos:'1.31',roas:'6.82'};
async function fetch(url,opt){
  assert.equal(opt.method,'GET');
  const path=url.pathname.slice('/api/v2/'.length), args=Object.fromEntries(url.searchParams);
  requests.push([path,args]);
  const list=(page,items,total=items.length)=>({release_id:pinned.release_id,items,page,total,page_size:1});
  let result;
  if(path==='sync') result=args.release_id?pinned:live;
  else if(path==='audit/checks'){
    if(ledgerFail)throw Error('列表加载失败');
    result=list(+args.page,[history],150);
  }else{
    assert.ok(path.startsWith('audit/checks/'));
    const key=path.split('/').at(-1);
    const p=pinned.window_checks.find(r=>r.check_id===key);
    assert.ok(p);
    const {days,first,last,difference_count}=p;
    const items=difference_count?[{day:last,asin:'B00Q'+args.page,field:'volume',left:'12',right:'15'}]:[];
    result={...list(+args.page,items,args.search?items.length:difference_count),id:key,first,last,
      same_inputs:true,kind:days===1?'daily_recheck_v1':'period_v1',
      product_summary:{rows:222,fields:['volume','spend','amount'],days,difference_count,
        daily_totals:totals,control_totals:totals},
      selected_side:'left',daily_comparison:{left:totals,right:totals},...detailsOverride};
    if(late)await late;
  }
  return {status:200,ok:true,json:async()=>result};
}
const load=()=>window.PilotV6Sync.load(context());
const html=()=>nodes['tab-sync'].innerHTML;
const badge=()=>nodes.navAuditBadge;
const status=(n,s)=>assert.ok(html().includes('data-ry-window="'+n+'" data-status="'+s+'"'),n+' '+s);
const click=(ry,value='')=>nodes['tab-sync'].listeners.click({target:{closest(){return {dataset:{ry,value}}}}});
const detail=days=>click('window-check',ids[days]);
"""


@unittest.skipUnless(shutil.which("node"), "Requires Node for the PC sync page")
class WindowChecks(unittest.TestCase):
    def run_js(self, test, query=''):
        code = DOM + "\nlocation.search=" + repr(query) + ";\n" + ASSET.read_text('utf-8') + """
let finished=false;
process.on('beforeExit',()=>{if(!finished)throw Error('Unresolved fixture request')});
(async()=>{
""" + test + """
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{finished=true});
"""
        result = subprocess.run(['node', '-'], input=code, capture_output=True, encoding='utf8', timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pinned_dates_ignore_historical_differences_and_newer_live_status(self):
        self.run_js(r"""
await load();
for(const n of [1,7,30])status(n,'matched');
assert.equal(badge().textContent,'3/3');
assert.ok(badge().title.startsWith('本版产品表现'));
assert.ok(!badge().title.includes('全店'));
assert.ok(html().includes('近 7 个已结日')&&html().includes('近 30 个已结日'));
assert.ok(html().includes('2026-10-05 至 2026-11-03'));
assert.ok(html().includes('仅核对可加总字段'));
assert.ok(html().includes('21 项')&&html().includes('最新版本 #405'));
assert.ok(nodes['ry-table'].innerHTML.includes('其他批次 · 存在差异'));
assert.deepEqual(requests.map(q=>q[0]),['sync','sync','audit/checks']);
""")

    def test_real_difference_overrides_pending_and_outside_with_no_historical_gap(self):
        self.run_js(r"""
pinned=snapshots(306,{audit_history:[],complete_scope:true,start_date:'2026-10-27',
  window_checks:[record(1,'pending'),record(7,'different'),record(30,'outside')]});
await load();
status(1,'pending');status(7,'different');status(30,'outside');
assert.equal(badge().textContent,'有差异');
assert.ok(html().includes('2 项差异'));
assert.equal((html().match(/data-ry="window-check"/g)||[]).length,1);
const n=requests.length;
await detail(1);await detail(30);await click('window-check','../other');
assert.equal(requests.length,n);
await detail(7);
assert.ok(dialog.innerHTML.includes('存在差异'));
assert.ok(dialog.innerHTML.includes('B00Q1'));
""")

    def test_no_full_claim_when_coverage_missing_not_checked_or_invalid(self):
        self.run_js(r"""
pinned=snapshots(307,{window_checks:null,complete_scope:true});
await load();
assert.equal(badge().textContent,'待核');
assert.ok(!html().includes('data-ry="window-check"'));
pinned=snapshots(308,{last_closed:null,window_checks:[]});
await load();
assert.equal(badge().textContent,'未覆盖');assert.ok(html().includes('尚无已结日'));
pinned=snapshots(309,{window_checks:[record(1),record(7,'invalid'),record(30,'pending')]});
await load();
assert.equal(badge().textContent,'需复核');status(7,'invalid');
pinned=snapshots(310,{start_date:until});
await load();status(1,'matched');status(7,'outside');status(30,'outside');
assert.equal(badge().attrs['data-status'],'outside');
""")

    def test_malformed_stale_future_and_duplicate_proofs_do_not_link(self):
        self.run_js(r"""
for(const bad of [{first:'2026-10-27'},{last:'2026-11-04'},{difference_count:2},
 {checked_at:'2026-11-04T06:00:14-08:00'},{checked_at:null},{check_id:ids[1]},
 {check_id:'<img src=x>'},{check_id:null}]){
  pinned=snapshots(311,{window_checks:[record(7,'matched',bad),record(30),record(1)]});
  await load();status(7,'invalid');
  assert.equal(badge().attrs['data-status'],'invalid');
  assert.ok(!html().includes('<img'));assert.ok(!html().includes('data-value="'+ids[7]+'"'));
}
pinned=snapshots(312);pinned.window_checks.push(record(30,'different'));
await load();status(30,'invalid');assert.ok(!html().includes('data-value="'+ids[30]+'"'));
""")

    def test_direct_drill_from_unrelated_page_and_pagination_reuse_pinned_proof(self):
        self.run_js(r"""
pinned=snapshots(313,{window_checks:[record(1),record(7),record(30,'different')]});
await load();await click('page','14');
assert.ok(!nodes['ry-table'].innerHTML.includes(ids[30]));
await detail(30);
assert.ok(dialog.open);assert.equal(requests.at(-1)[0],'audit/checks/'+ids[30]);
assert.equal(requests.at(-1)[1].release_id,'313');assert.equal(requests.at(-1)[1].store_id,'TEST-US');
assert.ok(dialog.innerHTML.includes('222 行')&&dialog.innerHTML.includes('区间请求'));
assert.ok(dialog.innerHTML.includes('美西核对区间'));
assert.ok(dialog.innerHTML.includes('<td>'+starts[30]+' 至 '+pinned.last_closed+'</td>'));
assert.ok(dialog.innerHTML.includes('1,685.25'));assert.ok(!dialog.innerHTML.includes('509 行'));
await click('dpage','2');
assert.equal(requests.at(-1)[1].page,'2');assert.ok(dialog.innerHTML.includes('B00Q2'));
await click('close');await detail(1);
assert.ok(dialog.innerHTML.includes('源三率')&&dialog.innerHTML.includes('左侧批次 · 本版'));
assert.ok(dialog.innerHTML.includes('未发现字段差异'));
""")

    def test_drill_refuses_other_proof_receipt_and_release(self):
        self.run_js(r"""
await load();
for(const mismatch of [{id:ids[1]},{same_inputs:false},{first:starts[30]},{last:'2026-11-01'},
  {kind:'daily_recheck_v1'},{product_summary:null},{page:3},{total:25},
  {product_summary:{difference_count:0,days:30}},{product_summary:{difference_count:1,days:7}},
  {release_id:305}]){
  detailsOverride=mismatch;
  await detail(7);
  assert.ok(dialog.innerHTML.includes('无法读取明细'));
  assert.ok(!dialog.innerHTML.includes('1,685.25'));
}
""")

    def test_late_drill_and_failed_history_cannot_change_release_status(self):
        self.run_js(r"""
ledgerFail=true;
await load();
assert.ok(nodes['ry-table'].innerHTML.includes('列表加载失败'));
assert.equal(badge().attrs['data-status'],'matched');
let done;
late=new Promise(resolve=>{done=resolve});
const old=detail(7);
assert.ok(dialog.open);
pinned=snapshots(400,{window_checks:[record(1,'different')]});
await load();
assert.equal(dialog.open,false);
done();await old;
assert.equal(dialog.open,false);
assert.equal(badge().textContent,'有差异');
assert.ok(!dialog.innerHTML.includes('1,685.25'));
""")

    def test_execution_deep_link_does_not_load_the_checks_tab(self):
        self.run_js(r"""
await load();
assert.equal(merchant.initial,'execution');assert.equal(merchant.release,304);
assert.ok(!html().includes('data-ry-window'));
assert.equal(requests.length,2);
await click('tab','checks');status(1,'matched');
await click('tab','merchant');assert.equal(merchant.initial,'execution');
""", '?view=sync&panel=execution')
