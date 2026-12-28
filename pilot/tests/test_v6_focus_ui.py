"""Offline PC business scope. All HTTP requests, including static assets, are intercepted."""
from datetime import date, datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import v5_workspace
import v6_focus

ROOT=Path(__file__).resolve().parents[1]


class FocusPC(unittest.TestCase):
    def test_initial_views_product_entry_and_absent_account_routes(self):
        node=shutil.which('node')
        if not node or subprocess.run([node,'-e',"require('playwright')"],cwd=ROOT,
                                     capture_output=True,timeout=10).returncode:
            self.skipTest('Requires local Playwright')
        release=dict(first=date(2025,12,14),closed_through=date(2026,12,13),stage='preview',release_id=79)
        now=datetime.fromisoformat('2026-12-14T12:00:00-08:00')
        with patch('v5_workspace.datetime') as clock,patch('v6_context.enabled',return_value=True), \
                patch('v6_store.connect'),patch('v6_context.current',return_value=release), \
                patch('v6_focus.active',return_value=True),patch.dict(os.environ,RUIYI_V6_PC_FAST='0'):
            clock.now.side_effect=lambda zone:now.astimezone(zone)
            html=v5_workspace.workbench().body.decode('utf8')
        parent=next(iter(v6_focus.PAIRS))
        child=sorted(v6_focus.PAIRS[parent])[0]
        result=subprocess.run([node,'-e',PC],input=json.dumps([html,parent,child]),cwd=ROOT,
                              text=True,encoding='utf8',capture_output=True,timeout=55)
        if result.returncode==77:
            self.skipTest('Requires headless Chromium')
        self.assertEqual(result.returncode,0,result.stderr+result.stdout)


PC=r"""
const {chromium}=require('playwright'),fs=require('node:fs'),assert=require('node:assert/strict');
const [html,parent,child]=JSON.parse(fs.readFileSync(0,'utf8')),origin='https://offline.invalid';
const start='2026-12-07',end='2026-12-13',at='2026-12-14T08:00:00-08:00';
const pin={store_id:'fixture',stage:'preview',release_id:79,focus_active:true};
const period={...pin,release_stage:'preview',sales_start_date:start,sales_end_date:end,status:'ready',
  assignment_basis:'release_business_day'};
const foreign='X999999999';
const errors=[],reads=[];
let corrupt=false,emptyCatalog=false,holdCatalog=false,resume;
const advertising={total_sales:'113.25',spend:'21.96',ad_sales:'89',ad_clicks:7,clicks:7,order_items:3,
    acos_pct:'24.67',tacos_pct:'19.39',roas:'4.05',observed_days:7,expected_days:7,
    ratio_sources:{acos:'lingxing',tacos:'lingxing',roas:'lingxing'},shared_ads_sb_cost:'2.15'};
const item={child_asin:child,parent_asins:[parent],seller_skus:['F-1'],title:'试点子体',advertising,
  variant_role:'NORMAL',profile_revision:1,rank_keywords:['faucet'],
  assignment_history:[{parent_asin:parent,start_date:start,end_date:end,category:'faucet'}]};
const family={group_key:'parent:'+parent,parent_asin:parent,title:'试点父体',child_count:1,advertising,
  seller_skus:['F-1'],category:'faucet',category_revision:1};
const ad={ad_type:'SP',profile_id:'77',campaign_id:'88',ad_group_id:'99',child_asins:[child],parent_asins:[parent]};
async function intercept(route){
  const request=route.request(),url=new URL(request.url()),path=url.pathname,q=Object.fromEntries(url.searchParams);
  const reply=(json,status=200)=>route.fulfill({json,status});
  if(url.origin!==origin)return route.abort();
  if(path==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
  if(/^\/v6-assets\/[\w.-]+\.(js|css)$/.test(path)||/^\/v5-(shell|workbench)\.js$/.test(path)||
      /^\/v5-assets\/workbench-[a-z0-9]+\.css$/.test(path)){
    const file=path.startsWith('/v5-assets')?'v5-vendor/workbench.css':path.slice(1).replace('v6-assets','v6');
    return route.fulfill({body:fs.readFileSync('static/'+file),contentType:path.endsWith('css')?'text/css':'text/javascript'});
  }
  if(!path.startsWith('/api/'))return route.abort();
  reads.push({path,q,method:request.method()});
  if(path==='/api/v1/stores')return reply({data:{stores:[{...pin,categories:['faucet'],
    operating_window:{start_date:'2025-12-14',end_date:end}}]}});
  if(path==='/api/v1/auth/me')return reply({data:{user:{role:'admin',user_id:'operator'}}});
  if(path==='/api/v1/user/preferences/columns')return reply({data:{revision:1,columns:['sales','vol','tacos']}});
  if(path==='/api/v1/ads/parent-matrix'){
    const {rank_keywords,...matrixItem}=item;
    return reply({...period,page:1,page_size:25,view:q.view,total:1,
      summary_only:q.summary_only==='true',parents:[{...family,children:q.summary_only==='true'?[]:
        [{...matrixItem,child_asin:corrupt?foreign:child,rank_keyword_count:rank_keywords.length}]}]});
  }
  if(path==='/api/v1/asins/'+child+'/detail')return reply({...period,profile:{...item,parent_asin:parent},
    profile_editable:true,advertising,xiyou_top5_ranks:{items:[],status:'awaiting_snapshots',refresh_available:false}});
  const base={...pin,timezone:'America/Los_Angeles',currency:'USD',start_date:q.start_date,end_date:q.end_date,
    published_at:at,page:1,page_size:25,ad_type:q.ad_type};
  if(path==='/api/v2/products')return reply({meta:base,level:q.level,items:[{...family,
    child_asin:q.child_asin||(q.level==='child'?child:null),assignment:'assigned',values:{},display:{},sources:{}}],page:1,total:1});
  if(path==='/api/v2/ads/campaigns'||path==='/api/v2/ads/groups'){
    const groups=path.endsWith('/groups');
    const meta={...base,window:7,level:groups?'groups':'campaigns',category:'ALL',unassigned:false,
      parent_asin:q.parent_asin,child_asin:q.child_asin,summary_only:!groups&&!q.search,profile_id:q.profile_id,
      campaign_id:q.campaign_id,metric_scope:'complete',coverage_status:'ALL'};
    if(holdCatalog)await new Promise(done=>{resume=done});
    if(emptyCatalog)return reply({meta,coverage:{settings:[],reports:[],profiles:['77']},page:1,page_size:25,total:0,items:[]});
    return reply({meta,coverage:{settings:[],reports:[],profiles:['77']},page:1,page_size:25,total:1,
      items:[{...ad,ad_group_id:groups?'99':null,name:groups?'试点广告组':'试点活动',links:[]}]});
  }
  if(path==='/api/v2/ads/product-terms'){
    const days=Array.from({length:7},(_,i)=>({day:'2026-12-'+String(7+i).padStart(2,'0'),
      status:'missing',rows:null,received_at:null,product_status:'missing',product_matched:false}));
    return reply({...base,days,items:[],total:0,status:'unavailable',observed_at:null,covered_days:0,
      closed_days:0,intraday_days:0,expected_days:7,source:'lingxing-mcp',independent_snapshot:true,
      attribution:'provider_default',evidence_id:'a'.repeat(64),product:{parent_asin:q.parent_asin,
        child_asin:q.child_asin||null,channel:'SP',category:'ALL',unassigned:false,supported:true,
        metrics_basis:'group_on_linked_days',covered_days:0,matched_days:0,available_days:0}});
  }
  if(emptyCatalog&&path==='/api/v2/ads/product-performance-evidence'){
    const groups=q.level==='groups',total=groups?1:10;
    const days=Array.from({length:7},(_,i)=>({day:'2026-12-'+String(7+i).padStart(2,'0'),
      status:i===6?'ready':'missing',source_rows:i===6?total:null,received_at:i===6?at:null,after_release:i===6?false:null}));
    const metrics={basis:'source',impressions:50,clicks:2,cost:'3',cpc:'1.5',sales:'9',orders:1,units:1,acos:'33.33',roas:'3'};
    return reply({...base,page_size:20,level:q.level,campaign_id:q.campaign_id,detail_id:q.detail_id,
      source:'lingxing-mcp',attribution:'provider_default',
      independent_snapshot:true,parent_asin:parent,child_asin:child,unassigned:false,category:'ALL',days,
      covered_days:1,closed_days:1,intraday_days:0,matched_days:1,expected_days:7,observed_at:at,
      evidence_id:'b'.repeat(64),status:'partial',after_release:false,total,has_more:false,
      items:Array.from({length:total},(_,i)=>({id:(groups?'f':String(i)).repeat(64),campaign_id:'98'+i,
        ad_group_id:groups?'99':null,group_name:groups?'核实组':null,
        days:q.detail_id?days.map(x=>({...x,metrics:x.source_rows?metrics:null})):undefined,
        campaign_name:'已关联SP活动'+i,observed_days:1,source_rows:1,configuration_only:false,metrics}))});
  }
  if(emptyCatalog&&path==='/api/v2/ads/execution-evidence'&&q.start_date===end&&q.end_date===end){
    const scope={ad_type:'SP',campaign_id:'980',group_id:'99'};
    const event={...scope,event_id:'exact-bid',day:end,local_time:end+' 11:30:00',kind:'bid',object_type:'keyword',
      source:'分时策略',before:'0.60',after:'0.72',success:true,changed:true,page:1,row:1,received_at:at};
    return reply({...base,...scope,first_day:end,last_day:end,independent_snapshot:true,historical_metrics:false,
      source:'lingxing-mcp',status:'ready',total:2,observed_at:at,after_release:false,truncated:false,campaign_access:true,
      items:[event,{...event,event_id:'budget',kind:'budget',object_type:'campaign',group_id:null,row:2,before:'20',after:'30'}],
      timing_observations:{...scope,day:end,timezone:base.timezone,basis:'campaign_snapshot',status:'partial',
        expected_hours:24,covered_hours:1,observed_hours:1,observations:[{observed_at:end+'T11:33:00-08:00',
          phase:'hour',is_open_hour:false,page:1,row:4,campaign_state:'paused',serving_status:'CAMPAIGN_PAUSED',
          daily_budget:'25',base_budget:'20',placements:{top:'0',product:'7.5',rest:null,business:null},
          templates:[{name:'测试模板',status:1,template_type:2,start_date:null,end_date:null,timezone:null,base_budget:'20'}]}]}});
  }
  if(['/api/v2/ads/product-performance-evidence','/api/v2/ads/timeline','/api/v2/ads/execution-evidence',
      '/api/v2/ads/mcp-terms'].includes(path))return reply({detail:'private '+foreign},403);
  errors.push(path);return reply({},404);
}
(async()=>{
  let browser;
  try{browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    headless:true,args:['--disable-background-networking']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
  const ctx=await browser.newContext({offline:true,serviceWorkers:'block',viewport:{width:1400,height:880}});
  await ctx.route('**/*',intercept);
  const page=await ctx.newPage();
  page.setDefaultTimeout(3000);
  page.on('pageerror',e=>errors.push(e.message));
  const l=s=>page.locator(s),vp=k=>l('[data-vp="'+k+'"]:visible').first();
  const visit=async query=>{
    await page.goto(origin+'/workbench?preset=7d&'+query);
    await l('html[data-pilot-ready]').waitFor({state:'attached'});
    await l('[data-focus-label]').waitFor();
    assert.match(await l('[data-focus-label]').innerText(),/四父体试点.*28/);
    assert.equal(await l('#openMcpBtn:visible,#activeModelBadge:visible,[data-tab=sync]:visible,[data-tab=rules]:visible').count(),0);
    assert.doesNotMatch(await l('body').innerText(),/正在读取问数状态/);
  };
  const checkPicker=async view=>{
    const picker=l('[data-focus-picker="'+view+'"]');await picker.waitFor();
    assert.equal(await picker.locator('[data-focus-product]').count(),5);
    assert.ok((await picker.innerText()).includes(parent));
    assert.doesNotMatch(await l('main').innerText(),/全店广告|全店预算/);
  };
  try{
    await visit('view=sync&panel=execution');await checkPicker('ad-timeline');
    assert.ok(!reads.some(x=>x.path.startsWith('/api/v2/')));
    await l('[data-focus-product="'+parent+'"]:visible').click();await vp('product-daily').waitFor();
    await l('[data-campaign-id="88"]:visible').first().waitFor();
    assert.equal(await l('[data-vp=brand-allocation]').count(),0);
    await vp('back-to-list').click();
    await l('.nav-btn[data-tab=term-insights]').click();await checkPicker('term-insights');
    await l('[data-focus-product="'+parent+'"]:visible').click();
    await l('[data-trp=empty]').waitFor();
    assert.doesNotMatch(await l('#vp-directory').innerText(),/全店原始行数/);
    await vp('back-to-list').click();
    await l('[data-focus-product=matrix]:visible').click();
    const row=l('.mx-child[data-asin="'+child+'"]');
    await row.waitFor();
    assert.equal(await l('#editCategories:visible').count(),0);
    await row.getByText('相关广告',{exact:true}).click();await vp('expand-groups').click();
    await vp('timeline').click();
    await l('[data-vp=panel-timeline] [role=alert]').waitFor();
    assert.equal(reads.at(-1).q.include_campaign,'false');
    assert.match(await vp('panel-timeline').innerText(),/试点/);
    assert.equal(await l('[data-vp=tab-hours],[data-vp=tab-daypart],[data-vp=tab-archive-plan]').count(),0);
    await vp('tab-execution').click();await l('[data-vp=panel-execution] [role=alert]').waitFor();
    assert.match(await vp('panel-execution').innerText(),/试点/);
    await vp('tab-mcp-terms').click();await l('[data-vp=panel-mcp-terms] [role=alert]').waitFor();
    assert.match(await vp('panel-mcp-terms').innerText(),/试点/);
    await vp('close').click();await vp('product-daily').click();
    await l('[data-vp=promo-report] [role=alert]').waitFor();
    assert.doesNotMatch(await l('main').innerText(),/private|X999999999/);
    await vp('promo-back').click();
    await vp('product-core').click();await vp('edit-core').waitFor();
    assert.match(await vp('core-list').innerText(),/faucet/);
    await vp('edit-core').click();await l('#mxCoreEditor').waitFor();
    emptyCatalog=true;
    const readCount=()=>reads.filter(x=>x.path.endsWith('/product-performance-evidence')).length;
    const before=readCount();
    const direct='view=products&child_asin='+child+'&parent_asin='+parent;
    await visit(direct);await vp('promo-groups').waitFor();
    assert.equal(readCount(),before+1);assert.match(await vp('promo-auto').innerText(),/OpenAPI/);
    assert.match(await vp('promo-report').innerText(),/10 个活动/);
    await vp('promo-groups').click();
    assert.equal(await vp('promo-execution').innerText(),'操作时间轴');
    await vp('promo-execution').click();
    await l('[data-vp=promo-execution-view] [role=alert]').waitFor();
    assert.match(await vp('promo-execution-view').innerText(),/逐日表现选择具体日期/);
    assert.equal(reads.at(-1).q.start_date,start);
    await vp('promo-choose-date').click();
    await vp('promo-day-execution').waitFor();
    assert.equal(reads.at(-1).q.detail_id,'f'.repeat(64));
    assert.equal(reads.at(-1).q.evidence_id,'b'.repeat(64));
    await vp('promo-day-execution').click();
    const exec=k=>l('[data-exec="'+k+'"]:visible');
    await exec('timing-summary').waitFor();
    assert.equal(reads.at(-1).q.start_date,end);
    assert.match(await vp('promo-execution-spend').innerText(),/SP 花费[\s\S]*\$3\.00/);
    assert.match(await exec('timing-summary').innerText(),/日预算 \$25\.00/);
    assert.equal(await exec('event').count(),2);
    await exec('timing-summary').click();
    await exec('timing-observation').locator('summary').click();
    assert.match(await exec('timing-template').innerText(),/测试模板/);
    await exec('level').selectOption('group');
    assert.equal(await exec('timing-summary').count(),0);
    assert.equal(await exec('event').count(),1);
    await exec('level').selectOption('campaign');
    assert.match(await exec('event').innerText(),/活动共享预算/);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    const used=reads.length;
    await vp('promo-back').click();await vp('promo-day-execution').waitFor();
    await vp('promo-back').click();await vp('promo-execution').waitFor();
    await vp('promo-back').click();await vp('promo-groups').waitFor();
    await vp('promo-back').click();await vp('product-daily').waitFor();
    assert.equal(reads.length,used);
    await l('.vp-standard .vp-search input').fill('filter');
    await l('.vp-standard .vp-search button').click();
    await l('.vp-standard .vp-pager').waitFor();
    assert.equal(readCount(),before+3);
    holdCatalog=true;
    await visit(direct);
    const draft=l('.vp-standard .vp-search input');
    await draft.fill('unfinished');
    assert.ok(resume);holdCatalog=false;resume();
    await l('.vp-standard .vp-pager').waitFor();
    assert.equal(await draft.inputValue(),'unfinished');
    assert.equal(readCount(),before+3);emptyCatalog=false;
    item.rank_keywords=[];
    await visit('view=asin-matrix');await row.waitFor();
    await l('.mx-parent .matrix-row-actions').getByText('核心词',{exact:true}).click();
    await vp('edit-core').waitFor();
    assert.match(await vp('core-list').innerText(),/选择子体/);
    assert.equal(await l('#mxCoreEditor').count(),0);
    await vp('back-to-list').click();
    const add=row.getByText('添加核心词',{exact:true});
    await add.click();await l('#mxCoreEditor input').waitFor();
    assert.ok(await l('#mxCoreEditor input').evaluate(x=>x===document.activeElement));
    assert.equal(await l('#vp-directory').count(),0);
    await l('#mxCoreEditor [data-action=cancel]').click();
    assert.ok(await add.evaluate(x=>x===document.activeElement));
    const openEditor=asin=>page.evaluate(([owner,id])=>{
      window.closedEditors??=[];
      return window.PilotV5.openDetail(owner,id,{edit:true,onClose:r=>window.closedEditors.push(r)});
    },[parent,asin]);
    await openEditor(child);await l('#mxCoreEditor input').press('Escape');
    await openEditor(child);await l('#asinDrawer button[onclick="closeAsinDrawer()"]').click();
    await openEditor(foreign);
    assert.deepEqual(await page.evaluate(()=>window.closedEditors),['cancel','close','rejected']);
    assert.equal(await l('#mxCoreEditor').count(),0);
    const wrong=await page.evaluate(id=>window.RuiyiFocus.parents.find(p=>p!==id),parent);
    assert.ok(wrong);
    const countDetail=()=>reads.filter(r=>r.path.endsWith('/detail')).length;
    const beforeWrong=countDetail();
    await visit('view=products&parent_asin='+wrong+'&child_asin='+child+'&core=1');
    await row.waitFor();
    assert.equal(await l('#asinDrawerOverlay:visible,#mxCoreEditor').count(),0);
    assert.equal(await page.evaluate(([p,c])=>new Promise(resolve=>{
      window.PilotV5.openDetail(p,c,{edit:true,onClose:resolve});
    }),[wrong,child]),'rejected');
    assert.equal(countDetail(),beforeWrong);
    await visit('view=products&child_asin='+foreign+'&core=1');await row.waitFor();
    await visit('view=asin-matrix&detail='+foreign);await row.waitFor();
    await visit('view=rules');await row.waitFor();
    await visit('view=sync&panel=annual');await row.waitFor();
    await visit('view=ask');await row.waitFor();
    corrupt=true;await visit('view=asin-matrix');
    await page.waitForLoadState('networkidle');
    assert.equal(await l('.mx-child').count(),0);
    assert.doesNotMatch(await l('main').innerText(),/X999999999/);
    const scoped=reads.filter(r=>r.path.startsWith('/api/v2/ads/'));
    assert.ok(scoped.some(x=>x.path.endsWith('/product-performance-evidence')&&x.q.child_asin===child));
    assert.ok(scoped.some(x=>x.path.endsWith('/product-terms')&&x.q.parent_asin===parent));
    for(const {path,q} of scoped){
      assert.equal(q.ad_type,'SP',path);
      if(/\/(execution-evidence|timeline|mcp-terms)$/.test(path)){
        assert.ok(['88','980'].includes(q.campaign_id));assert.equal(q.group_id||q.ad_group_id,'99');
      }else assert.equal(q.parent_asin,parent,path);
    }
    assert.ok(reads.every(r=>r.method==='GET'&&!JSON.stringify(r).includes(foreign)));
    assert.deepEqual(errors,[]);
  }catch(e){console.error((await l('main').innerText()).slice(-500),reads.at(-1),errors);throw e;}
  finally{await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
"""
