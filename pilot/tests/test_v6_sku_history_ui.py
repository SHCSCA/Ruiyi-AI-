"""Exercise both desktop SKU disclosures with synthetic, historical associations."""
from pathlib import Path
import shutil
import unittest

import test_v6_products_ui as ui


@unittest.skipUnless(shutil.which("node"), "Node.js is required to run the PC adapters")
class SkuHistoryUI(unittest.TestCase):
    _run_ui = ui.ProductUiTests._run_ui

    def test_exact_links_stay_distinct_and_untrusted_text_is_never_markup(self):
        self._run_ui(r"""
  const {skuInfo,skuHistory}=window.PilotV6Products;
  const skus=['ABC','sku-two-old','prefix-SKU','SKU','sku','<b>literal</b>', 'ABC','  spaced  '];
  const original=skus.slice();
  const info=skuInfo(skus,'  sKu  ');
  assert.deepEqual(skus,original);
  assert.deepEqual(info.all,['SKU','sku','sku-two-old','prefix-SKU','ABC','<b>literal</b>','  spaced  ']);
  assert.equal(info.hits,4);
  assert.equal(info.preview,'SKU / sku');
  assert.equal(skuHistory(skuInfo(null),true),null);
  const list=skuHistory(info,true,'2026-11-30','2026-11-30');
  assert.match(list.text,/MSKU 命中 4 \/ 7.*子体金额/);
  assert.equal(list.childNodes.length,1);
  list.open=true;list.ontoggle();list.ontoggle();
  assert.equal(list.childNodes.length,3);
  const values=list.find(x=>x.tag==='ul');
  assert.equal(values.tabIndex,0);
  assert.deepEqual(values.childNodes.map(li=>li.lastElementChild.text),info.all);
  assert.equal(values.find(x=>x.tag==='b'),undefined);
  assert.match(list.text,/2026-11-30 美西日/);
  assert.match(list.text,/未按单个 MSKU 拆分/);
  let stopped=0;
  list.handlers.click({stopPropagation(){stopped++}});
  assert.equal(stopped,1);
  const none=skuInfo(['SKU','sku','prefix-SKU'],'historical title');
  assert.equal(none.hits,0);
  assert.equal(none.preview,'SKU / sku');
  assert.equal(skuInfo(['AB','abc','A_B','A%B'],'%').hits,1);
""")

    def test_product_search_keeps_whole_family_and_detail_scope(self):
        self._run_ui(r"""
  const meta={store_id:"demo",stage:"preview",release_id:21,start_date:'2026-10-01',
    end_date:'2026-11-30',category:"ALL"};
  const page={meta,page:1,page_size:25,total:1,level:'parent',items:[{title:'Current title',
    child_count:2,parent_asin:"B000000001",values:{amount:'199.98',spend:'4.01'},display:{},
    seller_skus:['AAA','BBB','Z-legacy']}]};
  const find=(root,key)=>root.find(x=>x.attrs['data-vp']===key);
  window.PilotV6Products.open({...meta,asin:page.items[0].parent_asin,level:'parent',matrixSearch:'legacy'});
  assert.equal(last().params.parent_asin,'B000000001');
  assert.equal(last().params.sku,undefined);
  assert.equal(last().params.search,undefined);
  await send(page);
  const panel=find(main,'sku-history');
  assert.match(main.text,/Z-legacy \/ AAA/);
  assert.match(panel.text,/命中 1 \/ 3.*整款金额/);
  panel.open=true;panel.ontoggle();
  assert.match(panel.text,/关联并集.*每日归属/);
  assert.match(main.text,/\$199\.98/);
  const n=requests.length;
  panel.handlers.click({stopPropagation(){}});
  assert.equal(requests.length,n);
  assert.equal(last().path,"/api/v2/ads/campaigns");
  assert.equal(last().params.parent_asin,'B000000001');
  assert.equal(last().params.sku,undefined);
  assert.equal(last().params.search,undefined);
  assert.match(find(main,'sku-history').text,/命中 1 \/ 3/);
  click('核心词管理');
  click('广告活动');
  assert.equal(find(main,'sku-history'),panel);
  assert.equal(panel.open,true);
""")

    def test_matrix_pinned_search_and_moved_child_are_not_mixed(self):
        adapter = (Path(__file__).resolve().parents[1] / "static/v5-workbench.js").read_text("utf-8")
        adapter = adapter.split("PilotV5.start();")[0].replace(
            "return {start, openProducts,", "return {setPage(m,q){matrix=m;matrixSearch=q;}, openProducts,")
        self._run_ui(r"""
  document.documentElement.dataset={v6Pg:'',pilotStart:'2026-10-01',pilotToday:'2026-12-14'};
  const location={origin:'https://workbench.example'};
  const state={dateStart:'2026-10-01',dateEnd:'2026-11-30',search:'new, in flight',globalCategory:'ALL'};
  const MATRIX_COLS=[];
""" + adapter + r"""
  const asin='B000000001',parent='P000000001';
  const group=(p,sku)=>({parent_asin:p,group_key:'parent:'+p,children:[{child_asin:asin,
    seller_skus:sku,advertising:{},assignment_history:[],parent_asins:[p]}]});
  const example={parents:[group(parent,['A','B','Z<old>']),group('P000000002',['other-family'])],
    sales_start_date:state.dateStart,sales_end_date:state.dateEnd};
  PilotV5.setPage(example,'old');
  function fakeRow(p) {
    const anchor=new Element('div'),actions=new Element('div');
    return {anchor,actions,querySelector(key){
      if(key==='.matrix-disclosure')return {id:'matrix-toggle-'+p};
      return key.includes('identity')?anchor:actions;
    }};
  }
  const details=row=>row.anchor.find(x=>x.attrs['data-vp']==='sku-history');
  const header=fakeRow(parent);
  PilotV5.rowLinks(header,parent);
  assert.match(details(header).text,/命中 1 \/ 3.*整款金额/);
  const current=fakeRow(parent);
  PilotV5.rowLinks(current,parent,asin);
  const info=details(current);info.open=true;info.ontoggle();
  assert.match(info.text,/命中 1 \/ 3.*子体金额/);
  assert.ok(info.text.includes("Z<old>"));
  assert.ok(!info.text.includes("other-family"));
  const other=fakeRow('P000000002');
  PilotV5.rowLinks(other,'P000000002',asin);
  const panel=details(other);panel.open=true;panel.ontoggle();
  assert.ok(panel.text.includes('other-family') && !panel.text.includes('Z<old>'));
  assert.equal(PilotV5.parents(true)[0].children[0].variant,'Z&lt;old&gt; / A');
""")
