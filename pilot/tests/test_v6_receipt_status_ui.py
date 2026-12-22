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
