"""Exercise campaign-to-report shortcuts offline with fixture-only amounts and identities."""
from datetime import date
import json
from pathlib import Path
import shutil
import unittest

import test_v6_brand_ui as brand
import test_v6_products_ui as products


ROOT = Path(__file__).resolve().parents[1]


def targeted(test):
    """A closed 7-day independent report and a separate one-day OpenAPI subtotal."""
    import test_v6_mcp_product_routes as m

    api = m.ProductEvidence()
    test.addCleanup(api.doCleanups)
    api.setUp()
    first = date(2026, 12, 7)
    dates = [first + i * m.DAY for i in range(7)]
    child, parent, campaign, group = "B0QA000014", "B0QA000018", "910000000000011", "920000000000012"
    api.ctx.update(first=first, last=dates[-1], published=m.bounds(dates[-1])[1]+m.DAY,
                   batches={d: m.digest(str(d)) for d in dates})
    api.members = [(d, child, parent) for d in dates]
    api.received_at = {d: m.bounds(d)[1] for d in dates}
    api.selected.clear()
    api.selected.update({d: m.seal(d, 1) for d in dates})
    api.facts = [m.fact(d, child=child, cid=campaign, gid=group, gname="黑色龙头精准") for d in dates]
    params = dict(parent_asin=parent, child_asin=child, start_date=str(first), end_date=str(dates[-1]),
                  category="faucet", profile_id=m.PROFILE, campaign_id=campaign)
    one = api.read(**params)
    args = dict(**params, level="groups", evidence_id=one["evidence_id"])
    groups = api.read(**args)
    detail = api.read(**args, detail_id=groups["items"][0]["id"])
    api.facts.clear()
    empty = api.read(**params)
    return dict(one=one, groups=groups, detail=detail, empty=empty, profile=m.PROFILE)


@unittest.skipUnless(shutil.which("node"), "Requires Node.js")
class CampaignReportLinks(unittest.TestCase):
    _run_ui = products.ProductUiTests._run_ui

    def scene(self, script, *, sb=False):
        data = brand.responses() if sb else targeted(self)
        modules = "\n".join((ROOT / "static/v6" / name).read_text("utf8")
                            for name in ("term-report.js", "brand.js"))
        self._run_ui(modules + "\nconst sample=" + json.dumps(data) + ";\n" + ENTRY + script)

    def test_open_pinned_campaign_with_same_product_and_restore_openapi_window(self):
        self.scene(r"""
await enter();
assert.equal(requests.length,2);
assert.match(main.text,/SP OpenAPI · 7 天归因/);
assert.match(main.text,/OpenAPI · 小计 · 缺 6 天回执/);
assert.match(main.text,/推广商品日报采用领星默认归因，两者不相加/);
assert.match(main.text,/SP 推广商品日报 · 领星默认归因/);
for(const window of [14,30]){
  press('window-'+window);assert.equal(last().params.window,String(window));
  await answer(window);
  assert.ok(main.text.includes('SP OpenAPI · '+window+' 天归因'));
}
const origin=element('campaign-daily');
const before=requests.length;main.scrollTop=720;
press('campaign-daily');
const read=last().params;
assert.deepEqual(read,{store_id,release_id:String(release_id),category,start_date,end_date,child_asin,parent_asin,
  profile_id:sample.profile,ad_type:'SP',campaign_id,unassigned:'false',level:'campaigns',page:'1',page_size:'20'});
assert.equal(last().path,'/api/v2/ads/product-performance-evidence');
await send(sample.one);
assert.deepEqual(last().params,{...read,level:'groups',evidence_id:sample.one.evidence_id});
await send(sample.groups);
assert.equal(requests.length,before+2);
assert.match(frame().text,/已取日报 7 \/ 7 天/);
assert.match(frame().text,/活动 ID 910000000000011/);
assert.match(frame().text,/黑色龙头精准/);
assert.match(frame().text,/\$25\.20/);
assert.doesNotMatch(frame().text,/缺 6 天回执|\$10.57|30 天归因|花费有差异/);
press('promo-days',frame());
assert.equal(last().params.detail_id,sample.groups.items[0].id);
assert.equal(last().params.evidence_id,sample.one.evidence_id);
await send(sample.detail);
assert.match(frame().text,/广告组逐日表现.*920000000000012/);
assert.match(frame().text,/2026-12-13.*2026-12-07/);
const n=requests.length;
press('promo-back');press('promo-back');
assert.equal(requests.length,n);assert.equal(main.scrollTop,720);
assert.equal(document.activeElement,origin);
assert.equal(element('window-30').attrs['aria-pressed'],'true');
assert.match(main.text,/\$10\.57/);
assert.doesNotMatch(element('campaign-list').text,/\$25\.20/);
press('product-daily');
for(const key of ['window','campaign_id','profile_id','evidence_id'])assert.equal(last().params[key],undefined);
""")

    def test_no_match_changed_parent_and_aborted_navigation_never_expand_scope(self):
        self.scene(r"""
await enter();press('campaign-daily');
const n=requests.length;
await send(sample.empty);
assert.equal(requests.length,n);
assert.match(frame().text,/该活动与所选商品.*没有匹配记录/);
assert.ok(!element('promo-days',frame()));
press('promo-refresh');
assert.equal(last().params.campaign_id,campaign_id);
assert.equal(last().params.evidence_id,undefined);
const bad=structuredClone(sample.one);
bad.items[0].campaign_id='99';
await send(bad);
assert.ok(frame().find(x=>x.attrs.role==='alert'));
assert.equal(requests.length,n+1);
for(const change of [
 d=>d.evidence_id='b'.repeat(64),d=>d.campaign_id='98',d=>d.child_asin='B000000001',
 d=>d.items[0].metrics.cost='10.57',d=>d.items[0].metrics.orders=12
]){
 press('promo-refresh');await send(sample.one);
 const crossed=structuredClone(sample.groups);change(crossed);
 await send(crossed);
 assert.ok(frame().find(x=>x.attrs.role==='alert'),String(change));
}
press('promo-refresh');const stale=last();press('promo-back');
const count=requests.length;
stale.finish(sample.one);await step();
assert.ok(stale.signal.aborted);assert.equal(requests.length,count);
assert.ok(element('promo-report').hidden);assert.equal(element('promo-report').text,'');
""")

    def test_full_openapi_coverage_keeps_only_the_global_product_report(self):
        self.scene(r"""
await enter(true);
assert.ok(!element('partial-product-reports')&&!element('campaign-daily'));
assert.ok(element('product-daily'));
assert.equal(requests.length,2);
""")

    def test_openapi_day_coverage_alone_cannot_hide_an_independent_campaign_report(self):
        self.scene(r"""
for(const change of [
  {coverage_status:'NO_MATCH',metrics:null},
  {coverage_status:'COMPLETE',metrics:{spend:null,ad_sales:'5',observed_days:7}},
  {coverage_status:'COMPLETE',metrics:{spend:'0',ad_sales:null,observed_days:7}},
  {coverage_status:'UNAVAILABLE',metrics:null,product_coverage:null}
]){
  await enter(true,change);
  const control=element('campaign-daily');assert.ok(control);
  assert.ok(element('brand-allocation'));assert.ok(!element('brand-from-list'));
  if(change.coverage_status==='NO_MATCH')assert.match(main.text,/OpenAPI · 已取日无匹配/);
  if(change.metrics?.spend===null)assert.match(main.text,/OpenAPI · 花费未返回/);
  if(change.metrics?.ad_sales===null)assert.match(main.text,/OpenAPI · 归因销售额未返回/);
  const previous=requests.length;
  press('campaign-daily');
  assert.equal(last().path,'/api/v2/ads/product-performance-evidence');
  assert.deepEqual(last().params,{store_id,release_id:String(release_id),category,start_date,end_date,
    child_asin,parent_asin,profile_id:sample.profile,ad_type:'SP',campaign_id,unassigned:'false',
    level:'campaigns',page:'1',page_size:'20'});
  await send(sample.one);await send(sample.groups);assert.match(frame().text,/\$25\.20/);
  press('promo-back');assert.equal(requests.length,previous+2);
  assert.equal(document.activeElement,control);assert.doesNotMatch(element('campaign-list').text,/\$25\.20/);
}
await enter(true,{coverage_status:'COMPLETE',metrics:{spend:'0',ad_sales:'0',observed_days:7}});
assert.ok(!element('campaign-daily'));assert.match(main.text,/\$0\.00/);
""")

    def test_brand_row_opens_same_product_drawer_without_fabricating_product_amounts(self):
        self.scene(r"""
await enter();
assert.equal(requests.length,2);
assert.ok(!element('campaign-daily')&&!element('partial-product-reports'));
assert.ok(element('brand-allocation'));
assert.ok(!element('brand-from-list'));
assert.match(main.text,/SB \/ SBV 按商品分摊/);
assert.doesNotMatch(main.text,/缺商品级报表/);
press('brand-allocation');
const drawer=last();
assert.equal(drawer.path,'/api/v2/ads/brand-allocation');
assert.deepEqual(drawer.params,{store_id,release_id:String(release_id),category,start_date,end_date,parent_asin,
 child_asin,unassigned:'false',page:'1',page_size:'20'});
await send(sample.first);
const report=element('brand-drawer',body);
assert.match(report.text,/本子体品牌分摊/);
assert.match(report.text,/整场金额/);
assert.match(report.text,/\$7.00/);
assert.equal(requests.length,3);
""", sb=True)


ENTRY = r"""
const payload=sample.one||sample.first;
const {store_id,release_id,stage,category,start_date,end_date,parent_asin,child_asin,campaign_id}=payload;
const scope={store_id,release_id,stage,category,start_date,end_date,child_asin,parent_asin};
const element=(name,base=main)=>base.find(x=>x.attrs['data-vp']===name);
const press=(name,base)=>{const control=element(name,base);assert.ok(control,name);control.handlers.click();};
const frame=()=>element('promo-report').childNodes.find(x=>x.className==='vp-promo-page'&&!x.hidden);
async function answer(window,full=false,changes={}){
 const values={spend:'10.57',observed_days:1,display:{acos:'12.10',roas:'8.26'}};
 const ad={profile_id:sample.profile||'711',campaign_id:campaign_id||'811',ad_type:sample.one?'SP':'SB',
   name:'测试活动',child_asins:[child_asin],parent_asins:[parent_asin],metrics:null};
 if(sample.one){
   ad.product_coverage={requested_days:7,available_days:full?7:1,empty_days:0};
   if(full)ad.metrics=values;else ad.observed_metrics=values;
 }
 await sendAds('campaigns',{meta:{...scope,window},page:1,page_size:25,total:1,items:[{...ad,...changes}]});
}
async function enter(full=false,changes={}){
 window.PilotV6Products.open({...scope,level:'child',asin:child_asin,boundParent:parent_asin,tab:'campaigns'});
 await send({meta:scope,page:1,total:1,level:'child',items:[{title:'黑色面盆龙头',child_asin,parent_asin,
   values:sample.one?{ads_sp_cost:'25.20'}:{shared_ads_sb_cost:'7',shared_ads_sbv_cost:'14'},display:{},sources:{}}]});
 await answer(7,full,changes);
}
"""
