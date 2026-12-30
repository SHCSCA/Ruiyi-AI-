"""M1.1 synthetic UI checks only. No public addresses, account edits or rule changes."""
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from screens import Review, check


class UI11(Review):
    def allow(self,route):
        if route.request.method not in ("GET","POST"):
            self.blocked["unexpected_method"]+=1
            return route.abort()
        return super().allow(route)

    def login_center(self):
        p=self.page
        p.goto(self.url+"/login?next=/workbench-next#alerts")
        p.locator("#login-user").fill("admin")
        p.locator("#login-password").fill(self.env.accounts["admin"])
        p.locator(".login-card button[type=submit]").click()
        p.wait_for_url(self.center)
        p.locator(".center .cards .sync").wait_for()
        return {"authenticated":True}

    def layout(self,width,theme):
        self.page.set_viewport_size({"width":width,"height":1050})
        self.page.emulate_media(color_scheme=theme,reduced_motion="reduce" if width==820 else "no-preference")
        self.label=f"{width}-{theme}"

    def screen(self,area,label):
        self.snap("m11-"+label+"-"+self.label)
        shot=self.snaps[-1]
        check(shot["dark"]==(self.label.endswith("-dark")) and
              shot["reduced"]==self.label.startswith("820-"),"media_mismatch")
        check(area.evaluate("""e=>{
            const box=e.getBoundingClientRect()
            return box.left>=-1 && box.right<=innerWidth+1 && e.scrollWidth<=e.clientWidth+1
        }"""),"content_overflow")

    def rows(self,area,expected):
        products=area.locator(".alert-product")
        count=len(expected)
        # Every visible synthetic parent lacks a real Amazon image. Never inject one.
        self.page.wait_for_function("""([selector,ids])=>{
          const rows=[...document.querySelectorAll(selector+' .alert-product')]
          return rows.length===ids.length && rows.every(r=>ids.includes(r.dataset.parent))
        }""",arg=[self.selector,list(expected)])
        for i in range(count):
            products.nth(i).scroll_into_view_if_needed()
        self.page.wait_for_function("""([selector,n])=>{
          const rows=[...document.querySelectorAll(selector+' .alert-product')]
          return rows.length===n && rows.every(r=>r.querySelector('.thumb .muted')?.textContent==='暂无图')
        }""",arg=[self.selector,count])
        check(products.count()==count,"product_count")
        actual=set()
        for i in range(count):
            row=products.nth(i)
            asin=row.get_attribute("data-parent")
            check(asin in expected,"unexpected_parent")
            actual.add(asin)
            check(row.locator(".meta .mono").inner_text()==asin,"asin_mismatch")
            check(row.locator(".meta .children").inner_text()==f"{len(self.env.families[asin])} 个子体",
                  "child_count_mismatch")
            check(row.locator(".meta .badge").inner_text() in ("龙头","淋浴","浴缸"),"missing_category")
            check(row.locator(".product-name").evaluate("""e=>{
                const s=getComputedStyle(e)
                return !!e.title && s.whiteSpace==='nowrap' && s.textOverflow==='ellipsis' && e.clientWidth>0
            }"""),"title_layout")
            check(not row.locator("img").count(),"broken_image_visible")
        check(actual==set(expected),"duplicate_or_missing_parent")

    def category(self,area):
        families=list(self.env.families)
        select=area.locator(".filters select")
        check(select.locator("option").count()==5,"category_options")
        select.select_option("faucet")
        self.rows(area,[families[0],families[3]])
        entry=area.locator("input[type=search]")
        entry.fill(families[3])
        self.rows(area,[families[3]])
        select.select_option("shower")
        area.get_by_text(re.compile("没有匹配的负责产品|未找到匹配的产品")).wait_for()
        entry.fill("")
        self.rows(area,[families[1]])
        return families[1]

    def alerts_area(self):
        if self.page.url==self.center:
            self.page.reload()
        else:
            self.page.goto(self.center)
        self.page.locator(".center .cards button.sync").wait_for()

    def picker(self,filters):
        p=self.page
        self.alerts_area()
        toggle=p.locator("[data-parent-toggle]")
        toggle.click()
        self.selector=".center .parents .options.popup"
        area=p.locator(self.selector)
        self.rows(area,self.env.families)
        self.screen(area,"parents")
        if filters:
            match=self.category(area)
            area.locator(".entry").click()
            area.wait_for(state="detached")
            check(match in toggle.inner_text(),"picker_selection")
        else:
            p.keyboard.press("Escape")
            area.wait_for(state="detached")
        return {"fallbacks":4,"filtered":filters}

    def preferences(self):
        p=self.page
        self.alerts_area()
        p.get_by_role("button",name="提醒偏好",exact=True).click()
        self.selector='dialog[aria-labelledby="preference-heading"] .parents .options'
        area=p.locator(self.selector)
        self.rows(area,self.env.families)
        area.scroll_into_view_if_needed()
        self.screen(area,"preferences")
        self.category(area)
        button=area.locator(".entry")
        before=button.get_attribute("aria-pressed")
        button.click()
        check(button.get_attribute("aria-pressed")!=before,"preference_pick")
        button.click()
        check(button.get_attribute("aria-pressed")==before,"preference_unpick")
        p.keyboard.press("Escape")
        # Re-selecting one of several prior choices may change their local order.
        if p.locator(".unsaved .drop").is_visible():
            p.locator(".unsaved .drop").click()
        area.wait_for(state="detached")
        return {"fallbacks":4,"reversible_selection":True}

    def health(self):
        p=self.page
        with p.expect_response(lambda r:urlsplit(r.url).path=="/api/v2/alerts/incidents") as reply:
            self.alerts_area()
        payload=reply.value.json()
        card=p.locator(".center .cards button.sync")
        total=int(card.locator("strong").inner_text().replace(",",""))
        check(total==payload["counts"]["sync"],"sync_count")
        check(card.get_attribute("aria-expanded")=="false","sync_initial_state")
        card.click()
        panel=p.locator("#alert-sync-details")
        panel.wait_for()
        groups=panel.locator("article")
        items=payload["health"]
        check(groups.count()==len(items),"sync_groups")
        shown=left=accounted=0
        for i,item in enumerate(items):
            group=groups.nth(i)
            n=int(group.locator("[data-health-count]").get_attribute("data-health-count"))
            rows=group.locator("[data-health-target]")
            names=rows.evaluate_all("""rows=>rows.map(row=>Object.fromEntries(
                ['asin','name','detail'].map(k=>[k,row.querySelector('[data-health-'+k+']').textContent])))""")
            other=group.locator("[data-health-remaining]")
            rest=int(other.get_attribute("data-health-remaining")) if other.count() else 0
            check(group.locator("h4").inner_text().strip()==item["title"].strip(),"sync_title")
            check(n==item["count"] and n>0 and names==item["targets"][:3] and len(names)<=3
                  and rest==item["remaining"] and rest>=0,"sync_target_details")
            check(n==len(names)+rest,"sync_group_total")
            check(group.evaluate("""e=>{
                const label=e.querySelector('h4').getBoundingClientRect()
                const badge=e.querySelector('[data-health-count]').getBoundingClientRect()
                return Math.abs(badge.left-label.right)<=12
            }"""),"sync_badge_spacing")
            for j,entry in enumerate(names):
                line=rows.nth(j)
                line.scroll_into_view_if_needed()
                check(line.locator("[data-health-name]").evaluate("""e=>{
                    const st=getComputedStyle(e)
                    return !!e.title&&e.title===e.textContent&&st.whiteSpace==='nowrap'&&
                        st.textOverflow==='ellipsis'&&e.clientWidth>0
                }"""),"sync_name_layout")
                thumb=line.locator("[data-health-thumb]")
                check(thumb.evaluate("e=>e.offsetWidth===28&&e.offsetHeight===28"),"sync_thumbnail_size")
                if entry["asin"]:
                    thumb.get_by_text("暂无图",exact=True).wait_for()
                    check(not thumb.locator("img").count(),"sync_broken_image")
                else:
                    check(line.locator("[data-health-thumb] svg").count()==1 and
                          not thumb.locator("img").count(),"sync_shared_icon")
            accounted+=n
            shown+=len(names)
            left+=rest
        extra=panel.locator("[data-unlisted]")
        unlisted=int(extra.get_attribute("data-unlisted")) if extra.count() else 0
        check(total==accounted+unlisted,"unbalanced_sync_totals")
        if total:
            check(shown>0,"no_sample_targets")
        else:
            check("暂无等待补齐的数据" in p.locator("#alert-health").inner_text(),"missing_no_sync_message")
        panel.scroll_into_view_if_needed()
        self.screen(panel,"sync")
        card.click()
        panel.wait_for(state="detached")
        return dict(total=total,accounted=accounted,groups=len(items),targets=shown,remaining=left,unlisted=unlisted)

    def overrides(self,filters):
        p=self.page
        p.goto(self.url+"/admin/audit#alert-rules")
        opener=p.locator("[data-add-special]")
        opener.wait_for()
        # The preceding configuration stage may have left one real synthetic exception.
        configured=p.locator(".product-cell .alert-product")
        saved=configured.count()
        if saved:
            self.selector=".audit .product-cell"
            self.rows(p.locator(".audit .product-cell").first,[list(self.env.families)[0]])
        opener.click()
        self.selector='dialog[aria-labelledby="override-title"]'
        area=p.locator(self.selector)
        self.rows(area,self.env.families)
        self.screen(area,"special")
        if filters:
            picked=self.category(area)
            area.locator(".choice").click()
            selected=area.locator(".selected")
            selected.wait_for()
            self.rows(selected,[picked])
            self.screen(area,"selected")
        area.get_by_role("button",name="关闭",exact=True).click()
        if filters:
            area.locator(".unsaved .drop").click()
        area.wait_for(state="hidden")
        return dict(fallbacks=4,filtered=filters,saved_rows=saved,header_checked=filters)

    def registration(self):
        p=self.page
        p.goto(self.url+"/admin/audit#alert-rules")
        with p.expect_response(lambda r:urlsplit(r.url).path=="/api/v2/admin/alerts/templates") as reply:
            p.get_by_role("button",name="分时策略区间登记").click()
        check(reply.value.status==200,"template_status")
        size=reply.value.json().get("total",0)
        if size:
            p.locator("[data-plan],[data-registration]").first.wait_for()
        p.wait_for_timeout(380)
        candidates=p.locator("[data-registration]:enabled")
        count=candidates.count()
        if count:
            candidates.first.click()
            p.locator("[data-time-cell]").first.wait_for()
            check(p.locator("[data-time-cell]").count()==168,"registration_grid")
            self.screen(p.locator("dialog[open]"),"registration")
            p.keyboard.press("Escape")
        return {"listed":size,"candidates":count,"entry_checked":bool(count)}

    def run(self,browser):
        context=browser.new_context(viewport={"width":1540,"height":1050},locale="zh-CN",
            timezone_id="America/Los_Angeles",color_scheme="light",service_workers="block")
        try:
            context.route("**/*",self.allow)
            self.page=context.new_page()
            self.page.set_default_timeout(10000)
            self.page.on("response",self.response)
            self.page.on("pageerror",lambda _:self.issues.update(["script_error"]))
            self.step("login",self.login_center)
            if not self.checks["login"]["passed"]:
                return
            for width,theme in ((1540,"light"),(1280,"dark"),(820,"light")):
                self.layout(width,theme)
                filters=width==1540
                self.step("picker_"+self.label,lambda:self.picker(filters))
                self.step("sync_"+self.label,self.health)
                if width!=820:
                    self.step("preferences_"+self.label,self.preferences)
                self.step("overrides_"+self.label,lambda:self.overrides(filters))
            self.layout(1540,"light")
            self.step("registration",self.registration)
        finally:
            context.close()


def run(env,url):
    review=UI11(env,url)
    try:
        with sync_playwright() as pw:
            binary=Path(pw.chromium.executable_path)
            if not binary.is_file():
                binary=Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
            browser=pw.chromium.launch(executable_path=str(binary),headless=True,
                    args=["--disable-background-networking","--no-proxy-server"])
            try:
                review.run(browser)
            finally:
                browser.close()
    except Exception as exc:
        review.checks["browser"]={"passed":False,"reason":type(exc).__name__}
    return dict(passed=bool(review.checks) and all(x["passed"] for x in review.checks.values())
                and review.attempts["login"]==1 and not review.blocked and not review.issues,
                checks=review.checks,screenshots=review.snaps,blocked=dict(review.blocked),
                network=dict(review.attempts),issues=dict(review.issues))
