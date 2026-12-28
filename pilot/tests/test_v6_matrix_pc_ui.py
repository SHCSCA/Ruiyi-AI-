"""Run the PG workbench with a synthetic release in an offline browser.

Requires a local Playwright install and its Chromium headless shell. No
service, user profile, credentials or live store are used by this test.
"""
from datetime import date
from pathlib import Path
from unittest.mock import patch
import shutil
import subprocess
import unittest

import v5_workspace


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


class MatrixPcUi(unittest.TestCase):
    def test_pinned_products_filters_and_keyword_edits(self):
        if not NODE or subprocess.run(
            [NODE, "-e", "require('playwright')"], capture_output=True, timeout=10
        ).returncode:
            self.skipTest("Requires Node.js and Playwright")
        release = dict(first=date(2025, 12, 14), closed_through=date(2026, 12, 13),
                       stage="preview", release_id=79)
        with patch("v6_context.enabled", return_value=True), patch("v6_store.connect"), \
                patch("v6_context.current", return_value=release):
            page = v5_workspace.workbench().body.decode("utf8")
        result = subprocess.run([NODE, "-e", RUN], cwd=ROOT, input=page,
                                encoding="utf-8", timeout=40, capture_output=True)
        if result.returncode == 77:
            self.skipTest("Requires an installed Chromium headless shell")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


RUN = r"""
const {chromium}=require('playwright'),fs=require('fs'),assert=require('node:assert/strict');
const html=fs.readFileSync(0,'utf8');
const owner='P000000001', product='B000000001', store='fixture';
const start='2026-12-07',end='2026-12-13',requests=[],edits=[],errors=[];
const rx={status:'ready',store_id:store,release_id:79,release_stage:'preview',
  sales_start_date:start,sales_end_date:end,assignment_basis:'release_business_day'};
const advertising={total_sales:'876.4200',spend:'158.3700',ad_sales:'503.8200',order_items:12,volume:18,
  ad_orders:8,ad_units:11,ad_clicks:100,cpc:'1.58',ctr_pct:'3.1',roas:'3.18',acos_pct:'31.43',tacos_pct:'18.07',
  ratio_sources:{acos:'lingxing',tacos:'lingxing',roas:'lingxing'},expected_days:7,observed_days:7};
const child={child_asin:product,parent_asins:[owner],profile_revision:1,variant_role:'NORMAL',
  rank_keywords:['waterfall'],title:'Matt Black Single Handle Bathroom Faucet',seller_skus:['F-0491'],advertising,
  assignment_history:[{parent_asin:owner,start_date:start,end_date:end,category:'faucet'}]};
const family={group_key:'parent:'+owner,parent_asin:owner,title:'Single Handle Bathroom Faucet with Pop Up Drain',
  category:'faucet',category_revision:1,child_count:2,seller_skus:['F-0491','F-0493'],children:[],
  advertising:{...advertising,acos_pct:'33.84',roas:'2.96',total_sales:'2190.82',ad_sales:'1531.37',spend:'518.17'}};
let conflict=false,viewer=false,hold=null,editable=true;
const unassignedLookups=[],campaignScopes=[],details=[];
const precise={...advertising,spend:'103.5200',ad_clicks:101,cpc:'1.0250',observed_days:1};
async function respond(route) {
  const r=route.request(),u=new URL(r.url()),p=u.pathname,params=Object.fromEntries(u.searchParams);
  const json=(body,status=200)=>route.fulfill({json:body,status});
  if(u.origin!=='https://offline.invalid')return route.abort();
  if(p==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
  if(/^\/v6-assets\/[\w.-]+\.(js|css)$/.test(p)||/^\/v5-(shell|workbench)\.js$/.test(p)||
    /^\/v5-assets\/workbench-[a-z0-9]+\.css$/.test(p)){
    const file=p.startsWith('/v5-assets')?'v5-vendor/workbench.css':p.slice(1).replace('v6-assets','v6');
    return route.fulfill({body:fs.readFileSync('static/'+file),contentType:p.endsWith('css')?'text/css':'text/javascript'});
  }
  if(p==='/api/v1/stores')return json({data:{stores:[{store_id:store,stage:'preview',release_id:79,categories:['faucet'],
    operating_window:{end_date:end}}]}});
  if(p==='/api/v1/auth/me')return json({data:{user:{role:viewer?'viewer':'operator'}}});
  if(p==='/api/v1/user/preferences/columns')return json({data:{revision:11,
    columns:['sales','vol','tacos','parentAcos','cpc','clicks']}});
  if(p==='/api/v2/products'){
    if(params.start_date==='2026-11-14'){
      unassignedLookups.push(params);
      const partial=params.unassigned==='true';
      return json({meta:{store_id:store,release_id:79,stage:'preview',start:params.start_date,end:params.end_date},
        page:1,page_size:1,total:1,level:'child',items:[{child_asin:product,parent_asin:null,
          title:child.title,assignment:partial?'unassigned':'mixed',expected_days:30,observed_days:partial?1:30,
          values:{spend:partial?'103.5200':'3105.6000',clicks:101},display:{},sources:{}}]});
    }
    errors.push('Repeated product lookup from a pinned matrix row');
    return json({},422);
  }
  if(p==='/api/v2/ads/campaigns'){
    campaignScopes.push(params);
    return json({meta:{...params,store_id:store,release_id:79,stage:'preview',unassigned:params.unassigned==='true',
      level:'campaigns',window:7,category:'ALL',metric_scope:'complete',coverage_status:'ALL',summary_only:true,
      published_at:'2026-12-14T08:00:00-08:00',timezone:'America/Los_Angeles',currency:'USD'},
      items:[],total:0,page:1,page_size:25,coverage:{profiles:[],settings:[],reports:[]}});
  }
  if(p==='/api/v1/ads/parent-matrix'){
    requests.push(params);
    const flat=params.view==='child';
    const summary=params.summary_only==='true';
    if(flat&&params.unassigned==='true'){
      const member={...child,parent_asins:[null],advertising:precise,
        assignment_history:[{parent_asin:null,start_date:end,end_date:end,category:'unclassified'}]};
      return json({...rx,sales_start_date:params.start_date,summary_only:false,page:1,page_size:25,total:1,
        view:'child',parents:[{...family,group_key:'child:'+product,parent_asin:null,child_count:1,children:[member]}]});
    }
    // This endpoint exposes counts. Only the detail endpoint has the actual words.
    const {rank_keywords,...metadata}=child;
    const matrixChild={...metadata,keywords_configured:true,rank_keyword_count:rank_keywords.length};
    const children=summary?[]:flat?[matrixChild]:[matrixChild,{...matrixChild,child_asin:'B000000002',seller_skus:['F-0493']}];
    return json({...rx,summary_only:summary,page:Number(params.page),page_size:Number(params.page_size),
      total:1,view:params.view,parents:[{...family,children}]});
  }
  if(p==='/api/v1/asins/'+product+'/detail'){
    details.push(params);
    return json({...rx,profile:{...child,parent_asin:owner,rank_keyword_count:child.rank_keywords.length},
      profile_editable:editable,advertising,
      xiyou_top5_ranks:{items:[],status:'awaiting_snapshots',refresh_available:false}});
  }
  if(p==='/api/v1/asins/'+product+'/profile'){
    edits.push({payload:r.postDataJSON(),match:r.headers()['if-match'],params});
    if(conflict)return json({status:'version_conflict'},412);
    if(hold)await hold;
    child.profile_revision++;
    child.rank_keywords=r.postDataJSON().rank_keywords;
    return json({status:'saved',profile:{...child}});
  }
  return json({data:{},status:'ready'});
}
(async()=>{
  const path=process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE;
  let browser;
  try{
    browser=await chromium.launch({headless:true,executablePath:path||undefined,args:['--disable-background-networking']});
  }catch(e){
    if(e.message.includes("Executable doesn't exist"))return process.exit(77);
    throw e;
  }
  try{
    const ctx=await browser.newContext({offline:true,locale:'zh-CN',viewport:{width:1440,height:920}});
    const page=await ctx.newPage();
    page.on('pageerror',error=>errors.push(error.message));
    page.setDefaultTimeout(3500);
    await page.route('**/*',respond);
    const l=s=>page.locator(s),click=s=>l(s).click(),text=s=>l(s).innerText();
    const home=async()=>page.goto('https://offline.invalid/workbench?view=asin-matrix&preset=7d');
    await home();
    const row='.mx-child[data-asin="'+product+'"]';
    await l(row).waitFor();
    assert.equal(await l('#adsSubTabBar').isVisible(),false);
    assert.equal(await l('.mx-child').count(),2);
    assert.equal(requests[0].summary_only,'true');
    assert.equal(requests[1].family_key,'parent:'+owner);
    assert.equal(requests[1].release_id,'79');
    assert.match(await text('.mx-parent'),/33.84%/);
    assert.match(await text(row),/31.43%/);
    assert.equal(await text(row+' [data-col=roas]'),'3.18');
    for(const k of ['roas','sales','spend','adSales','tacos'])assert.equal(await l(row+' [data-col='+k+']').isVisible(),true);
    assert.deepEqual(await l(row+' .matrix-row-actions button').allTextContents(),['搜索词','核心词','相关广告']);
    await click('#mxMore');
    await l('[name=spend_min]').fill('10');
    await click('#mxFilterDialog button[type=submit]');
    await l('#subtab-matrix[aria-busy=false]').waitFor();
    await l(row).waitFor();
    assert.equal(requests.at(-1).spend_min,'10');
    await click(row+' .mx-title');
    await l('#manageCoreKeywords').waitFor();
    assert.match(await text('#waterfallList'),/12 单 \/ 18 件/);
    assert.match(await text('#waterfallList'),/8 单 \/ 11 件/);
    assert.match(await text('#drawerKeywordRankBody'),/waterfall/);
    await l('#editTargetAcos').fill('17.5');
    await click('#manageCoreKeywords');
    const input=l('#mxCoreEditor input');
    const add=async word=>{await input.fill(word);await input.press('Enter');};
    await add(' WATERFALL ');
    assert.match(await text('#mxCoreEditor'),/相同/);
    await add('Faucet');
    await click('#mxCoreEditor [data-action=save]');
    await l('#mxCoreEditor').waitFor({state:'detached'});
    assert.equal(edits.length,1);
    assert.deepEqual(edits[0].payload,{rank_keywords:['waterfall','faucet']});
    assert.equal(edits[0].match,'"1"');
    assert.equal(edits[0].params.release_id,'79');
    assert.equal(await l('#editTargetAcos').inputValue(),'17.5');
    assert.match(await text('#drawerKeywordRankBody'),/faucet/);
    assert.match(await text('#drawerKeywordRankBody'),/暂无排名快照/);
    await click('#manageCoreKeywords');
    await add('a');await add('b');await add('c');await add('d');
    assert.match(await text('#mxCoreEditor'),/已满/);
    await l('#mxCoreEditor .mx-delete').first().click();
    conflict=true;
    await click('#mxCoreEditor [data-action=save]');
    await l('#mxCoreEditor [role=alert]:not(:empty)').waitFor();
    assert.match(await text('#mxCoreEditor'),/已有新版本/);
    assert.equal(edits.at(-1).match,'"2"');
    assert.equal(await l('#mxCoreEditor li').count(),5);
    await click('#mxCoreEditor [data-action=cancel]');
    await click('#asinDrawer button[onclick="closeAsinDrawer()"]');
    await click(row+' .matrix-row-actions button:nth-child(2)');
    await l('[data-vp=edit-core]').waitFor();
    assert.match(await text('#vp-directory'),/faucet/);
    assert.deepEqual(await l('#vp-directory .vp-sections button').allTextContents(),['广告活动','搜索词分析','核心词管理']);
    assert.equal(await l('[data-vp=product-core]').getAttribute('aria-pressed'),'true');
    await click('[data-vp=edit-core]');
    await l('#mxCoreEditor').waitFor();
    await input.press('Escape');
    await l('#manageCoreKeywords').press('Escape');
    // Closing an editor during a save still refreshes the underlying tab
    // after the write and the child-level readback have both succeeded.
    conflict=false;
    await click('[data-vp=edit-core]');
    await add('late response');
    let resume;
    hold=new Promise(resolve=>resume=resolve);
    const pending=page.waitForRequest(r=>r.method()==='PATCH');
    await click('#mxCoreEditor [data-action=save]');
    await pending;
    await click('#asinDrawer button[onclick="closeAsinDrawer()"]');
    resume();
    await l('[data-vp=core-list]').getByText('late response').waitFor();
    assert.equal(await l('#mxCoreEditor').count(),0);
    await click('[data-vp=back-to-list]');
    assert.match(await text('#mxChips'),/广告花费/);
    assert.equal(await l('.mx-child').count(),2);
    await page.evaluate(([asin,parent])=>window.PilotV5.openDetail(parent,asin,{edit:true,keyword:'Custom Keyword'}),[product,owner]);
    assert.match(await text('#mxCoreEditor'),/custom keyword/);
    await click('#mxCoreEditor [data-action=cancel]');
    await click('#asinDrawer button[onclick="closeAsinDrawer()"]');
    await click('#mxViews [data-level=child]');
    await l('.mx-flat').waitFor();
    assert.equal(requests.at(-1).view,'child');
    assert.equal(requests.at(-1).summary_only,undefined);
    await page.evaluate(([asin])=>window.PilotV5.openDetail('P000000002',asin,{edit:true,keyword:'other'}),[product]);
    assert.equal(await l('#mxCoreEditor').count(),0);
    await click('#asinDrawer button[onclick="closeAsinDrawer()"]');
    await click('#mxMore');
    await l('#mxFilterDialog [name=unassigned]').check();
    await click('#mxFilterDialog button[type=submit]');
    await l('#subtab-matrix[aria-busy=false]').waitFor();
    assert.equal(await text('.mx-flat [data-col=cpc]'),'$1.02');
    await click('.mx-flat .matrix-row-actions button:nth-child(3)');
    await l('[data-vp=campaign-list] .vp-pager').waitFor();
    assert.equal(campaignScopes.at(-1).unassigned,'true');
    await click('.vp-performance summary');
    assert.equal(await text('[data-vp=cpc]'),'$1.02');
    const next=page.waitForRequest(r=>r.url().includes('/api/v2/ads/campaigns?'));
    await click('#lxDatePresets [data-preset="30d"]');
    const updated=new URL((await next).url()).searchParams;
    assert.equal(unassignedLookups.length,1);
    assert.equal(unassignedLookups[0].unassigned,'true');
    assert.equal(updated.get('unassigned'),'true');
    assert.equal(updated.get('child_asin'),product);
    assert.equal(updated.has('parent_asin'),false);
    assert.equal(updated.get('start_date'),'2026-11-14');
    // A deliberately emptied profile can still be marked as configured.
    // Do not fetch every child's detail to work out the action label.
    child.rank_keywords=[];
    const initial=details.length;
    await home();await l(row).waitFor();
    const core=l(row+' [data-mx-core]'),closed=()=>l('#asinDrawer').waitFor({state:'hidden'});
    assert.equal(details.length,initial);
    assert.equal(await core.textContent(),'添加核心词');
    assert.equal(await text('.mx-parent .matrix-row-actions button:nth-child(2)'),'核心词');
    await core.click();await input.waitFor();
    assert.equal(details.length,initial+1);
    assert.equal(details.at(-1).release_id,'79');
    assert.ok(await input.evaluate(x=>document.activeElement===x));
    assert.equal(await l('#vp-directory').count(),0);
    await input.fill('unsaved word');await input.press('Escape');await closed();
    assert.ok(await core.evaluate(x=>document.activeElement===x));
    assert.equal(edits.length,3);
    assert.equal(await core.textContent(),'添加核心词');
    await core.click();await input.waitFor();
    assert.equal(await input.inputValue(),'');
    const priorRevision=child.profile_revision;
    await input.fill('  Kitchen Faucet  ');
    await click('#mxCoreEditor [data-action=save]');await closed();
    assert.equal(edits.length,4);
    assert.deepEqual(edits.at(-1).payload,{rank_keywords:['kitchen faucet']});
    assert.equal(edits.at(-1).match,'"'+priorRevision+'"');
    assert.equal(await core.textContent(),'核心词');
    assert.equal(await l('.mx-child').count(),2);
    assert.ok(await core.evaluate(x=>document.activeElement===x));
    await core.click();await l('[data-vp=edit-core]').waitFor();
    assert.match(await text('[data-vp=core-list]'),/kitchen faucet/);
    await click('[data-vp=back-to-list]');
    // A newer detail can veto the edit after the list was painted.
    child.rank_keywords=[];editable=false;
    await home();await core.click();await l('#drawerAssignmentHistory').waitFor();
    assert.equal(await l('#mxCoreEditor').count(),0);
    assert.ok(await l('#manageCoreKeywords').isDisabled());
    await click('#asinDrawer button[onclick="closeAsinDrawer()"]');
    editable=true;
    advertising.ad_clicks=0;
    viewer=true;
    await home();
    await l(row).waitFor();
    assert.equal(await core.textContent(),'核心词');
    assert.equal(await text(row+' [data-col=cpc]'),'—');
    await click(row+' .mx-title');
    await l('#drawerAssignmentHistory').waitFor();
    assert.match(await text('#waterfallList'),/实际 CPC\s*—/);
    assert.equal(await l('#manageCoreKeywords').isVisible(),false);
    assert.equal(edits.length,4);
    assert.deepEqual(errors,[]);
  } finally {
    await browser.close();
  }
})().catch(e=>{console.error(e.stack,errors);process.exitCode=1;});
"""
