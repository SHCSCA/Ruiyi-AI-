"""Offline product, campaign and group draft/selection/export lifecycle."""
from pathlib import Path
from unittest import TestCase,skipUnless
import shutil
import subprocess

ROOT=Path(__file__).resolve().parents[1]
NODE=shutil.which("node")


@skipUnless(NODE,"requires Node.js")
class AdDrafts(TestCase):
    def test_campaign_and_group_filters_only_export_the_applied_selection(self):
        result=subprocess.run([NODE,"-"],input=SCRIPT,cwd=ROOT,encoding="utf-8",
                              capture_output=True,timeout=45)
        if result.returncode==77:
            self.skipTest("requires a local Playwright Chromium shell")
        self.assertEqual(result.returncode,0,result.stderr+result.stdout)


SCRIPT=r"""
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
let chromium;
try{({chromium}=require(require.resolve('playwright',{paths:[process.cwd(),path.dirname(process.execPath)]})));}
catch{process.exit(77);}
const executablePath=process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||chromium.executablePath();
if(!fs.existsSync(executablePath))process.exit(77);
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath});
  try{
    const ctx=await browser.newContext({offline:true,serviceWorkers:'block',viewport:{width:1480,height:920}});
    const failures=[];
    await ctx.route('**/*',request=>{failures.push('unexpected network');return request.abort();});
    const page=await ctx.newPage();
    page.on('pageerror',error=>failures.push(error.message));
    await page.setContent('<main><section id="tab-adsdata"></section></main>');
    await page.addStyleTag({content:fs.readFileSync('static/v6/products.css','utf8')});
    await page.addScriptTag({content:fs.readFileSync('static/v6/products.js','utf8')});
    await page.evaluate(async()=>{
      const child='B0QA000014',parent='B0QA000018';
      const scope={store_id:'GOTONOVO-US',start_date:'2026-12-06',end_date:'2026-12-12',
        category:'shower',release_id:1000000114,stage:'preview',role:'viewer',canOperate:false};
      window.RuiyiFocus={enabled:true,release_kind:'focus',children:[child],parents:[parent]};
      const requests=[],files=[];
      const by=(tag,root=document)=>root.querySelector('[data-vp="'+tag+'"]');
      const control=(title,root=document)=>root.querySelector('[aria-label="'+title+'"]');
      const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
      const click=async b=>{check(!!b&&!b.disabled,'control unavailable');b.click();await tick()};
      const set=(e,value,event='input')=>{e.value=value;e.dispatchEvent(new Event(event,{bubbles:true}))};
      const apply=async(e,v)=>{set(e,v,'change');await tick()};
      const form=async e=>{e.closest('form').requestSubmit();await tick()};
      const check=(ok,msg)=>{if(!ok)throw Error(msg+' '+JSON.stringify(requests.at(-1)?.q)+' '+document.body.innerText.slice(0,260))};
      const name=()=>control('活动、广告组或 ID');
      const advanced=()=>by('filter-ads');
      const notice=()=>by('ads-draft');
      const save=()=>by('save-ads');
      const exp=()=>by('export-ads');
      const plan=()=>control('本次常用筛选');
      const checkGate=blocked=>{
        check(save().disabled===blocked&&exp().disabled===blocked&&notice().hidden===!blocked,'wrong save/export lock');
        check(by('next').disabled===blocked&&by('prev').disabled,'wrong campaign page guard');
      };
      const latest=()=>requests.at(-1).q;
      let nextBlob;
      URL.createObjectURL=blob=>{nextBlob=blob;return 'blob:offline'};
      URL.revokeObjectURL=()=>{};
      HTMLAnchorElement.prototype.click=function(){files.push(nextBlob.text())};
      let hold=true,resume;
      window.fetch=async(url,options)=>{
        const parsed=new URL(url,'https://offline.invalid');
        const route=parsed.pathname.replace('/api/v2/','');
        const q=Object.fromEntries(parsed.searchParams);
        check(!options.method||options.method==='GET','unexpected write');
        check(q.store_id===scope.store_id&&q.child_asin===child&&q.parent_asin===parent&&q.category===scope.category,
          'wrong product or account');
        const meta={...scope,release_id:Number(q.release_id),start_date:q.start_date,end_date:q.end_date};
        requests.push({route,q,signal:options.signal});
        const reply=data=>({ok:true,status:200,json:async()=>structuredClone(data)});
        if(route==='products')return reply({meta,level:'child',total:1,items:[{child_asin:child,parent_asin:parent,
          category:scope.category,title:'Fixture',values:{}}]});
        const groups=route==='ads/groups';
        check((route==='ads/campaigns'||groups)&&q.ad_type==='SP','unexpected endpoint');
        if(hold){hold=false;await new Promise(resolve=>resume=resolve);}
        const page=Number(q.page),page_size=Number(q.page_size);
        const total=26,first=(page-1)*page_size;
        const items=Array.from({length:Math.min(page_size,total-first)},(_,i)=>({
          profile_id:'11001',ad_type:'SP',campaign_id:groups?q.campaign_id:String(5000+first+i),
          ad_group_id:groups?String(8100+first+i):null,child_asins:[child],parent_asins:[parent],
          name:(groups?'group':'campaign')+' '+(q.search||'all')+' '+(i+first),state:'enabled',
          links:[],snapshot:{budget:{type:'daily',amount:'99999.99'}}}));
        return reply({meta:{...meta,parent_asin:parent,child_asin:child,ad_type:'SP',unassigned:false,
          timezone:'America/Los_Angeles',currency:'USD',level:groups?'groups':'campaigns',
          ...(groups?{profile_id:q.profile_id,campaign_id:q.campaign_id}:{}),
          published_at:'2026-12-13T12:00:00-08:00',window:Number(q.window),summary_only:!groups&&!q.search,
          coverage_status:q.coverage_status||'ALL',metric_scope:q.metric_scope||'complete',
          membership_digest:'a'.repeat(64)},items,total,page,page_size,coverage:{profiles:['11001'],reports:[],settings:[]}});
      };
      window.PilotV6Products.open({...scope,asin:child,boundParent:parent,level:'child',tab:'campaigns'});
      await tick();
      check(save().disabled&&!exp(),'unverified initial result enabled save');
      set(name(),'not submitted');
      resume();await tick();
      checkGate(true);
      const before=requests.length;
      exp().click();save().click();by('next').click();await tick();
      check(requests.length===before&&!files.length&&!document.querySelector('dialog'),'draft submitted implicitly');
      set(name(),'');checkGate(false);
      set(name(),'  alpha  ');
      await apply(control('状态'),'ENABLED');
      check(latest().state==='ENABLED'&&latest().search==='alpha'&&name().value==='alpha','status lost draft text');
      checkGate(false);
      await click(save());
      const title=control('方案名称');set(title,'已启用关键词');await form(title);
      check(plan().options.length===2&&requests.length===before+1,'local scheme performed external action');
      set(name(),'beta');checkGate(true);
      await click(advanced());await click([...document.querySelectorAll('dialog button')].find(b=>b.textContent==='取消'));
      checkGate(true);await click(advanced());
      set(control('广告花费（USD）下限'),'12');await click(by('apply-ads'));
      check(latest().search==='beta'&&latest().spend_min==='12','advanced conditions discarded search');
      checkGate(false);
      set(name(),'unapplied');await apply(plan(),'0');
      check(latest().search==='alpha'&&!latest().spend_min&&latest().state==='ENABLED'&&name().value==='alpha',
            'saved search not restored');
      checkGate(false);
      const toggle=by('expand-groups');
      await click(toggle);
      const group=by('group-list'),groupName=control('广告组名称',group);
      const groupNext=()=>by('next',group);
      set(groupName,'filter');
      check(save().disabled&&exp().disabled&&groupNext().disabled&&!by('groups-draft',group).hidden,
        'group draft treated as applied');
      await click(toggle);check(!save().disabled&&!exp().disabled,'collapsed draft blocked campaign');
      await click(toggle);check(groupName.value==='filter'&&save().disabled&&exp().disabled,'lost pending group filter');
      await apply(control('广告组状态',group),'PAUSED');
      check(latest().group_name==='filter'&&latest().state==='PAUSED'&&latest().campaign_id==='5000'&&
        !latest().search&&!groupNext().disabled&&!save().disabled&&!exp().disabled,'group state or ownership changed');
      set(groupName,'wrong');set(groupName,' filter ');
      check(!groupNext().disabled&&!save().disabled&&by('groups-draft',group).hidden,'reverting pending text failed');
      await click(groupNext());
      check(latest().page==='2'&&latest().group_name==='filter'&&latest().state==='PAUSED','group paging lost filters');
      await click(exp());
      check(latest().page==='2'&&latest().search==='alpha'&&latest().state==='ENABLED'&&!latest().group_name&&
        !latest().campaign_id&&files.length===1,'expanded group changed parent export scope');
      const csv=await files[0];
      check(csv.split('\r\n').length===27&&csv.includes('campaign alpha 25')&&!csv.includes('99999.99')&&
            !csv.includes('预算快照'),'export incomplete or exposed a restricted budget');
      // A changed condition while a later page is in flight cancels this file.
      hold=true;await click(exp());const signal=requests.at(-1).signal;
      set(name(),'gamma');check(signal.aborted&&exp().disabled,'draft did not cancel an in-flight export');
      set(name(),'alpha');resume();await tick();
      check(!exp().disabled&&files.length===1,'cancelled snapshot emitted a CSV or stranded the control');
      const previous=exp();
      window.dispatchEvent(new CustomEvent('pilot-v6-context',{detail:{...scope,release_id:scope.release_id+1}}));
      await tick();const count=requests.length;
      previous.click();await tick();
      check(!previous.isConnected&&requests.length===count&&files.length===1&&plan().options.length===1,
        'revision reused the old selection/export');
      check(!document.querySelector('[role=alert]'),'unexpected UI error');
    });
    assert.deepEqual(failures,[]);
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
