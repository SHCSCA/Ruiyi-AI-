"""Single read-only M1 maintenance browser pass. No writes apart from one authenticated login."""
from collections import Counter
from datetime import datetime, timezone
import os
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlsplit, parse_qs

from playwright.sync_api import sync_playwright


PUBLIC = "https://ruiyi.shcai.top"
from m11_certificate import TAG, PATCH
LOGIN = "/api/v2/auth/login"
ME = "/api/v2/auth/me"
THUMBS = "/api/v2/assets/asin-thumb/"
READ = re.compile(
    r"/(?:login|workbench-next|admin/audit|favicon\.ico|"
    r"w3-assets/assets/[\w.-]+-[a-f0-9]{16}\.(?:css|js)|"
    r"api/v2/(?:auth/me|operations/context|alerts/(?:summary|incidents|parents)|"
    r"admin/alerts/(?:rules|templates(?:/activity-[a-f0-9]{64})?)|assets/asin-thumb/[A-Z0-9]{10}))")
PAGES = {"parents":"/workbench-next#alerts", "sync":"/workbench-next#alerts",
         "special":"/admin/audit#alert-rules"}
if PATCH==3:
    PAGES["budget"]=PAGES["parents"]
if PATCH>=2:
    PAGES["overview"]="/workbench-next#overview"
MASK = ".app-header .account,.account-button,#account-menu,.login-card,.audit table tbody td:nth-child(4)"
SPECIAL = 'dialog[open][aria-labelledby="override-title"]'
PARENTS = "/api/v2/alerts/parents"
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
            if self.stage=="overview":
                if request.method=="GET" and path in ("/api/v2/overview/trend","/api/v2/entities"):
                    return route.continue_()
                if (request.method=="POST" and path=="/api/v2/alerts/markers" and not urlsplit(request.url).query
                        and request.headers.get("origin")==PUBLIC):
                    doc=request.post_data_json
                    if (isinstance(doc,dict) and doc.get("view")=="overview"
                            and doc.keys()<={"view","keys","start_date","end_date","release_id","category"}
                            and isinstance(doc.get("keys"),list) and len(doc["keys"])<=50):
                        return route.continue_()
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
            else:
                self.thumbs.add(path.removeprefix(THUMBS))
        if path in ("/login","/admin/audit","/workbench-next") or (
                path.startswith("/api/v2/") and not is_image):
            marker = response.headers.get("x-ruiyi-release")
            if path=="/login":
                self.release=marker
            if marker!=TAG or marker!=self.release:
                self.error("release_changed_or_unconfirmed")

    def capture(self):
        p,name = self.page,self.stage
        if name not in PAGES or p.url!=PUBLIC+PAGES[name] or p.locator("input[type=password]:visible").count():
            return
        path=self.out/("m11-public-"+name+".png")
        if path.exists() or path.is_symlink():
            self.error("evidence_already_exists")
            return
        if name=="special":
            dialog=p.locator(SPECIAL)
            if not dialog.is_visible():
                return
            image=dialog.screenshot(caret="hide",timeout=6000)
        else:
            visible=".ops-report:not(.is-refreshing)" if name=="overview" else ".center"
            if not p.locator(visible).is_visible() or p.locator(".login-card:visible,dialog[open]").count():
                return
            image=p.screenshot(caret="hide",full_page=name in ("sync","budget"),mask=[p.locator(MASK)],
                               mask_color="#94a3b8",timeout=12000)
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
        p.wait_for_url(PUBLIC+PAGES["parents"])

    def products(self,trigger,selector,size):
        p=self.page
        trigger.wait_for()
        self.require(p.url==PUBLIC+PAGES[self.stage],"unexpected_destination")
        # Match the picker itself, never the existing override table's background lookups.
        def is_page(r):
            query=parse_qs(urlsplit(r.url).query)
            return (_path(r.url)==PARENTS and query.get("page_size")==[str(size)]
                    and query.get("page")==["1"] and not query.get("q") and not query.get("category"))
        with p.expect_response(is_page) as reply:
            trigger.click()
        self.require(reply.value.status==200,"parent_list_failed")
        catalog=reply.value.json()
        expected={item["asin"]:item for item in catalog["items"]}
        area=p.locator(selector)
        rows=area.locator(".alert-product[data-parent]")
        rows.first.wait_for()
        area.scroll_into_view_if_needed()
        self.settle()
        self.require(area.locator(".filters select option").count()==5,"missing_category_filter")
        self.require(not BLOCKED_TEXT.search(area.inner_text()),"technical_text")
        ids=rows.evaluate_all("rows=>rows.map(el=>el.dataset.parent)")
        self.require(len(ids)==len(set(ids))==catalog["total"]==4 and set(ids)==set(expected),
                     "unexpected_parent_scope")
        children=sum(item["child_count"] for item in expected.values())
        self.require(children==28,"unexpected_child_scope")
        info=self.result[self.stage]=dict(parents=len(ids),children=children,images_loaded=0,
            verified_images=0,fallbacks=0,matching_jpegs=0,metadata_checked=0)
        stop=monotonic()+48
        while True:
            observed=rows.evaluate_all("""rows=>rows.map(row=>{
              const asin=row.dataset.parent, img=row.querySelector('.thumb img.ready')
              const rect=img?.getBoundingClientRect(), cell=row.getBoundingClientRect()
              const title=row.querySelector('.product-name'), style=title&&getComputedStyle(title)
              const meta=row.querySelector('.meta')
              return {id:asin,loaded:!!img,fallback:!!row.querySelector('.thumb .muted'),
                verified:!!img && img.currentSrc===location.origin+'/api/v2/assets/asin-thumb/'+asin+'?size=44' &&
                  img.complete && img.naturalWidth>0 && img.naturalHeight>0 && rect.width>0 && rect.height>0 &&
                  getComputedStyle(img).visibility!=='hidden' && rect.left>=0 && rect.right<=innerWidth &&
                  rect.top>=0 && rect.bottom<=innerHeight,
                title:title?.title, code:meta?.querySelector('.mono')?.innerText,
                category:meta?.querySelector('.badge')?.innerText,children:meta?.querySelector('.children')?.innerText,
                single:style?.textOverflow==='ellipsis' && style.whiteSpace==='nowrap' &&
                  row.scrollWidth<=row.clientWidth+1 && cell.left>=0 && cell.right<=innerWidth+1}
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
        for row in observed:
            original=expected[row["id"]]
            self.require(row["code"]==row["id"] and row["title"]==original["name"] and
                         row["children"]==str(original["child_count"])+" 个子体" and
                         row["category"] and row["single"],"parent_display_mismatch")
            info["metadata_checked"]+=1
        self.require(area.locator(".choices,.list").evaluate(
            "e=>e.scrollHeight<=e.clientHeight+1 && e.scrollWidth<=e.clientWidth+1"),"product_list_clipped")
        self.settle()
        self.capture()
        self.require(not self.result["errors"],"capture_error")

    def health(self,listing):
        self.stage="sync"
        p=self.page
        sync=p.locator(".center .cards .sync")
        value=int(sync.locator("strong").inner_text().replace(",",""))
        self.require(value==listing["counts"]["sync"],"sync_card_mismatch")
        if sync.get_attribute("aria-expanded")!="true":
            sync.click()
        panel=p.locator("#alert-sync-details")
        panel.wait_for()
        self.settle()
        p.wait_for_timeout(330)
        self.require(not BLOCKED_TEXT.search(panel.inner_text()),"technical_text")
        groups=panel.locator("article")
        facts=listing["health"]
        self.require(groups.count()==len(facts),"health_group_count_mismatch")
        info=self.result["sync"]=dict(count=value,groups=len(facts),accounted=0,
            targets_displayed=0,remaining=0,unlisted=0,
            observation="当前没有待同步数据，未验证非空明细。" if not value else "已展开并核对待同步数据。")
        for i,item in enumerate(facts):
            group=groups.nth(i)
            amount=int(group.locator("[data-health-count]").get_attribute("data-health-count"))
            targets=group.locator("[data-health-target]")
            names=targets.all_text_contents()
            if PATCH>=2:
                self.require(targets.count()==len(item["targets"])<=3,"unexpected_rows")
                names=[]
                for j,obj in enumerate(item["targets"]):
                    row=targets.nth(j)
                    title=row.locator("[data-health-name]")
                    self.require(title.evaluate("""e=>getComputedStyle(e).whiteSpace==='nowrap' &&
                        getComputedStyle(e).textOverflow==='ellipsis' && e.title===e.textContent"""),
                        "unbounded_target_title")
                    names.append(dict(asin=row.locator("[data-health-asin]").text_content(),
                                      name=title.get_attribute("title"),
                                      detail=row.locator("[data-health-detail]").text_content()))
                    if obj["asin"]:
                        row.scroll_into_view_if_needed()
                        photo=row.locator("[data-health-thumb] img.ready")
                        photo.wait_for(timeout=15000)
                        self.require(obj["asin"] in self.thumbs and photo.evaluate("""(img,id)=>{
                            const r=img.getBoundingClientRect()
                            return img.complete && img.naturalWidth>0 && img.naturalHeight>0 &&
                              r.width===28 && r.height===28 &&
                              img.currentSrc===location.origin+'/api/v2/assets/asin-thumb/'+id+'?size=44'
                        }""",obj["asin"]),"health_photo")
                        info["verified_28px"]=info.get("verified_28px",0)+1
                    else:
                        self.require(not row.locator("img").count(),"shared_target_image")
            tail=group.locator("[data-health-remaining]")
            remaining=int(tail.get_attribute("data-health-remaining")) if tail.count() else 0
            self.require(group.locator("h4").inner_text().strip()==item["title"].strip()
                         and amount==item["count"] and amount>0 and remaining==item["remaining"]
                         and names==item["targets"][:3] and len(names)<=3
                         and all((n["name"].strip() and n["detail"].strip()) if PATCH>=2 else n.strip() for n in names),"health_detail_mismatch")
            info["accounted"]+=amount
            info["targets_displayed"]+=len(names)
            info["remaining"]+=remaining
        extra=panel.locator("[data-unlisted]")
        if extra.count():
            info["unlisted"]=int(extra.get_attribute("data-unlisted"))
        self.require(info["accounted"]+info["unlisted"]==value,"health_count_mismatch")
        if value:
            self.require(bool(facts) and info["targets_displayed"]>0,"missing_health_targets")
        else:
            self.require(not facts and "暂无等待补齐的数据" in p.locator("#alert-health").inner_text(),
                         "missing_empty_message")
        self.capture()

    def overview(self):
        self.stage="overview"
        p=self.page
        with p.expect_response(lambda r:_path(r.url)=="/api/v2/overview/trend") as reply:
            p.goto(PUBLIC+PAGES["overview"])
        trend=reply.value.json()
        self.require(reply.value.status==200 and bool(trend.get("items")),"missing_trend")
        root=p.locator(".ops-report:not(.is-refreshing)")
        chart=root.locator(".chart-area canvas").first
        chart.wait_for()
        tiles=root.locator(".cards .tile").count()
        self.settle()
        p.wait_for_timeout(500)
        self.require(tiles>=4 and chart.evaluate("e=>e.width>0 && e.height>0"),"empty_overview")
        dates=parse_qs(urlsplit(reply.value.url).query)
        self.result["overview"]=dict(cards=tiles,chart=True,rows=len(trend["items"]),
            start=dates["start_date"][0],end=dates["end_date"][0])
        self.capture()

    def verify(self,listing):
        self.stage="parents"
        p=self.page
        p.locator(".center .cards .sync").wait_for()
        self.settle()
        if PATCH==3:
            from hashlib import sha256
            self.stage="budget"
            items=listing["items"]
            rows=p.locator(".center .report tbody tr")
            self.require(len(items)>0 and rows.count()==len(items),"pending_rows")
            current=[]
            for i,item in enumerate(items):
                if item["category"]!="budget":
                    continue
                self.require(rows.nth(i).locator(".event").inner_text()==item["title"]
                             and rows.nth(i).locator(".muted.clip").get_attribute("title")==item["object"],
                             "budget_identity")
                current.append(dict(public_digest=sha256(item["public_id"].encode()).hexdigest(),
                                    severity=item["severity"],revision=item["revision"]))
            self.require(bool(current),"budget_receipt")
            self.result["budget"]=dict(rendered=len(items),counts=listing["counts"],rows=current)
            self.capture()
            self.stage="parents"
        self.products(p.locator("[data-parent-toggle]"),".center .parents .options.popup",20)
        p.keyboard.press("Escape")
        p.locator(".center .parents .options.popup").wait_for(state="detached")
        self.health(listing)
        self.require(not self.result["errors"],"sync_capture_failed")
        self.stage="special"
        p.goto(PUBLIC+PAGES["special"])
        p.locator("#alert-rules article").first.wait_for()
        self.settle()
        self.products(p.locator("[data-add-special]"),SPECIAL,5)
        p.locator(SPECIAL).get_by_role("button",name="关闭",exact=True).click()
        p.locator(SPECIAL).wait_for(state="hidden")
        self.stage="registration"
        with p.expect_response(lambda r:_path(r.url)=="/api/v2/admin/alerts/templates") as plans:
            p.get_by_role("button",name="分时策略区间登记").click()
        doc=plans.value.json()
        self.require(doc["total"]>0,"no_activity_entry")
        available=p.locator("[data-registration]:enabled")
        available.first.wait_for()
        count=available.count()
        available.first.click()
        p.locator("[data-time-cell]").first.wait_for()
        grid=p.locator("[data-time-cell]").count()
        self.require(grid==168 and p.locator('[aria-label="基础日预算"]').is_visible(),"activity_grid_unavailable")
        self.result["registration"]=dict(total=doc["total"],first_page_manual=count,
           observed=sum(1 for r in doc["items"] if r.get("last_action")),cells=grid,saved=False)
        p.keyboard.press("Escape")
        if PATCH>=2:
            self.overview()

    def run(self,accounts):
        chrome=Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
        self.require(chrome.is_file(),"missing_chromium_1223")
        repo=Path(__file__).resolve().parents[2]
        self.require(self.out.is_absolute() and repo not in (self.out.resolve(),*self.out.resolve().parents),
                     "external_evidence_directory_required")
        self.out.mkdir(parents=True,exist_ok=True)
        self.require(not self.out.is_symlink() and
                     all(not (self.out/("m11-public-"+name+".png")).exists() for name in PAGES),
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
                    with p.expect_response(lambda r:_path(r.url)=="/api/v2/alerts/incidents") as listing:
                        self.login(accounts)
                    self.require(listing.value.status==200,"incident_list_failed")
                    self.verify(listing.value.json())
                    self.require(len(self.result["screens"])==len(PAGES),"incomplete_screens")
                except Exception:
                    if self.stage in PAGES and ("m11-public-"+self.stage+".png") not in self.result["screens"]:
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
    visit.result["passed"]=not visit.result["errors"] and len(visit.result["screens"])==len(PAGES)
    visit.result["release_verified"]=visit.release==TAG
    visit.result["http"]=dict(visit.counts)
    visit.result["ended"]=datetime.now(timezone.utc).isoformat()
    return visit.result
