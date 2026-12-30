"""Read-only M1 UI acceptance. Only the synthetic loopback deployment may be used."""
from collections import Counter
from math import ceil
from pathlib import Path
import re
from statistics import median
from urllib.parse import urlsplit,parse_qs

from playwright.sync_api import sync_playwright


BLOCKED_WORDS = re.compile(r"快照|source_digest|W9 #3|W5|叶子案件|待办子集|独立防误报|独立池|PAUSED|IANA|认领|未分配|本人在办")
FRAMES = """n=>new Promise(resolve=>{
  const frames=[]
  const tick=at=>{frames.push(at); if(frames.length>n)resolve(frames);else requestAnimationFrame(tick)}
  requestAnimationFrame(tick)
})"""


def check(ok,reason):
    if not ok:
        raise AssertionError(reason)


def frame_stats(values):
    deltas=[b-a for a,b in zip(values,values[1:]) if b>a]
    check(len(deltas)>=10,"insufficient_frame_samples")
    return dict(samples=len(deltas),median_ms=round(median(deltas),2),
                p95_ms=round(sorted(deltas)[ceil(.95*len(deltas))-1],2),
                max_ms=round(max(deltas),2),over_33ms=sum(d>33.5 for d in deltas),
                over_50ms=sum(d>50 for d in deltas))


class Review:
    def __init__(self,env,url):
        target=urlsplit(url)
        check(target.scheme=="http" and target.hostname in {"127.0.0.1","localhost","::1"}
              and target.port and target.port>=1024 and target.path in ("","/")
              and not (target.query or target.fragment or target.username or target.password),"loopback_required")
        self.url=url.rstrip("/")
        self.env=env
        self.out=Path(env.out)
        self.snaps=[]
        self.checks={}
        self.blocked=Counter()
        self.attempts=Counter()
        self.issues=Counter()
        self.page=None
        self.center=self.url+"/workbench-next#alerts"
        check(re.fullmatch("[0-9a-f]{32}",env.budget_id),"invalid_synthetic_id")
        self.link=self.center+"/"+env.budget_id

    def allow(self,route):
        request=route.request
        url=urlsplit(request.url)
        allowed_read={"/api/v2/auth/login","/api/v2/alerts/markers"}
        if url.scheme+"://"+url.netloc!=self.url:
            self.blocked["other_origin"]+=1
        elif request.method=="POST" and url.path in allowed_read:
            self.attempts["login" if url.path.endswith("/login") else "markers"]+=1
            return route.continue_()
        elif request.method in ("GET","HEAD"):
            if url.path.startswith("/api/v2/assets/asin-thumb/"):
                self.attempts["thumbnails"]+=1
            if url.path=="/api/v2/alerts/summary":
                self.attempts["summary"]+=1
            return route.continue_()
        else:
            self.blocked["unexpected_method"]+=1
        return route.abort()

    def response(self,response):
        path=urlsplit(response.url).path
        if response.status<400 or (response.status==401 and path=="/api/v2/auth/me"):
            return
        if path.startswith("/api/v2/assets/asin-thumb/"):
            self.attempts["thumbnail_http_"+str(response.status)]+=1
        elif path.startswith("/api/") or path.startswith("/w3-assets/"):
            # Never retain URL queries, cookies, request/response bodies or user input.
            self.issues["http_"+str(response.status)+"_"+path.split("/")[1]]+=1

    def step(self,name,callback):
        try:
            value=callback() or {}
            self.checks[name]=dict(passed=True,**value)
        except Exception as exc:
            msg=str(exc) if isinstance(exc,AssertionError) else ""
            safe=msg if re.fullmatch("[a-z_0-9]{1,75}",msg) else type(exc).__name__
            self.checks[name]=dict(passed=False,reason=safe)
            # No screenshots of the login page, failed form submissions or prompt dialogs.

    def snap(self,name):
        p=self.page
        check(urlsplit(p.url).path in ("/workbench-next","/admin/audit","/admin/rbac"),"wrong_page")
        check(p.locator('input[type=password]:visible').count()==0,"password_control_present")
        p.evaluate(FRAMES,17)
        dimensions=p.evaluate("""()=>({
            width:document.documentElement.clientWidth,
            overflow:Math.max(0,document.documentElement.scrollWidth-document.documentElement.clientWidth),
            dialogs:document.querySelectorAll('dialog[open]').length,
            dark:matchMedia('(prefers-color-scheme: dark)').matches,
            reduced:matchMedia('(prefers-reduced-motion: reduce)').matches
        })""")
        path=self.out/(name+".png")
        check(not path.exists(),"evidence_would_be_overwritten")
        p.screenshot(path=str(path),full_page=False,timeout=8000)
        self.snaps.append(dict(file=path.name,**dimensions))
        check(dimensions["overflow"]==0,"page_horizontal_overflow")
        check(dimensions["dialogs"]<=1,"overlapping_dialogs")
        check(not BLOCKED_WORDS.search(p.locator("body").inner_text()),"technical_text_on_screen")

    def login(self):
        p=self.page
        p.goto(self.link)
        p.locator("#login-user").wait_for()
        before=urlsplit(p.url)
        p.locator("#login-user").fill("admin")
        p.locator("#login-password").fill(self.env.accounts["admin"])
        p.locator("form button[type=submit]").click()
        p.wait_for_url(re.compile(r"/workbench-next(?:#.*)?$"))
        check(parse_qs(before.query).get("next")==["/workbench-next"]
              and before.fragment=="alerts/"+self.env.budget_id,"lost_login_destination")
        p.locator(".alert-detail .bars button").first.wait_for()
        check(p.url==self.link,"lost_incident_after_login")
        return {"restored":True}

    def list_page(self,width=1540,theme="light",reduced=False):
        p=self.page
        p.set_viewport_size({"width":width,"height":960})
        p.emulate_media(color_scheme=theme,reduced_motion="reduce" if reduced else "no-preference")
        p.goto(self.center)
        p.locator(".alert-detail").wait_for(state="detached")
        p.locator(".center table tbody .event").first.wait_for()
        p.locator(".center .cards button").first.wait_for()
        check(p.locator(".center .cards button").count()==4,"card_count")
        check(p.locator(".center table thead th").count()==5,"column_count")
        check(p.locator(".center .slide-track button").count()==4,"queue_count")

    def layout(self,width,theme,reduced=False):
        p=self.page
        self.list_page(width,theme,reduced)
        self.snap(f"center-{width}-{theme}")
        data=self.snaps[-1]
        check(data["dark"]==(theme=="dark") and data["reduced"]==reduced,"media_mode_mismatch")
        check(data["width"]<=width,"viewport_mismatch")
        return {"client_width":data["width"],"overflow":data["overflow"]}

    def sync(self):
        p=self.page
        self.list_page()
        toggle=p.locator(".center .cards .sync")
        panel=p.locator("#alert-sync-details")
        check(toggle.get_attribute("aria-expanded")=="false" and not panel.count(),"sync_not_collapsed")
        before=p.locator(".bell .dot").all_text_contents()
        pending=p.locator(".cards .pending strong").inner_text()
        check(pending.replace(",","")==str(before[0]) if before and before[0]!="99+" else bool(before),"badge_mismatch")
        p.evaluate("""()=>{window.__m1frames=[];const tick=t=>{
          if(!window.__m1frames)return
          window.__m1frames.push(t)
          if(window.__m1frames.length<120)requestAnimationFrame(tick)
        };requestAnimationFrame(tick)}""")
        toggle.click()
        panel.wait_for()
        p.evaluate(FRAMES,17)
        check(toggle.get_attribute("aria-expanded")=="true","sync_failed_to_open")
        check(panel.locator("article").count()>0,"missing_sync_explanation")
        count=panel.locator("article").count()
        self.snap("sync-open")
        toggle.click()
        panel.wait_for(state="detached")
        p.evaluate(FRAMES,12)
        times=p.evaluate("()=>{const result=window.__m1frames;delete window.__m1frames;return result}")
        check(toggle.get_attribute("aria-expanded")=="false","sync_failed_to_close")
        check(before==p.locator(".bell .dot").all_text_contents() and
              pending==p.locator(".cards .pending strong").inner_text(),"sync_changed_alert_counts")
        return {"entries":count,"pending":pending,"frames":frame_stats(times)}

    def detail(self):
        p=self.page
        p.goto(self.link)
        bars=p.locator(".alert-detail .bars button")
        bars.first.wait_for()
        check(bars.count()==30,"trend_not_30_days")
        p.evaluate(FRAMES,17)
        dates=[]
        for i,method in [(0,"hover"),(14,"click"),(29,"hover")]:
            target=bars.nth(i)
            getattr(target,method)()
            day=target.get_attribute("aria-label").split()[0]
            check(p.locator(".trend .explain b").inner_text()==day,"trend_detail_date_mismatch")
            dates.append(day)
        check(len(set(dates))==3,"trend_no_interaction")
        quick=p.locator(".shortcuts button")
        quick.first.click()
        check(p.locator(".trend .explain b").inner_text().endswith(quick.first.inner_text().strip()),"shortcut_failed")
        log=p.locator(".alert-detail details")
        log.locator("summary").click()
        check(log.get_attribute("open") is not None,"log_not_open")
        p.mouse.move(8,8)
        self.snap("budget-detail")
        return {"bars":30,"selected_days":dates,"shortcuts":quick.count()}

    def scene(self):
        p=self.page
        p.goto(self.link)
        p.locator(".alert-detail .visit").click()
        p.wait_for_url(self.url+"/workbench-next#ads")
        row=p.locator('tr[data-campaign-id="710000001"]')
        row.wait_for()
        check(p.locator(".alert-detail").count()==0,"incident_overlay_leaked")
        selection=p.locator('select[aria-label="选择要查看的广告组"]')
        if selection.count():
            ids=selection.locator('option:not([value=""])').evaluate_all("rows=>rows.map(o=>o.value)")
            check("720000001" in ids,"missing_expected_ad_group")
            selection.select_option("720000001")
            p.get_by_role("button",name="查看广告组 ›",exact=True).click()
        p.locator("#drawer-title").wait_for()
        p.get_by_role("heading",name="广告活动与组操作时间轴").wait_for()
        check(p.locator("dialog[open] [role=alert]").count()==0,"timeline_failed")
        self.snap("budget-scene")
        p.keyboard.press("Escape")
        p.locator("#drawer-title").wait_for(state="detached")
        p.locator(".return button").first.click()
        p.wait_for_url(self.link)
        p.locator(".alert-detail .bars").wait_for()
        return {"campaign_located":True,"returned":True}

    def grouped(self):
        p=self.page
        self.list_page()
        grouping=p.locator(".center table .group").filter(has_text="6 个活动").first
        grouping.locator("button").click()
        p.locator(".center table tr.member").first.wait_for()
        check(p.locator(".center table tr.member").count()==5,"group_preview_count")
        parent=grouping.locator("xpath=ancestor::tr")
        check(parent.locator("input").count()==0,"selectable_aggregate")
        check_all=p.locator(".center table thead input")
        check_all.check()
        p.locator(".batch").wait_for()
        check(p.locator(".batch button").count()==3,"unexpected_batch_action")
        self.snap("group-preview")
        p.locator(".batch button").last.click()
        parent.get_by_role("button",name="查看全部 ›").click()
        members=p.locator(".alert-detail .member")
        members.first.wait_for()
        check(members.count()==6,"incomplete_group")
        self.snap("group-members")
        return {"preview":5,"members":6}

    def rules(self):
        p=self.page
        p.goto(self.url+"/admin/audit#alert-rules")
        p.locator("#alert-rules article").first.wait_for()
        self.snap("admin-rules")
        check(p.locator("#alert-rules article").count()>=6,"incomplete_rule_forms")

    def matrix(self):
        p=self.page
        p.goto(self.url+"/admin/audit#alert-rules")
        p.get_by_role("button",name="分时策略区间登记").click()
        p.locator('[data-plan="morning"]').click()
        grid=p.locator("[data-time-cell]")
        grid.first.wait_for()
        check(grid.count()==168,"schedule_not_7x24")
        self.snap("weekly-schedule")
        return {"cells":168}

    def scope(self):
        p=self.page
        p.goto(self.url+"/admin/rbac#users")
        p.locator('[data-rbac-user="operator"] [data-edit-user]').click()
        mode=p.locator('button[data-mode="CUSTOM_ASIN"]')
        mode.click()
        check(p.locator("button[data-mode]").count()==3,"missing_scope_mode")
        p.locator(".parent-list .product").first.wait_for()
        p.locator(".parent-list").scroll_into_view_if_needed()
        p.evaluate(FRAMES,20)
        self.snap("rbac-products")
        return {"modes":3,"shown":p.locator("[data-parent]").count(),
                "images_loaded":p.locator(".parent-list .thumb img.ready").count(),
                "fallbacks":p.locator(".parent-list .thumb .muted").count()}

    def run(self,browser):
        context=browser.new_context(viewport={"width":1540,"height":960},locale="zh-CN",
            timezone_id="America/Los_Angeles",color_scheme="light",service_workers="block")
        try:
            context.route("**/*",self.allow)
            self.page=context.new_page()
            p=self.page
            p.set_default_timeout(8000)
            p.on("response",self.response)
            p.on("pageerror",lambda _:self.issues.update(["script_error"]))
            self.step("login_restore",self.login)
            for width,theme in [(1280,"light"),(1280,"dark"),(1540,"dark"),(1540,"light"),(820,"light")]:
                self.step(f"center_{width}_{theme}",lambda:self.layout(width,theme,width==820))
            for name in ["sync","detail","scene","grouped","rules","matrix","scope"]:
                self.step(name,getattr(self,name))
        finally:
            context.close()


def run(env,url):
    review=Review(env,url)
    try:
        with sync_playwright() as pw:
            import os
            binary=Path(pw.chromium.executable_path)
            if not binary.is_file():
                binary=Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
            browser=pw.chromium.launch(executable_path=str(binary),headless=True,args=["--disable-background-networking","--no-proxy-server"])
            try:
                review.run(browser)
            finally:
                browser.close()
    except Exception as exc:
        review.checks["browser"]={"passed":False,"reason":type(exc).__name__}
    return dict(passed=bool(review.checks) and all(x["passed"] for x in review.checks.values())
                and not review.blocked and not review.issues,checks=review.checks,
                screenshots=review.snaps,blocked=dict(review.blocked),network=dict(review.attempts),
                issues=dict(review.issues))
