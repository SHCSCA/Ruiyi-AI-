"""Only the isolated loopback calendar may be delayed. The report bodies stay authentic."""
from datetime import timedelta
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from screens import Review, check


DAY = timedelta(days=1)
CONTEXT = "/api/v2/operations/context"
TREND = "/api/v2/overview/trend"
CARDS = ".ops-body .ops-report:not(.is-refreshing) button[data-field]"


class Rollover(Review):
    def __init__(self, env, url):
        super().__init__(env, url)
        self.stale = True
        self.today = str(env.today)
        self.yesterday = str(env.today - DAY)
        self.start = str(env.today - 7*DAY)
        self.first = ""
        self.calendars = []
        self.reads = []
        self.restored = False
        self.views = {}
        self.stage = "startup"

    def allow(self, route):
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.scheme + "://" + parsed.netloc != self.url:
            return super().allow(route)  # Review rejects every other origin.
        if parsed.path == CONTEXT and request.method == "GET":
            try:
                source = route.fetch(max_redirects=0)
                check(source.status == 200, "context_status")
                original = source.json()
                check(original["today"] == original["last_day"] == self.today
                      and original["release_id"] == 1500000001, "fixture_calendar")
                self.first = original["first_day"]
                calendar = dict(original)
                if self.stale:
                    calendar.update(last_day=self.yesterday, closed_through=str(self.env.today-2*DAY))
                self.calendars.append({k:calendar[k] for k in ("today","last_day","closed_through","release_id")})
                return route.fulfill(status=200, json=calendar, content_type="application/json",
                                     headers={"cache-control":"no-store"})
            except Exception:
                self.issues["calendar_intercept"] += 1
                return route.abort()
        if request.method == "POST" and parsed.path == "/api/v2/alerts/markers":
            values = request.post_data_json
        else:
            values = {k:v[0] for k,v in parse_qs(parsed.query, keep_blank_values=True).items()}
        if "start_date" in values or "end_date" in values:
            start, end = values.get("start_date", ""), values.get("end_date", "")
            limit = self.yesterday if self.stale else self.today
            if not self.first or not self.first <= start <= end <= limit:
                self.blocked["out_of_range"] += 1
                return route.abort()
            self.reads.append((self.stage, start, end))
        return super().allow(route)

    def range(self, start, end):
        self.page.wait_for_function(r"""expected => document.querySelector('.dates .range')
            ?.textContent.trim().replace(/\s+/g,' ') === expected""", arg=f"{start} 至 {end}")

    def request(self, path, trigger, start, end):
        with self.page.expect_response(lambda r:urlsplit(r.url).path == path) as response:
            trigger()
        r = response.value
        params = parse_qs(urlsplit(r.url).query)
        check(r.status == 200 and params.get("start_date") == [start]
              and params.get("end_date") == [end], "wrong_report_query")
        self.range(start, end)
        return r

    def overview(self, trigger, start, end):
        response = self.request(TREND, trigger, start, end)
        self.page.locator(CARDS).first.wait_for()
        count = len(response.json()["items"])
        check(count == (7 if start != end else 1), "incomplete_overview")
        return count

    def login(self):
        self.stage = "overview"
        p = self.page
        p.goto(self.url+"/login?next=/workbench-next")
        p.locator("#login-user").fill("admin")
        p.locator("#login-password").fill(self.env.accounts["admin"])
        rows = self.overview(p.locator(".login-card button[type=submit]").click, self.start, self.yesterday)
        banner = p.locator(".publication [data-rollover]")
        banner.wait_for()
        check("今日首轮数据同步中" in banner.inner_text()
              and self.yesterday[5:] in banner.inner_text(), "rollover_banner")
        self.views[self.stage] = rows
        self.snap("m12-rollover-overview")

    def navigate(self):
        p = self.page
        for view, path, selector in (
            ("daily", "/api/v2/daily/summary", "table tbody tr"),
            ("matrix", "/api/v2/matrix", ".grid tbody tr"),
            ("ads", "/api/v2/ads/campaigns", "tr[data-campaign-id]"),
            ("terms", "/api/v2/ads/top-group", 'table[aria-label="客户搜索词"] tbody tr'),
        ):
            self.stage = view
            link = p.locator('.sidebar a[href="#'+view+'"]')
            self.request(path, link.click, self.start, self.yesterday)
            rows = p.locator(".ops-body "+selector)
            if view == "terms":
                # A group with no matching search terms has a genuine in-report empty state.
                rows.or_(p.locator('.ops-body .feedback[role="status"]')).first.wait_for()
            else:
                rows.first.wait_for()
            check(p.locator(".ops-body").is_visible() and
                  not p.locator('.ops-body .feedback[role="alert"]').count(), "report_not_rendered")
            self.views[view] = rows.count()
        self.stage = "overview_return"
        self.overview(p.locator('.sidebar a[href="#overview"]').click, self.start, self.yesterday)

    def presets(self):
        p = self.page
        def choose(label):
            return p.locator(".dates .presets").get_by_role("button", name=label, exact=True).click
        self.stage = "today"
        choose("今日")()
        yesterday = p.locator("[data-view-yesterday]")
        yesterday.wait_for()
        check(yesterday.inner_text().strip() == "查看昨日" and
              "美西刚过零点，今日首轮数据同步中" in p.locator(".feedback").first.inner_text(), "today_feedback")
        self.snap("m12-rollover-today")
        self.stage = "yesterday_action"
        self.overview(yesterday.click, self.yesterday, self.yesterday)
        self.stage = "seven_days"
        self.overview(choose("近7天"), self.start, self.yesterday)
        self.stage = "ready"
        body = p.locator(".ops-body").element_handle()
        self.stale = False
        # Trigger the existing visibility-driven GET, without a navigation, timer patch or POST.
        self.overview(lambda:p.evaluate("document.dispatchEvent(new Event('visibilitychange'))"),
                      str(self.env.today-6*DAY), self.today)
        p.locator(".publication .fresh").wait_for()
        check(body.evaluate("e=>e.isConnected && e===document.querySelector('.ops-body')")
              and not p.locator("[data-rollover]").count()
              and self.calendars[-1]["last_day"] == self.today, "automatic_transition")
        self.restored = True
        self.snap("m12-rollover-restored")

    def exercise(self, browser):
        context = browser.new_context(viewport={"width":1540,"height":1050}, locale="zh-CN",
                                      timezone_id="America/Los_Angeles", service_workers="block")
        try:
            context.route("**/*", self.allow)
            self.page = context.new_page()
            self.page.set_default_timeout(15000)
            self.page.on("response", self.response)
            self.page.on("pageerror", lambda _: self.issues.update(["script_error"]))
            self.login()
            self.navigate()
            self.presets()
        finally:
            context.close()


def run(env, url):
    review = Rollover(env, url)
    failure = ""
    try:
        with sync_playwright() as pw:
            binary = Path(pw.chromium.executable_path)
            if not binary.is_file():
                binary = Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
            browser = pw.chromium.launch(executable_path=str(binary), headless=True,
                                         args=["--disable-background-networking","--no-proxy-server"])
            try:
                review.exercise(browser)
            finally:
                browser.close()
    except Exception as exc:
        failure = review.stage + "/" + type(exc).__name__
    return dict(passed=not failure and review.restored and len(review.views) == 5 and
                review.attempts["login"] == 1 and not review.blocked and not review.issues,
                simulated=True, restored=review.restored, screens=[r["file"] for r in review.snaps],
                calendar=review.calendars, views=review.views, dated_requests=review.reads,
                network=dict(review.attempts), blocked=dict(review.blocked), issues=dict(review.issues),
                failure=failure)
