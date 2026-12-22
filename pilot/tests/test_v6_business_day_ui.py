"""Offline PC acceptance of the per-business-day automatic review calendar."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import unittest
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import test_v6_review_calendar_ui as calendar
import test_v6_review_export_ui as export


FIRST, LAST = "2025-12-23", calendar.TODAY
REPORT = export.DAY
PT = ZoneInfo("America/Los_Angeles")
BASE = dict(store_id=[calendar.PIN["store_id"]], release_id=[str(calendar.PIN["release_id"])])


def business(day, published=calendar.PIN["published_at"]):
    result = calendar.review(LAST)
    del result["run_day"], result["run_days"]
    result.update(report_date=day, first_day=FIRST, published_at=published)
    if day == REPORT:
        unchanged, revised = export.paired_review()["items"][:2]
        # A different snapshot was verified at D+3, then revised at D+8.
        unchanged.update(from_id=1000000012, to_id=1000000012, checked_at="2026-12-16T18:41:33-08:00",
                         before_published_at="2026-12-16T18:38:50-08:00",
                         after_published_at="2026-12-16T18:38:50-08:00")
        for pair, next_pair in zip(unchanged["products"], revised["products"]):
            pair.update(before=next_pair["before"].copy(), after=next_pair["before"].copy())
        result["items"][:2] = [unchanged, revised]
    for row in result["items"]:
        run = date.fromisoformat(day) + timedelta(days=row["checkpoint"])
        planned = datetime.combine(run, time(18, 35), PT)
        row.update(day=day, run_day=str(run), planned_at=planned.isoformat())
        if not row["checked_at"]:
            row["status"] = ("scheduled" if planned > datetime.fromisoformat(published) else
                             "pending" if str(run) == LAST else "no_record")
    return result


@unittest.skipIf(calendar.receipts.sync_playwright is None, "requires local Playwright")
class BusinessDayUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        calendar.ReviewCalendar.setUpClass.__func__(cls)

    tearDown = calendar.ReviewCalendar.tearDown
    start = calendar.ReviewCalendar.start
    button = export.ReviewExport.button
    download = export.ReviewExport.download

    def setUp(self):
        self.business_payloads = {}
        calendar.ReviewCalendar.setUp(self)
        self.by_business = self.dialog.locator('[data-rs="by-business"]')
        self.by_run = self.dialog.locator('[data-rs="by-run"]')
        self.report = self.dialog.locator('[data-rs="business-date"]')

    def route(self, route):
        req = route.request
        if req.url.startswith(calendar.ROOT + "reviews?"):
            params = parse_qs(urlsplit(req.url).query, keep_blank_values=True)
            if "report_date" in params:
                self.review_calls.append((req.method, params))
                day = params["report_date"][0]
                payload = self.business_payloads.get(day) or business(day, self.payload["published_at"])
                return route.fulfill(status=self.review_status, json=payload)
        return calendar.ReviewCalendar.route(self, route)

    def row(self, checkpoint):
        return self.calendar.locator(f'[data-checkpoint="{checkpoint}"]')

    def set_pin(self, end):
        self.page.evaluate("""values=>{
            Object.assign(window.pin, values);
            window.dispatchEvent(new Event('pilot-v6-context'));
        }""", dict(start_date=FIRST, end_date=end, published_at=self.payload["published_at"],
                   operating_window=dict(start_date=FIRST, end_date=LAST)))

    def open_business(self, end=REPORT, expected=None):
        self.set_pin(end)
        self.start()
        self.assertEqual(self.review_calls, [("GET", BASE)])
        self.assertEqual(self.day.input_value(), LAST)
        self.assertFalse(self.report.is_visible())
        self.by_business.click()
        self.assert_report(expected or end)

    def assert_report(self, day):
        self.report.wait_for()
        self.assertEqual(self.report.input_value(), day)
        self.assertEqual(self.review_calls[-1], ("GET", dict(BASE, report_date=[day])))
        self.assertEqual(self.calendar.locator("[data-checkpoint]").count(), 5)

    def test_business_day_has_its_own_execution_days_versions_and_downloads(self):
        self.open_business()
        self.assertEqual(self.report.get_attribute("type"), "date")
        self.assertEqual([self.report.get_attribute(k) for k in ("min", "max")], [FIRST, LAST])
        self.assertIn("核对无变化", self.row(3).inner_text())
        for value in ("2026-12-21 18:35", "北京 2026-12-22 10:35", "12-21 18:42:16",
                      "已修订", "F-14 → F-15", "−$1.003", "+$2.13"):
            self.assertIn(value, self.row(8).inner_text())
        for checkpoint in (15, 30, 60):
            self.assertIn("未到计划时间", self.row(checkpoint).inner_text())
            self.assertNotIn("$0", self.row(checkpoint).inner_text())
            self.assertFalse(self.button(checkpoint).count())
        self.row(8).get_by_role("button", name="修订明细").click()
        detail = self.dialog.locator(".rs-change-list")
        self.assertIn("$8.503", detail.inner_text())
        link = detail.locator('[data-rs="after"]').first.get_attribute("href")
        params = parse_qs(urlsplit(link).query)
        self.assertEqual([params[key][0] for key in ("start_date", "end_date", "release_id", "detail")],
                         [REPORT, REPORT, str(export.AFTER), calendar.CHILD])
        self.assertTrue(self.dialog.evaluate("""e=>e.scrollWidth<=e.clientWidth &&
            e.getBoundingClientRect().right<=innerWidth && e.getBoundingClientRect().height<=innerHeight"""))
        for k, run, before, after, delta in ((3, "2026-12-16", 1000000012, 1000000012, "0"),
                                             (8, export.RUN, export.BEFORE, export.AFTER, "-1.003")):
            rows = self.download(k)
            for row in rows.values():
                self.assertEqual((row["美西业务日"], row["复核执行日"], row["复核节点"]), (REPORT, run, f"D+{k}"))
                self.assertEqual((row["修订前版本"], row["修订后版本"]), (str(before), str(after)))
            self.assertEqual(Decimal(rows[calendar.CHILD]["广告花费净变化"]), Decimal(delta))
        self.assertEqual((len(self.review_calls), len(self.calls)), (2, 1))
        self.by_run.click()
        self.day.wait_for()
        self.assertEqual(self.day.input_value(), LAST)
        self.assertFalse(self.report.is_visible())
        self.assertNotIn(calendar.CHILD, self.dialog.inner_text())
        self.assertEqual(self.calendar.inner_text().count("未到计划时间"), 5)

    def test_pacific_transition_history_and_date_controls(self):
        day = "2026-10-28"
        payload = self.business_payloads[day] = business(day)
        payload["items"][1]["status"] = "unverified"
        self.open_business()
        self.report.fill(day)
        self.assert_report(day)
        for k, planned, local, status in ((3, "2026-10-31 18:35", "2026-11-01 09:35", "本版无回执"),
                                           (8, "2026-11-05 18:35", "2026-11-06 10:35", "待核实")):
            for value in (planned, "北京 " + local, status):
                self.assertIn(value, self.row(k).inner_text())
        self.assertNotIn("已修订", self.calendar.inner_text())
        self.assertFalse(self.calendar.locator('[data-rs="export-pairs"]').count())
        calls = len(self.review_calls)
        for invalid in ("", "2025-12-22", "2026-12-23"):
            self.report.fill(invalid)
            self.assertEqual(self.report.input_value(), day)
        self.assertEqual(len(self.review_calls), calls)
        self.report.fill(FIRST)
        self.assert_report(FIRST)
        self.assertEqual(self.calendar.inner_text().count("本版无回执"), 5)
        self.assertTrue(self.dialog.get_by_role("button", name="前一天").is_disabled())
        self.dialog.get_by_role("button", name="后一天").click()
        self.assert_report("2025-12-24")

    def test_out_of_range_pin_defaults_to_release_day_and_no_early_result(self):
        self.open_business("2026-12-23", expected=LAST)
        self.assertTrue(self.dialog.get_by_role("button", name="后一天").is_disabled())
        self.assertEqual(self.calendar.inner_text().count("未到计划时间"), 5)
        self.report.fill("2026-12-19")
        self.assert_report("2026-12-19")
        self.assertIn("2026-12-22 18:35", self.row(3).inner_text())
        self.assertIn("未到计划时间", self.row(3).inner_text())
        self.assertNotIn("本版暂无结果", self.calendar.inner_text())

    def test_pending_exactly_at_planned_time_is_not_past_or_scheduled(self):
        stamp = LAST + "T18:35:00-08:00"
        self.payload.update(published_at=stamp, server_time=stamp)
        data = self.payloads[LAST] = calendar.review(LAST)
        data.update(published_at=stamp)
        for row in data["items"]:
            row.update(status="pending")
        self.open_business("2026-12-14")
        self.assertIn("本版无回执", self.row(3).inner_text())
        self.assertIn("本版暂无结果", self.row(8).inner_text())
        self.assertEqual(self.calendar.inner_text().count("未到计划时间"), 3)
        self.assertNotIn("$0", self.calendar.inner_text())

    def test_wrong_scope_or_date_and_invalid_plans_hide_stale_details_and_export(self):
        self.open_business("2026-12-14")
        cases = [
            lambda d: d.update(release_id=d["release_id"]+1),
            lambda d: d.update(published_at=LAST+"T08:06:18-08:00"),
            lambda d: d.update(first_day="2025-12-24"),
            lambda d: d.update(report_date="2026-12-12"),
            lambda d: d.update(run_day=export.RUN, run_days=[export.RUN]),
            lambda d: d["items"].pop(),
            lambda d: d["items"][0].update(day="2026-12-12"),
            lambda d: d["items"][1].update(run_day="2026-12-20"),
            lambda d: d["items"][1].update(planned_at=export.RUN+"T18:35:00-07:00"),
            lambda d: d["items"][1].update(planned_at=export.RUN+"T18:35:01-08:00"),
            lambda d: d["items"][1].update(checked_at="2026-12-20T18:40:00-08:00"),
            lambda d: d["items"][2].update(status="pending"),
            lambda d: d["items"][3].update(status="no_record"),
        ]
        for i, mutate in enumerate(cases):
            with self.subTest(case=i):
                data = self.business_payloads[REPORT] = business(REPORT)
                mutate(data)
                if i == 0:
                    self.report.fill(REPORT)
                else:
                    self.dialog.get_by_role("button", name="重新读取").click()
                self.dialog.get_by_role("alert").wait_for()
                self.assertFalse(self.calendar.count())
                self.assertFalse(self.dialog.locator('[data-rs="export-pairs"]').count())
                self.assertNotIn("−$1.003", self.dialog.inner_text())
                self.assertEqual(self.review_calls[-1], ("GET", dict(BASE, report_date=[REPORT])))
        self.business_payloads.clear()
        self.dialog.get_by_role("button", name="重新读取").click()
        self.assert_report(REPORT)
        self.assertIn("已修订", self.row(8).inner_text())

    def test_delayed_report_cannot_overwrite_run_or_another_release(self):
        self.open_business("2026-12-14")
        p = self.page
        p.evaluate("""day=>{
            const get=fetch;
            window.fetch=async (url,opts)=>{
                const resp=await get(url,opts);
                if(!url.includes("report_date="+day))return resp;
                const data=await resp.json();
                window.oldSignal=opts.signal;
                return {ok:true,json:()=>new Promise(done=>window.late=()=>done(data))};
            };
        }""", REPORT)
        self.report.fill(REPORT)
        p.wait_for_function("typeof late==='function'")
        self.by_run.click()
        self.day.wait_for()
        self.assertTrue(p.evaluate("oldSignal.aborted"))
        p.evaluate("()=>{late();delete window.late}")
        self.assertEqual(self.calendar.inner_text().count("未到计划时间"), 5)
        self.assertNotIn("已修订", self.dialog.inner_text())
        self.by_business.click()
        p.wait_for_function("typeof late==='function'")
        p.evaluate("""()=>{
            window.pin={...pin,release_id:pin.release_id+1};
            dispatchEvent(new Event('pilot-v6-context'));
            window.abortedBeforeReply=oldSignal.aborted;
            late();
        }""")
        p.locator(".rs-dialog").wait_for(state="detached")
        self.assertTrue(p.evaluate("abortedBeforeReply"))
        self.assertFalse(self.calendar.count())

    def test_direct_day_link_requires_matching_release_and_returns_focus_to_origin(self):
        self.set_pin(LAST)
        p = self.page
        p.evaluate("""day=>{
            const origin=document.createElement('button');
            origin.id='open-review';
            origin.textContent='查看复核';
            origin.onclick=()=>PilotReviewCalendar.open(day,pin.release_id,origin);
            document.body.append(origin);
            PilotReviewCalendar.open(day,pin.release_id-1,origin);
            PilotReviewCalendar.open('2026-12-23',pin.release_id,origin);
            PilotReviewCalendar.open(day,pin.release_id,origin.cloneNode());
        }""", REPORT)
        self.assertFalse(self.dialog.count())
        origin = p.locator("#open-review")
        origin.press("Enter")
        self.assert_report(REPORT)
        self.assertEqual(self.by_business.get_attribute("aria-pressed"), "true")
        self.assertIn("已修订", self.row(8).inner_text())
        self.assertEqual((self.calls, len(self.review_calls)), ([], 1))
        p.keyboard.press("Escape")
        p.locator(".rs-dialog").wait_for(state="detached")
        self.assertTrue(origin.evaluate("e=>e===document.activeElement"))
        self.assertEqual(p.evaluate("pin.end_date"), LAST)
