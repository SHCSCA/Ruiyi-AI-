"""Offline DOM tests for the real desktop report. No network or real customer data."""
from pathlib import Path
import shutil
import subprocess
import unittest

SCRIPT=Path(__file__).resolve().parents[1]/'static'/'v6'/'term-report.js'
HEAD=r"""
const assert=require('node:assert/strict');
class Node {
  constructor(tag){this.tag=tag;this.attrs={};this.nodes=[];this.parent=null;this.style={};}
  get children(){return this.nodes.filter(x=>x instanceof Node)}
  get isConnected(){return this.root||!!this.parent?.isConnected}
  setAttribute(k,v){this.attrs[k]=String(v)}
  removeAttribute(k){delete this.attrs[k]}
  append(...kids){for(const x of kids){this.nodes.push(x);if(x instanceof Node)x.parent=this;}}
  replaceChildren(...kids){for(const x of this.nodes)if(x instanceof Node)x.parent=null;this.nodes=[];this.append(...kids);}
  get textContent(){return this.nodes.map(n=>n instanceof Node?n.textContent:String(n)).join(' ')}
  set textContent(s){this.replaceChildren(s)}
  set innerHTML(s){throw Error('untrusted HTML')}
  all(k){return [this.attrs['data-trp']===k?[this]:[],...this.children.map(x=>x.all(k))].flat();}
}
const window={},document={createElement:tag=>new Node(tag)};
const host=document.createElement('section');host.root=true;
const at=(k,n=0)=>host.all(k)[n];
const text=k=>at(k)?.textContent||'';
const press=(k,n=0)=>{const e=at(k,n);assert.ok(e&&!e.disabled,'invalid click '+k);return e.onclick();};
const change=(k,v)=>{const e=at(k);e.value=v;return e.onchange?.()};
const busy=()=>host.attrs['aria-busy']==='true';
const c='1234567891234567891',g='10998888777777777655',sibling='1009876543210';
const dates=['2026-10-28','2026-10-29','2026-10-30','2026-10-31','2026-11-01','2026-11-02','2026-11-03'];
const atTime='2026-11-03T16:08:14-08:00';
const metric={basis:'source',impressions:390,clicks:10,cost:'4.505',cpc:'0.451',orders:1,units:1,sales:'21.3',acos:'21.15',roas:'4.73'};
const fingerprint='d'.repeat(64);
const ident=i=>i.toString(16).padStart(64,'0');
const term=(i=1,extra={})=>({query:'Tea  Cup',term_id:ident(i),ad_type:'SP',campaign_id:c,group_id:i===1?g:sibling,
  campaign_name:'瓷杯',group_name:'广告组 '+i,source_rows:27,observed_days:2,first_observed:dates[4],
  last_observed:dates[5],metrics:{...metric,basis:'ratio_of_sums'},...extra});
const target=i=>({target_type:'keyword',target_text:'<字面文本> '+i,target_id:'100'+i,match_type:'broad',metrics:metric,page:1,row:i+1});
const days=dates.map((day,i)=>({day,status:['missing','missing','empty','ready','ready','ready','intraday'][i],
  received_at:i<2?null:atTime,rows:i<2?null:i===2?0:80}));
const opts={store:'S',stage:'preview',release:333,last:dates[6],current:()=>true};
const payload=q=>({store_id:'S',stage:'preview',release_id:333,start_date:q.start_date,end_date:q.end_date,
  ad_type:q.ad_type,campaign_id:q.campaign_id||null,group_id:q.group_id||null,search:q.search||'',
  independent_snapshot:true,source:'lingxing-mcp',attribution:'provider_default',timezone:'America/Los_Angeles',currency:'USD',
  status:'partial',evidence_id:fingerprint,observed_at:atTime,covered_days:5,closed_days:4,intraday_days:1,
  expected_days:7,days,items:[term()],total:1,page:q.page,page_size:q.page_size,after_release:true});
function detail(q){
  const n=q.detail_date===dates[5]?26:1;
  return {...payload(q),term:term(),term_id:q.term_id,detail_date:q.detail_date,total:7,target_total:n,
    targets:Array.from({length:n},(_,i)=>target(i+1)).slice((q.page-1)*25,q.page*25),
    items:days.map((day,i)=>({day:day.day,received_at:day.received_at,status:i===3?'no_record':day.status,
      metrics:i===4?metric:i===5?{...metric,basis:'ratio_of_sums'}:null,source_rows:i===4?1:i===5?26:i<2?null:0}))};
}
const calls=[];
const serve=q=>q.term_id?detail(q):payload(q);
const open=(fn=serve,initial={},overrides={})=>window.PilotTermReport.mount(host,{...opts,...overrides,
  request:async(path,q)=>{assert.equal(path,'ads/mcp-terms');calls.push(q);return fn(q);}},initial);
"""

@unittest.skipUnless(shutil.which("node"),"requires Node.js")
class DailySearchReport(unittest.TestCase):
    def run_js(self,body):
        raw=HEAD+'\n'+SCRIPT.read_text('utf8')+'\n(async()=>{\n'+body+'\n})().catch(e=>{console.error(e);process.exitCode=1});'
        result=subprocess.run(['node','-'],input=raw,text=True,encoding='utf8',capture_output=True,timeout=8)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_render_actual_api_serializer_on_mocked_snapshots(self):
        import json
        from test_v6_mcp_terms import database, receipt, term, FIRST, LAST, CTX, METRICS
        from v6_mcp_terms import read
        from v6_data_routes import public
        item=term()
        db=database([receipt()],[(1,*item)],[(None,*item),(FIRST,*item)],
                    [("keyword","Shower","broad","9",1,2,*METRICS)])
        listing=read(db,CTX,FIRST,LAST)
        terms=read(db,CTX,FIRST,LAST,term_id=listing['items'][0]['term_id'],evidence_id=listing['evidence_id'])
        self.run_js("const records="+json.dumps(public([listing,terms]))+";\n"+r"""
const first=records[0];
await open(q=>records[q.term_id?1:0],{start_date:first.start_date,end_date:first.end_date},
           {store:first.store_id,release:first.release_id,stage:first.stage});
assert.equal(text('term'),' Raw Query ');
assert.ok(text('list').includes('6.05%'));
await press('open');
assert.equal(text('word'),' Raw Query ');
assert.ok(text('selected').includes('16.52') && !text('selected').includes('16.52×'));
assert.ok(text('targets').includes('Shower'));
await press('day-next');
assert.ok(text('selected').includes('没有该日回执'));
""")

    def test_product_scope_group_days_shared_and_wrong_scope(self):
        self.run_js(r"""
const child='B000000001',parent='P000000002';
const p={child_asin:child,parent_asin:parent,unassigned:false,category:'ALL'};
const info={...p,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',covered_days:1,matched_days:1,available_days:1};
const word=term(1,{observed_days:1,source_rows:26,first_observed:dates[5],last_observed:dates[5],
  linked_dates:[dates[5]],product_count:2,child_asins:[child],shared:true,match_types:['PHRASE']});
let lastJoin,corrupt='';
const request=async(path,q)=>{
  assert.equal(path,'ads/product-terms');calls.push(q);
  const data=serve(q);
  data.days=days.map((d,i)=>({...d,product_status:i===5?'captured':'missing',product_matched:i===5}));
  data.product={...info};
  if(corrupt==='scope')data.product.child_asin='B000000005';
  if(q.orders_max!==undefined&&!q.include_partial)return {...data,metric_filter_blocked:true,items:[],total:0};
  if(!q.term_id){
    data.items=[corrupt==='child'?{...word,child_asins:['B000000005']}:word];
  }else{
    data.term=word;data.daily_basis='whole_group';
    data.items=data.items.map((d,i)=>({...d,linked:i===5,product_count:i===5?2:null,child_asins:i===5?[child]:[]}));
    if(corrupt==='day')data.items[4].linked=true;
  }
  return data;
};
await window.PilotTermReport.mount(host,{...opts,product:p,join:x=>lastJoin=x,request},{ad_type:'SP'});
assert.equal(text('term'),'Tea  Cup');
assert.ok(text('list').includes('共享组'));
assert.ok(text('list').includes('词组'));
await press('join');assert.deepEqual(lastJoin,word);
assert.equal(calls.at(-1).traffic,undefined);assert.equal(calls.at(-1).include_partial,undefined);
change('match_type','PHRASE');change('shared','SHARED');change('traffic','CLICKS_NO_ORDERS');
change('orders_max','0');await press('apply');
assert.equal(calls.at(-1).match_type,'PHRASE');assert.equal(calls.at(-1).orders_max,'0');
assert.equal(calls.at(-1).traffic,'CLICKS_NO_ORDERS');assert.equal(calls.at(-1).include_partial,undefined);
assert.match(text('metric-blocked'),/回执未齐.*允许按已取得小计筛选/);
assert.ok(!at('term')&&!at('export'));
at('include_partial').checked=true;await press('apply');
assert.equal(calls.at(-1).include_partial,true);assert.match(text('metric-partial'),/缺失值不参与/);
await press('term');
assert.equal(calls.at(-1).include_partial,true);assert.equal(calls.at(-1).traffic,'CLICKS_NO_ORDERS');
assert.equal(text('word'),'Tea  Cup');
assert.ok(text('selected').includes('商品关联日'));
await press('day',4);assert.ok(text('selected').includes('未核商品关联'));
await press('back');
assert.equal(at('include_partial').checked,true);assert.equal(at('traffic').value,'CLICKS_NO_ORDERS');
corrupt='day';await press('term');assert(!at('word'));assert(at('retry'));
await press('back');corrupt='scope';await press('reset');assert(!at('list'));assert(at('retry'));
corrupt='child';await press('retry');assert(!at('list'));assert(at('retry'));
""")

    def test_monitor_and_group_operation_follow_only_that_days_verified_children(self):
        self.run_js(r"""
const a='B000000001',b='B000000002',parent='P000000003';
const raw=' Tea  CUP ';
const p={parent_asin:parent,unassigned:false,category:'ALL'};
const product={...p,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',
  covered_days:3,matched_days:3,available_days:3};
const word=term(1,{query:raw,linked_dates:dates.slice(4,6),product_count:2,
  child_asins:[a,b],shared:true,match_types:['BROAD']});
let edit,execution,removed=0,bad=false;
const request=async(path,q)=>{
  assert.equal(path,'ads/product-terms');calls.push(q);
  const data=serve(q);
  data.product=product;data.published_at=atTime;
  data.days=days.map((d,i)=>({...d,product_status:i>=3&&i<=5?'captured':'missing',product_matched:i>=3&&i<=5}));
  if(!q.term_id){
    data.items=q.group_id?[word]:[word,{...word,term_id:ident(2),group_id:sibling}];
    data.total=data.items.length;
  }else{
    data.term=word;data.daily_basis='whole_group';
    data.items=data.items.map((day,i)=>{
      const linked=i>=3&&i<=5;
      const child=i===4?(bad?'B000000004':a):b;
      return {...day,linked,product_count:linked?1:null,child_asins:linked?[child]:[]};
    });
  }
  return data;
};
await window.PilotTermReport.mount(host,{...opts,request,product:p,join:word=>edit=word,
  groupDay:(slot,w,day,stamp)=>{assert.ok(slot.isConnected);execution={w,day,stamp};return ()=>removed++;}},
  {ad_type:'SP'});
assert.equal(host.all('term').length,2);
await press('join');assert.deepEqual(edit.child_asins,[a,b]);
change('search',raw);await press('apply');
await press('only-group');
assert.deepEqual([calls.at(-1).group_id,calls.at(-1).campaign_id,calls.at(-1).search],[g,c,raw]);
assert.equal(calls.at(-1).evidence_id,undefined);
assert.equal(host.all('term').length,1);
await press('term');assert.equal(text('word'),raw);
await press('join');assert.deepEqual(edit.child_asins,[b]);assert.equal(edit.shared,false);
const oldJoin=at('join'),oldGroup=at('term-log');
await press('day-prev');await press('join');
assert.deepEqual(edit.child_asins,[a]);assert.equal(edit.query,raw);
oldJoin.onclick();oldGroup.onclick();assert.deepEqual(edit.child_asins,[a]);assert.equal(execution,undefined);
const n=calls.length;
await press('term-log');
assert.deepEqual(execution.w.child_asins,[a]);
assert.equal(execution.w.group_id,g);assert.equal(execution.w.campaign_id,c);
assert.equal(execution.day,dates[4]);assert.equal(execution.stamp,atTime);
assert.ok(at('term-execution'));assert.ok(!at('join'));
await press('term-return');assert.equal(removed,1);
assert.equal(calls.length,n);assert.match(text('selected'),/2026-11-01/);
await press('day-prev');assert.ok(text('selected').includes('商品关联日'));
assert.ok(!at('join')&&!at('term-log'));
await press('back');assert.equal(text('term'),raw);await press('all-groups');
assert.equal(host.all('term').length,2);assert.equal(calls.at(-1).group_id,undefined);
assert.equal(calls.at(-1).search,raw);
bad=true;await press('term');assert.ok(at('retry')&&!at('join')&&!at('term-log'));
""")

    def test_annual_review_one_ranking_and_precise_selected_period(self):
        self.run_js(r"""
const start='2025-12-14',end='2026-12-13',received_at='2026-12-14T04:20:02-08:00';
const toolbar=new Node('div'),caption=new Node('span');
const control=k=>toolbar.all(k)[0];
const segment=async value=>{const node=control('segment');node.value=value;await node.onchange();};
let timeline,hold=false,release;
async function request(path,q){
  assert.equal(path,'ads/mcp-terms');calls.push(q);
  if(hold)await new Promise(ok=>{release=ok});
  const expected_days=1+(Date.parse(q.end_date)-Date.parse(q.start_date))/86400000;
  const ds=Array.from({length:expected_days},(_,i)=>({day:new Date(Date.parse(q.start_date)+i*86400000)
    .toISOString().slice(0,10),status:'ready',rows:70,received_at}));
  const entry=i=>term(i,{source_rows:1,observed_days:1,first_observed:q.end_date,last_observed:q.end_date,
    metrics:metric,group_id:q.group_id||g,query:q.start_date+' 分组 '+i});
  const meta={...payload(q),days:ds,expected_days,covered_days:expected_days,closed_days:expected_days,
    intraday_days:0,observed_at:received_at,status:'ready'};
  if(q.term_id)return {...meta,term:entry(1),term_id:q.term_id,detail_date:q.detail_date,
    total:ds.length,target_total:1,targets:[target(1)],items:ds.map(d=>d.day===q.end_date?
      {...d,metrics:metric,source_rows:1}:{...d,status:'no_record',metrics:null,source_rows:0})};
  return {...meta,total:26,items:q.page===1?Array.from({length:25},(_,i)=>entry(i+1)):[entry(26)]};
}
const review=scope=>window.PilotTermReport.review(host,{...opts,scope,request,start,end,toolbar,caption,
  openTimeline:(row,span)=>{timeline={row,span}}});
await review();
assert.equal(control('segment').value,'all');assert.equal(control('segment').nodes.length,7);
assert.deepEqual(control('segment').nodes.map(o=>o.value),['all','0','1','2','3','4','5']);
assert.equal(calls.length,1);assert.deepEqual(calls[0],{start_date:start,end_date:end,ad_type:'ALL',page:1,page_size:25});
await press('next');assert.deepEqual(calls.at(-1),{...calls[0],evidence_id:fingerprint,page:2});
await press('prev');await press('term');assert.equal(host.all('day').length,365);
await press('term-log');assert.deepEqual(timeline.span,{start,end,day:end});
await press('back');change('match_type','TARGET');change('traffic','CLICKS_NO_ORDERS');
at('include_partial').checked=true;
await press('apply');
hold=true;const pending=segment('5');hold=false;await segment('all');
release();await pending;assert.equal(control('segment').value,'all');assert.equal(host.all('term').length,25);
await segment('5');const old=calls.at(-1);
assert.equal(old.start_date,start);assert.equal(old.end_date,'2026-02-06');
assert.equal(old.page,1);assert.equal(old.evidence_id,undefined);
assert.equal(old.traffic,'CLICKS_NO_ORDERS');assert.equal(old.match_type,'TARGET');assert.equal(old.include_partial,true);
const focus={campaign_id:c,group_id:g,profile_id:'921',ad_type:'SP',start,end:old.end_date,day:'2025-12-18'};
await review(focus);
assert.equal(control('segment').value,'5');assert.equal(calls.at(-1).start_date,focus.day);
assert.equal(calls.at(-1).end_date,focus.day);assert.equal(calls.at(-1).group_id,g);
assert.ok(!at('shared')&&!at('type'));assert.equal(calls.at(-1).traffic,undefined);
change('match_type','PHRASE');change('clicks_min','1');await press('apply');
assert.equal(calls.at(-1).profile_id,'921');assert.equal(calls.at(-1).clicks_min,'1');
assert.equal(calls.at(-1).match_type,'PHRASE');assert.equal(calls.at(-1).end_date,focus.day);
await press('term');await press('term-log');
assert.deepEqual(timeline.span,{start,end:old.end_date,day:focus.day});assert.equal(timeline.row.profile_id,'921');
await control('expand-span').onclick();
assert.equal(calls.at(-1).start_date,start);assert.equal(calls.at(-1).end_date,old.end_date);
assert.equal(calls.at(-1).group_id,g);
assert.equal(calls.at(-1).clicks_min,'1');assert.equal(calls.at(-1).match_type,'PHRASE');
await review({...focus,end});
assert.equal(control('segment').value,'all');await press('group-log');
assert.deepEqual(timeline.span,{start,end,day:focus.day});
await control('expand-span').onclick();assert.equal(calls.at(-1).end_date,end);
assert.equal(calls.at(-1).start_date,start);
""")

    def test_insights_filters_apply_before_paging_and_preserve_raw_query_and_group(self):
        self.run_js(r"""
const toolbar=new Node('div'),caption=new Node('span'),raw='  Tea  CUP ';
const start=dates[0],end=dates.at(-1);
const base={start_date:start,end_date:end,ad_type:'ALL',page:1,page_size:25};
const request=async(path,q)=>{
  assert.equal(path,'ads/mcp-terms');calls.push(q);assert.ok(!Object.hasOwn(q,'shared'));
  const data=serve(q);
  if(q.traffic&&!q.include_partial)return {...data,metric_filter_blocked:true,total:0,items:[]};
  const sample=i=>term(i,{query:raw,metrics:{...metric,orders:0,basis:'ratio_of_sums'}});
  if(q.term_id)return {...data,term:sample(1)};
  return q.group_id?{...data,items:[sample(1)]}:{...data,total:26,
    items:q.page===2?[sample(26)]:Array.from({length:25},(_,i)=>sample(i+1))};
};
await window.PilotTermReport.review(host,{...opts,toolbar,caption,start,end,request});
assert.deepEqual(calls,[base]);assert.ok(!at('shared')&&!at('from')&&!at('to'));
assert.equal(at('include_partial').type,'checkbox');assert.equal(at('include_partial').checked,false);
assert.equal(host.all('term').length,25);
const conditions={search:raw,search_mode:'exact',match_type:'BROAD',traffic:'CLICKS_NO_ORDERS',
  spend_min:'0',spend_max:'9007199254740993.005',clicks_min:'1',clicks_max:'888',
  orders_min:'0',orders_max:'0',acos_min:'0',acos_max:'300.01'};
for(const [name,value] of Object.entries(conditions))change(name,value);
await press('apply');assert.deepEqual(calls.at(-1),{...base,...conditions});
assert.ok(at('metric-blocked')&&!at('term')&&!at('empty'));
assert.doesNotMatch(text('results'),/0 个组词组合/);
at('include_partial').checked=true;await press('apply');
const expected={...base,...conditions,include_partial:true};
assert.deepEqual(calls.at(-1),expected);assert.match(text('metric-partial'),/按已取得的小计/);
await press('next');assert.deepEqual(calls.at(-1),{...expected,page:2,evidence_id:fingerprint});
assert.equal(host.all('term').length,1);assert.equal(text('term'),raw);
await press('prev');await press('only-group');
const group={...expected,ad_type:'SP',campaign_id:c,group_id:g};
assert.deepEqual(calls.at(-1),group);assert.ok(at('all-groups')&&!at('only-group'));
await press('term');
const drill={...group,evidence_id:fingerprint,term_id:ident(1),detail_date:dates[5]};
assert.deepEqual(calls.at(-1),drill);
await press('target-next');assert.deepEqual(calls.at(-1),{...drill,page:2});
const reads=calls.length;await press('back');assert.equal(calls.length,reads);
for(const [name,value] of Object.entries(conditions))assert.equal(at(name).value,value,name);
assert.equal(at('include_partial').checked,true);
await press('all-groups');assert.deepEqual(calls.at(-1),expected);
await press('reset');assert.deepEqual(calls.at(-1),base);
assert.equal(at('include_partial').checked,false);assert.equal(at('traffic').value,'ALL');
assert.equal(at('search').value,'');assert.equal(at('acos_max').value,'');
change('search_mode','exact');change('search',raw);at('include_partial').checked=true;
await press('apply');assert.deepEqual(calls.at(-1),{...base,search_mode:'exact',search:raw});
assert.equal(at('include_partial').checked,false);
""")

    def test_insights_validate_decimal_intervals_and_blocked_response_contract(self):
        self.run_js(r"""
const toolbar=new Node('div'),caption=new Node('span');
let fault='';
const request=async(path,q)=>{
  calls.push(q);
  if(fault==='totals')return {...payload(q),metric_filter_blocked:true};
  if(fault==='wrong-type')return {...payload(q),metric_filter_blocked:'true'};
  const absent=dates.map(day=>({day,status:'missing',received_at:null,rows:null}));
  if(fault||q.spend_min)return {...payload(q),metric_filter_blocked:true,items:[],total:0,status:'unavailable',
    days:absent,covered_days:0,closed_days:0,intraday_days:0,observed_at:null,after_release:null};
  return {...payload(q),metric_filter_blocked:false};
};
await window.PilotTermReport.review(host,{...opts,toolbar,caption,start:dates[0],end:dates[6],request});
assert.ok(at('term'));
change('clicks_min','1.2');await press('apply');assert.equal(calls.length,1);assert.match(text('message'),/整数/);
change('clicks_min','');change('spend_min','9007199254740993.000000000000000001');
change('spend_max','9007199254740993.000000000000000000');await press('apply');
assert.match(text('message'),/下限不能高于上限/);assert.equal(calls.length,1);
change('spend_min','0');await press('apply');assert.ok(at('metric-blocked'));assert.ok(!at('retry'));
assert.equal(calls.at(-1).spend_min,'0');assert.equal(calls.at(-1).include_partial,undefined);
at('include_partial').checked=true;await press('apply');assert.ok(at('retry'));
for(const invalid of ['not-filtered','totals','wrong-type']){
  fault=invalid;await press('reset');assert.ok(at('retry')&&!at('metric-blocked')&&!at('term'),invalid);
}
await open();assert.ok(!at('traffic')&&!at('advanced')&&!at('include_partial')&&!at('search_mode'));
""")

    def test_real_product_and_group_modules_keep_product_and_day_bound(self):
        import json
        import test_v6_product_terms as api
        from test_v6_products_ui import ProductUiTests

        client=api.ProductTerms()
        self.addCleanup(client.doCleanups)
        client.setUp()
        first=client.get(parent_asin=api.PARENT).json()
        word=first['items'][0]
        q=dict(parent_asin=api.PARENT,term_id=word['term_id'],evidence_id=first['evidence_id'])
        detail=[client.get(**q,detail_date=str(day)).json() for day in (api.FIRST,api.LAST)]
        modules='\n'.join(file.read_text('utf8') for file in (SCRIPT,SCRIPT.with_name('execution.js')))
        ProductUiTests._run_ui(self,modules+'\nconst [first,linked,other]='+json.dumps([first,*detail])+';\n'+r"""
const {store_id,stage,release_id,start_date,end_date,published_at}=first;
const {child_asin,parent_asin,category}=first.product;
const meta={store_id,stage,release_id,start_date,end_date,category};
let editor;
window.PilotV5={openDetail:(...args)=>{editor=args}};
const tr=k=>main.find(x=>x.attrs['data-trp']===k);
const clickTerm=k=>{const b=tr(k);assert.ok(b,k+' missing');b.onclick();};
window.PilotV6Products.open({...meta,level:'child',boundParent:parent_asin,asin:child_asin,tab:'terms',canOperate:true});
await send({meta,level:'child',page:1,total:1,items:[{child_asin,parent_asin,title:'面盆龙头',assignment:'assigned'}]});
assert.equal(last().path,'/api/v2/ads/product-terms');
assert.equal(last().params.child_asin,child_asin);assert.equal(last().params.parent_asin,parent_asin);
await send(first);clickTerm('term');await send(linked);
assert.equal(tr('word').text,' Raw Query ');clickTerm('join');
const pick=body.find(x=>x.attrs['data-vp']==='pick-child');
assert.equal(pick.text,child_asin);pick.handlers.click();
assert.deepEqual(editor,[parent_asin,child_asin,{edit:true,keyword:' Raw Query '}]);
clickTerm('term-log');
const q={store_id,release_id:String(release_id),ad_type:'SP',campaign_id:'90',group_id:'91',
  start_date,end_date:start_date};
assert.equal(last().path,'/api/v2/ads/execution-evidence');assert.deepEqual(last().params,q);
const stale=last();
clickTerm('term-return');assert.ok(stale.signal.aborted);
assert.equal(tr('word').text,' Raw Query ');assert.ok(tr('targets').text.includes('waterfall'));
stale.finish({});await step();assert.ok(!tr('term-execution'));
clickTerm('term-log');
await send({...q,release_id,published_at,stage,source:'lingxing-mcp',items:[],total:0,
  status:'unavailable',reason:'missing_execution_receipts'});
assert.match(tr('term-execution').text,/尚未取得/);
clickTerm('term-return');clickTerm('day-next');
assert.equal(last().params.detail_date,end_date);
await send(other);assert.ok(!tr('join')&&!tr('term-log'));
assert.match(tr('selected').text,/整组 · 未核商品关联/);
clickTerm('back');clickTerm('only-group');
assert.equal(last().path,'/api/v2/ads/product-terms');
assert.equal(last().params.child_asin,child_asin);assert.equal(last().params.parent_asin,parent_asin);
assert.equal(last().params.group_id,'91');assert.equal(last().params.campaign_id,'90');
const late=last();
handlers['pilot-v6-context']({detail:{...meta,start_date:end_date}});
assert.ok(late.signal.aborted);
late.finish(first);await step();
assert.ok(!tr('term')&&!tr('join')&&!tr('term-log'));
assert.equal(last().path,'/api/v2/products');assert.equal(last().params.start_date,end_date);
""")

    def test_actual_product_api_result_renders_independent_days(self):
        import json
        import test_v6_product_terms as api
        client = api.ProductTerms()
        self.addCleanup(client.doCleanups)
        client.setUp()
        first = client.get().json()
        term = first['items'][0]
        args = dict(term_id=term['term_id'], evidence_id=first['evidence_id'])
        days = [client.get(**args,detail_date=str(d)).json() for d in (api.FIRST,api.LAST)]
        self.run_js("const [record,...daily]="+json.dumps([first,*days])+";\n"+r"""
const info={store:record.store_id,stage:record.stage,release:record.release_id,product:record.product,
  request:async(path,q)=>{
    assert.equal(path,'ads/product-terms');
    return q.term_id?daily.find(d=>d.detail_date===q.detail_date):record;
  }};
await window.PilotTermReport.mount(host,info,{start_date:record.start_date,end_date:record.end_date,ad_type:'SP'});
assert.equal(text('term'),' Raw Query ');
assert.ok(text('list').includes('共享组'));
assert.equal(at('join'),undefined);
await press('open');assert.ok(text('selected').includes('商品关联日'));
assert.ok(text('targets').includes('waterfall'));
await press('day-next');assert.ok(text('selected').includes('整组 · 未核商品关联'));
assert.ok(!at('join')&&!at('term-log'));
await press('back');assert.equal(text('term'),' Raw Query ');
""")

    def test_default_week_and_server_filters(self):
        self.run_js(r"""
await open();
assert.deepEqual(calls[0],{ad_type:'ALL',start_date:dates[0],end_date:dates[6],page:1,page_size:25});
assert.ok(text('results').includes('报表默认归因'));
assert.ok(text('results').includes('仅列已观察小计'));
assert.ok(text('results').includes('版本发布后采集'));
assert.equal(text('term'),'Tea  Cup');
assert.equal(at('term').attrs['data-term-id'],ident(1));
assert.ok(text('list').includes('21.15%'));assert.ok(!text('list').includes('2,115.00%'));
assert.ok(text('list').includes('$4.51'));
change('type','SP');change('search',' Tea  ');
await press('apply');
assert.equal(calls[1].search,' Tea  ');assert.equal(calls[1].ad_type,'SP');
assert.equal(calls[1].evidence_id,undefined);
change('to','2026-10-00');await press('apply');assert.ok(text('message').includes('62 天'));
change('to','2026-12-31');await press('apply');assert.equal(calls.length,2);
await press('reset');assert.deepEqual(calls[0],calls[2]);
""")

    def test_exact_group_calendar_day_and_target_paging(self):
        self.run_js(r"""
await open(serve,{ad_type:'SP',campaign_id:c,group_id:g,start_date:dates[0],end_date:dates[6]});
assert.ok(at('type').disabled);
change('from','2026-10-01');await press('apply');assert.equal(calls.length,1);
await press('reset');await press('term');
const arg=calls.at(-1);
assert.equal(arg.evidence_id,fingerprint);assert.equal(arg.group_id,g);assert.equal(arg.term_id,ident(1));
assert.equal(arg.detail_date,dates[5]);assert.equal(arg.ad_type,'SP');
assert.ok(!busy());assert.equal(text('word'),'Tea  Cup');
assert.equal(host.all('day').length,7);
assert.ok(at('day',0).textContent.includes('缺回执'));
assert.ok(at('day',2).textContent.includes('报表为空'));
assert.ok(at('day',3).textContent.includes('无匹配'));
assert.ok(at('day',6).textContent.includes('盘中无匹配'));
assert.ok(text('selected').includes('美西接收 2026-11-03 16:08:14'));
assert.ok(text('targets').includes('<字面文本> 25'));
await press('target-next');
assert.deepEqual(calls.at(-1),{...arg,page:2});assert.ok(text('targets').includes('<字面文本> 26'));
assert.ok(at('target-next').disabled);
await press('day',0);
assert.equal(at('targets'),undefined);assert.ok(text('selected').includes('没有该日回执'));
await press('day',3);assert.ok(text('selected').includes('此组未匹配'));assert.ok(!text('selected').includes('$0.00'));
await press('day-next');assert.deepEqual(calls.at(-1),{...arg,detail_date:dates[4]});
assert.equal(at('day',4).attrs['aria-pressed'],'true');
change('metric','acos');
assert.ok(at('day',4).textContent.includes('21.15%'));
assert.ok(at('day',5).textContent.includes('21.15%'));
await press('back');assert.ok(at('list'));assert.equal(at('targets'),undefined);
assert.equal(calls.length,5);
""")

    def test_duplicate_query_different_group_and_currency_boundaries(self):
        self.run_js(r"""
const zero={...metric,sales:'0.00',acos:'99999999999.99',cost:'0',roas:'0',clicks:0,cpc:'48.85'};
const payload2=q=>({...payload(q),items:[
  term(1,{ad_type:'SB',metrics:zero,source_rows:1,observed_days:1,first_observed:dates[5]}),
  term(2,{metrics:{...metric,cost:'9007199254740993.005',acos:'99999999999.99'}})],total:2});
await open(payload2);
assert.equal(host.all('term').length,2);
assert.equal(at('term',0).textContent,at('term',1).textContent);
assert.notEqual(at('term',0).attrs['data-term-id'],at('term',1).attrs['data-term-id']);
assert.ok(text('list').includes('SB 含视频'));
assert.ok(text('list').includes('$9,007,199,254,740,993.01'));
assert.ok(text('list').includes('99,999,999,999.99%'));
assert.equal(host.all('source-value').length,3);
const evidence=at('source-value',1);
assert.equal(evidence.tag,'details');assert.ok(evidence.nodes[0].textContent.includes('— · 零分母'));
assert.ok(evidence.textContent.includes('领星原值 99999999999.99%'));
assert.ok(!evidence.nodes[0].textContent.includes('99'));
""")

    def test_no_evidence_empty_and_no_matches_are_not_equivalent(self):
        self.run_js(r"""
const bare=q=>({...payload(q),total:0,items:[]});
await open(q=>({...bare(q),status:'unavailable',days:dates.map(day=>({day,status:'missing',received_at:null,rows:null})),
  observed_at:null,after_release:null,covered_days:0,closed_days:0,intraday_days:0}));
assert.ok(text('empty').includes('没有可用回执'));assert.ok(!text('results').includes('$0.00'));
const later="2026-11-04T09:55:22-08:00";
const full=(q,rows)=>({...bare(q),status:'empty',days:dates.map(day=>({day,status:rows?'ready':'empty',received_at:later,rows})),
  observed_at:later,covered_days:7,closed_days:7,intraday_days:0});
await open(q=>full(q,0));assert.ok(text('empty').includes('均为空'));
await open(q=>full(q,4));assert.ok(text('empty').includes('没有匹配'));
assert.ok(!text('empty').includes('均为空'));
""")

    def test_page_and_search_evidence_binding(self):
        self.run_js(r"""
const servePage=q=>({...payload(q),total:26,items:q.page===1?Array.from({length:25},(_,i)=>term(i+1)):[term(26)]});
await open(servePage);assert.equal(host.all('term').length,25);
change('search','Tea ');await press('apply');await press('next');
assert.deepEqual(calls.at(-1),{...calls[1],evidence_id:fingerprint,page:2});
assert.equal(host.all('term').length,1);assert.ok(at('next').disabled);assert.equal(text('page'),'2 / 2');
await press('prev');assert.equal(calls.at(-1).page,1);assert.equal(calls.at(-1).evidence_id,fingerprint);
await open(q=>({...servePage(q),evidence_id:q.page===2?ident(21):fingerprint}));
await press('next');assert.ok(at('retry'));assert.ok(!at('term'));
await press('retry');assert.equal(calls.at(-1).page,1);assert.equal(calls.at(-1).evidence_id,undefined);
""")

    def test_invalid_and_mixed_scope_rejected(self):
        self.run_js(r"""
for(const initial of [{group_id:g},{group_id:1,campaign_id:c},{ad_type:'X'}, {start_date:'2026-12-44'}]){
  await open(serve,initial);assert.ok(host.textContent.includes('范围无效'));assert.ok(!at('term'));
}
assert.equal(calls.length,0);
for (const bad of [{release_id:332},{store_id:'other'},{stage:'verified'},{currency:'JPY'},{source:'openapi'},
   {attribution:'7d'},{independent_snapshot:false},{expected_days:8},{covered_days:7},{page:4},
   {days:[days[1],...days.slice(1)]},{status:'ready'},{items:[term(),term()],total:2},
   {items:[term(1,{group_id:1234})]},{items:[term(1,{metrics:{...metric,cost:1.1}})]}]){
  await open(q=>({...payload(q),...bad}));assert.ok(at('retry'));assert.ok(!at('list'));
}
await open(q=>({...payload(q),items:[term(2)]}),{campaign_id:c,group_id:g});assert.ok(!at('term'));
await open(()=>{throw Error('private-provider-error')});
assert.ok(!text('results').includes('private-provider-error'));
""")

    def test_stale_async_queries_and_back_while_loading(self):
        self.run_js(r"""
let resolve;
const operation=open(()=>new Promise(r=>{resolve=r}));
assert.ok(busy());await open(q=>({...payload(q),items:[term(1,{query:'New'})]}));
resolve(payload(calls[0]));await operation;assert.equal(text('term'),'New');assert.ok(!busy());
await open(q=>q.term_id?new Promise(r=>{resolve=r}):payload(q));
const late=press('open');assert.ok(busy());await press('back');assert.ok(at('list'));assert.ok(!busy());
resolve(detail(calls.at(-1)));await late;assert.ok(!at('calendar'));assert.equal(text('term'),'Tea  Cup');
""")

    def test_mixed_daily_rows_and_targets_are_never_shown(self):
        self.run_js(r"""
for (const bad of [
   d=>d.detail_date=dates[0],d=>d.term.query='tea  cup',d=>d.term.group_id=sibling,d=>d.target_total++,
   d=>d.items[1].source_rows=0,d=>d.items[3].status='empty',
   d=>d.items[4].received_at=null,d=>d.items[4].metrics={...metric,acos:'x'},
   d=>d.targets[0].row=1,d=>d.targets[0].row=3,d=>d.targets[1].target_type='unsafe',d=>d.evidence_id=ident(2)]){
   await open(q=>{const d=serve(q);if(q.term_id)bad(d);return d;});
   await press('term');assert.ok(at('retry'));assert.ok(!at('calendar'));assert.ok(!at('targets'));
   await press('back');assert.ok(at('term'));
}
""")
