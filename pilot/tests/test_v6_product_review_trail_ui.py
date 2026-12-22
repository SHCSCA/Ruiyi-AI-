"""Offline PC checks for the release-bound, per-ASIN review history drawer."""
from copy import deepcopy
import csv
import io
import unittest
from urllib.parse import parse_qs, urlsplit

import test_v6_review_calendar_ui as calendar


DAY = "2026-12-13"
PRIOR = "2026-12-12"
CHILD = calendar.CHILD
OTHER = calendar.PAIRS["P0QA000001"][0]
PIN = dict(calendar.PIN, role="viewer", view="adsdata", canOperate=False, historyPinned=True,
           scope_id="b"*64, start_date="2026-12-10", end_date="2026-12-14", category="ALL",
           parent_asin="ALL", operating_window=dict(start_date="2025-12-21", end_date="2026-12-22"))
LABELS = dict(amount="销售额", spend="广告花费", ad_sales_amount="广告销售额",
              acos="ACOS", tacos="TACOS", roas="ROAS")


def entry(checkpoint, day, stamp, left, right, old, new, *extra):
    fields = [calendar.field(k, label, "%" if k in ("acos", "tacos") else "number" if k == "roas" else "USD",
                             old[k], new[k]) for k, label in LABELS.items() if old[k] != new[k]]
    return dict(checkpoint=checkpoint, run_day=day, checked_at=stamp+"-08:00",
                from_id=1000000000+left[0], to_id=1000000000+right[0],
                before_published_at=left[1]+"-08:00", after_published_at=right[1]+"-08:00",
                fields=fields+list(extra), before=dict(old), after=dict(new))


def history(day=DAY):
    base = dict(amount="100.00", spend="5.00", ad_sales_amount="20.00", acos="25", tacos="5", roas="4")
    revised = dict(base, spend="10.00", acos="50", tacos="10", roas="2")
    final = dict(revised, ad_sales_amount="40.00", acos="25", roas="4")
    a = (12, "2026-12-16T18:15:00")
    b = (13, "2026-12-19T17:35:12")
    c = (14, "2026-12-19T18:41:12")
    d = (15, "2026-12-20T09:25:16")
    e = (16, "2026-12-21T18:45:20")
    if day == DAY:
        items = [
            entry(8, "2026-12-21", "2026-12-21T18:41:05", d, e, revised, final,
                  calendar.field("clicks", "点击", "number", "12", "14")),
            # The manual receipt can predate the confirmation's Pacific day.
            entry(-1, "2026-12-20", "2026-12-19T23:59:31", c, d, base, revised),
            entry(0, "2026-12-19", "2026-12-19T18:39:15", b, c, base, base,
                  calendar.field("ad_cpc", "广告 CPC", "USD", None, "0.037")),
            entry(3, "2026-12-16", "2026-12-16T18:37:05", a, a, base, base)]
    elif day == PRIOR:
        blank = dict(base, ad_sales_amount="0.00", acos=None, roas="0")
        items = [entry(8, "2026-12-20", "2026-12-20T18:41:05", d, d, blank, blank)]
    else:
        items = []
    return dict(store_id=PIN["store_id"], stage=PIN["stage"], release_id=PIN["release_id"],
                release_kind="focus", published_at=PIN["published_at"], currency="USD",
                timezone="America/Los_Angeles", child_asin=CHILD, start_date=PIN["start_date"],
                end_date=PIN["end_date"], report_date=day, review_dates=[DAY, PRIOR],
                status="ready" if items else "empty", items=items)


@unittest.skipIf(calendar.receipts.sync_playwright is None, "requires local Chromium")
class ProductReviewTrail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        calendar.receipts.ReceiptStatusUI.setUpClass.__func__(cls)

    def setUp(self):
        calendar.receipts.ReceiptStatusUI.setUp(self)
        self.payloads = {}
        self.page.evaluate("""([pin,pairs,child])=>{
          window.pin=pin;
          Object.assign(window.RuiyiFocus,{enabled:true,pairs,scope_id:pin.scope_id,
            parents:Object.keys(pairs),children:Object.values(pairs).flat()});
          const host=document.createElement('aside');host.id='asinDrawer';host.style.width='500px';
          host.innerHTML='<div id="waterfallList" style="width:416px"></div>';
          document.body.append(host);window.openDrawer=true;
          window.mount=()=>{
            const current={...window.pin};
            document.getElementById('waterfallList').replaceChildren(
              PilotProductTrail.create({pin:current,child,active:()=>window.openDrawer&&
                ['store_id','release_id','role','start_date','end_date'].every(k=>current[k]===window.pin[k])}));
          };
          mount();
        }""", [PIN, calendar.PAIRS, CHILD])
        self.summary = self.at("product-trail")
        self.body = self.at("trail-body")
        self.entries = self.at("trail-entry")
        self.pick = self.at("trail-date")
        self.export = self.at("trail-export")

    def at(self, name):
        return self.page.locator(f'[data-rs="{name}"]')

    def route(self, route):
        req = route.request
        if req.url == calendar.receipts.ORIGIN + "/workbench":
            return calendar.receipts.ReceiptStatusUI.route(self, route)
        if req.method != "GET" or not req.url.startswith(calendar.ROOT+"product-reviews?"):
            self.errors.append("unexpected request")
            return route.abort()
        args = parse_qs(urlsplit(req.url).query, keep_blank_values=True)
        self.calls.append(args)
        day = args.get("report_date", [DAY])[0]
        return route.fulfill(status=self.status, json=self.payloads.get(day, history(day)))

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_lazy_scoped_read_automatic_manual_special_and_same_version(self):
        self.assertEqual(self.calls, [])
        self.summary.press("Enter")
        self.entries.first.wait_for()
        self.assertEqual(self.entries.count(), 4)
        self.assertEqual(self.calls, [dict(store_id=[PIN["store_id"]], release_id=[str(PIN["release_id"])],
            child_asin=[CHILD], start_date=[PIN["start_date"]], end_date=[PIN["end_date"]])])
        self.assertEqual(self.pick.input_value(), DAY)
        self.assertEqual(self.pick.get_attribute("min"), PIN["start_date"])
        self.assertEqual(self.pick.get_attribute("max"), PIN["end_date"])
        for i, label in enumerate(("D+8", "人工", "专项", "D+3")):
            self.assertIn(label, self.entries.nth(i).text_content())
        text = self.body.text_content()
        for value in ("18:41:05", "23:59:31", "09:25:16", "F-15", "F-16", "ACOS", "TACOS", "ROAS",
                      "25.00%", "10.00%", "$40.00", "$0.037", "点击"):
            self.assertIn(value, text)
        for value in ("2500.00%", "倍", "NaN", "undefined", "null"):
            self.assertNotIn(value, text)
        self.assertEqual(self.page.evaluate("window.pin"), PIN)
        self.assertTrue(self.body.evaluate("n=>n.scrollWidth<=n.clientWidth+1"))
        self.assertEqual(self.page.locator("#asinDrawer").evaluate("n=>n.clientWidth"), 500)
        self.assertTrue(self.body.evaluate("""n=>{
            for(const entry of n.querySelectorAll('details'))entry.open=true;
            return [n,...n.querySelectorAll('table,summary,th,td,.rs-clock,.rs-trail-actions')]
              .every(el=>el.clientWidth>0&&el.scrollWidth<=el.clientWidth+1);
        }"""))

    def test_date_selection_never_reuses_first_or_wrong_day(self):
        self.summary.click()
        self.entries.first.wait_for()
        self.pick.fill(PRIOR)
        self.entries.filter(has_text="D+8").first.wait_for()
        self.assertEqual(self.calls[-1]["report_date"], [PRIOR])
        self.assertEqual(self.entries.count(), 1)
        self.assertNotIn("$40.00", self.body.text_content())
        self.assertEqual(self.pick.input_value(), PRIOR)
        self.payloads[DAY] = history(PRIOR)
        self.pick.fill(DAY)
        self.body.get_by_role("alert").wait_for()
        self.assertEqual(self.entries.count(), 0)
        self.assertFalse(self.export.is_visible())

    def test_quick_navigation_and_detached_or_replaced_export(self):
        p = self.page
        self.summary.click()
        self.export.wait_for()
        self.pick.fill("2026-12-09")
        self.assertEqual(self.pick.input_value(), DAY)
        self.assertEqual(len(self.calls), 1)
        p.evaluate("""()=>{window.downloads=0;URL.createObjectURL=()=>{downloads++;return 'blob:invalid'}}""")
        self.export.evaluate("n=>{window.originalExport=n}")
        self.at("trail-quick").first.click()
        self.export.wait_for()
        self.assertEqual(self.pick.input_value(), PRIOR)
        p.evaluate("originalExport.click()")
        self.assertEqual(p.evaluate("downloads"), 0)
        self.at("trail-quick").first.click()
        self.export.wait_for()
        self.assertEqual(self.pick.input_value(), DAY)
        self.assertEqual([r.get('report_date') for r in self.calls], [None, [PRIOR], [DAY]])
        p.evaluate("window.openDrawer=false")
        self.export.click()
        self.assertEqual(p.evaluate("downloads"), 0)
        self.assertIsNone(p.evaluate("PilotProductTrail.create({pin,child:'B0QA999999',active:()=>true})"))

    def test_export_only_current_child_and_day_including_unchanged_metrics(self):
        self.summary.click()
        self.export.wait_for()
        with self.page.expect_download() as pending:
            self.export.click()
        item = pending.value
        self.assertIsNone(item.failure())
        content = item.path().read_text("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(content)))
        self.assertEqual(len(rows), 4*6+2)
        self.assertTrue(all(row["子 ASIN"] == CHILD and row["美西业务日"] == DAY and
                            row["查看版本"] == str(PIN["release_id"]) for row in rows))
        self.assertEqual([row["核对前"] for row in rows if row["字段"] == "ACOS"], ["50","25","25","25"])
        self.assertEqual([row["核对后"] for row in rows if row["字段"] == "广告销售额"],
                         ["40.00","20.00","20.00","20.00"])
        self.assertEqual(sum(row["字段有变化"] == "是" for row in rows), 9)
        self.assertNotIn(OTHER, content)
        for key in ("ACOS", "TACOS", "ROAS", "0.037", "点击", "23:59:31", "09:25:16"):
            self.assertIn(key, content)
        self.assertNotIn("2500", content)
        self.assertEqual(len(self.calls), 1)

    def test_unauthorized_and_expired_version_are_not_empty_or_retried(self):
        for i, code in enumerate((401, 403, 409)):
            self.status = code
            if i:
                self.page.evaluate("mount()")
            self.summary.click()
            self.body.get_by_role("alert").wait_for()
            self.assertEqual(self.body.get_by_role("button").count(), 0)
            self.assertEqual(self.entries.count(), 0)
            self.assertEqual(len(self.calls), i+1)
        self.status = 503
        self.page.evaluate("mount()")
        self.summary.click()
        self.body.get_by_role("alert").wait_for()
        self.status = 200
        self.body.get_by_role("button").click()
        self.entries.first.wait_for()
        self.assertEqual(len(self.calls), 5)

    def test_unknown_or_explicit_empty_has_no_amounts_and_no_download(self):
        for i, state in enumerate(("empty", "unverified")):
            result = history("2026-12-10")
            result.update(status=state, review_dates=[])
            self.payloads[DAY] = result
            if i:
                self.page.evaluate("mount()")
            self.summary.click()
            self.page.wait_for_function("""n=>n.innerText.trim()!==''&&!n.hasAttribute('aria-busy')""",
                                        arg=self.body.element_handle())
            self.assertEqual(self.entries.count(), 0)
            self.assertFalse(self.export.is_visible())
            self.assertIn("没有" if state=="empty" else "未通过", self.body.inner_text())
            self.assertNotIn("$0", self.body.inner_text())
            self.assertNotIn("0.00%", self.body.inner_text())

    def test_mismatched_scope_dates_field_evidence_and_clock_fail_closed(self):
        for i, mutate in enumerate((
            lambda p:p.update(release_id=PIN["release_id"]+1), lambda p:p.update(child_asin=OTHER),
            lambda p:p.update(start_date=PRIOR), lambda p:p.update(report_date="2026-12-24"),
            lambda p:p.update(currency="EUR"), lambda p:p.update(review_dates=[PRIOR, DAY]),
            lambda p:p["items"][0].update(checked_at="2026-12-21T18:41:05-07:00"),
            lambda p:p["items"][0].update(to_id=PIN["release_id"]+1),
            lambda p:p["items"][1].update(checked_at="2026-12-15T23:59:59-08:00"),
            lambda p:p["items"][2].update(run_day="2026-12-15",checked_at="2026-12-15T18:39:15-08:00",
                                        before_published_at="2026-12-15T17:30:00-08:00",
                                        after_published_at="2026-12-15T18:41:12-08:00"),
            lambda p:p["items"][0].update(checkpoint=60), lambda p:p["items"].reverse(),
            lambda p:p["items"][0]["fields"][0].update(after="401.00"),
            lambda p:p["items"][0]["fields"][0].update(unit="%"),
            lambda p:p["items"][0]["fields"].pop(0),
            lambda p:p["items"][0]["fields"].append(deepcopy(p["items"][0]["fields"][0])),
            lambda p:p["items"][0]["after"].update(spend="1e5"))):
            with self.subTest(index=i):
                result = history()
                mutate(result)
                self.payloads[DAY] = result
                if i:
                    self.page.evaluate("mount()")
                self.summary.click()
                self.body.get_by_role("alert").wait_for()
                self.assertEqual(self.entries.count(), 0)
                self.assertFalse(self.export.is_visible())
                self.assertNotIn("$40.00", self.body.inner_text())

    def test_late_response_after_collapse_or_drawer_replacement_or_scope_change(self):
        p = self.page
        p.evaluate("""()=>{
          const original=fetch;
          window.fetch=async (url,opts)=>{
            const response=await original(url,opts);
            const data=await response.json();
            return {ok:true,json:()=>new Promise(done=>window.finish=()=>done(data))};
          };
        }""")
        for action in ("document.querySelector('[data-rs=product-trail]').parentElement.open=false",
                       "window.openDrawer=false",
                       "window.pin={...pin,end_date:'2026-12-11'}",
                       "window.pin={...pin,release_id:pin.release_id+1}"):
            p.evaluate("""pin=>{window.pin=pin;window.openDrawer=true;mount()}""", PIN)
            self.summary.click()
            p.wait_for_function("typeof finish==='function'")
            p.evaluate("()=>{"+action+";dispatchEvent(new Event('pilot-v6-context'));finish();delete window.finish}")
            p.evaluate("()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
            self.assertEqual(self.entries.count(), 0)
            self.assertFalse(self.export.is_visible())

    def test_timeout_requires_a_new_request(self):
        p = self.page
        # Delay JSON decoding rather than sleeping or actually issuing a
        # second provider request. The aborted response must be discarded.
        p.evaluate("""()=>{
          const original=fetch, timer=setTimeout;
          window.setTimeout=(fn,ms,...args)=>{
            if(ms===25000){window.expire=fn;return 0}
            return timer(fn,ms,...args);
          };
          window.fetch=async (url,opts)=>{
            const d=await (await original(url,opts)).json();
            return {ok:true,json:()=>new Promise(done=>window.finish=()=>done(d))};
          };
        }""")
        self.summary.click()
        p.wait_for_function("typeof finish==='function' && typeof expire==='function'")
        p.evaluate("()=>{expire();finish()}")
        self.body.get_by_role("alert").wait_for()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.entries.count(), 0)
        self.assertFalse(self.export.is_visible())
