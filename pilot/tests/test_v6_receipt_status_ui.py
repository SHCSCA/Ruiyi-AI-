"""Offline PC checks for the receipt dialog, including a late response from a prior release."""
import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1] / "static" / "v6"
ORIGIN = "https://workbench.invalid"
STAMP = "2026-12-22T08:05:16-08:00"
PIN = dict(store_id="GOTONOVO-US", stage="preview", release_kind="focus", release_id=1000000017,
           product_received_at=STAMP, published_at="2026-12-22T08:06:17-08:00",
           product_provider="openapi", operating_window={"end_date": "2026-12-22"})


def receipt(day):
    def part(name, status="captured"):
        stamp = STAMP if status in ("captured", "empty") else None
        return dict(part=name, status=status, received_at=stamp)

    feeds = dict(promotion=[part("report")], terms=[part("keyword"), part("target")],
                 placements=[part("report")], operations=[part(name) for name in (
                     "campaigns", "adGroups", "productAds", "keywords", "targets", "negativeKeywords", "negativeTargets")])
    if day == 22:
        feeds["promotion"] = [part("report", "empty")]
        feeds["terms"] = [part("keyword", "missing"), part("target", "unverified")]
    if day == 21:
        feeds["placements"] = [part("report", "needs_close")]
    return dict(day=f"2026-12-{day}", intraday=day == 22, feeds=feeds,
                product=dict(rows=28, received_at=STAMP, source="openapi"))


def rejection(**changes):
    return dict(dict(code=102, reason="parameter", page=1, at=STAMP), **changes)


@unittest.skipIf(sync_playwright is None, "requires Playwright")
class ReceiptStatusUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        try:
            cls.browser = pw.chromium.launch(headless=True, executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                raise unittest.SkipTest("requires local Chromium")
            raise
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = p = self.browser.new_page(viewport={"width": 1280, "height": 780}, locale="zh-CN",
                                             timezone_id="Asia/Shanghai", service_workers="block")
        self.addCleanup(p.close)
        p.set_default_timeout(3000)
        self.calls, self.errors = [], []
        self.status = 200
        self.payload = dict(PIN, server_time="2026-12-22T08:07:00-08:00", child_count=28, parent_count=4,
                            timezone="America/Los_Angeles", days=[receipt(day) for day in (22, 21, 20)])
        p.on("pageerror", lambda exc: self.errors.append(str(exc)))
        p.route("**/*", self.route)
        p.goto(ORIGIN + "/workbench")
        p.add_style_tag(path=ROOT / "receipt-status.css")
        p.evaluate("""pin => {
            window.pin = pin;
            window.PilotV5 = {releaseContext: () => window.pin};
            window.RuiyiFocus = {release_kind: 'focus'};
        }""", PIN)
        p.add_script_tag(path=ROOT / "receipt-status.js")
        p.evaluate("window.dispatchEvent(new Event('pilot-v6-context'))")
        self.trigger = p.get_by_role("button", name="查看本版商品和广告收件情况")
        self.dialog = p.get_by_role("dialog")

    def route(self, route):
        req = route.request
        if req.url == ORIGIN + "/workbench":
            return route.fulfill(content_type="text/html", body='<div><span id="headerLastSync"></span><i>i</i></div>')
        if req.method != "GET" or not req.url.startswith(ORIGIN + "/api/v2/sync/receipts?"):
            self.errors.append("unexpected request")
            return route.abort()
        self.calls.append(req.url.split("?", 1)[1])
        route.fulfill(status=self.status, json=self.payload)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_click_and_keyboard_distinguish_receipts(self):
        self.assertEqual(self.calls, [])
        self.trigger.click()
        self.dialog.locator("table").wait_for()
        summary = self.dialog.locator(".rs-summary")
        self.assertIn("SP 每日分项覆盖", summary.inner_text())
        self.assertIn("其中空表分项", summary.inner_text())
        self.assertEqual(summary.locator("strong").all_inner_texts(), ["F-17", "28 款 × 3 天", "30 / 33", "1"])
        row = self.dialog.locator('[data-receipt-day="2026-12-22"]')
        for text in ("发布时盘中", "空表", "已收 0 / 2", "12-22 08:05:16"):
            self.assertIn(text, row.inner_text())
        row.get_by_role("button").press("Enter")
        detail = self.dialog.locator("#rs-2026-12-22")
        self.assertIn("缺回执", detail.inner_text())
        self.assertIn("待核实", detail.inner_text())
        self.dialog.get_by_role("button", name="2026-12-21 回执明细").press("Space")
        self.assertFalse(detail.is_visible())
        self.assertIn("待闭日回执", self.dialog.locator("#rs-2026-12-21").inner_text())
        self.page.keyboard.press("Escape")
        self.page.locator(".rs-dialog").wait_for(state="detached")
        self.assertTrue(self.trigger.evaluate("el => el === document.activeElement"))
        self.assertEqual(self.calls, ["store_id=GOTONOVO-US&release_id=1000000017"])

    def test_log_rejections_group_the_cause_but_keep_each_failure_clock(self):
        logs = self.payload["days"][0]["feeds"]["operations"]
        for i, item in enumerate(logs):
            item.update(status="missing", received_at=None,
                        rejection=rejection(at=f"2026-12-22T00:06:{i:02d}-08:00"))
        p = self.page
        p.set_viewport_size({"width":1366, "height":768})
        self.trigger.click()
        day = self.dialog.locator('[data-receipt-day="2026-12-22"]')
        self.assertIn("已收 0 / 7",day.inner_text())
        self.assertIn("7 项返回 102",day.inner_text())
        self.assertEqual(self.dialog.locator(".rs-rejected-count").count(),1)
        self.assertEqual(self.dialog.locator(".rs-summary strong").all_inner_texts(),
                         ["F-17","28 款 × 3 天","23 / 33","1"])
        day.get_by_role("button").click()
        panel=self.dialog.locator("#rs-2026-12-22")
        self.assertEqual(panel.inner_text().count("领星返回 102 · 参数错误 · 第 1 页"),1)
        self.assertEqual(panel.locator(".rs-rejected-time").count(),7)
        self.assertIn("拒绝 12-22 00:06:06 -08:00",panel.inner_text())
        self.assertEqual(panel.locator("time").first.get_attribute("datetime"),logs[0]["rejection"]["at"])
        for width in (1366,1540,1920):
            p.set_viewport_size({"width":width, "height":768})
            self.assertTrue(self.dialog.evaluate("""d=>d.scrollWidth<=d.clientWidth&&
                d.getBoundingClientRect().right<=innerWidth&&
                [...d.querySelectorAll('.rs-line')].every(x=>x.scrollWidth<=x.clientWidth)&&
                [...d.querySelectorAll('.rs-rejected-time')].every(x=>
                    x.previousElementSibling.getBoundingClientRect().right<=x.getBoundingClientRect().left+1)"""))
        self.assertEqual(len(self.calls),1)

    def test_partial_log_rejections_never_change_successes_or_other_feeds(self):
        feeds=self.payload["days"][0]["feeds"]
        logs=feeds["operations"]
        for item in (*logs,*feeds["terms"],*feeds["promotion"]):
            item.update(rejection=rejection(request_id="PRIVATE-ID",message="PRIVATE-MESSAGE"))
        logs[0].update(status="empty")
        logs[1].update(status="missing",received_at=None)
        logs[2].update(status="unverified",received_at=None,rejection=rejection(reason="unclassified",page=3))
        logs[3].update(status="needs_close",received_at=None,rejection=rejection(reason="date_range",page=2))
        self.trigger.click()
        day=self.dialog.locator('[data-receipt-day="2026-12-22"]')
        summary=day.locator("td").nth(4).inner_text()
        for label in ("已收 4 / 7 · 空 1","3 项返回 102","12-22 08:05:16"):
            self.assertIn(label,summary)
        day.get_by_role("button").click()
        panel=self.dialog.locator("#rs-2026-12-22")
        self.assertEqual(panel.locator(".rs-rejected-time").count(),3)
        self.assertEqual(panel.locator(".rs-rejected-reason").all_inner_texts(),
                         ["参数错误 · 第 1 页","原因待核实 · 第 3 页","日期范围错误 · 第 2 页"])
        self.assertNotIn("PRIVATE",self.page.content())
        self.assertNotRegex(panel.inner_text(),r"权限不足|频率受限|暂不支持当日查询")
        self.assertEqual(len(self.calls),1)

    def test_rejected_log_metadata_is_optional_and_fails_closed(self):
        wrong=[None,False,[],{},rejection(code="102"),rejection(code=429),rejection(reason="constructor"),
               rejection(reason=["parameter"]),rejection(reason="<b>PRIVATE</b>"),rejection(page=0),
               rejection(page=True),rejection(page=1.5),rejection(page="1"),rejection(page=1000001),
               rejection(at="2026-12-22T08:06:18-08:00"),rejection(at="2026-12-22T07:10:17-07:00"),
               rejection(at="2026-12-21T23:59:59-08:00"),rejection(at="2026-12-22T11:06:16Z")]
        logs=self.payload["days"][0]["feeds"]["operations"]
        for i in range(0,len(wrong),7):
            for n,item in enumerate(logs):
                item.update(status="missing",received_at=None,rejection=wrong[(i+n)%len(wrong)])
            self.trigger.click()
            self.dialog.get_by_role("button",name="2026-12-22 回执明细").click()
            self.assertIn("已收 0 / 7",self.dialog.inner_text())
            self.assertNotIn("PRIVATE",self.page.content())
            self.assertNotIn("102",self.dialog.inner_text())
            self.assertEqual(self.dialog.locator(".rs-rejected-time,.rs-rejection-note").count(),0)
            self.page.keyboard.press("Escape")
            self.page.locator(".rs-dialog").wait_for(state="detached")

    def test_recovered_logs_are_only_a_history_note_and_preserve_empty_status(self):
        logs=self.payload["days"][0]["feeds"]["operations"]
        for index,item in enumerate(logs):
            item.update(recovered_after_rejection=rejection(
                at=f"2026-12-22T07:05:{index:02d}-08:00", extra="PRIVATE"))
        logs[2]["status"]="empty"
        self.trigger.click()
        day=self.dialog.locator('[data-receipt-day="2026-12-22"]')
        self.assertIn("已收 7 / 7 · 空 1",day.inner_text())
        self.assertNotIn("102",self.dialog.inner_text())
        self.assertEqual(self.dialog.locator(".rs-rejected-count,.rs-rejection-note").count(),0)
        day.get_by_role("button").click()
        panel=self.dialog.locator("#rs-2026-12-22")
        notes=panel.locator(".rs-recovered")
        self.assertEqual(notes.count(),7)
        self.assertIn("曾返回 102，后续已收空表",notes.nth(2).inner_text())
        self.assertIn("已收",notes.first.inner_text())
        self.assertIn("参数错误 · 第 1 页",notes.first.inner_text())
        self.assertIn("拒绝登记 12-22 07:05:00 -08:00",notes.first.inner_text())
        self.assertIn("12-22 08:05:16 -08:00",panel.inner_text())
        self.assertNotIn("刷新被拒",self.dialog.inner_text())
        self.assertNotIn("PRIVATE",self.page.content())
        self.assertEqual(len(self.calls),1)
        self.assertTrue(self.dialog.evaluate("""n=>[n,...n.querySelectorAll('.rs-recovered,.rs-parts')]
          .every(row=>row.scrollWidth<=row.clientWidth+1)"""))

    def test_recovery_requires_one_earlier_valid_rejection_and_a_verified_receipt(self):
        logs=self.payload["days"][0]["feeds"]["operations"]
        prior=rejection(at="2026-12-22T07:30:00-08:00")
        for item in logs:
            item["recovered_after_rejection"]=prior.copy()
        logs[0]["recovered_after_rejection"]=rejection(at=STAMP)
        logs[1]["recovered_after_rejection"]=rejection(at="2026-12-22T08:05:17-08:00")
        logs[2]["recovered_after_rejection"]=rejection(at="2026-12-21T07:30:00-08:00")
        logs[3]["recovered_after_rejection"].update(reason="PRIVATE")
        logs[4]["rejection"]=prior
        logs[5]["latest_failed_refresh"]=rejection(at=PIN["published_at"])
        logs[6].update(status="missing",received_at=None)
        self.trigger.click()
        self.dialog.get_by_role("button",name="2026-12-22 回执明细").click()
        self.assertIn("已收 6 / 7",self.dialog.inner_text())
        self.assertFalse(self.dialog.locator(".rs-recovered").count())
        self.assertNotIn("102",self.dialog.inner_text())
        self.assertNotIn("PRIVATE",self.page.content())
        self.assertEqual(len(self.calls),1)

    def test_rejected_refresh_does_not_erase_a_verified_receipt_or_add_an_empty_one(self):
        logs=self.payload["days"][0]["feeds"]["operations"]
        logs[0].update(status="empty",latest_failed_refresh=rejection(at=PIN["published_at"],token="PRIVATE"))
        logs[1].update(latest_failed_refresh=rejection(at=STAMP))
        logs[2].update(latest_failed_refresh=rejection(at="2026-12-22T08:06:18-08:00"))
        self.trigger.click()
        day=self.dialog.locator('[data-receipt-day="2026-12-22"]')
        self.assertIn("已收 7 / 7 · 空 1",day.inner_text())
        self.assertIn("1 项刷新被拒",day.inner_text())
        self.assertIn("此前有效回执",self.dialog.inner_text())
        day.get_by_role("button").click()
        panel=self.dialog.locator("#rs-2026-12-22")
        self.assertIn("12-22 08:05:16 -08:00",panel.inner_text())
        self.assertIn("刷新被拒 · 12-22 08:06:17 -08:00",panel.inner_text())
        self.assertIn("领星返回 102 · 参数错误",panel.inner_text())
        self.assertEqual(panel.locator(".rs-rejected-reason").count(),1)
        self.assertNotIn("PRIVATE",self.page.content())
        self.assertTrue(self.dialog.evaluate("d=>d.clientWidth+1>=d.scrollWidth"))

    def test_rejection_may_be_after_close_up_to_exact_cutoff(self):
        logs=self.payload["days"][1]["feeds"]["operations"]
        logs[0].update(status="needs_close",received_at=None,
                       rejection=rejection(at=PIN["published_at"],reason="day_not_ready",page=2))
        logs[1].update(status="missing",received_at=None,
                       rejection=rejection(at="2026-12-21T22:37:00-08:00",reason="parameter",page=1))
        self.trigger.click()
        self.dialog.get_by_role("button",name="2026-12-21 回执明细").click()
        detail=self.dialog.locator("#rs-2026-12-21")
        self.assertIn("领星返回 102 · 当日数据尚未就绪 · 第 2 页",detail.inner_text())
        self.assertIn("拒绝 12-22 08:06:17 -08:00",detail.inner_text())
        self.assertNotIn("参数错误",detail.inner_text())
        self.assertEqual(detail.locator(".rs-rejected-time").count(),1)
        self.assertEqual(len(self.calls),1)

    def test_conflict_no_automatic_retry(self):
        self.status = 409
        self.trigger.press("Space")
        self.assertIn("此版本已不可用", self.dialog.get_by_role("alert").inner_text())
        self.assertEqual(self.dialog.locator("table").count(), 0)
        self.assertEqual(self.dialog.get_by_role("button", name="重新读取").count(), 0)
        self.dialog.get_by_role("button", name="关闭收件情况").click()
        self.page.locator(".rs-dialog").wait_for(state="detached")
        self.assertEqual(len(self.calls), 1)

    def test_release_switch_closes_dialog_and_ignores_late_response(self):
        p = self.page
        p.evaluate("""() => {
            const fetch = window.fetch;
            window.fetch = async (...args) => {
                const data = await (await fetch(...args)).json();
                return {ok: true, json: () => new Promise(done => window.finishOld = () => done(data))};
            };
        }""")
        self.trigger.press("Enter")
        p.wait_for_function("typeof window.finishOld === 'function'")
        p.evaluate("""() => {
            window.pin = {...window.pin, release_id: 1000000018};
            window.dispatchEvent(new Event('pilot-v6-context'));
        }""")
        p.locator(".rs-dialog").wait_for(state="detached")
        p.evaluate("window.finishOld()")
        self.assertEqual(p.locator(".rs-dialog").count(), 0)
        self.assertEqual(len(self.calls), 1)
