"""Exercise the real V6 product adapter with a minimal DOM and deferred responses."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node.js is required for the V6 adapter test")
class ProductUiTests(unittest.TestCase):
    def _run_ui(self, flow):
        source = (ROOT / "static/v6/products.js").read_text(encoding="utf-8")
        script = r"""
const assert = require("node:assert/strict");
class Element {
  constructor(tag) {
    this.tag = tag;
    this.childNodes = [];
    this.attrs = {};
    this.classList = {add(){},remove(){},toggle(){}};
    this.style = {};
    this.handlers = {};
    this.scrollTop = 0;
  }
  get isConnected(){return this === body || !!this.parent?.isConnected;}
  get firstElementChild(){return this.childNodes[0];}
  get lastElementChild(){return this.childNodes.at(-1);}
  get text(){return this.childNodes.map(x=>x instanceof Element ? x.text : String(x)).join("");}
  get textContent(){return this.text;}
  set textContent(s){this.replaceChildren(s);}
  set innerHTML(s){throw new Error("Ads must not be interpreted as HTML");}
  addEventListener(event, fn){this.handlers[event] = fn;}
  focus(){document.activeElement = this;}
  showModal(){this.open = true;}
  close(){this.open = false;}
  add(){}
  setAttribute(k,v){this.attrs[k] = v;}
  removeAttribute(k){delete this.attrs[k];}
  append(...nodes){
    for (const x of nodes) {
      if (x instanceof Element) x.parent = this;
      this.childNodes.push(x);
    }
  }
  replaceChildren(...nodes){
    for (const x of this.childNodes) if (x instanceof Element) x.parent = null;
    this.childNodes = [];
    this.append(...nodes);
  }
  remove(){
    if (this.parent) this.parent.childNodes = this.parent.childNodes.filter(x=>x!==this);
    this.parent = null;
  }
  find(f) {
    if (f(this)) return this;
    for(const x of this.childNodes) if(x instanceof Element){
      const result = x.find(f);
      if(result) return result;
    }
  }
  querySelector(key){return this.find(x=>x.className?.split(" ").includes(key.slice(1)));}
  closest(key){return this.className?.split(" ").includes(key.slice(1)) ? this : this.parent?.closest(key);}
}
const body = new Element("body"), main = new Element("main");
body.append(main);
const document = {body, documentElement:body, querySelector:key=>key==="main" ? main : null,
    createElement:t=>new Element(t), createElementNS:(_,t)=>new Element(t)};
class Option {}
const handlers = {};
const window = {addEventListener:(k,fn)=>handlers[k]=fn};
const requests = [];
const fetch = (url, options) => new Promise(resolve=>{
  const [path, query] = url.split("?");
  requests.push({path, params:Object.fromEntries(new URLSearchParams(query)),
     signal:options.signal, finish:json=>resolve({ok:true,json:async()=>json})});
});
"""
        scenario = r"""
const step = () => new Promise(resolve=>setImmediate(resolve));
const last = () => requests.at(-1);
async function send(payload){last().finish(payload);await step();}
// Fixture defaults mirror the campaign/group API, independently of the
// request. Override any response field to exercise fail-closed behavior.
async function sendAds(level,payload) {
  const meta={level,category:'ALL',unassigned:false,window:7,ad_type:'ALL',
    timezone:'America/Los_Angeles',currency:'USD',published_at:'2026-12-15T04:00:00-08:00',
    coverage_status:'ALL',metric_scope:'complete',summary_only:level==='campaigns',...payload.meta};
  return send({...payload,meta,coverage:{profiles:[],reports:[],settings:[],...payload.coverage},
    items:payload.items.map(item=>({child_asins:meta.child_asin?[meta.child_asin]:[],
      parent_asins:meta.parent_asin?[meta.parent_asin]:[],...item}))});
}
function click(text){
  const button = body.find(x=>x.tag==="button" && x.text===text && !x.disabled);
  assert.ok(button, text+" missing: "+body.text.slice(-400));
  button.handlers.click();
}
"""
        scenario += "(async()=>{\n" + flow + "\n})().catch(e=>{console.error(e);process.exitCode=1;});"
        result = subprocess.run(["node", "-"], input=script + source + scenario,
                                capture_output=True, timeout=20, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_immutable_queries_and_drilldown(self):
        self._run_ui(r"""
  const date = "2026-12-06";
  const first = {store_id:"demo",stage:"preview",release_id:1,start_date:date,end_date:date,category:"ALL"};
  const meta = {...first,release_id:2};
  const op = window.PilotV6Products;
  let matrix=0;
  window.switchTab=(tab,sub)=>{assert.deepEqual([tab,sub],['adsdata','matrix']);matrix++;};
  op.open(first);
  assert.equal(matrix,1);
  assert.equal(requests.length,0);
  op.open({...first,asin:"B000000000",level:"parent"});
  const stale = last();
  handlers["pilot-v6-context"]({detail:meta});
  assert.ok(stale.signal.aborted);
  assert.equal(last().params.release_id, "2");
  const page = {page:1,page_size:25,total:1};
  const name = "<img src=x onerror=bad()>";
  await send({meta,...page,level:"parent",items:[{title:name,child_count:1,parent_asin:"B000000000",
    values:{amount:"2",spend:"0",ad_sales_amount:"0"},display:{acos:null,tacos:"0",roas:null},
    sources:{acos:"zero_denominator",tacos:"ratio_of_sums",roas:"zero_denominator"}}]});
  stale.finish({meta:first,items:[]});
  await step();
  assert.ok(main.text.includes(name));
  assert.ok(main.text.includes("TACOS0.00%"));
  assert.equal(last().path,"/api/v2/ads/campaigns");
  assert.equal(last().params.summary_only,"true");
  assert.ok(!main.text.includes("商品列表"));
  assert.equal(last().params.parent_asin, "B000000000");
  const ids = {profile_id:"123456789123456789",campaign_id:"900012345678901234",ad_type:"SP"};
  await sendAds('campaigns',{meta:{...meta,parent_asin:"B000000000"},...page,items:[{...ids,name:"campaign",child_asins:[],
    product_coverage:{requested_days:2,available_days:1,empty_days:0},
    metrics:null,observed_metrics:{spend:"1.21",observed_days:1,display:{acos:"12.1",roas:"8.26"}}}],coverage:{}});
  assert.ok(main.text.includes("小计 · 缺 1 天回执"));
  assert.ok(main.text.includes("仅按已取得的记录计算"));
  assert.ok(main.text.includes("12.10%"));
  click("查看广告组");
  assert.equal(last().params.campaign_id, ids.campaign_id);
  const scope = {...ids,ad_group_id:"987654321987654321"};
  await sendAds('groups',{meta:{...meta,...ids,parent_asin:"B000000000"},...page,items:[{...scope,name:"group",links:[],child_asins:[],
    product_coverage:{requested_days:2,available_days:2,empty_days:1},metrics:{spend:"1.21",observed_days:1},
    negative_evidence:[{endpoint_id:53,profile_id:ids.profile_id,variant:"keyword",state:"empty",
      campaign_id:ids.campaign_id,batch_id:"campaign-current"}]}],
    coverage:{settings:[{endpoint_id:53,state:"captured",batch_id:"stale-store"}]}});
  assert.ok(main.text.includes("1 天空回执"));
  click("操作时间轴");
  const timeline = last();
  assert.equal(timeline.params.ad_group_id,scope.ad_group_id);
  assert.equal(timeline.params.parent_asin,undefined);
  click("查看投放设置");
  const details = body.find(x=>x.tag==="dialog").find(x=>x.tag==="details");
  details.open=true;
  details.ontoggle();
  assert.ok(details.text.includes("campaign-current"));
  assert.ok(!details.text.includes("stale-store"));
  click("搜索词表现");
  assert.ok(timeline.signal.aborted);
  assert.equal(last().path,"/api/v2/ads/terms");
  const query = " +A&B   商品  ";
  const source = {...meta,...scope,window:7, ...page,status:"partial",evidence_id:"words"};
  await send({...source,items:[{query,term_id:"exact",observed_metrics:{cost:"4.33"}}]});
  assert.ok(body.text.includes("部分数据"));
  click("逐日表现 →");
  assert.equal(last().params.query,query);
  assert.equal(last().params.evidence_id,undefined);
  const days = {...source,query,term_id:"exact",evidence_id:"daily",items:[{day:date,status:"no_record"}],targets:[]};
  await send(days);
  assert.ok(body.text.includes("无匹配记录"));
  click("12/06");
  assert.equal(last().params.detail_date,date);
  assert.equal(last().params.query,query);
  click("← 返回搜索词");
  assert.equal(last().params.evidence_id,"words");
  click("← 返回商品");
  assert.ok(last().signal.aborted);
  click("← 返回矩阵");
  assert.equal(main.childNodes.length,0);
  for (const [ad_type,report,label] of [["SB","hsaAdGroupReports","SB 广告组报表"],
      ["SD","sdAdGroupReports","SD 广告组报表"],["SP","spProductAdReports","SP 推广商品报表"]]) {
    const selection = {...meta,category:"unclassified",child_asin:"B000000111",unassigned:true};
    op.open({...meta,category:selection.category,asin:selection.child_asin,level:"child",unassigned:true});
    await send({meta:selection,...page,level:"child",items:[{assignment:"unassigned",
      child_asin:selection.child_asin,title:"未归属商品",values:{},display:{}}]});
    await sendAds('campaigns',{meta:selection,...page,items:[{...ids,ad_type,name:"campaign"}]});
    click("查看广告组");
    assert.equal(last().params.unassigned,"true");
    assert.equal(last().params.category,"unclassified");
    assert.equal(last().params.child_asin,selection.child_asin);
    assert.equal(last().params.parent_asin,undefined);
    await sendAds('groups',{meta:{...selection,...ids,ad_type},...page,items:[{...scope,ad_type,name:"group",links:[]}]});
    assert.ok(main.text.includes("没有父体归属的日期"));
    click("操作时间轴");
    click("逐日与广告位");
    assert.equal(last().params.unassigned,undefined);
    assert.equal(last().params.category,undefined);
    await send({...meta,...scope,window:7,ad_type,status:"ready",source:report,
      items:[{day:date,status:"no_record"}],campaign_placements:ad_type==="SD"?[]:[
        {day:date,placement_code:"TOP",creative_type:"COLLECTION",bidding_strategy:"DYNAMIC"},
        {day:date,placement_code:"TOP",creative_type:"VIDEO",bidding_strategy:"DYNAMIC"}]});
    const panel = body.find(x=>x.tag==="dialog");
    assert.ok(panel.text.includes(label));
    assert.equal(panel.text.includes("创意类型"),ad_type==="SB");
    if (ad_type==="SB") {
      assert.ok(panel.text.includes("COLLECTION") && panel.text.includes("VIDEO"));
      assert.ok(!panel.text.includes("DYNAMIC"));
    }
    if (ad_type==="SP") assert.ok(panel.text.includes("DYNAMIC"));
    if (ad_type==="SD") assert.ok(panel.text.includes("暂无可核验的活动广告位报表"));
    op.close();
  }
  op.open({...meta,asin:"B000000000",level:"parent"});
  await send({meta:first,...page,items:[]});
  assert.ok(main.text.includes("停止展示旧数据"));
  op.close();

  // An exact same-day product can have provider ratios even when sales are
  // zero. The list and its advertising detail must use the same evidence.
  const marked = key => body.find(x=>x.attrs["data-vp"]===key);
  const checkProductRates = () => {
    const button = marked("product-ratio-source");
    assert.equal(button.attrs["aria-haspopup"],"dialog");
    assert.ok(button.text.includes("零销售 · 领星直返"));
    const n = requests.length;
    button.handlers.click();
    const basis = marked("product-ratio-basis");
    assert.ok(basis.open && basis.text.includes("预览版 #2") && basis.text.includes(date));
    assert.ok(basis.text.includes("$29.90") && basis.text.includes("1/1 天有记录"));
    for (const [key, field] of [["acos","广告销售额"],["tacos","商品销售额"]]) {
      const text = marked("product-ratio-"+key).text;
      assert.ok(text.includes("100.00%") && text.includes("分母为零，保留领星原值"));
      assert.ok(text.includes("分母为"+field+" $0.00"));
    }
    assert.ok(marked("product-ratio-roas").text.includes("0.00"));
    assert.ok(!marked("product-ratio-roas").text.includes("×"));
    assert.ok(marked("product-ratio-roas").text.includes("分母为广告花费 $29.90"));
    assert.equal(requests.length,n);
  };
  const term = {title:"sample",child_asin:"B000000999",parent_asin:"B000000000",
    basis:"lingxing_day",observed_days:1,expected_days:1,
    values:{amount:"0.00",ad_sales_amount:"0",spend:"29.90",acos:"1",tacos:"1",roas:"0"},
    display:{acos:"100.00",tacos:"100.00",roas:"0.00"},
    sources:{acos:"lingxing",tacos:"lingxing",roas:"lingxing"}};
  op.open({...meta,asin:term.child_asin,level:"child"});
  await send({meta,...page,level:"child",items:[term]});
  checkProductRates();
  marked("product-ratio-close").handlers.click();
  assert.equal(marked("product-ratio-basis"),undefined);
  await sendAds('campaigns',{meta:{...meta,parent_asin:term.parent_asin,child_asin:term.child_asin},...page,total:0,items:[],coverage:{}});
  assert.ok(main.text.includes("ACOS100.00%") && main.text.includes("TACOS100.00%"));
  checkProductRates();
  handlers["pilot-v6-context"]({detail:first});
  assert.equal(marked("product-ratio-basis"),undefined);
  assert.equal(last().params.release_id,"1");
  assert.equal(last().params.child_asin,term.child_asin);
  op.open({...first,asin:term.parent_asin,level:"parent"});
  await send({meta:first,...page,level:"parent",items:[{title:"rollup",parent_asin:term.parent_asin,
    values:{amount:"0",ad_sales_amount:"0",spend:"29.90"},display:{acos:null,tacos:null,roas:"0"},
    sources:{acos:"zero_denominator",tacos:"zero_denominator",roas:"ratio_of_sums"}}]});
  assert.ok(main.text.includes("TACOS—") && main.text.includes("ROAS0.00") && !main.text.includes("0.00×"));
  assert.ok(!main.text.includes("领星直返") && !main.text.includes("100.00%"));
  marked("product-ratio-source").handlers.click();
  assert.ok(marked("product-ratio-basis").text.includes("预览版 #1"));
  assert.ok(marked("product-ratio-acos").text.includes("分母为零"));
  assert.ok(marked("product-ratio-roas").text.includes("广告销售额 ÷ 广告花费"));
  marked("product-ratio-basis").oncancel({preventDefault(){}});
  assert.equal(marked("product-ratio-basis"),undefined);

  const period = {...meta,start_date:"2026-11-30"};
  op.open({...period,asin:term.child_asin,level:"child"});
  await send({meta:period,...page,level:"child",items:[{...term,basis:"lingxing_period",
    observed_days:7,expected_days:7,reference_batch:"checked-period-batch",
    values:{spend:"1.230001",amount:"10",ad_sales_amount:"0",acos:"1",tacos:"0.123",roas:"0"},
    display:{acos:"100",tacos:"12.30",roas:"0"}}]});
  assert.ok(marked("product-ratio-source").text.includes("零分母 · 领星直返"));
  marked("product-ratio-source").handlers.click();
  assert.ok(marked("product-ratio-basis").text.includes("checked-period-batch"));
  assert.ok(marked("product-ratio-basis").text.includes("$1.230001"));
  assert.ok(marked("product-ratio-tacos").text.includes("12.30%"));
  assert.ok(!marked("product-ratio-tacos").text.includes("分母为零"));
  op.close();
  op.open({...period,asin:term.child_asin,level:"child"});
  await send({meta:period,...page,level:"child",items:[{title:"partial",child_asin:term.child_asin,
    observed_days:2,expected_days:7,values:{amount:"-1",spend:"0",ad_sales_amount:null},
    display:{acos:"99.99",tacos:null,roas:null},sources:{tacos:"negative_denominator",roas:"not_returned"}}]});
  assert.ok(marked("product-ratio-source").text.includes("小计 · 2/7 天有记录"));
  assert.ok(!main.text.includes("99.99%"));
  marked("product-ratio-source").handlers.click();
  assert.ok(marked("product-ratio-acos").text.includes("来源待核"));
  assert.ok(marked("product-ratio-tacos").text.includes("分母为负"));
  assert.ok(marked("product-ratio-roas").text.includes("未返回"));
  assert.ok(marked("product-ratio-basis").text.includes("其余日期未补零"));
  op.close();
""")

    def test_intraday_terms_split_receipt_grade_from_period(self):
        self._run_ui(r"""
  const day='2026-12-11',ad_type='SP';
  const ctx={store_id:'demo',stage:'preview',release_id:1,start_date:day,end_date:day,category:'ALL'};
  const parent_asin='B000000000', campaign={profile_id:'22',campaign_id:'33',ad_type};
  const scope={...campaign,ad_group_id:'44'},page={page:1,page_size:25,total:1};
  const base={...ctx,...scope,window:7,...page,status:'partial',evidence_id:'group',intraday_days:1,
    published_at:day+'T11:00:00-08:00'};
  window.PilotV6Products.open({...ctx,asin:parent_asin,level:'parent'});
  await send({meta:ctx,...page,level:'parent',items:[{parent_asin,title:'trial',values:{},display:{}}]});
  await sendAds('campaigns',{meta:{...ctx,parent_asin},...page,items:[{...campaign,name:'campaign'}]});
  click('查看广告组');
  await sendAds('groups',{meta:{...ctx,parent_asin,...campaign},...page,items:[{...scope,name:'group'}]});
  const packet=(kind,rows)=>{
    const state=kind==='ready'?'captured':'empty';
    const evidence=['keyword','target'].map((variant,i)=>kind==='partial'&&i?{day,variant,state:'missing'}:
      {day,variant,state,reason:'intraday_as_of_release'});
    return {...base,intraday_empty_days:Number(kind==='empty'),evidence,total:rows.length,items:rows,
      coverage:[{day,status:'partial',required:2,available:kind==='partial'?1:2,receipt_status:kind,intraday:true}]};
  };
  const panel=()=>body.find(x=>x.tag==='dialog').text;
  for(const [grade,message] of [['empty','盘中空回执'],['ready','盘中无匹配'],['partial','盘中已收 1 / 2 类回执']]){
    click('看搜索词');
    await send(packet(grade,[]));
    assert.ok(panel().includes(message),panel());
    assert.doesNotMatch(panel(),/\$0\.00/);
    if(grade!=='empty')assert.doesNotMatch(panel(),/本次搜索词报表为空/);
    click('← 返回商品');
  }
  click('看搜索词');
  const term={query:'test',term_id:'literal',last_observed:day,observed_days:1,intraday:true,
    target_count:1,metrics:null,observed_metrics:{cost:'5.04'}};
  await send(packet('ready',[term]));
  assert.match(panel(),/盘中小计/);assert.match(panel(),/\$5.04/);
  click('逐日表现 →');
  await send({...packet('ready',[{day,status:'ready',intraday:true,metrics:{cost:'5.04'}}]),
    query:term.query,term_id:term.term_id,targets:[]});
  assert.match(panel(),/盘中小计/);assert.match(panel(),/\$5.04/);
  click('← 返回搜索词');
  await send(packet('ready',[{...term,metrics:term.observed_metrics}]));
  assert.match(panel(),/盘中回执与所选日期不一致/);
""")

    def test_product_uses_only_scoped_reports_and_role_checked_editor(self):
        self._run_ui(r"""
  const day="2026-12-13", id="B000000099", parent="B000000001";
  const meta={store_id:"demo",stage:"preview",release_id:41,start_date:day,end_date:day,category:"shower"};
  const page={page:1,page_size:25,total:1};
  const item={child_asin:id,parent_asin:parent,assignment:"assigned",title:"first",seller_skus:["A"]};
  const marked=k=>body.find(x=>x.attrs["data-vp"]===k);
  const answers=[];
  window.PilotTermReport={mount:(panel,opts,initial)=>{
    answers.push(opts);
    return opts.request('ads/product-terms',{...initial,page:1,page_size:25}).catch(()=>{});
  }};
  let edit;
  window.PilotV5={openDetail:(...args)=>edit=args};
  const op=window.PilotV6Products;
  main.scrollTop=860;
  op.open({...meta,level:"child",asin:id,boundParent:parent,tab:"terms",canOperate:true});
  assert.equal(requests.length,1);
  assert.equal(last().params.parent_asin,parent);
  assert.equal(last().params.child_asin,id);
  await send({meta,...page,level:"child",items:[item]});
  assert.equal(last().path,"/api/v2/ads/product-terms");
  assert.equal(requests.length,2);
  assert.equal(last().params.parent_asin,parent);
  assert.equal(last().params.child_asin,id);
  assert.equal(last().params.category,"shower");
  assert.equal(last().params.ad_type,"SP");
  assert(!main.text.includes("商品列表"));
  const head=main.find(x=>x.className==="vp-card vp-product-top");
  const sections=head.find(x=>x.className==="vp-sections");
  assert.deepEqual(sections.childNodes.map(x=>x.text),["广告活动","搜索词分析","核心词管理"]);
  assert.equal(marked("product-terms").attrs["aria-pressed"],"true");
  const raw=" SHADE  Original ";
  answers[0].join({child_asins:[id],shared:true,query:raw});
  assert.equal(edit,undefined);
  marked("pick-child").handlers.click();
  assert.deepEqual(edit,[parent,id,{edit:true,keyword:raw}]);
  click("核心词管理");
  assert.equal(last().path,"/api/v1/asins/"+id+"/detail");
  const record={status:"ready",store_id:"demo",release_id:41,release_stage:"preview",
     sales_start_date:day,sales_end_date:day,profile:{child_asin:id,rank_keywords:["test"]}};
  await send(record);
  assert.ok(marked("core-list").text.includes("暂无排名快照"));
  click("维护此款核心词");
  assert.deepEqual(edit,[parent,id,{edit:true,keyword:""}]);
  handlers["pilot-core-saved"]({detail:{asin:id}});
  await send({...record,profile:{child_asin:id,rank_keywords:["test2"]}});
  assert.ok(marked("core-list").text.includes("test2"));
  click("广告活动");
  assert.equal(last().params.summary_only,"true");
  const state=main.find(x=>x.attrs["aria-label"]==="状态");
  state.value="PAUSED";state.onchange();
  assert.equal(last().params.state,"PAUSED");
  assert.equal(last().params.parent_asin,parent);
  const n=requests.length;
  main.scrollTop=190;
  click("搜索词分析");click("广告活动");
  assert.equal(requests.length,n);
  assert.equal(main.scrollTop,190);
  click("← 返回矩阵");
  assert.equal(main.scrollTop,860);
  assert.equal(main.childNodes.length,0);
  op.open({...meta,level:"parent",asin:parent,tab:"core",canOperate:false});
  await send({meta,...page,level:"parent",items:[{parent_asin:parent,child_count:1}]});
  assert.equal(last().params.parent_asin,parent);
  await send({meta,...page,level:"child",items:[item]});
  click("查看核心词");
  assert.deepEqual(edit,[parent,id,{edit:false,keyword:""}]);
  click("搜索词分析");
  assert.equal(answers.at(-1).join,null);
  op.close();
  op.open({...meta,level:"child",asin:id,boundParent:parent,tab:"terms"});
  await send({meta,...page,level:"child",items:[{...item,parent_asin:"B000000002"}]});
  assert.ok(main.text.includes("归属与目标商品不同"));
  op.close();
""")

    def test_clicking_a_pinned_row_skips_identity_lookup_and_validates_ads_scope(self):
        self._run_ui(r"""
  const day='2026-12-13',id='B000000099',parent='B000000001';
  const meta={store_id:'demo',stage:'preview',release_id:41,start_date:day,end_date:day,category:'shower'};
  const matrixPin={start:day,end:day,release:41,store:'demo',stage:'preview',category:'shower'};
  const matrixItem={child_asin:id,parent_asins:[parent],title:'黒',seller_skus:['OLD-1'],
    advertising:{total_sales:'50.00',spend:'2.30',ad_sales:'10.00',ad_clicks:3,
      acos_pct:'23.0000',tacos_pct:'4.6000',roas:'4.3500',
      ratio_sources:{acos:'lingxing',tacos:'lingxing',roas:'lingxing'},
      observed_days:1,expected_days:1}};
  const ctx={...meta,level:'child',asin:id,boundParent:parent,matrixPin,matrixItem,tab:'campaigns'};
  const op=window.PilotV6Products;
  const marked=k=>body.find(x=>x.attrs["data-vp"]===k);
  op.open(ctx);
  assert.equal(requests.length,1);assert.equal(last().path,'/api/v2/ads/campaigns');
  assert.equal(last().params.child_asin,id);assert.equal(last().params.parent_asin,parent);
  assert.ok(main.text.includes('23.00%') && main.text.includes('ROAS4.35'));
  await sendAds('campaigns',{meta:{...meta,child_asin:id,parent_asin:'B000000002'},total:0,page:1,page_size:25,items:[]});
  assert.ok(main.text.includes('归属或品类与所选范围不一致'));
  click('高级筛选');
  const form=body.find(x=>x.tag==='form'&&x.className==='vp-filter-grid');
  const field=caption=>form.find(x=>x.attrs["aria-label"]===caption);
  field('广告花费（USD）下限').value='12.34';
  field('广告花费（USD）上限').value='10';
  field('广告订单上限').value='0';
  form.onsubmit({preventDefault(){}});
  assert.ok(form.text.includes('下限不能高于上限'));
  field('广告花费（USD）上限').value='100';
  form.find(x=>x.type==='checkbox').checked=true;
  form.onsubmit({preventDefault(){}});
  assert.equal(last().params.spend_min,'12.34');assert.equal(last().params.orders_max,'0');
  assert.equal(last().params.metric_scope,'observed');assert.equal(last().params.child_asin,id);
  op.open({...ctx,release_id:42});
  assert.equal(last().path,'/api/v2/products');assert.equal(last().params.release_id,'42');
  assert.equal(marked('product-campaigns'),undefined);op.close();
""")

    def test_daily_search_word_changes_operations_and_return(self):
        self._run_ui(r"""
  const op = window.PilotV6Products;
  const [start, previous, chosen, end] = ["03","04","05","06"].map(x=>"2026-12-"+x);
  const meta = {store_id:"demo",stage:"preview",release_id:41,start_date:start,end_date:end,category:"ALL"};
  const scope = {profile_id:"9007199254740993",campaign_id:"9007199254740995",
    ad_group_id:"9007199254740997",ad_type:"SP"};
  const other = {...scope,ad_group_id:"9007199254740998"};
  const query = " +A&B   <原词> %_  ";
  const page = {page:1,page_size:25,total:1};
  const panel = () => body.find(x=>x.tag==="dialog" && x.open);
  const marked = key => panel().find(x=>x.attrs["data-vp"]===key);
  const select = label => panel().find(x=>x.tag==="select" && x.attrs["aria-label"]===label);
  const press = key => {
    const button = marked(key);
    assert.ok(button,key+" missing: "+panel().text.slice(-300));
    button.handlers.click();
  };
  const escape = () => {
    let prevented = false;
    panel().oncancel({preventDefault(){prevented=true;}});
    assert.ok(prevented);
  };
  function check(path,day,extra={}) {
    const {params:p} = last();
    assert.equal(last().path,"/api/v2/ads/"+path);
    for (const [key,value] of Object.entries({...scope,store_id:meta.store_id,release_id:"41",
      start_date:day||start,end_date:day||end,...extra})) assert.equal(p[key],value,key);
    for (const k of ["parent_asin","child_asin","category"]) assert.equal(p[k],undefined);
    if (path==="daypart" || path==="timeline") {
      for (const k of ["target_type","query","detail_date","search"]) assert.equal(p[k],undefined);
    }
  }
  const base = {...meta,...scope,window:14,status:"ready"};
  const a = {cost:"2",sales:"8",cpc:"0.5",clicks:4,impressions:27,orders:2,units:3,
    display:{acos:"25.00",roas:"4.00"}};
  const b = {cost:"3.60",sales:"9",cpc:"0.6",clicks:6,impressions:21,orders:1,units:4,
    display:{acos:"40.00",roas:"2.50"}};
  const c = {...b,sales:"0",orders:0,units:0,display:{acos:null,roas:"0.00"}};
  const term = {query,term_id:"literal",target_count:1,observed_days:4,observed_metrics:{cost:"11.20"}};
  const terms = {...base,...page,status:"partial",evidence_id:"words",items:[term]};
  const items = [{day:start,status:"partial",observed_metrics:a},
    {day:previous,status:"ready",metrics:a},{day:chosen,status:"ready",metrics:b},
    {day:end,status:"ready",metrics:c}];
  const change = {impressions:-6,clicks:2,orders:-1,units:1,cost:"1.60",sales:"1.00",cpc:"0.10",
    acos_pp:"15",roas:"-1.50"};
  const history = {first_observed:start,first_observed_status:"partial",observed_days:4,comparable_days:2,
    items:items.map(({day,status},i)=>({day,status,observed:true,first_observed:i===0,
      previous_day:items[i-1]?.day,comparable:i>=2,reason:["current_partial","previous_partial",null,null][i],
      deltas:i<2 ? {} : i===2 ? change : {impressions:0,clicks:0,cost:"0",cpc:"0",orders:-1,units:-4,
        sales:"-9",acos_pp:null,roas:"-2.50"}, unavailable:i===3?{acos_pp:"current_zero_sales"}:{}}))};
  const daily = day => ({...base,...page,query,term_id:term.term_id,status:"partial",items,history,
    detail_date:day,evidence_id:"detail-"+(day||"all"),targets:[{day:day||end,target_text:"matched keyword",
      target_id:"555",match_type:"EXACT",metrics:items.find(x=>x.day===(day||end)).metrics}]});
  const metric = label => {
    const tr = marked("daily-review").find(x=>x.tag==="tr" && x.firstElementChild.text===label);
    assert.ok(tr,label+" missing: "+panel().text.slice(-500));
    return tr.childNodes.slice(1).map(x=>x.text);
  };
  const parent_asin="B000000001", campaign={campaign_id:scope.campaign_id,profile_id:scope.profile_id,ad_type:"SP"};
  op.open({...meta,asin:parent_asin,level:"parent"});
  await send({meta,...page,level:"parent",items:[{parent_asin,title:"parent",values:{},display:{}}]});
  await sendAds('campaigns',{meta:{...meta,parent_asin},...page,items:[{...campaign,name:"campaign"}]});
  click("查看广告组");
  await sendAds('groups',{meta:{...meta,parent_asin,...campaign},...page,total:2,items:[{...scope,name:"selected"},{...other,name:"unrelated"}]});
  click("看搜索词");
  check("terms",null,{window:"7"});
  await send({...terms,window:7});
  assert.ok(select("本页关联广告组"));
  select("投放类型").value="keyword";
  select("投放类型").onchange();
  check("terms",null,{target_type:"keyword"});
  await send({...terms,window:7});
  press("window-14");
  check("terms",null,{target_type:"keyword",window:"14"});
  await send(terms);
  press("term-days");
  const exact = {query,window:"14",target_type:"keyword"};
  check("term-days",null,{...exact,detail_date:undefined,evidence_id:undefined});
  await send(daily(null));
  assert.ok(marked("daily-review").text.includes("区间首次观察 12/03 · 部分回执"));
  assert.ok(marked("daily-review").text.includes("2 个日期可与前一日比较"));
  assert.ok(panel().text.includes(query));
  assert.equal(select("本页关联广告组"),undefined);
  const chart = panel().querySelector(".vp-chart");
  chart.find(x=>x.tag==="button" && x.text==="ACOS").handlers.click();
  const dot = day => panel().find(x=>x.tag==="circle" && x.attrs["aria-label"].startsWith(day+" ACOS"));
  assert.equal(dot(start),undefined);
  assert.equal(dot(end),undefined);
  dot(chosen).onkeydown({key:"Enter",preventDefault(){}});
  check("term-days",null,{...exact,detail_date:chosen,evidence_id:undefined});
  await send({...daily(chosen),term_id:"different-term"});
  assert.ok(panel().text.includes("广告组或原词回执不一致"));
  assert.equal(marked("daily-review"),undefined);
  click("重试");
  await send(daily(chosen));
  assert.deepEqual(metric("ACOS"),["25.00%","40.00%","+15.00 个百分点"]);
  assert.deepEqual(metric("ROAS"),["4.00","2.50","−1.50"]);
  assert.deepEqual(metric("实际 CPC"),["$0.50","$0.60","+$0.10"]);
  assert.deepEqual(metric("花费"),["$2.00","$3.60","+$1.60"]);
  press("word-next");
  check("term-days",null,{...exact,detail_date:end});
  await send(daily(end));
  assert.deepEqual(metric("ACOS"),["40.00%","—","— · 当日广告销售额为零"]);
  assert.equal(metric("花费")[2],"持平");
  press("word-prev");
  await send(daily(chosen));
  press("word-prev");
  await send(daily(previous));
  assert.ok(marked("daily-review").text.includes("前日部分回执"));
  assert.equal(metric("花费")[2],"— · 前日部分回执");
  press("word-next");
  await send(daily(chosen));
  panel().querySelector(".vp-body").scrollTop=231;

  const event = {day:chosen,occurred_at:chosen+"T08:15:07-08:00",object_name:"selected keyword",
    action_type:"NEGATIVE_ADD",negative_match_type:"negativeExact",object_id:"555",
    object_type:"NEGATIVE_KEYWORD",execution_source:"MANUAL",batch_id:"operation-receipt",
    event_id:"event-1",page_no:1,row_no:3,field_no:1};
  const stats = {available:1,required:1,status:"ready",observed_events:0,categories:{}};
  const reviewed = {day:chosen,status:"partial",available:6,required:7,campaign:stats,
    group:{...stats,status:"partial",available:5,required:6,missing_variants:["targets"],observed_events:1,
      negative_adds:1,categories:{negative:{observed_events:1,fields:0,action_first:event}}}};
  const one = {...base,start_date:chosen,end_date:chosen};
  const review = {...one,status:"partial",evidence_id:"review-day",items:[reviewed]};
  const log = {...one,...page,evidence_id:"log-day",items:[event]};
  const assertReturn = async () => {
    check("term-days",null,{...exact,detail_date:chosen,evidence_id:"detail-"+chosen});
    await send(daily(chosen));
    assert.ok(panel().text.includes(query));
    assert.ok(marked("daily-review").text.includes(chosen));
    assert.equal(panel().querySelector(".vp-body").scrollTop,231);
    assert.equal(dot(chosen).attrs.r,6);
    assert.equal(metric("ACOS")[2],"+15.00 个百分点");
  };
  press("word-operations");
  check("daypart",chosen,{window:"14",evidence_id:undefined,page:undefined});
  assert.equal(select("本页关联广告组"),undefined);
  assert.equal(marked("tab-terms"),undefined);
  await send(review);
  assert.ok(panel().text.includes(query) && panel().text.includes("不推断操作对该词的影响"));
  assert.ok(marked("panel-daypart").text.includes("已取得 6 / 7 类日志"));
  assert.ok(marked("panel-daypart").text.includes("精准否定"));
  assert.ok(marked("panel-daypart").text.includes("待核　商品投放"));
  click("查看当日同类日志");
  check("timeline",chosen,{include_campaign:"true",include_configuration:"true",action_type:"NEGATIVE_ADD",evidence_id:undefined});
  await send({...log,keyword_configuration:{state:'captured',received_at:end+'T00:02:03-08:00'},
    items:[{...event, negative_match_type:null,configuration_evidence:{status:"matched",match_type:"negativePhrase",
      relative_to_event:"after",observed_at:end+"T00:01:02-08:00",state:"enabled",batch_id:"basis",page_no:4,row_no:7}},
      {...event, configuration_evidence:{status:"not_found"}},
      {...event,negative_match_type:'EXACT',configuration_evidence:{status:'matched',match_type:'PHRASE',
        relative_to_event:'before',observed_at:end+'T00:01:02-08:00',state:'enabled',batch_id:'other',page_no:2,row_no:4}}]});
  assert.ok(panel().text.includes('日志 · 原值 EXACT · 否定方式待核'));
  assert.ok(panel().text.includes('操作前快照 · 原值 PHRASE · 否定方式待核'));
  assert.ok(panel().text.includes("日志 · 类型待核"));
  assert.ok(panel().text.includes("操作后快照 · 词组否定"));
  assert.ok(panel().text.includes("日志 · 精准否定"));
  assert.ok(panel().text.includes("快照未见此对象"));
  assert.ok(panel().text.includes("00:01:02") && panel().text.includes("basis"));
  assert.ok(panel().text.includes("仅本日") && panel().text.includes("operation-receipt"));
  assert.equal(marked("drawer-back").text,"← 返回复盘");
  escape();
  check("daypart",chosen,{evidence_id:"review-day"});
  await send(review);
  assert.equal(marked("drawer-back").text,"← 返回原词");
  let stopped=0;
  panel().onkeydown({key:"Escape",repeat:true,preventDefault(){stopped++},stopPropagation(){stopped++}});
  assert.equal(stopped,2);
  assert.equal(marked("drawer-back").text,"← 返回原词");
  panel().onkeydown({key:"Escape",repeat:false,preventDefault(){stopped++},stopPropagation(){stopped++}});
  assert.equal(stopped,4);
  await assertReturn();
  press("word-operations");
  await send({...review,...other});
  assert.ok(panel().text.includes("广告组或原词回执不一致"));
  assert.ok(!panel().text.includes("operation-receipt"));
  click("← 返回原词");
  await assertReturn();
  // A direct switch to the timeline is still pinned to the word's day.
  // Simulate an old response arriving even after its request was aborted.
  press("word-operations");
  await send(review);
  press("tab-timeline");
  check("timeline",chosen,{include_campaign:"true",action_type:undefined,evidence_id:undefined});
  const late = last();
  click("← 返回原词");
  assert.ok(late.signal.aborted);
  await assertReturn();
  late.finish(log);
  await step();
  assert.ok(!panel().text.includes("operation-receipt") && panel().text.includes(query));
  assert.equal(metric("ACOS")[2],"+15.00 个百分点");
  click("← 返回搜索词");
  check("terms",null,{window:"14",target_type:"keyword",evidence_id:"words"});
  await send(terms);
  assert.equal(document.activeElement.text,query);

  // From the full range, a day-specific event list must return to the same
  // selected review day; the normal timeline tab must restore the full range.
  press("tab-daypart");
  check("daypart",null,{evidence_id:undefined});
  const all = {...base,status:"partial",evidence_id:"review-all",
    items:items.map(({day})=>day===chosen ? reviewed :
      {day,status:"ready",available:7,required:7,group:stats,campaign:stats})};
  await send(all);
  const pick = day => panel().find(x=>x.tag==="button" && x.attrs["aria-label"]?.startsWith(day+" · "));
  pick(previous).handlers.click();
  press("review-events");
  check("timeline",previous,{action_type:undefined,include_campaign:"true"});
  await send({...base,...page,start_date:previous,end_date:previous,total:0,items:[],evidence_id:"previous"});
  press("go-review");
  check("daypart",null,{evidence_id:"review-all"});
  await send(all);
  assert.equal(pick(previous).attrs["aria-pressed"],"true");
  press("tab-timeline");
  check("timeline",null,{action_type:undefined,evidence_id:undefined});
  const bid={...event,action_type:"BID_CHANGE",context_note:"changed",object_type:"KEYWORD",field_changed:"BID_AMOUNT",after_value:"0.60"};
  await send({...base,...page,items:[event,{...bid,before_value:"null"},{...bid,before_value:""},
    {...bid,before_value:"0.600"},{...bid,before_value:"0.00"},
    {...bid,before_value:"10%",after_value:"10.0%",action_type:"PLACEMENT_ADJUST"}],evidence_id:"log-all"});
  assert.equal(panel().text.split("原出价未返回").length-1,2);
  assert.equal(panel().text.split("未确认变动").length-1,2);
  assert.ok(panel().text.includes("全部日期") && !panel().text.includes(query));
  assert.ok(select("本页关联广告组"));
  const apply=(name,value)=>{const control=select(name);control.value=value;control.onchange();};
  apply('操作类型','PLACEMENT_BEFORE_ONLY');
  check('timeline',null,{placement_before:'true',action_type:undefined,include_campaign:'true',include_configuration:undefined});
  const old=(value,index)=>({code:'PLACEMENT_TOP',occurrence:index,source_index:index,value,
                             code_truncated:false,value_truncated:false});
  const only={...base,...page,evidence_id:'a'.repeat(64),include_campaign:true,placement_before:true,
    record_kind:'placement_before',items:[{event_id:'b'.repeat(64)+':1:22:1',batch_id:'b'.repeat(64),
      level:'campaign',action_type:'PLACEMENT_BEFORE_ONLY',context_note:'before_only',source_kind:'extracted',
      object_id:scope.campaign_id,occurred_at:chosen+'T09:15:21-08:00',day:chosen,execution_source:'MANUAL',
      source_context:{before_only:[old('0',1),old('12.50%',2),old(null,3)],before_only_total:3,
                      initial_fields:[],initial_fields_total:0,truncated:false,oversized:false}}]};
  await send(only);
  assert.ok(marked('placement-originals'),panel().text);
  const receipt=marked('placement-originals').text;
  assert.match(receipt,/搜索结果顶部.*0.*新值未返回/);
  assert.match(receipt,/12\.50%/);assert.match(receipt,/原值未返回/);
  assert.doesNotMatch(receipt,/0%新值未返回.*0%新值未返回|12\.50%%|→/);
  assert.match(panel().text,/1 条来源日志/);
  assert.match(receipt,/提取件/);
  apply('操作层级','group');
  check('timeline',null,{placement_before:'true',include_campaign:'false',evidence_id:undefined});
  await send({...only,include_campaign:false,total:0,items:[]});
  assert.match(panel().text,/没有仅返回原值/);
  apply('操作层级','all');
  await send({...only,items:[{...only.items[0],after_value:'9'}]});
  assert.ok(!marked('placement-originals'));
  op.close();
""")


if __name__ == "__main__":
    unittest.main()
