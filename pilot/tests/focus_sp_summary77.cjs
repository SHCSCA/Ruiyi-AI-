// Run with node tests/focus_sp_summary77.cjs. Only synthetic in-memory responses.
'use strict';
const assert=require('node:assert/strict');
class Node {
  constructor(tag){this.tag=tag;this.nodes=[];this.attrs={};this.classList={add(){},remove(){}};this.style={};}
  get isConnected(){return this===body||!!this.parent?.isConnected;}
  // The campaign search form binds listeners to its first element, skipping text nodes.
  get firstElementChild(){return this.nodes.find(n=>n instanceof Node)??null;}
  get childElementCount(){return this.nodes.filter(n=>n instanceof Node).length;}
  get textContent(){return this.nodes.map(n=>n instanceof Node?n.textContent:String(n)).join('');}
  set textContent(value){this.replaceChildren(value);}
  setAttribute(k,v){this.attrs[k]=String(v);}
  removeAttribute(k){delete this.attrs[k];}
  addEventListener(k,fn){this['on'+k]=fn;}
  add(option){this.append(option);}
  append(...list){for(const n of list){if(n instanceof Node)n.parent=this;this.nodes.push(n);}}
  replaceChildren(...list){for(const n of this.nodes)if(n instanceof Node)n.parent=null;this.nodes=[];this.append(...list);}
  remove(){this.parent.nodes=this.parent.nodes.filter(n=>n!==this);this.parent=null;}
  focus(){document.activeElement=this;}
  find(fn){
    if(this.hidden)return;
    if(fn(this))return this;
    for(const n of this.nodes)if(n instanceof Node){const child=n.find(fn);if(child)return child;}
  }
}
const body=new Node('body'),main=new Node('main');
body.append(main);
const child='B000000001',parent='P000000001';
globalThis.document={body,documentElement:body,createElement:tag=>new Node(tag),querySelector:s=>s==='main'?main:null};
globalThis.Option=class {constructor(label,value){this.textContent=label;this.value=value;}};
globalThis.window={addEventListener(){},RuiyiFocus:{enabled:true,parents:[parent],children:[child]}};
const calls=[];
globalThis.fetch=(url,options)=>new Promise(resolve=>{
  const [path,query]=url.split('?');
  calls.push({path,options,params:Object.fromEntries(new URLSearchParams(query)),
    send:json=>resolve({ok:true,json:async()=>json})});
});
// Keep this fixture's dependencies in v6_pc_public_code.SCRIPTS order.
require('../static/v6/operation-display.js');
require('../static/v6/execution.js');
require('../static/v6/term-group-day.js');
require('../static/v6/term-report.js');
require('../static/v6/sp-placements.js');
require('../static/v6/matrix-targets.js');
require('../static/v6/evidence-notes.js');
require('../static/v6/products.js');
const at=k=>main.find(n=>n.attrs['data-vp']===k);
const read=k=>at(k)?.textContent||'';
const click=k=>{const b=at(k);assert.ok(b&&!b.disabled,k);b.onclick();};
const receipt=()=>main.find(n=>n.className==='vp-promo-evidence');
const expand=()=>{const detail=receipt();detail.open=true;detail.ontoggle();};
const filter=value=>{const n=at('spend-filter');n.value=value;n.onchange();};
const send=async payload=>{calls.at(-1).send(payload);await new Promise(done=>setImmediate(done));};
const ctx={store_id:'GOTONOVO-US',release_id:1000000001,stage:'preview',category:'ALL',
  child_asin:child,parent_asin:parent,unassigned:false,ad_type:'SP',published_at:'2026-12-16T08:00:00-08:00',
  currency:'USD',timezone:'America/Los_Angeles'};
function row(index,status,product_cost,report_cost=null,difference=null){
  const day=new Date(Date.parse('2026-12-15')-index*86400000).toISOString().slice(0,10);
  const compared=['matched','different'].includes(status),absent=status==='missing';
  const children=Number(product_cost!==null||report_cost!==null);
  return {day,status:absent?'missing':status==='pending'?'pending':report_cost===null?'no_record':'ready',
    received_at:absent?null:ctx.published_at,source_rows:absent?null:Number(report_cost!==null),
    after_release:absent?null:false,spend_check:{scope:'product',status,children,
      product_cost,report_cost,difference,product_received_at:children?ctx.published_at:null,
      compared_children:Number(compared),different_children:Number(status==='different')}};
}
function payload(days,items=[]){
  const covered_days=days.filter(r=>r.received_at).length,pending_days=days.filter(r=>r.status==='pending').length;
  return {...ctx,start_date:days.at(-1).day,end_date:days[0].day,level:'campaigns',source:'lingxing-mcp',
    attribution:'provider_default',independent_snapshot:true,evidence_id:'f'.repeat(64),expected_days:days.length,
    covered_days,pending_days,closed_days:covered_days-pending_days,intraday_days:0,matched_days:days.filter(r=>r.source_rows).length,
    observed_at:covered_days?ctx.published_at:null,after_release:covered_days?false:null,
    status:!covered_days?'unavailable':covered_days-pending_days<days.length?'partial':items.length?'ready':'empty',
    page:1,page_size:20,total:items.length,items,has_more:false,days};
}
async function show(data,price) {
  const level=data.child_asin?'child':'parent';
  const meta={...ctx,child_asin:data.child_asin,start_date:data.start_date,end_date:data.end_date};
  window.PilotV6Products.open({...meta,asin:data.child_asin||parent,boundParent:parent,level,tab:'campaigns'});
  await send({meta,level,page:1,total:1,items:[{child_asin:data.child_asin,parent_asin:parent,title:'商品',
    values:{ads_sp_cost:price},display:{},sources:{}}]});
  assert.equal(calls.at(-1).path,'/api/v2/ads/campaigns');
  await send({meta:{...meta,level:'campaigns',window:7,metric_scope:'complete',coverage_status:'ALL',summary_only:true},
    page:1,page_size:25,total:0,items:[],coverage:{profiles:[],settings:[],reports:[]}});
  const report=calls.at(-1);
  assert.equal(report.path,'/api/v2/ads/product-performance-evidence');
  assert.equal(report.params.child_asin,data.child_asin||undefined);assert.equal(report.params.parent_asin,parent);
  assert.equal(report.params.start_date,data.start_date);
  await send(data);
}
(async()=>{
  const year=payload(Array.from({length:365},(_,i)=>row(i,'missing','1.02')));
  await show(year,'372.30');
  assert.ok(at('spend-summary'),main.textContent);
  assert.match(read('spend-product'),/365 \/ 365 天.*\$372\.30/);
  assert.match(read('spend-report'),/0 \/ 365 天.*—/);
  assert.match(read('spend-comparable'),/同日可比 0 天.*—/);
  assert.doesNotMatch(read('promo-report'),/0 个活动|共 0 条|\$0\.00/);
  assert.ok(!at('spend-proof'));
  const entries=calls.length;
  expand();
  assert.equal((read('spend-proof').match(/\$1\.02/g)||[]).length,31);
  assert.match(read('spend-page'),/1 \/ 12 页/);
  for(let i=1;i<12;i++)click('spend-next');
  assert.ok(at('spend-next').disabled);assert.match(read('spend-proof'),/2025-12-16/);
  filter('matched');assert.match(read('spend-proof'),/没有符合该状态/);
  filter('missing');assert.match(read('spend-page'),/1 \/ 12 页/);
  assert.equal(calls.length,entries);

  const metrics={impressions:30,clicks:6,cost:'9007199254740998.019',cpc:null,
    sales:null,orders:null,units:null,acos:null,roas:null,basis:'ratio_of_sums'};
  const item={id:'b'.repeat(64),campaign_id:'88',ad_group_id:null,source_rows:4,
    observed_days:4,configuration_only:false,metrics};
  const mixed=payload([
    row(0,'different','0.005','0.004','0.001'),
    row(1,'different','9007199254740993.004','9007199254740993.005','-0.001'),
    row(2,'matched','0.00','0.00','0.00'),row(3,'incomplete',null,'5.01'),
    row(4,'no_match','0.01'),row(5,'pending','1.02'),row(6,'missing','1.80'),row(7,'missing',null)
  ],[item]);
  await show(mixed);
  assert.match(read('spend-product'),/6 \/ 8 天.*\$9,007,199,254,740,995\.839/);
  assert.match(read('spend-report'),/4 \/ 8 天.*\$9,007,199,254,740,998\.019/);
  assert.match(read('spend-comparable'),/同日可比 3 天.*2 天有差异/);
  assert.equal((read('spend-comparable').match(/\$9,007,199,254,740,993\.009/g)||[]).length,2);
  assert.match(read('spend-alert'),/2 天/);
  expand();const reads=calls.length;
  for(const [state,n] of Object.entries({different:2,matched:1,comparable:3,missing:2,pending:1,no_match:1,incomplete:1})){
    filter(state);assert.equal(read('spend-page'),n+' 天');
  }
  filter('different');assert.match(read('spend-proof'),/−\$0\.001/);
  filter('matched');assert.match(read('spend-proof'),/\$0\.00/);
  assert.equal(calls.length,reads);
  click('promo-groups');
  await send({...mixed,level:'groups',campaign_id:'88',items:[{...item,ad_group_id:'92'}]});
  assert.ok(at('promo-days'));assert.ok(!at('spend-summary'));
  expand();assert.ok(!at('spend-proof')&&!at('spend-filter'));
  click('promo-back');assert.equal(at('spend-filter').value,'matched');
  const bad=structuredClone(mixed);bad.days[0].spend_check.difference='0';
  await show(bad);assert.ok(!at('spend-summary'));assert.ok(main.find(n=>n.attrs.role==='alert'));
  const part={...row(0,'incomplete','2.00'),targeted_children:1,status:'ready',source_rows:1};
  Object.assign(part.spend_check,{children:2,compared_children:1,different_children:1});
  const full={...row(1,'matched','3.60','3.60','0'),targeted_children:2,source_rows:2};
  Object.assign(full.spend_check,{children:2,compared_children:2});
  const days=[part,full,row(2,'matched','0','0','0')];
  const joined={...item,observed_days:3,source_rows:4,metrics:{...metrics,cost:'5.80'}};
  const targeted={...payload(days,[joined]),child_asin:null,closed_days:2,status:'partial'};
  await show(targeted,'5.60');
  assert.match(read('spend-targeted'),/子体定向 2 天.*部分覆盖 1 天/);
  assert.match(at('spend-targeted').className,/vp-warn/);
  assert.match(read('spend-partial-alert'),/1 个子体日有差异/);
  assert.match(read('spend-comparable'),/同日可比 2 天.*0 天有差异/);
  expand();assert.match(read('spend-proof'),/子体定向 1\/2.*子体定向 2\/2/);
  assert.match(at('spend-target-gap').className,/vp-warn/);
  filter('targeted-partial');assert.equal(read('spend-page'),'1 天');
  filter('targeted');assert.equal(read('spend-page'),'2 天');
  const groupItem={...joined,id:'c'.repeat(64),ad_group_id:'92'};
  const group={...targeted,level:'groups',campaign_id:'88',items:[groupItem]};
  click('promo-groups');
  const drift=structuredClone(group);delete drift.days[1].targeted_children;
  await send(drift);assert.ok(main.find(n=>n.attrs.role==='alert'));
  click('promo-back');click('promo-groups');await send(group);
  assert.ok(!at('spend-summary')&&!at('promo-execution')&&at('promo-target-note'));
  const detail={...group,detail_id:groupItem.id,items:[{...groupItem,
    days:days.map(({spend_check,...r},i)=>({...r,metrics:{...metrics,impressions:10,clicks:2,
      basis:i===1?'ratio_of_sums':'source',cost:['2.20','3.60','0.00'][i]}}))}]};
  click('promo-days');const mismatch=structuredClone(detail);delete mismatch.items[0].days[1].targeted_children;
  await send(mismatch);assert.ok(main.find(n=>n.attrs.role==='alert'));
  click('promo-back');click('promo-days');await send(detail);
  assert.ok(at('spend-target-gap')&&at('spend-target-day')&&!at('spend-summary'));
  assert.match(at('promo-day-execution').parent.textContent,/2026-12-13/);
  for(const change of [
    d=>d.days[0].targeted_children=0,d=>d.days[0].targeted_children=3,d=>d.days[0].targeted_children='1',
    d=>d.days[1].targeted_children=null,d=>d.closed_days=3,d=>d.status='ready',
    d=>delete d.days[1].spend_check
  ]){
    const invalid=structuredClone(targeted);change(invalid);await show(invalid);
    assert.ok(!at('spend-summary')&&main.find(n=>n.attrs.role==='alert'),String(change));
  }
  const zero={basis:'source',impressions:0,clicks:0,cost:'0.0000',sales:null,orders:null,units:null,
    cpc:null,acos:null,roas:null};
  const prior={...row(1,'matched','0','0','0'),targeted_children:1,partial_report:false,conversion_pending_rows:1};
  const short={...item,source_rows:1,observed_days:1,conversion_pending_rows:1,conversion_pending_days:1,metrics:zero};
  const historical=payload([prior],[short]);
  await show(historical,'0.00');
  assert.match(read('promo-history-incomplete'),/历史转化未返回 1 天/);
  assert.doesNotMatch(read('promo-report'),/盘中|转化待返回/);
  assert.match(read('spend-comparable'),/同日可比 1 天.*\$0\.00.*\$0\.00/);
  const cells=()=>main.find(n=>n.tag==='tbody').nodes[0].nodes.map(n=>n.textContent);
  assert.deepEqual(cells().slice(2,7),['00','$0.00—','——','—','——']);
  expand();assert.match(read('spend-proof'),/历史转化未返回.*子体定向 1\/1/);
  click('promo-groups');
  const single={...short,id:'e'.repeat(64),ad_group_id:'96'};
  const singleGroup={...historical,level:'groups',campaign_id:'88',items:[single]};
  await send(singleGroup);assert.match(cells()[1],/历史转化未返回/);
  assert.deepEqual(cells().slice(2,7),['00','$0.00—','——','—','——']);
  click('promo-days');
  const {spend_check,...priorDay}=prior;
  await send({...singleGroup,detail_id:single.id,items:[{...single,days:[{...priorDay,metrics:zero}]}]});
  assert.match(cells()[0],/历史转化未返回.*子体定向 1\/1/);
  assert.deepEqual(cells().slice(1,6),['00','$0.00—','——','—','——']);
  assert.ok(!at('promo-day-execution'));
  for(const change of [d=>delete d.days[0].targeted_children,d=>d.days[0].partial_report=true,
    d=>d.days[0].conversion_pending_rows=2,d=>d.items[0].metrics.sales='0',d=>d.items[0].metrics.units=0,
    d=>d.items[0].metrics.orders=0,d=>d.items[0].metrics.cost=null,d=>d.items[0].metrics.clicks=1]){
    const invalid=structuredClone(historical);change(invalid);await show(invalid);
    assert.ok(!at('spend-summary')&&main.find(n=>n.attrs.role==='alert'),String(change));
  }
  const live={...row(0,'matched','0','0','0'),partial_report:true,conversion_pending_rows:1,
    status:'intraday',received_at:'2026-12-15T13:05:00-08:00'};
  const multi={...short,conversion_pending_rows:2,conversion_pending_days:2,observed_days:2,source_rows:2,
    metrics:{...zero,basis:'ratio_of_sums'}};
  const mixedConversion={...payload([live,prior],[multi]),intraday_days:1,partial_days:1,closed_days:1,status:'partial'};
  await show(mixedConversion,'0.00');assert.match(cells()[1],/转化不完整/);
  assert.match(read('promo-report'),/盘中 1 天 · 转化待返回.*历史转化未返回 1 天/);
  click('promo-days');
  await send({...mixedConversion,detail_id:multi.id,items:[{...multi,
    days:[live,prior].map(({spend_check,...r})=>({...r,metrics:zero}))}]});
  const dailyFilter=main.find(n=>n.attrs['aria-label']==='日报日期筛选');
  dailyFilter.value='history-conversion';dailyFilter.onchange();
  assert.match(cells()[0],/2026-12-14.*历史转化未返回/);
  dailyFilter.value='conversion';dailyFilter.onchange();
  assert.match(cells()[0],/2026-12-15.*盘中 · 转化待返回/);
  function subset(index,n,product,subtotal,report,diff,count){
    const day={...row(index,'incomplete',product),status:'ready',targeted_children:n,source_rows:n,
      sibling_check:{product_cost:subtotal,report_cost:report,difference:diff}};
    Object.assign(day.spend_check,{children:8,compared_children:n,different_children:count});
    return day;
  }
  const some=subset(0,3,'125.30','77.90','77.90','0.00',0);
  const oneScope={...payload([some],[{...item,observed_days:1,source_rows:3,
    metrics:{...metrics,cost:'77.90'}}]),child_asin:null,closed_days:0,status:'partial'};
  await show(oneScope,'125.30');
  assert.match(read('spend-product'),/1 \/ 1 天.*\$125\.30/);
  assert.match(read('spend-report'),/0 \/ 1 天.*—.*另有 3 个可比子体日 · 日报小计 \$77\.90/);
  assert.match(read('spend-comparable'),/同日可比 0 天.*商品 —.*日报 —/);
  assert.doesNotMatch(read('spend-comparable'),/77\.90|125\.30/);
  assert.ok(!at('spend-partial-alert'));expand();
  assert.match(read('subset-product_cost'),/可比 3\/8 子体小计 \$77\.90/);
  assert.match(read('subset-report_cost'),/可比 3\/8 子体小计 \$77\.90/);
  assert.match(read('subset-difference'),/可比 3\/8 子体小计 \$0\.00/);
  const firstValues=at('spend-proof').find(n=>n.tag==='tbody').nodes[0].nodes;
  assert.ok(firstValues[2].textContent.startsWith('$125.30'));
  assert.ok(firstValues[3].textContent.startsWith('—'));assert.ok(firstValues[4].textContent.startsWith('—'));
  const part2=subset(1,2,'12.00','4.123','4.123','0',2);
  const part3=subset(2,1,'20.20','0.10','0.30','-0.20',1);
  const complete=row(3,'matched','3.60','3.60','0');
  const subsetItem={...item,source_rows:7,observed_days:4,metrics:{...metrics,cost:'85.923'}};
  const split={...payload([some,part2,part3,complete],[subsetItem]),child_asin:null,status:'partial',closed_days:1};
  await show(split,'161.10');
  assert.match(read('spend-subset'),/另有 6 个可比子体日 · 日报小计 \$82\.323/);
  assert.match(read('spend-comparable'),/同日可比 1 天.*0 天有差异.*\$3\.60.*\$3\.60/);
  assert.match(read('spend-partial-alert'),/已确认 3 个子体日有差异/);
  expand();filter('partial-different');
  assert.equal(read('spend-page'),'2 天');assert.match(read('spend-proof'),/可比子体差额相抵/);
  assert.match(read('spend-proof'),/−\$0\.20/);
  const splitGroup={...split,level:'groups',campaign_id:'88',items:[{...subsetItem,id:'d'.repeat(64),ad_group_id:'99'}]};
  for(const mutate of [r=>delete r.sibling_check,r=>Object.assign(r.sibling_check,
    {product_cost:'77.80',report_cost:'77.80'})]){
    click('promo-groups');
    const drift=structuredClone(splitGroup);mutate(drift.days[0]);await send(drift);
    assert.ok(main.find(n=>n.attrs.role==='alert'));
    click('promo-back');assert.match(read('spend-subset'),/\$82\.323/);
  }
  click('promo-groups');await send(splitGroup);
  assert.ok(at('promo-days')&&!at('spend-summary')&&!at('spend-subset'));expand();
  assert.ok(!at('subset-product_cost')&&!at('subset-report_cost')&&!at('subset-difference'));
  for(const mutate of [
    d=>d[0].sibling_check=null,d=>d[0].sibling_check.product_cost=77.90,
    d=>d[0].sibling_check.report_cost='77,90',d=>delete d[0].sibling_check.difference,
    d=>d[0].sibling_check.difference='0.00001',d=>d[0].sibling_check.extra='0.00',
    d=>d[0].spend_check.different_children=1,d=>d[1].spend_check.compared_children=0,
    d=>d[2].spend_check.different_children=0,d=>d[3].sibling_check=d[0].sibling_check
  ]){
    const invalid=structuredClone(split);mutate(invalid.days);await show(invalid);
    assert.ok(!at('spend-summary')&&main.find(n=>n.attrs.role==='alert'),String(mutate));
  }
  // A sealed empty group report is a receipt. Latest recovery attempts are
  // separate diagnostics: neither role nor archival coverage comes from them.
  window.RuiyiFocus.release_kind='focus';
  window.PilotSpFilters={create:()=>new Node('div')};
  const receipts=[3,4,5,6].map(index=>row(index,'matched','1','1','0'));
  const stamps=receipts.map(r=>r.day).reverse();
  const amount={basis:'source',impressions:10,clicks:1,cost:'1',sales:'2',orders:1,units:1,cpc:'1',acos:'50',roas:'2'};
  const ad={...item,period_status:'complete',metrics:{...amount,basis:'ratio_of_sums',impressions:40,clicks:4,
    cost:'4',sales:'8',orders:4,units:4}};
  const listing={...payload(receipts,[ad]),selection_id:'5'.repeat(64),unfiltered_total:1,filters:{},
    targeted_as_of:'2026-12-16T12:00:00.000000+00:00',
    selection_totals:{priced_items:1,source_rows:4,pending_rows:0,conversion_pending_rows:0,cost:'4'}};
  const review={status:'verified',term_status:'verified',linked_dates:[stamps[3]],term_dates:[stamps[3]],
    empty_term_dates:[stamps[3]],shared_dates:[]};
  const recovery={checked_at:'2026-12-17T08:00:30-08:00',days:[
    {day:stamps[0],status:'unverified_roster'},{day:stamps[1],status:'unverified_empty'},
    {day:stamps[2],status:'missing_measure'}]};
  const focusedItem={...ad,id:'6'.repeat(64),ad_group_id:'91',review,recovery};
  const focused={...listing,selection_id:'7'.repeat(64),level:'groups',campaign_id:ad.campaign_id,items:[focusedItem]};
  const focusedDays={...focused,detail_id:focusedItem.id,items:[{...focusedItem,
    days:receipts.map(({spend_check,...r})=>({...r,metrics:amount}))}]};
  await show(listing,'4');click('promo-groups');
  assert.equal(calls.at(-1).params.review_days,'1');
  await send(focused);
  assert.match(read('promo-recovery'),/独占待核 1 天.*空查询待核 1 天.*缺推广指标 1 天/);
  assert.match(at('promo-recovery').title,/未核实.*缺原件.*最新核对时间.*08:00:30.*非采集时间/);
  assert.match(read('promo-terms'),/含空回执 1 天/);
  assert.match(read('promo-review-dates'),/1 天/);
  click('promo-days');await send(focusedDays);
  const byDay=main.find(n=>n.attrs['aria-label']==='日报日期筛选');
  byDay.value='recovery';byDay.onchange();
  assert.match(read('promo-report'),/缺推广指标.*空查询待核.*独占待核/);
  assert.ok(!at('promo-day-execution')&&!at('promo-day-terms'));
  assert.match(read('promo-report'),/\$1\.00/);
  byDay.value='empty-words';byDay.onchange();
  assert.equal(read('promo-day-terms'),'定向组空回执');
  assert.ok(!at('promo-day-recovery')&&at('promo-day-execution'));
  click('promo-back');
  // A newer advisory may disappear without changing the pinned daily ledger.
  click('promo-days');const noHint=structuredClone(focusedDays);delete noHint.items[0].recovery;
  await send(noHint);assert.ok(at('promo-day-terms')&&!at('promo-day-recovery'));click('promo-back');
  click('promo-days');const shifted=structuredClone(focusedDays);delete shifted.items[0].review.empty_term_dates;
  await send(shifted);assert.ok(main.find(n=>n.attrs.role==='alert'));click('promo-back');
  click('promo-back');
  for(const mutate of [
    v=>v.days[0].status='private-internal-code',v=>v.days[0].extra='private-internal-code',
    v=>v.days.reverse(),v=>v.days[2].day=stamps[3],v=>v.days[2].day=v.days[1].day,
    v=>v.days[0].day='2025-12-01',v=>v.days[0]=null,v=>v.days=[],v=>v.days='bad',
    v=>v.checked_at='2026-12-17T08:00:30-07:00',v=>v.checked_at='private-internal-code',
    v=>v.checked_at='2026-12-15T06:30:00-08:00'
  ]){
    const invalid=structuredClone(focused);mutate(invalid.items[0].recovery);
    click('promo-groups');await send(invalid);
    assert.ok(!at('promo-recovery')&&at('promo-terms')&&at('promo-days'),String(mutate));
    assert.doesNotMatch(read('promo-report'),/private-internal-code/);
    click('promo-back');
  }
  for(const value of [[],[stamps[0]],[stamps[3],stamps[3]],'invalid']){
    const invalid=structuredClone(focused);invalid.items[0].review.empty_term_dates=value;
    click('promo-groups');await send(invalid);
    assert.ok(main.find(n=>n.attrs.role==='alert')&&!at('promo-terms'));
    click('promo-back');
  }
  console.log('SP receipt scope, exact totals, recovery hints, empty group days and pagination passed.');
})().catch(e=>{console.error(e);process.exitCode=1;});
