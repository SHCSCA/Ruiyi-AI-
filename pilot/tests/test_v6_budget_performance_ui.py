"""Offline PC flow from a campaign budget day into a specific group's hour report."""
import csv
import io
import unittest

import test_v6_budget_observation_ui as observations


CUTOFF = observations.CUTOFF
CURRENT = observations.DAY   # Fall DST transition, 25 Pacific hours but 24 provider labels.
CLOSED = "2026-10-31"
FIRST, SECOND = "991234567890123450", "991234567890123451"
DAILY = "[data-vp=budget-performance]"
PANEL = "[data-vp=budget-performance-panel]"
GROUP = "select[data-vp=budget-performance-group]"
EXPORT = "[data-vp=budget-hours-export]"


INSTALL = r"""([first,second,cutoff])=>{
  const prev=window.fetch;
  const at='2026-11-01T02:24:01-08:00',published_at='2026-11-01T02:30:00-08:00';
  Object.assign(window,{dayReads:[],hourReads:[],signals:[],pending:[],
    pauseDay:false,pauseHour:false,groupCount:1,editDay:()=>{},editHour:()=>{},editCard:()=>{}});
  window.patchCalendar=d=>{
    const row=d.days.find(r=>r.day==='2026-10-31');
    if(row)row.log.state_events=[
      {at:row.day+'T06:10:45-07:00',origin:'manual',before:'enabled',after:'paused'},
      {at:row.day+'T07:14:00-07:00',origin:'manual',before:'paused',after:'enabled'}];
    editCard(d);
  };
  const daily=(q,base)=>{
    const today=q.performance_day===published_at.slice(0,10);
    const d={...base,window:+q.window,page:+q.page,page_size:7,total_days:8,
      source:'lingxing-openapi',basis:'whole_campaign',observation_cutoff:cutoff,
      evidence_id:'b'.repeat(64),groups:[first,second].slice(0,groupCount)
        .map((ad_group_id,i)=>({ad_group_id,shared:i===1})),
      campaign_daily:{status:today?'intraday':'ready',source:'openapi',received_at:at,rows:1,
        values:{impressions:360,clicks:22,cost:'33.20',orders:5,units:6,sales:'155.02'}}};
    editDay(d);
    return d;
  };
  const hourly=(q,base)=>{
    const live=q.start_date===published_at.slice(0,10),pick=live?1:10;
    const amount=q.ad_group_id===first?'7.47':'12.37';
    const point=(cost,n=1)=>({rows:n,values:{impressions:cost==='0'?'0':'52',clicks:cost==='0'?'0':'2',
      orders:'0',sales:'0.00',cost,units:'0'},display:{cpc:null,acos:null,roas:null}});
    const d={...base,source:'lingxing-openapi',basis:'whole_group',endpoint_id:27,
      source_timezone:null,attribution_window:null,evidence_id:(q.ad_group_id===first?'c':'d').repeat(64),
      status:live?'intraday':'partial',received_at:at,intraday:live,pt_hours:live?25:24,observed_hours:2,
      group_observed:point(amount,2),group_daily:null,daily_received_at:null,hourly_minus_daily:null,
      items:Array.from({length:24},(_,hour)=>({hour,
        clock_issue:live&&hour===1?'ambiguous_fall_hour':null,
        metrics:hour===0?point('0'):hour===pick?point(amount):null}))};
    editHour(d);
    return d;
  };
  window.fetch=async(url,opts)=>{
    const u=new URL(url,'https://offline.invalid'),q=Object.fromEntries(u.searchParams);
    const day=u.pathname==='/api/v2/ads/campaign-budget-days'&&q.performance_day;
    if(!day&&u.pathname!=='/api/v2/ads/focus-group-hours')return prev(url,opts);
    calls.push(u.pathname.slice('/api/v2/'.length));
    (day?dayReads:hourReads).push({q,method:opts.method||'GET',credentials:opts.credentials,cache:opts.cache});
    signals.push(opts.signal);
    const base={...q,stage:'preview',published_at,release_id:Number(q.release_id),
                timezone:'America/Los_Angeles',currency:'USD'};
    const d=day?daily(q,base):hourly(q,base);
    if(day?pauseDay:pauseHour)await new Promise(end=>pending.push(end));
    return {ok:true,status:200,json:async()=>structuredClone(d)};
  };
}"""


@unittest.skipIf(observations.history.cards.sync_playwright is None, "requires local Chromium")
class BudgetPerformanceUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        observations.BudgetObservations.setUpClass.__func__(cls)

    tearDown = observations.BudgetObservations.tearDown
    show = observations.BudgetObservations.show
    idle = observations.BudgetObservations.idle

    def setUp(self):
        observations.BudgetObservations.setUp(self)
        self.page.evaluate(INSTALL, [FIRST, SECOND, CUTOFF])
        self.closed = self.lines.nth(1)
        self.performance = self.days.locator(PANEL+":visible")
        self.group = self.performance.locator(GROUP)
        self.bars = self.performance.locator("[data-vp=focus-hour-bar]")
        self.selected = self.performance.locator("[data-vp=focus-hour-values]")
        self.export = self.performance.locator(EXPORT)

    def expand_day(self, index=1):
        self.lines.nth(index).locator(DAILY).click()
        self.idle()

    def download(self):
        self.export.click()
        raw = self.page.evaluate("async()=>await files.at(-1)")
        return list(csv.DictReader(io.StringIO(raw.lstrip("\ufeff"))))

    def test_exact_scope_lazy_read_and_separate_campaign_group_and_product_amounts(self):
        p = self.page
        self.show()
        self.assertEqual(p.evaluate("[dayReads.length,hourReads.length]"), [0, 0])
        self.assertFalse(self.lines.nth(5).locator(DAILY).count())  # restricted product link
        self.assertIn("已暂停", self.closed.inner_text())
        self.assertIn("已启用", self.closed.inner_text())
        self.assertIn("同秒", self.closed.inner_text())
        self.expand_day()
        listing = p.evaluate("reads[0].q")
        one, = p.evaluate("dayReads")
        hour, = p.evaluate("hourReads")
        self.assertEqual(one["q"], dict(listing, performance_day=CLOSED, observation_cutoff=CUTOFF))
        expected = {k: listing[k] for k in ("store_id", "release_id", "profile_id", "campaign_id", "ad_type",
                                            "category", "parent_asin", "child_asin")}
        self.assertEqual(hour["q"], dict(expected, ad_group_id=FIRST, start_date=CLOSED, end_date=CLOSED))
        for r in (one, hour):
            self.assertEqual((r["method"], r["credentials"], r["cache"]), ("GET", "same-origin", "no-store"))
        self.assertIn("$4.00", self.closed.locator(".vp-op-metrics").inner_text())
        self.assertIn("$33.20", self.performance.inner_text())
        self.assertIn("$155.02", self.performance.inner_text())
        self.assertIn("$7.47", self.selected.inner_text())
        self.assertEqual(self.bars.count(), 24)
        self.assertNotIn("12.37", self.performance.inner_text())
        self.bars.first.click()
        self.assertIn("$0.00", self.selected.inner_text())
        self.bars.nth(1).click()
        self.assertIn("未返回", self.selected.inner_text())
        self.assertNotIn("$0.00", self.selected.inner_text())
        self.assertEqual(p.evaluate("[dayReads.length,hourReads.length]"), [1, 1])
        for width in (1366, 1540):
            p.set_viewport_size(dict(width=width, height=900))
            self.assertTrue(self.performance.evaluate("""el=>[el,el.closest('.vp-with-budgets')]
                .every(n=>n.scrollWidth<=n.clientWidth+1)"""), width)
        self.expand_day()
        self.assertFalse(self.performance.count())
        self.assertIn("06:10:45", self.closed.inner_text())
        self.assertIn("$4.00", self.closed.inner_text())

    def test_product_cost_above_whole_campaign_preserves_values_and_receipts(self):
        self.page.evaluate("""()=>{window.editCard=d=>{
          const p=d.days[1].metrics;
          p.received_at='2026-11-01T01:12:03.500000-07:00';
          p.spend='33.200000000001';p.clicks='23';
        }}""")
        self.show()
        self.expand_day()
        self.assertIn("01:12:03", self.closed.locator(".vp-op-product").inner_text())
        self.assertIn("点击、花费", self.performance.locator("[data-vp=budget-source-gap]").inner_text())
        self.assertIn("02:24:01", self.performance.inner_text())
        self.assertIn("$33.20", self.performance.inner_text())

    def test_missing_cutoff_does_not_allow_unpinned_read(self):
        self.page.evaluate("()=>{window.editCard=d=>{delete d.observation_cutoff}}")
        self.show()
        self.assertFalse(self.days.locator(DAILY).count())
        self.assertIn("18.91", self.closed.inner_text())
        self.assertEqual(self.page.evaluate("[dayReads.length,hourReads.length]"), [0, 0])

    def test_multiple_groups_require_selection_and_old_response_cannot_replace_sibling(self):
        p = self.page
        p.evaluate("window.groupCount=2")
        self.show()
        self.expand_day()
        self.assertEqual(self.group.input_value(), "")
        self.assertFalse(self.bars.count())
        self.assertFalse(self.export.is_visible())
        self.assertEqual(p.evaluate("hourReads"), [])
        self.assertIn("多商品共用", self.group.locator(f'option[value="{SECOND}"]').inner_text())
        p.evaluate("window.pauseHour=true")
        self.group.select_option(FIRST)
        p.wait_for_function("pending.length===1")
        p.evaluate("window.pauseHour=false")
        self.group.select_option(SECOND)
        self.idle()
        self.assertTrue(p.evaluate("signals[1].aborted"))
        p.evaluate("pending[0]()")
        self.assertIn("$12.37", self.selected.inner_text())
        self.assertNotIn("7.47", self.performance.inner_text())
        self.assertEqual(p.evaluate("hourReads.map(r=>r.q.ad_group_id)"), [FIRST, SECOND])
        self.assertEqual(p.evaluate("dayReads.length"), 1)
        rows = self.download()
        self.assertEqual({r["广告组 ID"] for r in rows}, {"'"+SECOND})

    def test_export_keeps_24_original_labels_dst_unknown_and_true_zero(self):
        self.show()
        self.expand_day(0)
        self.assertIn("25 小时", self.performance.inner_text())
        self.assertIn("盘中", self.performance.inner_text())
        self.assertIn("回拨小时", self.selected.inner_text())
        self.assertIn("缺操作回执", self.first.inner_text())
        rows = self.download()
        self.assertEqual([r["小时标签"] for r in rows], [f"{h:02}:00" for h in range(24)])
        self.assertEqual((rows[0]["记录状态"], rows[0]["花费 USD"]), ("有记录", "0"))
        self.assertEqual((rows[1]["记录状态"], rows[1]["时钟说明"], rows[1]["花费 USD"]),
                         ("有记录", "回拨小时，偏移待核", "7.47"))
        for r in rows:
            self.assertEqual((r["美西业务日"], r["活动 ID"], r["广告组 ID"]),
                             (CURRENT, "'500000000000000", "'"+FIRST))
            self.assertEqual((r["父 ASIN"], r["子 ASIN"]), ("B0QA000018", "B0QA000014"))
            self.assertEqual((r["归因窗"], r["版本截止（美西）"]), ("未声明", CUTOFF))
            self.assertEqual((r["活动核对标识"], r["小时回执标识"]), ("'"+"b"*64, "'"+"c"*64))
            self.assertEqual((r["统计范围"], r["来源"]), ("整组", "领星 OpenAPI"))
            self.assertNotIn("33.20", r.values())
        for r in rows[2:]:
            self.assertEqual(r["记录状态"], "缺记录")
            for field in ("曝光", "点击", "花费 USD", "订单", "件数", "广告销售额 USD"):
                self.assertEqual(r[field], "")
        self.assertEqual(self.page.evaluate("[dayReads.length,hourReads.length]"), [1, 1])

    def test_missing_campaign_or_empty_receipts_do_not_block_independent_hours(self):
        self.show()
        for status, label in (("empty", "活动日报为空表"), ("no_record", "日报无本活动记录"),
                              ("missing", "缺活动日报回执"), ("unavailable", "活动日报待核实")):
            with self.subTest(status=status):
                self.page.evaluate("""status=>{
                  window.editDay=d=>{
                    const received=['empty','no_record'].includes(status);
                    d.campaign_daily={status,source:received?'openapi':null,rows:received?0:null,
                      received_at:received?d.campaign_daily.received_at:null,values:null};
                  };
                }""", status)
                self.expand_day()
                self.assertIn(label, self.performance.inner_text())
                self.assertFalse(self.performance.locator(".vp-ref-values").count())
                self.assertIn("$7.47", self.selected.inner_text())
                self.assertIn("$4.00", self.closed.locator(".vp-op-metrics").inner_text())
                self.expand_day()

    def test_unverified_state_event_cannot_be_shown_as_a_budget_day(self):
        for change in ("event.after=event.before", "event.changed=true", "event.origin='unspecified'",
                       "event.at='2026-11-01T01:12:00-07:00'"):
            with self.subTest(change=change):
                self.page.evaluate("()=>{window.editCard=d=>{const event=d.days[1].log.state_events[0];"+change+"}}")
                self.show()
                self.assertTrue(self.days.get_by_role("alert").is_visible())
                self.assertFalse(self.days.locator(DAILY).count())
                self.assertEqual(self.page.evaluate("dayReads.length"), 0)
                self.open.click()

    def test_missing_hour_is_independent_of_true_zero_campaign_and_unknown_sales(self):
        self.page.evaluate("""()=>{
            window.editDay=d=>Object.assign(d.campaign_daily.values,{cost:'0.00',clicks:0,sales:null,units:null});
            window.editHour=d=>{
                Object.assign(d,{status:'missing',observed_hours:0,received_at:null,group_observed:null});
                for(const item of d.items)item.metrics=null;
            };
        }""")
        self.show()
        self.expand_day()
        values = self.performance.locator(".vp-ref-values strong").all_inner_texts()
        self.assertEqual(values, ["360", "0", "$0.00", "5", "—", "—"])
        self.assertIn("未取得该日的广告组小时回执", self.performance.inner_text())
        self.assertFalse(self.bars.count())
        self.assertFalse(self.export.is_visible())

    def test_invalid_performance_scope_never_loads_group_or_erases_product_log(self):
        self.show()
        for change in (
            "d.release_id++", "d.campaign_id='9'", "d.child_asin='B0QA000017'", "d.window=14",
            "d.performance_day=d.end_date", "d.observation_cutoff=d.observation_cutoff.replace('123','124')",
            "d.basis='whole_group'", "d.source='lingxing-mcp'", "d.groups.push(d.groups[0])",
            "d.groups[0].shared='1'", "d.campaign_daily.values.clicks='22'",
            "d.campaign_daily.received_at='2026-11-01T03:00:00-08:00'",
        ):
            with self.subTest(change=change):
                self.page.evaluate("()=>{window.editDay=d=>{"+change+"}}")
                self.expand_day()
                self.assertTrue(self.performance.get_by_role("alert").is_visible())
                self.assertNotIn("155.02", self.performance.inner_text())
                self.assertIn("$4.00", self.closed.inner_text())
                self.assertIn("06:10:45", self.closed.inner_text())
                self.assertEqual(self.page.evaluate("hourReads"), [])
                self.expand_day()

    def test_invalid_hour_receipts_leave_daily_performance_and_no_export(self):
        self.show()
        for change in ("d.ad_group_id='9'", "d.start_date=d.end_date='2026-10-30'", "d.release_id++",
                       "d.source_timezone='UTC'", "d.attribution_window=7", "d.items[1].hour=0",
                       "d.group_observed.values.cost='999.99'", "d.items[0].metrics.values.units='2.8'",
                       "d.group_observed.values.units='1'"):
            with self.subTest(change=change):
                self.page.evaluate("()=>{window.editHour=d=>{"+change+"}}")
                self.expand_day()
                self.assertTrue(self.performance.get_by_role("alert").is_visible())
                self.assertFalse(self.bars.count())
                self.assertFalse(self.export.is_visible())
                self.assertIn("$33.20", self.performance.inner_text())
                self.assertIn("$4.00", self.closed.inner_text())
                self.expand_day()

    def test_hourly_paging_and_collapsing_block_late_values_and_detached_exports(self):
        p = self.page
        self.show()
        self.expand_day()
        self.export.evaluate("button=>{window.staleExport=button}")
        self.expand_day()
        p.evaluate("staleExport.click()")
        self.assertEqual(p.evaluate("files.length"), 0)
        p.evaluate("window.pauseHour=true")
        self.closed.locator(DAILY).click()
        p.wait_for_function("pending.length===1")
        self.days.locator("[data-vp=budget-next]").click()
        self.days.locator("[data-vp=budget-prev]:enabled").wait_for()
        self.assertTrue(p.evaluate("signals.at(-1).aborted"))
        p.evaluate("pending[0]()")
        self.assertEqual(self.lines.count(), 1)
        self.assertFalse(self.performance.count())
        self.assertNotIn("$7.47", self.days.inner_text())

    def test_replaced_release_aborts_pending_performance_before_hour_fetch(self):
        p = self.page
        self.show()
        p.evaluate("window.pauseDay=true")
        self.closed.locator(DAILY).click()
        p.wait_for_function("pending.length===1")
        p.evaluate("switchRelease()")
        self.idle()
        self.assertTrue(p.evaluate("signals[0].aborted"))
        p.evaluate("pending[0]()")
        self.assertFalse(p.locator(PANEL+":visible").count())
        self.assertEqual(p.evaluate("hourReads"), [])
