// node tests/group_attribution94.cjs — isolated Chromium, synthetic input only.
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(require.resolve('playwright',{paths:[__dirname,path.dirname(process.execPath)]}));
const day=n=>new Date(Date.parse('2026-12-15')-86400000*n).toISOString().slice(0,10);
const pin={store_id:'fixture',stage:'preview',release_id:1000000094,campaign_id:'9812781882777777777',
  group_id:'1211667289999999999',ad_type:'SP',start_date:day(32),end_date:day(0),currency:'USD',
  timezone:'America/Los_Angeles',evidence_id:'c'.repeat(64),targeted_as_of:'2026-12-17T01:00:00.000000+00:00'};
const names=['impressions','clicks','cost','orders','units','sales'];
const money=k=>k==='cost'||k==='sales';
const raw=(k,v)=>money(k)?BigInt(v.replace('.','')):BigInt(v);
function wire(k,n){
  if(!money(k))return Number(n);
  const v=String(n<0n?-n:n).padStart(4,'0');
  return (n<0n?'-':'')+v.slice(0,-3)+'.'+v.slice(-3);
}
function fixture(){
  const days=[],split={};
  const blank=status=>({status,source:null,rows:null,received_at:null,values:null});
  for(let i=32;i>=0;i--){
    const row={day:day(i),linked:i!==7,shared:i===0,difference:{}};
    const attr={...pin,basis:'whole_group',day:row.day,shared:row.shared};
    for(const name of ['product','terms']){
      const p=name==='product';
      const side={source:p?'account':'group',status:'ready',rows:p?3:9,
        received_at:day(i-1)+(p?'T09:12:34-08:00':'T11:34:56.012340-08:00')};
      const sales=i===0?(p?'9007199254740993.005':'9007199254740993.004'):i===1?'0.000':'1.000';
      const orders=i===1?0:2;
      const values={impressions:103,clicks:9,cost:'4.560',orders,units:2,sales};
      row[name]={...side,values};
      if(i===2&&p||i===10&&!p)values.sales=null;
      if(i===3&&!p||i===11&&p)values.orders=null;
      if(i===4&&!p)Object.assign(row[name],{status:'intraday',received_at:day(i)+'T11:34:56-08:00'});
      if(i===5&&!p)row[name]=blank('missing');
      if(i===6&&p)Object.assign(row[name],{status:'no_record',rows:0,values:null});
      if(i===7)row[name]=blank('unlinked');
      const missing=i===8&&p||i===9;
      attr[name]=missing?{...side,status:'missing',direct_sales:null,indirect_sales:null,
        direct_orders:null,indirect_orders:null}:{...side,direct_sales:i===0&&p?'9007199254740993':sales,
        indirect_sales:i===0&&p?'0.005':'0',direct_orders:orders&& !p?1:0,indirect_orders:p?orders:orders&&1};
    }
    split[row.day]=attr;
    days.push(row);
  }
  const summary={};
  for(const k of names){
    let product=0n,terms=0n,n=0,diff=0;
    for(const r of days){
      r.difference[k]=null;
      if(![r.product,r.terms].every(s=>s.status==='ready'&&s.values[k]!==null))continue;
      const a=raw(k,r.product.values[k]),b=raw(k,r.terms.values[k]);
      r.difference[k]=wire(k,a-b);n++;diff+=Number(a!==b);product+=a;terms+=b;
    }
    summary[k]={comparable_days:n,different_days:diff,product:wire(k,product),terms:wire(k,terms),
      difference:wire(k,product-terms)};
  }
  const data={...pin,expected_days:days.length,days:days.map(r=>({day:r.day,product_matched:r.linked,
    status:r.terms.status,rows:r.terms.rows,received_at:r.terms.received_at}))};
  return {data,comparison:{...pin,basis:'whole_group',days,summary},split};
}
async function run(){
  const launch=executablePath=>chromium.launch({executablePath,headless:true,
    args:['--disable-background-networking','--disable-component-update','--no-first-run']});
  let browser;
  try{browser=await launch(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined);}
  catch(e){
    if(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||process.platform!=='win32'||
        !e.message.includes("Executable doesn't exist"))throw e;
    const dir=path.resolve(chromium.executablePath(),'../../..');
    const shell=fs.readdirSync(dir).filter(n=>/^chromium_headless_shell-\d+$/.test(n))
      .map(n=>path.join(dir,n,'chrome-headless-shell-win64','chrome-headless-shell.exe')).find(f=>fs.existsSync(f));
    if(!shell)throw e;
    browser=await launch(shell);
  }
  try{
    const ctx=await browser.newContext({offline:true,serviceWorkers:'block',acceptDownloads:true,
      timezoneId:'Asia/Shanghai',locale:'zh-CN',viewport:{width:1320,height:880}});
    const blocked=[],errors=[];
    await ctx.route('**/*',route=>{blocked.push(route.request().url());return route.abort();});
    const page=await ctx.newPage();
    page.setDefaultTimeout(3000);
    page.on('pageerror',err=>errors.push(err.message));
    const source=f=>fs.readFileSync(path.join(__dirname,'../static/v6',f),'utf8');
    await page.setContent('<!doctype html><meta charset="utf-8"><main class="vp"><article class="trp"></article></main>');
    for(const sheet of ['term-report.css','group-compare.css'])await page.addStyleTag({content:source(sheet)});
    await page.addScriptTag({content:source('group-compare.js')});
    const input=fixture();
    await page.evaluate(sample=>{
      window.fresh=(enabled=true)=>{
        const {data,comparison,split}=structuredClone(sample);
        window.scope=data;window.latest=true;window.split=split;
        window.queued=[];window.mode='ok';window.reads=0;window.calls=[];
        const panel=window.PilotGroupCompare.create({data,current:()=>window.latest,
          request:async()=>{window.reads++;return comparison;},
          attribution:enabled?async day=>{
            window.calls.push(day);
            const value=structuredClone(split[day]);
            if(window.mode==='fail')throw Error('private-diagnostic');
            if(window.mode==='wait')await new Promise(resolve=>window.queued.push(resolve));
            return value;
          }:undefined});
        document.querySelector('.trp').replaceChildren(panel);
      };
    },input);
    const at=k=>page.locator('[data-cmp="'+k+'"]');
    const entry=i=>page.locator('[data-cmp=attribution][data-day="'+day(i)+'"]');
    const parts=at('attribution-detail'),csv=at('attribution-export');
    const line=k=>parts.locator('[data-field="'+k+'"] td').allTextContents();
    const mount=async enabled=>{
      await page.evaluate(flag=>window.fresh(flag),enabled);
      assert.equal(await page.evaluate(()=>window.reads),0);
      await at('open').click();await at('rows').waitFor();
      assert.deepEqual(await page.evaluate(()=>window.calls),[]);
    };
    const download=async btn=>{
      const [file]=await Promise.all([page.waitForEvent('download'),btn.click()]);
      const chunks=[];for await(const chunk of await file.createReadStream())chunks.push(chunk);
      return [file.suggestedFilename(),Buffer.concat(chunks).toString('utf8').replace(/^\ufeff/,'').split('\r\n')];
    };
    await mount(false);assert.equal(await at('attribution').count(),0);
    assert.equal(await at('metric').inputValue(),'cost');
    assert.equal(await at('diff-cost').count(),0);
    await at('diff-sales').click();
    assert.equal(await at('filter').inputValue(),'different');
    assert.equal(await at('metric').inputValue(),'sales');
    assert.match(await at('rows').innerText(),/\$0\.001/);
    const [name,mismatch]=await download(at('diff-export'));
    assert.ok(name.includes('区间全部差异'));
    assert.ok(name.includes(pin.evidence_id.slice(0,12)));
    assert.ok(mismatch.slice(1).every(line=>line.includes(pin.targeted_as_of)&&line.includes(pin.evidence_id)));
    assert.ok(mismatch.some(s=>s.includes('"广告销售额"')&&s.includes('"0.001"')));
    assert.ok(!mismatch.some(s=>s.includes('"花费"')));
    assert.equal(await page.evaluate(()=>window.reads),1);
    await at('diff-sales').click();assert.equal(await at('filter').inputValue(),'all');
    await mount(true);
    assert.equal(await parts.count(),0);
    for(let i=0;i<=30;i++)assert.equal(await entry(i).count(),[2,3,4,5,6,7,10,11].includes(i)?0:1,day(i));
    await entry(0).click();await csv.waitFor();
    assert.equal(await entry(0).getAttribute('aria-expanded'),'true');
    assert.match(await parts.innerText(),/共享组/);
    assert.deepEqual(await line('direct_sales'),['$9,007,199,254,740,993.00','$9,007,199,254,740,993.004','−$0.004']);
    assert.deepEqual(await line('indirect_sales'),['$0.005','$0.00','$0.005']);
    assert.deepEqual(await line('direct_orders'),['0','1','−1']);
    assert.deepEqual(await line('indirect_orders'),['2','1','1']);
    const [file,lines]=await download(csv);
    assert.ok(file.endsWith(day(0)+'.csv'));
    assert.equal(lines.length,5);
    assert.ok(lines.slice(1).every(s=>s.includes(pin.targeted_as_of)&&s.includes(pin.evidence_id)&&
      s.includes(pin.start_date)&&s.includes(pin.end_date)));
    assert.ok(lines.slice(1).every(s=>s.startsWith('"'+day(0)+'"')&&s.includes(pin.group_id)&&s.includes(pin.campaign_id)));
    assert.match(lines[1],/直接销售额.*"9007199254740993","9007199254740993.004","-0.004"/);
    assert.ok(lines[1].includes(input.split[day(0)].terms.received_at));
    const [,all]=await download(at('export'));assert.equal(all.length,34);
    assert.ok(all[1].includes('花费')&&!all[1].includes('直接销售额'));
    await entry(0).click();assert.equal(await parts.count(),0);
    assert.equal(await entry(0).getAttribute('aria-expanded'),'false');
    await entry(1).click();assert.deepEqual(await line('direct_sales'),['$0.00','$0.00','$0.00']);
    await entry(8).click();assert.equal(await parts.count(),1);
    assert.deepEqual(await line('direct_sales'),['—','$1.00','—']);
    assert.match(await parts.innerText(),/未返回拆分/);
    const [,partial]=await download(csv);
    assert.match(partial[1],/"直接销售额","USD","","1\.000","","未返回拆分"/);
    await entry(9).click();assert.deepEqual(await line('direct_orders'),['—','—','—']);
    assert.doesNotMatch(await parts.innerText(),/\$0|undefined|null/);
    assert.deepEqual(await page.evaluate(()=>window.calls),[0,1,8,9].map(day));
    await at('next').click();assert.equal(await parts.count(),0);
    await entry(32).click();await csv.waitFor();
    await at('prev').click();assert.equal(await parts.count(),0);
    await page.evaluate(()=>window.mode='fail');
    await entry(0).click();await at('attribution-error').waitFor();
    assert.doesNotMatch(await parts.innerText(),/private-diagnostic/);
    await page.evaluate(()=>window.mode='ok');
    await at('attribution-retry').click();await csv.waitFor();
    await entry(0).click();
    // Do not display numbers or enable a download after a contradictory reply.
    for(const mutate of [
      x=>x.evidence_id='1'.repeat(64),x=>x.release_id++,x=>x.stage='verified',x=>x.store_id='other',
      x=>x.targeted_as_of='2026-12-17T02:00:00.000000+00:00',x=>x.start_date=day(1),x=>x.end_date=day(2),
      x=>x.basis='one_child',x=>x.campaign_id='1',x=>x.group_id='2',x=>x.ad_type='SB',
      x=>x.currency='EUR',x=>x.timezone='UTC',x=>x.shared=false,x=>x.day=day(1),
      x=>x.product.source='group',x=>x.terms.rows++,x=>x.product.received_at=x.terms.received_at,
      x=>x.terms.status='missing',x=>delete x.product.direct_orders,x=>x.product.direct_sales='9e5',
      x=>x.terms.direct_sales=0,x=>x.terms.direct_orders='1',x=>x.product.direct_orders=0.1,
      x=>x.product.indirect_sales='0.004',x=>x.product.direct_orders=1,x=>x.terms.direct_sales=null,
      x=>Object.assign(x.terms,{direct_sales:'9007199254740993.005',indirect_sales:'-0.001'}),
      x=>Object.assign(x.product,{direct_orders:-1,indirect_orders:3})
    ]){
      const bad=structuredClone(input.split[day(0)]);mutate(bad);
      await page.evaluate(([d,value])=>{window.split[d]=value;},[day(0),bad]);
      await entry(0).evaluate(b=>b.click());
      assert.equal(await at('attribution-error').count(),1,String(mutate));
      assert.equal(await csv.count(),0);
      assert.ok(await at('summary').isVisible());
      await entry(0).evaluate(b=>b.click());
    }
    for(const transition of ['row','other-row','metric','filter','next','collapse','current','scope','detach']){
      await mount(true);
      await page.evaluate(()=>window.mode='wait');
      await entry(0).click();
      assert.equal(await parts.getAttribute('aria-busy'),'true');
      if(transition==='row')await entry(0).click();
      if(transition==='other-row'){
        await page.evaluate(()=>window.mode='ok');
        await entry(1).click();
      }
      if(transition==='metric')await at('metric').selectOption('sales');
      if(transition==='filter')await at('filter').selectOption('shared');
      if(transition==='next')await at('next').click();
      if(transition==='collapse'){
        await at('open').click();
        await parts.waitFor({state:'detached'});
        await at('open').click();
      }
      if(transition==='current')await page.evaluate(()=>window.latest=false);
      if(transition==='scope')await page.evaluate(()=>window.scope.release_id++);
      await page.evaluate(value=>{
        const resolve=window.queued[0];
        if(value==='detach')window.fresh(true);
        resolve();
      },transition);
      if(transition==='other-row')assert.deepEqual(await line('direct_sales'),['$0.00','$0.00','$0.00']);
      else assert.equal(await csv.count(),0,transition);
      assert.equal(await at('attribution-error').count(),0);
    }
    assert.deepEqual(blocked,[]);assert.deepEqual(errors,[]);
    console.log('Group attribution: eligibility, exact totals, nulls, both exports, invalid responses and stale requests passed.');
  }finally{await browser.close();}
}
run().catch(err=>{console.error(err);process.exitCode=1;});
