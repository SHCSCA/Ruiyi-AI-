"""Run the merchant comparison engine against local, synthetic single-day receipts."""
from pathlib import Path
import shutil
import subprocess
import unittest


ENGINE = Path(__file__).resolve().parents[1] / "static" / "v6" / "source-match.js"
HARNESS = r"""
const assert=require("node:assert/strict");
const window={};
const A="B000000001",B="B000000002",P="B000000099",D="2026-12-12";
const HEAD=["子 ASIN","总销售额（USD）","广告花费","广告销售额","ACOS %","TACOS%","ROAS（倍）",
            "订单数","销量","广告点击","父 ASIN","日期","币种","站点","store_id"];
const ROW=[A,"$80.00","20.00","50","40.00%","25.00%","2.50×","3","5","12",P,D,"USD","US","pilot-us"];
const values={amount:"80.00",spend:"20.00",ad_sales_amount:"50.00",acos:"0.4",tacos:"0.25",roas:"2.5",
              order_items:"3",volume:"5",clicks:"12"};
const stats={values,display:{acos:"40.00",tacos:"25.00",roas:"2.50"},zero_denominators:[]};
const ref={items:[{child_asin:A,parent_asin:P,seller_skus:["SKU 1","SKU 2"],source_page:1,source_row:1,...stats}],
  children:1,placeholder_rows:0,raw_rows:1,page_count:1,total:stats,day:D,first_day:D,last_closed:D,
  stage:"preview",currency:"USD",timezone:"America/Los_Angeles",source_kind:"response",
  store_id:"pilot-us",store_name:null,marketplace:"US",release_id:17,evidence_id:"a".repeat(64),
  summary_field:"asin",stat_scope:"ALL",is_recently_enum:false,
  day_start:D+"T00:00:00-08:00",day_end_exclusive:"2026-12-13T00:00:00-08:00",
  received_at:"2026-12-13T17:32:05-08:00",published_at:"2026-12-13T17:33:00-08:00",
  source_updated_at:null,source_time_known:false};
const row=(changes={})=>Object.assign([...ROW],changes);
const file=(rows,offset=1)=>({format:"csv",rows,rowNumbers:rows.map((_,i)=>offset+i),sheets:["CSV"],sheet:"CSV"});
const evaluate=(rows,headers=HEAD,reference=ref,config={})=>M.match(reference,file([headers,...rows]),
    {header:0,map:M.candidates(headers),...config});
const result=(changes,reference=ref)=>evaluate([row(changes)],HEAD,reference);
const byKey=(r,key)=>r.total.find(x=>x.key===key);
const issue=(r,type,key)=>r.findings.find(x=>x.type===type&&x.key===key);
function refused(action) {
  let attempted;
  try {attempted=action();} catch(err) {
    assert.equal(err.constructor,Error, "unhandled input must not crash");
    assert.ok(err.message.length>0);
    return;
  }
  assert.ok(attempted&&!attempted.displayMatch&&(attempted.blocked>0||attempted.identity===false), "ambiguity produced a passing result");
}
"""


@unittest.skipUnless(shutil.which("node"), "Node.js required for the PC comparison engine")
class SourceMatch(unittest.TestCase):
    def run_js(self, body):
        script = HARNESS + "\n" + ENGINE.read_text(encoding="utf-8") + """
const M=window.PilotSourceMatch;
assert.equal(result({}).displayMatch,true,"fixture must match before exercising a negative case");
""" + body
        proc = subprocess.run(["node", "-"], input=script, capture_output=True, timeout=15, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_header_preamble_nfkc_and_aliases(self):
        self.run_js(r"""
const headers=["子体ＡＳＩＮ","销售额 (USD)","广告花费（美元）","广告归因销售额","ACOS（%）","TACOS %","ROAS (倍)",
               "订单量","销售件数","广告点击量","父体ASIN","统计日期","currency_code","country","store_id"];
const book=file([["总销售额"],[],headers,row({0:" b000000001 ",11:"2026年12月12日",12:"美元",13:"美国站"})],41);
const header=M.detect(book.rows);
assert.equal(header,2);
const r=M.match(ref,book,{header,map:M.candidates(headers)});
assert.ok(r.identity&&r.displayMatch);
assert.equal(r.compared,1);assert.equal(r.matched,1);
assert.deepEqual(r.absent,[]);assert.deepEqual(r.findings,[]);
assert.deepEqual(r.unconfirmed,[]);
assert.ok(r.total.every(x=>x.ready));
assert.equal(byKey(r,"tacos").actual,"25.00");
""")

    def test_non_adjacent_row_numbers_and_pg_locations(self):
        self.run_js(r"""
const book=file([HEAD,row({1:"81"})]);
book.rowNumbers=[9,54];
const r=M.match(ref,book,{header:0,map:M.candidates(HEAD)});
const x=issue(r,"value","amount");
assert.equal(x.line,54);assert.equal(x.page,1);assert.equal(x.sourceRow,1);
assert.equal(x.asin,A);assert.equal(x.difference,"1.00");
assert.equal(r.matched,0);assert.equal(r.displayMatch,false);
""")

    def test_shuffled_full_store_with_1659_children_keeps_absolute_positions(self):
        self.run_js(r"""
const n=1659;
const asin=i=>"B"+String(i+1).padStart(9,"0");
const items=Array.from({length:n},(_,i)=>({...ref.items[0],child_asin:asin(i),source_page:1+Math.floor(i/200),source_row:i%200+1}));
const control={...ref,children:n,raw_rows:n,page_count:9,items,
  total:{...stats,values:{...values,amount:String(n*80),spend:String(n*20),ad_sales_amount:String(n*50),
    order_items:String(n*3),volume:String(n*5),clicks:String(n*12)}}};
const rows=items.map(x=>row({0:x.child_asin})).reverse();
const good=evaluate(rows,HEAD,control);
assert.equal(good.matched,n);
assert.equal(good.displayMatch,true);
assert.equal(good.findings.length,0);
rows[0][2]="19.99";rows.at(-1)[2]="20.01";
const bad=evaluate(rows,HEAD,control);
assert.equal(bad.matched,n-2);assert.equal(bad.displayMatch,false);
assert.equal(byKey(bad,"spend").delta,"0.00");
const changes=bad.findings.map(x=>[x.line,x.page,x.sourceRow,x.key]);
assert.deepEqual(changes,[[2,9,59,"spend"],[1660,1,1,"spend"]]);
""")

    def test_exact_decimal_never_round_trips_through_number(self):
        self.run_js(r"""
const to=(s,k="amount")=>M.format(M.round(M.parse(s,k),k),k);
assert.equal(to("9,007,199,254,740,993.005"),"9007199254740993.01");
assert.equal(to("9,007,199,254,740,993","order_items"),"9007199254740993");
assert.equal(to("USD 1,211.445"),"1211.45");
assert.equal(to("($10.005)"),"-10.01");
assert.equal(to("-1.005"),"-1.01");
assert.equal(to("-0.00001"),"0.00");
assert.equal(to("0.1005E+1"),"1.01");
assert.equal(to("2.505 倍","roas"),"2.51");
assert.equal(to("2.5x","roas"),"2.50");
assert.equal(to("２．５×","roas"),"2.50");
""")

    def test_corrupt_numbers_never_become_zero(self):
        self.run_js(r"""
for (const s of ["USD","$1,2.00","1,23,456.00","2%","3倍","NaN","Infinity","1E+41","1E-65",
                 "1e300","2,",".","1.2.3","=-3","(−100)","(-1)","EUR 20.00","3".repeat(121)]) {
  assert.throws(()=>M.parse(s,"amount"),Error,s);
}
for (const s of ["3.001","30.2e-1","12%"])assert.throws(()=>M.parse(s,"clicks"),Error,s);
for (const x of ["","","--","-","—","null",null,"#N/A","N/A"])assert.equal(M.parse(x,"amount"),null);
const r=result({2:"Bad",7:"3.5"});
assert.ok(issue(r,"invalid","spend"));assert.ok(issue(r,"invalid","order_items"));
for(const key of ["spend","acos","tacos","roas","order_items"])assert.equal(byKey(r,key).ready,false);
assert.ok(!r.displayMatch);
""")

    def test_display_precision_and_unrounded_sums_are_separate(self):
        self.run_js(r"""
const r=result({1:"80.004"});
assert.equal(r.displayMatch,true);assert.equal(r.precisionRows,1);
assert.equal(r.blocked,0);assert.ok(issue(r,"precision","amount"));
assert.ok(!result({1:"80.005"}).displayMatch);
const sample={...ref,children:2,raw_rows:2,
 items:[ref.items[0],{...ref.items[0],source_row:2,child_asin:B}],
 total:{...stats,values:{...values,amount:"160.00",spend:"40",ad_sales_amount:"100",order_items:"6",volume:"10",clicks:"24"}}};
const two=evaluate([row({1:"80.004"}),row({0:B,1:"80.004"})],HEAD,sample);
assert.equal(two.precisionRows,2);assert.equal(two.displayMatch,false);
assert.equal(byKey(two,"amount").actual,"160.01");assert.ok(issue(two,"summary","amount"));
""")

    def test_roas_change_uses_two_original_divisions_in_both_directions(self):
        self.run_js(r"""
function snapshot(adSales,acos,roas,rawAcos,rawRoas){
  const raw={...values,amount:"17664.94",spend:"2104.00",ad_sales_amount:adSales,acos:rawAcos,
    tacos:"0.1191059805467779681108455506",roas:rawRoas};
  const leaf={...ref.items[0],values:raw,display:{acos,tacos:"11.91",roas}};
  return {reference:{...ref,items:[leaf],total:leaf},
          input:row({1:"17664.94",2:"2104",3:adSales,4:acos+"%",5:"11.91%",6:roas})};
}
const earlier=snapshot("9017.26","23.33","4.29","0.2333303021095099841858835167","4.285769961977186311787072243");
const later=snapshot("9262.72","22.71","4.40","0.2271471014993436053340703379","4.402433460076045627376425856");
for(const [origin,source,delta] of [[earlier,later,"0.12"],[later,earlier,"-0.12"]]){
  const r=evaluate([source.input],HEAD,origin.reference);
  const total=byKey(r,"roas");
  assert.equal(total.actual,source.input[6]);assert.equal(total.expected,origin.input[6]);
  assert.equal(total.delta,delta);
  assert.equal(r.findings.find(x=>x.type==="summary"&&x.asin==="全店"&&x.key==="roas").difference,delta);
  assert.equal(byKey(r,"tacos").delta,"0.00");
}
""")

    def test_percentage_point_change_uses_exact_amounts_for_both_ratios(self):
        self.run_js(r"""
const prior={...ref.items[0],values:{...values,amount:"9262.72",spend:"2104.00",ad_sales_amount:"9262.72",
    tacos:"0.2271471014993436053340703379",acos:"0.2271471014993436053340703379",
    roas:"4.402433460076045627376425856"},display:{acos:"22.71",tacos:"22.71",roas:"4.40"}};
const next=row({1:"7996.66",2:"2378.79",3:"7996.66",4:"29.75%",5:"29.75%",6:"3.36"});
const r=evaluate([next],HEAD,{...ref,items:[prior],total:prior});
for(const key of ["acos","tacos"]){
  const total=byKey(r,key);
  assert.equal(total.actual,"29.75");assert.equal(total.expected,"22.71");
  assert.equal(total.delta,"7.03");
}
""")

    def test_store_delta_is_absent_when_either_denominator_missing(self):
        self.run_js(r"""
const noSales=row({1:0,3:0,4:"100%",5:"100%",6:0});
const noAd=row({2:0,4:0,5:0,6:"—"});
for(const [file,key] of [[noSales,"acos"],[noSales,"tacos"],[noAd,"roas"]]){
  const z=byKey(evaluate([file]),key);
  assert.equal(z.actual,null);assert.equal(z.delta,null);
}
const pg={...ref.items[0],values:{...values,amount:"0",ad_sales_amount:"0",acos:"1",tacos:"1",roas:"0"},
    display:{acos:"100.00",tacos:"100.00",roas:"0.00"},zero_denominators:["acos","tacos"]};
const total={...pg,values:{...pg.values,acos:null,tacos:null},display:{acos:null,tacos:null,roas:"0.00"}};
const reverse=evaluate([ROW],HEAD,{...ref,items:[pg],total});
assert.equal(byKey(reverse,"acos").delta,null);assert.equal(byKey(reverse,"tacos").delta,null);
""")

    def test_mixed_marked_and_unmarked_percentages_need_explicit_units(self):
        self.run_js(r"""
const map=M.candidates(HEAD);
const one=row({4:"0.4",5:"25"});
assert.deepEqual(M.inspect(file([HEAD,one]),0,map),["acos","tacos"]);
assert.throws(()=>evaluate([one]), /单位/);
assert.throws(()=>evaluate([one],HEAD,ref,{units:{acos:"ratio"}}), /单位/);
const correct=evaluate([one],HEAD,ref,{units:{acos:"ratio",tacos:"points"}});
assert.equal(correct.displayMatch,true);
assert.equal(evaluate([one],HEAD,ref,{units:{acos:"points",tacos:"ratio"}}).displayMatch,false);
assert.equal(evaluate([ROW],HEAD,ref,{units:{acos:"ratio",tacos:"ratio"}}).displayMatch,true);
assert.equal(M.parse("０．４","acos","ratio"),M.parse("４０％","acos"));
assert.equal(M.parse("0","tacos"),0n);
assert.throws(()=>M.parse("40%","roas"));
""")

    def test_raw_ratio_and_display_precision_round_at_the_end(self):
        self.run_js(r"""
const item={...ref.items[0],values:{...values,acos:"0.3999999"}};
const x=result({}, {...ref,items:[item]});
assert.ok(issue(x,"precision","acos"));assert.ok(x.displayMatch);
const y=result({4:"39.99999%"}, {...ref,items:[item]});
assert.equal(y.findings.length,0);assert.ok(y.displayMatch);
""")

    def test_source_sentinel_is_not_a_rollup_ratio(self):
        self.run_js(r"""
const leaf={...ref.items[0],values:{...values,amount:"0",ad_sales_amount:"0",acos:"1",tacos:"1",roas:"0"},
  display:{acos:"100.00",tacos:"100.00",roas:"0.00"},zero_denominators:["acos","tacos"]};
const main={...ref,items:[leaf],total:{...leaf,values:{...leaf.values,acos:null,tacos:null},
  display:{acos:null,tacos:null,roas:"0.00"}}};
const input=row({1:"0",3:"0",4:"100%",5:"100%",6:"0"});
const match=evaluate([input],HEAD,main);
assert.equal(match.zeroRows,1);assert.ok(match.displayMatch);
for(const k of ["acos","tacos"]){
  assert.equal(byKey(match,k).actual,null);
  assert.equal(byKey(match,k).expected,null);
  assert.equal(byKey(match,k).delta,null);
}
assert.equal(byKey(match,"roas").actual,"0.00");
const blank=evaluate([Object.assign([...input],{4:"",5:"0%"})],HEAD,main);
assert.ok(issue(blank,"zero","acos"));assert.ok(issue(blank,"zero","tacos"));
assert.ok(!blank.displayMatch);
""")

    def test_source_ratio_null_with_positive_base_stays_unknown(self):
        self.run_js(r"""
const leaf={...ref.items[0],values:{...values,roas:null},display:{...stats.display,roas:null}};
const main={...ref,items:[leaf]};
assert.ok(issue(result({},main),"blank","roas"));
const r=result({6:"—"},main);
assert.equal(r.findings.filter(x=>x.asin===A&&x.key==="roas").length,0);
assert.equal(byKey(r,"roas").actual,"2.50");
""")

    def test_missing_value_and_literal_zero_remain_distinct(self):
        self.run_js(r"""
const r=result({1:"",9:"—"});
assert.ok(issue(r,"blank","amount"));assert.ok(issue(r,"blank","clicks"));
assert.equal(byKey(r,"tacos").ready,false);assert.equal(byKey(r,"clicks").ready,false);
assert.equal(byKey(r,"acos").ready,true);assert.equal(r.displayMatch,false);
assert.ok(issue(result({1:"0"}),"value","amount"));
""")

    def test_opposite_diffs_do_not_cancel_within_the_store(self):
        self.run_js(r"""
const sample={...ref,children:2,raw_rows:2,
 items:[ref.items[0],{...ref.items[0],source_row:2,child_asin:B}],
 total:{...stats,values:{...values,amount:"160",spend:"40",ad_sales_amount:"100",order_items:"6",volume:"10",clicks:"24"}}};
const out=evaluate([row({2:"19"}),row({0:B,2:"21"})],HEAD,sample);
assert.ok(out.identity);assert.equal(out.displayMatch,false);assert.equal(out.different,2);
assert.equal(byKey(out,"spend").delta,"0.00");assert.equal(out.matched,0);
assert.deepEqual(out.findings.map(x=>x.difference),["-1.00","1.00"]);
""")

    def test_duplicate_asin_is_not_aggregated_across_skus(self):
        self.run_js(r"""
const r=evaluate([[...ROW,"SKU 1"],[...row({0:" b000000001 "}),"SKU 2"]],[...HEAD,"卖家 SKU"]);
assert.ok(issue(r,"duplicate","child_asin"));assert.equal(r.identity,false);
assert.equal(r.compared,0);assert.equal(r.displayMatch,false);assert.ok(r.total.every(t=>!t.ready));
""")

    def test_extra_asin_and_missing_asin_disallow_store_aggregates(self):
        self.run_js(r"""
const r=evaluate([row({0:B})]);
assert.ok(issue(r,"extra","child_asin"));assert.ok(issue(r,"missing","child_asin"));
assert.equal(r.identity,false);assert.ok(r.total.every(x=>!x.ready));assert.ok(!r.displayMatch);
for(const bad of ["","合并父体","A0000001","0000000000001","123.0E+9"]) {
  const test=evaluate([ROW,row({0:bad})]);
  assert.ok(issue(test,"invalid","child_asin"));assert.equal(test.identity,false);
}
""")

    def test_total_rows_checked_separately_and_never_added_again(self):
        self.run_js(r"""
const combined=row({0:"合计",10:"",11:"",12:"",13:"",14:""});
assert.ok(evaluate([ROW,combined]).displayMatch);
assert.equal(evaluate([ROW,combined]).rows,1);
const bad=evaluate([ROW,Object.assign([...combined],{4:"99%"})]);
assert.ok(issue(bad,"summary","acos"));assert.ok(!bad.displayMatch);
assert.throws(()=>evaluate([ROW,combined,combined]),/汇总/);
assert.throws(()=>evaluate([combined]));
""")

    def test_placeholder_must_have_no_contribution_and_be_unique(self):
        self.run_js(r"""
const zero=row({0:"-",1:"0",2:"0",3:"0",4:"",5:"",6:"",7:"0",8:"0",9:"0",10:""});
const valid=evaluate([zero,ROW]);
assert.equal(valid.placeholder,1);assert.equal(valid.compared,1);assert.ok(valid.displayMatch);
for(const k of [1,2,3,7,8,9]){
  const anomaly=evaluate([ROW,Object.assign([...zero],{[k]:"1"})]);
  assert.ok(issue(anomaly,"placeholder","child_asin"));assert.ok(!anomaly.displayMatch);
}
assert.ok(issue(evaluate([ROW,zero,zero]),"placeholder","child_asin"));
""")

    def test_placeholder_cannot_hide_foreign_day_currency_or_store(self):
        self.run_js(r"""
const zero=row({0:"-",1:"0",2:"0",3:"0",4:"",5:"",6:"",7:"0",8:"0",9:"0",10:""});
for(const bad of [{11:"2026-12-13"},{12:"EUR"},{13:"UK"},{14:"other"}]){
  refused(()=>evaluate([ROW,Object.assign([...zero],bad)]));
}
""")

    def test_bad_date_market_and_currency_block_the_entire_scope(self):
        self.run_js(r"""
for(const c of [{11:"2026-12-13"},{11:"2026-12-12T01:01:00"},{11:""},{12:"CAD"},{12:""},{13:"EU"},{13:"CA"},{13:""}]){
  const r=result(c);assert.ok(issue(r,"scope",({11:"day",12:"currency",13:"marketplace"})[Object.keys(c)[0]]));
  assert.ok(!r.identity&&!r.displayMatch);assert.ok(r.total.every(x=>!x.ready));
}
const times=[...HEAD,"开始日期","结束日期"];
assert.ok(evaluate([[...ROW,"2026/12/12","2026-12-12"]],times).displayMatch);
refused(()=>evaluate([[...ROW,"2026-12-11",D]],times));
assert.throws(()=>evaluate([[...ROW,D]],[...HEAD,"开始日期"]));
""")

    def test_explicit_other_store_id_cannot_pass(self):
        self.run_js(r"""
refused(()=>result({14:"other-store"}));
const names=[...HEAD];names[14]="店铺名称";
const r=evaluate([row({14:"display-name-not-an-id"})],names);
assert.ok(r.unconfirmed.includes("store"));
""")

    def test_parent_changes_are_not_a_valid_child_match(self):
        self.run_js(r"""
const moved=result({10:"B000000098"});
assert.ok(issue(moved,"parent","parent_asin"));assert.ok(!moved.displayMatch);
const unresolved={...ref,items:[{...ref.items[0],parent_asin:null}]};
for(const label of ["","—","-"])assert.ok(result({10:label},unresolved).displayMatch);
""")

    def test_amount_only_is_a_partial_comparison_not_a_six_metric_match(self):
        self.run_js(r"""
const r=evaluate([ROW.slice(0,4)],HEAD.slice(0,4));
assert.equal(r.displayMatch,false);
for(const k of ["acos","tacos","roas"])assert.ok(r.absent.includes(k));
assert.equal(byKey(r,"acos").actual,"40.00");
assert.equal(byKey(r,"roas").actual,"2.50");
""")

    def test_own_csv_exports_and_known_scope_omissions_rejected(self):
        self.run_js(r"""
for(const extra of [["发布版本","阶段"],["归属键"],["ACOS来源","ROAS来源"]]){
  assert.throws(()=>M.inspect(file([[...HEAD,...extra],ROW]),0,M.candidates(HEAD)));
}
for(const key of ["currency","marketplace","store","day"]){
  const map=M.candidates(HEAD);delete map[key];assert.throws(()=>evaluate([ROW],HEAD,ref,{map}));
}
""")

    def test_duplicate_recognised_headers_and_misleading_mapping_rejected(self):
        self.run_js(r"""
for (const heading of ["广告点击次数","ACOS","销售额(USD)","广告花费","child_asin","父ASIN","report_date"]){
  const headers=[...HEAD,heading];
  assert.throws(()=>evaluate([[...ROW,"99"]],headers));
}
const map={...M.candidates(HEAD),spend:HEAD.length};
assert.throws(()=>evaluate([[...row({2:"999"}),"20"]],[...HEAD,"SP广告费"],ref,{map}));
for(const key of ["acos","clicks","parent_asin"]){
 const map=M.candidates(HEAD);delete map[key];assert.throws(()=>evaluate([ROW],HEAD,ref,{map}));
}
""")

    def test_percent_amount_quantity_or_roas_header_cannot_silently_set_a_unit(self):
        self.run_js(r"""
for(const [k,title] of [[1,"销售额%"],[2,"广告花费（%）"],[3,"广告销售额%"],
                         [6,"ROAS%"],[7,"订单量%"],[9,"广告点击率(%)"]]){
  const h=[...HEAD];h[k]=title;
  refused(()=>evaluate([ROW],h,ref,{map:M.candidates(HEAD)}));
}
""")

    def test_manual_currency_mapping_cannot_override_a_non_usd_heading(self):
        self.run_js(r"""
for(const [k,title] of [[1,"总销售额（EUR）"],[2,"广告花费(CNY)"],[3,"广告销售额（人民币）"]]){
  const h=[...HEAD];h[k]=title;
  refused(()=>evaluate([ROW],h,ref,{map:M.candidates(HEAD)}));
}
""")

    def test_mapping_empty_columns_and_reused_indexes_rejected(self):
        self.run_js(r"""
for(const index of [-1,1,HEAD.length,2.5,"2"]){
  assert.throws(()=>evaluate([ROW],HEAD,ref,{map:{...M.candidates(HEAD),spend:index}}));
}
assert.throws(()=>evaluate([ROW],[...HEAD.slice(0,2),"",...HEAD.slice(3)],ref,{map:M.candidates(HEAD)}));
assert.throws(()=>evaluate([ROW.slice(0,3)],HEAD.slice(0,3)));
assert.throws(()=>evaluate([ROW],HEAD,ref,{map:{...M.candidates(HEAD),currency:12,sid:12}}));
""")

    def test_non_native_foreign_or_ambiguous_reference_is_never_used(self):
        self.run_js(r"""
for(const delta of [{source_kind:"extracted"},{summary_field:"sku"},{currency:"EUR"},
  {timezone:"UTC"},{marketplace:"UK"},{stat_scope:"ACTIVE"},{evidence_id:""},{children:2},
  {items:[ref.items[0],ref.items[0]],children:2},{items:[{...ref.items[0],child_asin:"-"}]}]) {
  refused(()=>result({}, {...ref,...delta}));
}
""")

    def test_no_head_or_intraday_and_non_all_source_is_refused(self):
        self.run_js(r"""
for(const delta of [{release_id:null},{release_id:0},{last_closed:"2026-12-11"},
    {day:"2026-12-13"},{is_recently_enum:true},{stage:"unknown"}]){
  refused(()=>result({}, {...ref,...delta}));
}
""")

    def test_reference_calendar_is_valid_and_contains_the_day(self):
        self.run_js(r"""
for(const delta of [{last_closed:"bad"},{last_closed:"2026-12-45"},
  {first_day:"2026-12-13"},{first_day:"2026-01-99"},
  {first_day:"2026-02-01",day:"2026-02-29",last_closed:D}]){
  const target={...ref,...delta};
  refused(()=>result({11:target.day},target));
}
assert.equal(result({}, {...ref,first_day:null}).displayMatch,true);
assert.equal(result({}, {...ref,first_day:undefined}).displayMatch,true);
""")
