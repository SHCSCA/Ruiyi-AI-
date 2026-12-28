"""Synthetic SP and brand receipts with zero traffic/spend and pending conversions."""
import json
from pathlib import Path
import shutil
import unittest

import test_v6_brand_ui as brand
import test_v6_product_daily_ui as product
import test_v6_products_ui as ui


ROOT = Path(__file__).resolve().parents[1]


def sp_reports(test):
    import test_v6_mcp_product_routes as api

    case = api.ProductEvidence()
    test.addCleanup(case.doCleanups)
    case.setUp()
    case.members = [(day, api.CHILD, api.PARENT) for day in (api.FIRST, api.LAST)]
    case.selected[api.LAST] = api.partial(
        api.LAST, api.conversion(), api.priced("2", gid="83"), api.conversion("3", gid="84"),
        api.conversion("4", gid="85"), api.conversion("5", gid="85"),
        api.priced("6", cid="82", gid="86", cost="0", sales="0", units=0, orders=0))

    def read(**params):
        return case.read(parent_asin=api.PARENT, category="faucet", **params)

    one = read()
    pin = dict(evidence_id=one["evidence_id"])
    campaign = read(detail_id=one["items"][0]["id"], **pin)
    drill = dict(**pin, level="groups", campaign_id="81")
    groups = read(**drill)
    details = {x["ad_group_id"]: read(**drill, detail_id=x["id"]) for x in groups["items"]}
    case.selected[api.LAST] = api.partial(api.LAST, api.conversion(child=api.SIBLING), api.priced())
    outside = read()
    case.selected[api.LAST] = api.seal(api.LAST, 1)
    legacy = read()
    return dict(one=one, campaign=campaign, groups=groups, details=details, outside=outside, legacy=legacy)


def brand_reports(test):
    import test_v6_brand_routes as api

    case = api.BrandEvidence()
    test.addCleanup(case.doCleanups)
    case.setUp()
    case.products = [api.product(d, selected=("3.50", "7.00", "10.00", "14.00")) for d in (api.FIRST, api.LAST)]
    full = api.priced("84", name="真实零销售", cost="0", sales="0", orders=0, units=0)
    case.selected[api.LAST] = api.partial(
        api.LAST, api.conversion("81", name="跨天转化未齐"), api.conversion("82", name="仅盘中"),
        api.exposure("83", name="只含曝光"), full)

    def read(**params):
        return case.read(parent_asin=api.PARENT, category="faucet", **params)

    first = read()
    details = {x["campaign_id"]: read(detail_id=x["id"], evidence_id=first["evidence_id"])
               for x in first["items"]}
    case.selected[api.LAST] = api.partial(api.LAST, api.conversion("85", asins=[api.SIBLING]), full)
    outside = read()
    case.selected[api.LAST] = api.partial(api.LAST, api.conversion("82"), full)
    conversions = read()
    return dict(first=first, details=details, outside=outside, conversions=conversions)


@unittest.skipUnless(shutil.which("node"), "Requires Node.js")
class PartialConversionUI(unittest.TestCase):
    _run_ui = ui.ProductUiTests._run_ui

    def scene(self, kind, script):
        sample, entry = ((sp_reports(self), product.ENTRY) if kind == "sp" else
                         (brand_reports(self), brand.FLOW))
        files = ("term-report.js", "brand.js")
        modules = "\n".join((ROOT / "static/v6" / f).read_text("utf8") for f in files)
        self._run_ui(modules + "\nconst sample=" + json.dumps(sample) + ";\n" + entry + HELPERS + script)

    def test_sp_mixed_aggregate_campaign_groups_and_cost_reconciliation(self):
        self.scene("sp", r"""
await enter();await send(sample.one);
const scopeRow=id=>findRow(frame(),'ID '+id);
assert.match(scopeRow('81').text,/转化待返回/);
assert.deepEqual(cells(scopeRow('81')).slice(2,7),['12010','$7.20$0.72','——','—','——']);
assert.doesNotMatch(scopeRow('82').text,/转化待返回/);
assert.deepEqual(cells(scopeRow('82')).slice(4,6),['00','$0.00']);
const proof=frame().find(x=>x.className==='vp-promo-evidence');
proof.open=true;proof.ontoggle();
const receipt=findRow(proof,end_date);
assert.match(receipt.text,/转化待返回 4 行/);
assert.match(receipt.text,/一致/);
assert.match(receipt.text,/\$3\.60/);
press('promo-days',scopeRow('81'));await send(sample.campaign);
assert.match(findRow(frame(),end_date).text,/转化待返回 4 行/);
assert.deepEqual(cells(findRow(frame(),end_date)).slice(1,6),['605','$3.60$0.72','——','—','——']);
assert.match(findRow(frame(),start_date).text,/\$12.00/);
press('promo-back');press('promo-groups',scopeRow('81'));await send(sample.groups);
assert.match(scopeRow('82').text,/转化待返回/);
assert.match(scopeRow('82').text,/\$3\.60\$0\.72/);
assert.doesNotMatch(scopeRow('83').text,/转化待返回/);
assert.match(scopeRow('83').text,/\$12\.00/);
for(const id of ['82','84','85']){
  press('promo-days',scopeRow(id));
  await send(sample.details[id]);
  const latest=findRow(frame(),end_date);
  assert.match(latest.text,/盘中 · 转化待返回/);
  assert.deepEqual(cells(latest).slice(1,6),['00','$0.00—','——','—','——']);
  filter(frame(),'日报日期筛选','conversion');
  assert.ok(!findRow(frame(),start_date));
  assert.ok(findRow(frame(),end_date));
  press('promo-back');
}
press('promo-refresh');await send(sample.outside);
assert.doesNotMatch(frame().text,/转化待返回/);
assert.match(frame().text,/\$7.20/);
const old=structuredClone(sample.legacy);delete old.partial_days;
for(const r of [...old.days,...old.items]){
  delete r.partial_report;delete r.conversion_pending_rows;delete r.conversion_pending_days;
}
press('promo-refresh');await send(old);assert.match(frame().text,/\$7\.20/);
""")

    def test_sp_rejects_forged_zeros_counts_and_detail_substitutions(self):
        self.scene("sp", r"""
await enter();
const rejected=reason=>assert.ok(frame().find(x=>x.attrs.role==='alert'),String(reason));
for(const change of [
  d=>d.partial_days=0, d=>d.days[1].partial_report=false, d=>d.days[1].conversion_pending_rows='4',
  d=>d.days[0].conversion_pending_rows=1, d=>d.days[1].conversion_pending_rows--,
  d=>d.items[0].conversion_pending_rows=null,d=>d.items[0].conversion_pending_days=2,
  d=>d.items[0].metrics.cpc=null,d=>d.items[0].metrics.sales='0',
  d=>d.items[0].metrics.orders=0,d=>d.items[0].metrics.units=0,
  d=>d.items[0].metrics.roas='0',d=>d.items[0].metrics.acos='0'
]){
 const bad=structuredClone(sample.one);change(bad);await send(bad);rejected(change);press('promo-refresh');
}
for(const change of [
  x=>x.metrics.impressions=1,x=>x.metrics.cost=null,x=>x.metrics.clicks=1,
  x=>x.metrics.sales='0',x=>x.metrics.cpc='0',x=>x.conversion_pending_rows=0,
  x=>x.conversion_pending_rows=2,x=>x.partial_report=false
]){
  await send(sample.one);press('promo-groups',frame());await send(sample.groups);
  press('promo-days',findRow(frame(),'ID 84'));
  const bad=structuredClone(sample.details['84']);change(bad.items[0].days[1]);
  await send(bad);rejected(change);press('promo-refresh');
}
""")

    def test_brand_three_distinct_states_and_protected_store_comparison(self):
        self.scene("brand", r"""
await send(sample.first);
const listing=id=>findRow(target('campaigns'),'ID '+id);
assert.match(listing('81').text,/转化待返回/);
assert.deepEqual(cells(listing('81')).slice(3,6),['$3.60','—','— / —']);
assert.match(listing('82').text,/转化待返回/);
assert.deepEqual(cells(listing('82')).slice(3,6),['$0.00','—','— / —']);
assert.match(listing('83').text,/曝光 0 · 其余待返回/);
assert.deepEqual(cells(listing('83')).slice(3,6),['—','—','—']);
assert.doesNotMatch(listing('84').text,/待返回/);
assert.deepEqual(cells(listing('84')).slice(3,6),['$0.00','$0.00','0 / 0']);
assert.match(target('product').text,/\$7.00/);
target('store').open=true;target('store').ontoggle();
const latest=findRow(target('store'),end_date);
assert.match(latest.text,/部分指标待返回/);
assert.deepEqual(cells(latest).slice(2),['$5.60——','$8.00——','$15.00——','$1.50——']);
btn('campaign');await send(sample.details['81']);
const detailTable=target('campaign-days');
assert.match(findRow(detailTable,start_date).text,/\$12.00/);
assert.match(findRow(detailTable,end_date).text,/盘中 · 转化待返回/);
assert.deepEqual(cells(findRow(detailTable,end_date)).slice(3,6),['$0.00','—','— / —']);
filter(detailTable,'逐日范围','conversion');
assert.ok(!findRow(detailTable,start_date));assert.ok(findRow(detailTable,end_date));
btn('back');btn('reload');await send(sample.outside);
assert.doesNotMatch(target('campaigns').text,/转化待返回|只返回了 0 次曝光/);
btn('reload');await send(sample.conversions);
assert.match(target('campaigns').text,/转化待返回/);
assert.doesNotMatch(target('campaigns').text,/只返回了 0 次曝光/);
""")

    def test_brand_rejects_conflicting_counts_overlaps_and_zero_fills(self):
        self.scene("brand", r"""
for(const change of [
 d=>d.days[1].conversion_pending_rows=4,d=>d.days[1].conversion_pending_rows=1,
 d=>d.days[1].conversion_pending_rows=null,d=>d.items[0].conversion_pending_rows=0,
 d=>d.items[0].conversion_pending_days=null,d=>d.items[0].metrics.orders=0,
 d=>d.items[0].metrics.units=0,d=>d.items[0].metrics.sales='0',
 d=>d.days[1].store_comparison.campaign=d.days[0].store_comparison.campaign
]){
  const bad=structuredClone(sample.first);change(bad);await send(bad);
  assert.ok(target('retry'),String(change));btn('retry');
}
for(const change of [
 x=>x.exposure_only_rows=1,x=>x.conversion_pending_rows=0,x=>x.metrics.sales='0',
 x=>x.metrics.cost=null,x=>x.metrics.orders=0,x=>x.metrics.roas='0'
]){
  await send(sample.first);btn('campaign');
  const bad=structuredClone(sample.details['81']);change(bad.items[0].days[1]);await send(bad);
  assert.ok(target('retry'),String(change));btn('retry');
}
""")


HELPERS = r"""
const findRow=(root,key)=>root.find(x=>x.tag==='tr'&&x.text.includes(key));
const cells=row=>row.childNodes.map(td=>td.text);
const filter=(root,label,value)=>{
 const control=root.find(x=>x.tag==='select'&&x.attrs['aria-label']===label);
 control.value=value;control.onchange();
};
"""
