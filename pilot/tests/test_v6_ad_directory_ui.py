"""Run the actual product UI against serialized, release-pinned campaign fixtures."""
import json
import shutil
import unittest
from unittest.mock import patch

import test_v6_campaigns as fixtures
import test_v6_products_ui as ui
import v6_campaigns as ads


@unittest.skipUnless(shutil.which("node"), "Requires Node.js")
class AdDirectoryUi(unittest.TestCase):
    _run_ui = ui.ProductUiTests._run_ui

    def run_ads(self, scenario, *, intraday=False):
        f = fixtures
        ctx = dict(store_id="demo", sid=1, scope_id="test", published=f.STAMP, stage="preview",
                   first=f.A, last=f.B, release_id=17)
        mocks = dict(current=ctx, snapshots=f.SOURCES, _negative_refs={}, _profiles=[f.P], _entities=f.SETTINGS,
                     _parents={}, _report_rows=(f.SALES, f.EVENTS, [f.receipt(f.A), f.receipt(f.B)]),
                     _combined_counts=f.COUNTS)
        if intraday:
            ctx["published"] = f.STAMP - ads.DAY
            live = (*f.SALES[1][:5], f.PARENT, *f.SALES[1][6:])
            mocks["_report_rows"] = ([f.SALES[0],live],[],[f.receipt(f.A),f.intraday_receipt()])
        for name, value in mocks.items():
            self.enterContext(patch.object(ads, name, return_value=value))

        def directory(level, **extra):
            opts = ads.Options(parent_asin=f.PARENT, page_size=25, **extra)
            return json.loads(ads.response(ads.directory(None, level, opts)).body)

        campaigns = directory("campaigns", summary_only=True)
        groups = directory("groups", ad_type="SP", profile_id=f.P, campaign_id=f.C)
        self.assertEqual((campaigns["total"], groups["total"]), (1, 1))
        raw = json.dumps([campaigns, groups], ensure_ascii=False, allow_nan=False)
        self._run_ui("const [campaigns,groups]=" + raw + ";\n" + START + scenario)

    def test_live_activity_group_and_export_keep_the_observed_scope(self):
        self.run_ads(r"""
          let blob;
          URL.createObjectURL=x=>{blob=x;return 'blob:offline'};
          Element.prototype.click=function(){};
          async function csv(){
            blob=null;
            await marked('export-ads').handlers.click();
            assert.ok(blob);
            return await blob.text();
          }
          await home(campaigns);
          assert.match(main.text,/含盘中回执/);
          assert.match(main.text,/OpenAPI · 盘中小计/);
          assert.match(main.text,/\$4\.33/);
          assert.doesNotMatch(main.text,/缺 [0-9]+ 天回执/);
          const live=await csv();
          assert.match(live,/"盘中小计","2","4.33"/);
          assert.doesNotMatch(live,/完整回执/);
          click('查看广告组');
          await send(groups);
          assert.match(marked('group-list').text,/OpenAPI · 盘中小计/);
          assert.match(marked('group-list').text,/\$4\.33/);

          const mixed=structuredClone(campaigns);
          mixed.coverage.reports[0].state='missing';
          mixed.items[0].product_coverage.available_days=1;
          mixed.items[0].observed_metrics.spend='3.12';
          await home(mixed);
          assert.match(main.text,/盘中小计 · 缺 1 天回执/);
          assert.match(await csv(),/"盘中小计 · 缺 1 天回执","1","3.12"/);

          const empty=structuredClone(campaigns), ad=empty.items[0];
          empty.coverage.reports[1].state='empty';
          Object.assign(ad.product_coverage,{empty_days:1,intraday_empty_days:1});
          ad.observed_metrics.spend='1.21';
          await home(empty);
          assert.match(main.text,/小计 · 盘中空回执/);
          assert.match(await csv(),/"小计 · 盘中空回执","2","1.21"/);
          Object.assign(ad,{observed_metrics:null,coverage_status:'NO_MATCH'});
          await home(empty);
          assert.match(main.text,/OpenAPI · 盘中空回执/);
          assert.doesNotMatch(main.text,/\$0\.00|缺 [0-9]+ 天回执/);
          assert.match(await csv(),/"盘中空回执","2","",""/);
        """, intraday=True)

    def test_live_receipt_rejects_inconsistent_directory_amounts_or_dates(self):
        self.run_ads(r"""
          for(const mutate of [
            d=>{d.items[0].coverage_status='COMPLETE';d.items[0].metrics=d.items[0].observed_metrics;},
            d=>delete d.items[0].product_coverage.intraday_days,
            d=>d.items[0].product_coverage.intraday_empty_days=1,
            d=>d.coverage.reports[1].reason=null,
            d=>d.coverage.reports[1].day=d.meta.start_date,
            d=>d.coverage.reports[1].scope_id=null,
          ]){
            const crossed=structuredClone(campaigns);mutate(crossed);
            await home(crossed);
            assert.ok(marked('campaign-list').find(x=>x.attrs.role==='alert'));
            assert.ok(!marked('export-ads'));
            assert.doesNotMatch(main.text,/\$4\.33/);
          }
        """, intraday=True)

    def test_campaign_group_wire_scope_and_wrong_window(self):
        self.run_ads(r"""
          await home(campaigns);
          assert.ok(main.text.includes('$1.21'));
          click('查看广告组');
          assert.equal(last().params.window,'7');
          await send(groups);
          assert.ok(main.text.includes('查看投放设置'));
          for(const wrong of [{window:30},{unassigned:true},{category:'unclassified'},{ad_type:'SP'},
                {metric_scope:'observed'},{coverage_status:'PARTIAL'},{level:'groups'},{summary_only:false},
                {timezone:'UTC'},{currency:'EUR'},{published_at:null},{membership_digest:'x'},
                {profile_id:groups.meta.profile_id},{campaign_id:groups.meta.campaign_id}]){
            await home({...campaigns,meta:{...campaigns.meta,...wrong}});
            assert.ok(!main.text.includes('$1.21'),JSON.stringify(wrong));
            assert.ok(body.find(x=>x.attrs.role==='alert'));
          }
          await home({...campaigns,items:[{...campaigns.items[0],parent_asins:['A000000003']}]});
          assert.ok(!main.text.includes('$1.21'));
          await home(campaigns);
          click('查看广告组');
          await send({...groups,items:[{...groups.items[0],campaign_id:'333'}]});
          assert.ok(!main.text.includes('查看投放设置'));
        """)

    def test_missing_campaign_membership_and_relevant_receipts_are_not_zero_activity(self):
        self.run_ads(r"""
          const blank={...campaigns,total:0,items:[]};
          const slot=()=>marked('campaign-list');
          const title=()=>slot().find(x=>x.tag==='strong'&&x.text==='活动列表').parent.text;
          const checkGap=()=>{
            assert.match(slot().text,/无法据此判断该商品是否投放/);
            assert.doesNotMatch(slot().text,/0 个活动|共 0 条|当前筛选无匹配活动/);
          };
          await home({...blank,coverage:{profiles:[],settings:[],reports:[]}});
          assert.match(title(),/未取得活动依据/);
          assert.ok(marked('product-daily'));
          checkGap();
          const coverage=structuredClone(campaigns.coverage);
          const ids=[48,50,54,57,60,62];
          for(const r of coverage.settings){
            if(ids.includes(r.endpoint_id)){
              Object.assign(r,{state:'captured',batch_id:'campaign-'+r.endpoint_id,
                observed_at:m.start_date+'T08:00:00-08:00',pages:1,observed_days:[m.start_date]});
            }else Object.assign(r,{state:'missing',batch_id:null});
          }
          // Unavailable negatives, group names and all operation logs are not
          // gaps in a plain campaign lookup. A verified empty report counts.
          coverage.reports[0].state='empty';
          coverage.reports.push({...coverage.reports[0],endpoint:'/pb/openapi/newad/apiLogStandard',
            variant:'campaigns',state:'missing',batch_id:null});
          assert.equal(coverage.full_coverage,false);
          assert.equal(coverage.account_inventory_verified,false);
          await home({...blank,coverage});
          assert.match(title(),/当前筛选无匹配活动/);
          assert.doesNotMatch(slot().text,/活动覆盖不完整|未取得活动依据/);
          for(const bad of [
            c=>c.settings.find(x=>x.endpoint_id===54).state='conflict',
            c=>c.settings.find(x=>x.endpoint_id===62).batch_id=null,
            c=>Object.assign(c.settings.find(x=>x.endpoint_id===57),
              {observed_at:'2026-12-08T01:30:03-08:00',observed_days:['2026-12-08']}),
            c=>c.settings.find(x=>x.endpoint_id===48).profile_id='999',
            c=>c.reports[0].state='intraday_only',
            c=>c.reports[0].profile_id='999',
            c=>c.reports[0].scope_id=null,
            c=>c.reports[0].day=c.reports[1].day,
          ]){
            const copy=structuredClone(coverage);bad(copy);
            await home({...blank,coverage:copy});
            assert.match(title(),/活动覆盖不完整/,String(bad));
            checkGap();
          }
          await home(campaigns);
          assert.match(title(),/已匹配 1 个活动 · 活动覆盖不完整/);
          assert.ok(slot().text.includes('$1.21'));
          assert.ok(marked('export-ads'));
          await home({...campaigns,coverage});
          assert.match(title(),/1 个活动/);
          assert.doesNotMatch(title(),/活动覆盖不完整/);
          const control=slot().find(x=>x.attrs['aria-label']==='广告类型');
          control.value='SB';control.onchange();
          assert.equal(last().params.ad_type,'SB');
          const brandOnly=structuredClone(coverage);
          brandOnly.settings=brandOnly.settings.filter(x=>[54,57].includes(x.endpoint_id));
          brandOnly.reports=[];
          await send({...blank,meta:{...m,ad_type:'SB'},coverage:brandOnly});
          assert.match(title(),/当前筛选无匹配活动/);
          assert.doesNotMatch(slot().text,/活动覆盖不完整|未取得活动依据|SP 推广商品逐日回执/);
        """)

    def test_linked_page_day_can_precede_the_final_receipt_and_cannot_widen_scope(self):
        self.run_ads(r"""
          const coverage=structuredClone(campaigns.coverage),after='2026-12-08';
          for(const r of coverage.settings){
            if([48,50,54,57,60,62].includes(r.endpoint_id))Object.assign(r,{
              state:'captured',batch_id:'source-'+r.endpoint_id,pages:2,
              observed_at:after+'T00:03:00-08:00',observed_days:[m.end_date,after]});
          }
          const title=()=>marked('campaign-list').find(x=>x.tag==='strong'&&x.text==='活动列表').parent.text;
          const ok=()=>assert.doesNotMatch(title(),/活动覆盖不完整|未取得活动依据/);
          const gap=()=>assert.match(title(),/活动覆盖不完整/);
          const blank={...campaigns,coverage,total:0,items:[]};
          await home(blank);ok();
          const source=coverage.settings.find(r=>r.endpoint_id===50);
          source.observed_at=m.end_date+'T23:55:39-08:00';
          for(const days of [[],[after],[m.start_date,m.start_date],[m.end_date,m.start_date],null]){
            source.observed_days=days;await home(blank);gap();
          }
          delete source.observed_days;
          await home(blank);gap();
          source.pages=1;await home(blank);ok();
          source.pages=2;source.observed_days=[];source.observed_at=after+'T00:03:00-08:00';
          const item=structuredClone(campaigns.items[0]);
          const link={source:'snapshot',snapshot_batch_id:source.batch_id,parent_asin:m.parent_asin,
            child_asin:item.child_asins[0],observed_days:[m.end_date]};
          const show=extra=>home({...campaigns,coverage,items:[{...item,links:[{...link,...extra}]}]});
          await show({});ok();
          for(const bad of [{source:'report'},{snapshot_batch_id:'foreign'},{parent_asin:'A111111111'},{child_asin:'B333333333'},
            {observed_days:[after]}]){
            await show(bad);gap();
          }
          source.state='empty';await show({});gap();
          source.state='conflict';await show({});gap();
        """)

    def test_group_configuration_and_serving_status_cannot_override_parent_campaign(self):
        self.run_ads(r"""
          const campaign=campaigns.items[0],group=groups.items[0];
          const parent=groups.campaigns[group.campaign_ref];
          for(const snap of [campaign.snapshot,parent]){
            snap.state='paused';snap.serving_status='CAMPAIGN_PAUSED';
            snap.placement_adjustments=[{placement:'placementTop',percentage:'0'}];
          }
          Object.assign(group.snapshot,{state:'enabled',serving_status:'AD_GROUP_ELIGIBLE',default_bid:'0'});
          group.state='enabled';
          await home(campaigns);
          assert.match(marked('campaign-status').text,/活动状态 已暂停/);
          marked('campaign-settings').handlers.click();
          const modal=()=>body.find(n=>n.tag==='dialog');
          assert.match(modal().text,/活动配置状态已暂停.*活动投放状态原文CAMPAIGN_PAUSED.*活动预算快照.*\$12\.10/);
          assert.match(modal().text,/活动广告位快照.*0%/);
          modal().oncancel({preventDefault(){}});
          click('查看广告组');await send(groups);
          const cell=marked('group-status').parent.text;
          assert.match(cell,/组状态 已启用.*所属活动 已暂停/);
          marked('settings').handlers.click();
          const panel=marked('panel-settings');
          assert.match(panel.text,/活动配置状态已暂停.*活动投放状态原文CAMPAIGN_PAUSED/);
          assert.match(panel.text,/广告组配置状态已启用.*广告组投放状态原文AD_GROUP_ELIGIBLE/);
          assert.match(panel.text,/活动预算快照.*\$12\.10.*组默认出价\$0\.00.*活动广告位快照.*0%/);
        """)

    def test_unknown_spend_filter_follows_the_metric_basis(self):
        self.run_ads(r"""
          await home(campaigns);
          for(const observed of [false,true]){
            click('高级筛选');
            const observedControl=marked('observed-metrics'),spend=marked('spend-state');
            spend.value='UNKNOWN';observedControl.checked=observed;observedControl.onchange();
            const label=observed?'无可用花费':'缺完整区间花费';
            assert.ok(marked('spend-basis').text.includes(label));
            spend.closest('.vp-filter-grid').onsubmit({preventDefault(){}});
            assert.equal(last().params.metric_scope,observed?'observed':'complete');
            assert.equal(last().params.spend_state,'UNKNOWN');
            assert.ok(marked('campaign-list').text.includes(label+' ×'));
            await send({...campaigns,meta:{...m,metric_scope:last().params.metric_scope},items:[],total:0});
          }
        """)

    def test_export_and_pager_reject_drift_and_keep_old_compatible_receipts(self):
        self.run_ads(r"""
          let writes=0;
          Element.prototype.click=function(){if(this.tag==='a')writes++;};
          const otherDigest='a'.repeat(64);
          const legacy=structuredClone(campaigns);
          delete legacy.meta.membership_digest;
          const changed=structuredClone(campaigns);
          changed.meta.membership_digest=otherDigest;
          const newer=structuredClone(campaigns);
          newer.coverage.reports[0].batch_id='another-receipt';
          const exportWith=async (a,b,ok)=>{
            await home(slice(a,1));
            const before=writes, download=marked('export-ads');
            download.handlers.click();
            assert.equal(last().params.page,'2');
            await send(slice(b,2));
            assert.equal(writes,before+Number(ok));
            if(!ok)assert.ok(download.text.includes('中断'));
          };
          await exportWith(campaigns,campaigns,true);
          await exportWith(legacy,legacy,true);
          await exportWith(campaigns,changed,false);
          await exportWith(campaigns,newer,false);
          await exportWith(campaigns,legacy,false);
          await exportWith(legacy,campaigns,false);
          await home(slice(campaigns,1));
          click('下一页');
          await send(slice(changed,2));
          assert.ok(main.text.includes('分页期间'));
          assert.ok(!main.text.includes('第26项'));
          await home(campaigns);
          click('查看广告组');
          await send(slice(groups,1));
          assert.equal(last().params.campaign_id,groups.meta.campaign_id);
          marked('group-list').find(x=>x.attrs['data-vp']==='next').handlers.click();
          await send(slice({...groups,meta:{...groups.meta,membership_digest:otherDigest}},2));
          assert.ok(main.text.includes('分页期间'));
        """)

    def test_search_and_group_name_do_not_lose_scopes_on_next_page(self):
        self.run_ads(r"""
          await home(campaigns);
          const form=main.find(x=>x.className==='vp-search');
          form.firstElementChild.value='fixed phrase';
          form.onsubmit({preventDefault(){}});
          assert.equal(last().params.search,'fixed phrase');
          const search={...campaigns,meta:{...campaigns.meta,summary_only:false}};
          await send(slice(search,1));
          click('下一页');
          assert.equal(last().params.search,'fixed phrase');
          await send(slice(search,2));
          assert.ok(main.text.includes('第26项'));
          click('查看广告组');
          const selected={...groups,meta:{...groups.meta,campaign_id:last().params.campaign_id}};
          await send(slice(selected,1));
          const nested=marked('group-list').find(x=>x.className==='vp-search');
          nested.firstElementChild.value='精准';
          nested.onsubmit({preventDefault(){}});
          assert.equal(last().params.group_name,'精准');
          await send(slice(selected,1));
          marked('group-list').find(x=>x.attrs['data-vp']==='next').handlers.click();
          assert.equal(last().params.group_name,'精准');
          assert.equal(last().params.campaign_id,selected.meta.campaign_id);
          await send(slice(selected,2));
          assert.ok(marked('group-list').text.includes('第26项'));
        """)


START = r"""
const op=window.PilotV6Products, m=campaigns.meta;
const context={level:'parent',asin:m.parent_asin,tab:'campaigns',store_id:m.store_id,
  stage:m.stage,release_id:m.release_id,start_date:m.start_date,end_date:m.end_date,category:m.category};
const marked=k=>body.find(x=>x.attrs['data-vp']===k);
async function home(data){
  op.open(context);
  await send({meta:context,level:'parent',total:1,items:[{parent_asin:m.parent_asin,title:'Product'}]});
  assert.equal(last().path,'/api/v2/ads/campaigns');
  assert.equal(last().params.window,'7');
  assert.equal(last().params.ad_type,'ALL');
  await send(data);
}
function slice(data,page){
  const group=data.meta.level==='groups', total=26;
  return {...data,page,total,items:Array.from({length:page===1?25:1},(_,i)=>{
    const n=(page-1)*25+i+1;
    return {...data.items[0],name:'第'+n+'项',
      campaign_id:group?data.meta.campaign_id:String(900+n),
      ad_group_id:group?String(110+n):null};
  })};
}
"""
