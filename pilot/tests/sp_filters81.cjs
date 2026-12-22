// node tests/sp_filters81.cjs — isolated PC test, all results are synthetic.
'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require(require.resolve('playwright',{paths:[__dirname,path.dirname(process.execPath)]}));
const asset=name=>fs.readFileSync(path.join(__dirname,'../static/v6',name),'utf8');
async function start(){
  const launch=executablePath=>chromium.launch({headless:true,executablePath,
    args:['--disable-background-networking','--disable-component-update','--no-first-run']});
  try{return await launch(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined);}
  catch(error){
    if(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||process.platform!=='win32'||
       !error.message.includes("Executable doesn't exist"))throw error;
    const dir=path.resolve(chromium.executablePath(),'../../..');
    const shell=fs.readdirSync(dir).filter(name=>/^chromium_headless_shell-\d+$/.test(name))
      .sort((a,b)=>b.localeCompare(a,'en',{numeric:true}))
      .map(name=>path.join(dir,name,'chrome-headless-shell-win64','chrome-headless-shell.exe'))
      .find(file=>fs.existsSync(file));
    if(!shell)throw error;
    return launch(shell);
  }
}

async function run(){
  const browser=await start(),errors=[];
  try{
    const context=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN',
      viewport:{width:1280,height:820}});
    await context.route('**/*',r=>{errors.push(r.request().url());return r.abort();});
    const page=await context.newPage();page.setDefaultTimeout(2950);
    page.on('pageerror',e=>errors.push(e.message));
    await page.setContent('<!doctype html><meta charset="utf-8"><main class="vp" style="margin-left:220px">'+
      '<div class="vp-card vp-promo"><div class="vp-promo-page"><div class="vp-pad" id="toolbar"></div></div></div></main>');
    for(const file of ['products.css','sp-filters.css'])await page.addStyleTag({content:asset(file)});
    await page.addScriptTag({content:asset('sp-filters.js')});
    await page.evaluate(()=>{
      const forbidden=()=>{throw Error('persistent browser storage not allowed');};
      for(const key of ['sessionStorage','localStorage'])Object.defineProperty(window,key,{get:forbidden});
      const base={stage:'preview',store_id:'fixture',release_id:1000000081,level:'campaigns',
        parent_asin:'P000000001',child_asin:'B000000001',category:'faucet',campaign_id:null,
        start_date:'2025-12-16',end_date:'2026-12-15',filters:{},total:53,unfiltered_total:53,
        items:Array.from({length:20},(_,i)=>({campaign_id:String(i+1),period_status:'complete'}))};
      const target=document.getElementById('toolbar');
      window.counter=0;window.session={};window.reads=[];window.files=[];window.mode='';
      window.render=patch=>{
        const id=++window.counter;
        const data=window.data={...base,selection_id:id.toString(16).padStart(64,'0'),...patch};
        let element;
        const current=()=>id===window.counter&&element.isConnected;
        element=window.PilotSpFilters.create({data,current,session:window.session,
          apply:async filters=>{
            window.reads.push(structuredClone(filters));
            if(window.mode==='bad-read')throw Error('private-diagnostic');
            const {selection_id,...scope}=data;
            window.render({...scope,filters,page:1,total:filters.keyword==='absent'?0:Object.keys(filters).length?26:53});
          },
          download:async()=>{
            window.files.push({id:data.selection_id,total:data.total,filters:{...data.filters}});
            if(window.mode==='blocked')await new Promise(resolve=>{window.resume=resolve;});
            if(window.mode==='bad-download')throw Error('private-diagnostic');
          }
        });
        target.replaceChildren(element);
      };
      window.render({});
    });
    const at=k=>page.locator('[data-sf="'+k+'"]');
    const select=(k,v)=>at(k).selectOption(v);
    const write=(k,v)=>at(k).fill(v);
    const click=k=>at(k).click();
    const apply=()=>click('submit');
    const mount=patch=>page.evaluate(patch=>window.render(patch),patch);
    const reads=()=>page.evaluate(()=>window.reads);
    const last=async()=>(await reads()).at(-1);
    const files=()=>page.evaluate(()=>window.files);
    const text=k=>at(k).innerText();
    const draft=()=>page.evaluate(()=>Object.keys(window.session));
    const mode=value=>page.evaluate(value=>{window.mode=value;},value);
    const fits=async()=>assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    for(const k of ['keyword','submit','state','status','advanced','order','save','restore','export','reset']){
      assert.ok(await at(k).isVisible(),k);
    }
    assert.equal(await at('state').inputValue(),'ALL');assert.equal(await at('status').inputValue(),'ALL');
    assert.equal(await at('order').inputValue(),'cost_desc');
    assert.ok(await at('restore').isDisabled());assert.deepEqual(await draft(),[]);
    assert.match(await text('export'),/53/);
    await click('export');assert.equal((await files())[0].total,53);
    assert.equal(await at('min_cost').isVisible(),false);
    await click('advanced');assert.equal(await at('advanced').getAttribute('aria-expanded'),'true');
    assert.equal(await at('basis').inputValue(),'complete');
    await fits();
    const term='900719925474099301  海盐 <tag>';
    const all={keyword:term,config_state:'paused',period_status:'partial',order_by:'sales_desc',
      amount_basis:'observed',min_cost:'.12',max_cost:'001.2000',min_orders:'0',max_orders:'9999999999999999999',
      min_acos:'0.0001',max_acos:'999999999999999999999999.9999'};
    await write('keyword','  '+term+'   ');
    assert.ok(await at('export').isDisabled());
    assert.match(await text('feedback'),/未应用/);
    await select('state','paused');await select('status','partial');await select('order','sales_desc');
    await select('basis','observed');
    for(const [k,v] of Object.entries(all))if(/^(min|max)_/.test(k))await write(k,v);
    assert.deepEqual(await reads(),[]);assert.deepEqual(await draft(),[]);
    await click('save');
    assert.match(await text('feedback'),/已保存/);assert.ok(await at('export').isDisabled());
    assert.equal((await files()).length,1);assert.equal((await reads()).length,0);
    await apply();assert.deepEqual(await last(),all);
    assert.equal(await at('keyword').inputValue(),term);assert.equal(await at('export').isDisabled(),false);
    assert.equal(await page.locator('[data-sf=tags] tag').count(),0);
    assert.match(await text('tags'),/26.*53/);
    assert.match(await page.locator('.sf-hint').innerText(),/定位活动.*保留当前商品/);
    for(const k of Object.keys(all))assert.ok(await at('remove-'+k).isVisible(),k);
    await click('export');
    assert.deepEqual((await files()).at(-1),{id:await page.evaluate(()=>window.data.selection_id),total:26,filters:all});
    await click('remove-min_orders');
    const {min_orders,...rest}=all;
    assert.deepEqual(await last(),rest);
    await click('reset');assert.deepEqual(await last(),{});
    await click('restore');assert.deepEqual(await last(),all);
    await click('advanced');assert.equal(await at('max_cost').inputValue(),'001.2000');
    assert.equal(await at('min_acos').inputValue(),'0.0001');
    await write('min_orders','1.0');await click('save');assert.match(await text('error'),/整数/);
    await click('restore');assert.deepEqual(await last(),all);
    await fits();
    for(const patch of [{child_asin:'B000000002'},{category:'shower'},{start_date:'2026-12-15'},
      {release_id:1000000082},{level:'groups',campaign_id:'88'}]){
      await mount(patch);assert.ok(await at('restore').isDisabled(),JSON.stringify(patch));
    }
    await mount({page:2});assert.ok(await at('restore').isEnabled());
    await click('restore');assert.deepEqual(await last(),all);

    const group={level:'groups',campaign_id:'1234567890123456789'};
    await mount(group);
    assert.match(await page.locator('.sf-hint').innerText(),/本组或所属活动/);
    await select('state','unknown');await select('status','config');await select('order','name_asc');
    await write('keyword','  000011223344556677   ');await at('keyword').press('Enter');
    const scoped={keyword:'000011223344556677',config_state:'unknown',period_status:'config',order_by:'name_asc'};
    assert.deepEqual(await last(),scoped);
    await click('save');await mount({...group,campaign_id:'555'});assert.ok(await at('restore').isDisabled());
    await mount(group);await click('restore');assert.deepEqual(await last(),scoped);
    await click('reset');await write('keyword','   ');await apply();assert.deepEqual(await last(),{});
    await select('status','pending');await select('state','archived');await select('order','orders_desc');
    await apply();assert.deepEqual(await last(),{config_state:'archived',period_status:'pending',order_by:'orders_desc'});

    await mount({});await click('advanced');
    const n=(await reads()).length;
    for(const [k,v] of [['min_orders','0.1'],['max_orders','1'.repeat(20)],['min_cost','-1'],['min_cost','+3'],
      ['max_cost','0.'],['max_cost','9'.repeat(25)],['min_cost',' 1'],['max_acos','1e3'],['min_acos','1,000'],
      ['min_acos','0.00001'],['keyword','A\u0001B'],['keyword','\u{20bb7}'.repeat(121)]]){
      await write(k,v);await apply();
      assert.equal((await reads()).length,n,k+' '+v);
      assert.ok(await at('error').isVisible());assert.equal(await at(k).getAttribute('aria-invalid'),'true');
      assert.ok(await at('export').isDisabled());
      await write(k,'');
    }
    await write('min_cost','9007199254740993.0002');await write('max_cost','9007199254740993.0001');
    await apply();assert.match(await text('error'),/下限不能高于上限/);assert.equal((await reads()).length,n);
    await write('max_cost','9007199254740993.0002');await write('keyword','\u{20bb7}'.repeat(120));
    await apply();assert.deepEqual(await last(),{min_cost:'9007199254740993.0002',max_cost:'9007199254740993.0002',
      keyword:'\u{20bb7}'.repeat(120)});
    await fits();
    await click('reset');await write('keyword','absent');await apply();assert.ok(await at('export').isDisabled());
    await click('reset');await mode('blocked');await click('export');
    assert.ok(await at('keyword').isDisabled()&&await at('export').isDisabled());
    await page.evaluate(()=>window.resume());await mode('bad-download');await click('export');
    assert.match(await text('error'),/重新读取/);assert.doesNotMatch(await text('error'),/private-diagnostic/);
    await mode('bad-read');await write('keyword','updated');await apply();
    assert.match(await text('error'),/重新读取/);assert.doesNotMatch(await text('error'),/private-diagnostic/);
    await mode('');await mount({});
    const sizes=[(await reads()).length,(await files()).length];
    await page.evaluate(()=>{window.counter++;});await click('export');await click('reset');await click('save');
    assert.deepEqual([(await reads()).length,(await files()).length],sizes);
    await mount({filters:{unknown:'invalid'}});assert.ok(await at('error').isVisible());
    assert.equal(await at('export').count(),0);
    assert.deepEqual(errors,[]);
    console.log('SP campaign and group filters: scope, exact bounds, drafts, saved views, errors and exports passed.');
  }finally{await browser.close();}
}
run().catch(error=>{console.error(error);process.exitCode=1;});
