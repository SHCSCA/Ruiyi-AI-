"""PC-only tests for a product's rolling snapshots and independent approved reviews."""
from copy import deepcopy
import csv
from datetime import date, timedelta
import io
import unittest

import test_v6_product_review_trail_ui as trail


DAY, PRIOR, NEXT = trail.DAY, trail.PRIOR, trail.PIN["end_date"]


def rolling(day):
    # The last D+2 snapshot supplies the unchanged amounts seen by the
    # D+3 review. No rolling entry has a review timestamp or checkpoint.
    original = dict(amount="80.00", spend="4.00", ad_sales_amount="0.00", acos="100", tacos="5", roas="0")
    middle = dict(original, ad_sales_amount="20.00", acos="20", roas="5")
    final = dict(middle, amount="100.00", spend="5.00", acos="25", roas="4")
    dates = [str(date.fromisoformat(day)+timedelta(days=i)) for i in range(3)]

    def point(i, old, new):
        left = (9+i, dates[i]+"T06:22:23")
        right = (10+i, dates[i+1]+"T06:22:23")
        fields = trail.entry(0, day, left[1], left, right, old, new)
        for k in ("checkpoint", "run_day", "checked_at"):
            del fields[k]
        return dict(fields, before_received_at=dates[i]+"T06:22:11-08:00",
                    after_received_at=dates[i+1]+"T06:22:11-08:00")

    return [point(1, middle, final), point(0, original, middle)]


def payload(day=DAY):
    result = trail.history(day)
    days = [NEXT, DAY]
    result.update(rolling_dates=days,
                  rolling=dict(status="ready" if day in days else "empty",
                               items=rolling(day) if day in days else []))
    return result


@unittest.skipIf(trail.calendar.receipts.sync_playwright is None, "requires local Chromium")
class ProductRollingUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        trail.ProductReviewTrail.setUpClass.__func__(cls)

    at = trail.ProductReviewTrail.at
    route = trail.ProductReviewTrail.route
    tearDown = trail.ProductReviewTrail.tearDown

    def setUp(self):
        trail.ProductReviewTrail.setUp(self)
        self.points = self.at("rolling-entry")
        self.payloads = {d: payload(d) for d in (PRIOR, DAY, NEXT)}

    def show(self, data):
        self.payloads[DAY] = data
        self.page.evaluate("mount()")
        self.summary.click()
        self.page.wait_for_function("""()=> {
          const n=document.querySelector('[data-rs=trail-body]');
          return n && !n.hasAttribute('aria-busy') && n.innerText.trim().length>0;
        }""")

    def download(self):
        with self.page.expect_download() as pending:
            self.export.click()
        file = pending.value
        self.assertIsNone(file.failure())
        return list(csv.DictReader(io.StringIO(file.path().read_text("utf-8-sig"))))

    def test_rolling_only_dates_keep_receipts_and_no_approval(self):
        self.assertEqual(self.calls, [])
        self.show(payload(NEXT))
        self.assertEqual(self.pick.input_value(), NEXT)
        self.assertEqual(self.entries.count(), 0)
        self.assertEqual(self.points.count(), 2)
        text = self.points.first.text_content()
        for key in ("滚动更新", "F-10", "F-11", "06:22:11", "06:22:23", "$5.00"):
            self.assertIn(key, text)
        self.assertNotRegex(text, r"人工复核|专项核对|D\+3|D\+8|NaN|undefined|null")
        rows = self.download()
        self.assertEqual(len(rows), 12)
        self.assertEqual({r["复核类型"] for r in rows}, {"滚动更新"})
        self.assertEqual({r["美西业务日"] for r in rows}, {NEXT})
        self.assertEqual({r["子 ASIN"] for r in rows}, {trail.CHILD})
        self.assertEqual({(r["前版"],r["后版"]) for r in rows},
                         {("1000000009","1000000010"),("1000000010","1000000011")})
        self.assertEqual(len(self.calls), 1)

    def test_both_sources_keep_independent_rows_amounts_and_export(self):
        self.show(payload())
        self.assertEqual(self.entries.count(), 4)
        self.assertEqual(self.points.count(), 2)
        self.assertNotIn("滚动更新", self.entries.first.text_content())
        self.assertTrue(self.body.evaluate("""n=>{
          for(const row of n.querySelectorAll('details'))row.open=true;
          return [n,...n.querySelectorAll('table,summary,td,th,.rs-clock,.rs-trail-actions')]
            .every(el=>el.clientWidth>0&&el.scrollWidth<=el.clientWidth+1);
        }"""))
        rows = self.download()
        self.assertEqual(len(rows), 26 + 12)
        updates = [r for r in rows if r["复核类型"]=="滚动更新"]
        self.assertEqual(len(updates), 12)
        self.assertEqual(sum(r["复核类型"]=="人工复核" for r in rows), 6)
        self.assertEqual([(r["核对前"],r["核对后"]) for r in updates if r["字段"]=="ACOS"],
                         [("20","25"),("100","20")])
        self.assertEqual({r["美西业务日"] for r in rows}, {DAY})
        self.assertNotIn(trail.OTHER, str(rows))

    def test_long_rolling_series_surfaces_amount_change_without_dropping_other_rows(self):
        d=payload(NEXT)
        latest,first=d["rolling"]["items"]
        before=first["before"]
        extra=[]
        for i in range(6):
            t=deepcopy(first)
            t.update(from_id=1000000003+i,to_id=1000000004+i,before=before,after=before,
                     fields=[trail.calendar.field("impressions","曝光","number",str(i),str(i+1))])
            for prefix,h in (("before",i),("after",i+1)):
                t[prefix+"_received_at"]=f"{NEXT}T{h:02d}:22:11-08:00"
                t[prefix+"_published_at"]=f"{NEXT}T{h:02d}:22:23-08:00"
            extra.append(t)
        d["rolling"]["items"]=[latest,first,*reversed(extra)]
        self.show(d)
        self.assertEqual(self.points.count(),2)
        self.assertEqual(len(self.download()),54)
        self.at("rolling-filter").click()
        self.assertEqual(self.points.count(),8)
        self.at("rolling-filter").click()
        self.assertEqual(self.points.count(),2)
        self.assertEqual(len(self.download()),54)

    def test_pacific_fall_back_orders_observations_by_instant(self):
        day = "2026-11-01"
        self.page.evaluate("d=>{pin.start_date=d;pin.end_date=d}", day)
        data = payload(NEXT)
        item = data["rolling"]["items"][-1]
        item.update(before_received_at=day+"T01:50:05-07:00",
                    before_published_at=day+"T01:51:10-07:00",
                    after_received_at=day+"T01:03:02-08:00",
                    after_published_at=day+"T01:05:33-08:00")
        data.update(start_date=day, end_date=day, report_date=day, rolling_dates=[day],
                    review_dates=[], rolling=dict(status="ready", items=[item]))
        self.show(data)
        self.assertEqual(self.points.count(), 1)
        text = self.points.first.text_content()
        for value in ("01:50:05", "01:03:02", "-07:00", "-08:00"):
            self.assertIn(value, text)
        self.assertEqual(self.entries.count(), 0)
        self.assertEqual({r["美西业务日"] for r in self.download()}, {day})

    def test_no_rolling_coverage_still_shows_verified_history(self):
        for state in ("old_client", "empty", "unverified"):
            with self.subTest(state=state):
                d = trail.history()
                if state!="old_client":
                    d.update(rolling_dates=[], rolling=dict(status=state, items=[]))
                self.show(d)
                self.assertEqual(self.points.count(), 0)
                self.assertEqual(self.entries.count(), 4)
                self.assertIn("$40.00", self.entries.first.text_content())
                rows = self.download()
                self.assertEqual(len(rows), 26)
                self.assertNotIn("滚动更新", {r["复核类型"] for r in rows})

    def test_rolling_day_cannot_be_replaced_by_another_day_or_product(self):
        for key, value in (("report_date", DAY), ("child_asin", trail.OTHER),
                           ("release_id", trail.PIN["release_id"]-1)):
            with self.subTest(key=key):
                self.show(payload())
                self.payloads[NEXT] = dict(payload(NEXT), **{key: value})
                self.pick.fill(NEXT)
                self.body.get_by_role("alert").wait_for()
                self.assertEqual(self.points.count(), 0)
                self.assertEqual(self.entries.count(), 0)
                self.assertFalse(self.export.is_visible())
                self.assertNotIn("$80.00", self.body.text_content())

    def test_union_of_dates_in_both_directions_and_stale_download(self):
        self.show(payload())
        self.assertEqual(self.at("trail-quick").count(), 2)
        self.export.evaluate("e=>window.oldExport=e")
        self.at("trail-quick").first.click()
        self.page.wait_for_function("()=>document.querySelector('[data-rs=trail-date]')?.value==='2026-12-12'")
        self.assertEqual(self.entries.count(), 1)
        self.assertEqual(self.points.count(), 0)
        self.at("trail-quick").last.click()
        self.points.first.wait_for()
        self.assertEqual(self.pick.input_value(), DAY)
        self.at("trail-quick").last.click()
        self.page.wait_for_function("()=>document.querySelector('[data-rs=trail-date]')?.value==='2026-12-14'")
        self.assertEqual(self.entries.count(), 0)
        self.assertEqual(self.points.count(), 2)
        self.assertEqual([a.get("report_date") for a in self.calls], [None,[PRIOR],[DAY],[NEXT]])
        self.assertEqual(self.page.evaluate("""()=>{
          let calls=0;URL.createObjectURL=()=>{calls++;return 'blob:invalid'};
          oldExport.click();return calls;
        }"""), 0)

    def test_wrong_day_or_future_rolling_entries_cannot_leak(self):
        for i, alter in enumerate((
            lambda d:d["rolling"]["items"][0].update(to_id=trail.PIN["release_id"]+1),
            lambda d:d["rolling"]["items"][0].update(after_received_at="2026-12-23T10:00:00-08:00"),
            lambda d:d["rolling"]["items"][1].update(before_received_at="2026-12-12T10:00:00-08:00"),
            lambda d:d["rolling"]["items"][0].update(after_published_at="2026-12-16T10:00:00-08:00"),
            lambda d:d["rolling"]["items"][1].update(before_received_at="2026-12-13T06:22:11-07:00"),
            lambda d:d["rolling"]["items"][1].update(after_received_at="2026-12-14T06:22:24-08:00"),
            lambda d:d["rolling"]["items"][0]["fields"][0].update(after="123456789.00"),
            lambda d:d["rolling"]["items"][0]["fields"].pop(0),
            lambda d:d["rolling"]["items"][0]["before"].update(acos="0.2"),
            lambda d:d["rolling"]["items"][0]["fields"][0].update(label="PRIVATE"),
            lambda d:d["rolling"]["items"].reverse(),
            lambda d:d["rolling"]["items"].append(deepcopy(d["rolling"]["items"][1])),
            lambda d:d.update(rolling_dates=[NEXT,NEXT,DAY]),
            lambda d:d.update(rolling_dates=[NEXT]),
        )):
            with self.subTest(index=i):
                d = payload()
                alter(d)
                self.show(d)
                self.assertEqual(self.points.count(), 0)
                self.assertNotIn("123456789",self.body.text_content())
                self.assertNotIn("PRIVATE",self.body.text_content())
                if self.export.is_visible():
                    self.assertFalse(any(r["复核类型"]=="滚动更新" for r in self.download()))

    def test_late_rolling_reply_after_day_switch_does_not_overwrite_reopened_view(self):
        self.show(payload())
        self.page.evaluate("""()=>{
          const get=window.fetch;
          window.fetch=async(url,opts)=>{
            const r=await get(url,opts);
            if(new URL(url,location.href).searchParams.get('report_date')!=='2026-12-14')return r;
            const data=await r.json();
            return {ok:true,json:()=>new Promise(resolve=>{
              window.delayed=()=>resolve(data);window.previousSignal=opts.signal;
            })};
          };
        }""")
        self.pick.fill(NEXT)
        self.page.wait_for_function("typeof window.delayed==='function'")
        self.summary.click()
        self.page.wait_for_function("previousSignal.aborted")
        self.summary.click()
        self.entries.first.wait_for()
        self.page.evaluate("delayed()")
        self.page.evaluate("()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
        self.assertEqual(self.pick.input_value(), DAY)
        self.assertEqual(self.entries.count(), 4)
        self.assertEqual(self.points.count(), 2)
        self.assertEqual(len(self.calls),3)
