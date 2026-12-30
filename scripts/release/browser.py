"""One visible-flow login, PC layout capture and date-contract check. No refresh or data writes."""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
import os
from pathlib import Path
import re
import traceback
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from m1_version import is_m1, is_m2

PUBLIC = "https://ruiyi.shcai.top"
HOME = "/workbench-next"
AUTH = "/api/v2/auth/"
CONTEXT = "/api/v2/operations/context"
TREND = "/api/v2/overview/trend"
CLEAN = ".ops-report:not(.is-refreshing)"
MASK = ".account-button,.username,.avatar,#account-menu,.login-card,input[type=password],.bottom"
PORTFOLIO = "aside[data-portfolio-summary]"
CHROME = "chromium_headless_shell-1223/chrome-headless-shell-win64/chrome-headless-shell.exe"
READ = re.compile(
    r"/(?:login|admin/audit|workbench-next|favicon\.ico|w3-assets/assets/[\w.-]+-[a-f0-9]{16}\.(?:css|js)"
    r"|api/v2/(?:auth/me|operations/context|admin/audit/receipts|overview/trend|assets/asin-thumb/[A-Z0-9]{10}"
    r"|entities|ads/entities|ads/top-group|ads/campaigns|ads/groups/[1-9][0-9]{0,30}/terms))")


def need(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def layout(page):
    return page.evaluate("""() => {
      const header = document.querySelector('.app-header')
      const cards = document.querySelector('.cards')
      const target = document.querySelector('aside[data-portfolio-summary]')
      const boxes = [header,cards,target,...cards.querySelectorAll('.tile')]
      const extra = boxes.filter(Boolean).map(el=>Math.max(el.scrollWidth-el.clientWidth,
          el.getBoundingClientRect().right-innerWidth,-el.getBoundingClientRect().left))
      return {width:innerWidth, dark:matchMedia('(prefers-color-scheme:dark)').matches,
              overflow:Math.max(document.documentElement.scrollWidth-innerWidth,...extra)}
    }""")


class Walk:
    def __init__(self, base, out, version):
        self.base, self.out, self.version = base, out, version
        self.name = "public" if version else "isolated"
        self.step = "browser"
        self.permit = None
        self.logged_in = False
        self.report = dict(passed=False, screens=[], layouts={}, dates={}, http={}, blocked=0,
                           errors=[], page_errors=0, version=version, refresh_posts=0)

    def path(self, url):
        parsed = urlsplit(url)
        if parsed.scheme + "://" + parsed.netloc == self.base:
            return parsed.path
        return None

    def guard(self, route):
        req = route.request
        path = self.path(req.url)
        # M1 adds a same-origin summary and read-only POST lookup to the existing reports.
        # Allow no other alert endpoints, no mutation and no query substitution.
        if (is_m1(self.version) or is_m2(self.version)) and path and not urlsplit(req.url).query:
            if req.method=="GET" and path=="/api/v2/alerts/summary":
                return route.continue_()
            if req.method=="POST" and path=="/api/v2/alerts/markers":
                doc=req.post_data_json
                if (isinstance(doc,dict) and doc.keys()<={"view","keys","start_date","end_date","release_id","category"}
                        and doc.get("view") in ("overview","matrix","ads","terms")
                        and isinstance(doc.get("keys"),list) and len(doc["keys"])<=50
                        and req.headers.get("origin")==self.base):
                    return route.continue_()
        if path and req.method == "GET" and READ.fullmatch(path):
            return route.continue_()
        if path and req.method == "POST" and self.permit == path and not urlsplit(req.url).query:
            self.permit = None
            return route.continue_()
        self.report["blocked"] += 1
        route.abort()

    def inspect(self, response, label, expected=200):
        need(response and self.path(response.url), "unexpected origin")
        tagged = not self.version or response.headers.get("x-ruiyi-release") == self.version
        self.report["http"][label] = {"status": response.status, "tag_ok": tagged}
        need(tagged and response.status == expected, "response contract")

    def post(self, path, button):
        self.step = path
        try:
            self.permit = AUTH + path
            with self.page.expect_response(lambda r: self.path(r.url) == AUTH + path and
                                            r.request.method == "POST") as reply:
                button.click()
        finally:
            self.permit = None
        self.inspect(reply.value, path)

    def login(self, username, password):
        page = self.page
        self.step = "entry"
        self.inspect(page.goto(self.base + "/login"), "entry")
        page.locator("#login-user").fill(username)
        page.locator("#login-password").fill(password)
        with page.expect_response(lambda r: self.path(r.url) == TREND) as trend:
            with page.expect_response(lambda r: self.path(r.url) == CONTEXT) as ctx:
                with page.expect_response(lambda r: self.path(r.url) == HOME) as home:
                    with page.expect_response(lambda r: self.path(r.url) == AUTH + "me") as who:
                        self.post("login", page.locator(".login-card button[type=submit]"))
                        self.logged_in = True
        self.step = "identity"
        self.inspect(home.value, "home")
        self.inspect(who.value, "identity")
        user = who.value.json()["user"]
        self.report["identity_ok"] = user.get("username") == username and user.get("role") == "admin"
        need(self.report["identity_ok"], "identity")
        self.inspect(ctx.value, "context")
        context = ctx.value.json()
        self.report["release_id"] = context["release_id"]
        self.today = date.fromisoformat(context["today"])
        need(context["last_day"] == context["today"], "rollover pending")
        return trend.value

    def logout(self):
        self.page.locator(".account-button").click()
        with self.page.expect_response(lambda r: self.path(r.url) == AUTH + "me") as me:
            self.post("logout", self.page.get_by_role("button", name="退出登录", exact=True))
        self.inspect(me.value, "signed_out", 401)
        self.page.locator("#login-user").wait_for()
        self.logged_in = False

    def capture(self, label):
        path = self.out / f"{self.name}-{label}.png"
        need(self.path(self.page.url) == HOME and not path.exists() and not path.is_symlink(), "screen location")
        self.page.screenshot(path=str(path), caret="hide", mask=[self.page.locator(MASK)], mask_color="#94a3b8")
        self.report["screens"].append(path.name)

    def check_range(self, key, name, start, end, first=None):
        page = self.page
        self.step = key
        active = page.locator(".app-header .presets").get_by_role("button", name=name, exact=True)
        if first is None:
            with page.expect_response(lambda r: self.path(r.url) == TREND) as data:
                active.click()
            first = data.value
        self.inspect(first, key)
        row = first.json()
        count = (end - start).days + 1
        dates = [str(start + timedelta(days=i)) for i in range(count)]
        self.report["dates"][key] = [row["start_date"], row["end_date"], len(row["items"])]
        need(row["release_id"] == self.report["release_id"] and
             self.report["dates"][key] == [str(start), str(end), count] and
             sorted(x["day"] for x in row["items"]) == dates, "date range")
        page.locator(CLEAN + " .chart-area canvas").first.wait_for()
        page.wait_for_timeout(340)
        need(active.get_attribute("aria-pressed") == "true", "preset")
        range_text = page.locator(".app-header .range").inner_text()
        need(str(start) in range_text and str(end) in range_text, "visible dates")
        comparisons = page.locator(CLEAN + " .cards .tile .compare").all_inner_texts()
        need(len(comparisons) == 8 and all(t.count("环比") == 1 for t in comparisons), "KPI")
        text = page.locator(".app-header").inner_text() + page.locator(CLEAN).inner_text()
        need(not any(label in text for label in ("同比", "含今日盘中", "仅看已结束日")) and
             not page.locator('[aria-label="日期口径"]').count(), "removed controls")
        if key == "7d":
            current, previous = row["summary"]["tacos"], row["previous"]["tacos"]
            if current is not None and previous is not None:
                shown = page.locator(CLEAN + " .cards .tile[data-field=tacos] .compare em").inner_text()
                difference = Decimal(str(current)) - Decimal(str(previous))
                need(shown.endswith("%") and Decimal(shown[:-1].replace(",",""))==difference,
                     "TACOS change must be a percentage point difference")
                self.report["tacos"] = dict(current=current, previous=previous, change=shown)
            self.portfolio(row["brand_reference"])
        else:
            reference=row.get("brand_reference")
            if reference:
                self.report.setdefault("reference",{})[key]=reference
            if self.version and key=="last-month":
                need(reference and reference["coverage"]["sp"]>=3 and reference["coverage_days"]>=3,
                     "historical day lost")
            self.layouts(key,False)

    def portfolio(self, ref):
        self.step = "channels"
        card = self.page.locator(PORTFOLIO)
        card.wait_for()
        text = card.inner_text()
        need(ref and "全渠道广告组合参考" in text and card.locator("button[data-portfolio-jump]").is_enabled(),
             "channel scope")
        values = {}
        for key, title in (("sp","SP 花费"), ("brand","SB/SBV 花费"), ("sd","SD 花费"), ("portfolio","试点组合总花费")):
            value = card.locator(f"[data-{key}-spend]").inner_text().strip()
            need(title in text and value, "channel label")
            if ref[key + "_spend"] is not None:
                amount = Decimal(str(ref[key + "_spend"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                need(value == "$"+format(amount,",.2f"), "channel spend")
            else:
                need("$" not in value, "missing evidence")
            values[key] = value
        self.report["channels"] = values
        self.layouts("7d",True)

    def layouts(self,key,channel):
        card=self.page.locator(PORTFOLIO)
        for width, height in ((1540, 980), (1280, 900)):
            for theme in ("light","dark"):
                label = f"{key}-{width}-{theme}"
                self.page.set_viewport_size(dict(width=width, height=height))
                self.page.emulate_media(color_scheme=theme)
                self.page.evaluate("window.scrollTo(0,0)")
                self.page.wait_for_timeout(340)
                result = self.report["layouts"][label] = layout(self.page)
                self.capture(label)
                need(result["width"]==width and result["dark"]==(theme=="dark") and
                     result["overflow"]==0,"overflow")
                if not channel:
                    continue
                card.scroll_into_view_if_needed()
                path = self.out / f"{self.name}-{label}-channels.png"
                need(not path.exists() and not path.is_symlink(), "duplicate channel screenshot")
                card.screenshot(path=str(path))
                self.report["screens"].append(path.name)

        self.page.set_viewport_size(dict(width=1540, height=980))
        self.page.emulate_media(color_scheme="light")
        self.page.evaluate("window.scrollTo(0,0)")

    def audit_receipts(self,cutoff):
        self.step="advertising_receipts"
        path="/api/v2/admin/audit/receipts"
        with self.page.expect_response(lambda r:self.path(r.url)==path) as receipt:
            self.inspect(self.page.goto(self.base+"/admin/audit"),"audit")
        self.inspect(receipt.value,"receipts")
        data=receipt.value.json()
        log=data["operations"]
        need(log and data["coverage"] and log["as_of"]==data["coverage"]["as_of"]==cutoff and
             len(log["items"])==7 and data["log_day"]==str(self.today),"ad clock mismatch")
        stamp=cutoff[:19].replace("T"," ")
        self.page.locator('table[aria-label="七类操作日志"]').wait_for()
        self.page.get_by_text("广告数据截至 "+stamp,exact=False).first.scroll_into_view_if_needed()
        self.page.wait_for_timeout(300)
        self.report["receipts"]=dict(cutoff=cutoff,product=data["published"],logs=len(log["items"]),
                                     diagnostics=log.get("diagnostics"),contracts=len(data["coverage"]["items"]))
        # The date controls and other admin panels are outside the approved D2 check.
        name="public-ad-cutoff.png"
        self.page.screenshot(path=str(self.out/name),mask=[self.page.locator(MASK)],mask_color="#94a3b8")
        self.report["screens"].append(name)
        table=self.page.locator('table[aria-label="数据接口接入情况"]')
        table.locator("thead").scroll_into_view_if_needed()
        labels=["已取得数据的日期范围","收到数据的批次","已拉取 · 无数据","从已有数据提取"]
        need(all(x in table.locator("thead").inner_text() for x in labels),"audit labels")
        self.report["receipts"]["labels"]=labels
        name="public-receipt-labels.png"
        self.page.screenshot(path=str(self.out/name),mask=[self.page.locator(MASK)],mask_color="#94a3b8")
        self.report["screens"].append(name)

    def error(self, exc):
        self.report["errors"].append(dict(step=self.step, kind=type(exc).__name__,
            frames=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)[-6:]]))

    def walk(self, browser, username, password, audit):
        context = browser.new_context(viewport=dict(width=1540,height=980), locale="zh-CN",
            timezone_id="Asia/Shanghai", color_scheme="light", service_workers="block", accept_downloads=True)
        context.route("**/*", self.guard)
        if hasattr(context,"route_web_socket"):
            context.route_web_socket("**/*", lambda socket: socket.close())
        self.page = context.new_page()
        self.page.set_default_timeout(90_000)
        errors = self.report["errors"]
        self.page.on("pageerror", lambda _: errors.append({"step":self.step, "kind":"pageerror"}))
        try:
            first = self.login(username,password)
            today = self.today
            month_end = today.replace(day=1) - timedelta(days=1)
            if audit:
                self.step = "audit"
                cutoff=audit(context, self.report["release_id"])
            for args in (("7d","近7天",today-timedelta(days=6),today,first),
                         ("30d","近30天",today-timedelta(days=29),today),
                         ("last-month","上月",month_end.replace(day=1),month_end),
                         ("month","本月",today.replace(day=1),today)):
                try:
                    self.check_range(*args)
                except Exception as exc:
                    self.error(exc)
            import ad_browser
            for step in (lambda:ad_browser.yesterday(self,TREND),lambda:ad_browser.campaigns(self)):
                try:
                    step()
                except Exception as exc:
                    self.error(exc)
            try:
                import term_browser
                term_browser.check(self)
            except Exception as exc:
                self.error(exc)
            finally:
                self.page.set_default_timeout(90_000)
            if audit:
                self.audit_receipts(cutoff)
        finally:
            try:
                if self.logged_in:
                    self.logout()
            finally:
                context.close()


def run(base, out, username, password, version=None, audit=None):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    walk = Walk(base.rstrip("/"), out, version)
    report = walk.report
    dest = out / (walk.name + "-ui.json")
    need(not dest.exists() and not dest.is_symlink(), "UI receipt already exists")
    with dest.open("x",encoding="utf-8") as receipt:
        try:
            need(username in ("shc","admin") and password, "account unavailable")
            if version:
                need(base == PUBLIC and callable(audit), "public origin")
            else:
                need(re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", base) and
                     urlsplit(base).port and audit is None, "isolation origin")
            shell = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright" / CHROME
            with sync_playwright() as engine:
                browser = engine.chromium.launch(executable_path=str(shell) if shell.exists() else None,
                    headless=True, args=["--no-proxy-server","--disable-background-networking"])
                try:
                    walk.walk(browser, username, password, audit)
                finally:
                    browser.close()
            report["passed"] = not (report["errors"] or report["blocked"] or walk.logged_in)
        except Exception as exc:
            walk.error(exc)
        json.dump(report,receipt,ensure_ascii=False,indent=2)
    return report
