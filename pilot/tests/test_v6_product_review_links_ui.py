"""PC single-product historical version links and exact-day review prefill."""
import unittest
from urllib.parse import parse_qs, urlsplit

import test_v6_product_rolling_ui as rolling


trail = rolling.trail
DAY, PRIOR, LAST = rolling.DAY, rolling.PRIOR, rolling.NEXT


@unittest.skipIf(trail.calendar.receipts.sync_playwright is None, "requires local Chromium")
class ProductReviewLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rolling.ProductRollingUI.setUpClass.__func__(cls)

    at = rolling.ProductRollingUI.at
    route = rolling.ProductRollingUI.route
    setUp = rolling.ProductRollingUI.setUp
    tearDown = rolling.ProductRollingUI.tearDown
    download = rolling.ProductRollingUI.download

    def show(self, role="viewer", pinned=False, first=PRIOR, last=DAY):
        self.page.evaluate("""options=>{
          const {role,child,bounds}=options;
          window.pin={...pin,role,historyPinned:bounds.pinned};
          window.prefills=[];
          document.getElementById('waterfallList').replaceChildren(PilotProductTrail.create({
            pin:{...pin},child,active:()=>openDrawer,reviewBounds:bounds,
            onReviewDay:day=>prefills.push(day)
          }));
        }""", dict(role=role, child=trail.CHILD, bounds=dict(first=first, last=last, pinned=pinned)))
        self.summary.click()
        self.pick.wait_for()

    def check_link(self, link, day, release=None):
        target = urlsplit(link.evaluate("a=>a.href"))
        self.assertEqual((target.scheme, target.netloc, target.path, target.fragment),
                         ("https", "workbench.invalid", "/workbench", ""))
        query = dict(view=["overview"], detail=[trail.CHILD], start_date=[day], end_date=[day])
        if release is not None:
            query["release_id"] = [str(release)]
        self.assertEqual(parse_qs(target.query), query)
        self.assertEqual(link.get_attribute("target"), "_blank")
        self.assertEqual(set(link.get_attribute("rel").split()), {"noopener", "noreferrer"})

    def test_review_and_rolling_links_never_inherit_the_full_interval(self):
        self.show()
        for root, left, right in ((self.entries.first, 15, 16), (self.entries.nth(1), 14, 15),
                                  (self.points.first, 10, 11), (self.points.last, 9, 10)):
            self.check_link(root.locator("[data-rs=trail-before]"), DAY, 1000000000+left)
            self.check_link(root.locator("[data-rs=trail-after]"), DAY, 1000000000+right)
        # A same-release result has just one destination.
        self.assertEqual(self.entries.last.locator("a").count(), 1)
        self.check_link(self.entries.last.locator("a"), DAY, 1000000012)
        self.assertEqual(self.at("trail-review-day").count(), 0)
        self.assertEqual(self.at("trail-review-latest").count(), 0)
        self.assertTrue(self.body.evaluate("""n=>{
          for(const row of n.querySelectorAll('details'))row.open=true;
          return [n,...n.querySelectorAll('.rs-trail-versions,.rs-clock,table,td,th')]
            .every(el=>el.clientWidth>0&&el.scrollWidth<=el.clientWidth+1);
        }"""))
        self.assertEqual(len(self.calls), 1)

    def test_exact_day_prefill_is_admin_only_and_expired_buttons_do_nothing(self):
        self.show(role="admin")
        button = self.at("trail-review-day")
        button.evaluate("b=>{window.oldReview=b}")
        button.click()
        self.pick.fill(PRIOR)
        self.entries.first.wait_for()
        self.page.evaluate("oldReview.click()")
        button.click()
        self.assertEqual(self.page.evaluate("prefills"), [DAY, PRIOR])
        self.assertEqual(self.page.evaluate("[pin.start_date,pin.end_date]"),
                         [trail.PIN["start_date"], trail.PIN["end_date"]])
        self.pick.fill(LAST)
        self.points.first.wait_for()
        self.assertFalse(button.count())
        self.assertFalse(self.at("trail-review-latest").count())
        self.show(role="admin", first=LAST, last=LAST)
        self.assertFalse(button.count())
        self.show(role="operator")
        self.assertFalse(button.count())
        self.assertFalse(self.at("trail-review-latest").count())

    def test_pinned_open_latest_preserves_child_and_day_and_never_runs_a_review(self):
        self.show(role="admin", pinned=True)
        self.assertFalse(self.at("trail-review-day").count())
        link = self.at("trail-review-latest")
        self.check_link(link, DAY)
        self.pick.fill(PRIOR)
        link.wait_for()
        self.check_link(link, PRIOR)
        self.assertEqual(self.page.evaluate("prefills"), [])
        self.assertEqual([c.get("report_date") for c in self.calls], [None, [PRIOR]])

    def test_late_actions_are_disabled_after_day_role_or_release_changes(self):
        self.show(role="admin")
        before = self.at("trail-before").first
        before.evaluate("a=>{window.oldLink=a}")
        self.pick.fill(PRIOR)
        self.entries.first.wait_for()
        self.assertTrue(self.page.evaluate("""()=>['click','auxclick'].every(name=>
          !oldLink.dispatchEvent(new Event(name,{cancelable:true})))"""))
        self.page.evaluate("pin.role='viewer'")
        self.at("trail-review-day").click()
        self.assertEqual(self.page.evaluate("prefills"), [])
        self.page.evaluate("()=>{pin.role='admin';pin.release_id++}")
        self.assertFalse(self.at("trail-after").first.evaluate(
            "a=>a.dispatchEvent(new Event('click',{cancelable:true}))"))
        self.at("trail-review-day").click()
        self.assertEqual(self.page.evaluate("prefills"), [])

    def test_zero_denominator_notes_are_per_metric_and_side_without_recalculation(self):
        self.show()
        self.assertFalse(self.entries.locator(".rs-basis-note").count())
        before = self.points.last.locator("[data-metric=acos] td").first
        self.assertIn("100.00%", before.text_content())
        self.assertIn("广告销售额为零", before.text_content())
        self.assertFalse(self.points.last.locator("[data-metric=acos] td").last.locator(".rs-basis-note").count())
        notes = [r for r in self.download() if r["核对前口径提示"] or r["核对后口径提示"]]
        self.assertEqual(len(notes), 1)
        record, = notes
        self.assertEqual((record["复核类型"], record["字段"], record["核对前"], record["核对后"]),
                         ("滚动更新", "ACOS", "100", "20"))
        self.assertIn("领星直返", record["核对前口径提示"])
        self.assertEqual(record["核对后口径提示"], "")
        previous = self.payloads[PRIOR]["items"][0]
        for side in (previous["before"], previous["after"]):
            side.update(amount="0.00", spend="0", ad_sales_amount="0.00", acos=None, tacos="0", roas="0")
        self.pick.fill(PRIOR)
        self.entries.first.wait_for()
        report = {r["字段"]: r for r in self.download()}
        for col in ("核对前口径提示", "核对后口径提示"):
            self.assertEqual(report["ACOS"][col], "")
            self.assertIn("销售额为零", report["TACOS"][col])
            self.assertIn("广告花费为零", report["ROAS"][col])
        self.assertEqual((report["ACOS"]["核对前"], report["ROAS"]["核对后"]), ("", "0"))

    def test_version_published_before_business_day_cannot_offer_a_link(self):
        self.payloads[DAY]["items"][0]["before_published_at"] = "2026-12-12T14:00:00-08:00"
        self.summary.click()
        self.body.get_by_role("alert").wait_for()
        self.assertFalse(self.body.locator("a").count())
        self.assertFalse(self.export.is_visible())
