"""Offline PC checks for budget logs between two verified binding observations."""
import unittest

import test_v6_binding_compare_ui as binding
from test_v6_timing_activity_ui import cid


START, END = binding.PRIOR, binding.OBSERVED
DECIMAL = "18.125123456789"


# Keep the directory and prior-day transport from the binding comparison tests.
# Replace only the one-day log fixture. Every full-day response deliberately
# contains evidence that the interval view must either separate or exclude.
INTERVAL = r"""()=>{
  Object.assign(window,{logSignals:[],replies:[],delayLogs:false,alter:()=>{}});
  const step=(day,n)=>new Date(Date.parse(day)+86400000*n).toISOString().slice(0,10);
  function receipt(day) {
    const log={status:'received',received_at:step(day,1)+'T08:00:00-08:00',events:[]};
    const add=(time,origin,before,after,changed=true)=>log.events.push({
      at:day+'T'+time+'-08:00',origin,before,after,changed
    });
    if(day==='2026-12-18'){
      add('07:21:03','manual','8801.00','8802.00');
      add('07:21:04','manual','2','1');
      add('07:21:05','schedule','1.00','20.00');
    }else if(day==='2026-12-19'){
      log.status='missing';log.received_at=null;
    }else if(day==='2026-12-20'){
      add('18:02:05','other','20.0000','20',false);
      add('23:59:59','manual','20','18.125123456789');
    }else if(day==='2026-12-21'){
      add('08:45:11','schedule','18.125123456789','1');
      add('08:45:12','schedule','1','25.00');
      add('08:45:13','other','9901.00','9902.00');
    }else if(day==='2026-12-11')add('08:45:13','manual','35','35.009');
    else if(day==='2026-12-12')log.status='empty';
    return {day,intraday:false,log};
  }
  const readLogs=async(signal,q)=>{
    logs.push(structuredClone(q));logSignals.push(signal);
    const {campaign_ids,...head}=q,days=[];
    for(let d=q.end_date;d>=q.start_date&&days.length<10;d=step(d,-1))days.push(receipt(d));
    const data={...head,stage:pin.stage,timezone:now.timezone,currency:now.currency,
      published_at:pin.published_at,items:[{campaign_id:campaign_ids,days}]};
    alter(data);
    if(delayLogs)await new Promise(resolve=>replies.push(resolve));
    return data;
  };
  const original=window.PilotTimingRoster;
  window.PilotTimingRoster={open:options=>original.open({...options,readLogs})};
}"""


@unittest.skipIf(binding.ui.sync_playwright is None, "requires local Chromium")
class BindingIntervalUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        binding.BindingCompareUI.setUpClass.__func__(cls)

    tearDown = binding.BindingCompareUI.tearDown
    start = binding.BindingCompareUI.start
    one = binding.BindingCompareUI.one
    ids = binding.BindingCompareUI.ids
    download = binding.BindingCompareUI.download

    def setUp(self):
        binding.BindingCompareUI.setUp(self)
        self.p.evaluate(INTERVAL)
        self.interval = self.view.locator(".tr-interval")
        self.return_to_pairs = self.view.locator(".tr-interval-back")
        self.save_page = self.view.locator(".tr-interval-export")
        self.older = self.view.locator(".tr-interval-older")
        self.newer = self.view.locator(".tr-interval-newer")

    def inspect(self, index=0):
        return self.one(index).locator(".tr-inspect-log")

    def show(self, index=0):
        self.inspect(index).click()
        self.save_page.wait_for()

    def expected(self, index, first=START, last=END):
        return dict(store_id=binding.ui.PIN["store_id"], release_id=binding.ui.PIN["release_id"],
                    observed_day=END, template_key="a"*64, start_date=first, end_date=last,
                    campaign_ids=cid(index))

    def test_only_observed_pairs_request_one_campaign_and_back_keeps_selection(self):
        self.start()
        self.assertFalse(self.inspect(2).count())
        self.assertEqual(self.p.evaluate("logs.length"), 0)
        self.changed.check()
        self.query.fill(cid(1))
        self.assertEqual(self.ids(), [cid(1)])
        self.show(1)
        self.assertTrue(self.interval.is_visible())
        self.assertFalse(self.view.locator(".tr-deltas").is_visible())
        self.assertFalse(self.export.is_visible())
        self.assertEqual(self.p.evaluate("logs"), [self.expected(1)])
        self.assertEqual(self.p.evaluate("[pin.start_date,pin.end_date]"), ["2026-12-17"]*2)
        self.return_to_pairs.click()
        self.assertFalse(self.interval.count())
        self.assertTrue(self.changed.is_checked())
        self.assertEqual(self.query.input_value(), cid(1))
        self.assertEqual(self.ids(), [cid(1)])
        self.assertEqual(self.date.input_value(), END)
        self.assertEqual(self.earlier.input_value(), START)
        self.assertEqual(self.p.evaluate("[reads.length,priorReads.length,logs.length]"), [1, 1, 1])

    def test_only_strict_interval_events_and_boundary_seconds_never_imply_execution(self):
        self.start()
        self.show()
        text = self.interval.inner_text()
        self.assertEqual(self.interval.locator(".tr-interval-event").count(), 4)
        for visible in ("07:21:05", "18:02:05", "23:59:59", "08:45:11", DECIMAL,
                        "分时", "手动", "其他", "缺", "同秒"):
            self.assertIn(visible, text)
        for outside in ("07:21:03", "08:45:13", "8,801", "9,902", "8801", "9902", "$25.00"):
            self.assertNotIn(outside, text)
        self.assertEqual(self.p.evaluate("logs"), [self.expected(0)])
        for width in (1280, 1366, 1536):
            self.p.set_viewport_size(dict(width=width, height=768))
            self.assertTrue(self.modal.evaluate("""e=>[e,...e.querySelectorAll(
              '.tr-right,.tr-comparison,.tr-interval')].every(n=>n.scrollWidth<=n.clientWidth+1)
              &&e.getBoundingClientRect().right<=innerWidth"""), width)

    def test_export_keeps_exact_event_values_and_missing_day_without_neighboring_events(self):
        self.start()
        self.show()
        rows = self.download(self.save_page)
        self.assertEqual(len(rows), 5)
        for row in rows:
            self.assertEqual(row["活动编号"], "'"+cid(0))
            self.assertEqual(row["观测开始（美西）"], START+"T07:21:04-08:00")
            self.assertEqual(row["观测截止（美西）"], END+"T08:45:12-08:00")
            for value in ("8801.00", "9902.00", "25.00"):
                self.assertNotIn(value, row.values())
        events = [r for r in rows if r["操作时间（美西）"]]
        keys = ("操作时间（美西）", "调整前 USD", "调整后 USD", "边界同秒待核条数")
        self.assertCountEqual([tuple(r[k] for k in keys) for r in events], [
            (START+"T07:21:05-08:00", "1.00", "20.00", "1"),
            ("2026-12-20T18:02:05-08:00", "20.0000", "20", "0"),
            ("2026-12-20T23:59:59-08:00", "20", DECIMAL, ""),
            (END+"T08:45:11-08:00", DECIMAL, "1", "1"),
        ])
        self.assertEqual(len({r["来源"] for r in events}), 3)
        missing, = [r for r in rows if not r["操作时间（美西）"]]
        self.assertIn("2026-12-19", missing.values())
        self.assertIn("缺", missing["日志状态"])
        for key in ("调整前 USD", "调整后 USD", "来源", "日志接收时间（美西）"):
            self.assertEqual(missing[key], "")
        self.assertEqual(self.p.evaluate("logs.length"), 1)

    def test_boundary_totals_are_once_per_day_even_with_multiple_confirmed_events(self):
        self.start()
        self.p.evaluate("""()=>{
            window.alter=r=>{
                const day=r.items[0].days[0];
                day.log.events.unshift({at:day.day+'T08:10:00-08:00',before:'20.00',
                    after:'18.125123456789',changed:true,origin:'manual'});
            };
        }""")
        self.show()
        self.assertIn("边界同秒待核 2 条", self.interval.locator(".tr-log-stats").inner_text())
        rows = self.download(self.save_page)
        self.assertEqual(len(rows), 6)
        self.assertEqual([r["美西业务日"] for r in rows],
                         [END, END, "2026-12-20", "2026-12-20", "2026-12-19", START])
        counts = [r["边界同秒待核条数"] for r in rows]
        self.assertEqual(counts, ["1", "", "0", "", "0", "1"])
        self.assertEqual(sum(int(n) for n in counts if n), 2)

    def test_boundary_only_days_preserve_uncertainty_without_amounts_or_confirmed_rows(self):
        self.start()
        self.p.evaluate("""()=>{
            window.alter=r=>{
                const days=r.items[0].days;
                days[0].log.events.shift();
                days[1].log.events=[];
                days[3].log.events.pop();
            };
        }""")
        self.show()
        self.assertFalse(self.interval.locator(".tr-interval-event").count())
        self.assertIn("同秒", self.interval.inner_text())
        rows = self.download(self.save_page)
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(int(row["边界同秒待核条数"]) for row in rows), 2)
        for row in rows:
            for key in ("操作时间（美西）", "调整前 USD", "调整后 USD", "来源"):
                self.assertEqual(row[key], "")

    def test_pages_are_bounded_by_the_two_observations_not_the_ad_filter(self):
        self.start()
        self.earlier.fill("2026-12-11")
        self.show()
        self.assertEqual(self.p.evaluate("logs"), [self.expected(0, "2026-12-15")])
        self.assertTrue(self.newer.is_disabled())
        self.assertIn("07:21:03", self.interval.inner_text())  # now after the earlier observation
        self.older.click()
        self.interval.get_by_text("08:45:13", exact=False).first.wait_for()
        self.assertEqual(self.p.evaluate("logs[1]"), self.expected(0, "2026-12-11", "2026-12-14"))
        self.assertTrue(self.older.is_disabled())
        self.assertNotIn("23:59:59", self.interval.inner_text())
        self.assertIn("$35.009", self.interval.inner_text())
        rows = self.download(self.save_page)
        flat = [v for row in rows for v in row.values()]
        self.assertIn("2026-12-11T08:45:13-08:00", flat)
        self.assertNotIn(DECIMAL, flat)
        self.newer.click()
        self.interval.get_by_text("23:59:59", exact=False).first.wait_for()
        self.assertNotIn("$35.009", self.interval.inner_text())
        self.assertEqual(self.p.evaluate("logs.length"), 2)
        self.return_to_pairs.click()
        self.assertEqual(self.earlier.input_value(), "2026-12-11")
        self.assertEqual(self.p.evaluate("[pin.start_date,pin.end_date]"), ["2026-12-17"]*2)

    def test_bad_daily_receipts_preserve_comparison_without_offering_unverified_events(self):
        self.start()
        for change in (
            "r.release_id++", "r.template_key='b'.repeat(64)", "r.observed_day=r.start_date",
            "r.end_date=r.start_date", "r.items[0].campaign_id='123'", "days.pop()",
            "days.reverse()", "days[0].intraday=true",
            "days[0].log.events[1].at=days[0].log.events[0].at",
            "days[1].log.events[0].changed=true", "days[0].log.events[0].origin='guess'",
            "days[0].log.received_at=r.published_at.replace('09:22:30','09:22:31')",
        ):
            with self.subTest(change=change):
                self.p.evaluate("()=>{window.alter=r=>{const days=r.items[0].days;"+change+"}}")
                self.inspect().click()
                self.interval.get_by_role("alert").wait_for()
                self.assertNotIn(DECIMAL, self.interval.inner_text())
                self.assertFalse(self.view.locator(".tr-interval-export:visible:enabled").count())
                self.return_to_pairs.click()
                self.assertIn(cid(0), self.ids())

    def test_cancelling_or_changing_observation_discards_late_reply(self):
        self.p.evaluate("window.delayLogs=true")
        self.start()
        self.inspect().click()
        self.p.wait_for_function("replies.length===1")
        self.return_to_pairs.click()
        self.assertTrue(self.p.evaluate("logSignals[0].aborted"))
        self.p.evaluate("replies[0]()")
        self.assertFalse(self.interval.count())
        self.inspect(1).click()
        self.p.wait_for_function("replies.length===2")
        self.date.fill("2026-12-19")
        self.compare.wait_for()
        self.assertTrue(self.p.evaluate("logSignals[1].aborted"))
        self.p.evaluate("replies[1]()")
        self.assertFalse(self.interval.count())
        self.assertEqual(self.date.input_value(), "2026-12-19")
        self.assertNotIn(DECIMAL, self.modal.inner_text())

    def test_release_change_during_fetch_invalidates_pending_evidence(self):
        self.p.evaluate("window.delayLogs=true")
        self.start()
        self.inspect().click()
        self.p.wait_for_function("replies.length===1")
        self.p.evaluate("""()=>{
            pin.release_id++;
            dispatchEvent(new Event("pilot-v6-context"));
            replies[0]();
        }""")
        self.modal.wait_for(state="detached")
        self.assertTrue(self.p.evaluate("logSignals[0].aborted"))
        self.assertFalse(self.interval.count())
        self.assertTrue(self.open.evaluate("n=>n===document.activeElement"))
