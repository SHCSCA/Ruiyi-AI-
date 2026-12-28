"""Save a single product from a synthetic authenticated PC matrix. No live writes."""
import unittest

import test_v6_pc_early_read as early


@unittest.skipUnless(early.NODE, "requires Node")
class ConfirmProfile(unittest.TestCase):
    def test_confirm_revision_identity_and_percentage_overrides(self):
        early.PcEarlyRead.check_js(self, BROWSER)


BROWSER = r"""
let chromium;
try{({chromium}=require('playwright'));}catch(e){if(e.code==='MODULE_NOT_FOUND')process.exit(77);throw e;}
const marker={enabled:true,release_kind:'focus',label:'四父体试点',scope_id:'a'.repeat(64),
  parents:Array.from({length:4},(_,i)=>'P'+String(i+1).padStart(9,'0')),
  children:Array.from({length:28},(_,i)=>'B'+String(i+1).padStart(9,'0'))};
const [owner]=marker.parents,[child,sibling]=marker.children;
marker.pairs=Object.fromEntries(marker.parents.map((v,i)=>[v,marker.children.slice(7*i,7*i+7)]));
const from='2026-12-07',to='2026-12-13',release=1000000094;
const scope=structuredClone(boot.scope);
scope.release_id=release;
Object.assign(scope.stores[0],{release_id:release,business_scope:marker,release_kind:'focus',
  scope_id:marker.scope_id,effective_day:scope.today,legacy_release_id:91,
  product_received_at:scope.today+'T08:01:02-08:00',published_at:scope.today+'T08:03:04-08:00'});
const base={status:'ready',store_id:shop,release_id:release,release_stage:'preview',scope_id:marker.scope_id,
  sales_start_date:from,sales_end_date:to,assignment_basis:'release_business_day'};
const ad={total_sales:'166.0000',spend:'4.5000',ad_sales:'15.0000',ad_clicks:4,observed_days:7,expected_days:7,
  acos_pct:'30.00',tacos_pct:'2.71',roas:'3.33',ratio_sources:{acos:'ratio_of_sums',tacos:'ratio_of_sums',roas:'ratio_of_sums'}};
const profile={child_asin:child,parent_asin:owner,parent_asins:[owner],profile_revision:6,variant_role:'NORMAL',
  title:'Fixture product',rank_keywords:['waterfall'],target_acos:'18.25',return_reserve_rate:'5.00',
  assignment_history:[{parent_asin:owner,start_date:from,end_date:to,category:'shower'}]};
const details=p=>({...base,profile:p,profile_editable:true,advertising:ad,
  xiyou_top5_ranks:{items:[],status:'awaiting_snapshots',refresh_available:false}});
const first={...profile,profile_revision:7,variant_role:'DRIVER',target_acos:'17.50',return_reserve_rate:'0.00'};
const receipt=p=>({status:'saved',release_id:release,store_id:shop,profile:{...p}});
const errors=[],edits=[],reads=[];
let role='operator',ack,readback,waiting=null,matrixReads=0;
async function serve(route){
  const req=route.request(),u=new URL(req.url()),p=u.pathname,q=Object.fromEntries(u.searchParams);
  const reply=(json,status=200)=>route.fulfill({json,status});
  if(u.origin!==origin)return route.abort();
  if(p==='/workbench'){
    const body=html.replace('<head>','<head><script>window.RuiyiFocus='+JSON.stringify(marker)+'</script>')
      .replace('data-v6-release="91"','data-v6-release="'+release+'"')
      .replace(block,JSON.stringify({...boot,scope,user:{...boot.user,role}}));
    return route.fulfill({body,contentType:'text/html'});
  }
  if(files[p])return route.fulfill({body:files[p],contentType:p.endsWith('.js')?'text/javascript':'text/css'});
  if(p.startsWith('/v5-assets/'))return route.fulfill({body:fs.readFileSync('static/v5-vendor/workbench.css'),contentType:'text/css'});
  if(p==='/api/v1/user/preferences/columns')return reply({data:{revision:1,columns:['sales']}});
  if(p===matrix){
    matrixReads++;
    return reply({...base,focus_active:true,view:'parent',total:1,page:1,page_size:+q.page_size,summary_only:true,
      parents:[{parent_asin:owner,group_key:'parent:'+owner,category:'shower',category_revision:1,title:'Fixture family',
        advertising:ad,child_count:1,seller_skus:[],children:[{...profile,advertising:ad,seller_skus:[]}]}]});
  }
  if(p==='/api/v1/asins/'+child+'/profile'){
    edits.push({body:req.postDataJSON(),method:req.method(),match:req.headers()['if-match'],q});
    if(waiting)await waiting;
    if(ack==='conflict')return reply({status:'version_conflict'},412);
    return reply(ack);
  }
  if(p==='/api/v1/asins/'+child+'/detail'){
    reads.push(q);
    if(readback==='disconnected')return route.abort('failed');
    return reply(readback||details(profile));
  }
  errors.push(p);return reply({},500);
}
(async()=>{
  let browser;
  try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    args:['--disable-background-networking','--disable-component-update']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))process.exit(77);throw e;}
  try{
    const ctx=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN',viewport:{width:1440,height:920}});
    const page=await ctx.newPage();
    page.setDefaultTimeout(3500);page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',serve);
    const edit=page.locator('#editTargetAcos'),reserve=page.locator('#editReturnRate'),type=page.locator('#editRole');
    const save=page.locator('button[onclick="saveAsinOverride()"]'),feedback=page.locator('#profileFeedback');
    const invoke=()=>page.evaluate(()=>saveAsinOverride());
    const start=async()=>{
      await page.goto(origin+direct);
      await page.locator('.mx-child[data-asin="'+child+'"] .mx-title').click();
      await page.waitForFunction(()=>document.querySelector('#editTargetAcos').value==='18.25');
      await page.evaluate(()=>{window.toasts=[];window.showToast=x=>window.toasts.push(x);});
    };
    const input=async()=>[await edit.inputValue(),await reserve.inputValue(),await type.inputValue()];
    const success=()=>page.evaluate(()=>window.toasts.filter(s=>s.includes('单品参数已保存')).length);
    await start();
    const matrixBefore=matrixReads;
    await type.selectOption('引流变体');await reserve.fill('0');await edit.fill('17.501');
    await invoke();assert.equal(edits.length,0);
    await edit.fill('17.5');await reserve.fill('100.01');
    await invoke();assert.equal(edits.length,0);await reserve.fill('0');
    const draft=await input();
    for(const change of [
      s=>s.status='ready',s=>s.profile.profile_revision++,s=>delete s.profile.profile_revision,
      s=>s.profile.target_acos='17.51',s=>s.profile.return_reserve_rate=null,s=>s.profile.variant_role='NORMAL',
      s=>s.profile.child_asin=sibling,s=>s.store_id='other',s=>s.release_id++,
      (s,d)=>d.status='unavailable',(s,d)=>d.profile.profile_revision++,(s,d)=>d.profile.profile_revision=6,
      (s,d)=>d.profile.target_acos='19.25',(s,d)=>d.profile.return_reserve_rate=null,
      (s,d)=>delete d.profile.return_reserve_rate,(s,d)=>d.profile.variant_role='HARVESTER',
      (s,d)=>d.profile.child_asin=sibling,(s,d)=>d.store_id='other',(s,d)=>d.release_id++,
      (s,d)=>d.release_stage='verified',(s,d)=>d.sales_end_date=from,
      ()=>{ack='conflict';},()=>{readback='disconnected';}
    ]){
      ack=receipt(first);readback=details({...first});change(ack,readback);
      const before=edits.length;
      await invoke();
      assert.equal(edits.length,before+1,String(change));
      assert.equal(edits.at(-1).match,'"6"');
      assert.deepEqual(await input(),draft,String(change));
      assert.match(await feedback.innerText(),/输入已保留/,String(change));
      assert.doesNotMatch(await feedback.innerText(),/已保存/);
      assert.equal(await success(),0);assert.equal(matrixReads,matrixBefore);
      assert.ok(await save.isEnabled());assert.ok(await edit.isEnabled());
    }
    // The real button and a second immediate invocation must submit only once.
    ack=receipt(first);readback=details(first);
    let resolve;waiting=new Promise(done=>resolve=done);
    const begin=page.waitForRequest(r=>r.method()==='PATCH'),before=edits.length;
    await save.click();await begin;
    assert.ok(await edit.isDisabled()&&await reserve.isDisabled()&&await type.isDisabled());
    await invoke();resolve();waiting=null;
    await feedback.getByText('已保存 · 引流变体').waitFor();
    await page.waitForFunction(()=>window.toasts.includes('单品参数已保存'));
    assert.equal(edits.length,before+1);assert.equal(await success(),1);
    assert.deepEqual(await input(),['17.50','0.00','引流变体']);
    assert.deepEqual(edits.at(-1).body,{target_acos:'17.5',return_reserve_rate:'0',variant_role:'DRIVER'});
    assert.ok(await page.locator('#drawerKeywordRankBody').getByText('waterfall').isVisible());
    // Clear the override using a legacy PATCH acknowledgement. A returned zero
    // still fails confirmation, and a valid cleared override can be confirmed.
    await edit.fill('');await reserve.fill('.25');
    const next={...first,profile_revision:8,target_acos:null,return_reserve_rate:'0.25'};
    ack=receipt(next);delete ack.store_id;delete ack.release_id;delete ack.profile.child_asin;
    readback=details({...next,target_acos:'0.00'});
    await invoke();assert.equal(await success(),1);assert.equal(await edit.inputValue(),'');
    readback=details(next);await invoke();assert.equal(await success(),2);
    assert.equal(edits.at(-1).match,'"7"');assert.equal(edits.at(-1).body.target_acos,null);
    assert.deepEqual(await input(),['','0.25','引流变体']);
    const expected={store_id:shop,release_id:String(release),start_date:from,end_date:to};
    for(const q of reads)assert.deepEqual(q,expected);
    for(const req of edits){assert.equal(req.method,'PATCH');assert.deepEqual(req.q,expected);}
    // A late confirmed write from a closed drawer may refresh the matrix but
    // cannot replace the new drawer's draft or issue a misleading success.
    ack=receipt({...next,profile_revision:9});readback=details(ack.profile);
    waiting=new Promise(done=>resolve=done);
    const writing=page.waitForRequest(r=>r.method()==='PATCH');
    const delayed=invoke();await writing;
    await page.locator('#asinDrawer button[onclick="closeAsinDrawer()"]').click();
    await page.evaluate(([owner,child])=>window.PilotV5.openDetail(owner,child),[owner,child]);
    await edit.fill('26.50');resolve();await delayed;
    assert.equal(await edit.inputValue(),'26.50');assert.equal(await success(),2);
    role='viewer';readback=undefined;await start();
    const n=edits.length;await invoke();
    assert.equal(edits.length,n);assert.ok(await save.isHidden());assert.ok(await type.isDisabled());
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
"""
