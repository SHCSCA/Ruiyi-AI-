"""Offline PC validation of the template directory with synthetic pilot products."""
import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright=None

STATIC=Path(__file__).resolve().parents[1]/"static"/"v6"
DAY="2026-12-22"
STAMP=DAY+"T09:22:30-08:00"
PIN=dict(store_id="GOTONOVO-US",stage="preview",release_id=1000000077,published_at=STAMP,
         day=DAY,child_asin="B0QA000000")
PAIRS={f"P0QA{p:06d}":[f"B0QA{p*7+j:06d}" for j in range(7)] for p in range(4)}


def sample():
    def campaign(i):
        return dict(campaign_id=str(91822222222000000+i),campaign_name="哑黑色 · 浴室龙头 "+str(i),
                    parents=[f"P0QA{i//7:06d}"],children=[f"B0QA{i:06d}"],
                    observed_at=DAY+"T08:45:12-08:00",phase="snapshot",base_budget="20.0000",
                    daily_budget="1.00" if i!=3 else None,
                    serving_status="CAMPAIGN_OUT_OF_BUDGET" if i<11 else "CAMPAIGN_STATUS_ENABLED")
    def template(label,letter,first,n):
        return dict(template_key=letter*64,name=label,template_type=2,status=1,is_valid=1,
                    timezone="America/Los_Angeles",start_date="2026-09-01 00:00:00",
                    end_date="2027-12-31 23:59:59",campaigns=[campaign(i) for i in range(first,first+n)])
    return dict(store_id=PIN["store_id"],release_id=PIN["release_id"],stage="preview",
                published_at=STAMP,day=DAY,timezone="America/Los_Angeles",currency="USD",
                basis="observed_bindings",rule_definition=None,status="ready",
                templates=[template("日常预算 · 卫浴","a",0,13),template("冬季 · 新品","b",13,2)])


@unittest.skipIf(sync_playwright is None,"requires Playwright")
class TimingRoster(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw=sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        try:
            cls.browser=pw.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                raise unittest.SkipTest("requires local Chromium")
            raise
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p=p=self.browser.new_page(locale="zh-CN",timezone_id="Asia/Shanghai",
            viewport={"width":1366,"height":768},service_workers="block")
        self.addCleanup(p.close)
        self.errors=[]
        p.set_default_timeout(2500)
        p.on("pageerror",lambda e:self.errors.append(str(e)))
        p.route("**/*",lambda route: (self.errors.append("unexpected outbound request"),route.abort()))
        p.set_content('<button id="trigger">分时策略</button>')
        p.add_style_tag(path=STATIC/"timing-roster.css")
        p.add_script_tag(path=STATIC/"timing-roster.js")
        p.evaluate("""([pin,pairs,data])=>{
          window.pin=pin;window.data=data;window.n=0;
          window.RuiyiFocus={enabled:true,release_kind:'focus',pairs,parents:Object.keys(pairs),children:Object.values(pairs).flat()};
          window.PilotV5={releaseContext:()=>({...window.pin,release_kind:'focus',role:'viewer'})};
          const trigger=document.querySelector('#trigger');
          trigger.onclick=()=>window.PilotTimingRoster.open({origin:trigger,pin:window.pin,campaignId:window.campaignId,
            read:async signal=>{window.signal=signal;window.n++;
              if(window.delayed)await new Promise(end=>window.finish=end);
              return window.data;},onSelect:c=>window.selected=c});
        }""",[PIN,PAIRS,sample()])
        self.open=p.locator("#trigger")
        self.modal=p.get_by_role("dialog",name="分时策略")
        self.rows=self.modal.locator("tbody tr")

    def tearDown(self):
        self.assertEqual(self.errors,[])

    def test_default_filter_expand_search_and_select_with_no_extra_read(self):
        self.open.click()
        self.assertEqual(self.rows.count(),13)
        self.assertEqual(self.modal.locator(".tr-current").count(),1)
        self.assertIn("2 个模板 · 15 个活动",self.modal.inner_text())
        self.assertIn("11 个预算用尽",self.modal.inner_text())
        self.assertIn("未取得完整分时排期",self.modal.inner_text())
        self.assertIn("$20.00",self.rows.first.inner_text())
        self.assertEqual(self.rows.nth(3).locator("td").nth(2).inner_text(),"—")
        self.assertTrue(self.modal.evaluate("e=>[e,e.querySelector('.tr-scroll')].every(n=>n.scrollWidth<=n.clientWidth+1)"))
        self.modal.get_by_role("button",name="当前商品",exact=True).click()
        self.assertEqual(self.rows.count(),1)
        self.assertEqual(self.modal.locator(".tr-tally").inner_text(),"匹配 1 个模板 · 1 个活动 / 试点已核实 2 个模板 · 15 个活动")
        self.assertIn("当前匹配 1 / 试点已核实 13",self.modal.locator(".tr-count").inner_text())
        self.assertIn("匹配中 1 个预算用尽",self.modal.locator(".tr-count").inner_text())
        self.modal.get_by_role("button",name="整个试点").click()
        second=self.modal.get_by_role("button",name="冬季 · 新品")
        second.press("Enter")
        self.assertEqual(self.rows.count(),2)
        second.press("Space")
        self.assertEqual(self.rows.count(),0)
        query=self.modal.get_by_role("searchbox")
        for term,n in (("冬季",2),("P0QA000002",1),("b0qa000004",1),("龙头 13",1),("无匹配",0)):
            query.fill(term)
            self.assertEqual(self.rows.count(),n)
        self.modal.get_by_role("button",name="查看全部").click()
        query.fill("91822222222000014")
        self.assertIn("当前匹配 1 / 试点已核实 2",self.modal.locator(".tr-count").inner_text())
        self.assertFalse(self.modal.locator(".tr-count .tr-spent").count())
        self.rows.get_by_role("button").click()
        self.assertEqual(self.p.evaluate("window.selected.campaign_id"),"91822222222000014")
        self.assertEqual(self.p.evaluate("window.n"),1)
        self.assertFalse(self.modal.count())

    def test_campaign_link_selects_exact_id_and_keeps_siblings_under_same_named_templates(self):
        self.p.evaluate("""()=>{
          window.pin.child_asin="B0QA000014";
          window.campaignId="91822222222000014";
          const [other,target]=window.data.templates;
          target.name=other.name;
          other.campaigns[0].campaign_name=window.campaignId;
          target.campaigns[0].children.push(window.pin.child_asin);
          target.campaigns[0].parents.push("P0QA000002");
          window.data.observed_day="2026-12-21";
          for(const t of window.data.templates)for(const c of t.campaigns)c.observed_at="2026-12-21T08:45:12-08:00";
        }""")
        self.open.click()
        self.assertIn("历史观测 2026-12-21",self.modal.inner_text())
        self.assertIn("含当前活动",self.modal.locator(".tr-template[aria-expanded=true]").inner_text())
        self.assertEqual(self.rows.count(),2)
        self.assertEqual(self.rows.first.get_attribute("data-campaign-id"),"91822222222000014")
        self.assertEqual(self.rows.first.get_attribute("aria-current"),"true")
        self.assertEqual(self.rows.nth(1).get_attribute("data-campaign-id"),"91822222222000013")
        self.assertEqual(self.modal.locator(".tr-target").count(),1)
        search=self.modal.get_by_role("searchbox")
        search.fill("龙头 13")
        self.assertFalse(self.modal.locator(".tr-target").count())
        self.assertNotIn("含当前活动",self.modal.inner_text())
        search.fill("")
        self.rows.first.get_by_role("button").click()
        self.assertEqual(self.p.evaluate("window.selected.campaign_id"),"91822222222000014")
        self.assertEqual(self.p.evaluate("window.n"),1)

    def test_absent_foreign_and_inexact_campaign_links_never_pick_another_template(self):
        for value in ("91822222222000001","9182222222200000","91822222222000099",91822222222000000,None):
            self.p.evaluate("id=>window.campaignId=id",value)
            self.open.click()
            self.assertIn("本版无可核实绑定",self.modal.inner_text())
            self.assertFalse(self.rows.count())
            self.assertFalse(self.modal.locator(".tr-template").count())
            reads=self.p.evaluate("window.n")
            self.modal.get_by_role("button",name="查看全部").click()
            self.assertEqual(self.rows.count(),13)
            self.assertFalse(self.modal.locator(".tr-target").count())
            self.assertEqual(self.p.evaluate("window.n"),reads)
            self.p.keyboard.press("Escape")
            self.p.locator("dialog").wait_for(state="detached")

    def test_parent_campaign_link_and_child_change_while_reading(self):
        self.p.evaluate("""()=>{window.pin.parent_asin="P0QA000000";window.pin.child_asin=null;
          window.campaignId="91822222222000005"}""")
        self.open.click()
        self.assertEqual(self.rows.first.get_attribute("data-campaign-id"),"91822222222000005")
        self.assertEqual(self.rows.count(),13)
        self.p.keyboard.press("Escape")
        self.p.locator("dialog").wait_for(state="detached")
        self.p.evaluate("window.delayed=true")
        self.open.click()
        self.p.wait_for_function("typeof window.finish==='function'")
        self.p.evaluate("""()=>{window.pin.child_asin="B0QA000000";
          window.dispatchEvent(new Event('pilot-v6-context'));window.finish()}""")
        self.assertFalse(self.modal.count())
        self.assertTrue(self.p.evaluate("window.signal.aborted&&!window.selected"))

    def test_escape_abort_and_late_response_from_different_release(self):
        self.open.click()
        self.modal.get_by_role("searchbox").fill("季")
        self.p.keyboard.press("Escape")
        self.p.locator("dialog").wait_for(state="detached")
        self.assertTrue(self.open.evaluate("e=>document.activeElement===e"))
        self.p.evaluate("window.delayed=true")
        self.open.press("Enter")
        self.p.wait_for_function("typeof window.finish==='function'")
        self.p.evaluate("""()=>{window.pin.release_id++;window.dispatchEvent(new Event('pilot-v6-context'));window.finish()}""")
        self.assertTrue(self.p.evaluate("window.signal.aborted"))
        self.assertFalse(self.modal.count())

    def test_current_campaign_is_visible_in_long_list_and_context_closes_selection(self):
        self.p.evaluate("window.pin.child_asin='B0QA000012'")
        self.open.click()
        self.assertIn("龙头 12",self.rows.first.inner_text())
        self.assertIn("当前商品",self.rows.first.inner_text())
        self.p.evaluate("""()=>{window.pin.end_date='2026-12-20';window.dispatchEvent(new Event('pilot-v6-context'))}""")
        self.assertFalse(self.modal.count())
        self.assertTrue(self.p.evaluate("window.signal.aborted&&!window.selected"))

    def test_parent_scope_unavailable_and_escaped_template_label(self):
        self.p.evaluate("""()=>{window.pin.child_asin=null;window.pin.parent_asin='P0QA000002';
          window.data.templates[0].name='<img src=x onerror=alert(1)>'}""")
        self.open.click()
        self.assertEqual(self.modal.locator("img").count(),0)
        self.modal.get_by_role("button",name="当前商品",exact=True).click()
        self.assertEqual(self.rows.count(),1)
        self.modal.get_by_role("button",name="关闭分时策略").click()
        self.p.evaluate("window.data={...window.data,templates:[],status:'unavailable'}")
        self.open.click()
        self.assertIn("无法判断",self.modal.inner_text())

    def test_cross_scope_late_wrong_currency_wrong_membership_and_repeated_campaign(self):
        for change in ("d.release_id++","d.day='2026-12-21'","d.currency='EUR'","t.status=0",
                       "c.observed_at='2026-12-22T10:00:00-08:00'","c.observed_at='2026-12-22T08:00:00-07:00'",
                       "c.children=['B0QA000099']","c.parents=['P0QA000001']","c.base_budget='-5'",
                       "d.templates[1].campaigns.push(c)","d.rule_definition={}"):
            self.p.evaluate("d=>{window.data=d;const t=d.templates[0],c=t.campaigns[0];"+change+"}",sample())
            self.open.click()
            self.modal.get_by_role("alert").wait_for()
            self.assertEqual(self.rows.count(),0)
            self.modal.get_by_role("button",name="关闭分时策略").click()
            self.p.locator("dialog").wait_for(state="detached")
