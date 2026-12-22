"""Exercise the production term drawer against deferred, synthetic API responses."""
import shutil
import unittest

import test_v6_products_ui as ui


START = r"""
  const date="2026-12-06";
  const meta={store_id:"demo",stage:"preview",release_id:21,start_date:date,end_date:date,category:"ALL"};
  const page={page:1,page_size:25,total:1};
  const ids={profile_id:"77123456789123456789",campaign_id:"918",ad_group_id:"77",ad_type:"SP"};
  const query="  +Blue & tap%_ 极 简  ";
  const original={...meta,...ids,...page,status:"ready",window:7,evidence_id:"list"};
  const stats={same_sales:"22.18",same_orders:1,same_units:2,sales:"42.31",orders:2,units:4};
  const alternate={...stats,same_sales:"88.12",same_orders:4,same_units:8};
  const m={cost:"4.33",clicks:2,cpc:"2.165",...stats,windows:{"7":stats,"14":alternate}};
  const word={query,term_id:"current-word",observed_days:1,target_count:2,metrics:m,
      campaign_id:ids.campaign_id,ad_group_id:ids.ad_group_id};
  const other={...word,term_id:"peer-word",campaign_id:"919",ad_group_id:"78"};
  const receipts=[{variant:"keyword",day:date,state:"captured",batch_id:"fixed-1"}];
  const source={...original,evidence:receipts};
  const daily={...source,query,term_id:word.term_id,evidence_id:"detail",items:[
    {day:date,status:"ready",metrics:m}],targets:[
    {day:date,metrics:m,target_text:"test",match_type:"EXACT",target_id:"1",target_type:"keyword"}]};
  const groups={...source,page_size:10,total:2,campaign_id:null,ad_group_id:null,evidence_id:"peers",items:[word,other]};
  const marked=(key,root=body)=>root.find(x=>x.attrs["data-vp"]===key);
  const hit=(key,root)=>marked(key,root).handlers.click();
  const dialog=()=>body.find(x=>x.tag==="dialog");
  const panel=()=>marked("word-groups");
  const op=window.PilotV6Products;
  const parent_asin="B000000000";
  const campaign={profile_id:ids.profile_id,campaign_id:ids.campaign_id,ad_type:ids.ad_type};
  op.open({...meta,asin:parent_asin,level:"parent",tab:"campaigns"});
  assert.equal(last().path,"/api/v2/products");
  assert.equal(last().params.parent_asin,parent_asin);
  await send({meta,...page,level:"parent",items:[{title:"demo",child_count:1,parent_asin,values:{},display:{},sources:{}}]});
  assert.equal(last().path,"/api/v2/ads/campaigns");
  assert.equal(last().params.parent_asin,parent_asin);
  await sendAds('campaigns',{meta:{...meta,parent_asin},...page,items:[{...campaign,name:"campaign"}]});
  click("查看广告组");
  assert.equal(last().path,"/api/v2/ads/groups");
  assert.equal(last().params.parent_asin,parent_asin);
  assert.equal(last().params.campaign_id,ids.campaign_id);
  assert.equal(last().params.profile_id,ids.profile_id);
  await sendAds('groups',{meta:{...meta,parent_asin,...campaign},...page,
              items:[{...ids,name:"group",links:[],child_asins:[],campaign_ref:"first"}],
              campaigns:{first:{budget:{daily_amount:"80",amount:"80"},observed_at:"2026-12-06"}}});
  click("看搜索词");
  assert.equal(last().path,"/api/v2/ads/terms");
  assert.equal(last().params.ad_group_id,ids.ad_group_id);
  assert.equal(last().params.parent_asin,undefined);
  await send({...source,items:[word]});
  const mode=dialog().find(x=>x.attrs['aria-label']==='投放类型');
  mode.value='keyword';mode.onchange();
  assert.equal(last().params.target_type,"keyword");
  await send({...source,items:[word]});
  assert.ok(dialog().text.includes("同品 $22.18"));
  hit("term-days");
  await send(daily);
  assert.ok(dialog().text.includes("日预算 $80.00"));
  assert.equal(marked("word-cross").attrs["aria-expanded"],"false");
  assert.ok(marked("word-same").text.includes("销售额 $22.18"));
  assert.ok(marked("word-same").text.includes("销量 2"));
  assert.equal(last().path,"/api/v2/ads/term-days");
  hit("word-cross");
"""


@unittest.skipUnless(shutil.which("node"),"requires Node.js")
class TermPeerUI(unittest.TestCase):
    _run_ui = ui.ProductUiTests._run_ui

    def test_exact_term_scope_peer_detail_and_return(self):
        self._run_ui(START+r"""
  const args=last().params;
  assert.equal(last().path,"/api/v2/ads/terms");
  assert.equal(args.query,query);
  assert.equal(args.target_type,"keyword");
  assert.equal(args.window,"7");
  assert.equal(args.page,"1");
  for (const k of ["start_date","end_date","release_id","store_id","profile_id","ad_type"])
    assert.equal(args[k],String(source[k]));
  for (const k of ["campaign_id","ad_group_id","search","category","parent_asin","evidence_id","child_asin"])
    assert.equal(args[k],undefined);
  await send(groups);
  assert.ok(panel().text.includes("当前组"));
  assert.ok(panel().text.includes("组 78"));
  assert.ok(panel().text.includes(query));
  assert.equal(marked("word-cross").attrs["aria-expanded"],"true");
  hit("word-peer");
  assert.equal(last().params.ad_group_id,other.ad_group_id);
  assert.equal(last().params.campaign_id,other.campaign_id);
  assert.equal(last().params.query,query);
  assert.equal(last().params.target_type,"keyword");
  assert.equal(last().params.evidence_id,undefined);
  await send({...daily,ad_group_id:other.ad_group_id,campaign_id:other.campaign_id,term_id:other.term_id});
  assert.equal(marked("word-cross"),undefined);
  assert.ok(!dialog().text.includes("日预算 $80.00"));
  hit("drawer-back");
  assert.equal(last().params.evidence_id,"detail");
  await send(daily);
  assert.equal(last().params.evidence_id,"peers");
  await send(groups);
  assert.ok(panel().text.includes("当前组"));
  op.close();
""")

    def test_own_paging_abort_race_and_window_binding(self):
        self._run_ui(START+r"""
  await send({...groups,total:11});
  hit("next",panel());
  assert.equal(last().params.page,"2");
  assert.equal(last().params.evidence_id,"peers");
  assert.equal(last().params.query,query);
  const stale=last();
  hit("word-cross");
  assert.ok(stale.signal.aborted);
  assert.ok(panel().hidden);
  hit("word-cross");
  await send(groups);
  stale.finish({...groups,page:2,items:[{...other,campaign_id:"STALE"}]});
  await step();
  assert.ok(!panel().text.includes("STALE"));
  hit("window-14",dialog());
  assert.equal(last().params.query,query);
  assert.equal(last().params.window,"14");
  await send({...daily,window:14,evidence_id:"newdaily"});
  assert.ok(marked("word-same").text.includes("销售额 $88.12"));
  assert.ok(!marked("word-same").text.includes("销售额 $22.18"));
  hit("word-cross");
  assert.equal(last().params.window,"14");
  assert.equal(last().params.evidence_id,undefined);
  const pending=last();
  op.close();assert.ok(pending.signal.aborted);
""")

    def test_wrong_query_window_group_evidence_or_release_cannot_replace_result(self):
        self._run_ui(START+r"""
  for (const bad of [
    {profile_id:"999"},{ad_type:"SB"},{window:30},{ad_group_id:"88"},{campaign_id:"999"},{release_id:20},
    {evidence:[{...receipts[0],variant:"target"}]},{evidence:[{...receipts[0],batch_id:"later"}]},
    {items:[{...other,query:query.trim()}]},{items:[word,{...word,term_id:"WRONG"}]},
    {items:[{...word,term_id:"WRONG"}]},{page_size:11},{page:2}
  ]){
    await send({...groups,...bad});
    assert.ok(panel().find(x=>x.attrs.role==="alert"));
    assert.equal(marked("word-peer"),undefined);
    hit("word-cross");hit("word-cross");
  }
  await send({...groups,status:"partial",items:[{...other,metrics:null,observed_metrics:{
    ...m,same_orders:0,same_units:null,same_sales:null,windows:{"7":{same_sales:null,same_orders:0,same_units:null}}}}]});
  assert.ok(panel().text.includes("部分数据"));
  assert.ok(panel().text.includes("0 单"));
  assert.ok(!panel().text.includes("$22.18"));
  op.close();
""")
