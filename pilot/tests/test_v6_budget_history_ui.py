"""Authenticated, release-pinned SP budget history in an offline Chromium page."""
import unittest

import test_v6_budget_cards_ui as cards


HISTORY = r"""
() => {
  const directory=window.fetch, route='ads/campaign-budget-days';
  window.reads=[];
  window.editHistory=()=>{};
  window.fetch=async(url,opts)=>{
    const u=new URL(url,'https://offline.invalid');
    if(u.pathname!=='/api/v2/'+route)return directory(url,opts);
    calls.push(route);
    const q=Object.fromEntries(u.searchParams);
    reads.push({q,method:opts?.method||'GET',credentials:opts?.credentials,cache:opts?.cache});
    const page=Number(q.page),total_days=8;
    const daily=['missing','received','empty','unverified','ambiguous','restricted','received','received'];
    const days=daily.map((status,i)=>{
      const day=new Date(Date.parse(q.end_date)-86400000*i).toISOString().slice(0,10);
      const at='2026-11-01T02:24:01-08:00';
      const events=i===1?[
        {at:day+'T06:10:45-07:00',origin:'schedule',before:'1.00',after:'45.25',changed:true},
        {at:day+'T18:16:46-07:00',origin:'manual',before:'45.25',after:'18.91',changed:true}
      ]:[];
      const log={status,events,received_at:['empty','received'].includes(status)?at:null};
      const metrics=i===1?{impressions:100,clicks:3,spend:'4.00',ad_sales:'20.00',orders:1,acos:'20.00'}:
        i===0?{impressions:80,clicks:2,spend:'3.21',ad_sales:'10.00',orders:1,acos:'32.10'}:null;
      return {day,intraday:!i,log,metrics};
    }).slice((page-1)*7,page*7);
    const d={...q,category:q.category||'ALL',stage:'preview',release_id:Number(q.release_id),published_at:'2026-11-01T02:30:00-08:00',
      window:Number(q.window),currency:'USD',timezone:'America/Los_Angeles',days,page,page_size:7,total_days};
    editHistory(d);
    if(window.slow){
      window.slow=false;
      await new Promise(resolve=>window.finishHistory=resolve);
    }
    if(window.deny)return {ok:false,status:403,json:async()=>d};
    return {ok:true,status:200,json:async()=>structuredClone(d)};
  };
}
"""


@unittest.skipIf(cards.sync_playwright is None, "requires local Playwright")
class BudgetHistory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cards.CampaignBudget.setUpClass.__func__(cls)

    def setUp(self):
        cards.CampaignBudget.setUp(self)
        p=self.page
        p.evaluate(cards.FIXTURE.replace("start_date:day","start_date:'2026-10-25'")
                   .replace("window.showList=","window.switchRelease=()=>{scope.release_id++;showList()};window.showList="))
        p.evaluate(HISTORY)
        p.evaluate("showList()")
        self.open=p.locator('[data-vp=budget-history]').first
        self.days=p.locator('[data-vp=budget-days]:visible').first
        self.open.wait_for()

    tearDown=cards.CampaignBudget.tearDown

    def test_scoped_single_read_missing_receipt_manual_and_scheduled_changes(self):
        p=self.page
        self.assertEqual(p.evaluate("calls"),["products","ads/campaigns"])
        self.assertIn("预算与操作",self.open.inner_text())
        self.open.click()
        self.days.wait_for()
        self.days.get_by_text("45.25",exact=False).first.wait_for()
        text=self.days.inner_text()
        self.assertNotIn("[object ",text)
        self.assertEqual(self.days.locator(".vp-op-line").count(),7)
        self.assertEqual([x.splitlines()[0] for x in self.days.locator(".vp-op-line").all_inner_texts()],
                         ["11/01","10/31","10/30","10/29","10/28","10/27","10/26"])
        self.assertEqual(self.days.locator(".vp-operation").count(),2)
        for width in (1366,1540,1920):
            p.set_viewport_size({"width":width,"height":900})
            layout=self.days.evaluate("""panel=>{
              const table=panel.closest('.vp-with-budgets');
              const lines=[...panel.querySelectorAll('.vp-op-line')];
              const horizontal=lines.every(line=>{
                const [day,log,metrics]=[...line.children].map(x=>x.getBoundingClientRect());
                return day.right<log.left&&log.right<metrics.left&&metrics.right<=panel.getBoundingClientRect().right;
              });
              return {horizontal,overflow:table.scrollWidth-table.clientWidth,
                amounts:[...panel.querySelectorAll('.vp-operation strong')].every(e=>e.offsetHeight<23)};
            }""")
            self.assertEqual(layout,dict(horizontal=True,overflow=0,amounts=True),width)
        first=self.days.locator(".vp-op-line").first.inner_text()
        self.assertIn("盘中",first)
        self.assertIn("缺操作回执",first)
        self.assertIn("3.21",first)
        self.assertRegex(text,r"分时|定时")
        self.assertRegex(text,r"手动|手调|人工")
        self.assertIn("18.91",text)
        self.assertIn("06:10:45",text)
        self.assertIn("18:16:46",text)
        self.assertIn("4.00",text)
        self.assertIn("3.21",text)
        self.assertRegex(text,r"缺.*回执|未取得|缺报")
        self.assertRegex(text,r"空表|空回执|已收空")
        self.assertNotIn("99999",text)
        self.assertEqual(p.locator('dialog').count(),0)
        read,=p.evaluate("reads")
        self.assertEqual(read["method"],"GET")
        self.assertEqual((read["cache"],read["credentials"]),("no-store","same-origin"))
        self.assertEqual(read["q"],dict(store_id="GOTONOVO-US",release_id="1000000198",
            profile_id="123456789012345678",campaign_id="500000000000000",category="ALL",
            parent_asin="B0QA000018",child_asin="B0QA000014",ad_type="SP",start_date="2026-10-25",
            end_date="2026-11-01",window="7",page="1"))
        p.locator('[data-vp=expand-groups]').first.click()
        p.locator('[data-group-id="987"]').wait_for()
        self.assertEqual(p.evaluate("calls"),["products","ads/campaigns","ads/campaign-budget-days","ads/groups"])
        self.assertEqual(p.locator('[data-vp=group-list] [data-vp=budget-history]').count(),0)
        self.assertNotIn("45.25",p.locator('[data-vp=group-list]').first.inner_text())

    def test_paging_keeps_the_same_campaign_and_does_not_overlap_days(self):
        p=self.page
        self.open.click()
        self.days.get_by_text("45.25",exact=False).first.wait_for()
        older=self.days.locator('[data-vp=budget-next]')
        newer=self.days.locator('[data-vp=budget-prev]')
        self.assertTrue(newer.is_disabled())
        older.click()
        self.days.locator('[data-vp=budget-prev]:enabled').wait_for()
        self.assertTrue(older.is_disabled())
        self.assertNotIn("45.25",self.days.inner_text())
        self.assertEqual(self.days.locator(".vp-op-line").count(),1)
        self.assertIn("10/25",self.days.inner_text())
        newer.click()
        self.days.get_by_text("45.25",exact=False).first.wait_for()
        requests=p.evaluate("reads.map(x=>x.q)")
        self.assertEqual([q.pop("page") for q in requests],["1","2","1"])
        self.assertEqual(requests,[requests[0]]*3)

    def test_repeated_hour_exposes_offsets_and_subcent_values_do_not_appear_equal(self):
        self.page.evaluate("""()=>window.editHistory=d=>{
          d.days[0].log={status:'received',received_at:'2026-11-01T02:24:01-08:00',events:[
            {at:'2026-11-01T01:59:59-07:00',origin:'schedule',before:'1.001',after:'1.002',changed:true},
            {at:'2026-11-01T01:02:00-08:00',origin:'manual',before:'1.0020',after:'1.002',changed:false}]};
        }""")
        self.open.click()
        first=self.days.locator('.vp-op-line').first
        self.assertEqual(first.locator('.vp-operation time').all_inner_texts(),['01:59:59 -07:00','01:02:00 -08:00'])
        self.assertEqual(first.locator('.vp-operation strong').all_inner_texts(),
                         ['$1.001 → $1.002','$1.002 → $1.002'])
        self.assertEqual(first.inner_text().count('金额未变'),1)
        self.assertIn('日志接收 · 美西 11/01 02:24:01',first.inner_text())
        self.assertEqual(first.locator('time').last.get_attribute('datetime'),'2026-11-01T02:24:01-08:00')

    def test_later_rejected_refresh_preserves_last_operation_and_its_own_clock(self):
        self.page.evaluate("""()=>window.editHistory=d=>{
          d.days[1].log.latest_failed_refresh={code:102,reason:'parameter',at:'2026-11-01T02:25:01-08:00',page:1};
          d.days[2].log.latest_failed_refresh={code:102,reason:'permission',at:'2026-11-01T02:24:01-08:00',page:2};
          d.days[3].log.latest_failed_refresh={code:102,reason:'quota',at:'2026-11-01T02:24:01-08:00',page:3};
        }""")
        self.open.click()
        self.days.locator('.vp-operation').first.wait_for()
        text=self.days.inner_text()
        self.assertEqual(text.count("刷新被拒"),1)
        self.assertIn("日志接收 · 美西 11/01 02:24:01",text)
        self.assertIn("11/01 02:25:01",text)
        self.assertIn("$45.25",text)
        self.assertNotRegex(text,"权限不足|额度受限")

    def test_rejection_is_scoped_to_missing_or_unverified_logs_and_uses_only_safe_reasons(self):
        self.page.evaluate("""()=>window.editHistory=d=>{
          d.days[6].log={status:'needs_close',events:[],received_at:null};
          for(const row of d.days)row.log.rejection={code:102,reason:'parameter',
            at:'2026-11-01T01:09:21-08:00',page:2,message:'NOT PUBLIC'};
          d.days[3].log.rejection.at='2026-10-30T11:00:00-07:00';
          d.days[6].log.rejection.at='2026-10-28T19:00:00-07:00';
        }""")
        self.open.click()
        rows=self.days.locator('.vp-op-line').all_inner_texts()
        self.assertEqual([i for i,r in enumerate(rows) if '领星返回 102' in r],[0,3,6])
        self.assertIn('已收盘中记录，待闭日回执',rows[6])
        self.assertIn('参数错误 · 美西 11/01 01:09:21 -08:00 · 第 2 页',rows[0])
        self.assertIn('3.21',rows[0])
        self.assertNotIn('NOT PUBLIC',self.days.inner_text())

    def test_rejection_outside_the_pin_or_unknown_does_not_hide_metrics(self):
        p=self.page
        for prop in (dict(reason='raw secret'),dict(reason='constructor'),dict(code='102'),dict(code=429),
                     dict(page=0),dict(page=1.5),dict(page=1000001),dict(at='2026-11-01T02:30:01-08:00'),
                     dict(at='2026-11-01T00:22:22-08:00'),dict(at='2026-10-31T23:59:59-07:00'),dict(at=None)):
            with self.subTest(prop=prop):
                p.evaluate("""prop=>{window.editHistory=d=>{
                   d.days[0].log.rejection={code:102,reason:'parameter',at:'2026-11-01T02:29:00-08:00',page:1,...prop};
                   d.days[3].log.rejection={code:102,reason:'parameter',at:'2026-10-29T18:31:00-07:00',page:1};
                   d.days[6].log={...d.days[3].log,status:'needs_close'};
                 };showList()}""",prop)
                self.open.click()
                self.days.get_by_text("3.21",exact=False).first.wait_for()
                self.assertNotIn('领星返回',self.days.inner_text())
                self.assertNotIn('raw secret',self.days.inner_text())

    def test_late_history_cannot_follow_switch_to_another_release(self):
        p=self.page
        p.evaluate("window.slow=true")
        self.open.click()
        p.wait_for_function("typeof window.finishHistory==='function'")
        p.evaluate("switchRelease()")
        self.open.wait_for()
        p.evaluate("async()=>{finishHistory();await new Promise(r=>setTimeout(r,0))}")
        self.assertEqual(self.days.count(),0)
        self.assertNotIn("45.25",p.locator('body').inner_text())
        self.assertEqual(len(p.evaluate("reads")),1)
        self.open.click()
        self.days.get_by_text("45.25",exact=False).first.wait_for()
        self.assertEqual(p.evaluate("reads.map(x=>x.q.release_id)"),["1000000198","1000000199"])

    def test_rejected_or_crossed_scope_does_not_show_amounts_or_retry(self):
        p=self.page
        for edit in ("d.release_id++","d.profile_id='123'","d.campaign_id='456'",
                     "d.start_date=d.end_date","d.child_asin='B0QA000001'","d.window=14",
                     "d.days.reverse()","d.days[1].log.events.reverse()",
                     "d.days[1].log.events[1].at=d.days[1].log.events[0].at",
                     "d.days[1].log.events[1].changed=false",
                     "d.days[1].log.received_at='2026-11-01T02:30:01-08:00'",
                     "d.days[1].log.received_at='2026-10-31T23:59:59-07:00'",
                     "d.days[0].log.status='needs_close'",
                     "d.days[1].log.events[1].at='2026-10-31T19:00:00-08:00'",
                     "d.days[1].log.status='empty'","d.days[0].log.status='restricted'",
                     "window.deny=true"):
            with self.subTest(edit=edit):
                p.evaluate("()=>{window.deny=false;window.editHistory=d=>{"+edit+"};showList();}")
                before=p.evaluate("reads.length")
                self.open.click()
                self.days.wait_for()
                p.wait_for_function("()=>!document.querySelector('[aria-busy=true]')")
                self.assertEqual(self.days.locator('[role=alert]').count(),1)
                self.assertNotIn("45.25",self.days.inner_text())
                self.assertNotIn("18.91",self.days.inner_text())
                self.assertEqual(p.evaluate("reads.length"),before+1)
                self.assertEqual(p.locator("dialog").count(),0)
