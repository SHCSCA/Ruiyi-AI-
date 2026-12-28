"""Exercise per-day SP budget observations in the actual offline PC activity list."""
import csv
import io
import unittest
from unittest.mock import patch

import test_v6_budget_history_ui as history


CUTOFF = "2026-11-01T02:30:00.000123-08:00"
DAY = "2026-11-01"
ROUTE = "ads/campaign-budget-days"
BUTTON = "[data-vp=budget-snapshots]"
TRACE = "[data-vp=budget-trace]"
POINT = "[data-vp=budget-point]"

# Keep the actual history fixture's normal daily logs and metrics. Only the second,
# explicitly day-bound read receives a list of OpenAPI observations.
INSTALL = r"""
cutoff=>{
  window.patchCalendar=()=>{};
  window.patchPoints=()=>{};
  window.editHistory=d=>{
    if(!d.observation_day){
      d.observation_cutoff=cutoff;
      d.observation_days=d.days.slice(0,2).map(row=>row.day);
      if(d.days[0].intraday){
        d.days[0].log.rejection={code:102,reason:'parameter',
          at:'2026-11-01T01:09:21-08:00',page:1};
      }
      patchCalendar(d);
      return;
    }
    const day=d.observation_day;
    const point=(time,offset,amount)=>({
      observed_at:day+'T'+time+':02.000111'+offset,
      roster_at:day+'T'+time+':12.000222'+offset,
      daily_budget:amount
    });
    const today=day===d.end_date;
    const observations=today
      ?[point('00:07','-07:00','1.00'),point('01:51','-07:00','1.001'),
        point('01:07','-08:00','20.0020'),point('02:07','-08:00','20.00')]
      :[point('06:17','-07:00','72.15'),point('19:21','-07:00','18.91')];
    delete d.days;
    delete d.observation_days;
    d.source='lingxing-openapi';
    d.basis='campaign_snapshot';
    d.observation={status:today?'ready':'partial',observations,evidence_id:'a'.repeat(64)};
    patchPoints(d);
  };
}
"""


@unittest.skipIf(history.cards.sync_playwright is None, "requires local Playwright")
class BudgetObservations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        history.BudgetHistory.setUpClass.__func__(cls)

    def setUp(self):
        cards=history.cards
        with patch.object(cards,"FIXTURE",cards.FIXTURE.replace("02:30:00.123456","02:30:00.000123")):
            history.BudgetHistory.setUp(self)
        self.page.evaluate(INSTALL,CUTOFF)
        self.lines=self.days.locator(".vp-op-line")
        self.first=self.lines.first
        self.trace=self.days.locator(TRACE+":visible")
        self.points=self.trace.locator(POINT)

    tearDown=history.BudgetHistory.tearDown

    def show(self):
        self.open.click()
        self.days.wait_for()
        self.idle()

    def idle(self):
        self.page.wait_for_function("()=>!document.querySelector('[aria-busy=true]')")

    def expand(self,index=0):
        self.lines.nth(index).locator(BUTTON).click()
        self.idle()

    def test_only_an_explicit_read_uses_the_same_product_window_and_publication(self):
        p=self.page
        self.show()
        self.assertEqual(p.evaluate("calls"),["products","ads/campaigns",ROUTE])
        self.assertEqual(self.days.locator(BUTTON).count(),2)
        self.assertEqual(self.days.locator(POINT).count(),0)
        self.assertEqual(self.lines.nth(5).locator(BUTTON).count(),0)
        before=self.days.locator(".vp-operation").all_inner_texts()
        self.assertEqual(len(before),2)
        self.expand()
        self.assertEqual(p.evaluate("calls"),["products","ads/campaigns",ROUTE,ROUTE])
        calendar,trace=p.evaluate("reads")
        self.assertEqual(trace["q"],dict(calendar["q"],observation_day=DAY,observation_cutoff=CUTOFF))
        self.assertEqual((trace["method"],trace["credentials"],trace["cache"]),("GET","same-origin","no-store"))
        self.assertEqual(self.points.count(),4)
        texts=self.points.all_inner_texts()[1:3]
        # Pacific 01:07 standard time follows 01:51 daylight time on this date.
        for text,time,offset,amount in zip(texts,["01:51:02","01:07:02"],["-07:00","-08:00"],
                                           ["$1.001","$20.002"],strict=True):
            self.assertIn(time,text)
            self.assertIn(offset,text)
            self.assertIn(amount,text)
        self.assertIn("领星返回 102",self.first.inner_text())
        self.assertIn("缺操作回执",self.first.inner_text())
        self.assertIn("3.21",self.first.inner_text())
        self.assertEqual(self.days.locator(".vp-operation").all_inner_texts(),before)
        self.assertNotIn("→",self.trace.inner_text())
        self.assertEqual(p.locator("dialog").count(),0)
        for width in (1366,1540):
            p.set_viewport_size({"width":width,"height":900})
            self.assertTrue(self.trace.evaluate("""el=>[el,el.closest('.vp-with-budgets')].every(
                 n=>n.scrollWidth<=n.clientWidth+1)"""))

    def test_closed_day_partial_observations_never_replace_actual_changes(self):
        self.show()
        day=self.lines.nth(1)
        operations=day.locator(".vp-operation").all_inner_texts()
        self.expand(1)
        self.assertEqual(self.page.evaluate("reads.at(-1).q.observation_day"),"2026-10-31")
        self.assertIn("72.15",self.days.inner_text())
        self.assertIn("06:17:02",self.days.inner_text())
        self.assertIn("2 / 24 小时有记录",self.trace.first.inner_text())
        self.assertEqual(self.trace.locator(".vp-no-point").count(),22)
        self.assertEqual(self.trace.locator(".vp-point-changed").count(),0)
        self.assertIn("06:10:45",day.inner_text())
        self.assertIn("18:16:46",day.inner_text())
        self.assertEqual(day.locator(".vp-operation").all_inner_texts(),operations)
        self.assertEqual(self.days.locator(".vp-operation").count(),2)

    def test_missing_both_repeated_hours_keeps_distinct_offsets_and_no_inferred_change(self):
        self.page.evaluate("""()=>window.patchPoints=d=>{
          d.observation.status='partial';
          d.observation.observations.splice(1,2);
        }""")
        self.show()
        self.expand()
        gaps=self.trace.locator(".vp-no-point")
        self.assertEqual(gaps.count(),2)
        self.assertEqual(gaps.locator(".vp-sub").all_text_contents(),["01:00 -07:00","01:00 -08:00"])
        self.assertEqual(gaps.locator("strong").all_text_contents(),["未取得","未取得"])
        self.assertIn("2 / 4 小时有记录",self.trace.inner_text())
        self.assertEqual(self.points.count(),2)
        self.assertEqual(self.trace.locator(".vp-point-changed").count(),0)
        self.trace.locator('[data-vp=budget-snapshot-export]').click()
        self.page.wait_for_function("files.length===1")
        rows=list(csv.DictReader(io.StringIO(self.page.evaluate("files.shift()").lstrip("\ufeff"))))
        self.assertEqual([r["观测日预算 USD"] for r in rows],["1.00","20.00"])

    def test_unavailable_has_no_fabricated_zero_or_extra_request(self):
        self.page.evaluate("""()=>window.patchPoints=d=>{
          d.observation={status:'unavailable',observations:[],evidence_id:null};
        }""")
        self.show()
        self.expand()
        self.assertEqual(self.points.count(),0)
        self.assertNotIn("$0.00",self.trace.inner_text())
        self.assertRegex(self.trace.inner_text(),r"未|无|缺")
        self.assertIn("领星返回 102",self.first.inner_text())
        self.assertEqual(self.page.evaluate("reads.length"),2)
        self.assertEqual(self.trace.locator("[data-vp=budget-snapshot-export]").count(),0)

    def test_csv_keeps_the_two_actual_clocks_precision_and_the_same_pin_without_refetch(self):
        p=self.page
        self.show()
        self.expand()
        button=self.trace.locator('[data-vp=budget-snapshot-export]')
        p.evaluate("window.oldExport=document.querySelector('[data-vp=budget-snapshot-export]')")
        button.click()
        p.wait_for_function("files.length===1")
        rows=list(csv.DictReader(io.StringIO(p.evaluate("files.shift()").lstrip("\ufeff"))))
        self.assertEqual(len(rows),4)
        self.assertEqual([r['观测日预算 USD'] for r in rows],['1.00','1.001','20.0020','20.00'])
        self.assertEqual(rows[1]["活动快照（美西）"],DAY+"T01:51:02.000111-07:00")
        self.assertEqual(rows[2]["商品清单接收（美西）"],DAY+"T01:07:12.000222-08:00")
        for r in rows:
            self.assertEqual(r['美西业务日'],DAY)
            self.assertEqual(r['活动 ID'],"'500000000000000")
            self.assertEqual((r['父 ASIN'],r['子 ASIN']),("B0QA000018","B0QA000014"))
            self.assertEqual((r['版本'],r['版本截止（美西）']),("1000000198",CUTOFF))
            self.assertEqual(r['回执标识'],'a'*64)
            self.assertIn("OpenAPI",r["来源"])
            self.assertIn("不累计",r["统计范围"])
        self.assertEqual(p.evaluate("reads.length"),2)
        self.first.locator(BUTTON).click()
        p.evaluate("oldExport.click()")
        self.assertEqual(p.evaluate("files.length"),0)
        self.assertEqual(self.days.locator(POINT).count(),0)

    def test_directory_publication_mismatch_within_one_millisecond(self):
        # A matching list and detail are insufficient if both belong to a
        # different publication than the one authorizing the activity row.
        self.page.evaluate("""()=>window.patchCalendar=d=>{
          d.observation_cutoff=d.observation_cutoff.replace("000123","000124");
        }""")
        self.show()
        if self.first.locator(BUTTON+":enabled").count():
            self.expand()
        self.assertEqual(self.days.locator(POINT).count(),0)
        self.assertNotIn("20.002",self.days.inner_text())

    def test_restricted_day_never_offers_a_snapshot_request(self):
        self.page.evaluate("()=>window.patchCalendar=d=>d.observation_days.push(d.days[5].day)")
        self.show()
        self.assertEqual(self.lines.nth(5).locator(BUTTON+":enabled").count(),0)
        self.assertIn("未核实当日商品关联",self.lines.nth(5).inner_text())
        self.assertIn("3.21",self.first.inner_text())
        self.assertEqual(self.days.locator(POINT).count(),0)
        self.assertEqual(self.page.evaluate("reads.length"),1)

    def test_mismatched_or_malformed_observations_do_not_replace_logs_or_metrics(self):
        p=self.page
        for edit in ("d.release_id++","d.profile_id='111'","d.campaign_id='222'","d.child_asin='B0QA000020'",
                     "d.observation_day='2026-10-31'","d.window=14","d.page=2","d.total_days++",
                     "d.source='lingxing-mcp'","d.basis='actual_log'","d.observation.evidence_id='abc'",
                     "d.observation_cutoff=d.observation_cutoff.replace('000123','000124')",
                     "points.pop()","points.reverse()","points[1]=points[0]","points[0].daily_budget='-1'",
                     "points[2].observed_at='2026-11-01T01:07:02.000111-07:00'",
                     "points[3].roster_at='2026-11-01T02:30:00.000124-08:00'",
                     "points[0].observed_at='2026-10-31T23:51:02.000111-07:00'",
                     "points[3].observed_at='2026-11-01T02:30:00.000124-08:00';"
                     "points[3].roster_at='2026-11-01T02:30:10.000124-08:00'",
                     "window.deny=true"):
            with self.subTest(edit=edit):
                p.evaluate("()=>{window.deny=false;window.patchPoints=d=>{"
                           "const points=d.observation.observations;"+edit+"};showList()}")
                self.show()
                old=p.evaluate("reads.length")
                self.expand()
                self.assertEqual(self.days.locator(POINT).count(),0)
                self.assertNotIn("20.002",self.days.inner_text())
                self.assertNotIn("1.001",self.days.inner_text())
                self.assertIn("领星返回 102",self.first.inner_text())
                self.assertIn("3.21",self.first.inner_text())
                self.assertEqual(self.days.locator(".vp-operation").count(),2)
                self.assertEqual(p.evaluate("reads.length"),old+1)

    def test_late_reply_cannot_reenter_after_paging_window_or_publication_change(self):
        p=self.page
        for change in ("page","window","release"):
            with self.subTest(change=change):
                p.evaluate("()=>{delete window.finishHistory;showList()}")
                self.show()
                p.evaluate("window.slow=true")
                self.first.locator(BUTTON).click()
                p.wait_for_function("typeof window.finishHistory==='function'")
                if change=="page":
                    self.days.locator('[data-vp=budget-next]').click()
                    self.days.locator('[data-vp=budget-prev]:enabled').wait_for()
                    self.assertEqual(self.lines.count(),1)
                else:
                    if change=="window":
                        p.locator('[data-vp=window-14]').first.click()
                    else:
                        p.evaluate("switchRelease()")
                    self.open.wait_for()
                    self.show()
                p.evaluate("async()=>{finishHistory();await new Promise(r=>setTimeout(r,0))}")
                self.assertEqual(self.days.locator(POINT).count(),0)
                self.assertNotIn("20.002",self.days.inner_text())
                self.expand()
                q=p.evaluate("reads.at(-1).q")
                self.assertEqual(q["observation_day"],"2026-10-25" if change=="page" else DAY)
                self.assertEqual(q["window"],"14" if change=="window" else "7")
                self.assertEqual(q["release_id"],"1000000199" if change=="release" else "1000000198")
                self.assertEqual(self.points.count(),2 if change=="page" else 4)
