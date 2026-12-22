// Independent PC rendering checks with deliberately inconsistent, delayed and missing observations.
'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require(require.resolve('playwright',{paths:[__dirname,path.dirname(process.execPath)]}));
(async()=>{
 const b=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE});
 try{
 const p=await b.newPage({viewport:{width:1220,height:850}});
 await p.setContent('<main class="vp vp-body"><div class="vp-card"><div id="settings" class="vfs"><button id="go">逐日表现</button></div></div></main>');
 for(const name of ['products.css','focus-settings.css'])await p.addStyleTag({path:path.resolve(__dirname,'../static/v6',name)});
 await p.addScriptTag({path:path.resolve(__dirname,'../static/v6/target-days.js')});
 await p.evaluate(()=>{
   const stamp='2026-12-20T19:22:00-08:00',t={kind:'keyword',text:'<img src=x> faucet  ',match_type:'phrase',target_id:'123',bid:'2.10',observed_at:stamp};
   const s={start_date:'2025-12-21',end_date:'2026-12-20',store_id:'GOTONOVO-US',stage:'preview',
     release_id:1000000110,published_at:stamp,timezone:'America/Los_Angeles',currency:'USD',ad_type:'SP',
     parent_asin:null,child_asin:'B0QA000014',category:'ALL',campaign_id:'100',ad_group_id:'200',
     source:'lingxing-openapi',group_access:true,page:2,page_size:25,evidence_id:'e'.repeat(64),items:[t]};
   const metrics={impressions:10,clicks:2,orders:1,units:1,cost:'1.005',sales:'20.00',cpc:'0.50',acos:'5.03',roas:'19.90'};
   const rows=Array.from({length:365},(_,i)=>({day:new Date(Date.parse(s.start_date)+86400000*i).toISOString().slice(0,10),
     status:i===364?'intraday':i%2?'missing':'unlinked',intraday:i===364,
     metrics:i===364?metrics:null,received_at:i===364?stamp:null}));
   const d={...s,kind:t.kind,target_id:t.target_id,endpoint_id:7,settings_page:2,settings_page_size:25,
     attribution:'provider_default',settings_evidence_id:s.evidence_id,basis:'target_on_linked_days',
     evidence_id:'a'.repeat(64),expected_days:365,observed_days:1,linked_days:183,intraday_days:1,status:'partial',
     days:rows,summary:{...metrics}};
   window.draw=mode=>{
     const opts={targetDays:async request=>{
       window.query=request;
       const reply=structuredClone(d);
       if(mode==='late')await new Promise(resolve=>window.reply=resolve);
       if(mode==='target')reply.target_id='987';
       if(mode==='pin')reply.settings_evidence_id='d'.repeat(64);
       if(mode==='day')reply.days[9].day=reply.days[8].day;
       if(mode==='totals')reply.summary.orders=2;
       if(mode==='precision')reply.summary.acos='5.02';
       if(mode==='scope')reply.days[2].metrics=metrics;
       if(mode==='stale')reply.days.at(-1).received_at='2026-12-20T20:30:02-08:00';
       return reply;
     }};
     window.PilotTargetDays.open(document.getElementById('settings'),document.getElementById('go'),s,t,opts,()=>true);
   };
 });
 const td=k=>p.locator('[data-td="'+k+'"]');
 p.setDefaultTimeout(4500);
 const start=kind=>p.evaluate(mode=>window.draw(mode),kind);
 await start('ok');await td('rows').waitFor();
 assert.equal(await td('rows').locator('tr').count(),25);
 assert.equal(await td('drill').locator('img').count(),0);
 assert.equal((await p.evaluate(()=>window.query)).settings_page,2);
 await td('next').click();assert.match(await td('drill').innerText(),/2 \/ 15/);
 await td('filter').selectOption('seen');assert.equal(await td('rows').locator('tr').count(),1);
 const [dl]=await Promise.all([p.waitForEvent('download'),td('export').click()]);
 const body=fs.readFileSync(await dl.path(),'utf8');assert.equal(body.trim().split(/\r?\n/).length,2);assert.ok(body.includes('1.005')&&body.includes('5.03'));
 await td('back').click();assert.equal(await p.evaluate(()=>document.activeElement.id),'go');
 for(const invalid of ['target','pin','day','scope','totals','precision','stale']){
   await start(invalid);await td('retry').waitFor();
   assert.equal(await td('export').count(),0,invalid);await td('back').click();
 }
 await start('late');await td('back').click();await start('pin');await p.evaluate(()=>window.reply());
 await td('retry').waitFor();assert.equal(await td('rows').count(),0);
 console.log('Target days: 365 dates, group and settings pin, strict rates, scope, stale replies, export, focus passed');
 }finally{await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
