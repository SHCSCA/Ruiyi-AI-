"""Core keyword acceptance through the real synthetic loopback app. No supplier traffic."""
from collections import Counter
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from screens import Review, check

PT = ZoneInfo("America/Los_Angeles")
VIEWS = [(1280,1040,"light"),(1280,1040,"dark"),(820,1110,"dark"),(390,880,"light")]
PARENT = "dialog.parent-keywords[open]"
CHILD = "dialog.keywords[open]"
MATRIX = "/workbench-next#matrix"
DAYS = [
    ("ranked", "P2-7", "P3-5", 55, 5),
    ("ranked", "P2-20", "该渠道暂无数据", 68, None),
    ("unobserved", "排名待核实", "排名待核实", None, None),
    ("failed", "查询失败", "查询失败", None, None),
    ("not_queried", "尚未查询", "尚未查询", None, None),
]

# Inspect the actual painted organic series, not test-generated points or chart internals.
# Seven days span the plot. Day -5 and day -1 have ranks; days -4 through -2 do not.
# The middle band excludes the axis, adjacent point radii and labels on every viewport.
PIXELS = """canvas=>{
  const {width:w,height:h}=canvas
  const rgb=matchMedia('(prefers-color-scheme: dark)').matches?[94,234,212]:[13,148,136]
  const pixels=canvas.getContext('2d').getImageData(0,0,w,h).data
  const bands=[0,0,0]
  for(let i=0;i<pixels.length;i+=4){
    if(pixels[i+3]<115 || Math.abs(pixels[i]-rgb[0])>8 ||
      Math.abs(pixels[i+1]-rgb[1])>8 || Math.abs(pixels[i+2]-rgb[2])>8) continue
    const x=(i/4%w)/w
    bands[x<.39?0:x>.65?2:1]++
  }
  return {width:w,height:h,left:bands[0],gap:bands[1],right:bands[2]}
}"""

GEOMETRY = """dialog=>{
  const elements=[dialog,...dialog.querySelectorAll(
    '.sheet-body,.kb-table,.rank-times,.compare,.keyword-history,.history-body,.graph,.records,.records .table-wrap'
  )].filter(el=>el.clientWidth>0)
  const rect=dialog.getBoundingClientRect()
  return {
    overflow:Math.max(0,...elements.map(el=>el.scrollWidth-el.clientWidth)),
    checked:elements.length,
    inside:rect.left>=-1 && rect.right<=innerWidth+1 && rect.top>=-1 && rect.bottom<=innerHeight+1
  }
}"""


class Tour(Review):
    def __init__(self,env,url):
        # The inherited M1 constructor additionally requires an unrelated budget alert.
        target=urlsplit(url)
        check(target.scheme=="http" and target.hostname in ("127.0.0.1","localhost","::1")
              and target.port and target.port>=1024 and target.path in ("","/")
              and not (target.query or target.fragment or target.username or target.password),"loopback_required")
        owner=conninfo_to_dict(env.owner)
        check(owner.get("host") in ("127.0.0.1","localhost","::1") and owner.get("dbname")=="test_m1"
              and not owner.get("service") and not owner.get("hostaddr")
              and owner.get("port","").isdigit() and int(owner["port"]) not in (5432,55471),"isolated_db_required")
        self.env=env
        self.url=url.rstrip("/")
        self.out=Path(env.out)
        check(self.out.resolve(strict=True)==self.out and self.out.is_dir()
              and not self.out.is_relative_to(Path(__file__).resolve().parents[2])
              and not any(self.out.glob("x11-*.png")),"fresh_evidence_directory_required")
        self.parent=sorted(env.families)[0]
        self.child=env.target_child
        self.term=env.target_word
        self.day=date.fromisoformat(str(env.day))
        self.today=str(env.today)
        check(self.child==sorted(env.families[self.parent])[0] and len(env.families)==4
              and sum(map(len,env.families.values()))==28,"synthetic_scope")
        check(self.day==date(2026,12,29) and self.today=="2026-12-30"
              and self.term=="centerset bathroom faucet","synthetic_example")
        self.snaps=[]
        self.checks={}
        self.blocked=Counter()
        self.issues=Counter()
        self.attempts=Counter()
        self.stage="entry"

    def allow(self,route):
        request=route.request
        u=urlsplit(request.url)
        if request.method=="POST":
            if u.query or request.headers.get("origin")!=self.url:
                self.blocked["unexpected_origin_or_query"]+=1
                return route.abort()
            if u.path=="/api/v2/auth/login" and (self.stage!="login" or self.attempts["login"]):
                self.blocked["repeat_login"]+=1
                return route.abort()
            if u.path=="/api/v2/alerts/markers":
                body=request.post_data_json
                if not (isinstance(body,dict) and body.get("view") in ("overview","matrix")
                        and body.keys()<={"view","keys","start_date","end_date","release_id","category"}
                        and isinstance(body.get("keys"),list) and len(body["keys"])<=50):
                    self.blocked["unexpected_marker"]+=1
                    return route.abort()
        return super().allow(route)

    def response(self,r):
        path=urlsplit(r.url).path
        if path.endswith("/core-keywords"):
            self.attempts["family_read" if "/parents/" in path else "child_read"]+=1
        super().response(r)

    def login_admin(self,accounts):
        self.stage="login"
        p=self.page
        p.goto(self.url+"/login")
        p.locator("#login-user").fill("admin")
        p.locator("#login-password").fill(accounts["admin"])
        with p.expect_response(lambda r:urlsplit(r.url).path=="/api/v2/auth/login") as reply:
            p.locator(".login-card button[type=submit]").click()
        check(reply.value.status==200,"login_failed")
        p.wait_for_url(re.compile(r"/workbench-next(?:#.*)?$"))
        p.locator('.sidebar a[href="#matrix"]').wait_for()
        self.stage="matrix"

    def capture(self,dialog,name):
        self.stage=name
        p=self.page
        p.evaluate("()=>document.fonts.ready.then(()=>true)")
        self.snap("x11-"+self.mode+"-"+name)
        shot=self.snaps[-1]
        shot["viewport"]=p.viewport_size
        shot["sheet"]=dialog.evaluate(GEOMETRY)
        check((p.viewport_size["width"],shot["dark"],shot["reduced"])==self.media,"media_mismatch")
        check(shot["dialogs"]==1 and shot["sheet"]["inside"] and shot["sheet"]["overflow"]==0,
              "rank_sheet_overflow")
        check("每 4 小时批量更新" not in dialog.inner_text(),"misleading_refresh_copy")

    def open_sheet(self,kind):
        self.stage="open_"+kind
        parent=kind=="parent"
        asin=self.parent if parent else self.child
        selector=PARENT if parent else CHILD
        path="/api/v2/products/"+("parents/" if parent else "")+asin+"/core-keywords"
        p=self.page
        button=p.locator('tr[data-asin="'+asin+'"] button[data-core-words]')
        expect(button).to_be_enabled()
        with p.expect_response(lambda r:urlsplit(r.url).path==path and r.request.method=="GET") as reply:
            button.press("Enter")
        check(reply.value.status==200,"keyword_read_failed")
        doc=reply.value.json()
        check(doc["parent_asin" if parent else "asin"]==asin and doc["through"]==str(self.day)
              and doc["next_day"]==self.today,"wrong_report_dates")
        dialog=p.locator(selector)
        expect(dialog.locator("[data-rank-period]")).to_have_text(
            "按美西已结日更新 · 截至 "+str(self.day)+"（"+self.today+" 进行中）")
        word,=[v for v in doc["items"] if v["term"]==self.term]
        term=dialog.locator('button[data-keyword="'+self.term+'"]')
        expect(term).to_be_visible()
        self.times(term.locator("xpath=ancestor::tr[1]"),word)
        return dialog,term,word

    def times(self,row,data):
        query=data["last_query_at"]
        day=data["last_ranked_day"]
        check(bool(query and day) and day==str(self.day),"missing_word_times")
        clock=datetime.fromisoformat(query)
        check(clock.tzinfo is not None,"query_timezone")
        qt=row.locator("[data-last-query]")
        rt=row.locator("[data-last-ranked]")
        expect(qt).to_be_visible()
        expect(rt).to_be_visible()
        expect(qt).to_have_attribute("data-last-query",query)
        expect(qt).to_contain_text(clock.astimezone(PT).strftime("美西 %m/%d %H:%M:%S"))
        expect(rt).to_have_text(day)
        expect(rt).to_have_attribute("data-last-ranked",day)

    def family(self):
        dialog,term,word=self.open_sheet("parent")
        term.press("Enter")
        variant,=[v for v in word["children"] if v["child_asin"]==self.child]
        child=dialog.locator('.compare tr[data-child="'+self.child+'"]')
        self.times(child,variant)
        expect(child.locator('[data-channel="organic"] .rank-badge')).to_have_text("P2-7")
        expect(child.locator('[data-channel="advertising"] .rank-badge')).to_have_text("P3-5")
        child.scroll_into_view_if_needed()
        self.capture(dialog,"family")
        child.get_by_role("button",name="查看历史",exact=True).press("Enter")
        self.times(dialog.locator(".variant-times"),variant)
        history=dialog.locator(".keyword-history")
        expect(history.locator("tr[data-rank-day]")).to_have_count(7)
        history.evaluate("e=>e.scrollIntoView({block:'center',behavior:'instant'})")
        self.capture(dialog,"family-history")
        self.dismiss(dialog)
        return variant

    def dismiss(self,dialog):
        self.page.keyboard.press("Escape")
        dialog.wait_for(state="detached")

    def check_days(self,history,word):
        rows={row["day"]:row for row in word["history"]}
        check(len(rows)==len(word["history"])==30 and word["latest"]["day"]==str(self.day),
              "history_coverage")
        for i,(state,organic,ad,natural_rank,paid_rank) in enumerate(DAYS):
            day=str(self.day-timedelta(days=i))
            row=history.locator('tr[data-rank-day="'+day+'"]')
            expect(row).to_have_attribute("data-rank-status",state)
            check(rows[day]["status"]==state,"api_day_status")
            for key,text,value in (("organic",organic,natural_rank),("advertising",ad,paid_rank)):
                cell=row.locator('[data-channel="'+key+'"]')
                badge=cell.locator(".rank-badge")
                expect(badge).to_have_text(text)
                check(rows[day][key]==value and cell.get_attribute("data-total-rank")==
                      (str(value) if value else None),"rank_channel_value")
                if value:
                    expect(badge).to_have_attribute("title",re.compile("总第 "+str(value)+" 名"))
        earlier=history.locator('tr[data-rank-day="2026-12-24"] [data-channel="organic"]')
        expect(earlier).to_have_attribute("data-total-rank","8")
        expect(earlier.locator(".rank-badge")).to_have_text("P1-8")
        check("已确认未上榜" not in history.inner_text(),"negative_invented_for_missing_observation")

    def graph(self,history):
        p=self.page
        self.stage="chart"
        plot=history.locator("canvas")
        self.page.mouse.move(2,2)
        plot.focus()
        p.wait_for_timeout(380)
        expect(plot).to_have_attribute("aria-describedby",history.locator(".table-wrap").get_attribute("id"))
        pixels=plot.evaluate(PIXELS)
        check(pixels["width"]>100 and pixels["height"]>60 and pixels["left"]>0 and
              pixels["right"]>0 and pixels["gap"]==0,"missing_real_chart_gap")
        reading=history.locator(".reading")
        expect(reading).to_have_attribute("data-preview-day",str(self.day))
        for i,(state,organic,ad,_,_) in enumerate(DAYS[1:],1):
            plot.press("ArrowLeft")
            expect(reading).to_have_attribute("data-preview-day",str(self.day-timedelta(days=i)))
            expect(reading).to_contain_text("自然 "+organic)
            expect(reading).to_contain_text("广告 "+ad)
        for _ in DAYS[1:]:
            plot.press("ArrowRight")
        expect(reading).to_have_attribute("data-preview-day",str(self.day))
        return pixels

    def child_sheet(self,variant):
        dialog,term,word=self.open_sheet("child")
        check(variant["last_query_at"]==word["last_query_at"] and
              variant["last_ranked_day"]==word["last_ranked_day"],"family_child_disagree")
        term.scroll_into_view_if_needed()
        self.capture(dialog,"child")
        term.press("Enter")
        history=dialog.locator(".keyword-history")
        expect(history.locator("tr[data-rank-day]")).to_have_count(7)
        self.check_days(history,word)
        history.evaluate("e=>e.scrollIntoView({block:'center',behavior:'instant'})")
        pixels=self.graph(history)
        self.capture(dialog,"history")
        records=history.locator(".records .table-wrap")
        gap=records.locator('tr[data-rank-day="2026-12-26"]')
        gap.evaluate("e=>e.scrollIntoView({block:'center',behavior:'instant'})")
        self.capture(dialog,"gap")
        history.get_by_role("button",name="30 天",exact=True).click()
        expect(records.locator("tr[data-rank-day]")).to_have_count(30)
        history.get_by_role("button",name="近 7 天",exact=True).click()
        expect(records.locator("tr[data-rank-day]")).to_have_count(7)
        self.dismiss(dialog)
        return dict(query_at=word["last_query_at"],ranked_day=word["last_ranked_day"],
                    chart=pixels,keyboard_days=len(DAYS),statuses=[r[0] for r in DAYS])

    def verify(self,width,height,theme):
        p=self.page
        self.mode=f"{width}-{theme}"
        self.stage="matrix"
        reduced=width==820
        self.media=width,theme=="dark",reduced
        p.set_viewport_size(dict(width=width,height=height))
        p.emulate_media(color_scheme=theme,reduced_motion="reduce" if reduced else "no-preference")
        p.goto("about:blank")
        p.goto(self.url+MATRIX)
        row=p.locator('tr.parent[data-asin="'+self.parent+'"]')
        expect(row.locator("button[data-core-words]")).to_be_enabled()
        variant=self.family()
        expand=row.locator("button.expand")
        if expand.get_attribute("aria-expanded")!="true":
            expand.press("Enter")
        expect(expand).to_have_attribute("aria-expanded","true")
        child=p.locator('tr[data-asin="'+self.child+'"]:not([aria-hidden=true])')
        expect(child.locator("button[data-core-words]")).to_be_visible()
        return self.child_sheet(variant)

    def tour(self,browser):
        ctx=browser.new_context(viewport={"width":1280,"height":1040},locale="zh-CN",
               timezone_id="America/Los_Angeles",service_workers="block",device_scale_factor=1)
        ctx.route("**/*",self.allow)
        self.page=ctx.new_page()
        self.page.set_default_timeout(12000)
        self.page.on("response",self.response)
        self.page.on("pageerror",lambda _:self.issues.update(["script_error"]))
        try:
            self.login_admin(self.env.accounts)
            for w,h,t in VIEWS:
                mode=f"{w}-{t}"
                try:
                    self.checks[mode]=dict(passed=True,**self.verify(w,h,t))
                except Exception as exc:
                    import traceback
                    frames=traceback.extract_tb(exc.__traceback__)
                    reason=str(exc) if isinstance(exc,AssertionError) else ""
                    self.checks[mode]=dict(passed=False,stage=self.stage,error=type(exc).__name__,
                        source_lines=[f.lineno for f in frames if Path(f.filename).name=="x11_screens.py"],
                        reason=reason if re.fullmatch("[a-z_0-9]{1,75}",reason) else "")
        finally:
            ctx.close()


def run(env,url):
    review=Tour(env,url)
    with sync_playwright() as pw:
        binary=Path(pw.chromium.executable_path)
        if not binary.is_file():
            binary=Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
        browser=pw.chromium.launch(executable_path=str(binary),headless=True,
            args=["--no-proxy-server","--disable-background-networking"])
        try:
            review.tour(browser)
        finally:
            browser.close()
    return dict(passed=len(review.checks)==4 and all(x["passed"] for x in review.checks.values())
                and len(review.snaps)==20 and not review.blocked and not review.issues
                and review.attempts["login"]==1 and review.attempts["family_read"]==4
                and review.attempts["child_read"]==4,
                checks=review.checks,screenshots=review.snaps,issues=dict(review.issues),
                network=dict(review.attempts),blocked=dict(review.blocked))
