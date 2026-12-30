"""Real isolated admin UI + PG. No external origins, no provider request or sender process."""
from collections import Counter
from datetime import date, timedelta
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from screens import Review, FRAMES, check, BLOCKED_WORDS

ROOT = "/api/v2/admin/alerts/notifications/"
EXPOSED = re.compile(r"\b(?:outbox|lease|epoch|unknown|SELF|TEAM_DM|GROUP|OFF|queued|dispatching|retry_wait|"
                     r"source_digest|processQueryKey|AppKey|AppSecret|RobotCode|corpId|selfUserId|userId|"
                     r"webhook|accessToken|P0|P1)\b", re.I)
LAYOUTS = [(1280,"light"),(1280,"dark"),(1540,"light"),(820,"dark"),(390,"light")]


class ReviewM2(Review):
    def __init__(self,env,url):
        super().__init__(env,url)
        self.seen = Counter()
        self.revisions = []
        self.regression = {"dates":{}, "local_receipts":[]}
        self.audit = self.url+"/admin/audit#alert-notifications"
        self.stage = "start"

    def allow(self,route):
        req=route.request
        parts=urlsplit(req.url)
        if parts.scheme+"://"+parts.netloc!=self.url:
            self.blocked["external"]+=1
            return route.abort()
        if (req.method,parts.path) in {("PUT",ROOT+"channel"),("PUT",ROOT+"routes"),("POST",ROOT+"test")}:
            key=parts.path.rsplit("/",1)[1]
            self.attempts[key]+=1
            if not req.headers.get("x-csrf-token") or (key=="test" and self.attempts[key]>1):
                self.blocked["unsafe_write"]+=1
                return route.abort()
            return route.continue_()
        return super().allow(route)

    def response(self,response):
        super().response(response)
        path=urlsplit(response.url).path
        if path.startswith(ROOT):
            key=path.removeprefix(ROOT).split("/",1)[0]
            self.seen[f"{response.request.method} {key} {response.status}"]+=1

    def observe(self,method,endpoint,action,code=200):
        with self.page.expect_response(lambda r:r.request.method==method and
                                       urlsplit(r.url).path==ROOT+endpoint) as result:
            action()
        response=result.value
        check(response.status==code,"unexpected_api_result")
        check("no-store" in response.headers.get("cache-control",""),"private_cache")
        body=response.json()
        if endpoint in ("channel","routes"):
            check(type(body["revision"]) is int,"revision_missing")
            self.revisions.append(body["revision"])
        check(not any(k in str(body).lower() for k in
              ("appsecret","robotcode","processquerykey","selfuserid","access_token","source_digest")),
              "private_response_field")
        return body

    def photos(self,name,dialog=False,layouts=LAYOUTS):
        p=self.page
        for width,theme in layouts:
            reduced=width<=820
            height=1020 if width>500 else 875
            p.set_viewport_size({"width":width,"height":height})
            p.emulate_media(color_scheme=theme,reduced_motion="reduce" if reduced else "no-preference")
            p.evaluate("window.scrollTo(0,0)")
            p.evaluate(FRAMES,16)
            area=p.locator('dialog[open]' if dialog else '[data-notifications]')
            check(area.is_visible() and urlsplit(p.url).path=="/admin/audit","wrong_surface")
            check(p.locator("input[type=password]:visible").count()==0,"private_form")
            body=area.inner_text()
            check(not EXPOSED.search(body) and not BLOCKED_WORDS.search(body),"technical_copy")
            dimensions=area.evaluate("""e=>({
                width:innerWidth, dark:matchMedia('(prefers-color-scheme:dark)').matches,
                reduced:matchMedia('(prefers-reduced-motion:reduce)').matches,
                overflow:Math.max(0,document.documentElement.scrollWidth-document.documentElement.clientWidth,
                                  e.scrollWidth-e.clientWidth),
                dialogs:document.querySelectorAll('dialog[open]').length,
                bounded:e.getBoundingClientRect().left>=-1 && e.getBoundingClientRect().right<=innerWidth+1
            })""")
            check(dimensions['overflow']<=1 and dimensions['bounded'] and dimensions['dialogs']==int(dialog),
                  "notification_layout")
            check(dimensions['dark']==(theme=="dark") and dimensions['reduced']==reduced,"media_mismatch")
            if name=="ledger":
                dates=area.locator('input[type=date]').evaluate_all("""els=>els.map(e=>({
                    width:e.getBoundingClientRect().width,value:e.value,
                    fits:e.scrollWidth<=e.clientWidth+1 &&
                      e.getBoundingClientRect().right<=e.closest('.filters').getBoundingClientRect().right+1
                }))""")
                check(len(dates)==2 and all(f["fits"] and f["width"]>=159 and len(f["value"])==10
                                           for f in dates),"date_control_clipped")
                self.regression["dates"][f"{width}-{theme}"]=dates
            file=self.out/f"m2-{name}-{width}-{theme}.png"
            check(not file.exists(),"evidence_already_exists")
            p.screenshot(path=str(file),full_page=not dialog,caret="hide",timeout=10000)
            self.snaps.append(dict(file=file.name,**dimensions))
        p.set_viewport_size({"width":1280,"height":1020})
        p.emulate_media(color_scheme="light",reduced_motion="no-preference")

    def sign_in(self):
        p=self.page
        p.goto(self.url+"/login?next=/workbench-next#alerts")
        p.locator("#login-user").fill("admin")
        p.locator("#login-password").fill(self.env.accounts["admin"])
        p.locator(".login-card button[type=submit]").click()
        p.wait_for_url(self.center)
        p.locator(".center .cards .sync").wait_for()
        first=self.observe("GET","channel",lambda:p.goto(self.audit))
        check(first["mode"]=="OFF" and first["max_mode"]=="SELF" and first["ready"],"fixture_not_ready")
        p.locator("[data-company-lock]").wait_for()
        check(p.locator('.audit nav a').count()==7 and
              p.locator('.audit nav [aria-current=page]').get_attribute("href")=="#alert-notifications",
              "seventh_tab")
        check(p.locator('[data-effective-mode]').inner_text()=="关闭" and not p.locator('[data-test-send]').count(),
              "off_state")
        self.photos("off")

    def guards(self):
        p=self.page
        field=p.locator('[data-send-empty]')
        field.click()
        p.locator('.audit nav [href="#alert-rules"]').click()
        prompt=p.locator('.unsaved')
        prompt.wait_for()
        check(p.url==self.audit,"guard_lost_tab")
        prompt.get_by_role("button",name="继续编辑").click()
        p.locator('[data-notifications]').get_by_role("button",name="发送台账",exact=True).click()
        prompt.get_by_role("button",name="放弃修改").click()
        p.locator("[data-ledger]").wait_for()
        p.locator('[data-notifications]').get_by_role("button",name="通知通道",exact=True).click()
        p.locator('[data-start]').wait_for()
        check(not p.locator('[data-notifications] .unsaved').count(),"guard_not_dismissed")
        self.other_admin()

    def other_admin(self):
        # Commit from a different synthetic account over loopback, never by patching the response.
        from http_checks import login
        from m2_http import settings
        p=self.page
        p.locator("[data-start]").click()
        p.locator("dialog[open] [data-confirm]").wait_for()
        with login(self.env,self.url,"shc") as second:
            ch=second.get(ROOT+"channel")
            check(ch.status_code==200 and ch.json()["mode"]=="OFF","second_session")
            body=settings(ch.json(),"OFF")
            body["send_empty"]=True
            reply=second.put(ROOT+"channel",json=body)
            check(reply.status_code==200 and reply.json()["revision"]==body["revision"]+1,
                  "second_session_save")
        latest=self.observe("GET","channel",lambda:p.evaluate(
            "document.dispatchEvent(new Event('visibilitychange'))"))
        p.locator("dialog[open]").wait_for(state="detached")
        warning=p.locator('[data-notifications] .notice[role=alert]')
        warning.wait_for()
        check("通知设置已变化" in warning.inner_text() and self.attempts["channel"]==0 and
              latest["revision"]==reply.json()["revision"] and p.locator("[data-send-empty]").is_checked(),
              "external_revision_not_guarded")
        self.regression["other_admin"]=dict(intercepted=True,old=body["revision"],new=latest["revision"],
                                             stale_writes=self.attempts["channel"])
        self.observe("GET","channel",warning.get_by_role("button",name="重新载入").click)
        warning.wait_for(state="detached")

    def saved(self,action):
        p=self.page
        p.evaluate(FRAMES,4)
        check(not p.locator('[data-notifications] .notice[role=alert]').count()
              and not p.locator("dialog[open]").count(),"unexpected_conflict_after_"+action)
        self.regression["local_receipts"].append(action)

    def toggle(self,enable):
        p=self.page
        p.locator("[data-start]" if enable else "[data-stop]").click()
        new=self.observe("PUT","channel",p.locator("dialog[open] [data-confirm]").click)
        check(new["mode"]==("SELF" if enable else "OFF"),"incorrect_mode")
        p.locator("dialog[open]").wait_for(state="detached")
        self.saved("enable" if enable else "disable")
        if enable:
            p.locator("[data-test-send]:enabled").wait_for()
            # A normal settings save must also refresh the revision without a conflict.
            p.locator("[data-send-empty]").uncheck()
            saved=self.observe("PUT","channel",p.locator("[data-save]").click)
            check(saved["revision"]==new["revision"]+1 and saved["send_empty"] is False,
                  "settings_receipt")
            p.locator("[data-test-send]:enabled").wait_for()
            self.saved("settings")
            preview=p.locator("[data-message-preview] .bubble").inner_text()
            amount=re.search(r"今日已花费 ([0-9.]+) 美元 · 日预算 ([0-9.]+) 美元",preview)
            check("已达到日预算" in preview and amount and amount.groups()==("20.11","20")
                  and float(amount[1])>=float(amount[2]),"inconsistent_budget_example")
            from m1_rule import Item,Sample,D,HOUR,midnight,budget
            from m1_store import DEFAULTS
            item=Item(self.env.today,[next(iter(self.env.families))],"示例产品","示例活动",{})
            sample=[Sample(midnight(item.day)+i*HOUR,"receipt-"+str(i),D(cost),12,880,D(amount[2]),"ENABLED")
                    for i,cost in enumerate((amount[2],amount[1]),1)]
            decision=budget(item,sample,dict(rules=DEFAULTS))
            check(decision["severity"]=="P0" and decision["verdict"]=="hit" and
                  len(decision["proofs"])==2 and budget(item,sample[1:],dict(rules=DEFAULTS))["verdict"]=="waiting",
                  "budget_preview_not_two_receipt_urgent")
            self.regression["budget"]=dict(spend=amount[1],budget=amount[2],reached=True,
                                           two_receipts=decision["severity"],single_receipt="waiting")
            check(p.locator("[data-effective-mode]").inner_text()=="仅允许发给本人","self_mode")
            check(not p.locator("[data-routes]").count() and p.locator("[data-company-lock]").is_visible(),
                  "team_visible_under_self")
            self.photos("self")

    def test_dialog(self):
        p=self.page
        p.locator("[data-test-send]").click()
        dlg=p.locator("dialog[open]")
        check("消耗 1 次" in dlg.inner_text() and self.attempts["test"]==0,"missing_test_confirmation")
        self.photos("test",True)
        dlg.get_by_role("button",name="取消").click()
        dlg.wait_for(state="detached")
        check(self.attempts["test"]==0,"cancel_sent_message")
        p.locator("[data-test-send]").click()
        result=self.observe("POST","test",dlg.locator("[data-confirm]").click,202)
        check(result["test_wait"]>0 and self.attempts["test"]==1,"test_not_queued")
        p.locator('[data-test-receipt]').wait_for()
        first=p.locator("[data-test-wait]").inner_text()
        check(p.locator("[data-test-send]").is_disabled() and re.search(r"\d+:\d+",first),"cooldown_unlocked")
        p.wait_for_function("s=>document.querySelector('[data-test-wait]')?.innerText!==s",arg=first,timeout=4000)
        self.photos("cooldown",False,[(1280,"light")])
        details=self.observe("GET","ledger/"+result["id"],
            p.locator('[data-test-receipt] button').click)
        check(details["id"]==result["id"] and len(details["events"])>0,"missing_test_events")

    def history(self):
        p=self.page
        p.locator("[data-ledger-event]").first.wait_for()
        check(not p.locator("[data-ledger-detail] a").count(),"test_should_not_link_incident")
        self.photos("ledger")
        begin=p.get_by_label("开始日期",exact=True)
        end=p.get_by_label("结束日期",exact=True)
        last=date.fromisoformat(end.input_value())
        check(last-date.fromisoformat(begin.input_value())==timedelta(days=6),"default_seven_days")
        begin.fill((last-timedelta(days=31)).isoformat())
        p.get_by_text(re.compile("单次最多查看 31 天")).wait_for()
        self.observe("GET","ledger",lambda:begin.fill((last-timedelta(days=30)).isoformat()))
        group=p.get_by_label("消息类型",exact=True)
        jobs=self.observe("GET","ledger",lambda:group.select_option("test"))
        check(jobs["items"] and all(i["kind"]=="测试单聊" for i in jobs["items"]),"wrong_type")
        p.get_by_label("每页条数").wait_for()
        self.observe("GET","ledger",lambda:p.get_by_label("每页条数").select_option("50"))
        self.observe("GET","ledger",p.get_by_role("button",name="重置为近 7 天").click)
        self.observe("GET","ledger",lambda:group.select_option("p0"))
        records=self.observe("GET","ledger",lambda:p.get_by_label("发送状态",exact=True).select_option("unknown"))
        check(records["items"] and all(r["status"]=="发送结果待确认" for r in records["items"]),"uncertain_rows")
        item=records["items"][0]
        event=self.observe("GET","ledger/"+item["id"],p.locator("[data-ledger-row]").first.click)
        p.locator("[data-ledger-event]").first.wait_for()
        link=p.locator("[data-ledger-detail] a")
        check(link.count()==int(bool(event["public_id"])),"incident_access")
        if event["public_id"]:
            check(link.get_attribute("href")=="/workbench-next#alerts/"+event["public_id"],"incorrect_deep_link")
        check(not p.get_by_role("button",name=re.compile("重发")).count(),"uncertain_resend")
        self.photos("uncertain",False,[(1540,"dark")])
        p.get_by_role("button",name="通知通道",exact=True).click()
        self.toggle(False)

    def company(self):
        import m2_fixture
        p=self.page
        m2_fixture.company(self.env)
        channel=self.observe("GET","channel",p.reload)
        check(channel["mode"]=="OFF" and channel["ready"] and channel["max_mode"]=="TEAM_DM","company_state")
        p.locator("[data-routes]").wait_for()
        check("留在工作台" in p.locator("[data-message-preview]").inner_text() and
              "美元" not in p.locator("[data-message-preview]").inner_text(),"company_privacy")
        current=self.observe("GET","routes",p.locator('[data-routes]').click)
        dlg=p.locator("dialog[open]")
        dlg.locator("[data-company]").wait_for()
        target=next(t for t in channel["targets"] if t["account"]=="admin")
        dlg.get_by_label("接收人",exact=True).select_option(target["key"])
        dlg.locator("[data-route-enabled]").check()
        dlg.locator("[data-route-custom]").check()
        row=dlg.locator(".products input[type=checkbox]").first
        row.check()
        asin=row.get_attribute("value")
        check(asin in self.env.families and len(current["parents"])==4,"recipient_scope")
        dlg.locator("[data-company-preview]").wait_for()
        self.photos("company",True)
        dlg.get_by_role("button",name="关闭",exact=True).click()
        dlg.locator(".unsaved").get_by_role("button",name="继续编辑").click()
        saved=self.observe("PUT","routes",dlg.locator("[data-route-save]").click)
        check(any(r["key"]==target["key"] and r["enabled"] and r["parents"]==[asin]
                  for r in saved["items"]),"company_assignment")
        dlg.wait_for(state="detached")

    def verify(self,browser):
        ctx=browser.new_context(viewport={"width":1280,"height":1020},locale="zh-CN",
             timezone_id="America/Los_Angeles",service_workers="block")
        try:
            ctx.route("**/*",self.allow)
            self.page=ctx.new_page()
            self.page.set_default_timeout(12000)
            self.page.on("response",self.response)
            self.page.on("pageerror",lambda _:self.issues.update(["script_error"]))
            for fn in (self.sign_in,self.guards,lambda:self.toggle(True),self.test_dialog,self.history,self.company):
                self.stage=fn.__name__ if fn.__name__!="<lambda>" else "enable"
                fn()
                self.checks[self.stage]=True
        finally:
            ctx.close()


def run(env,url):
    import m2_fixture
    review=ReviewM2(env,url)
    m2_fixture.reset(env)
    try:
        with sync_playwright() as pw:
            engine=Path(pw.chromium.executable_path)
            if not engine.is_file():
                engine=Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
            browser=pw.chromium.launch(executable_path=str(engine),headless=True,
                args=["--disable-background-networking","--no-proxy-server"])
            try:
                review.verify(browser)
            finally:
                browser.close()
    except Exception as exc:
        tag=str(exc) if isinstance(exc,AssertionError) and re.fullmatch("[a-z0-9_]{1,50}",str(exc)) else type(exc).__name__
        review.issues[review.stage+"_"+tag]+=1
    finally:
        m2_fixture.reset(env)
    return dict(passed=not review.issues and not review.blocked and len(review.checks)==6 and
                review.attempts["test"]==1 and review.attempts["channel"]==3 and review.attempts["routes"]==1,
                regression=review.regression,
                checks=review.checks,issues=dict(review.issues),blocked=dict(review.blocked),layouts=review.snaps,
                screens=[s["file"] for s in review.snaps],network=dict(review.seen),revisions=review.revisions)
