// node tests/channel_ledger79.cjs
// No web server, account or DB. The browser receives only this file's synthetic data.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(require.resolve('playwright',{paths:[__dirname,path.dirname(process.execPath)]}));
const script = path.join(__dirname, '../static/v6/channels.js');
const names = ['SP', 'SD', 'SB', 'SBV'];
const owner = 'P000000001', child = 'B000000001', zone = 'America/Los_Angeles';
const stamp = '2026-12-15T15:59:50-08:00';
const calendar = new Intl.DateTimeFormat('sv-SE', {timeZone:zone, hourCycle:'h23',
  year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'});
const day = n => new Date(Date.parse('2026-12-15') - n*86400000).toISOString().slice(0,10);
function received(n) {
  const epoch = Date.parse(day(Math.max(0,n-1))+'T18:09:10Z');
  const wall = calendar.format(epoch).replace(' ','T');
  return wall+(wall.endsWith('11:09:10')?'-07:00':'-08:00');
}

// Test oracle in thousandths of a dollar. Round ratios once, half away from zero.
function fixed(n, places=3) {
  if(n===null)return null;
  const digits=(n<0n?-n:n).toString().padStart(places+1,'0');
  return (n<0n?'-':'')+digits.slice(0,-places)+'.'+digits.slice(-places);
}
function ratio(a,b,scale=1n) {
  if(a===null||b===null||b===0n)return null;
  const top=(a<0n?-a:a)*scale*100n,bottom=b<0n?-b:b;
  return fixed(((a<0n)!==(b<0n)?-1n:1n)*((top*2n+bottom)/(bottom*2n)),2);
}
const sum=values=>values.includes(null)?null:values.reduce((a,b)=>a+b,0n);
function check(rows,index) {
  const deltas=rows.map(r=>{
    const total=sum(names.map(k=>r[k][index]));
    return total===null||r.original[index]===null?null:r.original[index]-total;
  });
  const missing_rows=deltas.filter(v=>v===null).length;
  const different_rows=deltas.filter(v=>v!==null&&v!==0n).length;
  return {status:different_rows?'different':missing_rows?'missing':'matched',
    difference:fixed(sum(deltas)),different_rows,missing_rows};
}
function summarize(rows) {
  const channels={};
  for(const name of names){
    const cost=sum(rows.map(r=>r[name][0])),sales=sum(rows.map(r=>r[name][1]));
    channels[name]={cost:fixed(cost),sales:fixed(sales),acos:ratio(cost,sales,100n),roas:ratio(sales,cost)};
  }
  return {channels,cost:fixed(sum(rows.map(r=>r.original[0]))),sales:fixed(sum(rows.map(r=>r.original[1]))),
    cost_check:check(rows,0),sales_check:check(rows,1)};
}
function product(n) {
  // A missing SB sale is not a zero sale. Two different days have offsetting
  // cost discrepancies smaller than one cent each.
  const parts={SP:[n%2===0?1250n:0n,n%3===0?2500n:0n],SD:[n%11===0?250n:0n,n%7===0?750n:0n],
    SB:[200n,n===1?null:1000n],SBV:[100n,2000n]};
  const cost=sum(names.map(k=>parts[k][0]))+(n===4?1n:n===6?-1n:0n);
  const sales=sum(names.map(k=>parts[k][1]??1000n));
  return {...parts,original:[cost,sales]};
}
function make(groups) {
  const summary=summarize(groups.flat());
  const days=groups.map((rows,n)=>({day:day(n),received_at:received(n),
    intraday:n===0,child_count:rows.length,...summarize(rows)})).reverse();
  const pin={store_id:'GOTONOVO-US',stage:'preview',release_id:1000000079,start_date:days[0].day,end_date:day(0)};
  const expectedChildren=groups[0].length;
  const scope={parent_asin:owner,child_asin:expectedChildren===1?child:null,category:'faucet'};
  const values={spend:summary.cost,ad_sales_amount:summary.sales,ads_sp_cost:summary.channels.SP.cost,
    ads_sd_cost:summary.channels.SD.cost,shared_ads_sb_cost:summary.channels.SB.cost,
    shared_ads_sbv_cost:summary.channels.SBV.cost};
  const data={...pin,...scope,child_count:expectedChildren,source:'lingxing_product_asin',
    currency:'USD',timezone:zone,published_at:stamp,last_closed:day(1),release_kind:'focus',
    expected_days:days.length,days,summary};
  return {pin,scope,values,expectedChildren,data};
}
const annual=make(Array.from({length:365},(_,i)=>[product(i)]));
const parent=make([[product(4),product(6)]]);
const exact=make([[{SP:[9007199254740993005n,0n],SD:[1n,32n],SB:[0n,0n],SBV:[0n,0n],
  original:[9007199254740993006n,32n]}]]);
assert.equal(annual.data.start_date,'2025-12-16');
assert.equal(annual.data.summary.channels.SB.sales,null);
assert.deepEqual(annual.data.summary.cost_check,{status:'different',difference:'0.000',different_rows:2,missing_rows:0});
assert.deepEqual(parent.data.days[0].cost_check,annual.data.summary.cost_check);
assert.equal(exact.data.summary.channels.SD.acos,'3.13');
assert.equal(exact.data.summary.channels.SP.roas,'0.00');
assert.equal(exact.data.summary.channels.SP.acos,null);

// Four-layer checks use separate synthetic channel and ad snapshots.
// No extra symbols are exported by the production component for this test.
function coverageFor(fixture){
  const {source,summary,days,...pin}=fixture.data;
  return {...pin,basis:'product_sp_coverage',evidence_id:'e'.repeat(64),
    as_of:'2026-12-16T00:00:00.000123+00:00',
    days:days.map(({day,received_at,intraday,channels},i)=>{
      const n=days.length-1-i,mode=n%10;
      const product_cost=channels.SP.cost;
      const s={source:'account',status:intraday?'intraday':'ready',received_at,rows:2,children:2,
        compared:2,different:0,positive_missing:0,product_cost,comparable_cost:product_cost,
        report_cost:product_cost,difference:'0.00'};
      const t={source:'account',received_at,linked:2,with_rows:2,empty:0,no_match:0,missing:0,
        rows:7,partial:false,intraday};
      if([0,1,8].includes(mode))s.source='openapi';
      if([0,4,8].includes(mode))t.source='openapi';
      if(mode===1)Object.assign(s,{different:1,report_cost:'2.501',difference:'-0.001'});
      if(mode===2||mode===6){
        Object.assign(s,{source:'targeted',rows:1,compared:1,positive_missing:1,comparable_cost:'1.250',
          report_cost:'1.250'});
        if(mode===2){
          Object.assign(t,{source:'group',partial:true,linked:3,with_rows:1,empty:1,missing:1});
          Object.assign(s,{different:1,report_cost:'1.000',difference:'0.25'});
        }
      }
      if(mode===7)Object.assign(s,{different:2});
      if([3,4,5,8].includes(mode)){
        Object.assign(s,{status:({3:'missing',4:'no_record',5:'pending',8:'empty'})[mode],
          positive_missing:2,compared:0,comparable_cost:null,report_cost:null,difference:null,rows:mode===5?2:0});
        if(mode===3){
          Object.assign(s,{source:null,received_at:null,rows:null});
          Object.assign(t,{source:null,received_at:null,linked:0,with_rows:0,rows:null,partial:true});
        }
        if(mode===4)Object.assign(t,{with_rows:0,no_match:2,rows:0});
        if(mode===5)Object.assign(t,{source:null,received_at:null,with_rows:0,missing:2,rows:null});
        if(mode===8)Object.assign(t,{with_rows:0,empty:2,rows:0});
      }
      if(mode===9)Object.assign(t,{source:'group',partial:true,with_rows:0,empty:2,rows:0});
      return {day,received_at,intraday,promotion:s,terms:t};
    })};
}

// The #41 allocation is already the provider's share. Decimal orders,
// sub-cent differences and offsetting child amounts must survive export.
function addReports(c,fixture){
  const pin=structuredClone(c);
  const blank=(ep,status,r,cost,sales)=>({
    endpoint_id:ep,basis:ep===41?'allocation_reference':'product_ad',status,
    received_at:['missing','unverified'].includes(status)?null:r.received_at,
    intraday:!['missing','unverified'].includes(status)&&r.intraday,
    rows:['missing','unverified'].includes(status)?null:0,children:2,matched_children:0,compared:0,different:0,
    product_cost:cost,product_sales:sales,cost:null,sales:null,orders:null,cost_difference:null,sales_difference:null
  });
  pin.channel_reports={source:'lingxing-openapi',through:c.published_at,evidence_id:'a'.repeat(64),
    days:c.days.map((r,i)=>{
      const n=c.days.length-1-i,mode=n%10;
      const sd=fixture.data.days[i].channels.SD;
      const state=['matched','different','partial','missing','empty','no_match','unverified','different','matched','matched'][mode];
      const brand=blank(41,r.intraday?'intraday':state,r,'0.600','6.000');
      if(!['missing','empty','no_match','unverified'].includes(brand.status)){
        Object.assign(brand,{rows:9,matched_children:2,compared:2,cost:'0.600',sales:'6.000',orders:'1.123456'});
        if(brand.status==='partial')Object.assign(brand,{rows:1,compared:1,matched_children:1,
          cost:'0.200',sales:'1.001234',orders:'0.000001'});
        else if(!r.intraday)Object.assign(brand,{cost_difference:'0',sales_difference:'0'});
        if(mode===1)Object.assign(brand,{cost:'0.600001',sales:'5.987654',cost_difference:'-0.000001',
          sales_difference:'0.012346',different:1});
        if(mode===7)brand.different=2;
      }
      return {day:r.day,brand,sd:blank(21,['empty','missing','unverified'][n%3],r,sd.cost,sd.sales)};
    })};
  return pin;
}

async function coverageCases(page){
  const fixture=make(Array.from({length:365},()=>[product(0),product(0)]));
  const full=coverageFor(fixture);
  const at=k=>page.locator('[data-ch="'+k+'"]');
  const active=at('coverage-rows'),terms=at('coverage-filter');
  await page.setContent('<!doctype html><meta charset="utf-8"><dialog class="vp vp-drawer vp-channel" open>'+
    '<header class="vp-drawer-head">商品渠道明细</header><main class="vp-body" id="calendar"></main></dialog>');
  for(const name of ['products','channels'])await page.addStyleTag({content:fs.readFileSync(path.join(__dirname,'../static/v6/'+name+'.css'),'utf8')});
  await page.addScriptTag({content:fs.readFileSync(script,'utf8')});
  await page.evaluate(()=>{
    window.reports=window.amountReads=window.exports=0;
    const create=URL.createObjectURL.bind(URL);
    URL.createObjectURL=blob=>{window.exports++;return create(blob)};
    window.mountCoverage=(fixture,ad,kind)=>{
      const {data,...opts}=fixture;
      window.original=opts;
      const props={...opts,current:()=>true,request:async()=>{window.amountReads++;return data;},
        coverage:async()=>{
          window.reports++;
          if(kind==='late')await new Promise(resolve=>window.releaseReport=resolve);
          if(kind==='denied')throw Object.assign(Error('private diagnostic'),{name:'FocusDenied'});
          if(kind==='fail'){kind='';throw Error('private diagnostic')}
          return structuredClone(ad);
        }};
      return window.PilotChannels.mount(document.getElementById('calendar'),props);
    };
  });
  const start=async(ad=full,kind='',sample=fixture)=>{
    await page.evaluate(([f,d,m])=>window.mountCoverage(f,d,m),[sample,ad,kind]);
    await at('coverage-tab').waitFor();
  };
  const requests=()=>page.evaluate(()=>window.reports);
  const csv=async(columns=36,report=full)=>{
    const [dl]=await Promise.all([page.waitForEvent('download'),at('coverage-export').click()]);
    const chunks=[];for await(const part of await dl.createReadStream())chunks.push(part);
    const lines=Buffer.concat(chunks).toString('utf8').replace(/^\ufeff/,'').split('\r\n')
      .map(line=>line.slice(1,-1).split('","'));
    assert.equal(lines[0].length,columns);
    return lines.slice(1).map(r=>{
      assert.equal(r.length,lines[0].length);
      assert.deepEqual(r.slice(-4),[report.start_date,report.end_date,report.as_of,"'"+report.evidence_id]);
      return r;
    });
  };
  await start();
  assert.equal(await requests(),0);
  await at('channel-SP').click();await at('filter').selectOption('spend');await at('next').click();
  const channelDay=await at('rows').innerText(),pageHint=await at('counter').innerText();
  await at('coverage-tab').click();await active.waitFor();
  assert.equal(await requests(),1);
  assert.equal(await active.locator('tr').count(),31);
  const text=await active.innerText();
  assert.match(text,/盘中/);assert.match(text,/子体差额相抵/);
  assert.match(text,/仅可比小计/);assert.match(text,/−\$0\.001/);
  assert.match(text,/1 组有明细.*1 组缺回执.*1 组空回执/);
  assert.match(text,/仅已核范围/);
  const sources=[
    [0,'OpenAPI','OpenAPI'],[1,'OpenAPI','MCP 共用'],[2,'MCP 定向商品','MCP 定向组'],
    [4,'MCP 共用','OpenAPI'],[8,'OpenAPI','OpenAPI'],[9,'MCP 共用','MCP 定向组']
  ];
  for(const [i,product,terms] of sources){
    const cells=await active.locator('tr').nth(i).locator('td').allInnerTexts();
    assert.ok(cells[2].includes(product)&&cells[5].includes(terms),'wrong provider on '+day(i));
  }
  assert.equal(await active.evaluate(e=>e.closest('.ch-grid').scrollWidth<=e.closest('.ch-grid').clientWidth+1),true);
  const all=await csv();
  assert.deepEqual(all.map(v=>v[0]),full.days.map(r=>r.day).reverse());
  assert.deepEqual(all[1].slice(17,20),['2.500','2.501','-0.001']);
  assert.deepEqual(all[2].slice(17,20),['1.250','1.000','0.25']);
  assert.deepEqual(all[3].slice(17,20),['','','']);
  assert.equal(all[3][30],'');assert.equal(all[4][30],'0');assert.equal(all[5][30],'');
  assert.equal(all[8][27],'2');assert.equal(all[8][30],'0');
  assert.equal(all[9][27],'2');
  for(const [i,product,terms] of sources){
    assert.equal(all[i][9],product);assert.equal(all[i][21],terms);
  }
  assert.equal(all[3][9],'');assert.equal(all[3][21],'');
  const flags={all:()=>true,different:r=>r.promotion.different>0,subset:r=>r.promotion.compared===1,
    'positive-missing':r=>r.promotion.positive_missing>0,
    'terms-missing':r=>r.terms.missing>0,'terms-empty':r=>r.terms.empty>0,
    'terms-unmatched':r=>r.terms.no_match>0,'terms-partial':r=>r.terms.partial,
    'terms-unlinked':r=>!r.terms.linked,missing:r=>r.promotion.status==='missing',
    empty:r=>r.promotion.status==='empty',unmatched:r=>r.promotion.status==='no_record',
    pending:r=>r.promotion.status==='pending',intraday:r=>r.intraday,
    matched:r=>!r.intraday&&r.promotion.compared===2&&!r.promotion.different};
  for(const [key,match] of Object.entries(flags)){
    await terms.selectOption(key);
    const expected=full.days.filter(match).map(r=>r.day).reverse();
    const shown=await active.locator('tr>td:first-child>strong').allTextContents();
    assert.deepEqual(shown,expected.slice(0,31),key);
    if(expected.length>31){
      await at('coverage-next').click();
      assert.deepEqual(await active.locator('tr>td:first-child>strong').allTextContents(),expected.slice(31,62),key);
    }
    assert.deepEqual((await csv()).map(r=>r[0]),expected,key);
  }
  await at('coverage-different').click();await at('coverage-next').click();
  const filtered=await active.innerText();
  await at('amount-tab').click();
  assert.equal(await at('rows').innerText(),channelDay);
  assert.equal(await at('counter').innerText(),pageHint);
  assert.equal(await at('filter').inputValue(),'spend');
  assert.equal(await at('channel-SP').getAttribute('aria-pressed'),'true');
  await at('coverage-tab').click();assert.equal(await active.innerText(),filtered);
  assert.equal(await terms.inputValue(),'different');
  assert.deepEqual(await page.evaluate(()=>[window.amountReads,window.reports]),[1,1]);

  const one=make([[product(0),product(0)]]);
  const isolated=coverageFor(one);
  const delta=structuredClone(isolated);
  const difference=delta.days[0].promotion;
  Object.assign(difference,{different:1,difference:'-0.55',report_cost:'3.05',changes:[
    {child_asin:child,product_cost:'1.25',report_cost:'1.80',difference:'-0.55',
      previous:{received_at:'2026-12-15T08:05:11-08:00',cost:'1.25',clicks:1,current_clicks:2,changed_groups:1}}]});
  await start(delta,'',one);await at('coverage-tab').click();await at('changes').click();
  assert.match(await at('change-detail').innerText(),/点击 1 → 2/);
  assert.match(await at('change-detail').innerText(),/−\$0\.55/);
  await at('changes').click();assert.equal(await at('change-detail').isVisible(),false);
  for(const change of [x=>x.child_asin='B099999999',x=>x.difference='0.55',
    x=>x.previous.received_at=stamp,x=>x.previous.changed_groups=0]){
    const bad=structuredClone(delta);change(bad.days[0].promotion.changes[0]);
    await start(bad,'',one);await at('coverage-tab').click();
    await at('coverage-error').waitFor({timeout:1000});assert.equal(await at('changes').count(),0);
  }
  await start(isolated,'',one);await at('coverage-tab').click();
  await terms.selectOption('terms-empty');
  assert.ok(await at('coverage-export').isDisabled());assert.ok(await at('coverage-empty').isVisible());
  // A real account-empty receipt is neither a zero-row group nor a
  // missing group report. Preserve both proof clocks and a blank row count.
  const quiet=make([[product(3),product(3)]]),confirmed=coverageFor(quiet);
  const current=confirmed.days[0];
  Object.assign(current.promotion,{rows:0,compared:0,comparable_cost:null,report_cost:null,difference:null,
                                  account_empty:true});
  const keywordAt=day(0)+'T08:13:01-08:00',targetAt=day(0)+'T08:14:02-08:00';
  Object.assign(current.terms,{source:null,received_at:null,intraday:false,linked:0,with_rows:0,rows:null,
    account_receipt:{source:'openapi',state:'empty',intraday:true,received_at:targetAt,
      keyword_received_at:keywordAt,target_received_at:targetAt}});
  await start(confirmed,'',quiet);await at('coverage-tab').click();await active.waitFor();
  const accountCells=await active.locator('td').allInnerTexts();
  assert.match(accountCells[4],/账户空回执/);
  assert.match(accountCells[5],/账户原词空回执.*OpenAPI.*无已核关联组.*盘中/s);
  assert.doesNotMatch(accountCells[5],/0 行|组空回执|组缺回执/);
  assert.match(await active.locator('td').last().getAttribute('title'),/08:13:01.*08:14:02/s);
  for(const key of ['terms-account-empty','terms-empty','terms-unlinked','empty','intraday']){
    await terms.selectOption(key);assert.equal(await active.locator('tr').count(),1,key);
  }
  const [emptyRow]=await csv(40,confirmed);
  assert.deepEqual(emptyRow.slice(21,24),['','','']);
  assert.equal(emptyRow[25],'0');assert.equal(emptyRow[27],'0');assert.equal(emptyRow[30],'');
  assert.deepEqual(emptyRow.slice(-8,-4),['OpenAPI · 空回执','OpenAPI · 两份均空',keywordAt,targetAt]);
  await terms.selectOption('terms-missing');assert.ok(await at('coverage-export').isDisabled());
  const unknown=structuredClone(confirmed);
  delete unknown.days[0].terms.account_receipt;
  await start(unknown,'',quiet);await at('coverage-tab').click();await active.waitFor();
  assert.match(await active.innerText(),/无已核关联组.*账户原词回执待核实/s);
  await terms.selectOption('terms-account-empty');assert.equal(await active.locator('tr').count(),0);
  for(const revise of [x=>delete x.promotion.account_empty,x=>x.promotion.rows=1,x=>x.terms.partial=true,
    x=>x.terms.account_receipt.source='group',x=>x.terms.account_receipt.state='captured',
    x=>x.terms.account_receipt.intraday=false,x=>x.terms.account_receipt.received_at=keywordAt,
    x=>x.terms.account_receipt.keyword_received_at=day(0)+'T15:59:59-08:00',
    x=>delete x.terms.account_receipt.target_received_at,x=>x.terms.rows=0,
    x=>Object.assign(x.terms,{linked:1,missing:1})]){
    const bad=structuredClone(confirmed);revise(bad.days[0]);
    await start(bad,'',quiet);await page.evaluate(()=>document.querySelector('[data-ch=coverage-tab]').click());
    assert.equal(await at('coverage-error').count(),1,String(revise));
    assert.equal(await at('coverage-export').count(),0);
  }
  const rejects=[
    x=>x.store_id='private',x=>x.parent_asin='P000000002',x=>x.child_asin=child,
    x=>x.release_id++,x=>x.stage='verified',x=>x.published_at=received(0),x=>x.category='shower',
    x=>x.start_date=day(1),x=>x.expected_days++,x=>x.child_count++,x=>x.days=[],
    x=>x.as_of='2026-12-16T00:00:00Z',x=>x.as_of='2026-12-01T00:00:00.123456+00:00',
    x=>x.evidence_id='=private',x=>x.days[0].day=day(1),x=>x.days[0].intraday=false,
    x=>x.days[0].promotion.product_cost='1.00',x=>x.days[0].promotion.comparable_cost='0.50',
    x=>x.days[0].promotion.difference='0.001',x=>x.days[0].promotion.different=1,
    x=>x.days[0].promotion.positive_missing=1,x=>x.days[0].promotion.source='targeted',
    x=>x.days[0].promotion.source='OpenAPI',x=>x.days[0].promotion.source='group',
    x=>x.days[0].terms.source='other',x=>x.days[0].terms.source='targeted',
    x=>Object.assign(x.days[0].terms,{with_rows:1,missing:1}),
    x=>Object.assign(x.days[0].terms,{with_rows:1,empty:1}),
    x=>x.days[0].terms.source='group',x=>x.days[0].terms.linked++,
    x=>x.days[0].terms.rows=1,x=>x.days[0].terms.received_at='2026-12-15T19:12:12-08:00'
  ];
  for(const alter of rejects){
    const invalid=structuredClone(isolated);alter(invalid);
    await start(invalid,'',one);
    await page.evaluate(()=>document.querySelector('[data-ch=coverage-tab]').click());
    assert.equal(await at('coverage-error').count(),1,String(alter));
    assert.equal(await at('coverage-export').count(),0);
    assert.doesNotMatch(await page.locator('#calendar').innerText(),/private/);
  }
  await start(full,'fail');await at('coverage-tab').click();
  await at('coverage-error').waitFor();
  assert.equal(await at('coverage-export').count(),0);
  await at('coverage-retry').click();await active.waitFor();
  const old=await at('coverage-export').elementHandle(),before=await page.evaluate(()=>window.exports);
  await start(full,'denied');await at('coverage-tab').click();await at('coverage-error').waitFor();
  assert.equal(await at('export').count(),0);assert.equal(await at('coverage-export').count(),0);
  assert.doesNotMatch(await page.locator('#calendar').innerText(),/private diagnostic/);
  await start(full,'late');await at('coverage-tab').click();
  await old.evaluate(x=>x.click());assert.equal(await page.evaluate(()=>window.exports),before);
  await at('amount-tab').click();await page.evaluate(()=>window.releaseReport());
  await at('coverage-tab').click();await active.waitFor();
  assert.equal(await active.locator('tr').count(),31);
  await start(full,'late');await at('coverage-tab').click();
  await start(isolated,'',one);
  await page.evaluate(()=>window.releaseReport());await at('coverage-tab').click();
  assert.equal(await active.locator('tr').count(),1,'stale report replaced a different mount');
  const live=await at('coverage-export').elementHandle();
  await page.evaluate(()=>window.original.pin.release_id++);
  await live.evaluate(x=>x.click());assert.equal(await page.evaluate(()=>window.exports),before);
  assert.equal(await at('reports-tab').count(),0,'the legacy SP payload must retain its existing UI');
  const both=addReports(full,fixture);
  const reports=at('reports-rows'),provider=at('reports-source'),flagsNew=at('reports-filter');
  const beforeReads=await requests();
  await start(both);await at('coverage-tab').click();await at('sp-tab').waitFor();
  assert.equal(await at('sp-tab').getAttribute('aria-pressed'),'true');
  await terms.selectOption('different');await at('coverage-next').click();
  const spBefore=await active.innerText();
  await at('reports-tab').click();
  assert.equal(await active.isVisible(),false);
  assert.equal(await at('sp-tab').getAttribute('aria-pressed'),'false');
  assert.equal(await at('reports-tab').getAttribute('aria-pressed'),'true');
  assert.match(await at('reports-basis').innerText(),/品牌分摊参考 · SB \+ SBV.*商品分摊依赖领星费用设置。广告模块分摊只作对照，不计为商品数据错误，也不替换商品表现。/s);
  assert.equal(await reports.locator('tr').count(),30);
  assert.equal(await reports.evaluate(e=>e.closest('.ch-grid').scrollWidth<=e.closest('.ch-grid').clientWidth+1),true);
  const dataText=await reports.innerText();
  assert.match(dataText,/子体差额相抵/);assert.match(dataText,/部分可比/);assert.match(dataText,/1\/2 款可比/);
  assert.match(dataText,/0\.000001/);assert.match(dataText,/−\$0\.000001/);
  assert.doesNotMatch(dataText,/核对失败|已核 SB[V ]|SBV 已核|错账|数据错误/);
  const checkRow=async(i,source,status)=>{
    const tr=reports.locator('tr').nth(i),cells=await tr.locator('td').allInnerTexts();
    assert.equal(await tr.getAttribute('data-source'),source);
    assert.equal(await tr.getAttribute('data-status'),status);
    assert.ok(cells[1].includes(source==='brand'?'OpenAPI #41':'OpenAPI #21'));
    return cells;
  };
  assert.match((await checkRow(0,'brand','intraday'))[6],/盘中/);
  assert.match((await checkRow(1,'sd','empty'))[6],/原件为空.*盘中/s);
  assert.match((await checkRow(2,'brand','different'))[6],/金额不同/);
  assert.match((await checkRow(3,'sd','missing'))[6],/未采集/);
  assert.match((await checkRow(5,'sd','unverified'))[6],/原件待核/);
  assert.match((await checkRow(10,'brand','no_match'))[6],/无匹配/);
  const downloaded=async(snapshot=both)=>{
    const [file]=await Promise.all([page.waitForEvent('download'),at('reports-export').click()]);
    const chunks=[];for await(const block of await file.createReadStream())chunks.push(block);
    const [header,...records]=Buffer.concat(chunks).toString('utf8').replace(/^\ufeff/,'').split('\r\n')
      .map(line=>line.slice(1,-1).split('","'));
    assert.match(header[11],/账面差额/);
    for(const row of records){
      assert.equal(row.length,header.length);
      assert.deepEqual(row.slice(-6),[full.start_date,full.end_date,String(full.release_id),full.published_at,
        "'"+snapshot.channel_reports.evidence_id,"'"+snapshot.evidence_id]);
      assert.equal(row[2],'lingxing-openapi');
      if(row[3]==='41'){assert.equal(row[1],'品牌分摊参考 · SB + SBV');assert.match(row[20],/只作对照/);}
      else {assert.equal(row[3],'21');assert.equal(row[1],'SD 展示广告');assert.doesNotMatch(row[20],/SB/);}
    }
    return records;
  };
  const allRows=await downloaded();
  assert.equal(allRows.length,730);
  assert.equal(allRows[0][21],'盘中');assert.equal(allRows[2][21],'已结束');
  assert.deepEqual(allRows[0].slice(6,13),['0.600','6.000','0.600','6.000','1.123456','','']);
  assert.deepEqual(allRows[2].slice(6,13),['0.600','6.000','0.600001','5.987654','1.123456','-0.000001','0.012346']);
  assert.deepEqual(allRows[4].slice(6,13),['0.600','6.000','0.200','1.001234','0.000001','','']);
  assert.equal(allRows[3][17],'');assert.equal(allRows[1][17],'0');
  assert.deepEqual(allRows[1].slice(8,13),['','','','','']);
  await provider.selectOption('brand');await at('reports-different').click();await at('reports-next').click();
  assert.equal(await flagsNew.inputValue(),'different');
  const brandView=await reports.innerText(),counter=await at('reports-counter').innerText();
  const matches=both.channel_reports.days.slice().reverse().filter(r=>r.brand.status==='different').map(r=>r.day);
  assert.deepEqual((await downloaded()).map(r=>r[0]),matches);
  assert.deepEqual(await reports.locator('td:first-child strong').allTextContents(),matches.slice(30,60));
  const hiddenDownload=await at('reports-export').elementHandle(),previous=await page.evaluate(()=>window.exports);
  await at('sp-tab').click();
  assert.equal(await active.innerText(),spBefore);
  await hiddenDownload.evaluate(node=>node.click());
  assert.equal(await page.evaluate(()=>window.exports),previous);
  await at('amount-tab').click();assert.ok(!await at('reports-tab').isVisible());
  await at('coverage-tab').click();await at('reports-tab').click();
  assert.equal(await reports.innerText(),brandView);
  assert.equal(await at('reports-counter').innerText(),counter);
  await provider.selectOption('sd');
  assert.equal(await flagsNew.inputValue(),'different');
  assert.ok(await at('reports-export').isDisabled());assert.ok(await at('reports-empty').isVisible());
  await flagsNew.selectOption('empty');
  assert.doesNotMatch(await at('reports-basis').innerText(),/SB/);
  const emptyRows=await downloaded();
  assert.equal(emptyRows.length,122);
  assert.ok(emptyRows.every(r=>r[3]==='21'&&r[4]==='原件为空'&&r[17]==='0'));
  await at('reports-intraday').click();
  assert.equal(await reports.locator('tr').count(),1);
  assert.equal(await requests(),beforeReads+1,'switching and exporting must reuse the single bound receipt');
  // A populated SD report has its own product-ad identity and integer
  // orders. Its values never reallocate the independent #41 amount.
  const withSD=structuredClone(both);
  withSD.channel_reports.evidence_id='b'.repeat(64);withSD.evidence_id='c'.repeat(64);
  const sdReport=(n,changes)=>Object.assign(withSD.channel_reports.days.at(-1-n).sd,{
    status:'matched',received_at:received(n),intraday:n===0,rows:3,matched_children:2,compared:2,
    cost:'0.50',sales:'1.50',orders:'2.000000',cost_difference:'0',sales_difference:'0'
  },changes);
  sdReport(0,{status:'intraday',cost:'0.00',sales:'0',orders:'0.00',different:2,cost_difference:null,sales_difference:null});
  sdReport(1,{});
  sdReport(2,{status:'different',cost:'0.49',sales:'1.58',different:1,cost_difference:'0.01',sales_difference:'-0.08'});
  sdReport(3,{status:'partial',rows:1,matched_children:1,compared:1,
    cost:'0.25',sales:'0.75',orders:'1',cost_difference:null,sales_difference:null});
  Object.assign(withSD.channel_reports.days.at(-5).sd,{status:'no_match',received_at:received(4),rows:0});
  sdReport(5,{status:'different',different:2});
  await start(withSD);await at('coverage-tab').click();await at('reports-tab').click();
  await provider.selectOption('sd');assert.match(await at('reports-basis').innerText(),/SD 推广商品日报/);
  assert.doesNotMatch(await at('reports-basis').innerText(),/分摊|SB/);
  const liveSD=await checkRow(0,'sd','intraday');
  assert.match(liveSD[3],/\$0\.00/);assert.equal(liveSD[5],'0');assert.doesNotMatch(liveSD[4],/\$/);
  assert.equal((await checkRow(1,'sd','matched'))[5],'2');
  assert.match((await checkRow(2,'sd','different'))[4],/\$0\.01.*−\$0\.08/s);
  assert.match((await checkRow(3,'sd','partial'))[6],/1\/2 款可比/);
  assert.match((await checkRow(4,'sd','no_match'))[6],/无匹配/);
  assert.match((await checkRow(5,'sd','different'))[6],/子体差额相抵/);
  const sdRows=await downloaded(withSD);
  assert.equal(sdRows.length,365);assert.ok(sdRows.every(r=>r[3]==='21'));
  assert.deepEqual(sdRows[0].slice(8,13),['0.00','0','0.00','','']);
  assert.deepEqual(sdRows[1].slice(8,13),['0.50','1.50','2.000000','0','0']);
  assert.deepEqual(sdRows[2].slice(8,13),['0.49','1.58','2.000000','0.01','-0.08']);
  assert.deepEqual(sdRows[3].slice(8,13),['0.25','0.75','1','','']);
  assert.deepEqual(sdRows[4].slice(8,13),['','','','','']);
  for(const [status,indices] of [['different',[2,5]],['partial',[3]],['matched',[1]],['no_match',[4]],['intraday',[0]]]){
    await flagsNew.selectOption(status);
    assert.deepEqual((await downloaded(withSD)).map(r=>r[0]),indices.map(day));
  }
  await provider.selectOption('brand');
  assert.deepEqual((await downloaded(withSD))[0].slice(6,13),allRows[0].slice(6,13));
  assert.equal(await requests(),beforeReads+2);
  const oneWithSource=addReports(delta,one);
  await start(oneWithSource,'',one);await at('coverage-tab').click();await at('changes').click();
  await at('reports-tab').click();await at('sp-tab').click();
  assert.ok(await at('change-detail').isVisible());
  assert.match(await at('change-detail').innerText(),/点击 1 → 2/);
  await at('reports-tab').click();
  const oldExport=await at('reports-export').elementHandle();
  await page.evaluate(()=>window.original.pin.end_date='2025-01-01');
  const noMore=await page.evaluate(()=>window.exports);
  await oldExport.evaluate(node=>node.click());
  for(const alter of [
    n=>n.source='unknown',n=>n.evidence_id='=private',n=>n.through=received(0),n=>n.days.pop(),
    n=>n.days[0].day=day(1),n=>n.days[0].brand.endpoint_id=21,n=>n.days[0].brand.basis='product_ad',
    n=>n.days[0].brand.orders=1,n=>n.days[0].brand.cost='-0.001',n=>n.days[0].brand.cost_difference='0',
    n=>n.days[0].brand.status='matched',n=>n.days[0].brand.product_cost='0.300',
    n=>n.days[0].brand.product_sales=null,n=>n.days[0].brand.compared=3,n=>n.days[0].brand.different=3,
    n=>Object.assign(n.days[0].brand,{compared:1,status:'partial'}),
    n=>n.days[0].brand.received_at='2026-12-15T16:00:00-08:00',
    n=>n.days[0].sd.basis='allocation_reference',n=>n.days[0].sd.cost='0',n=>n.days[0].sd.rows=null,
    n=>n.days[0].sd.intraday=false,n=>n.days[0].sd.endpoint_id=41
  ]){
    const invalid=structuredClone(oneWithSource);alter(invalid.channel_reports);
    await start(invalid,'',one);
    await page.evaluate(()=>document.querySelector('[data-ch=coverage-tab]').click());
    assert.equal(await at('reports-error').count(),1,String(alter));
    assert.equal(await at('reports-export').count(),0);
    assert.ok(await active.isVisible());
    assert.doesNotMatch(await page.locator('#calendar').innerText(),/private/);
  }
  for(const patch of [{orders:'0.250000'},{orders:null},{orders:1},{orders:'-1'},{cost:null},{sales:'nan'},
      {cost_difference:'0'},{children:1},{product_cost:'0.600'},{basis:'allocation_reference'},{status:'empty'}]){
    const invalid=structuredClone(oneWithSource);
    invalid.channel_reports.days[0].sd={...withSD.channel_reports.days.at(-1).sd,...patch};
    await start(invalid,'',one);
    await page.evaluate(()=>document.querySelector('[data-ch=coverage-tab]').click());
    assert.equal(await at('reports-error').count(),1,JSON.stringify(patch));
    assert.equal(await at('reports-export').count(),0);assert.ok(await active.isVisible());
  }
  await oldExport.evaluate(node=>node.click());
  assert.equal(await page.evaluate(()=>window.exports),noMore);

}

async function run() {
  const launch=executablePath=>chromium.launch({headless:true,executablePath,
    args:['--disable-background-networking','--disable-component-update','--no-first-run']});
  let browser;
  try{browser=await launch(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined);}
  catch(error){
    // Some offline Windows runtimes ship the headless shell in a preceding
    // Playwright build. Use only an already installed, isolated test runtime.
    if(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||process.platform!=='win32'||
        !error.message.includes("Executable doesn't exist"))throw error;
    const dir=path.resolve(chromium.executablePath(),'../../..');
    const shell=fs.readdirSync(dir).filter(name=>/^chromium_headless_shell-\d+$/.test(name))
      .sort((a,b)=>b.localeCompare(a,'en',{numeric:true}))
      .map(name=>path.join(dir,name,'chrome-headless-shell-win64','chrome-headless-shell.exe'))
      .find(file=>fs.existsSync(file));
    if(!shell)throw error;
    browser=await launch(shell);
  }
  try{
    const context=await browser.newContext({offline:true,serviceWorkers:'block',acceptDownloads:true,
      locale:'zh-CN',timezoneId:'Asia/Shanghai',viewport:{width:1440,height:900}});
    const blocked=[],errors=[];
    await context.route('**/*',route=>{blocked.push(route.request().url());return route.abort();});
    const page=await context.newPage();
    page.setDefaultTimeout(3000);
    page.on('pageerror',err=>errors.push(err.message));
    await page.setContent('<!doctype html><meta charset="utf-8"><main id="ledger"></main>');
    await page.evaluate(({owner,child})=>{
      window.RuiyiFocus={enabled:true,release_kind:'focus',parents:[owner],children:[child,'B000000002']};
      window.reads=0;
      window.openLedger=(fixture,mode)=>{
        const {data,...options}=fixture,root=document.getElementById('ledger');
        const ticket=window.ticket=(window.ticket||0)+1;
        return window.PilotChannels.mount(root,{...options,current:()=>ticket===window.ticket,
          request:async()=>{
            window.reads++;
            if(mode==='fail-once'){
              mode='ok';
              throw Error('private-test-message');
            }
            if(mode==='late')await new Promise(resolve=>{window.resume=resolve;});
            return structuredClone(data);
          }});
      };
    },{owner,child});
    await page.addScriptTag({content:fs.readFileSync(script,'utf8')});
    const at=key=>page.locator('[data-ch="'+key+'"]');
    const rows=at('rows').locator('tr');
    const mount=(fixture,mode='ok')=>page.evaluate(([fixture,mode])=>window.openLedger(fixture,mode),[fixture,mode]);
    const reads=()=>page.evaluate(()=>window.reads);
    const view=async()=>page.locator('#ledger').innerText();
    const dates=async()=>Array.from(await rows.allTextContents(),x=>x.match(/\d{4}-\d{2}-\d{2}/)?.[0]);
    const hasRows=async values=>{
      assert.equal(await rows.count(),values.length,(await view()).slice(0,250));
      assert.deepEqual(await dates(),values);
    };
    const download=async()=>{
      const [file]=await Promise.all([page.waitForEvent('download'),at('export').click()]);
      const chunks=[];for await(const chunk of await file.createReadStream())chunks.push(chunk);
      return Buffer.concat(chunks).toString('utf8');
    };
    await mount(annual);await at('summary').waitFor();
    const original=await reads();
    assert.equal(original,1);
    await at('all').click();
    const days=annual.data.days.slice().reverse();
    await hasRows(days.slice(0,31).map(r=>r.day));
    assert.ok(await at('prev').isDisabled());
    for(let i=31;i<days.length;i+=31){
      await at('next').click();await hasRows(days.slice(i,i+31).map(r=>r.day));
    }
    assert.ok(await at('next').isDisabled());
    await at('prev').click();await hasRows(days.slice(310,341).map(r=>r.day));
    await at('all').click();
    assert.match(await view(),/盘中/);
    for(const channel of names)await at('channel-'+channel).click();
    await at('channel-SP').click();
    const selected=kind=>days.filter(r=>{
      const s=r.channels.SP;
      return kind==='spend'?+s.cost>0:kind==='sales'?+s.sales>0:kind==='no-sales'?+s.cost>0&&+s.sales===0:
        r.sales_check.status!=='matched'||r.cost_check.status!=='matched';
    }).map(r=>r.day);
    for(const kind of ['spend','sales','check','no-sales']){
      await at('filter').selectOption(kind);
      const expected=selected(kind);
      await hasRows(expected.slice(0,31));
      if(expected.length>31){
        await at('next').click();
        await hasRows(expected.slice(31,62));await at('prev').click();
      }
    }
    const out=await download(),noSales=selected('no-sales');
    assert.ok(noSales.length>31);
    const headings=out.split(/\r?\n/)[0];
    assert.match(headings,/SP 花费.*SP 广告销售额.*SP ACOS.*SP ROAS/);
    assert.doesNotMatch(headings,/SB 分摊|SBV 分摊|SD 花费/);
    const exported=out.split(/\r?\n/).map(line=>line.match(/\d{4}-\d\d-\d\d/)?.[0]).filter(Boolean);
    assert.deepEqual(exported,noSales);
    await at('channel-SB').click();await at('filter').selectOption('all');
    assert.match((await rows.nth(1).innerText()),/—|未返回/);
    const brandCsv=await download();
    const missing=brandCsv.split(/\r?\n/).find(line=>line.includes(day(1)));
    assert.match(brandCsv.split(/\r?\n/)[0],/SB 分摊/);
    assert.match(missing,/"0\.200","","",""/,'unknown sale and rates must be empty in the CSV');
    await at('filter').selectOption('no-sales');
    assert.ok(!(await dates()).includes(day(1)),'missing sales cannot qualify as zero');
    assert.ok(await at('export').isDisabled());
    assert.equal(await reads(),original,'filters and exports reuse the verified payload');

    await mount(parent);await at('summary').waitFor();
    await at('filter').selectOption('check');
    await hasRows([day(0)]);
    assert.match(await view(),/差异|不一致|相抵/);
    await mount(exact);await at('channel-SD').click();
    assert.match(await view(),/3\.13%/);
    await at('channel-SP').click();
    assert.match(await view(),/9,?007,?199,?254,?740,?993\.01/);

    async function rejects(fixture,reason) {
      await mount(fixture);
      assert.equal(await at('error').count(),1,reason+' '+(await view()).slice(0,160));
      assert.equal(await at('summary').count(),0,reason);
      assert.equal(await rows.count(),0,reason);
      assert.ok(!await at('export').isVisible()||await at('export').isDisabled(),reason);
      assert.doesNotMatch(await view(),/private-test-message|other-tenant/);
    }
    const sample=make([[product(0)],[product(1)],[product(2)]]);
    const childOnly=structuredClone(sample);
    delete childOnly.scope.parent_asin;childOnly.data.parent_asin=null;
    await mount(childOnly);await hasRows([day(0),day(1),day(2)]);
    const closed=make([[product(2)],[product(3)]]);
    closed.data.days.forEach((r,i)=>{
      const offset=10-i;
      Object.assign(r,{day:day(offset),received_at:received(offset),intraday:false});
    });
    // last_closed is the day before the F release, even when the selected
    // historical period ends well before publication.
    for(const key of [closed.pin,closed.data]){key.start_date=day(10);key.end_date=day(9);}
    Object.assign(closed.pin,{published_at:stamp,last_closed:day(1)});
    assert.equal(closed.data.last_closed,day(1));
    await mount(closed);await hasRows([day(9),day(10)]);
    assert.doesNotMatch((await rows.allTextContents()).join(''),/盘中/);
    for(const mutate of [s=>s.data.last_closed=day(9),s=>s.pin.last_closed=day(9),
      s=>s.pin.published_at=stamp.replace('15:59','15:58'),s=>s.data.published_at=stamp.replace('15:59','15:58')]){
      const changed=structuredClone(closed);mutate(changed);await rejects(changed,String(mutate));
    }
    const transition=(date,observed)=>{
      const fixture=make([[product(0)]]);
      for(const part of [fixture.pin,fixture.data]){part.start_date=date;part.end_date=date;}
      Object.assign(fixture.data.days[0],{day:date,received_at:observed,intraday:false});
      return fixture;
    };
    for(const offset of ['-07:00','-08:00']){
      await mount(transition('2026-10-31','2026-11-01T01:30:00'+offset));
      await hasRows(['2026-10-31']);
      await rejects(transition('2026-03-07','2026-03-08T02:30:00'+offset),'spring gap');
    }
    await rejects(transition('2026-02-28','2026-02-30T12:55:00-08:00'),'invalid calendar day');
    for(const mutate of [
      d=>d.store_id='other-tenant',d=>d.stage='verified',d=>d.release_id++,d=>d.release_kind='legacy',
      d=>d.source='campaign',d=>d.timezone='UTC',d=>d.currency='EUR',d=>d.category='shower',
      d=>d.child_asin='B000000002',d=>d.parent_asin='P000000002',d=>d.child_count=2,
      d=>d.expected_days++,d=>d.days.pop(),d=>d.days[1].day=d.days[0].day,
      d=>d.days[0].intraday=true,d=>d.days[2].intraday=false,d=>d.days[0].child_count=2,
      d=>d.days[0].received_at=d.days[0].received_at.slice(0,19),
      d=>d.days[0].received_at=d.days[0].received_at.replace('-08:00','-07:00'),
      d=>d.days[2].received_at=d.days[2].received_at.slice(0,19)+'Z',
      d=>d.published_at=d.published_at.slice(0,19),d=>d.published_at=d.published_at.replace('-08:00','-07:00'),
      d=>d.last_closed=day(2),
      d=>d.days[0].received_at=day(3)+'T08:00:00-08:00',d=>d.published_at=day(1)+'T00:00:00-08:00',
      d=>d.days[0].channels.SP.cost=0,d=>d.days[0].channels.SB.sales='NaN',
      d=>delete d.days[0].channels.SBV,d=>d.days[2].channels.SP.acos='0.00',
      d=>d.days[2].channels.SBV.roas='99.00',d=>d.days[1].channels.SB.sales='0.00',
      d=>d.summary.channels.SP.cost='12345',d=>d.summary.channels.SB.sales='0',
      d=>d.summary.cost='7.021',d=>d.summary.sales='18.00',
      d=>d.summary.cost_check.different_rows=99,d=>d.days[1].sales_check.missing_rows=0,
      d=>d.days[1].sales_check.difference='0.00',d=>d.days[2].cost_check.status='different'
    ]){
      const changed=structuredClone(sample);
      mutate(changed.data);
      await rejects(changed,String(mutate));
    }
    for(const k of Object.keys(exact.values)){
      const changed=structuredClone(exact);
      changed.values[k]=k==='ads_sp_cost'?'9007199254740993.004':'914.50';
      await rejects(changed,'bad external amount '+k);
    }
    const offset=structuredClone(parent);
    offset.data.summary.cost_check={status:'matched',different_rows:0,missing_rows:0,difference:'0.00'};
    await rejects(offset,'opposite child differences cannot be netted');

    const before=await reads();
    await mount(sample,'fail-once');await at('error').waitFor();
    assert.doesNotMatch(await view(),/private-test-message/);
    await at('retry').click();await at('summary').waitFor();assert.equal(await reads(),before+2);
    await page.evaluate(fixture=>{window.pending=window.openLedger(fixture,'late');},annual);
    await mount(parent);
    await page.evaluate(async()=>{window.resume();await window.pending;});
    await hasRows([day(0)]);
    await coverageCases(page);
    assert.deepEqual(blocked,[]);assert.deepEqual(errors,[]);
    console.log('Channel ledger and daily coverage passed for 365 days including SP, brand allocations, SD, exports, scope and stale results.');
  }finally{await browser.close();}
}

run().catch(error=>{console.error(error);process.exitCode=1;});
