"""Offline checks of the PC product traffic drawer against release-pinned fixture data."""
from copy import deepcopy
import csv
from datetime import date, datetime, timedelta
import io
import unittest
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import test_v6_product_review_trail_ui as trail


DAY = date(2026, 12, 21)
CHILD = trail.CHILD
ORIGIN = trail.calendar.receipts.ORIGIN
PATH = "/api/v2/sync/product-traffic"
PIN = dict(trail.PIN, start_date="2026-12-20", end_date=str(DAY))
COUNTS = ("sessions_total", "sessions", "sessions_mobile", "page_views_total", "page_views",
          "page_views_mobile", "order_items", "volume", "ad_order_quantity", "clicks")
RATES = ("cvr", "volume_cvr", "ad_cvr")
EMPTY = dict.fromkeys(COUNTS+RATES, "0")


def observation(day, source, values):
    next_day = day+timedelta(days=1)
    clock = datetime(next_day.year, next_day.month, next_day.day, 6, 18, 29,
                     tzinfo=ZoneInfo("America/Los_Angeles"))
    return dict(day=str(day), source=source, received_at=clock.isoformat(), values=values)


def response(*days, summary=None):
    return dict(store_id=PIN["store_id"], release_id=PIN["release_id"], published_at=PIN["published_at"],
                child_asin=CHILD, start_date=days[0]["day"], end_date=days[-1]["day"],
                timezone="America/Los_Angeles", stage="preview", release_kind="focus",
                basis="source" if len(days)==1 else "ratio_of_sums",
                days=list(days), summary=deepcopy(days[0]["values"]) if summary is None else summary)


def sample():
    first = dict(sessions="1", sessions_mobile="0", sessions_total="1",
                 page_views="5", page_views_mobile="0", page_views_total="5",
                 order_items="1", volume="3", ad_order_quantity="1", clicks="1",
                 cvr="100.00", volume_cvr="300.00", ad_cvr="100.00")
    second = dict(EMPTY, sessions="8", sessions_mobile="23", sessions_total="31",
                  page_views="17", page_views_mobile="42", page_views_total="59", clicks="31")
    total = dict(sessions="9", sessions_mobile="23", sessions_total="32",
                 page_views="22", page_views_mobile="42", page_views_total="64",
                 order_items="1", volume="3", ad_order_quantity="1", clicks="32",
                 cvr="3.13", volume_cvr="9.38", ad_cvr="3.13")
    return response(observation(DAY-timedelta(days=1), "mcp", first),
                    observation(DAY, "openapi", second), summary=total)


@unittest.skipIf(trail.calendar.receipts.sync_playwright is None, "requires local Chromium")
class ProductTrafficUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        trail.ProductReviewTrail.setUpClass.__func__(cls)

    tearDown = trail.ProductReviewTrail.tearDown

    def at(self, name):
        return self.page.locator(f'[data-rs="traffic-{name}"]')

    def setUp(self):
        trail.calendar.receipts.ReceiptStatusUI.setUp(self)
        self.data = sample()
        self.page.evaluate("""([pin,pairs,child])=>{
          window.pin=pin;window.child=child;
          Object.assign(window.RuiyiFocus,{enabled:true,pairs,scope_id:pin.scope_id,
            parents:Object.keys(pairs),children:Object.values(pairs).flat()});
          const host=document.createElement('aside');host.id='asinDrawer';host.style.width='500px';
          host.innerHTML='<div id="waterfallList" style="width:416px"></div>';
          document.body.append(host);window.openDrawer=true;
          window.mount=()=>{
            const current={...window.pin};
            window.box=PilotProductTraffic.create({pin:current,child:window.child,active:()=>openDrawer&&
              ['store_id','release_id','role','start_date','end_date'].every(k=>current[k]===window.pin[k])});
            document.getElementById('waterfallList').replaceChildren(box);
          };
          window.options=[];
          const get=window.fetch;
          window.fetch=(url,q)=>{
            options.push([q.credentials,q.cache,q.redirect]);return get(url,q);
          };
          mount();
        }""", [PIN, trail.calendar.PAIRS, CHILD])
        self.open = self.at("trigger")
        self.panel = self.at("body")
        self.day = self.at("day")
        self.summary = self.at("summary")
        self.export = self.at("export")
        self.pick = self.at("date")

    def route(self, route):
        req = route.request
        if req.url == ORIGIN+"/workbench":
            return trail.calendar.receipts.ReceiptStatusUI.route(self, route)
        if req.method!="GET" or not req.url.startswith(ORIGIN+PATH+"?"):
            self.errors.append("unexpected request")
            return route.abort()
        self.calls.append(parse_qs(urlsplit(req.url).query, keep_blank_values=True))
        return route.fulfill(status=self.status,json=self.data)

    def show(self, data):
        self.data = data
        self.page.evaluate("""d=>{pin.start_date=d.start_date;pin.end_date=d.end_date;mount()}""", data)
        self.open.click()
        self.export.wait_for()

    def download(self):
        with self.page.expect_download() as pending:
            self.export.click()
        item = pending.value
        self.assertIsNone(item.failure())
        rows = list(csv.DictReader(io.StringIO(item.path().read_text("utf-8-sig"))))
        self.assertTrue(all(row["子 ASIN"]==CHILD and row["查看版本"]==str(PIN["release_id"])
                            and row["店铺"]==PIN["store_id"] for row in rows))
        return rows

    def test_scope_summary_half_up_and_daily_browser_values(self):
        self.assertEqual(self.calls, [])
        self.open.press("Enter")
        self.summary.wait_for()
        self.assertEqual(self.calls, [dict(store_id=[PIN["store_id"]],release_id=[str(PIN["release_id"])],
                         child_asin=[CHILD],start_date=[PIN["start_date"]],end_date=[PIN["end_date"]])])
        self.assertEqual(self.page.evaluate("options"), [["same-origin","no-store","error"]])
        text = self.summary.inner_text()
        self.assertIn("3.13%", text)
        self.assertIn("9.38%", text)
        self.assertNotIn("50.00%", text)
        self.assertEqual(self.summary.locator("table").first.locator("tbody tr").first.locator("td").all_inner_texts(),
                         ["32","9","23"])
        self.assertEqual(self.summary.locator("table").first.locator("tbody tr").last.locator("td").all_inner_texts(),
                         ["64","22","42"])
        self.assertFalse(self.day.is_visible())
        self.at("daily").click()
        self.assertTrue(self.day.is_visible())
        self.assertIn("OpenAPI", self.day.inner_text())
        self.assertEqual(self.pick.input_value(), PIN["end_date"])
        self.assertTrue(self.at("next").is_disabled())
        self.at("prev").click()
        self.assertTrue(self.at("prev").is_disabled())
        self.assertEqual(self.pick.input_value(), PIN["start_date"])
        self.assertIn("300.00%", self.day.inner_text())
        self.assertIn("MCP", self.day.inner_text())
        self.assertIn("2026-12-21 06:18:29 -08:00", self.day.inner_text())
        self.at("next").click()
        self.assertIn("0.00%", self.day.inner_text())
        self.at("period").click()
        self.assertTrue(self.summary.is_visible())
        self.assertEqual(self.page.evaluate("window.pin"), PIN)
        self.assertEqual(len(self.calls), 1)

    def test_single_day_keeps_missing_direct_zero_high_precision_and_denominator_zero(self):
        values = dict(EMPTY, sessions=None, sessions_total=None, page_views=None, page_views_total="74",
                      cvr=None, volume_cvr="2.51890293710005", ad_cvr="0.00")
        self.show(response(observation(DAY, "openapi", values)))
        self.assertFalse(self.pick.is_visible())
        self.assertFalse(self.summary.is_visible())
        text = self.day.inner_text()
        for marker in ("未返回","0.00%","分母为零","2.51890293710005%","74"):
            self.assertIn(marker,text)
        self.assertNotRegex(text, "251.89|NaN|undefined|null")
        self.assertNotIn("÷ 0",text)
        self.assertIn("领星原值",text)
        only, = self.download()
        self.assertEqual((only["订单转化率%"],only["销量转化率%"],only["广告转化率%"]),
                         ("","2.51890293710005","0.00"))
        self.assertEqual((only["会话数"],only["浏览器浏览量"],only["移动应用会话数"]),("","","0"))

    def test_multi_day_missing_count_withholds_only_affected_totals(self):
        data=sample()
        data["days"][0]["values"].update(sessions=None,order_items=None,clicks="0",ad_cvr=None)
        data["days"][1]["values"].update(clicks="0")
        data["summary"].update(sessions=None,order_items=None,clicks="0",cvr=None,ad_cvr=None)
        self.show(data)
        text=self.summary.inner_text()
        self.assertIn("缺值", text)
        self.assertIn("9.38%", text)
        self.assertIn("分母为零",text)
        self.assertNotIn("3.13%",text)
        self.at("daily").click()
        self.pick.fill(PIN["start_date"])
        self.assertIn("未返回", self.day.inner_text())
        self.assertIn("100.00%", self.day.inner_text())
        rows=self.download()
        self.assertEqual([r["美西业务日"] for r in rows],[PIN["start_date"],PIN["end_date"]])
        self.assertEqual([r["来源"] for r in rows],["MCP","OpenAPI"])
        self.assertEqual([r["订单转化率%"] for r in rows],["100.00","0"])
        self.assertEqual([r["浏览器会话数"] for r in rows],["","8"])

    def test_published_day_is_intraday_and_never_recomputes_absent_order_rate(self):
        data = sample()
        row = data["days"][0]
        row["day"] = PIN["published_at"][:10]
        row["received_at"] = PIN["product_received_at"]
        row["source"] = "openapi"
        row["values"]["cvr"] = None
        single = response(row)
        self.show(single)
        self.assertIn("盘中", self.panel.inner_text())
        self.assertIn("未返回", self.day.inner_text())
        self.assertEqual(self.download()[0]["订单转化率%"], "")
        self.data["summary"]["cvr"] = "100.00"
        self.page.evaluate("mount()")
        self.open.click()
        self.panel.get_by_role("alert").wait_for()
        self.assertEqual(self.day.count(), 0)
        self.assertFalse(self.export.is_visible())

    def test_cross_scope_invalid_initial_dates_and_disposed_retry_never_send(self):
        self.page.evaluate("""()=>{
          const test=over=>PilotProductTraffic.create({pin:{...pin,...over},child,active:()=>true});
          window.blocked=[test({store_id:'wrong'}),test({end_date:'2026-12-23'}),
              test({start_date:'2025-12-10'}),test({start_date:'2026-12-21',end_date:'2026-12-20'}),
              PilotProductTraffic.create({pin,child:'B0FOREIGN0',active:()=>true})];
        }""")
        self.assertTrue(self.page.evaluate("blocked.every(x=>x===null)"))
        self.assertEqual(self.calls, [])
        self.status = 503
        self.open.click()
        self.panel.get_by_role("button").wait_for()
        self.panel.get_by_role("button").evaluate("b=>{box.dispose();b.click()}")
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.panel.inner_text(), "")

    def test_large_annual_range_uses_one_visible_day_and_exports_all(self):
        n="9007199254740993"
        zero=dict(EMPTY,sessions=n,sessions_total=n,page_views=n,page_views_total=n,
                  cvr="0",volume_cvr="0",ad_cvr=None)
        total=dict(zero,sessions=str(int(n)*365),sessions_total=str(int(n)*365),
                   page_views=str(int(n)*365),page_views_total=str(int(n)*365))
        docs=[observation(DAY-timedelta(days=i),"openapi",zero) for i in reversed(range(365))]
        self.show(response(*docs,summary=total))
        self.assertIn(f"{int(n)*365:,}",self.summary.inner_text())
        self.at("daily").click()
        self.pick.fill("2026-03-08")
        self.assertIn("2026-03-09 06:18:29 -07:00", self.day.inner_text())
        self.pick.fill("2026-11-01")
        self.assertIn("2026-11-02 06:18:29 -08:00", self.day.inner_text())
        self.assertLess(self.panel.locator("tr").count(), 16)
        self.assertTrue(self.panel.evaluate("""n=>[n,...n.querySelectorAll('table,th,td,input,button')]
             .every(el=>el.scrollWidth<=el.clientWidth+1)"""))
        rows = self.download()
        self.assertEqual(len(rows),365)
        self.assertEqual(rows[0]["美西业务日"],"2025-12-22")
        self.assertEqual(rows[-1]["美西业务日"],"2026-12-21")
        self.assertTrue(all(len(r)==22 and r["浏览器会话数"]==n for r in rows))
        self.assertEqual(len(self.calls),1)

    def test_wrong_binding_incomplete_days_and_bad_totals_fail_closed(self):
        faults = [
            lambda d:d.update(release_id=d["release_id"]-1),
            lambda d:d.update(child_asin=trail.OTHER),
            lambda d:d.update(store_id="OTHER"),
            lambda d:d.update(timezone="UTC"),
            lambda d:d.update(start_date=PIN["end_date"]),
            lambda d:d.update(stage="verified"),
            lambda d:d.update(basis="source"),
            lambda d:d["days"].pop(),
            lambda d:d["days"].reverse(),
            lambda d:d["days"][1].update(day=PIN["start_date"]),
            lambda d:d["days"][0].update(received_at="2026-12-21T01:10:00-07:00"),
            lambda d:d["days"][1].update(received_at="2026-12-22T08:06:18-08:00"),
            lambda d:d["days"][0].update(received_at="2026-12-20T16:19:05-08:00"),
            lambda d:d["days"][0].update(source="constructor"),
            lambda d:d["days"][0]["values"].update(unit_session_percentage="99"),
            lambda d:d["days"][0]["values"].pop("sessions"),
            lambda d:d["days"][0]["values"].update(sessions="1.00"),
            lambda d:d["days"][0]["values"].update(sessions="9999999999999999999999"),
            lambda d:d["days"][0]["values"].update(cvr="-1"),
            lambda d:d["days"][0]["values"].update(cvr=100),
            lambda d:d["days"][0]["values"].update(volume_cvr="=PRIVATE()"),
            lambda d:d["days"][0]["values"].update(cvr="1e5"),
            lambda d:d["days"][0]["values"].update(sessions_mobile="1"),
            lambda d:d["summary"].update(page_views_total="32"),
            lambda d:d["summary"].update(cvr="3.12"),
            lambda d:d["summary"].update(volume_cvr="9.37"),
            lambda d:d["summary"].update(ad_cvr=None),
            lambda d:d["summary"].update(sessions_total=None),
        ]
        for i, change in enumerate(faults):
            with self.subTest(index=i):
                self.data = sample()
                change(self.data)
                self.page.evaluate("mount()")
                self.open.click()
                self.panel.get_by_role("alert").wait_for()
                self.assertFalse(self.export.is_visible())
                self.assertNotIn("PRIVATE",self.page.content())
                self.assertEqual(self.panel.locator("table").count(),0)

    def test_late_response_rollover_and_old_download_are_inert(self):
        p=self.page
        self.open.click()
        self.export.wait_for()
        p.evaluate("""()=>{
          window.saved=document.querySelector('[data-rs=traffic-export]');
          window.saves=0;URL.createObjectURL=()=>{saves++;return 'blob:invalid'};
          const get=fetch;
          window.fetch=async(url,opts)=>{
            const r=await get(url,opts);
            const data=await r.json();
            return {ok:true,json:()=>new Promise(resolve=>{
              window.done=()=>resolve(data);window.prevSignal=opts.signal;
            })};
          };
        }""")
        self.open.click()
        p.wait_for_function("()=>!box.open")
        p.evaluate("saved.click()")
        self.assertEqual(p.evaluate("saves"),0)
        for action in ("box.open=false","box.dispose()", "mount()", "pin.release_id++", "window.child='B0QA999999';mount()"):
            p.evaluate("()=>{delete window.done;mount()}")
            self.open.click()
            p.wait_for_function("typeof done==='function'")
            p.evaluate("()=>{"+action+";done()}")
            p.evaluate("()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
            self.assertFalse(self.export.is_visible())
            self.assertEqual(self.panel.count() and self.panel.locator("table").count(),0)
        self.assertTrue(p.evaluate("box===null"))

    def test_expired_version_no_retry_and_local_read_failure_can_retry(self):
        for status in (401,403,409,503):
            self.status=status
            self.page.evaluate("mount()")
            self.open.click()
            self.panel.get_by_role("alert").wait_for()
            self.assertFalse(self.export.is_visible())
            self.assertEqual(self.panel.get_by_role("button").count(),int(status==503))
        self.status=200
        self.panel.get_by_role("button").click()
        self.export.wait_for()
        self.assertEqual(len(self.calls),5)
