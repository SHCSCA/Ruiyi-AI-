"""Offline PC checks for exact product pairs at an automatic review checkpoint."""
import csv
from decimal import Decimal
import io
import unittest
from urllib.parse import parse_qs, urlsplit

import test_v6_review_calendar_ui as calendar


PAIRS = calendar.PAIRS
RUN = calendar.YESTERDAY
DAY = "2026-12-13"  # business day for D+8, distinct from both the review and publication day
BEFORE, AFTER = 1000000014, 1000000015
MEMBERS = {child: parent for parent, children in PAIRS.items() for child in children}


def paired_review():
    result = calendar.review(RUN)
    for item in result["items"]:
        if item["status"] not in ("revised", "unchanged"):
            continue
        item["before_published_at"] = RUN+"T18:38:50-08:00"
        item["after_published_at"] = (item["before_published_at"] if item["from_id"] == item["to_id"]
                                      else RUN+"T18:43:30-08:00")
        pairs = item["products"] = []
        for child, parent in MEMBERS.items():
            before = dict(amount="0.00", spend="0.00", ad_sales_amount="0.00",
                          order_items="0", volume="0", clicks=None, ad_order_quantity=None,
                          ads_sales_volume_quantity=None, acos=None, tacos=None, roas=None)
            after = before.copy()
            if child == calendar.CHILD and item["status"] == "revised":
                before.update(spend="8.503", ad_sales_amount="10", clicks="10", acos="85.03", roas="1.18")
                after.update(spend="7.500", ad_sales_amount="12.13", clicks="10", acos="61.83", roas="1.62")
            pairs.append(dict(parent_asin=parent, child_asin=child, before=before, after=after))
    return result


@unittest.skipIf(calendar.receipts.sync_playwright is None, "requires local Playwright")
class ReviewExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        calendar.ReviewCalendar.setUpClass.__func__(cls)

    setUp = calendar.ReviewCalendar.setUp
    route = calendar.ReviewCalendar.route
    tearDown = calendar.ReviewCalendar.tearDown
    start = calendar.ReviewCalendar.start

    def show(self, payload):
        self.payloads[RUN] = payload
        self.start()
        self.assertEqual(self.calendar.locator('[data-rs="export-pairs"]:enabled').count(), 0)
        self.day.fill(RUN)
        self.calendar.get_by_text("已修订", exact=True).wait_for()

    def button(self, checkpoint=8):
        return self.calendar.locator(f'[data-checkpoint="{checkpoint}"] [data-rs="export-pairs"]')

    def download(self, checkpoint):
        with self.page.expect_download() as pending:
            self.button(checkpoint).click()
        item = pending.value
        self.assertIsNone(item.failure())
        self.assertTrue(item.suggested_filename.endswith(".csv"))
        rows = list(csv.DictReader(io.StringIO(item.path().read_text(encoding="utf-8-sig"))))
        self.assertEqual(len(rows), 28)
        by_child = {row["子 ASIN"]: row for row in rows}
        self.assertEqual({child: row["父 ASIN"] for child, row in by_child.items()}, MEMBERS)
        return by_child

    def test_exact_business_day_versions_values_and_nulls_without_other_reads(self):
        self.show(paired_review())
        for k in (15, 60):
            self.assertEqual(self.button(k).count(), 0)
        self.assertEqual(self.button().inner_text(), "导出对照")
        revised = self.download(8)
        for row in revised.values():
            self.assertEqual(row["店铺"], calendar.PIN["store_id"])
            self.assertEqual((row["美西业务日"], row["复核执行日"]), (DAY, RUN))
            self.assertEqual("D+8", row["复核节点"])
            self.assertEqual((row["修订前版本"], row["修订后版本"]), (str(BEFORE), str(AFTER)))
            self.assertEqual((row["查看版本"], row["币种"]), (str(calendar.PIN["release_id"]), "USD"))
            self.assertEqual(row["修订前发布时间（美西）"], RUN+"T18:38:50-08:00")
            self.assertEqual(row["修订后发布时间（美西）"], RUN+"T18:43:30-08:00")
            self.assertEqual(row["核对时间（美西）"], RUN+"T18:42:16-08:00")
        first = revised[calendar.CHILD]
        self.assertEqual(Decimal(first["广告花费（前）"]), Decimal("8.503"))
        self.assertEqual(Decimal(first["广告花费（后）"]), Decimal("7.500"))
        self.assertEqual(Decimal(first["广告花费净变化"]), Decimal("-1.003"))
        self.assertEqual(Decimal(first["ACOS%（前）"]), Decimal("85.03"))
        self.assertEqual(Decimal(first["ROAS（后）"]), Decimal("1.62"))
        for key in ("广告花费", "SP 花费", "广告销售额", "ACOS", "ROAS", "MSKU"):
            self.assertIn(key, first["变动字段"])
        self.assertIn("曝光", revised[PAIRS["P0QA000001"][0]]["变动字段"])
        sibling = revised[PAIRS["P0QA000000"][1]]
        self.assertEqual(sibling["ACOS%（前）"], "")
        self.assertEqual(sibling["ROAS（后）"], "")
        self.assertEqual(Decimal(sibling["广告花费净变化"]), 0)
        unchanged = self.download(3)
        self.assertEqual({r["美西业务日"] for r in unchanged.values()}, {"2026-12-18"})
        self.assertTrue(all(r["修订前版本"] == r["修订后版本"] == str(BEFORE) for r in unchanged.values()))
        self.assertEqual((len(self.calls), len(self.review_calls)), (1, 2))

    def test_detail_links_are_per_changed_product_and_pinned_to_each_snapshot(self):
        payload = paired_review()
        self.show(payload)
        self.calendar.get_by_role("button", name=DAY+" 修订明细").click()
        for side, release in (("before", BEFORE), ("after", AFTER)):
            urls = self.calendar.locator(f'a[data-rs="{side}"]').evaluate_all("a=>a.map(el=>el.href)")
            self.assertEqual(len(urls), 2)
            seen = set()
            for url in urls:
                path = urlsplit(url)
                self.assertEqual(f"{path.scheme}://{path.netloc}{path.path}", calendar.receipts.ORIGIN+"/workbench")
                q = parse_qs(path.query)
                child, = q["detail"]
                seen.add(child)
                self.assertEqual(q, dict(view=["overview"], detail=[child], release_id=[str(release)],
                                         start_date=[DAY], end_date=[DAY]))
            self.assertEqual(seen, {change["child_asin"] for change in payload["items"][1]["changes"]})
        for width in (1280, 1366, 1540):
            self.page.set_viewport_size({"width": width, "height": 800})
            self.assertTrue(self.dialog.evaluate("""dialog=>[dialog,...dialog.querySelectorAll('.rs-change-list')]
                .every(e=>e.scrollWidth<=e.clientWidth+1)"""), width)
        self.assertEqual(self.page.evaluate("window.pin"), calendar.PIN)
        # Check cancellation without following a historical link or touching a remote page.
        link = self.calendar.locator('a[data-rs="before"]').first
        self.assertTrue(link.evaluate("""a=>{
          const test=()=>!a.dispatchEvent(new Event("click",{cancelable:true}));
          if(test() || a.target!=="_blank" || !a.relList.contains("noopener"))return false;
          window.pin={...pin,release_id:pin.release_id+1};
          return test();
        }"""))

    def test_old_calendar_without_product_pairs_keeps_changes_but_never_downloads(self):
        self.show(calendar.review(RUN))
        self.assertEqual(self.calendar.locator('[data-rs="export-pairs"]:enabled').count(), 0)
        self.calendar.get_by_role("button", name=DAY+" 修订明细").click()
        self.assertIn("$8.503", self.calendar.locator(".rs-change-list").inner_text())

    def test_zero_net_retains_both_opposing_changes_at_full_precision(self):
        data = paired_review()
        checkpoint = data["items"][1]
        sibling = checkpoint["products"][1]
        old, new = "4.002000000000000001", "5.005000000000000001"
        sibling["before"]["spend"] = old
        sibling["after"]["spend"] = new
        checkpoint["changes"].append(dict(
            parent_asin=sibling["parent_asin"], child_asin=sibling["child_asin"],
            fields=[calendar.field("spend", "广告花费", "USD", old, new)]))
        checkpoint["net"]["spend"] = "0.00"
        self.show(data)
        rows = self.download(8)
        revised = rows[sibling["child_asin"]]
        self.assertEqual(Decimal(revised["广告花费（前）"]), Decimal(old))
        self.assertEqual(Decimal(revised["广告花费（后）"]), Decimal(new))
        self.assertEqual(Decimal(revised["广告花费净变化"]), Decimal("1.003"))
        self.assertEqual(sum(Decimal(row["广告花费净变化"]) for row in rows.values()), 0)

    def test_incomplete_wrong_or_undisclosed_products_never_reach_export(self):
        faults = [
            lambda rows: rows.pop(),
            lambda rows: rows.__setitem__(27, rows[26]),
            lambda rows: rows[0].update(parent_asin="P0QA000003"),
            lambda rows: rows[0].update(child_asin="B0PRIVATE0"),
            lambda rows: rows[0]["before"].update(spend="8.50"),
            lambda rows: rows[0]["after"].update(acos="0.6183"),
            lambda rows: rows[1]["before"].update(order_items=None),
            lambda rows: rows[1]["before"].pop("clicks"),
            lambda rows: rows[1]["after"].update(spend="1"),
            lambda rows: rows[2]["before"].update(roas="=1+1"),
            lambda rows: rows[3]["before"].update(amount=None),
            lambda rows: rows[0].pop("after"),
        ]
        self.start()
        for i, mutate in enumerate(faults):
            with self.subTest(case=i):
                d = self.payloads[RUN] = paired_review()
                mutate(d["items"][1]["products"])
                if i == 0:
                    self.day.fill(RUN)
                else:
                    self.dialog.get_by_role("button", name="重新读取").click()
                self.dialog.get_by_role("alert").wait_for()
                self.assertEqual(self.dialog.locator('[data-rs="export-pairs"]:enabled').count(), 0)
                self.assertNotIn("B0PRIVATE0", self.dialog.inner_text())
                self.assertNotIn("=1+1", self.dialog.inner_text())

    def test_publication_clocks_must_match_pacific_review_and_version_order(self):
        self.start()
        for i, (index, key, value) in enumerate([
            (1, "before_published_at", RUN+"T18:42:17-08:00"),
            (1, "after_published_at", RUN+"T18:42:15-08:00"),
            (1, "after_published_at", calendar.TODAY+"T08:06:18-08:00"),
            (1, "after_published_at", RUN+"T18:43:30-07:00"),
            (0, "after_published_at", RUN+"T18:38:51-08:00"),
        ]):
            with self.subTest(index=index, field=key, value=value):
                d = self.payloads[RUN] = paired_review()
                d["items"][index][key] = value
                if i == 0:
                    self.day.fill(RUN)
                else:
                    self.dialog.get_by_role("button", name="重新读取").click()
                self.dialog.get_by_role("alert").wait_for()
                self.assertEqual(self.dialog.locator('[data-rs="export-pairs"]:enabled').count(), 0)

    def test_previous_day_and_release_cannot_start_an_export(self):
        self.show(paired_review())
        self.page.evaluate("""()=>{
            window.attempts=0;
            const save=URL.createObjectURL.bind(URL);
            URL.createObjectURL=b=>{attempts++;return save(b)};
        }""")
        self.button().evaluate("el=>window.oldButton=el")
        self.day.fill(calendar.TODAY)
        self.calendar.get_by_text("未到计划时间").first.wait_for()
        self.page.evaluate("oldButton.click()")
        self.assertEqual(self.page.evaluate("attempts"), 0)
        self.day.fill(RUN)
        self.button().evaluate("el=>window.oldButton=el")
        self.page.evaluate("""()=>{
            window.pin={...pin,release_id:pin.release_id+1};
            oldButton.click();
            dispatchEvent(new Event('pilot-v6-context'));
        }""")
        self.page.locator(".rs-dialog").wait_for(state="detached")
        self.page.evaluate("oldButton.click()")
        self.assertEqual(self.page.evaluate("attempts"), 0)
