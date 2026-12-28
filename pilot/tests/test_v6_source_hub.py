"""Run the PC source hub's real matcher, operation parser, and navigation in a local Node DOM."""
from pathlib import Path
import shutil
import subprocess
import unittest


ASSETS=Path(__file__).resolve().parents[1]/"static"/"v6"
HEAD=r"""
const assert=require('node:assert/strict');
const window={};
class Node {
  constructor(name){this.name=name;this.nodes=[];this.attrs={};this.value='';this.owner=null;}
  get isConnected(){return this.root||!!this.owner?.isConnected;}
  append(...children){for(const child of children){this.nodes.push(child);if(child instanceof Node)child.owner=this;}}
  replaceChildren(...children){for(const c of this.nodes)if(c instanceof Node)c.owner=null;this.nodes=[];this.append(...children);}
  setAttribute(name,value){this.attrs[name]=String(value);}
  removeAttribute(name){delete this.attrs[name];}
  set textContent(x){this.replaceChildren(x);}
  get textContent(){return this.nodes.map(n=>n instanceof Node?n.textContent:String(n)).join(' ');}
  find(key){if(this.attrs['data-hub']===key)return this;for(const c of this.nodes){if(c instanceof Node){const x=c.find(key);if(x)return x;}}}
}
const document={createElement:n=>new Node(n)};
const root=document.createElement('div');
root.root=true;
const at=k=>root.find(k);
const press=k=>{const el=at(k);assert.ok(el,k+' is absent');assert.ok(!el.disabled);return el.onclick()};
const change=(k,v)=>{const x=at(k);x.value=v;return (x.onchange||x.oninput)()};
const body=()=>at('body').textContent;
const pending=()=>at('body').attrs['aria-busy']==='true';
const a='B000000001',z='B000000002',day='2026-11-28';
const base={store_id:'Store-US',release_id:69,stage:'preview',published_at:'2026-12-14T13:24:00-08:00'};
const metricHead=['日期','ASIN','店铺','国家','父ASIN','MSKU','总销售额','销量','订单数','展示','点击','广告花费','SP广告费',
   'SB广告费','SBV广告费','SD广告费','广告销售额','SP广告销售额','SB广告销售额','SBV广告销售额','SD广告销售额','广告销量',
   '广告订单量','直接成交销售额','自然订单量','ACOS','TACOS','ROAS'];
const metric=(d,id)=>[d,id,'Store-US','美国','P000000001','sku-A','100','3','2','50','5','20','20','0','0','0',
                      '50','50','0','0','0','1','1','50','1','40.00%','20.00%','2.50'];
function archive(kind,rows){
  const dates=rows.slice(1).map(r=>r[0].slice(0,10)).sort();
  return {...base,kind,independent_external:true,imported_after_release:true,
       imported_at:'2026-12-15T02:20:00-08:00',file_sha256:'b'.repeat(64),source_count:1,status:'ready',
       first_day:dates[0],last_day:dates.at(-1),row_count:rows.length-1,
       book:{format:'xlsx',sheet:'sheet1',sheets:['sheet1'],rows,rowNumbers:rows.map((r,i)=>i?i+4:1)}};
}
let perf=archive('performance',[metricHead,metric(day,a),metric(day,z)]);
const logHeader=['操作时间(US时间)','广告组合','广告活动','广告组','操作对象','对象详情','功能来源','类型','操作前的数据','操作后的数据','是否成功'];
const event=(n)=>[day+' 12:01:'+String(n).padStart(2,'0'),'示例','SP-1','','SP 广告活动','示例','分时策略','更新',
                  '每日预算 : 1.00','每日预算 : 9.00','SUCCESS'];
const logs=archive('operations',[logHeader,...Array.from({length:26},(_,i)=>event(i)),
   [day+' 12:15:00','组合','SP-1','组一','SP 广告组否定关键词','<bold>','网页操作','新增','','关键词 : 测试,匹配方式 : 否定精准','SUCCESS'],
   [day+' 03:22:15','组合','SP-2','组二','SP 关键词','词','关键词抢位','更新','竞价 : 广告组默认竞价','竞价 : 0.59','SUCCESS']]);
const dayMetric=id=>({child_asin:id,day,parent_asin:'P000000001',source_page:1,source_row:2,seller_skus:['sku-A'],
   sku_evidence:[{sku:'sku-A',deleted:false,volume:'3'}],zero_denominators:[],
   values:{amount:'100',volume:'3',order_items:'2',impressions:'50',clicks:'5',spend:'20',ads_sp_cost:'20',
     shared_ads_sb_cost:'0',shared_ads_sbv_cost:'0',ads_sd_cost:'0',ad_sales_amount:'50',ads_sp_sales:'50',
     shared_ads_sb_sales:'0',shared_ads_sbv_sales:'0',ads_sd_sales:'0',ads_sales_volume_quantity:'1',
     ad_order_quantity:'1',ad_direct_sales_amount:'50',nature_order_items:'1',acos:'0.4',tacos:'0.2',roas:'2.5'},
   display:{acos:'40.00',tacos:'20.00',roas:'2.50'}});
const head={...base,start_date:day,end_date:day,marketplace:'US',currency:'USD',timezone:'America/Los_Angeles',summary_field:'asin',
  stat_scope:'ALL',is_recently_enum:false,source_kind:'response',evidence_id:'f'.repeat(64),max_positions:1,
  days:[{day,children:2,received_at:'2026-12-01T01:00:00-08:00'}],catalog:[a,z]};
let system=[dayMetric(a),dayMetric(z)];
let template={...base,basis:'independent_snapshot',historical_metrics:false,ad_type:'ALL',campaign_id:null,status:'partial',
    after_release:true,observed_at:'2026-12-14T14:15:01-08:00',report_start:day,report_end:day,reported_campaigns:2,campaign_count:2,
    template_count:1,ad_type_counts:{SP:2,SB:0,SD:0},campaigns_without_template:1,
    items:[{name:'晚间模板',campaign_count:1,ad_types:['SP'],base_value:'20.00',base_values:[{value:'20.00',campaign_count:1}],
      unknown_base_campaigns:0,is_valid:0,conflicting_fields:['start_date']}]};
const calls=[];
function serve(path,args){
  calls.push({path,args});
  if(path==='audit/merchant-archive')return args.kind==='operations'?logs:perf;
  if(path==='audit/merchant-period'){
    if(!args.positions)return head;
    const ids=args.positions.split(',').map(Number);
    return {...head,positions:ids,items:ids.map(i=>system[i]).filter(Boolean)};
  }
  if(path==='ads/timing-evidence')return {...template,ad_type:args.ad_type,campaign_id:args.campaign_id||null};
  throw Error('unexpected route');
}
const mount=(fn=serve,extras={})=>window.PilotSourceHub.mount(root,{
   first:'2026-10-01',last:'2026-12-13',store:base.store_id,release:base.release_id,stage:base.stage,
   request:async(path,args)=>fn(path,args),current:()=>true,...extras
});
const flush=()=>new Promise(resolve=>setImmediate(resolve));
"""


@unittest.skipUnless(shutil.which("node"), "Node.js is required for PC workbench tests")
class SourceHub(unittest.TestCase):
    def js(self,body):
        modules=['source-match.js','source-period.js','source-ops.js','source-hub.js']
        js=HEAD+"\n"+"\n".join((ASSETS/f).read_text(encoding="utf8") for f in modules)
        js+="\n(async()=>{\n"+body+"\n})().catch(error=>{console.error(error);process.exitCode=1});"
        result=subprocess.run(["node","-"],input=js,capture_output=True,encoding="utf8",timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_fetch_date_range_from_pg_before_local_filters(self):
        self.js(r"""
window.PilotExecution={mount:async(target,opts,filter)=>{
   const x=await opts.request('ads/execution-evidence',{});
   target.append(x.status);
}};
await mount((path,args)=>{
  calls.push({path,args});
  return {...base,...args,status:'ready'};
},{initial:'execution'});
assert.deepEqual(calls[0].args,{});
at('log-from').value='2026-02-30';at('log-to').value='2026-03-01';
await press('log-query');assert.equal(calls.length,1);
at('log-from').value='2026-10-31';at('log-to').value='2026-11-02';
await press('log-query');
assert.deepEqual(calls[1].args,{start_date:'2026-10-31',end_date:'2026-11-02'});
assert.equal(calls[1].path,'ads/execution-evidence');
await press('log-reset');assert.deepEqual(calls[2].args,{});
await mount(()=>({...base,start_date:'2026-10-31',end_date:'2026-11-02',status:'ready'}),{initial:'execution'});
assert.ok(body().includes('证据内容与当前版本不一致'));
""")

    def test_real_period_uses_release_catalogue_and_reconciles_all_22_columns(self):
        self.js(r"""
await mount();
assert.equal(pending(),false);
assert.equal(calls.length,4);
assert.deepEqual(calls.map(x=>x.path),['audit/merchant-archive',...Array(3).fill('audit/merchant-period')]);
assert.deepEqual(calls.slice(2).map(x=>x.args.positions),['0','1']);
assert.equal(calls[2].args.evidence_id,head.evidence_id);
assert.ok(!JSON.stringify(calls).includes(a));
for(const part of ['44 / 44','已提供指标与归属一致','文件范围','发布后导入','40.00%','2.50','$200.00'])assert.ok(body().includes(part),part);
assert.ok(!body().includes('2.50×'));
assert.ok(at('records').textContent.includes(z));
change('search',a);assert.ok(!at('records').textContent.includes(z));
change('day','2026-11-20');assert.ok(at('records').textContent.includes('没有匹配记录'));
press('reset');assert.ok(at('records').textContent.includes(z));
""")

    def test_sku_and_numeric_difference_keep_scope_and_missing_rows_withhold_totals(self):
        self.js(r"""
system[0].seller_skus.push('old');
system[0].sku_evidence.push({sku:'old',volume:'0',deleted:true});
system[1].values.spend='21';
await mount();
assert.ok(body().includes('MSKU 有差异'));
assert.ok(body().includes('43 / 44'));
change('filter','sku');
assert.ok(at('records').textContent.includes(a));
assert.ok(at('records').textContent.includes('带删除标记'));
assert.ok(!at('records').textContent.includes(z));
change('filter','diff');
assert.ok(at('records').textContent.includes(z));
system=system.slice(0,1);
await mount();
assert.ok(body().includes('范围未核齐'));
assert.ok(body().includes('未匹配'));
assert.ok(!body().includes('文件明细汇总'));
assert.ok(!body().includes('$200.00'));
""")

    def test_refuses_to_clip_archive_or_mix_another_period(self):
        self.js(r"""
await mount(serve,{first:'2026-11-29'});
assert.equal(calls.length,1);
assert.ok(body().includes('仅展示原表'));
assert.ok(body().includes('仅原表'));
await mount((path,args)=>{
 const x=serve(path,args);return args.positions==='1'?{...x,evidence_id:'a'.repeat(64)}:x
});
assert.ok(body().includes('未计算差异'));
assert.ok(!body().includes('44 / 44'));
await mount(()=>({...perf,store_id:'other'}));
assert.ok(body().includes('已停止显示'));
assert.ok(!body().includes(a));
""")

    def test_operations_original_times_filters_and_paging(self):
        self.js(r"""
await mount();await press('operations');
assert.ok(body().includes('操作时间(US时间)'));
assert.ok(body().includes('26 次'));assert.equal(at('page').textContent,'1 / 2');
press('next');assert.ok(at('records').textContent.includes('默认竞价切换'));
change('source','关键词抢位');
assert.equal(at('page').textContent,'1 / 1');
assert.ok(!at('records').textContent.includes('每日预算'));
press('reset');change('filter','negative');
assert.ok(at('records').textContent.includes('否定精准'));
assert.ok(!at('records').textContent.includes('关键词抢位'));
assert.equal(calls.at(-1).path,'audit/merchant-archive');
""")

    def test_independent_template_attributes_stay_uninterpreted_and_partial(self):
        self.js(r"""
await mount();await press('timing');
assert.ok(body().includes('发布后采集'));assert.ok(body().includes('快照时点'));
assert.ok(body().includes('部分活动缺少模板详情'));
assert.ok(body().includes('晚间模板'));assert.ok(body().includes('字段冲突'));
change('ad-type','SP');await flush();
assert.deepEqual(calls.at(-1).args,{ad_type:'SP'});
assert.equal(pending(),false);
await mount((path,args)=>path==='ads/timing-evidence'?{...template,historical_metrics:true}:serve(path,args));
await press('timing');assert.ok(!body().includes('晚间模板'));assert.ok(body().includes('已停止显示'));
""")

    def test_unavailable_missing_schema_empty_and_failing_fetch_are_separate(self):
        self.js(r"""
await mount(()=>({...perf,status:'not_installed',book:null}));
assert.ok(body().includes('尚未安装'));assert.ok(!body().includes('44 / 44'));
await mount(()=>({...perf,status:'unavailable',book:null}));
assert.ok(body().includes('没有可用'));
await mount((path,args)=>path==='ads/timing-evidence'?{...template,status:'unavailable',reason:'invalid_timing_receipt'}:serve(path,args));
await press('timing');assert.ok(body().includes('未通过完整性核验'));assert.ok(!body().includes('晚间模板'));
template={...template,status:'empty',items:[],template_count:0,campaign_count:0,campaigns_without_template:0};
await mount();await press('timing');assert.ok(body().includes('该次回执为空'));
await mount(()=>{throw Error('暂时不可用')});assert.ok(body().includes('暂时不可用'));assert.ok(at('retry'));
""")

    def test_stale_archive_and_legacy_callbacks_do_not_overwrite_another_entry(self):
        self.js(r"""
let resolve, singleActive;
window.PilotSourceReview={mount:(host,o)=>{singleActive=o.current;host.append('单日工具')}};
const delayed=mount((path,args)=>args.kind==='performance'?new Promise(done=>{resolve=done}):serve(path,args));
assert.ok(pending());await press('operations');
resolve(perf);await delayed;
assert.ok(body().includes('操作记录'));assert.ok(!body().includes('44 / 44'));
await press('single');assert.equal(singleActive(),true);assert.ok(body().includes('单日工具'));
await press('timing');assert.equal(singleActive(),false);
let live=true;
const late=mount(()=>new Promise(done=>{resolve=done}),{current:()=>live});
live=false;resolve(perf);await late;assert.ok(!body().includes(a));
""")

    def test_late_period_result_cannot_replace_log_or_a_new_mount(self):
        self.js(r"""
let done;
const stale=mount((path,args)=>args.positions==='0'?new Promise(resolve=>{done=resolve}):serve(path,args));
await flush();await press('operations');
done(serve('audit/merchant-period',{positions:'0'}));await stale;
assert.ok(body().includes('操作记录'));assert.equal(pending(),false);
const older=mount(()=>new Promise(resolve=>{done=resolve}));
await mount();done({...perf,store_id:'other'});await older;
assert.ok(body().includes('44 / 44'));assert.equal(pending(),false);
""")
