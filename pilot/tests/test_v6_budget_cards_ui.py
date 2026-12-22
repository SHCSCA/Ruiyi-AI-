"""Exercise the real PC activity list and CSV without network access."""
import csv
import io
import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1] / "static" / "v6"
FIXTURE = r"""
() => {
  const child='B0QA000014',parent='B0QA000018',profile='123456789012345678';
  const day='2026-11-01', scope={store_id:'GOTONOVO-US',start_date:day,end_date:day,
    release_id:1000000198,stage:'preview',category:'ALL',published_at:day+'T02:30:00-08:00'};
  const product={child_asin:child,parent_asin:parent};
  window.RuiyiFocus={enabled:true,release_kind:'focus',children:[child],parents:[parent]};
  window.calls=[];
  window.bad=false;
  window.patchRow=()=>{};
  window.total=4;
  window.files=[];
  let content;
  URL.createObjectURL=blob=>{content=blob;return 'blob:offline'};
  HTMLAnchorElement.prototype.click=function(){files.push(content.text())};
  window.fetch=async (url,options)=>{
    const u=new URL(url,'https://offline.invalid'), q=Object.fromEntries(u.searchParams);
    const path=u.pathname.replace('/api/v2/','');
    calls.push(path);
    if(options.method&&options.method!=='GET')throw Error('unexpected write');
    const reply=d=>({ok:true,status:200,json:async()=>structuredClone(d)});
    if(path==='products')return reply({meta:scope,level:'child',total:1,
      items:[{...product,title:'示例商品',category:'shower',values:{}}]});
    const groups=path==='ads/groups';
    if(!groups&&path!=='ads/campaigns')throw Error('unexpected route');
    const page=+q.page,page_size=+q.page_size,offset=(page-1)*page_size,n=groups?1:window.total;
    const base={...scope,...product,category:'ALL',profile_id:q.profile_id??null,
      level:groups?'groups':'campaigns',ad_type:'SP',campaign_id:q.campaign_id??null,published_at:day+'T02:30:00.123456-08:00',
      timezone:'America/Los_Angeles',currency:'USD',window:+q.window,unassigned:false,
      coverage_status:'ALL',metric_scope:'complete',summary_only:!groups};
    const items=Array.from({length:Math.min(n-offset,page_size)},(_,i)=>{
      const ix=i+offset,cid=q.campaign_id||String(500000000000000+ix);
      const template={source:'lingxing-mcp',phase:'snapshot',observed_at:day+'T01:49:01-07:00',
        base_budget:'20.0000',serving_status:'CAMPAIGN_OUT_OF_BUDGET'};
      const budget_context={release_id:scope.release_id,campaign_id:cid,profile_id:profile,
        day,observed_at:day+'T01:08:30-08:00',currency:'USD',timezone:base.timezone,
        source:'lingxing-openapi',daily_budget:'1.00',template};
      const item={campaign_id:cid,profile_id:profile,ad_type:'SP',ad_group_id:groups?'987':null,
        parent_asins:[parent],child_asins:[child],state:'enabled',links:[],budget_context,
        name:groups?'示例广告组':ix===0?'黑色-手动-词组':'长名称的广告活动 Shower Faucet Set with Handheld Shower Matte Black',
        snapshot:{budget:{amount:'99999.00'},observed_at:budget_context.observed_at,relative_to_period:'within'},
        product_coverage:{requested_days:1,available_days:1},coverage_status:'COMPLETE',
        metrics:{observed_days:1,spend:'123.45',ad_sales:'781.20',orders:2,units:3,display:{acos:'15.80',roas:'6.33'}}};
      if(!groups){
        if(ix===1){
          item.budget_context=null;
          item.observed_metrics=item.metrics;
          item.metrics=null;
          item.product_coverage={requested_days:1,available_days:0};
        }
        if(ix===2)Object.assign(budget_context,{daily_budget:'0',template:null});
        if(ix===3)Object.assign(template,{serving_status:'CAMPAIGN_STATUS_ENABLED',phase:'hour'});
        if(ix===25)Object.assign(template,{base_budget:'75.2500',phase:'refresh'});
        patchRow(item,ix,base);
      }
      return item;
    });
    return reply({meta:base,page,page_size,total:n,items,
      coverage:{profiles:[profile],reports:[],settings:[]}});
  };
  window.showList=()=>PilotV6Products.open({...scope,asin:child,level:'child',boundParent:parent,tab:'campaigns'});
}
"""


@unittest.skipIf(sync_playwright is None, "requires local Playwright")
class CampaignBudget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        try:
            cls.browser = pw.chromium.launch(headless=True, executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
        except Exception as e:
            if "Executable doesn't exist" in str(e):
                raise unittest.SkipTest("requires local Chromium")
            raise
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        context = self.browser.new_context(offline=True, service_workers="block", timezone_id="Asia/Shanghai",
                                           viewport={"width":1366,"height":868})
        self.addCleanup(context.close)
        self.faults = []
        context.route("**/*", lambda r: (self.faults.append("unexpected network"), r.abort()))
        self.page = page = context.new_page()
        page.on("pageerror", lambda e: self.faults.append(str(e)))
        page.set_default_timeout(2800)
        page.set_content('<main style="margin-left:250px;margin-right:18px"><section id="tab-adsdata"></section></main>')
        page.add_style_tag(path=ROOT / "products.css")
        for name in ("term-report.js","products.js"):
            page.add_script_tag(path=ROOT / name)
        page.evaluate(FIXTURE)
        self.cells=page.locator('[data-vp=campaign-budget]')

    def tearDown(self):
        self.assertEqual(self.faults,[])

    def show(self, patch=""):
        self.page.evaluate("()=>{"+patch+";showList();}")
        self.page.locator('[data-vp=export-ads]').wait_for()

    def export(self):
        self.page.locator('[data-vp=export-ads]').click()
        self.page.wait_for_function("files.length>0")
        text = self.page.evaluate("()=>files.shift()")
        self.assertNotIn("99999",text)
        return list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))

    def test_one_column_both_clocks_and_distinct_amounts_without_group_duplication(self):
        self.show("window.patchRow=(ad,i)=>{if(i===3)ad.budget_context.template.base_budget='12345.5000'}")
        p=self.page
        self.assertEqual(p.evaluate("calls"),["products","ads/campaigns"])
        self.assertEqual(self.cells.count(),4)
        first=self.cells.first
        self.assertEqual(first.locator("b").all_text_contents(),["$1.00","$20.00"])
        self.assertIn("观测时预算用尽",first.inner_text())
        self.assertEqual(first.locator("time").all_text_contents(),["11/01 01:08:30","11/01 01:49:01"])
        # Repeated Pacific 01:00. Keep both offsets even with a Shanghai client.
        self.assertIn("-08:00",first.locator("time").first.get_attribute("title"))
        self.assertIn("-07:00",first.locator("time").last.get_attribute("title"))
        self.assertEqual(self.cells.nth(1).inner_text(),"—")
        self.assertIn("$0.00",self.cells.nth(2).inner_text())
        self.assertIn("观测时可投放",self.cells.last.inner_text())
        self.assertIn("$12,345.50",self.cells.last.inner_text())
        self.assertNotIn("99999",p.locator("body").inner_text())
        for width in (1366,1540,1920):
            p.set_viewport_size({"width":width,"height":900})
            geometry=p.locator(".vp-with-budgets").evaluate("""node=>({
              overflow:node.scrollWidth-node.clientWidth,
              actions:[...node.querySelectorAll('.vp-ad-actions button')].every(v=>v.getBoundingClientRect().right<=node.getBoundingClientRect().right),
              amounts:[...node.querySelectorAll('[data-vp=campaign-budget] :is(b,time)')].every(v=>
                 v.offsetHeight<22&&v.scrollWidth<=v.clientWidth&&getComputedStyle(v).whiteSpace==='nowrap'),
              rows:[...node.querySelectorAll('[data-vp=campaign-budget]')].every(v=>v.scrollWidth<=v.clientWidth),
              headers:node.querySelectorAll('thead th').length
            })""")
            self.assertEqual(geometry,dict(overflow=0,actions=True,amounts=True,rows=True,headers=9),width)
        p.locator('[data-vp=expand-groups]').first.click()
        p.locator('[data-group-id="987"]').wait_for()
        self.assertEqual(self.cells.count(),4)
        self.assertEqual(p.locator(".vp-more:visible td").first.get_attribute("colspan"),"9")
        self.assertEqual(p.locator(".vp-more:visible th").count(),8)
        self.assertNotIn("分时基准",p.locator(".vp-more:visible").inner_text())
        self.assertEqual(p.evaluate("calls"),["products","ads/campaigns","ads/groups"])

    def test_export_includes_exact_sources_for_all_pages_and_never_the_unscoped_field(self):
        self.show("window.total=26")
        rows=self.export()
        self.assertEqual(len(rows),26)
        daily,base="OpenAPI 日预算 USD（不累加）","MCP 分时基准 USD（不累加）"
        self.assertEqual([r[daily] for r in rows[:3]],["1.00","","0"])
        self.assertEqual([r[base] for r in rows[:4]],["20.0000","","","20.0000"])
        self.assertEqual(rows[0]["日预算观测时间（美西）"],"2026-11-01T01:08:30-08:00")
        self.assertEqual(rows[0]["分时观测时间（美西）"],"2026-11-01T01:49:01-07:00")
        self.assertEqual(rows[0]["分时观测状态"],"观测时预算用尽")
        self.assertEqual(rows[2]["分时观测状态"],"")
        self.assertEqual(rows[25][base],"75.2500")
        self.assertEqual(self.page.evaluate("calls"),["products","ads/campaigns","ads/campaigns"])

    def test_mismatched_context_is_not_displayed_or_exported(self):
        self.show("""window.total=17;window.patchRow=(ad,i)=>{
          const b=ad.budget_context=structuredClone(ad.budget_context??{});
          const t=b.template;
          if(i===0)b.profile_id='567';
          if(i===1)b.release_id=123;
          if(i===2)b.campaign_id='123';
          if(i===3)b.source='wrong';
          if(i===4)b.day='2026-11-02';
          if(i===5)b.observed_at='2026-11-01T03:00:00-08:00';
          if(i===6)b.currency='CNY';
          if(i===7)b.daily_budget=-1;
          if(i===8)b.timezone='UTC';
          if(i===9)t.observed_at='2026-11-01T02:31:01-08:00';
          if(i===10)t.observed_at='2026-11-01T02:10:00-07:00';
          if(i===11)t.base_budget='-45.60';
          if(i===12)t.phase='unsupported';
          if(i===13)t.serving_status='enabled';
          if(i===14)t.source='wrong';
          if(i===15)t.observed_at='2026-10-31T02:10:00-07:00';
          if(i===16)t.base_budget='=123';
        }""")
        self.assertEqual(self.cells.count(),17)
        for text in self.cells.all_inner_texts()[:9]:
            self.assertEqual(text,"—")
        for text in self.cells.all_inner_texts()[9:]:
            self.assertIn("$1.00",text)
            self.assertNotIn("$20",text)
            self.assertNotIn("预算用尽",text)
        for i,r in enumerate(self.export()):
            self.assertEqual(r["OpenAPI 日预算 USD（不累加）"],"" if i<9 else "1.00")
            self.assertEqual(r["MCP 分时基准 USD（不累加）"],"")
            self.assertEqual(r["分时观测状态"],"")

    def test_old_ledger_remains_without_budget(self):
        self.show("window.patchRow=ad=>delete ad.budget_context")
        self.assertEqual(self.cells.count(),0)
        self.assertEqual(self.page.locator('.vp-results th').count(),8)
        self.assertNotIn("OpenAPI 日预算 USD（不累加）",self.export()[0])

    def test_wrong_publication_with_same_release_is_not_accepted(self):
        self.show("window.patchRow=(ad,i,m)=>m.published_at='2026-11-01T02:31:00.123456-08:00'")
        self.assertEqual(set(self.cells.all_inner_texts()),{"—"})
        self.assertTrue(all(not x["OpenAPI 日预算 USD（不累加）"] for x in self.export()))
