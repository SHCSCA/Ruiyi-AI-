"""M2 acceptance profile. Preserve every M1 source, workflow, rollback and audit check."""
from pathlib import Path, PurePosixPath
import os
import re

from promote import need
from m1_certificate import regular
from m1_version import M2_FILES, M2_INITIAL, M2_BASE, binding
from m11_certificate import (BASE, BRANCH, COMMANDS, INDEX, M2, PRIOR, PRIOR_COMMIT, RECEIPTS, STEPS, TAG,
                             capture, collector, configuration, current, digest, dist_hashes, evidence,
                             lineage, read, review, save, seal, stage_evidence)
import m11_certificate as common

need(M2 and INDEX=="m2-certificate.json" and (TAG!=M2_INITIAL or BASE==M2_BASE),
     "wrong M2 acceptance checkout")
ROLLBACK_IMAGE=binding(TAG)["prior_lane"].removeprefix("ruiyi-")+"-rollback"


def rollback_browser(env,url):
    """Run only against the isolated W18 rollback server with the M1 extension enabled."""
    from playwright.sync_api import sync_playwright
    from screens import Review
    review=Review(env,url)
    with sync_playwright() as pw:
        binary=Path(pw.chromium.executable_path)
        if not binary.is_file():
            binary=Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1223/chrome-win64/chrome.exe"
        browser=pw.chromium.launch(executable_path=str(binary),headless=True,
            args=["--disable-background-networking","--no-proxy-server"])
        try:
            ctx=browser.new_context(viewport={"width":1540,"height":960},locale="zh-CN",
                timezone_id="America/Los_Angeles",color_scheme="light",service_workers="block")
            ctx.route("**/*",review.allow)
            p=review.page=ctx.new_page()
            p.set_default_timeout(15000)
            p.on("response",review.response)
            p.on("pageerror",lambda _:review.issues.update(["script_error"]))
            need(review.login()["restored"],"W18 budget route")
            bars=p.locator(".alert-detail .bars button").count()
            need(bars==30,"W18 detail history")
            review.list_page()
            review.snap(ROLLBACK_IMAGE)
            p.goto(review.url+"/admin/audit#alert-rules")
            p.locator("#alert-rules article").first.wait_for()
            legacy="通知通道与发送台账" not in p.locator("body").inner_text()
            need(p.locator("#alert-rules article").count()>=6 and legacy==(TAG==M2_INITIAL),"prior tabs")
            ctx.close()
        finally:
            browser.close()
    need(not review.blocked and not review.issues and review.attempts["login"]==1,"W18 browser issues")
    return dict(passed=True,detail_bars=bars,legacy_only=legacy,file=review.snaps[0]["file"])


def verify_results(out,result):
    schema=result["m2_db"]
    need(schema["passed"] is True and schema["alert_tables"]==schema["forced_rls"]==19
         and schema["diagnostic_rls"] is True and schema["functions"]==3
         and schema["acl"] is True and schema["sender_legacy"]==0,"M2 role or table evidence")
    for limit,key in ((16,"notify_bytes"),(4,"diag_bytes")):
        need(0<schema[key]<=limit*2**20,"M2 storage evidence")
    delivery=result["m2_delivery"]
    need(delivery["passed"] is True and delivery["crash_points"]==7
         and delivery["competitors"]==list(range(2,9)) and delivery["operators"]==50
         and delivery["scope_errors"]==delivery["unknown_retries"]==0,"M2 concurrency or uncertainty evidence")
    for key in ("scope-4","scope-520"):
        load=result[key]
        need(0<load["notify_bytes"]<=16*2**20 and load["notify_jobs"]>0
             and load["notify_events"]>0 and load["notify_acl_errors"]==0,"M2 load or authorization evidence")
    ui=result["m2_ui"]
    old=result["rollback"]["browser"]
    need(old["passed"] is True and old["detail_bars"]==30 and old["legacy_only"] is (TAG==M2_INITIAL)
         and old["file"]==ROLLBACK_IMAGE+".png","prior browser rollback evidence")
    shots=ui["screens"]
    required={"m2-"+state+"-"+layout+".png" for state in ("off","self","test","ledger","company")
              for layout in ("1280-light","1280-dark","1540-light","820-dark","390-light")}
    need(ui["passed"] is True and isinstance(shots,list) and len(set(shots))==len(shots)
         and required<=set(shots) and not ui["issues"] and not ui["blocked"]
         and {s["file"] for s in ui["layouts"]}==set(shots)
         and all(s["overflow"]==0 and s["dialogs"]<=1 for s in ui["layouts"]),
         "M2 notification screenshots")
    files=set(shots)|{old["file"]}
    for name in files:
        need(regular(PurePosixPath(name)) and PurePosixPath(name).as_posix()==name
             and name.endswith(".png") and (out/name).read_bytes()[:8]==b"\x89PNG\r\n\x1a\n","M2 screenshot path")
    log=(out/"deploy.log").read_text("utf8")
    need(re.search(r"Ran [1-9][0-9]* tests? in ",log) and log.rstrip().endswith("OK"),
         "M2 deployment test results")
    return files


def accepted(p):
    names,proof=common.accepted(p)
    if TAG==M2_INITIAL:
        required={n if n.startswith("deploy/") else "pilot/"+n for n in M2_FILES}
        need(required<=set(names) and "deploy/alerts/stop.sh" in names,"M2 candidate bundle scope")
    return names,dict(proof,delivery="OFF")

