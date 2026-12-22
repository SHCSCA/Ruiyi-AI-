"""Old product hashes through the real V5 route and the V6 adapter, offline."""
import shutil
import unittest

import test_v6_products_ui as fixture


def workbench_entry():
    shell=(fixture.ROOT/"static/v5-workbench.js").read_text(encoding="utf-8")
    def function(name):
        start=shell.index("  function "+name+"(")
        return shell[start:shell.index("\n  }",start)+4]
    start=shell.index("  const inScope=")
    return "\n".join([shell[start:shell.index("  // The server restricts",start)],function("verifyFocus"),
                     function("openProducts"),function("selectInitialView")])


SETUP=r"""
const parent='B0QA000018',child='B0QA000014',unknown='B0ZZZZZZZZ';
const pin={store_id:'fixture',stage:'preview',release_id:1000000094,parent_asin:'ALL',
  start_date:'2026-12-07',end_date:'2026-12-13',category:'ALL'};
const parentRow={parent_asin:parent,child_count:1,assignment:'assigned'};
const childRow={parent_asin:parent,child_asin:child,assignment:'assigned'};
const adapter=window.PilotV6Products,terms=[],returned=[],notices=[];
window.RuiyiFocus={enabled:true,release_kind:'focus',parents:[parent],children:[child],pairs:{[parent]:[child]}};
window.switchTab=(...args)=>returned.push(args);
window.PilotTermReport={mount(slot,options,q){
  terms.push(options.product);
  options.request('ads/product-terms',q);
}};
function navigate(path) {
  const location=new URL(path,'https://offline.invalid');
  const pgMode=true,focusScope=window.RuiyiFocus?.enabled?window.RuiyiFocus:null;
  const $=()=>({options:[]}),V5Shell={windows:()=>({})},pilotStart='',pilotToday='',pilotClosed='';
  const hasCoverage=()=>true,releaseContext=()=>pin,isReview=()=>false,validDay=()=>false;
  const switchTab=window.switchTab,showToast=message=>notices.push(message);
  // Inject the actual workbench functions, including its legacy hash parser.
  /*V5_ENTRY*/
  window.PilotV5={verifyFocus};
  selectInitialView();
}
function respond(req,item) {
  req.finish({meta:pin,level:req.params.level,items:item?[item]:[],page:1,total:item?1:0});
}
"""


@unittest.skipUnless(shutil.which("node"),"Node.js required for the product adapter")
class LegacyProduct(unittest.TestCase):
    _run_ui=fixture.ProductUiTests._run_ui

    def scenario(self,flow):
        self._run_ui(SETUP.replace("/*V5_ENTRY*/",workbench_entry())+flow)

    def test_legacy_terms_resolves_the_only_authorized_level_and_opens_the_same_product(self):
        self.scenario(r"""
        for(const [asin,level,item] of [[child,'child',childRow],[parent,'parent',parentRow]]){
          const start=requests.length;
          navigate('?view=products#product/'+asin+'/terms');
          assert.equal(requests.length,start+1);
          const req=last();
          assert.equal(req.path,'/api/v2/products');
          assert.equal(req.params.level,level);
          assert.equal(req.params[level+'_asin'],asin);
          assert.equal(req.params[level==='child'?'parent_asin':'child_asin'],undefined);
          assert.equal(req.params.page_size,'1');
          assert.equal(req.params.release_id,String(pin.release_id));
          respond(req,item);
          await step();
          assert.equal(requests.length,start+2,main.text);
          assert.equal(last().path,'/api/v2/ads/product-terms');
          assert.equal(last().params.ad_type,'SP');
          assert.equal(last().params.parent_asin,parent);
          assert.equal(last().params.child_asin,item.child_asin);
          assert.equal(last().params.start_date,pin.start_date);
          assert.equal(last().params.end_date,pin.end_date);
          assert.equal(terms.at(-1).child_asin,item.child_asin);
          assert.ok(!main.find(x=>x.attrs.role==='alert'),main.text);
          adapter.close();
        }
        """)

    def test_explicit_child_and_parent_take_precedence_and_keep_parent_filter(self):
        self.scenario(r"""
        navigate('?view=products&child_asin='+child+'&parent_asin='+parent+'#product/'+parent+'/terms');
        assert.equal(requests.length,1);
        assert.equal(last().params.level,'child');
        assert.equal(last().params.child_asin,child);
        assert.equal(last().params.parent_asin,parent);
        respond(last(),childRow);
        await step();
        assert.equal(terms.length,1);
        adapter.close();
        navigate('?view=products&parent_asin='+parent+'#product/'+child+'/terms');
        assert.equal(last().params.level,'parent');
        assert.equal(last().params.parent_asin,parent);
        assert.equal(last().params.child_asin,undefined);
        """)

    def test_unknown_wrong_or_ambiguous_pilot_members_do_not_query_either_level(self):
        self.scenario(r"""
        navigate('?view=products#product/'+unknown+'/terms');
        navigate('?view=products&parent_asin='+child);
        navigate('?view=products&child_asin='+parent);
        assert.equal(notices.length,3);
        for(const context of [{asin:unknown},{asin:child,level:'parent'},{asin:parent,level:'child'},
            {asin:child,level:'invalid'},{asin:child,boundParent:unknown}]){
          adapter.open({...pin,tab:'terms',...context});
        }
        window.RuiyiFocus.parents.push(child);
        adapter.open({...pin,asin:child,tab:'terms'});
        adapter.open({...pin,asin:child,tab:'terms',level:'child'});
        await step();
        assert.equal(requests.length,0);
        assert.equal(terms.length,0);
        assert.deepEqual(returned.at(-1),['adsdata','matrix']);
        """)

    def test_no_fallback_when_response_changes_level_or_returns_no_row(self):
        self.scenario(r"""
        adapter.open({...pin,asin:child,tab:'terms',level:''});
        assert.equal(last().params.level,'child');
        respond(last(),{parent_asin:child});
        await step();
        assert.match(main.text,/返回的归属与目标商品不同/);
        assert.equal(requests.length,1);
        adapter.close();
        navigate('?view=products#product/'+child.toLowerCase()+'/terms');
        assert.equal(last().params.child_asin,child);
        respond(last(),null);
        await step();
        assert.match(main.text,/未找到该商品/);
        assert.equal(requests.length,2);
        assert.equal(terms.length,0);
        """)

    def test_without_pilot_both_levels_are_still_discovered_and_ambiguity_is_visible(self):
        self.scenario(r"""
        delete window.RuiyiFocus;
        navigate('?view=products#product/'+child+'/terms');
        assert.deepEqual(requests.map(r=>r.params.level),['child','parent']);
        respond(requests[0],childRow);
        respond(requests[1],null);
        await step();
        assert.equal(last().path,'/api/v2/ads/product-terms');
        assert.equal(terms.length,1);
        adapter.close();
        window.RuiyiFocus={enabled:false,parents:[],children:[]};
        navigate('?view=products#product/'+child+'/terms');
        assert.deepEqual(requests.slice(-2).map(r=>r.params.level),['child','parent']);
        respond(requests.at(-2),childRow);
        respond(last(),{parent_asin:child});
        await step();
        assert.match(main.text,/同一编号有两种归属/);
        assert.equal(terms.length,1);
        """)
