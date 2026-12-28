"""A real PC drawer over a synthetic store. No account or HTTP server is used."""
import unittest

import test_v6_pc_early_read as early


@unittest.skipUnless(early.NODE, "requires Node")
class GroupKeywordReturn(unittest.TestCase):
    def test_group_terms_resume_after_picker_or_editor_but_not_after_context_change(self):
        early.PcEarlyRead.check_js(self, BROWSER)


BROWSER = r"""
let chromium;
try{({chromium}=require('playwright'));}catch(e){if(e.code==='MODULE_NOT_FOUND')process.exit(77);throw e;}
const marker={enabled:true,release_kind:'focus',label:'四父体试点',scope_id:'a'.repeat(64),
  parents:Array.from({length:4},(_,i)=>'P'+String(i+1).padStart(9,'0')),
  children:Array.from({length:28},(_,i)=>'B'+String(i+1).padStart(9,'0'))};
const parent=marker.parents[0],child=marker.children[0],release=1000000017;
marker.pairs=Object.fromEntries(marker.parents.map((v,i)=>[v,marker.children.slice(7*i,7*i+7)]));
const start='2026-12-07',end='2026-12-13',chosen='2026-12-09',at='2026-12-14T08:03:04-08:00';
const scope=structuredClone(boot.scope);
scope.release_id=release;
Object.assign(scope.stores[0],{release_id:release,business_scope:marker,release_kind:'focus',
  scope_id:marker.scope_id,effective_day:scope.today,legacy_release_id:91,
  product_received_at:scope.today+'T08:01:02-08:00',published_at:at});
const base={store_id:shop,status:'ready',release_id:release,stage:'preview',scope_id:marker.scope_id,focus_active:true,
  timezone:'America/Los_Angeles',currency:'USD',published_at:at};
const goods={parent_asin:parent,child_asin:child};
const campaign={ad_type:'SP',campaign_id:'621',profile_id:'401'};
const term={ad_type:'SP',campaign_id:campaign.campaign_id,group_id:'502',term_id:'b'.repeat(64),
  group_name:'Sample group',campaign_name:'Sample campaign',query:'Example  Shade'};
const advertising={total_sales:'150.00',spend:'7.00',ad_sales:'28.00',ad_clicks:7,
  acos_pct:'25.00',tacos_pct:'4.67',roas:'4.00',observed_days:7,expected_days:7,ratio_sources:{}};
const metrics={basis:'source',impressions:20,clicks:1,cost:'1.00',cpc:'1.00',orders:1,units:1,sales:'4.00',acos:'25',roas:'4'};
let role='operator',shared=true,revision=4,words=[],emptyGroupDay=false;
const errors=[],writes=[],terms=[];
function report(q){
  const days=Array.from({length:7},(_,n)=>'2026-12-'+String(n+7).padStart(2,'0'))
    .filter(d=>d>=q.start_date&&d<=q.end_date);
  const n=days.length;
  const observed=emptyGroupDay?days.slice(1):days;
  const hits=observed.length;
  const product_count=shared?2:1,child_asins=[child];
  const source={...term,product_count,child_asins,shared,match_types:['PHRASE'],first_observed:observed[0],
    last_observed:observed.at(-1),source_rows:hits,observed_days:hits,linked_dates:observed,
    metrics:{...metrics,basis:hits>1?'ratio_of_sums':'source',clicks:hits,cost:String(hits),sales:String(4*hits),
      orders:hits,units:hits,impressions:20*hits}};
  const result={...base,ad_type:'SP',campaign_id:term.campaign_id,group_id:term.group_id,
    product:{...goods,category:'ALL',unassigned:false,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',
      matched_days:n,covered_days:n,available_days:n},
    days:days.map(day=>({day,status:'ready',received_at:at,rows:1,product_status:'captured',product_source:'openapi',
      product_matched:true,product_intraday:false,product_after_release:false,product_observed_at:at})),
    page:1,page_size:+q.page_size,start_date:q.start_date,end_date:q.end_date,search:q.search,
    total:1,has_more:false,expected_days:n,closed_days:n,covered_days:n,intraday_days:0,
    observed_at:at,after_release:false,independent_snapshot:true,source:'lingxing-mcp',
    attribution:'provider_default',targeted_as_of:'2026-12-14T17:15:00.000000+00:00',evidence_id:'a'.repeat(64)};
  if(emptyGroupDay){
    result.status='partial';
    Object.assign(result.product,{openapi_days:n,mcp_days:0,mcp_intraday_days:0,mcp_after_release_days:0,
      group_days:0,term_group_days:1});
    Object.assign(result.days[0],{product_incomplete:true,term_source:'group',term_expected_groups:1,
      term_received_groups:1,term_empty_groups:1,rows:0,status:'empty'});
  }
  if(!q.term_id)return {...result,items:[source]};
  return {...result,term:source,daily_basis:'whole_group',detail_date:q.detail_date,total:n,
    items:days.map(day=>({day,product_count,child_asins,linked:true,product_source:'openapi',status:'ready',
      received_at:at,source_rows:1,metrics})),target_total:1,
    targets:[{target_type:'keyword',target_id:'603',target_text:'Fixture',match_type:'PHRASE',page:1,row:2,metrics}]};
}
async function serve(route){
  const req=route.request(),url=new URL(req.url()),p=url.pathname,q=Object.fromEntries(url.searchParams);
  const reply=(json,status=200)=>route.fulfill({json,status});
  if(url.origin!==origin){errors.push('unexpected address');return route.abort();}
  if(p==='/workbench'){
    const body=html.replace('<head>','<head><script>window.RuiyiFocus='+JSON.stringify(marker)+'</script>')
      .replace('data-v6-release="91"','data-v6-release="'+release+'"')
      .replace(block,JSON.stringify({...boot,scope,user:{...boot.user,role}}));
    return route.fulfill({body,contentType:'text/html'});
  }
  if(files[p])return route.fulfill({body:files[p],contentType:p.endsWith('.js')?'text/javascript':'text/css'});
  if(p.startsWith('/v5-assets/'))return route.fulfill({body:fs.readFileSync('static/v5-vendor/workbench.css'),contentType:'text/css'});
  if(p==='/api/v1/user/preferences/columns')return reply({data:{revision:1,columns:['sales']}});
  const period={...base,release_stage:'preview',sales_start_date:q.start_date,sales_end_date:q.end_date,
    assignment_basis:'release_business_day'};
  const profile={...goods,profile_revision:revision,variant_role:'NORMAL',title:'Fixture child',rank_keywords:words,
    rank_keyword_count:words.length,parent_asins:[parent],seller_skus:['T-1'],advertising,
    assignment_history:[{parent_asin:parent,start_date:q.start_date,end_date:q.end_date,category:'shower'}]};
  if(p===matrix)return reply({...period,view:'parent',total:1,page:1,page_size:+q.page_size,summary_only:true,
    parents:[{parent_asin:parent,group_key:'parent:'+parent,title:'Fixture parent',category:'shower',
      category_revision:1,advertising,child_count:1,seller_skus:['T-1'],children:[profile]}]});
  if(p==='/api/v1/asins/'+child+'/detail')return reply({...period,profile,profile_editable:true,advertising,
    xiyou_top5_ranks:{status:'awaiting_snapshots',refresh_available:false,items:[]}});
  if(p==='/api/v1/asins/'+child+'/profile'){
    const body=req.postDataJSON();
    writes.push([req.method(),req.headers()['if-match'],body,q]);
    words=body.rank_keywords;revision++;
    return reply({status:'saved',store_id:shop,release_id:release,profile:{...profile,profile_revision:revision,rank_keywords:words}});
  }
  const meta={...base,start_date:q.start_date,end_date:q.end_date};
  if(p==='/api/v2/products')return reply({meta,level:'child',total:1,items:[{...goods,title:'Fixture',values:{}}]});
  if(p==='/api/v2/ads/campaigns'||p==='/api/v2/ads/groups'){
    const groups=p.endsWith('/groups');
    return reply({meta:{...meta,...goods,level:groups?'groups':'campaigns',ad_type:'SP',category:'ALL',
      window:7,metric_scope:'complete',coverage_status:'ALL',summary_only:!groups,unassigned:false,...(groups?campaign:{})},
      page:1,page_size:25,total:1,coverage:{profiles:[campaign.profile_id],settings:[],reports:[]},
      items:[{...campaign,name:groups?term.group_name:term.campaign_name,ad_group_id:groups?term.group_id:null,
        parent_asins:[parent],child_asins:[child],links:[]}]});
  }
  if(p==='/api/v2/ads/product-terms'){terms.push(q);return reply(report(q));}
  errors.push(p);return reply({},500);
}
(async()=>{
  let browser;
  try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
    args:['--disable-background-networking','--disable-component-update']});}
  catch(e){if(e.message.includes("Executable doesn't exist"))process.exit(77);throw e;}
  try{
    const ctx=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN',viewport:{width:1420,height:810}});
    const page=await ctx.newPage();
    page.setDefaultTimeout(3500);page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',serve);
    const l=s=>page.locator(s),vp=k=>l('[data-vp="'+k+'"]'),group=l('dialog.vp-drawer'),picker=l('dialog.vp-rate-dialog');
    const tr=k=>group.locator('[data-trp="'+k+'"]');
    const input=l('#mxCoreEditor input'),close=l('#asinDrawer [onclick="closeAsinDrawer()"]');
    const entry=async()=>{
      await page.goto(origin+direct);
      await l('.mx-child .matrix-row-actions').getByText('相关广告').click();
      await vp('expand-groups').click();await vp('terms').click();
      await tr('term').waitFor();
    };
    await entry();
    await tr('search_mode').selectOption('exact');await tr('search').fill(term.query);
    await tr('match_type').selectOption('PHRASE');
    await tr('apply').click();await tr('term').click();
    await tr('selected').waitFor();
    await group.locator('[data-date="'+chosen+'"]').click();
    await group.locator('[data-date="'+chosen+'"][aria-pressed=true]').waitFor();
    await tr('metric').selectOption('clicks');
    const depth=terms.length;
    const join=tr('join');
    await join.focus();
    await page.evaluate(()=>{
      window.original=document.querySelector('dialog.vp-drawer');
      const body=window.original.querySelector('.vp-body');
      body.scrollTop=37;
      window.originalScroll=body.scrollTop;
      window.savedJoin=window.original.querySelector('[data-trp=join]');
    });
    const restored=async()=>{
      await l('dialog.vp-drawer[open]').waitFor();
      assert.equal(await picker.count(),0);
      assert.equal(await input.count(),0);
      assert.equal(await tr('metric').inputValue(),'clicks');
      assert.ok((await tr('selected').innerText()).includes(chosen));
      assert.equal(await tr('search_mode').inputValue(),'exact');
      assert.equal(await tr('match_type').inputValue(),'PHRASE');
      assert.equal(await tr('search').inputValue(),term.query);
      assert.equal(terms.length,depth,'restoring a drawer must not refetch it');
      assert.ok(await page.evaluate(()=>window.original===document.querySelector('dialog.vp-drawer[open]')&&
        document.activeElement===window.savedJoin&&window.original.querySelector('.vp-body').scrollTop===window.originalScroll));
    };
    await join.click();await picker.getByText('取消').click();await restored();
    await join.click();await vp('pick-child').press('Escape');await restored();
    const edit=async()=>{
      await join.click();await vp('pick-child').click();await input.waitFor();
      assert.equal(await group.isVisible(),false);
      assert.equal(await l('#drawerAsinTitle').textContent(),child);
      assert.match(await l('#drawerAsinSub').textContent(),/版本 F-17$/);
    };
    await edit();await l('#mxCoreEditor [data-action=cancel]').click();await restored();
    await edit();await close.click();await restored();
    words=['one','two','three','four','five'];
    await edit();assert.match(await l('#mxCoreEditor [role=alert]').innerText(),/已满/);
    assert.equal(await input.inputValue(),term.query);assert.equal(writes.length,0);
    await input.press('Escape');await restored();
    words=[];await edit();
    await l('#mxCoreEditor [data-action=save]').click();await restored();
    assert.deepEqual(writes,[['PATCH','"4"',{rank_keywords:[term.query.toLowerCase()]},
      {store_id:shop,release_id:String(release),start_date:start,end_date:end}]]);
    await tr('back').click();await tr('term').waitFor();
    assert.equal(await tr('search').inputValue(),term.query);
    await vp('drawer-back').click();await vp('group-list').waitFor();
    words=[];await vp('product-core').click();await vp('edit-core').waitFor();
    assert.equal(await vp('edit-core').innerText(),'添加核心词');
    await vp('edit-core').click();await input.waitFor();
    assert.ok(await input.evaluate(el=>el===document.activeElement));
    await close.click();
    // Non-shared sources do not ask for another ASIN. A source discarded
    // by a period change must not come back on close.
    shared=false;await entry();await tr('join').click();await input.waitFor();
    assert.equal(await picker.count(),0);
    await input.press('Escape');await l('dialog.vp-drawer[open]').waitFor();
    await tr('join').click();await input.waitFor();
    await page.evaluate(d=>window.dispatchEvent(new CustomEvent('pilot-v6-context',
      {detail:{...window.PilotV5.releaseContext(),start_date:d}})),end);
    await close.click();assert.equal(await group.count(),0);
    assert.equal(writes.length,1);
    role='viewer';emptyGroupDay=true;await entry();assert.equal(await tr('join').count(),0);
    const [download]=await Promise.all([page.waitForEvent('download'),tr('export').click()]);
    const chunks=[];for await(const chunk of await download.createReadStream())chunks.push(chunk);
    const lines=Buffer.concat(chunks).toString('utf8').trim().split(/\r?\n/);
    assert.equal(lines.length,2); // no synthetic zero row for the sealed empty date
    assert.match(lines[0],/本组定向原词空回执日期/);
    assert.ok(lines[1].endsWith('"'+start+'"'));
    assert.equal(lines[1].split(',')[13],'"6"');
    await vp('drawer-back').click();await vp('product-core').click();
    await vp('edit-core').waitFor();assert.equal(await vp('edit-core').innerText(),'查看核心词');
    await vp('edit-core').click();await l('#drawerAsinTitle').getByText(child).waitFor();
    assert.equal(await input.count(),0);assert.equal(writes.length,1);
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
"""
