"""S2.1 Playwright acceptance. Only the synthetic test_m1 web app may be visited."""
from collections import Counter
from datetime import date, timedelta
import os
from pathlib import Path
import re
import traceback
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from screens import Review, check


VIEWS = [(w, h, theme) for w, h in ((1280,1040), (820,1110), (390,880)) for theme in ("light","dark")]
REVIEW = "/workbench-next#terms?view=review"
LIST = "/api/v2/terms/review"
GROUP = re.compile(re.escape(LIST) + "/[a-f0-9]{64}")
PANEL = "dialog[open] .review-drawer"
OPEN = ".review-list tbody [data-review-open]"
ROWS = "tr[data-trend-day]"
VIEWS_PER_MODE = ("todo", "drawer", "daily", "all", "blocked")

GEOMETRY = """node=>{
    const nodes=[node,...node.querySelectorAll(
      '.review-sheet,.review-list,.controls,.review-body,.term-card,.daily-trend,.daily-box,.records,.daily-tbl'
    )].filter(n=>n.clientWidth>0)
    const dialog=node.closest('dialog')
    const r=(dialog||node).getBoundingClientRect()
    return {
      overflow: Math.max(0,...nodes.map(n=>n.scrollWidth-n.clientWidth)),
      inside:r.left>=-1 && r.right<=innerWidth+1 && (!dialog||(r.top>=-1 && r.bottom<=innerHeight+1)),
      inspected:nodes.length
    }
}"""

CHART = """svg=>{
    const dates=selector=>Array.from(svg.querySelectorAll(selector),n=>n.dataset.cpcDay||n.dataset.spendDay)
    const matrix=svg.getScreenCTM()
    const paths=[...svg.querySelectorAll('path.cpc-line')]
    return {
      aspect:svg.getAttribute('preserveAspectRatio')!=='none' && matrix.a>0 && Math.abs(matrix.a-matrix.d)<.0001,
      grid:svg.querySelectorAll('.gridline').length,
      average:svg.querySelectorAll('.average').length,
      bars:dates('[data-spend-day]'),
      cpc:dates('[data-cpc-day]'),
      segments:paths.map(n=>(n.getAttribute('d').match(/C/g)||[]).length),
      animated:getComputedStyle(svg.querySelector('.series')).animationName!=='none',
      valid:!svg.querySelector('[d*="NaN"], [d*="Infinity"]')
    }
}"""


def checked_target(env, url):
    parsed = urlsplit(url)
    hosts = ("127.0.0.1", "localhost", "::1")
    check(__debug__ and parsed.scheme == "http" and parsed.hostname in hosts
          and parsed.port and parsed.port >= 1024 and parsed.path in ("", "/")
          and not (parsed.username or parsed.password or parsed.query or parsed.fragment), "loopback_required")
    settings = conninfo_to_dict(env.owner)
    check(settings.get("host") in hosts and settings.get("dbname") == "test_m1"
          and not settings.get("service") and not settings.get("hostaddr")
          and settings.get("port", "").isdigit() and int(settings["port"]) not in (5432,55471),
          "isolated_db_required")
    out = Path(env.out)
    check(out.resolve(strict=True) == out and out.is_dir()
          and not out.is_relative_to(Path(__file__).resolve().parents[2])
          and not any(out.glob("s21-*.png")), "fresh_evidence_directory_required")
    check(len(env.families) == 4 and sum(map(len, env.families.values())) == 28, "synthetic_scope")
    return out


def chart_expected(items):
    """Count real adjacent pairs. Two points separated by an empty day cannot form a line."""
    valid, paid, runs = [], [], []
    length = 0
    for row in items:
        if float(row["spend"] or 0) > 0:
            paid.append(row["day"])
        if row["cpc"] is not None:
            check(float(row["clicks"] or 0) > 0 and row["spend"] is not None, "undefined_cpc")
            valid.append(row["day"])
            length += 1
        else:
            if length > 1:
                runs.append(length - 1)
            length = 0
    if length > 1:
        runs.append(length - 1)
    return paid, valid, runs


class Tour(Review):
    def __init__(self, env, url):
        self.out = checked_target(env, url)
        self.url, self.env = url.rstrip("/"), env
        self.snaps, self.checks = [], {}
        self.issues, self.attempts, self.blocked = Counter(), Counter(), Counter()
        self.stage = "entry"

    def allow(self, route):
        req = route.request
        path = urlsplit(req.url)
        if path.scheme + "://" + path.netloc != self.url:
            self.blocked["other_origin"] += 1
            return route.abort()
        if req.method == "POST":
            allowed = False
            if not path.query and req.headers.get("origin") == self.url:
                if path.path == "/api/v2/auth/login":
                    allowed = self.stage == "login" and not self.attempts["login"]
                if path.path == "/api/v2/alerts/markers":
                    body = req.post_data_json
                    allowed = (isinstance(body, dict) and body.get("view") in ("terms", "overview")
                               and body.keys() <= {"view","keys","start_date","end_date","release_id","category"}
                               and isinstance(body.get("keys"), list) and len(body["keys"]) <= 50)
            if not allowed:
                self.blocked["unauthorized_post"] += 1
                return route.abort()
        return super().allow(route)

    def response(self, r):
        path = urlsplit(r.url).path
        if path == LIST:
            self.attempts["list"] += 1
        elif GROUP.fullmatch(path):
            self.attempts["detail"] += 1
        elif path.startswith("/api/v2/ads/groups/") and path.endswith("/terms"):
            self.attempts["group"] += 1
        super().response(r)

    def login_admin(self):
        self.stage = "login"
        p = self.page
        p.goto(self.url + "/login")
        p.locator("#login-user").fill("admin")
        p.locator("#login-password").fill(self.env.accounts["admin"])
        with p.expect_response(lambda r: urlsplit(r.url).path == "/api/v2/auth/login") as reply:
            p.locator(".login-card button[type=submit]").click()
        check(reply.value.status == 200, "login_failed")
        p.wait_for_url(re.compile(r"/workbench-next(?:#.*)?$"))
        p.locator('.sidebar a[href="#terms"]').wait_for()
        self.stage = "terms"

    def capture(self, name):
        self.stage = name
        drawer = name not in ("todo", "blocked")
        region = self.page.locator(PANEL if drawer else ".review-view")
        expect(region).to_be_visible()
        check(self.page.url == self.url + REVIEW, "unsafe_location")
        self.page.evaluate("()=>document.fonts.ready.then(()=>true)")
        self.snap("s21-" + self.mode + "-" + name)
        shot = self.snaps[-1]
        shot["viewport"] = self.page.viewport_size
        shot["layout"] = region.evaluate(GEOMETRY)
        check(shot["layout"]["inside"] and shot["layout"]["overflow"] == 0, "review_horizontal_overflow")
        check(shot["dialogs"] == int(drawer) and (shot["viewport"]["width"], shot["dark"], shot["reduced"])
              == self.media, "wrong_viewport_or_dialog")
        check(not re.search(r"D\+8|FORCE RLS|terms:read|ad_negative_day|group_key|source_digest",
                            region.inner_text(), re.I), "technical_review_text")

    def queue(self, key, action):
        self.stage = "queue_" + key
        p = self.page
        def target(r):
            u = urlsplit(r.url)
            return u.path == LIST and r.request.method == "GET" and parse_qs(u.query).get("queue") == [key]
        with p.expect_response(target) as fetch:
            action()
        check(fetch.value.status == 200, "list_status")
        data = fetch.value.json()
        check(data["queue"] == key and data["total"] and data["items"]
              and not any("days" in g or "terms" in g for g in data["items"]), "wrong_queue_or_eager_details")
        expect(p.locator("[data-review-queue]")).to_have_count(2)
        expect(p.locator("[data-review-queue=" + key + "]")).to_have_attribute("aria-pressed","true")
        expect(p.locator(".review-list thead th")).to_have_count(4)
        expect(p.locator(OPEN)).to_have_count(len(data["items"]))
        expect(p.locator(OPEN).first).to_be_enabled()
        return data

    def open_group(self, doc):
        self.stage = "open"
        p = self.page
        idx = next((i for i,g in enumerate(doc["items"]) if g["term_count"] >= 2), None)
        check(idx is not None, "multiword_group_required")
        group = doc["items"][idx]
        key = group["group_key"]
        check(re.fullmatch("[0-9a-f]{64}", key), "group_key")
        with p.expect_response(lambda r: urlsplit(r.url).path == LIST + "/" + key
                               and r.request.method == "GET") as fetch:
            p.locator(OPEN).nth(idx).press("Enter")
        check(fetch.value.status == 200, "detail_status")
        data = fetch.value.json()
        check(all(data[k] == doc[k] for k in ("release_id","start_date","end_date"))
              and data["group_key"] == key and len(data["terms"]) == group["term_count"], "wrong_detail")
        panel = p.locator(PANEL)
        expect(panel.locator(".term-card")).to_have_count(len(data["terms"]))
        expect(panel.locator("[data-daily-chart]")).to_be_visible()
        expect(panel.locator("[data-copy-term]")).to_have_count(len(data["terms"]))
        return data

    def check_trend(self, detail, item, *, photograph):
        self.stage = "trend"
        panel = self.page.locator(PANEL)
        expect(panel.locator(".term-card.active .term-text")).to_have_text(item["term"])
        area = panel.locator("[data-daily-trend]")
        svg = area.locator("svg[data-daily-chart]")
        rows = area.locator(ROWS)
        toggle = area.locator("[data-daily-toggle]")
        tip = area.locator("[data-day-tip]")
        items = item["days"]
        dates = [r["day"] for r in items]
        start = date.fromisoformat(detail["start_date"])
        check(dates == [str(start + timedelta(days=i)) for i in range(30)]
              and dates[-1] == detail["end_date"], "daily_calendar")
        check([bool(r["in_attribution_window"]) for r in items] == [False]*23+[True]*7, "recent_window")
        paid, cpc, runs = chart_expected(items)
        check(1 < len(paid) < 30 and cpc, "daily_fixture_requires_paid_and_empty")
        expect(rows).to_have_count(len(paid))
        expect(toggle).to_have_attribute("aria-expanded", "false")
        actual = rows.evaluate_all("rows=>rows.map(r=>r.dataset.trendDay)")
        check(actual == paid[::-1], "paid_filter")
        area.evaluate("node=>node.scrollIntoView({block:'center',behavior:'instant'})")
        geometry = svg.evaluate(CHART)
        check(geometry["aspect"] and geometry["valid"] and geometry["grid"] == 3
              and geometry["average"] == int(item["avg_cpc"] is not None), "chart_geometry")
        check(geometry["bars"] == paid and geometry["cpc"] == cpc and geometry["segments"] == runs,
              "cpc_or_breaks")
        if self.media[-1]:
            check(not geometry["animated"], "motion_not_reduced")
        hits = svg.locator("rect[data-trend-hit]")
        expect(hits).to_have_count(30)
        hits.nth(dates.index(paid[0])).hover()
        expect(tip).to_have_attribute("data-day", paid[0])
        self.page.mouse.move(1,1)
        for key, idx in (("Home",0), ("ArrowRight",1), ("End",29), ("ArrowLeft",28)):
            svg.press(key)
            expect(tip).to_have_attribute("data-day", dates[idx])
            expect(svg).to_have_attribute("aria-valuenow", str(idx+1))
        hits.nth(dates.index(paid[-1])).click()
        expect(tip).to_have_attribute("data-day", paid[-1])
        self.page.mouse.move(1,1)
        if photograph:
            self.capture("daily")
        self.stage = "expand"
        toggle.click()
        expect(rows).to_have_count(30)
        check(rows.evaluate_all("rows=>rows.map(r=>r.dataset.trendDay)") == dates[::-1], "expanded_calendar")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        text = rows.evaluate_all("rows=>rows.map(r=>r.cells[3].textContent.trim())")
        check(all((v == '—') == (r["cpc"] is None) for v,r in zip(text, reversed(items), strict=True)),
              "missing_cpc_shown_as_price")
        if photograph:
            area.evaluate("node=>node.scrollIntoView({block:'center',behavior:'instant'})")
            self.capture("all")
        toggle.click()
        expect(rows).to_have_count(len(paid))
        return dict(paid=len(paid), points=len(cpc), segments=runs, days=30, keyboard=True,
                    hover=True, equal_scale=geometry["aspect"], reduced=self.media[-1])

    def browse(self, detail, term):
        self.stage = "browse"
        p = self.page
        path = "/api/v2/ads/groups/" + str(detail["group_id"]) + "/terms"
        def selected(r):
            u = urlsplit(r.url)
            return u.path == path and r.request.method == "GET" and parse_qs(u.query).get("mode") == ["group"]
        with p.expect_response(selected) as group:
            p.locator(PANEL + " [data-review-browse]").click()
        response = group.value
        check(response.status == 200, "group_read_failed")
        q = parse_qs(urlsplit(response.url).query)
        check(all(q.get(k) == [str(detail[k])] for k in ("release_id","campaign_id","start_date","end_date"))
              and q.get("window") == ["7"] and q.get("term") == [term], "wrong_group_or_term")
        expect(p.locator("#mode-browse")).to_have_attribute("aria-pressed", "true")
        expect(p.locator(".auto[role=status]")).to_contain_text(term)
        expect(p.locator(".term-list tbody tr.chosen button.expand")).to_have_attribute("aria-expanded", "true")
        check(p.url == self.url + "/workbench-next#terms", "raw_term_in_bookmark")
        again = self.queue("todo", lambda: p.locator("#mode-review").click())
        check(p.url == self.url + REVIEW and any(g["group_key"] == detail["group_key"] for g in again["items"]),
              "lost_review_context")

    def verify(self, width, height, theme):
        p = self.page
        self.mode = f"{width}-{theme}"
        self.media = width, theme == "dark", width == 820
        p.set_viewport_size(dict(width=width, height=height))
        p.emulate_media(color_scheme=theme, reduced_motion="reduce" if self.media[-1] else "no-preference")
        p.goto("about:blank")
        start = self.attempts["detail"]
        doc = self.queue("todo", lambda: p.goto(self.url + REVIEW))
        check(self.attempts["detail"] == start, "preloaded_detail")
        self.capture("todo")
        data = self.open_group(doc)
        self.capture("drawer")
        first, second = data["terms"][:2]
        check(first["term"] != second["term"], "duplicate_word")
        one = self.check_trend(data, first, photograph=True)
        self.stage = "switch"
        p.locator(PANEL + " .term-card .choose").nth(1).click()
        two = self.check_trend(data, second, photograph=False)
        check(self.attempts["detail"] == start + 1, "refetched_on_word_change")
        self.browse(data, second["term"])
        blocked = self.queue("blocked", lambda: p.locator("[data-review-queue=blocked]").click())
        check(blocked["counts"] == doc["counts"], "queue_count_drift")
        self.capture("blocked")
        self.stage = "escape"
        with p.expect_response(lambda r: GROUP.fullmatch(urlsplit(r.url).path) is not None) as detail:
            p.locator(OPEN).first.click()
        check(detail.value.status == 200 and detail.value.json()["group_key"] == blocked["items"][0]["group_key"],
              "blocked_detail")
        expect(p.locator(PANEL + " .term-card").first).to_be_visible()
        p.keyboard.press("Escape")
        expect(p.locator(PANEL)).to_have_count(0)
        expect(p.locator("[data-review-queue=blocked]")).to_have_attribute("aria-pressed","true")
        check(self.attempts["detail"] == start + 2, "extra_group_reads")
        return dict(todo=doc["total"], blocked=blocked["total"], terms=[one, two], switched=True,
                    group_link=True, back=True, escape=True, detail_reads=2)

    def tour(self, browser):
        ctx = browser.new_context(viewport={"width":1280,"height":1040}, locale="zh-CN",
                                  timezone_id="America/Los_Angeles", service_workers="block",
                                  device_scale_factor=1, accept_downloads=False)
        def no_socket(ws):
            self.blocked["socket"] += 1
            ws.close()
        ctx.route("**/*", self.allow)
        ctx.route_web_socket("**/*", no_socket)
        self.page = ctx.new_page()
        self.page.set_default_timeout(12000)
        self.page.on("response", self.response)
        self.page.on("pageerror", lambda _: self.issues.update(["script_error"]))
        try:
            self.login_admin()
            for w,h,theme in VIEWS:
                try:
                    self.checks[f"{w}-{theme}"] = dict(passed=True, **self.verify(w,h,theme))
                except Exception as exc:
                    frames = traceback.extract_tb(exc.__traceback__)
                    reason = str(exc) if isinstance(exc, AssertionError) else ""
                    self.checks[f"{w}-{theme}"] = dict(
                        passed=False, stage=self.stage, error=type(exc).__name__,
                        source_lines=[f.lineno for f in frames if Path(f.filename).name == "s21_screens.py"],
                        reason=reason if re.fullmatch("[a-z_0-9]{1,75}", reason) else "")
        finally:
            ctx.close()


def run(env, url):
    review = Tour(env, url)
    with sync_playwright() as pw:
        binary = Path(pw.chromium.executable_path)
        if not binary.is_file():
            binary = Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
        browser = pw.chromium.launch(executable_path=str(binary), headless=True,
                                     args=["--no-proxy-server", "--disable-background-networking"])
        try:
            review.tour(browser)
        finally:
            browser.close()
    expected = {f"s21-{w}-{theme}-{name}.png" for w,_,theme in VIEWS for name in VIEWS_PER_MODE}
    passed = (len(review.checks) == len(VIEWS) and all(r["passed"] for r in review.checks.values())
              and not review.blocked and not review.issues and review.attempts["login"] == 1
              and {s["file"] for s in review.snaps} == expected and len(review.snaps) == len(expected))
    return dict(passed=passed, checks=review.checks, screenshots=review.snaps,
                network=dict(review.attempts), issues=dict(review.issues), blocked=dict(review.blocked))
