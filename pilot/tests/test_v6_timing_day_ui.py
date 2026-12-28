"""PC-only calendar navigation against an offline roster reader."""
import csv
from unittest import TestCase,skipIf

import test_v6_timing_roster_ui as ui


MOUNT="""()=>{
  const el=document.querySelector('#trigger');
  window.calls=[];window.replies={};window.fail=false;window.change=null;
  Object.assign(pin,{start_date:'2026-12-16',end_date:'2026-12-21',
    operating_window:{start_date:'2026-12-14',end_date:pin.day}});
  const sample=window.data;
  window.make=day=>{
    const d=structuredClone(sample),old=day!==undefined;
    d.first_day='2026-12-14';
    if(old)d.requested_day=day;
    if(day==='2026-12-21'){
      d.status='unavailable';d.templates=[];
    }else{
      d.observed_day=day||d.day;
      for(const t of d.templates)for(const c of t.campaigns){
        c.observed_at=d.observed_day+'T08:45:12-08:00';
        if(old)c.base_budget='15.0000';
      }
    }
    return d;
  };
  el.onclick=()=>PilotTimingRoster.open({pin,origin:el,campaignId:window.campaignId,readLogs:window.readLogs,
    onSelect:c=>window.selected=c,read:async(signal,day)=>{
      calls.push({day,signal});
      if(window.wait===day&&day)await new Promise(r=>window.resume=r);
      if(window.fail)throw Error('synthetic');
      const d=make(day);
      if(window.change&&day)change(d);
      return d;
    }});
}"""


@skipIf(ui.sync_playwright is None,"requires Playwright")
class TimingDayUI(TestCase):
    @classmethod
    def setUpClass(cls):
        ui.TimingRoster.setUpClass.__func__(cls)

    def setUp(self):
        ui.TimingRoster.setUp(self)
        self.p.evaluate(MOUNT)
        self.date=self.modal.get_by_label("美西观测日",exact=True)
        self.recent=self.modal.get_by_role("button",name="本版最近",exact=True)
        self.period=self.modal.get_by_role("button",name="区间末日",exact=True)

    tearDown=ui.TimingRoster.tearDown

    def test_single_day_campaign_uses_selected_binding_even_on_history_and_export(self):
        self.p.evaluate("""()=>{
          window.campaignId='91822222222000000';
          Object.assign(pin,{start_date:'2026-12-17',end_date:'2026-12-17',historyPinned:true});
          window.readLogs=async()=>{throw Error('unexpected log read')};
          window.change=d=>{d.templates[0].campaigns[0].serving_status='CAMPAIGN_PAUSED'};
        }""")
        self.open.click()
        self.assertEqual(self.p.evaluate("calls.map(c=>c.day)"),["2026-12-17"])
        self.assertEqual(self.date.input_value(),"2026-12-17")
        self.assertIn("已暂停",self.modal.locator(".tr-target").inner_text())
        self.assertIn("$15.00",self.modal.locator(".tr-target").inner_text())
        self.assertNotIn("$20.00",self.modal.inner_text())
        self.modal.get_by_role("button",name="当前商品",exact=True).click()
        with self.p.expect_download() as event:
            self.modal.get_by_role("button",name="导出绑定",exact=True).click()
        download=event.value
        self.assertIn("2026-12-17",download.suggested_filename)
        with download.path().open(encoding="utf-8-sig",newline="") as file:
            entry,=csv.DictReader(file)
        self.assertEqual((entry["观测时间（美西）"],entry["观测时活动状态"],entry["模板基准 USD"]),
                         ("2026-12-17T08:45:12-08:00","已暂停","15.0000"))
        self.recent.click()
        self.assertEqual(self.p.evaluate("calls.map(c=>c.day)"),["2026-12-17",None])
        self.assertIn("$20.00",self.modal.locator(".tr-target").inner_text())
        self.assertNotIn("已暂停",self.modal.inner_text())

    def test_single_missing_day_does_not_fall_back_but_directory_starts_with_latest(self):
        self.p.evaluate("()=>{pin.start_date=pin.end_date;window.campaignId='91822222222000000'}")
        self.open.click()
        self.assertIn("2026-12-21 当日暂无可核实",self.modal.inner_text())
        self.assertEqual(self.rows.count(),0)
        self.assertEqual(self.p.evaluate("calls.map(c=>c.day)"),["2026-12-21"])
        self.modal.get_by_role("button",name="关闭分时策略").click()
        self.p.evaluate("delete window.campaignId")
        self.open.click()
        self.assertEqual(self.p.evaluate("calls.map(c=>c.day)"),["2026-12-21",None])
        self.assertEqual(self.date.input_value(),ui.DAY)
        self.assertIn("$20.00",self.rows.first.inner_text())

    def test_selected_day_filters_and_exact_activity_do_not_change_ad_period(self):
        self.p.evaluate("window.campaignId='91822222222000000'")
        self.open.click()
        self.assertEqual(self.date.input_value(),ui.DAY)
        self.assertEqual(self.date.get_attribute("min"),"2026-12-14")
        self.assertEqual(self.date.get_attribute("max"),ui.DAY)
        self.assertIn("$20.00",self.rows.first.inner_text())
        self.modal.get_by_role("button",name="当前商品",exact=True).click()
        self.modal.get_by_role("searchbox").fill("龙头")
        self.date.fill("2026-12-18")
        self.assertIn("历史观测 2026-12-18",self.modal.inner_text())
        self.assertIn("原表现区间 2026-12-16 至 2026-12-21",self.modal.inner_text())
        self.assertEqual(self.rows.count(),1)
        self.assertIn("$15.00",self.rows.first.inner_text())
        self.assertEqual(self.rows.first.get_attribute("aria-current"),"true")
        self.assertEqual(self.modal.get_by_role("searchbox").input_value(),"龙头")
        self.period.click()
        self.assertIn("2026-12-21 当日暂无可核实",self.modal.inner_text())
        self.assertIn("预算与操作",self.modal.inner_text())
        self.assertNotIn("是否已启用",self.modal.inner_text())
        self.assertEqual(self.rows.count(),0)
        self.assertNotIn("$15.00",self.modal.inner_text())
        self.recent.click()
        self.assertEqual(self.rows.count(),1)
        self.assertIn("$20.00",self.rows.first.inner_text())
        self.assertNotIn("历史观测",self.modal.inner_text())
        self.rows.first.get_by_role("button").click()
        self.assertFalse(self.modal.count())
        self.assertEqual(self.p.evaluate("[pin.start_date,pin.end_date,selected.campaign_id]"),
                         ["2026-12-16","2026-12-21","91822222222000000"])
        self.assertEqual(self.p.evaluate("calls.map(c=>c.day)"),[None,"2026-12-18","2026-12-21",None])

    def test_older_reply_and_detached_activity_cannot_override_empty_date(self):
        self.p.evaluate("window.wait='2026-12-18'")
        self.open.click()
        self.rows.first.get_by_role("button").evaluate("e=>window.previous=e")
        self.date.fill("2026-12-18")
        self.p.wait_for_function("typeof window.resume==='function'")
        self.assertEqual(self.rows.count(),0)
        self.period.click()
        self.p.evaluate("async()=>{resume();await new Promise(r=>setTimeout(r));previous.click()}")
        self.assertTrue(self.p.evaluate("calls[1].signal.aborted&&!window.selected"))
        self.assertTrue(self.modal.is_visible())
        self.assertEqual(self.rows.count(),0)
        self.assertEqual(self.date.input_value(),"2026-12-21")

    def test_reject_wrong_dates_and_retry_only_requested_day(self):
        self.open.click()
        for day in ("2026-12-13","2026-12-23",""):
            self.date.fill(day)
            self.assertEqual(self.date.input_value(),ui.DAY)
        self.assertEqual(self.p.evaluate("calls.length"),1)
        for bad in ("d.requested_day=d.day","d.observed_day=d.day","d.first_day=d.day",
                    "d.templates[1].campaigns[0].observed_at=d.day+'T01:10:10-08:00'"):
            self.p.evaluate("()=>{window.change=d=>{"+bad+"}}")
            self.date.fill("2026-12-18")
            self.modal.get_by_role("alert").wait_for()
            self.assertEqual(self.rows.count(),0)
            self.p.evaluate("window.change=null")
            self.modal.get_by_role("button",name="重新读取").click()
            self.assertIn("$15.00",self.rows.first.inner_text())
            self.assertEqual(self.p.evaluate("calls.at(-1).day"),"2026-12-18")
            self.recent.click()

    def test_day_without_current_binding_does_not_pick_a_sibling_template(self):
        self.p.evaluate("""()=>{
          window.campaignId='91822222222000000';
          window.change=d=>d.templates[0].campaigns.shift()
        }""")
        self.open.click()
        self.date.fill("2026-12-18")
        self.assertIn("当日无可核实绑定",self.modal.inner_text())
        self.assertEqual(self.rows.count(),0)
        self.modal.get_by_role("button",name="查看全部").click()
        self.assertEqual(self.rows.count(),12)
        self.assertFalse(self.modal.locator(".tr-target").count())
        self.assertEqual(self.p.evaluate("calls.length"),2)
        for width in (1280,1366,1540):
            self.p.set_viewport_size({"width":width,"height":760})
            self.assertTrue(self.modal.evaluate("""e=>[e,e.querySelector('.tr-dates'),e.querySelector('.tr-scroll')]
              .every(n=>n.scrollWidth<=n.clientWidth+1)"""))

    def test_report_association_is_labelled_separately_from_settings(self):
        self.open.click()
        self.p.evaluate("()=>{window.change=d=>{d.membership_basis='daily_product_report'}}")
        self.date.fill("2026-12-18")
        self.assertIn("历史关联按当日推广商品报表",self.modal.inner_text())
        self.date.fill(ui.DAY)
        self.modal.get_by_role("alert").wait_for()
        self.assertEqual(self.rows.count(),0)
        self.recent.click()
        self.assertNotIn("历史关联按当日推广商品报表",self.modal.inner_text())
