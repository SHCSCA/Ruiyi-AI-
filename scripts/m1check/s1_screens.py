"""One Playwright tour. Real local login/read endpoints. Never replay a request against a service."""
from pathlib import Path
import json
import os
import re

from playwright.sync_api import sync_playwright, expect
from screens import Review, frame_stats, check
from s1_fixture import CID, HISTORY, RISE, DROP

VIEWS=[(1280,1040,"light"),(1280,1040,"dark"),(1540,1120,"light"),
       (820,1110,"dark"),(390,880,"light")]
ROWS='.center table[aria-label="异常预警"] tbody tr[data-cause]'
PANEL='.sheet .timeline-panel'
DRAWER='.alert-detail .budget-evidence'
FRAMES="""()=>{const times=[];window.frameSample=times;requestAnimationFrame(function tick(at){
    times.push(at);if(times.length<75&&performance.now()-times[0]<900)requestAnimationFrame(tick)})}"""


class Tour(Review):
    def login_admin(self):
        p=self.page
        p.goto(self.center)
        p.locator("#login-user").fill("admin")
        p.locator("#login-password").fill(self.env.accounts["admin"])
        p.locator("form button[type=submit]").click()
        p.locator("#only-rising").wait_for()
        expect(p.locator(ROWS)).to_have_count(6)

    def capture(self,name):
        p=self.page
        self.stage=name
        p.evaluate("()=>document.fonts.ready.then(()=>true)")
        self.snap("s1-"+self.mode+"-"+name)
        last=self.snaps[-1]
        last["x_overflows"]=p.evaluate("""()=>[...document.querySelectorAll(
               '.budget-evidence,.obs-card,.verdict-box,.timeline-panel,.ctrl-banner,.tl-card,.budget-tools'
             )].filter(x=>x.clientWidth&&x.scrollWidth>x.clientWidth+2).map(x=>x.classList[0])""")
        check(not last["x_overflows"],"s1_content_overflow")
        last["viewport"]=p.viewport_size
        check((last["viewport"]["width"],last["dark"],last["reduced"])==self.layout_mode,"viewport_media")
        check(0<last["width"]<=self.layout_mode[0],"client_width")

    def select(self,selector,count):
        p=self.page
        btn=p.locator(selector)
        btn.focus()
        btn.press("Enter")
        expect(p.locator(ROWS)).to_have_count(count)
        expect(p.locator('.center .report')).to_have_attribute("aria-busy","false")

    def list_checks(self):
        p=self.page
        rows=p.locator(ROWS)
        expect(rows).to_have_count(6)
        expect(p.locator("#sort-smart")).to_have_attribute("aria-pressed","true")
        expect(rows.nth(0).locator(".spend-delta")).to_contain_text("+$1.86")
        expect(rows.nth(1).locator(".spend-delta")).to_contain_text("+$1.55")
        expect(rows.nth(2)).to_have_attribute("data-cause","budget_drop")
        expect(p.locator("#only-rising")).to_contain_text("（2）")
        p.evaluate("window.scrollTo(0,0)")
        if self.layout_mode[0]==390:
            p.locator(".center .budget-tools").evaluate("el=>el.scrollIntoView({block:'center'})")
        self.capture("priority")
        self.select("#sort-level",6)
        expect(rows.nth(0)).not_to_have_attribute("data-cause","spend_rising")
        self.select("#sort-smart",6)
        expect(rows.nth(0)).to_have_attribute("data-cause","spend_rising")
        self.select("#only-rising",2)
        expect(p.locator("#only-rising")).to_have_attribute("aria-pressed","true")
        expect(p.locator(ROWS+'[data-cause=spend_rising]')).to_have_count(2)
        self.capture("rising")
        self.select("#only-rising",6)
        expect(rows.nth(2)).to_have_attribute("data-cause","budget_drop")

    def drawer(self,key):
        p=self.page
        row=p.locator(ROWS).nth(2 if key==DROP else 0)
        opener=row.get_by_role("button",name=re.compile("核查"))
        opener.scroll_into_view_if_needed()
        p.evaluate(FRAMES)
        opener.press("Enter")
        stage=p.locator(DRAWER)
        expect(stage).to_have_attribute("data-cause","budget_drop" if key==DROP else "spend_rising")
        expect(stage.locator(".obs-card")).to_have_count(2)
        expect(stage.locator(".obs-card.latest")).to_contain_text("283.0%" if key==DROP else "111.6%")
        expect(stage.locator(".schedule-note")).to_contain_text("无法预判")
        if key==DROP:
            expect(stage.locator(".mid-item.highlight")).to_have_count(1)
            expect(stage.locator(".mid-item.highlight")).to_contain_text("网页手动")
            expect(stage.locator(".mid-item .verify-strip.warn")).to_contain_text("11 小时 35 分钟")
        else:
            expect(stage).to_contain_text("+$1.86")
        expect(p.locator(".alert-detail .bars button")).to_have_count(30)
        expect(p.locator(".alert-detail details")).to_have_count(1)
        self.capture("drop" if key==DROP else "growth")
        self.snaps[-1]["motion"]=frame_stats(p.evaluate("()=>window.frameSample"))
        if self.layout_mode[0] in (390,820):
            stage.locator(".schedule-note").scroll_into_view_if_needed()
            self.capture("drop-changes" if key==DROP else "growth-changes")
        if key==DROP:
            p.locator(".alert-detail summary").click()
            expect(p.locator(".alert-detail details")).to_have_attribute("open","")
            p.keyboard.press("Escape")
            p.locator(".alert-detail").wait_for(state="detached")
        else:
            p.locator(".alert-detail .visit").click()
            p.wait_for_url(self.url+"/workbench-next#ads")
            expect(p.locator(PANEL+" .ctrl-stat")).to_have_count(3)
            expect(p.locator("#drawer-title")).to_have_attribute("title",re.compile(CID[RISE]))
            expect(p.locator(".alert-detail")).to_have_count(0)
            self.capture("linked")
            p.keyboard.press("Escape")
            p.locator(".sheet .timeline-panel").wait_for(state="detached")

    def measure_pager(self,panel):
        self.stage="conflict-detail"
        receipt=self.out/("s1-"+self.mode+"-pager.json")
        geometry={"mode":self.mode,"stable":False,"passed":False}
        try:
            pager=panel.locator(".pager")
            pager.scroll_into_view_if_needed()
            geometry.update(pager.evaluate("""async p=>{
              const main=p.closest('.sheet > main')
              const panel=p.closest('.timeline-panel')
              const rect=el=>{
                const {left,top,right,bottom,width,height}=el.getBoundingClientRect()
                return {left,top,right,bottom,width,height}
              }
              const box=s=>rect(p.querySelector(s))
              const sample=()=>({
                viewport:{width:innerWidth,height:innerHeight,device_scale:devicePixelRatio},
                scroll:{top:main.scrollTop,height:main.scrollHeight,client:main.clientHeight},
                main:rect(main),panel:rect(panel),pager:rect(p),
                pager_width:{scroll:p.scrollWidth,client:p.clientWidth},
                sizes:box(':scope>.toolbar'),
                controls:[':scope>button:first-of-type',':scope>span:last-of-type',
                          ':scope>button:last-of-type'].map(box)
              })
              await document.fonts.ready
              const before=sample()
              // The drawer owns the scrollport. Measure the actual end of its content.
              main.scrollTo({top:main.scrollHeight,behavior:'instant'})
              let previous='',same=0,frames=0,current
              while(frames<120 && same<4){
                await new Promise(resolve=>requestAnimationFrame(resolve))
                frames++
                current=sample()
                const key=JSON.stringify(current)
                same=key===previous?same+1:0
                previous=key
              }
              const {controls,sizes}=current
              const centers=controls.map(b=>b.top+b.height/2)
              const bottom=Math.max(...controls.map(b=>b.bottom))
              return {...current,before,frames,stable:same>=4,centers,
                 bottom_gap:Math.min(innerHeight,current.main.bottom)-bottom,
                 spread:Math.max(...centers)-Math.min(...centers),
                 below_sizes:sizes.bottom<=Math.min(...controls.map(b=>b.top)),
                 within_view:controls.every(b=>b.left>=0&&b.right<=innerWidth&&b.top>=0&&b.bottom<=innerHeight),
                 within_pager:p.scrollWidth<=p.clientWidth+1,
                 ordered:controls.every((b,i)=>!i||b.left>=controls[i-1].right)}
            }"""))
            geometry["passed"]=geometry["stable"] and geometry["spread"]<=1 and all(
                geometry[k] for k in ("below_sizes","within_view","within_pager","ordered"))
        except Exception as exc:
            geometry["measurement_error"]=type(exc).__name__
            raise
        finally:
            with receipt.open("x",encoding="utf8") as stream:
                json.dump(geometry,stream,ensure_ascii=False,indent=2,allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
        check(geometry["stable"],"unstable_timeline_pager")
        check(geometry["spread"]<=1 and all(geometry[k] for k in
              ("below_sizes","within_view","within_pager","ordered")),"split_timeline_pager")
        return geometry

    def history(self):
        p=self.page
        p.goto("about:blank")
        p.goto(self.url+"/workbench-next#ads")
        preset=p.get_by_role("button",name="近30天",exact=True).first
        if preset.get_attribute("aria-pressed")!="true":
            with p.expect_response(lambda r:"/api/v2/ads/campaigns?" in r.url and r.status==200):
                preset.click()
        expect(preset).to_have_attribute("aria-pressed","true")
        p.locator(f'tr[data-campaign-id="{CID[HISTORY]}"] button[data-timeline]').click()
        panel=p.locator(PANEL)
        expect(panel.locator(".ctrl-stat")).to_have_count(3)
        expect(panel.locator(".ctrl-banner")).to_contain_text("$1.00")
        expect(panel.locator(".ctrl-banner")).to_contain_text("7 小时 29 分钟")
        expect(panel.locator("li.conflict")).to_have_count(1)
        self.capture("timeline")
        p.locator("#only-conflict").press("Enter")
        expect(panel.locator("ol.timeline li")).to_have_count(1)
        expect(p.locator("#only-conflict")).to_have_attribute("aria-pressed","true")
        expect(panel.locator("li.conflict")).to_contain_text("同字段被覆盖")
        expect(panel.locator("li.conflict .verify-strip.warn")).to_contain_text("7 小时 29 分钟")
        expect(panel.locator("li.conflict .tl-note")).to_contain_text("16 条")
        self.capture("conflict")
        if self.layout_mode[0] in (390,820):
            panel.locator("li.conflict .tl-note").scroll_into_view_if_needed()
            if self.layout_mode[0]==390:
                geometry=self.measure_pager(panel)
            self.capture("conflict-detail")
            if self.layout_mode[0]==390:
                self.snaps[-1]["pager"]=geometry
        p.keyboard.press("Escape")
        panel.wait_for(state="detached")

    def verify(self,width,height,theme):
        p=self.page
        self.mode=f"{width}-{theme}"
        reduced=width==820
        self.layout_mode=(width,theme=="dark",reduced)
        p.set_viewport_size(dict(width=width,height=height))
        p.emulate_media(color_scheme=theme,reduced_motion="reduce" if reduced else "no-preference")
        p.goto("about:blank")
        p.goto(self.center)
        self.stage="initial"
        p.locator("#only-rising").wait_for()
        self.list_checks()
        self.drawer(DROP)
        self.drawer(RISE)
        self.history()
        return dict(screen=self.mode,sort=True,rising=2,drawer=True,deep_link=True,
                    conflict_duration="7:29:13",keyboard=True)

    def tour(self,browser):
        ctx=browser.new_context(viewport={"width":1280,"height":1040},locale="zh-CN",
                color_scheme="light",timezone_id="America/Los_Angeles",service_workers="block")
        ctx.route("**/*",self.allow)
        p=self.page=ctx.new_page()
        p.set_default_timeout(10500)
        expect.set_options(timeout=9500)
        p.on("response",self.response)
        p.on("pageerror",lambda _:self.issues.update(["script_error"]))
        try:
            self.login_admin()
            for w,h,t in VIEWS:
                key=f"{w}-{t}"
                try:
                    self.checks[key]=dict(passed=True,**self.verify(w,h,t))
                except Exception as exc:
                    import traceback
                    trace=traceback.extract_tb(exc.__traceback__)
                    self.checks[key]=dict(passed=False,stage=self.stage,error=type(exc).__name__,
                            source_lines=[f.lineno for f in trace if Path(f.filename).name=="s1_screens.py"],
                            reason=str(exc).splitlines()[0][:120] if isinstance(exc,AssertionError) else "")
                    if not p.locator('input[type=password]:visible').count():
                        p.screenshot(path=str(self.out/f"s1-incomplete-{key}.png"),timeout=6000)
        finally:
            ctx.close()


def run(env,url):
    review=Tour(env,url)
    with sync_playwright() as pw:
        binary=Path(pw.chromium.executable_path)
        if not binary.is_file():
            binary=Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
        browser=pw.chromium.launch(executable_path=str(binary),headless=True,
                    args=["--disable-background-networking","--no-proxy-server"])
        try:
            review.tour(browser)
        finally:
            browser.close()
    return dict(passed=all(x["passed"] for x in review.checks.values()) and len(review.snaps)==41 and
                not review.blocked and not review.issues,checks=review.checks,screenshots=review.snaps,
                issues=dict(review.issues),network=dict(review.attempts),blocked=dict(review.blocked))
