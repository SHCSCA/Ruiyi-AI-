"""Offline Chromium checks of the pinned, read-only automatic review calendar."""
from datetime import date,timedelta
import unittest
from urllib.parse import parse_qs,urlsplit

import test_v6_receipt_status_ui as receipts


ROOT="https://workbench.invalid/api/v2/sync/"
TODAY="2026-12-22"
YESTERDAY="2026-12-21"
PAIRS={f"P0QA{n:06d}":[f"B0QA{n*7+i:06d}" for i in range(7)] for n in range(4)}
CHILD=PAIRS["P0QA000000"][0]
PIN=receipts.PIN


def field(k,label,unit,before,after):
    return dict(key=k,label=label,unit=unit,before=before,after=after)


def review(day):
    entries=[]
    for k in (3,8,15,30,60):
        source=str(date.fromisoformat(day)-timedelta(days=k))
        state="scheduled" if day==TODAY else "pending"
        entries.append(dict(day=source,checkpoint=k,status=state,net=None,from_id=None,to_id=None,
                            checked_at=None,changes=[]))
    if day==YESTERDAY:
        unchanged=dict(status="unchanged",net=dict(amount="0",spend="0",ad_sales_amount="0"),
            checked_at=day+"T18:42:16-08:00",from_id=1000000014,to_id=1000000014)
        entries[0].update(unchanged)
        entries[1].update(unchanged)
        entries[1].update(status="revised",to_id=1000000015,net=dict(amount="0.00",spend="-1.003",ad_sales_amount="2.13"),
            changes=[
                dict(parent_asin="P0QA000000",child_asin=CHILD,fields=[
                    field("spend","广告花费","USD","8.503","7.500"),
                    field("ads_sp_cost","SP 花费","USD","8.503","7.500"),
                    field("ad_sales_amount","广告销售额","USD","10","12.13"),
                    field("acos","ACOS","%","85.03","61.83"),
                    field("roas","ROAS","number","1.18","1.62"),
                    field("natural_orders","自然订单","number","-3","0"),
                    field("seller_skus","MSKU","msku","3","3")]),
                dict(parent_asin="P0QA000001",child_asin=PAIRS["P0QA000001"][0],fields=[
                    field("ad_cpc","广告 CPC","USD",None,"0.987"),
                    field("impressions","曝光","number","9999999999999999","10000000000000000")])
            ])
        entries[2]["status"]="unverified"
        entries[3].update(unchanged)
        entries[3]["to_id"]=1000000015
        entries[4]["status"]="outside"
    return dict(store_id=PIN["store_id"],release_id=PIN["release_id"],stage="preview",release_kind="focus",
                timezone="America/Los_Angeles",published_at=PIN["published_at"],parent_count=4,child_count=28,
                first_day="2026-11-10",last_day=TODAY,run_day=day,run_days=[YESTERDAY],items=entries)


@unittest.skipIf(receipts.sync_playwright is None,"requires Playwright")
class ReviewCalendar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        receipts.ReceiptStatusUI.setUpClass.__func__(cls)

    def setUp(self):
        receipts.ReceiptStatusUI.setUp(self)
        self.review_calls=[]
        self.payloads={}
        self.review_status=200
        self.page.evaluate("""pairs=>{
            Object.assign(window.RuiyiFocus,{enabled:true,pairs,parents:Object.keys(pairs),children:Object.values(pairs).flat()});
        }""",PAIRS)
        self.history=self.dialog.get_by_role("tab",name="历史复核")
        self.inbox=self.dialog.get_by_role("tab",name="收件情况")
        self.calendar=self.dialog.locator(".rs-review-grid")
        self.day=self.dialog.get_by_label("复核执行日（美西）",exact=True)

    def route(self,route):
        req=route.request
        if req.url.startswith(ROOT+"reviews?"):
            params=parse_qs(urlsplit(req.url).query)
            self.review_calls.append((req.method,params))
            day=params.get("run_day",[TODAY])[0]
            data=self.payloads.get(day) or review(day)
            return route.fulfill(status=self.review_status,json=data)
        return receipts.ReceiptStatusUI.route(self,route)

    def tearDown(self):
        self.assertFalse(self.errors)

    def start(self):
        self.trigger.press("Enter")
        self.dialog.locator(".rs-summary").wait_for()
        self.assertEqual(self.inbox.get_attribute("aria-selected"),"true")
        self.assertEqual(self.review_calls,[])
        self.history.click()
        self.calendar.wait_for()

    def test_open_on_demand_keep_original_receipts_and_local_execution_date(self):
        self.start()
        self.assertIn("历史复核",self.trigger.get_attribute("title"))
        base=dict(store_id=[PIN["store_id"]],release_id=[str(PIN["release_id"])])
        self.assertEqual(self.review_calls,[("GET",base)])
        self.assertEqual(self.day.input_value(),TODAY)
        self.assertEqual(self.day.get_attribute("min"),"2026-11-10")
        self.assertEqual(self.day.get_attribute("max"),TODAY)
        self.assertEqual(self.calendar.locator('[data-checkpoint]').count(),5)
        self.assertEqual(self.calendar.inner_text().count("未到计划时间"),5)
        self.assertNotIn("$0",self.calendar.inner_text())
        self.assertIn("18:35",self.dialog.inner_text())
        self.assertIn("60 天",self.dialog.inner_text())
        self.assertNotIn("失败",self.dialog.inner_text())
        self.dialog.get_by_role("button",name="最近记录 "+YESTERDAY).click()
        self.calendar.get_by_text("已修订").wait_for()
        self.assertEqual(self.review_calls[-1],("GET",dict(base,run_day=[YESTERDAY])))
        self.assertEqual(self.day.input_value(),YESTERDAY)
        self.assertIn("待核实",self.calendar.inner_text())
        self.assertIn("超出入库范围",self.calendar.inner_text())
        self.assertIn("核对无变化",self.calendar.inner_text())
        self.assertIn("$0.00",self.calendar.inner_text())
        self.assertIn("F-14 → F-15",self.calendar.inner_text())
        self.assertIn("12-21 18:42:16",self.calendar.inner_text())
        self.assertIn("−$1.003",self.calendar.inner_text())
        self.assertIn("+$2.13",self.calendar.inner_text())
        self.assertNotIn("−$2.006",self.calendar.inner_text())
        self.inbox.click()
        self.assertTrue(self.dialog.locator(".rs-summary").is_visible())
        self.assertFalse(self.calendar.is_visible())
        self.inbox.press("ArrowRight")
        self.assertTrue(self.calendar.is_visible())
        self.assertEqual(self.day.input_value(),YESTERDAY)
        self.assertEqual((len(self.calls),len(self.review_calls)),(1,2))
        self.history.press("Home")
        self.assertTrue(self.dialog.locator(".rs-summary").is_visible())
        self.inbox.press("End")
        self.assertTrue(self.calendar.is_visible())
        self.dialog.get_by_role("button",name="回到本版日").click()
        self.calendar.wait_for()
        self.assertEqual(self.day.input_value(),TODAY)
        self.assertEqual(self.page.evaluate("window.pin"),PIN)
        self.page.keyboard.press("Escape")
        self.page.locator(".rs-dialog").wait_for(state="detached")
        self.assertTrue(self.trigger.evaluate("e=>e===document.activeElement"))
        self.trigger.click()
        self.dialog.locator(".rs-summary").wait_for()
        self.assertEqual((len(self.calls),len(self.review_calls)),(2,3))

    def test_zero_net_does_not_hide_opposing_amount_changes(self):
        d=review(YESTERDAY)
        self.payloads[YESTERDAY]=d
        def revision(k,changes):
            d["items"][k].update(status="revised",net=dict(amount="0",spend="0",ad_sales_amount="0"),
                checked_at=YESTERDAY+"T19:00:11-08:00",from_id=1000000015,to_id=1000000016,changes=changes)
        def change(i,f):
            return dict(parent_asin="P0QA000000",child_asin=PAIRS["P0QA000000"][i],fields=[f])
        revision(1,[change(0,field("spend","广告花费","USD","8.50","7.50")),
                    change(1,field("spend","广告花费","USD","2.50","3.50"))])
        revision(2,[change(0,field("impressions","曝光","number","123","125"))])
        revision(3,[change(0,field("seller_skus","MSKU","msku","2","2"))])
        self.start()
        self.day.fill(YESTERDAY)
        self.calendar.get_by_text("1 个子体 · 仅 MSKU").wait_for()
        self.assertIn("1 个子体 · 主要金额未变",self.calendar.inner_text())
        self.assertIn("2 个子体 · 主要金额变动",self.calendar.inner_text())
        self.assertNotIn("2 个子体 · 主要金额未变",self.calendar.inner_text())

    def test_expanded_detail_exact_values_and_layout(self):
        self.start()
        self.day.fill(YESTERDAY)
        button=self.calendar.get_by_role("button",name="2026-12-13 修订明细")
        button.press("Enter")
        body=self.calendar.locator(".rs-change-list")
        self.assertTrue(body.is_visible())
        self.assertEqual(button.get_attribute("aria-expanded"),"true")
        msg=body.inner_text()
        for v in (CHILD,"P0QA000000","P0QA000001","$8.503","$7.50","85.03%","61.83%",
                  "1.18","1.62","未返回","$0.987","−3","9,999,999,999,999,999","10,000,000,000,000,000",
                  "编码集合变更","3 个"):
            self.assertIn(v,msg)
        self.assertNotIn("倍",msg)
        for width in (1366,1540,1920):
            self.page.set_viewport_size(dict(width=width,height=768))
            self.assertTrue(self.dialog.evaluate("""e=>e.scrollWidth<=e.clientWidth&&
                e.getBoundingClientRect().right<=innerWidth&&e.getBoundingClientRect().height<=innerHeight&&
                [...e.querySelectorAll('.rs-change-list')].every(c=>c.scrollWidth<=c.clientWidth)
            """),width)
            self.assertTrue(self.calendar.evaluate("""e=>[...e.querySelectorAll('tr[data-checkpoint] .rs-num')].every(
                cell=>{const range=document.createRange();range.selectNodeContents(cell);
                       return new Set([...range.getClientRects()].map(r=>r.top)).size===1;})"""),width)
        button.press("Space")
        self.assertFalse(body.is_visible())
        self.assertEqual(button.get_attribute("aria-expanded"),"false")
        self.day.fill("2026-12-20")
        self.calendar.get_by_text("本版暂无结果").first.wait_for()
        self.assertNotIn("已修订",self.calendar.inner_text())
        self.assertNotIn(CHILD,self.dialog.inner_text())

    def test_bad_sources_never_leak_and_session_errors_do_not_retry(self):
        self.start()
        p=self.page
        cases=[
            lambda d:d.update(store_id="other"),
            lambda d:d.update(release_id=d["release_id"]+1),
            lambda d:d.update(published_at="2026-12-22T08:06:18-08:00"),
            lambda d:d.update(last_day="2026-12-23"),
            lambda d:d.update(run_day=TODAY),
            lambda d:d.update(run_days=["2026-12-23"]),
            lambda d:d.update(items=d["items"][:-1]),
            lambda d:d["items"][1].update(day="2026-12-14"),
            lambda d:d["items"][1].update(to_id=1000000018),
            lambda d:d["items"][1].update(checked_at="2026-12-22T01:08:12-08:00"),
            lambda d:d["items"][1].update(checked_at="2026-12-21T18:42:16-07:00"),
            lambda d:d["items"][1]["changes"][0].update(parent_asin="P0QA000003"),
            lambda d:d["items"][1]["changes"][0].update(child_asin="B0PRIVATE0"),
            lambda d:d["items"][1]["changes"][0]["fields"][0].update(label="PRIVATE"),
            lambda d:d["items"][1]["changes"][0]["fields"][0].update(unit="%"),
            lambda d:d["items"][1]["net"].update(spend="-2.006"),
            lambda d:d["items"][0].update(net=None),
            lambda d:d["items"][2].update(from_id=1000000005),
        ]
        for n,change in enumerate(cases):
            with self.subTest(n=n):
                d=review(YESTERDAY)
                change(d)
                self.payloads[YESTERDAY]=d
                if not n:self.day.fill(YESTERDAY)
                else:self.dialog.get_by_role("button",name="重新读取").click()
                self.dialog.get_by_role("alert").wait_for()
                self.assertEqual(self.calendar.count(),0)
                self.assertNotIn("PRIVATE",p.content())
                self.assertNotIn("18:42:16",self.dialog.inner_text())
        self.review_status=409
        self.dialog.get_by_role("button",name="重新读取").click()
        self.dialog.get_by_role("alert").wait_for()
        self.assertIn("版本已不可用",self.dialog.inner_text())
        self.assertEqual(self.dialog.get_by_role("button",name="重新读取").count(),0)
        self.assertEqual(len(self.review_calls),len(cases)+2)

    def test_abort_on_tab_switch_and_release_change(self):
        p=self.page
        p.evaluate("""()=>{
          const orig=fetch;
          window.fetch=async (url,opts)=>{
            const resp=await orig(url,opts);
            if(!url.includes('/reviews?'))return resp;
            const d=await resp.json();
            return {ok:true,json:()=>new Promise(done=>window.late=()=>done(d))};
          };
        }""")
        self.trigger.click()
        self.dialog.locator(".rs-summary").wait_for()
        self.history.click()
        p.wait_for_function("typeof late==='function'")
        self.inbox.click()
        p.evaluate("()=>{late();delete window.late}")
        self.assertEqual(self.calendar.count(),0)
        self.history.click()
        p.wait_for_function("typeof late==='function'")
        p.evaluate("""()=>{
          window.pin={...pin,release_id:pin.release_id+1};
          dispatchEvent(new Event('pilot-v6-context'));late();
        }""")
        p.locator(".rs-dialog").wait_for(state="detached")
        self.assertEqual(self.calendar.count(),0)
        self.assertEqual(len(self.review_calls),2)
