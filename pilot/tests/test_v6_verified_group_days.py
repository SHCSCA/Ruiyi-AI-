"""Exercise the actual product directory drawer in a disposable, offline PC browser."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Requires local Node.js")
class VerifiedGroupDays(unittest.TestCase):
    def test_product_to_group_calendar_execution_and_terms(self):
        result = subprocess.run([NODE, "-"], cwd=ROOT, input=RUN, encoding="utf8",
                                capture_output=True, timeout=40)
        if result.returncode == 77:
            self.skipTest("Requires a local Playwright and Chromium headless shell")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


RUN = r"""
const fs=require('node:fs'), assert=require('node:assert/strict');
try{require.resolve('playwright')}catch{process.exit(77)}
const {chromium}=require('playwright');
const executablePath=process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE;
if(!fs.existsSync(executablePath||chromium.executablePath()))process.exit(77);
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath});
  try{
    const context=await browser.newContext({offline:true,serviceWorkers:'block',viewport:{width:1460,height:960}});
    const faults=[];
    await context.route('**/*',r=>{faults.push('unexpected network');return r.abort()});
    const page=await context.newPage();
    page.on('pageerror',e=>faults.push(e.message));
    await page.setContent('<main><section id="tab-adsdata"></section></main>');
    await page.addStyleTag({content:fs.readFileSync('static/v6/products.css','utf8')});
    for(const file of ['term-report','group-compare','native-operations','execution','products'])
      await page.addScriptTag({content:fs.readFileSync('static/v6/'+file+'.js','utf8')});
    await page.evaluate(async()=>{
      const days=Array.from({length:7},(_,i)=>'2026-12-'+String(i+7).padStart(2,'0'));
      const [first,older,other,,,latest,end]=days;
      const meta={store_id:'GOTONOVO-US',release_id:1000000008,stage:'preview',start_date:first,end_date:end};
      const published_at='2026-12-15T08:00:00-08:00', cutoff='2026-12-16T00:01:02.123456+00:00';
      const parent_asin='B0QA000018',child_asin='B0QA000014',category='shower';
      const product={parent_asin,child_asin,category};
      const campaign={profile_id:'123456789012345678',campaign_id:'731192873654321',ad_type:'SP'};
      const ids=['701','702','703','704','705','706','707'];
      const calls=[],term='ads/product-terms',execution='ads/execution-evidence';
      const by=k=>document.querySelector('[data-vp="'+k+'"]');
      const dialog=()=>document.querySelector('dialog[open]');
      function check(value,message){
        if(!value)throw Error(message+' '+JSON.stringify(calls.slice(-2))+' '+document.body.innerText.slice(-350));
      }
      const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
      const press=async node=>{check(node,'missing control');node.click();await tick()};
      const change=async(node,value)=>{node.value=value;node.dispatchEvent(new Event('change'));await tick()};
      const switchGroup=index=>change(dialog().querySelector('select[aria-label="本页关联广告组"]'),String(index));
      const daysShown=()=>[...by('group-day').options].map(o=>o.value).join(',');
      const inspectDays=async()=>{
        const p=by('group-calendar'),before=calls.length;
        check(p&&!p.open&&!p.querySelector('table'),'calendar should be collapsed and lazy');
        await press(p.querySelector('summary'));
        for(let i=0;i<4&&!p.querySelector('table');i++)await tick();
        check(p.open&&p.querySelector('table')&&!p.querySelector('button,select,a,input')&&
          calls.length===before,'opening a date explanation must not fetch or allow selection');
        const rows=[...p.querySelectorAll('tbody tr')].map(r=>[...r.cells].map(c=>c.textContent));
        check(rows.map(r=>r[0]).join(',')===days.slice().reverse().join(','),'wrong calendar sequence');
        check(!p.innerText.includes('private')&&!p.innerText.includes('99999')&&
          p.querySelector('.vp-scroll').clientWidth>=p.querySelector('table').offsetWidth,
          'calendar leaked values or overflows its container');
        await press(p.querySelector('summary'));await press(p.querySelector('summary'));
        check(calls.length===before&&p.querySelectorAll('table').length===1,'calendar reopened out of scope');
        return Object.fromEntries(rows.map(([day,...cells])=>[day,cells.join('|')]));
      };
      const checkScope=(q,id)=>check(q.store_id===meta.store_id&&q.release_id===String(meta.release_id)&&
        q.ad_type==='SP'&&q.campaign_id===campaign.campaign_id&&q.group_id===id&&!q.ad_group_id&&
        q.category===category&&q.parent_asin===parent_asin&&q.child_asin===child_asin,'lost product or group binding');
      const checkProof=(i=0,n=-2)=>{
        const [path,q]=calls.at(n);
        checkScope(q,ids[i]);
        check(path===term&&q.profile_id===campaign.profile_id&&q.start_date===first&&q.end_date===end&&
              q.page==='1'&&q.page_size==='1'&&q.targeted_as_of==='latest','incorrect calendar request');
      };
      const checkDay=(id,day,name=execution)=>{
        const [path,q]=calls.at(-1);
        checkScope(q,id);
        check(path===name&&q.start_date===day&&q.end_date===day&&by('group-day')?.value===day,'broader day');
        if(name===execution)check(q.profile_id===campaign.profile_id&&by('panel-execution')?.querySelector('.exe'),
                                'execution must use the selected account');
        else check(q.page_size==='25'&&q.targeted_as_of===cutoff&&!q.evidence_id&&
                   /没有匹配的原词|未匹配到符合条件的原词/.test(by('panel-mcp-terms')?.querySelector('[data-trp=results]')?.innerText),
                   'term list lost the calendar cutoff or did not render the empty report');
        check(!dialog().querySelector('[role=alert]'),'drawer rejected the verified day');
      };
      const checkSwitch=fields=>{
        const controls=dialog().querySelectorAll('[data-vp=tab-timeline],[data-vp=tab-execution-source]');
        const node=controls[0];
        check(controls.length===1&&node.tagName==='BUTTON'&&node.type==='button'&&!node.disabled&&
          node.closest('.vp-group-context')&&!node.closest('.vp-source-tabs')&&
          node.classList.contains(fields?'vp-soft':'vp-teal')&&getComputedStyle(node).cursor==='pointer'&&
          getComputedStyle(node).borderTopStyle==='solid'&&node.getBoundingClientRect().height>=30&&
          node.textContent===(fields?'← 返回操作时间轴':'按字段查看 →')&&
          by('tab-execution').getAttribute('aria-pressed')==='true'&&
          !/领星操作日志|OpenAPI 操作明细/.test(dialog().innerText),'ambiguous operation switch or style');
      };
      const checkMain=(id,day)=>{
        const [path,q]=calls.at(-1);
        checkSwitch(false);
        checkScope(q,id);
        check(path===execution&&q.start_date===(day||first)&&q.end_date===(day||end)&&
          q.profile_id===campaign.profile_id&&by('group-day').value===(day||'')&&
          by('tab-execution').textContent==='操作时间轴'&&!q.action_type&&!q.include_campaign&&!q.evidence_id&&
          by('panel-execution')?.querySelector('[data-exec=event]')?.innerText.includes('分时策略'),
          'wrong primary operation source or group');
      };
      const checkOpenApi=(id,day,wide=false)=>{
        const [path,q]=calls.at(-1);
        checkSwitch(true);
        check(path==='ads/timeline'&&q.campaign_id===campaign.campaign_id&&q.ad_group_id===id&&
          q.profile_id===campaign.profile_id&&q.include_campaign===String(wide)&&
          q.start_date===(day||first)&&q.end_date===(day||end)&&by('group-day').value===(day||'')&&
          by('panel-timeline').innerText.includes('操作字段明细')&&dialog().innerText.includes('不列前后值相同')&&
          dialog().innerText.includes('多个变更字段')&&
          !dialog().querySelector('.vp-day-strip')&&!by('panel-execution'),'wrong OpenAPI operation scope');
      };
      window.RuiyiFocus={enabled:true,release_kind:'focus',children:[child_asin],parents:[parent_asin]};
      const original=window.PilotExecution.mount;
      window.PilotExecution={...window.PilotExecution,mount(target,options,scope){
        check(by('group-day')?options.directoryCalendar===true:
          !options.directoryCalendar&&scope.start_date===scope.end_date&&dialog().getAttribute('aria-label')==='来源组操作时间轴',
          'directory or word lost its date control');
        return original(target,options,scope);
      }};
      const json=(value,status=200)=>({ok:status===200,status,json:async()=>structuredClone(value)});
      function directory(groups){
        const base={...campaign,parent_asins:[parent_asin],child_asins:[child_asin],state:'enabled'};
        const items=groups?ids.map((id,i)=>({...base,name:'group-'+i,ad_group_id:id,
          links:[{source:'snapshot',child_asin,parent_asin,state:'enabled',observed_days:[end]}]})):
          [{...base,name:'campaign'}];
        return {meta:{...meta,...product,level:groups?'groups':'campaigns',ad_type:'SP',published_at,
          timezone:'America/Los_Angeles',currency:'USD',unassigned:false,coverage_status:'ALL',
          window:7,metric_scope:'complete',summary_only:!groups,...(groups?campaign:{})},
          page:1,page_size:25,total:items.length,items,coverage:{profiles:[campaign.profile_id],settings:[],reports:[]}};
      }
      let releaseLate,lateSignal,delay=false,corrupt='',noWords=false,sealedEmpty=false;
      let executionMode='',releaseLog,logSignal,wrongDate=false,negativeMode='';
      let nativeMode='',releaseNative,nativeSignal;
      function nativeReceipt(q,wide){
        const range=days.filter(day=>day>=q.start_date&&day<=q.end_date);
        const receipts=range.map(day=>({day,received_at:published_at,intraday:false,basis:'daily',empty:false}));
        const shared={days:range,receipts,intraday_days:[],observed_at:published_at,truncated:false};
        const items=Array.from({length:wide?25:4},(_,i)=>{
          const owner=i>=4,day=range[i%range.length],time='12:30:'+String(i).padStart(2,'0');
          return {day,occurred_at:day+'T'+time+'-08:00',local_time:day+' '+time,received_at:published_at,
            time_ambiguous:false,event_id:(i+1).toString(16).padStart(64,'0'),page:1,row:i+1,
            campaign_id:q.campaign_id,group_id:owner?null:q.group_id,ad_type:'SP',
            object_type:owner?'campaign':'keyword',object_id:owner?q.campaign_id:'501',
            target_label:owner?'所属活动':'组内投放',group_name:null,campaign_name:'示例活动',match_type:null,
            success:null,changed:null,source:'网页操作',source_change:'update',kind:owner?'budget':'bid',
            before:'1.00',after:'2.00',before_basis:null,after_basis:null,
            action_types:[owner?'BUDGET_CHANGE':'BID_CHANGE']};
        });
        return {...meta,...shared,start_date:q.start_date,end_date:q.end_date,published_at,ad_type:'SP',
          source:'lingxing-openapi',timezone:'America/Los_Angeles',campaign_access:wide,
          campaign_id:q.campaign_id,group_id:q.group_id,independent_snapshot:true,after_release:false,
          historical_metrics:false,first_day:range[0],last_day:range.at(-1),items,total:items.length,
          operations:{...shared,items:[],total:0},status:'ready',unique_events:items.length};
      }
      const sampleQuery='Fixture  Exact',termId='9'.repeat(64);
      function openApiWords(path,q){
        const range=days.filter(d=>q.start_date<=d&&d<=q.end_date);
        const metrics={cost:'1.25',clicks:2,orders:1,sales:'5.00',display:{acos:'25.00',roas:'4.00'}};
        const result={...meta,...campaign,start_date:q.start_date,end_date:q.end_date,profile_id:q.profile_id,
          ad_group_id:q.ad_group_id,published_at,window:7,status:'ready',page:1,page_size:25,
          evidence_id:'8'.repeat(64),total:1,has_more:false};
        if(path==='ads/terms')return {...result,items:[{query:sampleQuery,term_id:termId,metrics,
          observed_days:range.length,target_count:1}]};
        return {...result,query:sampleQuery,term_id:termId,detail_date:wrongDate?end:q.detail_date||null,
          items:range.map(day=>({day,status:'ready',metrics})),targets:[],
          history:{first_observed:range[0],comparable_days:0,items:range.map(day=>({
            day,status:'ready',observed:true,comparable:false,reason:'no_comparable_metrics',
            deltas:{},unavailable:{}}))}};
      }
      function receipt(q){
        const group_id=q.group_id;
        const matched=group_id===ids[0]?[older,latest]:group_id===ids[1]?[other]:ids.slice(4).includes(group_id)?days:[];
        const chosen=days.filter(d=>q.start_date<=d&&d<=q.end_date);
        const rows=chosen.map(day=>{
          const product_matched=matched.includes(day),missing=noWords&&day===latest;
          const targeted=group_id===ids[0]&&day===latest||group_id===ids[5]&&day>=latest||group_id===ids[6];
          return {day,product_matched,product_source:targeted?'group':'openapi',product_status:'captured',
            product_observed_at:published_at,product_intraday:false,product_after_release:false,
            status:missing?'missing':'empty',rows:missing?null:0,received_at:missing?null:published_at,
            ...(targeted?{product_incomplete:true,term_expected_groups:1,term_received_groups:missing?0:1}:{})};
        });
        if(q.page_size==='1'&&group_id===ids[0]){
          Object.assign(rows[0],{product_status:'missing',product_source:null,product_observed_at:null,
            product_incomplete:true,status:'ready',rows:99999});
          Object.assign(rows[3],{product_incomplete:true,status:'ready',rows:99999});
          Object.assign(rows[4],{product_status:'empty'});
          Object.assign(rows[6],{product_status:'unprojected',product_source:null,
            product_observed_at:null,product_incomplete:true,raw:'private'});
        }
        const groupDays=rows.filter(r=>r.product_source==='group').length;
        const productDays=rows.filter(r=>['captured','empty'].includes(r.product_status)).length;
        const empty=rows.find(r=>r.day===latest&&r.product_matched&&r.product_source==='group');
        if(empty&&sealedEmpty&&(sealedEmpty!=='shift'||q.page_size==='1'))
          Object.assign(empty,{term_source:'group',term_empty_groups:1});
        const n=rows.length,covered=rows.filter(r=>r.status!=='missing').length;
        const data={...meta,start_date:q.start_date,end_date:q.end_date,published_at,group_id,
          campaign_id:campaign.campaign_id,ad_type:'SP',independent_snapshot:true,source:'lingxing-mcp',
          attribution:'provider_default',timezone:'America/Los_Angeles',currency:'USD',targeted_as_of:cutoff,
          evidence_id:'d'.repeat(64),days:rows,expected_days:n,covered_days:covered,closed_days:covered,
          observed_at:covered?published_at:null,intraday_days:0,page:1,page_size:Number(q.page_size),
          status:!covered?'unavailable':groupDays?'partial':'empty',items:[],total:0,has_more:false,
          product:{...product,channel:'SP',metrics_basis:'group_on_linked_days',supported:true,
            unassigned:false,covered_days:productDays,matched_days:rows.filter(r=>r.product_matched).length,
            available_days:rows.filter(r=>r.product_matched&&r.status!=='missing').length,
            ...(groupDays?{openapi_days:productDays-groupDays,mcp_days:0,mcp_intraday_days:0,mcp_after_release_days:0,
                           group_days:groupDays,term_group_days:rows.filter(r=>r.term_source==='group').length}:{})}};
        if(corrupt==='day')rows[0].day=rows[1].day;
        if(corrupt==='status')rows.find(r=>r.product_matched).product_status='missing';
        if(corrupt==='child')data.product.child_asin='B0QA000015';
        if(corrupt==='group')data.group_id=ids[1];
        return data;
      }
      window.fetch=async(url,opts)=>{
        const parsed=new URL(url,'https://offline.invalid');
        const path=parsed.pathname.replace('/api/v2/',''),q=Object.fromEntries(parsed.searchParams);
        calls.push([path,q]);
        if(path==='products')return json({meta,level:'child',total:1,items:[{...product,title:'fixture',values:{}}]});
        if(path==='ads/campaigns'||path==='ads/groups')return json(directory(path==='ads/groups'));
        if(path==='ads/terms'||path==='ads/term-days')return json(openApiWords(path,q));
        if(path===term){
          if(q.group_id===ids[2])return json({},403);
          if(delay){delay=false;lateSignal=opts.signal;await new Promise(resolve=>{releaseLate=resolve})}
          return json(receipt(q));
        }
        const base={...meta,start_date:q.start_date,end_date:q.end_date,ad_type:'SP',campaign_id:q.campaign_id,
          published_at,source:'lingxing-mcp',items:[],total:0};
        if(path===execution){
          const day=q.end_date;
          const native=nativeMode&&nativeReceipt(q,nativeMode!=='group');
          if(nativeMode==='bad')native.unique_events=1;
          if(nativeMode==='pending'){
            nativeSignal=opts.signal;await new Promise(done=>releaseNative=done);
          }
          if(executionMode==='denied')return json({},403);
          if(executionMode==='stale'){
            logSignal=opts.signal;await new Promise(done=>releaseLog=done);
          }
          if(executionMode==='wrong-period')base.start_date=first;
          return json({...base,group_id:q.group_id,product_scope:product,
            status:'ready',independent_snapshot:true,campaign_access:native?native.campaign_access:executionMode==='campaign',
            ...(native?{native_operations:native}:{}),timezone:'America/Los_Angeles',
            historical_metrics:false,after_release:false,truncated:false,observed_at:published_at,
            first_day:day,last_day:day,total:1,items:[{day,local_time:day+' 23:02:33',time_ambiguous:false,
              campaign_id:q.campaign_id,group_id:q.group_id,ad_type:'SP',object_type:'keyword',kind:'bid',
              before:'1.00',after:'1.20',success:true,changed:true,source:'分时策略',event_id:'e'.repeat(64),
              page:1,row:2,received_at:published_at}]});
        }
        if(path==='ads/negative-days'){
          const day=q.detail_date||q.end_date,at=day+'T05:10:00.123456-08:00',batch='7'.repeat(64);
          const refs=[{variant:'keyword',batch_id:batch,state:'captured',snapshot_date:day,received_at:at,first_received_at:at},
            {variant:'target',batch_id:null,state:'missing',snapshot_date:null,received_at:null,first_received_at:null}];
          return json({...base,profile_id:q.profile_id,ad_group_id:q.ad_group_id,page:1,page_size:25,window:7,
            evidence_id:'9'.repeat(64),timezone:'America/Los_Angeles',currency:'USD',status:'partial',
            basis:'daily_snapshot',detail_date:day,include_campaign:false,search:q.search||'',
            days:[{day,status:'partial',keyword:refs[0],target:refs[1]}],historical_match_inference:false,
            evidence:refs,items:[{level:'group',observed_at:at,batch_id:batch,text:'Day-specific shower',
              negative_type:'negativeKeyword',match_type:'negativeExact',state:'enabled'}],
            has_more:false,total:1});
        }
        if(path==='ads/negatives'){
          if(q.include_campaign==='true')return json({},403);
          const outside=variant=>({variant,reason:'snapshot_outside_period',batch_id:null,state:'missing',
            snapshot_date:null,received_at:null,first_received_at:null});
          const at=q.end_date+'T05:10:00-08:00',batch='7'.repeat(64);
          const keyword={variant:'keyword',batch_id:batch,state:'captured',snapshot_date:q.end_date,received_at:at,
            first_received_at:at};
          const available=negativeMode!=='absent';
          return json({...base,profile_id:q.profile_id,ad_group_id:q.ad_group_id,page:1,page_size:25,window:7,
            evidence_id:'8'.repeat(64),status:available?'partial':'unavailable',basis:'snapshot_at_release',
            historical_match_inference:false,evidence:[available?keyword:outside('keyword'),outside('target')],
            items:available?[{level:'group',observed_at:negativeMode==='bad'?published_at:at,batch_id:batch,
              text:negativeMode==='bad'?'out-of-period':'Shower Trim',negative_type:'negativeKeyword',
              match_type:'negativePhrase',state:'enabled'}]:[],total:available?1:0});
        }
        if(path==='ads/timeline'&&executionMode==='deny-fields'&&q.include_campaign==='true')return json({},403);
        if(path==='ads/timeline'&&executionMode==='deny-fields'&&q.action_type==='NEGATIVE_ADD'){
          const items=['EXACT','negativePhrase'].map((code,i)=>({
            day:q.start_date,occurred_at:q.start_date+'T02:10:00-08:00',event_id:'field-'+i,
            action_type:'NEGATIVE_ADD',negative_match_type:code,execution_source:'MANUAL',
            object_name:'fixture '+i,object_type:'NEGATIVE_KEYWORD',object_id:String(501+i),level:'group'}));
          return json({...base,profile_id:q.profile_id,ad_group_id:q.ad_group_id,items,total:items.length,
            status:'ready',window:7,include_campaign:false,evidence_id:'e'.repeat(64)});
        }
        if(path==='ads/timeline'&&nativeMode&&!q.action_type){
          const detail=nativeReceipt({...q,group_id:q.ad_group_id},q.include_campaign==='true');
          const items=detail.items.map(x=>({day:x.day,occurred_at:x.occurred_at,event_id:x.event_id,
            object_name:x.target_label,object_id:x.object_id,object_type:x.object_type.toUpperCase(),
            level:x.group_id?'group':'campaign',before_value:x.before,after_value:x.after,
            action_type:x.action_types[0],field_changed:x.group_id?'BID_AMOUNT':'BUDGET_AMOUNT'}));
          return json({...base,profile_id:q.profile_id,ad_group_id:q.ad_group_id,items,total:items.length,
            status:'ready',window:7,evidence_id:'e'.repeat(64)});
        }
        if(path==='ads/timeline')return json({...base,profile_id:q.profile_id,ad_group_id:q.ad_group_id,
          status:'ready',window:7,evidence_id:'e'.repeat(64),include_campaign:q.include_campaign==='true',
          ...(q.action_type?{keyword_configuration:{state:'missing',reason:'snapshot_outside_period'}}:{})});
        return json({},403);
      };
      window.PilotV6Products.open({...meta,asin:child_asin,boundParent:parent_asin,level:'child',category});
      await tick();
      await press(by('expand-groups'));
      check(calls.map(c=>c[0]).join(',')==='products,ads/campaigns,ads/groups','eager or missing read');
      await press(document.querySelector('[data-group-id="701"]'));
      checkProof();checkDay(ids[0],latest);
      check(daysShown()===latest+','+older&&by('group-days').innerText.includes('2 / 7'),'unauthorized date in picker');
      check(!by('group-days').querySelector('.vp-green'),'partial linkage marked complete');
      const info=await inspectDays();
      check(info[first]==='缺推广商品关联回执|—'&&info[other]==='未匹配到本商品投放|—'&&
        info[days[3]]==='归属未核实|—'&&info[days[4]]==='推广商品报表为空|—'&&
        info[end]==='商品明细待核|—','missing, blocked or unmatched days conflated');
      check(info[older]==='已关联|已核组无匹配'&&info[latest]==='已关联 · 仅定向组|已核组无匹配'&&
        daysShown()===latest+','+older,'explanation changed authorization or conflated empty sources');
      const mainTabs=()=>Array.from(dialog().querySelectorAll('.vp-drawer-head .vp-tabs button'),x=>x.textContent);
      check(mainTabs().join('|')==='操作时间轴|客户搜索词|逐日与广告位|否词快照|投放设置','duplicated top navigation');
      checkSwitch(false);
      check(!by('tab-terms'),'term sources shown within operations');
      const initialCalls=calls.length;
      await press(by('tab-execution'));
      check(calls.length===initialCalls,'the active timeline tab initiated another query');
      await change(by('group-day'),older);
      checkDay(ids[0],older);
      const n=calls.length;
      await change(by('group-day'),end);
      check(calls.length===n,'forged day triggered an out-of-scope read');
      await press(by('tab-mcp-terms'));
      checkDay(ids[0],older,term);
      check(by('tab-mcp-terms').getAttribute('aria-pressed')==='true'&&
        !!by('tab-terms').closest('.vp-source-tabs')&&!by('tab-timeline'),'term sources outside task');
      await press(by('tab-execution'));
      checkDay(ids[0],older);
      await switchGroup(1);
      checkProof(1);checkDay(ids[1],other);
      check(daysShown()===other,'sibling inherited prior group dates');
      delay=true;
      await switchGroup(0);
      checkProof(0,-1);
      await switchGroup(1);
      checkProof(1);checkDay(ids[1],other);
      const mark=calls.length;
      releaseLate();await tick();
      check(lateSignal.aborted&&calls.length===mark&&daysShown()===other,'stale proof was reused');
      for(const i of [2,3]){
        const before=calls.length;
        await switchGroup(i);
        checkProof(i,-1);
        check(calls.length===before+1&&!by('group-day')&&!by('group-calendar')&&dialog().innerText.includes('仅有目录记录'),
              'missing or denied proof retried or leaked another date');
        await press(by('tab-settings'));
        check(by('panel-settings').innerText.includes('只读快照')&&calls.length===before+1,'settings lost');
        if(i===2){
          await press(by('tab-execution'));
          checkProof(i,-1);
          check(calls.length===before+2&&!by('group-day'),'denied calendar allowed another read');
        }
      }
      await press(by('close'));
      await press(by('terms'));
      checkProof();checkDay(ids[0],latest,term);
      await press(by('close'));
      noWords=true;
      await press(by('terms'));
      checkProof();checkDay(ids[0],older,term);
      check((await inspectDays())[latest]==='已关联 · 仅定向组|原词未收','missing terms were not distinguished');
      await press(by('close'));
      await press(by('timeline'));
      checkProof();checkDay(ids[0],latest);checkMain(ids[0],latest);
      const prior=calls.length;
      await press(by('tab-timeline'));
      check(calls.length===prior&&dialog().innerText.includes('定向组凭证'),'targeted date opened account detail');
      await press(by('tab-negatives'));
      check(calls.length===prior&&!by('negative-coverage'),'targeted day opened the account snapshot');
      await press(by('tab-execution'));await press(by('tab-timeline'));
      await change(by('group-day'),older);checkOpenApi(ids[0],older);
      await press(by('tab-negatives'));
      const negativePanel=()=>by('panel-negatives');
      check(calls.at(-1)[0]==='ads/negatives'&&calls.at(-1)[1].include_campaign==='false'&&
        by('negative-coverage').innerText.includes('否定投放 · 快照在所选日期外')&&
        negativePanel().innerText.includes('Shower Trim')&&negativePanel().innerText.includes('词组否定'),
        'valid keyword lost alongside a withheld target');
      await press(by('negative-history'));
      check(calls.at(-1)[0]==='ads/negative-days'&&calls.at(-1)[1].include_campaign==='false'&&
        !calls.at(-1)[1].evidence_id&&by('negative-day')?.value===older&&
        by('negative-prev').disabled&&by('negative-next').disabled&&negativePanel().innerText.includes('Day-specific shower'),
        'history selection not scoped to group or day');
      await press(by('negative-NEGATIVE_ADD'));
      check(calls.at(-1)[0]==='ads/timeline'&&calls.at(-1)[1].start_date===older&&
        calls.at(-1)[1].end_date===older&&!calls.at(-1)[1].evidence_id,'history log day escaped');
      await press(by('drawer-back'));
      check(calls.at(-1)[0]==='ads/negative-days'&&calls.at(-1)[1].detail_date===older&&
        calls.at(-1)[1].evidence_id==='9'.repeat(64),'history return lost proof');
      await press(by('negative-history'));
      check(calls.at(-1)[0]==='ads/negatives'&&!calls.at(-1)[1].detail_date&&
        !calls.at(-1)[1].evidence_id,'newest and day filters crossed');
      const searchInput=()=>negativePanel().querySelector('input[type=search]');
      searchInput().value='Shower';await press(negativePanel().querySelector('button[type=submit]'));
      check(calls.at(-1)[1].search==='Shower'&&!calls.at(-1)[1].evidence_id,'snapshot search retained stale pin');
      await press(by('negative-NEGATIVE_ADD'));checkOpenApi(ids[0],older);
      check(calls.at(-1)[1].action_type==='NEGATIVE_ADD'&&calls.at(-1)[1].include_configuration==='true'&&
        !calls.at(-1)[1].search&&!calls.at(-1)[1].evidence_id&&by('negative-outside')&&
        by('drawer-back').textContent.includes('否词快照'),'date, operation filter, or annotation changed');
      await press(by('drawer-back'));
      check(searchInput().value==='Shower'&&calls.at(-1)[1].evidence_id==='8'.repeat(64)&&
        by('group-day').value===older,'negative snapshot search or evidence not restored');
      const restart=calls.length;
      await press(by('negative-NEGATIVE_REMOVE'));checkOpenApi(ids[0],older);
      await press(by('tab-execution-source'));checkMain(ids[0],older);
      check(by('drawer-back').textContent.includes('否词快照'),'primary switch lost the snapshot origin');
      await press(by('tab-timeline'));checkOpenApi(ids[0],older);
      check(calls.at(-1)[1].action_type==='NEGATIVE_REMOVE','return from summary lost the field filter');
      await press(by('tab-negatives'));
      check(calls.length===restart+4&&calls.at(-1)[1].search==='Shower'&&searchInput().value==='Shower'&&
        calls.at(-1)[1].include_campaign==='false'&&calls.at(-1)[1].evidence_id==='8'.repeat(64)&&
        by('group-day').value===older&&by('drawer-back').textContent.includes('返回商品'),
        'snapshot tab duplicated history or forgot date, filter or evidence');
      await press(by('negative-NEGATIVE_ADD'));await press(by('tab-execution-source'));
      await press(by('drawer-back'));
      check(searchInput().value==='Shower'&&calls.at(-1)[1].evidence_id==='8'.repeat(64)&&
        by('group-day').value===older,'primary return lost original snapshot');
      await change(negativePanel().querySelector('[aria-label=否定层级]'),'all');
      check(by('negative-group-only')&&!negativePanel().innerText.includes('Shower Trim'),'denied campaign still visible');
      negativeMode='absent';await press(by('negative-group-only'));
      check(calls.at(-1)[1].include_campaign==='false'&&calls.at(-1)[1].search==='Shower'&&
        by('negative-coverage').textContent.includes('否定关键词 · 快照在所选日期外')&&
        !negativePanel().textContent.includes('共 0 条'),'unavailable snapshot became zero');
      await press(by('negative-NEGATIVE_REMOVE'));checkOpenApi(ids[0],older);
      check(calls.at(-1)[1].action_type==='NEGATIVE_REMOVE','lost removal filter');
      negativeMode='bad';await press(by('drawer-back'));
      check(negativePanel().querySelector('[role=alert]')&&!negativePanel().innerText.includes('out-of-period'),
        'out-of-period row displayed');
      negativeMode='';await press(by('tab-execution'));await press(by('tab-timeline'));
      await press(by('tab-execution-source'));checkMain(ids[0],older);
      await press(by('close'));
      noWords=false;
      sealedEmpty=true;
      await press(by('terms'));
      check(by('group-day').selectedOptions[0].text.includes('定向组空回执')&&
        by('panel-mcp-terms').querySelector('[data-trp=empty-groups]')&&
        !by('panel-mcp-terms').querySelector('[data-trp=join]')&&
        !/0 个组词组合|原词缺回执|已取得的原词报表均为空/.test(by('panel-mcp-terms').innerText),
        'sealed empty group was lost or mislabeled');
      check((await inspectDays())[latest]==='已关联 · 仅定向组|定向组空回执','verified empty was labeled missing');
      await press(by('close'));
      sealedEmpty='shift';
      await press(by('terms'));
      check(by('panel-mcp-terms').querySelector('[role=alert]')&&
        !by('panel-mcp-terms').querySelector('[data-trp=empty-groups]'),'empty receipt changed after calendar selection');
      await press(by('close'));
      sealedEmpty=false;
      for(corrupt of ['day','status','child','group']){
        const before=calls.length;
        await press(by('timeline'));
        checkProof(0,-1);
        check(calls.length===before+1&&!by('group-day')&&!by('group-calendar')&&dialog().querySelector('[role=alert]'),'accepted '+corrupt);
        await press(by('close'));
      }
      corrupt='';
      await press(document.querySelector('[data-group-id="705"]'));
      checkProof(4);checkMain(ids[4]);
      check(by('group-day').options.length===8,'full native dates regressed');
      check(!by('group-calendar')&&by('group-days').querySelector('.vp-green'),'full scope duplicated calendar');
      const openFields=by('tab-timeline'),sequence=calls.length;
      await press(openFields);checkOpenApi(ids[4]);
      await press(openFields);await press(by('tab-execution'));
      check(calls.length===sequence+1,'detached or active switch replayed a request');
      executionMode='campaign';
      await change(by('panel-timeline').querySelector('select[aria-label=操作层级]'),'all');
      checkOpenApi(ids[4],null,true);
      await press(by('tab-execution-source'));checkMain(ids[4]);
      await press(by('tab-timeline'));checkOpenApi(ids[4],null,true);
      check(calls.length===sequence+4,'view switch fetched both feeds or lost the authorized campaign');
      executionMode='deny-fields';
      await change(by('panel-timeline').querySelector('select[aria-label=操作类型]'),'NEGATIVE_ADD');
      check(!!by('field-group-only')&&calls.length===sequence+5,'campaign refusal automatically widened scope');
      const restrictFields=by('field-group-only');
      await press(restrictFields);checkOpenApi(ids[4]);
      await press(restrictFields);
      check(calls.length===sequence+6&&calls.at(-1)[1].action_type==='NEGATIVE_ADD',
        'narrowing lost the action filter or sent a stale request');
        const typeLabels=by('panel-timeline').innerText;
        check(typeLabels.includes('日志 · 原值 EXACT · 否定方式待核')&&typeLabels.includes('日志 · 词组否定')&&
          !typeLabels.includes('日志 · 精准'),'an ordinary match code was converted into an exclusion');
      executionMode='';
      await change(by('group-day'),first);checkOpenApi(ids[4],first);
      await press(by('tab-execution-source'));checkMain(ids[4],first);
      await change(by('group-day'),'');checkMain(ids[4]);
      await press(by('tab-timeline'));checkOpenApi(ids[4]);
      // 21 campaign operations and 4 group operations should stay at the
      // same authorized level when moving from a verified ledger to fields.
      const native=k=>by('panel-execution')?.querySelector('[data-native-op="'+k+'"]');
      const fieldRows=n=>check(by('panel-timeline').querySelectorAll('.vp-event').length===n,
        'operation level lost while changing granularity');
      const setFieldLevel=v=>change(by('panel-timeline').querySelector('select[aria-label=操作层级]'),v);
      nativeMode='wide';
      await press(by('tab-execution-source'));
      check(native('summary')?.textContent.includes('25 条操作'),'fixture did not render 25 verified operations');
      const beforeFields=calls.length;
      await press(by('tab-timeline'));checkOpenApi(ids[4],null,true);fieldRows(25);
      check(calls.length===beforeFields+1,'fields initiated additional reads');
      await press(by('tab-execution-source'));
      await change(native('level'),'group');
      check(native('summary').textContent.includes('4 条操作'),'native group choice not active');
      await press(by('tab-timeline'));checkOpenApi(ids[4]);fieldRows(4);
      await setFieldLevel('all');checkOpenApi(ids[4],null,true);
      await setFieldLevel('group');checkOpenApi(ids[4]);
      await press(by('tab-execution-source'));await press(by('tab-timeline'));checkOpenApi(ids[4]);fieldRows(4);
      await press(by('tab-execution-source'));
      await change(by('group-day'),older);
      await press(by('tab-timeline'));checkOpenApi(ids[4],older,true);fieldRows(25);
      await change(by('group-day'),'');checkOpenApi(ids[4]);fieldRows(4);
      await press(by('tab-execution-source'));
      await change(native('kind'),'negative_exact');
      await press(by('tab-timeline'));checkOpenApi(ids[4]);fieldRows(4);
      check(dialog().innerText.includes('否定操作先查看组内字段'),'negative filter widened to campaign');
      await press(by('tab-execution-source'));
      await change(native('level'),'campaign');await change(native('source'),'网页操作');
      await change(native('day'),first);await press(by('tab-timeline'));
      checkOpenApi(ids[4],first,true);
      check(dialog().innerText.includes('同时列出组内与所属活动')&&dialog().innerText.includes('不带入字段明细'),
        'lossy filter conversion was silent');
      await press(by('tab-negatives'));
      check(calls.at(-1)[1].include_campaign==='false','campaign authorization carried into negatives');
      await press(by('negative-NEGATIVE_ADD'));checkOpenApi(ids[4],first);
      await press(by('tab-execution-source'));await press(by('tab-timeline'));checkOpenApi(ids[4],first);
      check(calls.at(-1)[1].action_type==='NEGATIVE_ADD','negative path lost its operation filter');
      await press(by('close'));
      for(nativeMode of ['group','bad','pending']){
        await press(document.querySelector('[data-group-id="705"]'));
        if(nativeMode==='bad')check(native('error'),'invalid native sample was not rejected');
        if(nativeMode==='group')check(!native('level')&&native('summary').textContent.includes('4 条操作'),
          'unverified campaign controls available');
        await press(by('tab-timeline'));checkOpenApi(ids[4]);fieldRows(4);
        if(nativeMode==='pending'){
          const pendingCount=calls.length;
          releaseNative();await tick();
          check(nativeSignal.aborted&&calls.length===pendingCount,'late response changed field scope');
          checkOpenApi(ids[4]);fieldRows(4);
        }
        await press(by('close'));
      }
      nativeMode='';executionMode='campaign';
      await press(document.querySelector('[data-group-id="705"]'));
      await press(by('tab-timeline'));checkOpenApi(ids[4]);
      nativeMode='wide';
      await press(by('tab-execution-source'));await press(by('tab-timeline'));checkOpenApi(ids[4],null,true);
      nativeMode='';
      executionMode='';
      // A newly selected group always starts on the primary source. A mix
      // of five ordinary days and two directed days is not all-directed.
      await switchGroup(5);checkProof(5);checkMain(ids[5]);
      const count=calls.length;
      await press(by('tab-timeline'));
      check(calls.length===count&&by('panel-timeline').innerText.includes('2 天仅有定向组凭证')&&
        !by('panel-timeline').innerText.includes('只有定向组凭证')&&
        [...by('group-day').options].filter(o=>o.text.includes('仅定向组')).length===2,
        'misclassified mixed receipts or widened to an unproven period');
      await change(by('group-day'),first);checkOpenApi(ids[5],first);
      const limited=calls.length;
      await change(by('group-day'),latest);
      check(calls.length===limited&&by('panel-timeline').innerText.includes('只有定向组凭证'),'targeted day leaked');
      checkSwitch(true);
      check(!by('panel-timeline').innerText.includes('返回操作时间轴'),'duplicated return action');
      await press(by('tab-execution-source'));
      checkMain(ids[5],latest);
      await switchGroup(6);checkProof(6);checkMain(ids[6]);
      const targeted=calls.length;
      await press(by('tab-timeline'));
      check(calls.length===targeted&&by('panel-timeline').innerText.includes('只有定向组凭证'),'fully directed leaked');
      await press(by('tab-execution-source'));checkMain(ids[6]);

      // An individual word in the secondary OpenAPI report must reach the
      // same product-bound ledger, never a whole-period or legacy operation read.
      const chooseWord=async chosen=>{
        await press(by('tab-mcp-terms'));
        await press(by('tab-terms'));
        await press(by('term-days'));
        await press([...dialog().querySelectorAll('[data-vp=day]')].find(b=>b.textContent===chosen.slice(5).replace('-','/')));
        check(by('daily-review')?.innerText.includes(chosen)&&!!by('word-operations'),'did not select word day');
      };
      const wordLog=(id,chosen,hasEvents)=>{
        const [path,q]=calls.at(-1);
        checkScope(q,id);
        check(path===execution&&q.profile_id===campaign.profile_id&&q.start_date===chosen&&q.end_date===chosen&&
          !q.evidence_id&&!q.query&&!by('tab-timeline')&&!by('group-day')&&!by('panel-timeline')&&
          !dialog().querySelector('[data-exec=day],select[aria-label="本页关联广告组"]')&&
          by('drawer-back')?.innerText.includes('返回原词')&&dialog().innerText.includes('来源组操作时间轴')&&
          dialog().innerText.includes(chosen)&&!dialog().innerText.includes('仅组内日志')&&
          !!dialog().querySelector('[data-exec=event]')===hasEvents,'word log scope or evidence changed');
      };
      const backToWord=async(id,chosen,period=null)=>{
        await press(by('drawer-back'));
        const [path,q]=calls.at(-1);
        check(path==='ads/term-days'&&q.ad_group_id===id&&q.campaign_id===campaign.campaign_id&&
          q.start_date===(period||first)&&q.end_date===(period||end)&&q.detail_date===chosen&&
          q.query===sampleQuery&&q.evidence_id==='8'.repeat(64)&&by('daily-review')?.innerText.includes(chosen)&&
          !!by('word-operations')&&!by('panel-execution'),'lost the word calendar or selected day on return');
      };
      await switchGroup(4);
      await chooseWord(other);
      const startLogs=calls.length;
      executionMode='campaign';
      await press(by('word-operations'));wordLog(ids[4],other,true);
      await backToWord(ids[4],other);
      for(const fail of ['denied','wrong-period']){
        executionMode=fail;
        await press(by('word-operations'));wordLog(ids[4],other,false);
        check(!!by('panel-execution').querySelector('[role=alert]'),'failure presented as a valid empty ledger');
        executionMode='';
        await press(dialog().querySelector('[data-exec=retry]'));wordLog(ids[4],other,true);
        await backToWord(ids[4],other);
      }
      executionMode='stale';
      await press(by('word-operations'));wordLog(ids[4],other,false);
      await backToWord(ids[4],other);
      releaseLog();await tick();
      check(logSignal.aborted&&!!by('word-operations')&&!by('panel-execution'),'late ledger replaced word calendar');
      check(calls.slice(startLogs).every(([p,q])=>p==='ads/term-days'||p===execution&&
        q.start_date===other&&q.end_date===other&&q.group_id===ids[4]),'fallback expanded the word day');
      executionMode='';
      await press(by('drawer-back'));
      await switchGroup(0);
      await change(by('group-day'),older);
      await chooseWord(older);
      await press(by('word-operations'));wordLog(ids[0],older,true);
      await backToWord(ids[0],older,older);
      wrongDate=true;
      await press(by('day'));
      check(!by('word-operations')&&!!dialog().querySelector('[role=alert]'),'wrong date accepted');
    });
    assert.deepEqual(faults,[]);
  }finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
"""
