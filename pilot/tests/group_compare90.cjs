// node tests/group_compare90.cjs
// Pure Node DOM fixture. No browser, database, upstream client or HTTP server.
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const files=[];
class Element {
  constructor(tag){this.tag=tag;this.children=[];this.attrs={};}
  get isConnected(){return !!(this.root||this.parent?.isConnected);}
  get textContent(){return this.children.map(n=>n instanceof Element?n.textContent:String(n)).join('');}
  set textContent(text){this.replaceChildren(text);}
  set innerHTML(_){throw Error('untrusted markup');}
  setAttribute(k,v){this.attrs[k]=String(v);}
  removeAttribute(k){delete this.attrs[k];}
  append(...list){for(const n of list){if(n instanceof Element)n.parent=this;this.children.push(n);}}
  replaceChildren(...list){for(const n of this.children)if(n instanceof Element)n.parent=null;this.children=[];this.append(...list);}
  find(key){
    if(this.attrs['data-cmp']===key)return this;
    for(const n of this.children)if(n instanceof Element){const match=n.find(key);if(match)return match;}
  }
  click(){assert.equal(this.tag,'a');assert.equal(this.href,'blob:test');files.at(-1).name=this.download;}
}
const root=new Element('main');root.root=true;
const env={window:{},document:{createElement:tag=>new Element(tag)},Blob,
  URL:{createObjectURL(blob){files.push({blob});return 'blob:test';},revokeObjectURL(){}},
  setTimeout(fn){fn();},fetch(){throw Error('unexpected network request');}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/v6/group-compare.js'),'utf8'),env);
const component=env.window.PilotGroupCompare;
const at=k=>root.find(k),text=k=>at(k)?.textContent||'';
const set=(k,value)=>{const item=at(k);item.value=value;item.onchange();};
const press=k=>{const b=at(k);assert.ok(b&&!b.disabled,k);return b.onclick();};
const day=n=>new Date(Date.parse('2026-12-15')-n*86400000).toISOString().slice(0,10);
const clock=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',
  day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const keys=['impressions','clicks','cost','orders','units','sales'];
const isMoney=k=>k==='sales'||k==='cost';
function receipt(i,source,status,patch={}){
  if(['missing','unlinked','unavailable'].includes(status)){
    return {source:null,status,rows:null,received_at:null,values:null};
  }
  const wall=clock.format(Date.parse(day(status==='intraday'?i:i-1)+'T18:02:04Z')).replace(' ','T');
  const received_at=wall+(wall.endsWith('11:02:04')?'-07:00':'-08:00');
  const rows=['ready','intraday'].includes(status)?2:0;
  const values=rows?{impressions:120,clicks:4,cost:'1.020',sales:'6.320',orders:1,units:2,...patch}:null;
  return {source,status,rows,received_at,values};
}
// Independent test oracle in mills, including costs beyond JS safe integers.
function scalar(k,v){return isMoney(k)?BigInt(v.replace('.','')):BigInt(v);}
function wire(k,v){
  if(!isMoney(k))return Number(v);
  const n=(v<0n?-v:v).toString().padStart(4,'0');
  return (v<0n?'-':'')+n.slice(0,-3)+'.'+n.slice(-3);
}
function fixture(length=365){
  const pin={store_id:'fixture',stage:'preview',release_id:1000000090,ad_type:'SP',timezone:'America/Los_Angeles',
    currency:'USD',campaign_id:'9812781882777777777',group_id:'1211667289999999999',
    start_date:day(length-1),end_date:day(0),evidence_id:'c'.repeat(64),targeted_as_of:'2026-12-16T01:00:00.000000+00:00'};
  const days=[];
  for(let i=length-1;i>=0;i--){
    const row={day:day(i),linked:true,shared:i===8,
      product:receipt(i,'account','ready'),terms:receipt(i,'group','ready',{impressions:95})};
    if(i===0)row.terms=receipt(i,'account','intraday',{cost:'456.780'});
    if(i===1)row.terms=receipt(i,null,'missing');
    if(i===2)row.product=receipt(i,null,'unavailable');
    if(i===3)Object.assign(row,{linked:false,terms:receipt(i,null,'unlinked'),product:receipt(i,null,'unlinked')});
    if(i===4)Object.assign(row,{product:receipt(i,'account','empty'),terms:receipt(i,'account','no_record')});
    if(i===5)row.terms.values.cost=null;
    if(i===6)row.product.values.units=null;
    if(i===7)for(const side of [row.product,row.terms]){
      side.values={impressions:0,clicks:0,cost:'0.000',orders:0,units:0,sales:'0.000'};
    }
    if(i===8||i===9){
      row.product.values.cost=i===8?'9007199254740993.005':'0.004';
      row.terms.values.cost=i===8?'9007199254740993.004':'0.005';
      row.product.values.orders=0;
    }
    row.difference=Object.fromEntries(keys.map(k=>[k,null]));
    days.push(row);
  }
  const summary={};
  for(const k of keys){
    let p=0n,t=0n,n=0,diff=0;
    for(const r of days){
      if(!r.linked||r.product.status!=='ready'||r.terms.status!=='ready'||
        r.product.values[k]==null||r.terms.values[k]==null)continue;
      const a=scalar(k,r.product.values[k]),b=scalar(k,r.terms.values[k]);
      n++;p+=a;t+=b;diff+=Number(a!==b);r.difference[k]=wire(k,a-b);
    }
    summary[k]={comparable_days:n,different_days:diff,product:n?wire(k,p):null,
      terms:n?wire(k,t):null,difference:n?wire(k,p-t):null};
  }
  return {
    data:{...pin,expected_days:length,product:{child_asin:'B000000001',parent_asin:'P000000001',category:'ALL'},
      search:'selected phrase only',page:3,total:487,items:[],
      days:days.map(r=>({day:r.day,product_matched:r.linked,received_at:r.terms.received_at,rows:r.terms.rows,
        status:!r.linked?'missing':r.terms.status==='no_record'?'empty':r.terms.status}))},
    comparison:{...pin,basis:'whole_group',days,summary}
  };
}
function attach(input,request=async()=>input.comparison){
  const state={current:true,calls:0};
  const panel=component.create({data:input.data,current:()=>state.current,
    request:async()=>{state.calls++;return request(state.calls);}});
  root.replaceChildren(panel);
  const toggle=open=>{panel.open=open;return panel.ontoggle();};
  assert.equal(panel.tag,'details');assert.equal(at('open').tag,'summary');
  assert.equal(state.calls,0);assert.ok(!panel.open&&!at('rows'));
  return {state,toggle};
}
async function run(){
  const annual=fixture();
  const {state,toggle}=attach(annual);
  await toggle(true);assert.equal(state.calls,1);assert.ok(at('summary'),root.textContent);
  assert.match(text('open'),/同组逐日对照/);assert.match(root.textContent,/共享组金额不能归给当前子体/);
  assert.match(root.textContent,/分别统计.*保留零点击原词.*不能解释其他指标/);
  assert.doesNotMatch(root.textContent,/只收录至少获得一次广告点击/);
  assert.match(text('summary'),/可比 359 \/ 365 天.*有差异 2 天.*差额 \$0\.00.*差额相抵/);
  assert.doesNotMatch(text('summary'),/456\.78/);
  assert.equal(at('rows').children.length,31);assert.match(text('rows'),/^2026-12-15/);
  assert.ok(at('prev').disabled);assert.match(text('page'),/1 \/ 12/);
  const found=[];
  for(let i=1;i<=12;i++){
    found.push(...at('rows').children.map(r=>r.children[0].textContent.slice(0,10)));
    if(i!==12)press('next');
  }
  assert.deepEqual(found,annual.comparison.days.map(r=>r.day).reverse());
  assert.ok(at('next').disabled);press('prev');assert.match(text('page'),/11 \/ 12/);
  await toggle(false);await toggle(true);assert.equal(state.calls,1);
  for(const [kind,n] of Object.entries({different:2,matched:357,comparable:359,unlinked:1,
      intraday:1,missing:4,shared:1})){
    set('filter',kind);assert.match(text('page'),new RegExp('^'+n+' 天'));
  }
  assert.match(text('rows'),/共享组.*\$9,007,199,254,740,993\.005.*\$0\.001/);
  set('filter','different');assert.match(text('rows'),/−\$0\.001/);
  set('metric','orders');assert.match(text('rows'),/−1/);
  set('metric','units');assert.match(text('summary'),/可比 359 \/ 365 天/);
  assert.equal(at('rows').children.length,0);assert.ok(at('export').disabled);
  set('metric','sales');assert.match(text('summary'),/可比 360 \/ 365 天/);
  set('metric','cost');set('filter','matched');assert.match(text('rows'),/\$0\.00/);
  set('filter','intraday');assert.equal(at('rows').children[0].children[3].textContent,'—');
  set('filter','missing');assert.match(text('rows'),/缺回执.*未核实.*空回执.*无匹配.*指标未返回/);
  assert.doesNotMatch(text('rows'),/\$0\.00/);
  set('metric','impressions');set('filter','different');assert.equal(at('rows').children.length,0);
  set('filter','basis');press('next');press('export');
  const csv=await files.at(-1).blob.text(),lines=csv.trim().split(/\r?\n/);
  assert.ok(files.at(-1).name.endsWith('.csv'));assert.equal(lines.length,360);
  assert.match(lines[0],/整组推广商品.*组内全部原词.*差额/);
  assert.match(lines[0],/查询开始美西日.*查询截止美西日.*定向回执截止.*证据标识/);
  assert.ok(lines.slice(1).every(s=>s.includes(annual.data.start_date)&&s.includes(annual.data.end_date)&&
    s.includes(annual.data.targeted_as_of)&&s.includes(annual.data.evidence_id)));
  assert.ok(lines[1].includes(annual.data.campaign_id)&&lines[1].includes(annual.data.group_id));
  const expected=annual.comparison.days.filter(d=>d.difference.impressions>0).map(d=>d.day).reverse();
  assert.deepEqual(lines.slice(1).map(line=>line.slice(1,11)),expected);
  assert.equal(state.calls,1);
  assert.match(text('diff-cost'),/花费 2 天/);
  assert.ok(!at('diff-impressions'));
  assert.ok(!at('diff-units')&&!at('diff-clicks'));
  press('diff-orders');assert.equal(at('metric').value,'orders');assert.equal(at('filter').value,'different');
  assert.equal(at('rows').children.length,2);assert.equal(at('diff-orders').attrs['aria-pressed'],'true');
  press('diff-export');
  const mismatches=(await files.at(-1).blob.text()).trim().split(/\r?\n/);
  assert.equal(mismatches.length,5);
  assert.equal(mismatches.filter(s=>s.includes('"订单"')).length,2);
  assert.equal(mismatches.filter(s=>s.includes('"花费"')).length,2);
  assert.equal(mismatches.filter(s=>s.includes('"曝光"')).length,0);
  assert.ok(mismatches.every(s=>!s.includes('456.780')));
  assert.ok(mismatches.some(s=>s.includes('"-0.001"')));
  press('diff-orders');assert.equal(at('filter').value,'all');
  assert.equal(state.calls,1);
  state.current=false;at('export').onclick();at('diff-export').onclick();assert.equal(files.length,2);

  const single=attach(fixture(1));await single.toggle(true);
  assert.match(text('summary'),/可比 0 \/ 1 天.*推广 —.*原词 —.*差额 —/);
  assert.match(text('summary'),/暂无可比日期/);
  assert.doesNotMatch(text('summary'),/false|undefined|null/);
  assert.match(text('rows'),/盘中/);
  assert.ok(!at('differences')&&!at('diff-export'));
  assert.doesNotMatch(text('summary'),/\$0/);
  const empty=fixture(8),index=3;
  const groupDay=empty.comparison.days[index];
  groupDay.product=receipt(4,'account','ready');
  groupDay.terms=receipt(4,'group','empty');
  Object.assign(empty.data.days[index],{status:'empty',term_source:'group',term_expected_groups:1,
    term_received_groups:1,term_empty_groups:1,product_incomplete:true});
  await attach(empty).toggle(true);set('filter','empty');
  assert.equal(at('rows').children.length,1);
  assert.match(text('rows'),/\$1\.02.*定向组空回执.*—/);
  assert.doesNotMatch(text('rows'),/\$0\.00|无匹配|缺回执/);
  press('export');
  const output=(await files.at(-1).blob.text()).split(/\r?\n/);
  assert.equal(output.length,2);
  assert.match(output[1],/"","定向组空回执","定向组回执".*,"","定向组空回执",/);
  assert.ok(output[1].includes(empty.data.targeted_as_of)&&output[1].includes(empty.data.evidence_id));
  for(const bad of ['=bad','2026-02-30T00:00:00.000000+00:00','2026-12-16T24:00:00.000000+00:00',null]){
    const broken=fixture(10);
    broken.data.targeted_as_of=broken.comparison.targeted_as_of=bad;
    await attach(broken).toggle(true);assert.ok(at('error')&&!at('export'));
  }
  for(const mutate of [r=>r.term_received_groups=0,r=>r.term_source='account',r=>delete r.term_empty_groups]){
    const wrong=structuredClone(empty);mutate(wrong.data.days[index]);
    await attach(wrong).toggle(true);
    assert.ok(at('error')&&!at('export'),String(mutate));
  }
  for(const mutate of [
    d=>d.evidence_id='d'.repeat(64),d=>d.store_id='foreign',d=>d.stage='verified',d=>d.release_id++,
    d=>d.start_date=day(8),d=>d.end_date=day(1),d=>d.targeted_as_of='2026-12-17T00:00:00Z',
    d=>d.currency='EUR',d=>d.timezone='UTC',d=>d.ad_type='SB',d=>d.group_id='99',
    d=>d.campaign_id='98',d=>d.basis='product',d=>d.days.reverse(),d=>d.days.pop(),
    d=>d.days[0].day=d.days[1].day,d=>d.days[0].linked=false,d=>d.days[0].shared='false',
    d=>d.days[0].terms.source='other',d=>d.days[0].terms.received_at='2026-12-07T10:01:00-08:00',
    d=>d.days[0].product.received_at=day(8)+'T12:01:00-07:00',d=>d.days[0].terms.rows=0,
    d=>d.days[0].terms.values.cost=0,d=>d.days[0].product.values.sales='1e23',
    d=>d.days[0].terms.values.orders=Number.MAX_SAFE_INTEGER+1,d=>d.days[0].terms.values.units=2.1,
    d=>d.days[0].difference.cost='0.000',d=>d.days.at(-1).difference.clicks=0,
    d=>d.days.at(-2).terms.rows=0,d=>d.days.at(-4).terms=d.days[0].terms,
    d=>d.days.at(-6).difference.cost='0.00',d=>d.summary.cost.different_days=0,
    d=>d.summary.orders.comparable_days++,d=>d.summary.impressions.terms++,
    d=>d.summary.cost.product='9007199254740993.000',d=>d.summary.cost.difference='0.001',
    d=>delete d.summary.clicks
  ]){
    const input=fixture(10);mutate(input.comparison);
    const result=attach(input);await result.toggle(true);
    assert.ok(at('error')&&!at('summary')&&!at('rows')&&!at('export'),String(mutate));
  }
  const zero=fixture(1);zero.comparison.summary.cost.product='0.00';
  await attach(zero).toggle(true);assert.ok(at('error'));
  const invalid=fixture(1);delete invalid.data.group_id;
  const stopped=attach(invalid);await stopped.toggle(true);assert.equal(stopped.state.calls,0);
  const retry=attach(annual,n=>{if(n===1)throw Error('private-diagnostic');return annual.comparison;});
  await retry.toggle(true);assert.ok(at('error'));assert.doesNotMatch(root.textContent,/private-diagnostic/);
  await press('retry');assert.ok(at('summary'));assert.equal(retry.state.calls,2);
  let resume;
  const late=attach(annual,()=>new Promise(done=>{resume=done;}));
  const pending=late.toggle(true);await late.toggle(false);await late.toggle(true);
  assert.equal(late.state.calls,1);
  late.state.current=false;
  const fresh=attach(fixture(1));await fresh.toggle(true);
  resume(annual.comparison);await pending;
  assert.match(text('summary'),/可比 0 \/ 1 天/);
  assert.equal(at('rows').children.length,1);
  console.log('Group comparison: binding, calendar, precision, nulls, filters, CSV, retry and stale responses passed.');
}
run().catch(error=>{console.error(error);process.exitCode=1;});
