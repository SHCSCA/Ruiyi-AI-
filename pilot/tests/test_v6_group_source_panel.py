"""Offline PC checks for an explicit-window SP group's six source receipts."""
from copy import deepcopy
import csv
import io
import unittest

import test_v6_group_compare_ui as comparison


DAY = "2026-12-14"
STAMP = "2026-12-21T09:00:00.654321-08:00"
SOURCE = "b" * 64


def fixture(window=7):
    data = comparison.fixture(window)
    d = data["d"]
    if window is None:
        return data
    d["source_digest"] = SOURCE
    d["targeted_as_of"] = data["data"]["targeted_as_of"] = "2026-12-21T20:00:00.123456+00:00"
    # Zero on both sides of the comparison need not mean zero on the keyword report.
    first = d["days"][0]
    for side in (first["product"], first["terms"]):
        side["values"].update(sales="0.00", orders=0, units=0)
    for k, remaining in (("sales", "8.02"), ("orders", 1), ("units", 1)):
        d["summary"][k].update(product=remaining, terms=remaining)
    first["terms"]["rows"] = 2
    data["details"] = {}
    for i, row in enumerate(d["days"]):
        if not row["linked"]:
            continue
        def report(side):
            item = deepcopy(row[side])
            if item["received_at"]:
                item["received_at"] = STAMP
            return item
        product, terms = report("product"), report("terms")
        keyword, target = report("product"), report("product")
        keyword["values"].update(sales="96.50", orders=2, units=2)
        keyword["received_at"] = "2026-12-21T12:00:00.123456-08:00"
        target.update(rows=0, values=None, status="intraday" if i == 7 else "no_record")
        other = dict(status="intraday" if i == 7 else "empty", source="openapi",
                     rows=0, values=None, received_at="2026-12-21T08:20:03.000007-08:00")
        if i == 0:
            terms["rows"] = 1
            terms["values"].update(impressions=10, cost="1.0233")
            other.update(status="ready", rows=1, values=dict(terms["values"], clicks=0, cost="0.10"))
        if i in (3, 4):
            other = report("product")
        day = row["day"]
        info = {k: v for k, v in d.items() if k not in ("days", "summary")}
        data["details"][day] = dict(info, day=day, shared=row["shared"], detail_digest="c"*64,
            reports=dict(group=report("product"), product=product, keyword=keyword, target=target,
                         keyword_terms=terms, target_terms=other))
    return data


MOUNT = r"""([input,windowDays,reader])=>{
  window.input=input;window.reads=[];window.pending=[];window.delay=false;window.valid=true;
  window.box=PilotGroupCompare.create({
    data:input.data,windowDays:windowDays??undefined,current:()=>valid,request:async()=>input.d,
    sources:reader?async(day,source,signal)=>{
      reads.push({day,source,signal});
      const reply=structuredClone(input.details[day]);
      if(delay)await new Promise(resolve=>pending.push(resolve));
      return reply;
    }:undefined
  });
  document.querySelector('main').replaceChildren(box);
}"""


@unittest.skipIf(comparison.sync_playwright is None, "requires local Playwright")
class SourcePanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        comparison.ComparisonUI.setUpClass.__func__(cls)

    setUp = comparison.ComparisonUI.setUp
    tearDown = comparison.ComparisonUI.tearDown
    at = comparison.ComparisonUI.at

    def mount(self, window=7, reader=True):
        self.p.evaluate(MOUNT, [fixture(window), window, reader])
        self.at("open").click()
        self.at("summary").wait_for()

    def button(self, day=DAY):
        return self.p.locator(f'[data-cmp=sources][data-day="{day}"]')

    def report(self, key):
        return self.at("sources-detail").locator(f'[data-report="{key}"]')

    def test_equal_sales_do_not_hide_independent_keyword_results(self):
        self.mount()
        self.at("metric").select_option("sales")
        self.at("filter").select_option("matched")
        self.assertIn("两表一致", self.at("rows").inner_text())
        summary = self.at("summary").inner_text()
        self.assertEqual(self.p.evaluate("reads.length"), 0)
        self.button().click()
        self.report("keyword").wait_for()
        self.assertEqual(self.p.evaluate("reads.map(r=>[r.day,r.source])"), [[DAY, SOURCE]])
        panel = self.at("sources-detail")
        self.assertEqual(panel.locator("[data-report]").count(), 6)
        self.assertIn("OpenAPI 7 天归因", panel.inner_text())
        self.assertIn("不相加", panel.inner_text())
        self.assertIn("$96.50", self.report("keyword").inner_text())
        self.assertIn("关键词 $96.50，广告组 $0.00，推广商品 $0.00", self.at("sales-note").inner_text())
        for key in ("group", "product", "keyword_terms", "target_terms"):
            self.assertIn("$0.00", self.report(key).inner_text())
        self.assertIn("$1.0233", self.report("keyword_terms").inner_text())
        self.assertIn("08:20:03.000007", self.report("target_terms").inner_text())
        self.assertEqual(self.report("product").locator("time").get_attribute("datetime"), STAMP)
        self.assertEqual(summary, self.at("summary").inner_text())
        for width in (790, 900, 1080):
            self.p.locator("main").evaluate("(n,w)=>n.style.width=w+'px'", width)
            self.assertTrue(self.p.evaluate("""()=>[...document.querySelectorAll(
              'main,.gc-table,.gc-reports th,.gc-reports td')].every(n=>n.scrollWidth<=n.clientWidth+1)"""), width)
        self.at("sources-close").click()
        self.assertFalse(panel.count())
        self.assertEqual(self.button().get_attribute("aria-expanded"), "false")

    def test_missing_empty_intraday_and_no_match_preserve_individual_receipts(self):
        self.mount(14)
        for day, label in ((15, "源报表为空"), (16, "本组无匹配"), (17, "缺回执"),
                           (18, "未核实"), (19, "有记录"), (21, "盘中")):
            self.button("2026-12-"+str(day)).click()
            terms = self.report("keyword_terms")
            self.assertIn(label, terms.inner_text())
            self.assertNotIn("null", self.at("sources-detail").inner_text())
            self.assertIn("OpenAPI 14 天归因", self.at("sources-detail").inner_text())
            if day in (17, 18):
                self.assertIn("有记录", self.report("target_terms").inner_text())
            if day == 19:
                self.assertEqual(terms.locator("td").nth(1).inner_text(), "—")
            if day == 21:
                self.assertIn("盘中", self.report("target_terms").inner_text())
                self.assertEqual(self.at("sales-note").count(), 0)
            if day < 19:
                self.assertEqual(terms.locator("td").all_inner_texts()[1:], ["—"]*6)
        self.assertFalse(self.button("2026-12-20").count())

    def test_day_csv_preserves_text_ids_microseconds_precise_amounts_and_stale_guard(self):
        data = fixture(7)
        d, detail = data["d"], data["details"][DAY]
        # Simulate a spreadsheet formula in the only free-text identifier.
        data["data"]["store_id"] = d["store_id"] = detail["store_id"] = '=1+1'
        detail["reports"]["keyword"]["values"]["sales"] = "96.500000000000000001"
        self.p.evaluate(MOUNT, [data, 7, True])
        self.at("open").click()
        self.button().click()
        for _ in range(2):
            with self.p.expect_download() as download:
                self.at("sources-export").click()
            file = download.value
            self.assertIn("OpenAPI 7 天归因", file.suggested_filename)
            self.assertIn(DAY, file.suggested_filename)
            rows = list(csv.DictReader(io.StringIO(file.path().read_text("utf-8-sig"))))
            self.assertEqual(len(rows), 6)
            by_key = {x["来源代码"]: x for x in rows}
            self.assertEqual(set(by_key), set(detail["reports"]))
            for line in rows:
                self.assertEqual(len(line), 25)
                self.assertEqual(line["美西业务日"], DAY)
                self.assertEqual(line["店铺"], "'=1+1")
                self.assertEqual(line["活动 ID"], "'"+d["campaign_id"])
                self.assertEqual(line["广告组 ID"], "'"+d["group_id"])
                self.assertEqual(line["证据标识"], "'"+d["evidence_id"])
                self.assertEqual(line["来源证据标识"], "'"+SOURCE)
                self.assertEqual(line["明细证据标识"], "'"+detail["detail_digest"])
                self.assertEqual(line["归因口径"], "OpenAPI 7 天归因")
                self.assertEqual(line["版本回执截止（UTC）"], d["targeted_as_of"])
                self.assertIn("同一广告组", line["统计范围"])
            self.assertEqual(by_key["keyword"]["广告销售额 USD"], "96.500000000000000001")
            self.assertEqual(by_key["keyword"]["美西接收时间"], "2026-12-21T12:00:00.123456-08:00")
            self.assertEqual(by_key["target"]["源行数"], "0")
            self.assertEqual(by_key["target"]["状态"], "本组无匹配")
            self.assertEqual(by_key["target"]["花费 USD"], "")
            self.assertEqual(by_key["target_terms"]["点击"], "0")
        self.at("sources-export").evaluate("""b=>{
          window.stale=b;window.exports=0;URL.createObjectURL=()=>{window.exports++;throw Error()};
          window.valid=false;b.click();window.valid=true;
        }""")
        self.at("filter").select_option("matched")
        self.p.evaluate("window.stale.click()")
        self.assertEqual(self.p.evaluate("window.exports"), 0)

    def test_reject_crossed_scope_stale_totals_and_submillisecond_cutoff(self):
        self.mount()
        pristine = fixture()["details"][DAY]
        for change in ("r.window=1", "r.attribution='provider_default'", "r.store_id='other'",
                       "r.shared=true", "r.group_id='88'", "r.day='2026-12-15'",
                       "r.source_digest='f'.repeat(64)", "r.detail_digest=r.source_digest",
                       "delete t.group", "t.group.source='account'", "t.product.values.sales='0.01'",
                       "t.target_terms.values.cost=null", "t.target_terms.rows=2",
                       "t.product.received_at='2026-12-21T09:00:01.000000-08:00'",
                       "t.group.received_at='2026-12-21T09:00:00-08:00'",
                       "t.group.received_at='2026-12-21T09:00:00.000001-07:00'",
                       "t.keyword.received_at='2026-12-21T12:00:00.123457-08:00'"):
            with self.subTest(change=change):
                self.p.evaluate("r=>{input.details[r.day]=r;const t=r.reports;"+change+"}", pristine)
                self.button().click()
                self.at("sources-error").wait_for()
                self.assertFalse(self.report("keyword").count())
                self.button().click()
        self.p.evaluate("r=>input.details[r.day]=r", pristine)
        self.button().click()
        self.report("keyword").wait_for()

    def test_no_default_mixing_and_late_replies_cannot_replace_new_selection(self):
        self.mount(None)
        self.assertFalse(self.at("sources").count())
        self.mount(7, reader=False)
        self.assertFalse(self.at("sources").count())
        self.mount(30)
        self.p.evaluate("window.delay=true")
        self.button().click()
        self.button("2026-12-15").click()
        self.p.evaluate("pending[0]()")
        self.assertTrue(self.p.evaluate("reads[0].signal.aborted"))
        self.assertFalse(self.report("keyword").count())
        self.at("metric").select_option("sales")
        self.p.evaluate("pending[1]()")
        self.assertTrue(self.p.evaluate("reads[1].signal.aborted"))
        self.assertFalse(self.at("sources-detail").count())
        self.button().click()
        self.p.evaluate("()=>{box.setDraftPending(true);box.setDraftPending(false);pending[2]();}")
        self.assertTrue(self.p.evaluate("reads[2].signal.aborted"))
        self.at("open").click()
        self.assertFalse(self.at("sources-detail").count())
