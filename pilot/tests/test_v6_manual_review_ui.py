"""Self-contained browser checks. No real server, cookies, account or write."""
from copy import deepcopy
import csv
import io
from pathlib import Path
import os
import unittest

import v6_focus as focus
from v6_focus_schema import COLUMNS

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright=None


ROOT=Path(__file__).resolve().parents[1]/"static"/"v6"
SHOP="GOTONOVO-US"
PARENT=next(iter(focus.PAIRS))
CHILD=sorted(focus.members(PARENT))[0]
OTHER=next(c for c in sorted(focus.CHILDREN) if c not in focus.members(PARENT))
BASE=focus.MIN_RELEASE+10
JOB="a"*64
TOKEN="d"*64
ORIGIN="https://workbench.invalid"
URL=ORIGIN+"/api/v2/product-review"
TODAY="2026-12-21"
LAST="2026-12-20"


@unittest.skipIf(sync_playwright is None,"requires Playwright")
class ReviewUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw=sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        executable=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
        try:
            cls.browser=pw.chromium.launch(headless=True,executable_path=executable)
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                raise unittest.SkipTest("requires local Chromium")
            raise
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page=p=self.browser.new_page(viewport={"width":1280,"height":780},locale="zh-CN",
                                          timezone_id="Asia/Shanghai",service_workers="block")
        self.addCleanup(p.close)
        p.set_default_timeout(4000)
        self.errors=[]
        p.on("pageerror",lambda exc:self.errors.append(str(exc)))
        self.calls=[]
        self.status=200
        self.response=None
        p.route("**/*",self.route)
        p.goto(ORIGIN+"/workbench")
        p.add_style_tag(path=ROOT/"manual-review.css")
        p.evaluate("""config=>{
          window.context=config.ctx;
          window.PilotV5={releaseContext:()=>window.context};
          window.RuiyiFocus=config.scope;
        }""",dict(ctx=dict(role="admin",release_id=BASE,store_id=SHOP,stage="preview",server_today=TODAY,
                 last_closed=LAST,operating_window=dict(start_date="2025-12-16",end_date=TODAY)),
                scope=dict(enabled=True,release_kind="focus",parents=list(focus.PAIRS),
                    children=sorted(focus.CHILDREN),pairs={k:sorted(v) for k,v in focus.PAIRS.items()})))
        p.add_script_tag(path=ROOT/"manual-review.js")
        self.opts=dict(release_id=BASE,parent_asin=PARENT,child_asin=None,start_date="2026-12-01",end_date="2026-12-12")

    def tearDown(self):
        self.assertEqual(self.errors,[])

    def route(self,route):
        req=route.request
        if req.url==ORIGIN+"/workbench":
            return route.fulfill(content_type="text/html",body="<html><body></body></html>")
        if not req.url.startswith(URL):
            self.errors.append("unexpected external request")
            return route.abort()
        self.calls.append((req.method,req.url[len(URL):],req.post_data_json if req.post_data else None))
        route.fulfill(status=self.status,json=self.response)

    def open(self,**overrides):
        return self.page.evaluate("o=>window.PilotManualReview.open(o)",{**self.opts,**overrides})

    def node(self,key):
        return self.page.locator('[data-mr="'+key+'"]')

    def text(self):
        return self.page.locator(".mr-dialog").inner_text()

    def reply(self,state="preview",**changes):
        first,last=self.opts["start_date"],self.opts["end_date"]
        complete=state in ("preview","confirmed","applied","unchanged")
        job=dict(job_id=JOB,state=state,base_release_id=BASE,result_release_id=BASE+2 if state=="applied" else None,
                 checked_days=12 if complete else 1 if state=="running" else 0,total_days=12,reason=None,
                 first_day=first,last_day=last,token=TOKEN if state=="preview" else None,
                 parent_asin=self.opts["parent_asin"],child_asin=self.opts["child_asin"],
                 changes=[dict(day=first,child_asin=CHILD,can_apply=True,
                   fields=dict(spend=["1.23","1.15"],acos=["0.23","0.15"],clicks=[3,2],
                               seller_skus=[["ONE"],["<b>sku</b>"]]))] if complete and state!="unchanged" else [])
        self.response={**job,**changes}

    def test_preview_requires_explicit_confirmation_and_only_submits_the_token(self):
        self.reply()
        self.assertTrue(self.open())
        self.node("create").click()
        self.node("confirm").wait_for()
        self.assertEqual(self.calls,[("POST","",self.opts)])
        self.assertIn("23.00%",self.text())
        self.assertIn("广告花费 −$0.08",self.text())
        self.assertIn("$1.15",self.text())
        self.assertIn("<b>sku</b>",self.text())
        self.assertEqual(self.page.locator(".mr-dialog td b").count(),0)
        self.assertNotIn(TOKEN,self.page.content())
        self.assertEqual(self.page.evaluate("Object.values(sessionStorage)"),[JOB])
        self.node("confirm").dblclick()
        self.assertEqual(len(self.calls),1)
        self.node("back").click()
        self.assertEqual(len(self.calls),1)
        self.node("confirm").click()
        self.reply("confirmed")
        self.node("apply").click()
        self.node("poll").wait_for()
        self.assertEqual(self.calls[-1],("POST","/"+JOB+"/confirm",{"token":TOKEN}))
        self.assertEqual(self.node("cancel").count()+self.node("confirm").count(),0)
        self.reply("applied")
        self.node("poll").click()
        self.node("latest").wait_for()
        self.assertIn("已发布至 F-13",self.text())
        self.node("again").click()
        self.assertEqual(self.page.evaluate("sessionStorage.length"),0)

    def test_only_finished_pacific_dates_and_exact_single_child(self):
        self.opts.update(parent_asin=None,child_asin=CHILD,start_date=TODAY,end_date=TODAY)
        self.assertTrue(self.open())
        self.assertEqual(self.node("start").input_value(),LAST)
        self.node("year").click()
        self.assertEqual(self.node("start").input_value(),"2025-12-21")
        self.assertIn("365 个已结束日",self.text())
        self.node("recent").click()
        self.assertEqual(self.node("start").input_value(),"2026-10-22")
        self.node("start").fill("2025-12-20")
        self.assertTrue(self.node("create").is_disabled())
        self.node("period").click()
        self.reply(first_day=LAST,last_day=LAST,checked_days=1,total_days=1,
                   changes=[dict(day=LAST,child_asin=CHILD,can_apply=False,fields={"spend":[None,"4.50"]})])
        self.node("create").click()
        self.node("cancel").wait_for()
        self.assertEqual(self.calls[-1][2],dict(self.opts,start_date=LAST,end_date=LAST))
        self.assertEqual(self.node("confirm").count(),0)
        self.assertIn("仅预览",self.text())
        self.reply("cancelled",first_day=LAST,last_day=LAST,checked_days=1,total_days=1)
        self.node("cancel").click()
        self.node("again").wait_for()
        self.assertEqual(self.calls[-1],("POST","/"+JOB+"/cancel",{}))

    def test_reopen_restores_progress_with_get_no_repeat_submission(self):
        self.reply("queued")
        self.open()
        self.node("create").click()
        self.node("poll").wait_for()
        self.page.keyboard.press("Escape")
        self.assertEqual(self.page.locator(".mr-dialog").count(),0)
        self.reply("running")
        self.open()
        self.node("poll").wait_for()
        self.assertEqual(self.calls[-1],("GET","/"+JOB,None))
        self.assertIn("1 / 12 天",self.text())
        self.reply("expired")
        self.node("poll").click()
        self.node("again").wait_for()
        self.node("again").click()
        self.reply("unchanged")
        self.node("create").click()
        self.node("again").wait_for()
        self.assertIn("未发现差异",self.text())
        self.assertEqual(len([q for q in self.calls if q[0]=="POST"]),2)

    def test_find_parent_task_without_local_id_uses_original_dates_and_version(self):
        self.reply(base_release_id=BASE-2)
        self.assertTrue(self.open(start_date="2026-12-18",end_date=LAST))
        self.assertEqual(self.calls,[])
        self.assertEqual(self.node("recover").inner_text(),"找回进行中的复核")
        self.node("recover").click()
        self.node("confirm").wait_for()
        self.assertEqual(self.calls,[("GET","/active/"+PARENT,None)])
        self.assertIn("2026-12-01 至 2026-12-12 · 12 天 · 基于 F-9",self.text())
        self.assertEqual(self.page.evaluate("Object.values(sessionStorage)"),[JOB])
        self.assertNotIn(TOKEN,self.page.content())
        self.node("dismiss").click()
        self.open()
        self.node("confirm").wait_for()
        self.assertEqual(self.calls[-1],("GET","/"+JOB,None))
        self.node("confirm").click()
        self.node("apply").wait_for()
        self.assertEqual(len(self.calls),2)
        self.reply("confirmed",base_release_id=BASE-2)
        self.node("apply").click()
        self.node("poll").wait_for()
        self.assertEqual(self.calls[-1],("POST","/"+JOB+"/confirm",{"token":TOKEN}))

    def test_no_active_task_leaves_dates_and_create_available_for_the_exact_child(self):
        self.opts.update(parent_asin=None,child_asin=CHILD)
        self.response={"state":"none"}
        self.assertTrue(self.open())
        self.node("start").fill("2026-12-03")
        self.node("recover").click()
        self.page.get_by_text("当前账号没有此商品进行中的复核",exact=False).wait_for()
        self.assertEqual(self.calls,[("GET","/active/"+CHILD,None)])
        self.assertEqual(self.node("start").input_value(),"2026-12-03")
        self.assertEqual(self.node("end").input_value(),"2026-12-12")
        self.assertEqual(self.page.evaluate("sessionStorage.length"),0)
        self.assertTrue(self.node("create").is_enabled())
        self.reply("queued",first_day="2026-12-03",total_days=10)
        self.node("create").click()
        self.node("poll").wait_for()
        self.assertEqual(self.calls[-1],("POST","",dict(self.opts,start_date="2026-12-03")))

    def test_expired_after_revision_must_restart_and_never_resubmits_old_token(self):
        self.reply("running",base_release_id=BASE-2)
        self.open()
        self.node("recover").click()
        self.node("poll").wait_for()
        self.assertIn("1 / 12 天",self.text())
        self.reply("expired",reason="manual_review_changed",base_release_id=BASE-2)
        self.node("poll").click()
        self.node("again").wait_for()
        self.assertIn("原日期数据已换版",self.text())
        self.assertIn("重新复核",self.text())
        self.assertIn("基于 F-9",self.text())
        self.assertNotIn("manual_review_changed",self.text())
        for key in ("apply","confirm","poll","cancel"):
            self.assertEqual(self.node(key).count(),0)
        self.node("again").click()
        self.assertTrue(self.node("create").is_enabled())
        self.assertIn("当前商品版本 F-11",self.text())
        self.assertEqual(self.page.evaluate("sessionStorage.length"),0)
        self.assertEqual(self.calls,[("GET","/active/"+PARENT,None),("GET","/"+JOB,None)])

    def test_find_rejects_other_scope_future_release_outside_dates_and_unsealed_data(self):
        self.reply()
        initial=deepcopy(self.response)
        for changed in (dict(parent_asin=None,child_asin=CHILD),dict(token=None),
                        dict(base_release_id=BASE+1),dict(base_release_id=1),
                        dict(first_day="2025-12-20",last_day="2025-12-31",
                             changes=[dict(initial["changes"][0],day="2025-12-22")]),
                        dict(first_day="2026-12-10",last_day=TODAY,
                             changes=[dict(initial["changes"][0],day="2026-12-15")]),
                        dict(changes=[dict(initial["changes"][0],child_asin=OTHER)]),
                        dict(state="none")):
            with self.subTest(changed=tuple(changed)):
                self.response={**initial,**changed}
                self.open()
                self.node("recover").click()
                self.node("again").wait_for()
                self.assertNotIn(OTHER,self.text())
                self.assertNotIn(TOKEN,self.page.content())
                self.assertEqual(self.node("confirm").count()+self.node("apply").count(),0)
                self.assertEqual(self.page.evaluate("sessionStorage.length"),0)
                self.node("dismiss").click()
        self.assertTrue(all(c==("GET","/active/"+PARENT,None) for c in self.calls))

    def test_late_recovery_cannot_overwrite_reopened_form_or_submit_in_parallel(self):
        self.reply()
        self.page.evaluate("""()=>{
          const fetchOriginal=window.fetch;
          window.fetch=async(...args)=>{
            const response=await fetchOriginal(...args);
            await new Promise(resolve=>window.finishRecovery=resolve);
            return response;
          };
        }""")
        self.open()
        self.node("recover").dblclick()
        self.page.wait_for_function("()=>!!window.finishRecovery")
        self.assertTrue(self.node("recover").is_disabled())
        self.node("start").fill("2026-12-02")
        self.assertTrue(self.node("create").is_disabled())
        self.node("dismiss").click()
        self.open()
        self.page.evaluate("""async()=>{
          window.finishRecovery();
          await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
        }""")
        self.assertEqual(self.calls,[("GET","/active/"+PARENT,None)])
        self.assertEqual(self.page.evaluate("sessionStorage.length"),0)
        self.assertTrue(self.node("create").is_enabled())
        self.assertEqual(self.node("confirm").count(),0)

    def test_year_selection_warns_about_the_two_nearby_pacific_midnights_only(self):
        self.open()
        window=self.node("window")
        self.assertTrue(window.is_hidden())
        self.node("year").click()
        self.assertIn("2025-12-21",window.inner_text())
        self.assertIn("美西 2026-12-22 00:00:00",window.inner_text())
        self.assertIn("已核实无变化时可继续",window.inner_text())
        self.node("start").fill("2025-12-22")
        self.assertIn("美西 2026-12-23 00:00:00",window.inner_text())
        self.node("start").fill("2025-12-23")
        self.assertTrue(window.is_hidden())
        self.node("year").click()
        self.node("recent").click()
        self.assertTrue(window.is_hidden())
        self.assertEqual(self.calls,[])

    def test_recover_an_aged_checked_prefix_and_follow_the_server_deadline(self):
        original=dict(first_day="2025-12-20",last_day="2026-12-19",total_days=365,
                      base_release_id=BASE-2,prior_unchanged_days=1)
        self.reply("running",checked_days=2,valid_until_pt="2026-12-22 00:00:00",**original)
        self.open()
        self.node("recover").click()
        self.node("poll").wait_for()
        self.assertIn("2 / 365 天",self.text())
        self.assertIn("美西 2026-12-22 00:00:00",self.text())
        self.assertIn("最早的 1 天已移出近一年",self.text())
        self.node("dismiss").click()
        self.reply(checked_days=365,valid_until_pt="2026-12-22 16:25:15",**original)
        self.open()
        self.node("confirm").wait_for()
        self.assertEqual(self.calls[-1],("GET","/"+JOB,None))
        self.assertIn("2025-12-20 至 2026-12-19",self.text())
        self.assertIn("美西 2026-12-22 16:25:15",self.text())
        self.assertNotIn("00:00:00",self.text())
        self.assertEqual(self.page.locator(".mr-day").count(),1)
        self.node("confirm").click()
        self.assertIn("美西 2026-12-22 16:25:15",self.text())
        self.assertNotIn(TOKEN,self.page.content())
        self.assertTrue(all(c[0]=="GET" for c in self.calls))

    def test_recovery_requires_exact_unchanged_days_and_no_aged_differences(self):
        self.reply(first_day="2025-12-20",last_day="2026-12-19",total_days=365,
                   checked_days=365,prior_unchanged_days=1,valid_until_pt="2026-12-22 00:00:00")
        base=deepcopy(self.response)
        invalid=[dict(prior_unchanged_days=v) for v in (None,True,"1",0,2,-1,1.5)]
        invalid.extend([dict(first_day="2025-12-17",last_day="2026-12-16",prior_unchanged_days=4),
                        dict(state="running",checked_days=0,changes=[],token=None),
                        dict(state="expired",changes=[],token=None,reason="manual_review_window"),
                        dict(changes=[dict(base["changes"][0],day="2025-12-20",can_apply=False)]),
                        dict(changes=[dict(base["changes"][0],day="2025-12-20",can_apply=True)]),
                        dict(valid_until_pt="2026-12-22 24:00:00"),
                        dict(valid_until_pt="2026-12-22T00:00:00Z"),
                        dict(valid_until_pt="2026-12-31 00:00:00")])
        no_proof=deepcopy(base)
        no_proof.pop("prior_unchanged_days")
        for case in [no_proof,*({**base,**change} for change in invalid)]:
            with self.subTest(state=case["state"],prior=case.get("prior_unchanged_days")):
                self.response=case
                self.open()
                self.node("recover").click()
                self.node("again").wait_for()
                self.assertIn("无法确认复核状态",self.text())
                self.assertNotIn("广告花费",self.text())
                self.assertEqual(self.node("confirm").count(),0)
                self.assertEqual(self.page.evaluate("sessionStorage.length"),0)
                self.node("dismiss").click()
        self.assertTrue(all(c==("GET","/active/"+PARENT,None) for c in self.calls))

    def test_window_and_newer_receipts_explain_expiry_without_a_submission(self):
        for reason,words in (("manual_review_window","日期已超出近一年范围"),
                             ("manual_review_superseded","领星有更新的核对结果")):
            self.reply("expired",reason=reason,first_day="2025-12-20",last_day="2026-12-19",
                       total_days=365,checked_days=365)
            self.open()
            self.node("recover").click()
            self.node("again").wait_for()
            self.assertIn(words,self.text())
            self.assertNotIn(reason,self.text())
            self.assertEqual(self.node("confirm").count()+self.node("apply").count(),0)
            self.node("again").click()
            self.assertTrue(self.node("create").is_enabled())
            self.assertEqual(self.page.evaluate("sessionStorage.length"),0)
            self.node("dismiss").click()
        self.assertTrue(all(c[0]=="GET" for c in self.calls))

    def test_reject_mixed_scope_and_unsealed_or_incomplete_previews(self):
        self.reply()
        base=deepcopy(self.response)
        for change in (dict(child_asin=OTHER),dict(token="invalid"),dict(checked_days=11),
                       dict(first_day="2026-11-30"),dict(base_release_id=BASE+1),
                       dict(changes=base["changes"]*2),dict(changes=[dict(base["changes"][0],child_asin=OTHER)]),
                       dict(changes=[dict(base["changes"][0],fields={"secret":["1","2"]})])):
            self.response={**base,**change}
            self.open()
            self.node("create").click()
            self.node("again").wait_for()
            self.assertNotIn(OTHER,self.text())
            self.assertEqual(self.node("confirm").count(),0)
            self.node("dismiss").click()
        self.assertFalse(self.open(child_asin=CHILD))
        self.assertFalse(self.open(parent_asin="B0ZZZZZZZZ"))
        self.page.evaluate("context.role='viewer'")
        self.assertFalse(self.open())
        self.assertTrue(all(path=="" for _,path,_ in self.calls))

    def test_all_projected_fields_and_paginated_mixed_eligibility(self):
        self.opts.update(start_date="2026-12-09",end_date=LAST)
        rows=[dict(day=f"2026-12-{day:02}",child_asin=CHILD,can_apply=day<=18,
                   fields={k:["1","2"] for k in COLUMNS}) for day in range(9,21)]
        self.reply(changes=rows)
        self.open()
        self.node("create").click()
        self.node("confirm").wait_for()
        self.assertEqual(self.page.locator(".mr-day").count(),10)
        self.node("next").click()
        self.assertEqual(self.page.locator(".mr-day").count(),2)
        self.page.get_by_label("筛选修订范围").select_option("no")
        self.assertEqual(self.page.locator(".mr-day").count(),2)
        self.node("confirm").click()
        self.assertIn("10 个历史日",self.text())
        self.assertEqual(self.page.locator(".mr-day").count(),10)
        self.assertEqual(self.page.get_by_label("筛选修订范围").count(),0)
        self.assertNotIn("2026-12-19",self.page.locator(".mr-table").inner_text())
        self.assertIn("将修订",self.page.locator(".mr-table").inner_text())
        self.assertEqual(len(self.calls),1)

    def test_confirm_keeps_every_eligible_change_visible_without_adding_sp_to_total(self):
        self.reply(changes=[dict(day="2026-12-10",child_asin=CHILD,can_apply=True,
             fields=dict(natural_orders=[-1,-2],ad_sales_amount=["94.98","186.16"],
                         ads_sp_sales=["94.98","186.16"],acos=["0.1152","0.0588"],roas=["8.68","17.02"]))])
        self.open()
        self.node("create").click()
        self.node("confirm").dblclick()
        self.node("apply").wait_for()
        self.assertIn("自然订单沿用领星原值",self.text())
        self.assertIn("广告销售额 +$91.18",self.text())
        self.assertIn("本次修订明细",self.text())
        self.assertIn("−2",self.text())
        self.assertEqual(self.page.locator(".mr-table tr:not(thead tr)").count(),5)
        self.assertEqual(len(self.calls),1)
        self.node("back").click()
        self.assertEqual(len(self.calls),1)

    def test_net_changes_exclude_component_fields_and_preview_only_days(self):
        self.opts.update(start_date="2026-12-09",end_date=LAST)
        self.reply(changes=[dict(day="2026-12-09",child_asin=CHILD,can_apply=True,
                                 fields=dict(spend=["12.101","11.023"],ads_sp_cost=["11","9"])),
                            dict(day="2026-12-10",child_asin=CHILD,can_apply=True,
                                 fields=dict(spend=["0.020","0.960"],amount=[None,"29"])),
                            dict(day=LAST,child_asin=CHILD,can_apply=False,fields=dict(spend=["1","9"]))])
        self.open()
        self.node("create").click()
        self.node("confirm").wait_for()
        self.assertIn("广告花费 −$0.138",self.text())
        self.assertIn("销售额有缺值",self.text())
        self.node("confirm").click()
        self.assertIn("广告花费 −$0.138",self.text())
        self.status=409
        self.response={"detail":"DO NOT PRINT INTERNAL ERRORS"}
        self.node("apply").click()
        self.node("retry").wait_for()
        self.assertNotIn("DO NOT PRINT",self.text())
        self.status=200
        self.reply(state="failed",reason="private")
        self.node("retry").click()
        self.node("again").wait_for()
        self.assertNotIn("private",self.text())
        self.assertEqual(self.calls[-1],("GET","/"+JOB,None))

    def test_single_day_never_clamps_or_resumes_another_date_without_a_decision(self):
        self.opts.update(parent_asin=None,child_asin=CHILD,exact_day=True,start_date=LAST,end_date=LAST)
        self.assertFalse(self.open(start_date=TODAY,end_date=TODAY))
        self.assertFalse(self.open(start_date="2025-12-20",end_date="2025-12-20"))
        self.assertFalse(self.open(start_date="2026-12-01"))
        self.page.evaluate("context.historyPinned=true")
        self.assertFalse(self.open())
        self.page.evaluate("context.historyPinned=false")
        self.page.evaluate("([k,id])=>sessionStorage.setItem(k,id)",
                           ["ruiyi.review.v1."+SHOP+".child."+CHILD,JOB])
        self.assertTrue(self.open())
        self.assertEqual(self.node("start").input_value(),LAST)
        self.assertEqual(self.node("end").input_value(),LAST)
        self.assertEqual(self.calls,[])
        self.assertIn("仅供预览",self.text())
        self.assertEqual(self.page.evaluate("Object.values(sessionStorage)"),[JOB])
        self.reply("unchanged",first_day=LAST,last_day=LAST,checked_days=1,total_days=1)
        self.node("create").click()
        self.node("again").wait_for()
        self.assertEqual(self.calls,[("POST","",dict(parent_asin=None,child_asin=CHILD,release_id=BASE,
                                                   start_date=LAST,end_date=LAST))])

    def test_filtered_and_final_exports_preserve_real_receipt_times_fields_and_scope(self):
        self.opts.update(start_date="2026-12-09",end_date=LAST)
        at="2026-12-21T08:56:12-08:00"
        changes=[dict(day=f"2026-12-{n:02}",child_asin=CHILD,can_apply=n<=18,checked_at=at,
                      fields=dict(spend=["1.240001","0.00"],tacos=["0.10001","0"],
                                  roas=[None,"0.0"],seller_skus=[["=bad"],["+ABC","b,12"]]))
                 for n in range(9,21)]
        self.reply(changes=changes)
        self.assertTrue(self.open())
        self.node("create").click()
        self.node("confirm").wait_for()
        self.assertIn("08:56:12",self.text())
        def rows():
            with self.page.expect_download() as emitted:
                self.node("export").click()
            raw=emitted.value.path().read_text("utf-8-sig")
            self.assertNotIn(TOKEN,raw)
            self.assertNotIn(JOB,raw)
            return list(csv.DictReader(io.StringIO(raw)))
        all_rows=rows()
        self.assertEqual(len(all_rows),48)
        self.assertEqual({x["核对时刻（美西）"] for x in all_rows},{at})
        self.assertEqual({x["原值"] for x in all_rows if x["字段"]=="TACOS"},{"10.001"})
        self.assertTrue(all(x["原值"]=="" and x["领星复核值"]=="0.0" for x in all_rows if x["字段"]=="ROAS"))
        self.assertEqual({x["原值"] for x in all_rows if x["字段"]=="广告花费"},{"1.240001"})
        self.assertEqual({x["原值"] for x in all_rows if x["字段"]=="MSKU"},{'["=bad"]'})
        self.page.get_by_label("筛选修订范围").select_option("no")
        self.assertEqual([x for x in all_rows if x["处理范围"]=="仅预览"],rows())
        self.node("confirm").click()
        expected=rows()
        self.assertEqual(len(expected),40)
        self.assertEqual({x["处理范围"] for x in expected},{"将修订"})
        self.assertTrue(all(x["美西业务日"]<"2026-12-19" for x in expected))
        self.assertEqual(len(self.calls),1)

    def test_reject_bad_ambiguous_or_inconsistent_receipt_clocks(self):
        base=dict(day="2026-12-09",child_asin=CHILD,can_apply=True,fields=dict(spend=["1","2"]))
        for timestamp in ("2026-12-10T09:00:00-08:00","2026-12-10T08:00:00-07:00","",None):
            self.reply(changes=[dict(base,checked_at=timestamp)])
            self.open()
            self.node("create").click()
            self.node("again").wait_for()
            self.assertFalse(self.node("confirm").count())
            self.assertFalse(self.node("export").count())
            self.node("dismiss").click()
