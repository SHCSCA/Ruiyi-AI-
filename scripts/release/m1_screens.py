"""Single read-only M1 browser pass. No writes apart from one authenticated login."""
from collections import Counter
from datetime import datetime, timezone
import os
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


PUBLIC = "https://ruiyi.shcai.top"
TAG = "v2.0.0-m1"
LOGIN = "/api/v2/auth/login"
ME = "/api/v2/auth/me"
THUMBS = "/api/v2/assets/asin-thumb/"
READ = re.compile(
    r"/(?:login|workbench-next|admin/(?:audit|rbac)|favicon\.ico|"
    r"w3-assets/assets/[\w.-]+-[a-f0-9]{16}\.(?:css|js)|"
    r"api/v2/(?:auth/me|operations/context|alerts/(?:summary|incidents|parents)|"
    r"admin/(?:alerts/rules|rbac/(?:users|roles|parents))|assets/asin-thumb/[A-Z0-9]{10}))")
PAGES = {"alerts":"/workbench-next#alerts", "rules":"/admin/audit#alert-rules",
         "scope":"/admin/rbac#users"}
MASK = ".app-header .account,.account-button,#account-menu,.login-card,.audit table tbody td:nth-child(4)"
SCOPE = "dialog[open] #rb-user > fieldset > fieldset"
BLOCKED_TEXT = re.compile(r"快照|source_digest|W9 #3|W5|叶子案件|待办子集|独立防误报|独立池|PAUSED|IANA|认领|未分配|本人在办")


def _path(url):
    target = urlsplit(url)
    return target.path if target.scheme+"://"+target.netloc == PUBLIC else ""


class _Stop(Exception):
    """Only constant diagnostic labels may enter evidence."""


class _Visit:
    def __init__(self,out):
        self.out = out
        self.stage = "entry"
        self.allow_login = False
        self.login_seen = False
        self.page = None
        self.release = None
        self.thumbs = set()
        self.counts = Counter()
        self.result = {"passed":False,"screens":[],"errors":[],"http":self.counts,
                       "started":datetime.now(timezone.utc).isoformat()}

    def error(self,name):
        if not self.result["errors"]:
            self.result["errors"].append({"step":self.stage,"reason":name})

    def require(self,ok,name):
        if not ok:
            self.error(name)
        if self.result["errors"]:
            raise _Stop()

    def route(self,route):
        request = route.request
        path = _path(request.url)
        if not self.result["errors"]:
            if request.method=="GET" and READ.fullmatch(path):
                return route.continue_()
            if self.allow_login and request.method=="POST" and path==LOGIN and not urlsplit(request.url).query:
                self.allow_login = False
                return route.continue_()
            self.error("request_outside_read_scope")
        return route.abort()

    def response(self,response):
        path = _path(response.url)
        is_image = path.startswith(THUMBS)
        status = response.status
        self.counts[("image_" if is_image else "page_or_api_")+str(status)] += 1
        if path==ME and status==401 and not self.login_seen and self.stage=="entry":
            return
        if status!=200:
            self.error(("thumbnail_http_" if is_image else "unexpected_http_")+str(status))
            return
        if path==LOGIN:
            self.login_seen = True
        if is_image:
            if response.headers.get("content-type","").split(";")[0].lower()!="image/jpeg":
                self.error("unexpected_thumbnail_type")
            elif self.stage=="scope":
                self.thumbs.add(path.removeprefix(THUMBS))
        if path in ("/login","/admin/audit","/admin/rbac","/workbench-next") or (
                path.startswith("/api/v2/") and not is_image):
            marker = response.headers.get("x-ruiyi-release")
            if path=="/login":
                self.release=marker
            if marker!=TAG or marker!=self.release:
                self.error("release_changed_or_unconfirmed")

    def capture(self):
        page=self.page
        name=self.stage
        if name not in PAGES or page.url!=PUBLIC+PAGES[name]:
            return
        path=self.out/("m1-public-"+name+".png")
        if path.exists() or path.is_symlink():
            self.error("evidence_already_exists")
            return
        if name=="scope":
            # Only the product fieldset, never the list of people, identity fields or passwords.
            area=page.locator(SCOPE)
            if not area.is_visible() or area.locator('input[type=password],[name=username],[name=display_name]').count():
                return
            image=area.screenshot(caret="hide",timeout=6000)
        else:
            if page.locator("input[type=password]:visible,.login-card:visible,dialog[open]").count():
                return
            if not page.locator(".center" if name=="alerts" else "#alert-rules").is_visible():
                return
            image=page.screenshot(caret="hide",mask=[page.locator(MASK)],mask_color="#94a3b8",timeout=6000)
        with path.open("xb") as stream:
            stream.write(image)
        self.result["screens"].append(path.name)

    def settle(self):
        self.page.evaluate("()=>document.fonts.ready.then(()=>true)")
        self.page.wait_for_timeout(340)
        self.require(self.page.url==PUBLIC+PAGES[self.stage],"unexpected_destination")
        self.require(self.page.evaluate("document.documentElement.scrollWidth<=document.documentElement.clientWidth"),
                     "horizontal_overflow")

    def login(self,accounts):
        p=self.page
        p.goto(PUBLIC+"/login?next=/workbench-next#alerts")
        p.locator("#login-user").wait_for()
        self.require(_path(p.url)=="/login" and self.release and accounts.get("admin"),"login_not_ready")
        p.locator("#login-user").fill("admin")
        p.locator("#login-password").fill(accounts["admin"])
        self.stage="login"
        self.allow_login=True
        try:
            with p.expect_response(lambda r:_path(r.url)==ME and r.status==200) as who:
                with p.expect_response(lambda r:_path(r.url)==LOGIN and r.request.method=="POST") as reply:
                    p.locator(".login-card button[type=submit]").click()
        finally:
            self.allow_login=False
        self.require(reply.value.status==200 and self.login_seen,"login_failed")
        user=who.value.json().get("user") or {}
        self.require(user.get("role")=="admin" and user.get("username")=="admin","unexpected_session")
        p.wait_for_url(PUBLIC+PAGES["alerts"])

    def alerts(self):
        self.stage="alerts"
        p=self.page
        p.locator(".center table tbody tr").first.wait_for()
        active=p.locator('.center .slide-track button[aria-pressed=true]')
        if not active.inner_text().strip().startswith("待处理"):
            p.locator(".center .cards button.pending").click()
            p.locator('.center .report[aria-busy="false"]').wait_for()
        self.settle()
        area=p.locator(".center")
        cards=area.locator(".cards button")
        self.require(cards.count()==4 and area.locator("thead th").count()==5 and
                     area.locator(".slide-track button").count()==4,"alert_layout")
        counts={key:int(area.locator(".cards button."+key+" strong").inner_text().replace(",",""))
                for key in ("pending","urgent","sync","growth")}
        rows=area.locator("tbody .event").count()
        self.result["alerts"]=dict(counts=counts,displayed_rows=rows,
            observation="当前没有待处理异常，未验证真实案件详情。" if not rows else "已见待处理异常，未打开案件。")
        self.require(counts["urgent"]<=counts["pending"] and bool(rows)==bool(counts["pending"])
                     and (rows or area.locator("tbody td.empty").is_visible()),"pending_count_mismatch")
        self.require(not BLOCKED_TEXT.search(area.inner_text()),"technical_text")
        thumbs=area.locator("table tbody .thumb")
        total=thumbs.count()
        for index in range(total):
            thumb=thumbs.nth(index)
            thumb.scroll_into_view_if_needed()
            pic=thumb.locator("img.ready")
            pic.wait_for(timeout=30000)
            self.require(pic.evaluate("""i=>i.complete && i.naturalWidth>0 && i.naturalHeight>0 &&
               i.currentSrc.startsWith(location.origin+'/api/v2/assets/asin-thumb/')"""),"broken_alert_image")
        self.result["alerts"]["verified_images"]=total
        self.require(not area.locator(".thumb > svg[aria-label='暂无商品图片']").count(),"broken_alert_image")
        p.evaluate("""()=>{const el=document.querySelector('.center .table-wrap')
                  if(el)el.scrollTop=0;window.scrollTo(0,0)}""")
        self.settle()
        self.capture()

    def rules(self):
        self.stage="rules"
        p=self.page
        p.goto(PUBLIC+PAGES[self.stage])
        p.locator("#alert-rules article").first.wait_for()
        self.settle()
        count=p.locator("#alert-rules article").count()
        self.result["rules"]=dict(sections=count)
        self.require(count==6 and p.locator("[data-backtest]").is_visible(),"incomplete_rule_forms")
        self.require(not BLOCKED_TEXT.search(p.locator("#alert-rules").inner_text()),"technical_text")
        self.capture()

    def products(self):
        self.stage="scope"
        p=self.page
        p.goto(PUBLIC+PAGES[self.stage])
        # Open a blank editor. Do not edit a real account, preview or submit anything.
        opener=p.locator("[data-add-user]:enabled")
        opener.wait_for()
        self.require(p.url==PUBLIC+PAGES[self.stage],"unexpected_destination")
        with p.expect_response(lambda r:_path(r.url)=="/api/v2/admin/rbac/parents") as response:
            opener.click()
        self.require(response.value.status==200,"parent_list_failed")
        catalog=response.value.json()
        expected={item["parent_asin"]:item["child_count"] for item in catalog["items"]}
        area=p.locator(SCOPE)
        area.locator(".parent-list .product").first.wait_for()
        area.scroll_into_view_if_needed()
        self.settle()
        self.require(area.locator("[data-mode]").count()==3 and
                     area.locator('[data-mode="CUSTOM_ASIN"][aria-pressed=true]').count()==1,"scope_mode")
        rows=area.locator(".parent-list .product")
        ids=rows.locator("[data-parent]").evaluate_all("els=>els.map(x=>x.dataset.parent)")
        self.require(len(ids)==len(set(ids))==catalog["total"]==4 and set(ids)==set(expected)
                     and sum(expected.values())==28,"unexpected_product_scope")
        info=self.result["scope"]=dict(parents=4,children=28,images_loaded=0,fallbacks=0,
                                      verified_images=0,matching_jpegs=0)
        stop=monotonic()+48
        while True:
            observed=rows.evaluate_all("""rows=>rows.map(row=>{
              const image=row.querySelector('.thumb img.ready')
              const asin=row.querySelector('[data-parent]').dataset.parent
              const rect=image?.getBoundingClientRect()
              const matches=!!image && image.currentSrc===location.origin+'/api/v2/assets/asin-thumb/'+asin+'?size=44'
              return {loaded:!!image, fallback:!!row.querySelector('.thumb .muted'),
                verified:matches && image.complete && image.naturalWidth>0 && image.naturalHeight>0 &&
                  rect.width>0 && rect.height>0 && getComputedStyle(image).visibility!=='hidden'}
            })""")
            info.update(images_loaded=sum(x["loaded"] for x in observed),fallbacks=sum(x["fallback"] for x in observed),
                        verified_images=sum(bool(x["verified"]) for x in observed),
                        matching_jpegs=len(set(ids)&self.thumbs))
            self.require(not info["fallbacks"],"thumbnail_unavailable")
            if info["images_loaded"]==4:
                break
            self.require(monotonic()<stop,"thumbnail_timeout")
            p.wait_for_timeout(100)
        self.require(info["verified_images"]==info["matching_jpegs"]==4,"broken_or_mismatched_thumbnail")
        self.settle()
        self.require(area.locator(".parent-list").evaluate("e=>e.scrollHeight<=e.clientHeight+1"),
                     "not_all_images_in_view")
        self.capture()

    def run(self,accounts):
        chrome=Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
        self.require(chrome.is_file(),"missing_chromium_1223")
        repo=Path(__file__).resolve().parents[2]
        self.require(self.out.is_absolute() and repo not in (self.out.resolve(),*self.out.resolve().parents),
                     "external_evidence_directory_required")
        self.out.mkdir(parents=True,exist_ok=True)
        self.require(not self.out.is_symlink() and
                     all(not (self.out/("m1-public-"+name+".png")).exists() for name in PAGES),
                     "fresh_evidence_directory_required")
        with sync_playwright() as engine:
            browser=engine.chromium.launch(executable_path=str(chrome),headless=True,
                args=["--no-proxy-server","--disable-background-networking"])
            try:
                ctx=browser.new_context(viewport={"width":1540,"height":1160},locale="zh-CN",
                    color_scheme="light",timezone_id="America/Los_Angeles",service_workers="block")
                ctx.route("**/*",self.route)
                p=self.page=ctx.new_page()
                p.set_default_timeout(45000)
                p.on("response",self.response)
                p.on("pageerror",lambda _:self.error("page_script_error"))
                p.on("requestfailed",lambda _:self.error("request_failed"))
                try:
                    self.login(accounts)
                    self.alerts()
                    self.rules()
                    self.products()
                    self.require(len(self.result["screens"])==3,"incomplete_screens")
                except Exception:
                    if self.stage in PAGES and ("m1-public-"+self.stage+".png") not in self.result["screens"]:
                        try:
                            self.capture()
                        except Exception:
                            pass
                    raise
                finally:
                    ctx.close()
            finally:
                browser.close()


def real_public(out:Path,accounts) -> dict:
    """Return only safe counters and evidence names, never profile data or login details."""
    visit=_Visit(Path(out))
    try:
        visit.run(accounts)
    except Exception as exc:
        visit.error("check_stopped" if isinstance(exc,_Stop) else type(exc).__name__)
    visit.result["passed"]=not visit.result["errors"] and len(visit.result["screens"])==3
    visit.result["release_verified"]=visit.release==TAG
    visit.result["http"]=dict(visit.counts)
    visit.result["ended"]=datetime.now(timezone.utc).isoformat()
    return visit.result
