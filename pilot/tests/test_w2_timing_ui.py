"""Offline PC observations: a paused campaign still has inspectable history."""
from unittest import TestCase, skipIf

import test_v6_timing_activity_ui as activity
import test_v6_timing_roster_ui as ui


FIXTURE = r"""()=>{
  const t=data.templates[0],c=t.campaigns[0];
  c.template_fields={base_value_type:1,range_type:1,base_strategy:0,base_bid:'0.33',
    base_top_percentage:null,base_product_page_percentage:'0',base_rest_search_percentage:null};
  c.campaign_status='PAUSED';
  c.serving_status='CAMPAIGN_PAUSED';
  const proof={...c.template_fields,base_budget:c.base_budget};
  for(const k of ['name','status','template_type','is_valid','timezone','start_date','end_date'])
    proof[k]=t[k];
  window.asked=[];
  window.fetch=async url=>{
    const path=new URL(url,'https://offline.invalid');
    const q=Object.fromEntries(path.searchParams);
    asked.push([path.pathname,q]);
    const events=(day,minute)=>({day,received_at:pin.published_at,
      events:[{at:day+'T06:'+minute+':15-08:00',before:'1.00',after:'20'}]});
    const out={...q,release_id:pin.release_id,stage:pin.stage,published_at:pin.published_at,
      observed_at:c.observed_at,campaign_status:c.campaign_status,daily_budget:c.daily_budget,
      timezone:t.timezone,currency:'USD',binding_source:'lingxing-mcp',
      log_source:'lingxing-openapi',function_name:'TimingTactics',applied_template:proof,
      status:'observed',days:[events('2026-12-22','05'),events('2026-12-19','04')],
      patterns:[{earliest:'06:04',latest:'06:05',before:'1',after:'20.00',days:2,count:2}]};
    if(window.badPattern)out.patterns[0].days=7;
    return {ok:true,json:async()=>out};
  };
}"""


@skipIf(ui.sync_playwright is None, "requires offline Chromium")
class StrategyUI(TestCase):
    @classmethod
    def setUpClass(cls):
        ui.TimingRoster.setUpClass.__func__(cls)

    tearDown = ui.TimingRoster.tearDown

    def test_only_on_demand_and_window_must_match_its_actual_changes(self):
        activity.TimingActivityUI.setUp(self)
        self.p.add_script_tag(path=ui.STATIC/"timing-strategy.js")
        self.p.evaluate(FIXTURE)
        self.open.click()
        trigger = self.modal.get_by_role("button",name="实测时段")
        trigger.wait_for()
        self.assertEqual(self.p.evaluate("asked"),[])
        self.p.emulate_media(reduced_motion="no-preference")
        self.p.evaluate("""()=>{
          const btn=document.querySelector('.tr-pattern');
          btn.addEventListener('click',()=>{
            const start=performance.now();
            window.framesObserved=new Promise(resolve=>{
              const stamps=[];
              function record(t){
                stamps.push(t);
                if(t-start<260)requestAnimationFrame(record);
                else resolve(stamps.slice(1).map((v,i)=>v-stamps[i]).sort((a,b)=>a-b));
              }
              requestAnimationFrame(record);
            });
          },{once:true});
        }""")
        trigger.click()
        evidence=self.modal.locator(".tr-history")
        evidence.locator("h4").wait_for()
        self.assertIn("已暂停",evidence.inner_text())
        self.assertIn("06:04–06:05",evidence.inner_text())
        self.assertIn("2 天，共 2 次",evidence.inner_text())
        self.assertIn("尚未取得",evidence.inner_text())
        intervals=self.p.evaluate("window.framesObserved")
        if intervals:
            print("Timing opening frame intervals (ms)",len(intervals),
                  "median",round(intervals[len(intervals)//2],2),"max",round(max(intervals),2))
        (path, args), = self.p.evaluate("asked")
        self.assertEqual(path,"/api/v2/ads/timing-strategy")
        self.assertEqual(args,dict(campaign_id=activity.cid(0),observed_day=ui.DAY,template_key="a"*64,
                                   release_id=str(ui.PIN["release_id"]),store_id=ui.PIN["store_id"]))
        trigger.click()
        self.p.evaluate("window.badPattern=true")
        trigger.click()
        evidence.get_by_text("无法核实本版实测时段",exact=False).wait_for()
        self.assertNotIn("7 天",evidence.inner_text())
        self.p.emulate_media(reduced_motion="reduce")
        self.p.evaluate("window.badPattern=false")
        evidence.get_by_role("button",name="重新读取").click()
        evidence.locator("h4").wait_for()
        self.assertEqual(evidence.locator("td").get_attribute("aria-busy"),"false")
        self.assertEqual(evidence.evaluate("n=>n.getAnimations({subtree:true}).length"),0)
        self.assertEqual(self.p.evaluate("asked.length"),3)
        trigger.click()
        self.assertFalse(evidence.count())
        self.assertEqual(trigger.get_attribute("aria-expanded"),"false")
