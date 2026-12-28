"""Offline PC coverage of cross-report flags alongside the two-table SP comparison."""
from copy import deepcopy
import csv
from datetime import timedelta
import io
import unittest

import test_v6_group_source_panel as panel


DAY, SOURCE = panel.DAY, panel.SOURCE
LAST = str(panel.comparison.LAST)
PRECISE = "16.280000000000000001"


def fixture(window=7, extra_days=0):
    data = panel.fixture(window)
    if window is None:
        return data
    d, card, details = data["d"], data["data"], data["details"]
    # Every reference day must be linked. The previously unlinked day is now
    # linked but has no matching records in any of the six source reports.
    day = d["days"][6]["day"]
    no_terms = d["days"][2]
    blank = no_terms["terms"]
    d["days"][6].update(linked=True, product=deepcopy(blank), terms=deepcopy(blank))
    card["days"][6]["product_matched"] = True
    empty = deepcopy(details["2026-12-16"]["reports"]["target"])
    details[day] = dict(details[DAY], day=day, reports={k: deepcopy(empty) for k in details[DAY]["reports"]})
    for key, item in details.items():
        if key not in (DAY, LAST):
            item["reports"]["keyword"] = deepcopy(item["reports"]["product"])
    # Adding days without comparable terms must not change the summary.
    for offset in range(1, extra_days + 1):
        day = str(panel.comparison.FIRST - timedelta(days=offset))
        d["days"].insert(0, dict(deepcopy(no_terms), day=day))
        card["days"].insert(0, dict(day=day, product_matched=True))
        details[day] = dict(deepcopy(details["2026-12-16"]), day=day)
    first = card["start_date"] = d["start_date"] = d["days"][0]["day"]
    for i, key in enumerate(sorted(details), 1):
        details[key].update(start_date=first, detail_digest=f"{i:064x}")
    if extra_days:
        details[first]["reports"]["keyword"]["values"]["sales"] = "171.11"

    def reports(n):
        return details[f"2026-12-{n}"]["reports"]

    # 12/14 has zero sales, orders and units on both primary tables but
    # nonzero keyword attribution. 12/15 has only the group/product gap.
    reports(15)["group"]["values"]["sales"] = "20.00"
    reports(15)["target"] = deepcopy(reports(15)["product"])
    reports(15)["target"]["values"]["sales"] = "9.00"  # above only one side
    reports(16)["group"]["values"]["sales"] = None
    reports(16)["keyword"]["values"]["sales"] = "777.00"
    reports(17)["target"] = deepcopy(reports(17)["product"])
    reports(17)["target"]["values"].update(cost=PRECISE, clicks=12, impressions=21)
    reports(18)["target_terms"]["values"]["sales"] = "49.95"
    reports(18)["keyword"]["values"]["cost"] = "999.00"  # missing product cost
    reports(19)["keyword"]["values"]["sales"] = "8.0200"
    return data


MOUNT = r"""([input,windowDays,enable,delay])=>{
  Object.assign(window,{input,valid:true,reads:[],batches:[],pending:[],requests:0,delay,
                       transform:reply=>reply});
  window.box=PilotGroupCompare.create({
    data:input.data,windowDays:windowDays??undefined,current:()=>valid,
    request:async()=>{requests++;return structuredClone(input.d);},
    sources:async(day,source,signal)=>{
      reads.push({day,source,signal});
      return structuredClone(input.details[day]);
    },
    references:enable?async(start,end,source,signal)=>{
      batches.push({start,end,source,signal});
      const items=Object.keys(input.details).sort().filter(day=>day>=start&&day<=end)
        .map(day=>structuredClone(input.details[day]));
      const reply=transform({start_date:start,end_date:end,source_digest:input.d.source_digest,items});
      if(window.delay)await new Promise(done=>pending.push(done));
      return reply;
    }:undefined
  });
  document.querySelector('main').replaceChildren(box);
}"""


@unittest.skipIf(panel.comparison.sync_playwright is None, "requires local Chromium")
class SourceFlags(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        panel.SourcePanel.setUpClass.__func__(cls)

    setUp = panel.SourcePanel.setUp
    tearDown = panel.SourcePanel.tearDown
    at = panel.SourcePanel.at
    button = panel.SourcePanel.button
    report = panel.SourcePanel.report

    def mount(self, window=7, extra=0, enabled=True, delay=False, transform=None):
        self.p.evaluate(MOUNT, [fixture(window, extra), window, enabled, delay])
        self.assertEqual(self.p.evaluate("[requests,batches.length,reads.length]"), [0, 0, 0])
        if transform:
            self.p.evaluate("()=>{window.transform=r=>{" + transform + ";return r;}}")
        self.at("open").click()
        self.at("summary").wait_for()

    def flag(self, day=DAY):
        return self.p.locator(f'[data-cmp=reference-flag][data-day="{day}"]')

    def dates(self):
        return self.at("reference-flag").evaluate_all("nodes=>nodes.map(n=>n.dataset.day).sort()")

    def batches(self):
        return self.p.evaluate("batches.map(b=>[b.start,b.end,b.source])")

    def download(self):
        with self.p.expect_download() as download:
            self.at("reference-export").click()
        item = download.value
        self.assertIsNone(item.failure())
        return list(csv.DictReader(io.StringIO(item.path().read_text("utf-8-sig"))))

    def test_equal_two_table_sales_never_hide_keyword_and_no_duplicate_day_request(self):
        self.mount()
        self.flag().wait_for()
        self.assertEqual(self.dates(), [DAY, "2026-12-15", "2026-12-17", "2026-12-18"])
        self.at("metric").select_option("sales")
        self.at("filter").select_option("different")
        self.assertTrue(self.at("empty").is_visible())
        self.assertTrue(self.flag().is_visible())
        before = self.at("summary").inner_text()
        self.flag().click()
        self.report("keyword").wait_for()
        self.assertEqual(self.at("filter").input_value(), "all")
        self.assertEqual(self.button().get_attribute("aria-expanded"), "true")
        self.assertIn("两表一致", self.at("rows").inner_text())
        self.assertEqual(self.at("sources-detail").locator("[data-report]").count(), 6)
        self.assertIn("$96.50", self.report("keyword").inner_text())
        for role in ("group", "product"):
            self.assertIn("$0.00", self.report(role).inner_text())
        self.assertEqual(before, self.at("summary").inner_text())
        self.at("sources-close").click()
        self.flag("2026-12-17").click()
        self.assertIn("$"+PRECISE, self.report("target").inner_text())
        self.at("sources-close").click()
        self.button("2026-12-16").click()
        self.assertIn("$777.00", self.report("keyword").inner_text())
        self.assertFalse(self.at("sales-note").count())
        self.assertEqual(self.batches(), [[DAY, LAST, SOURCE]])
        self.assertEqual(self.p.evaluate("[requests,reads.length]"), [1, 0])
        for width in (790, 900, 1080):
            self.p.locator("main").evaluate("(n,w)=>n.style.width=w+'px'", width)
            self.assertTrue(self.p.locator("main").evaluate("n=>n.scrollWidth<=n.clientWidth+1"), width)

    def test_export_every_flagged_source_metric_once_with_exact_values_and_scope(self):
        self.mount(14)
        self.flag().wait_for()
        self.at("filter").select_option("intraday")
        rows = self.download()
        self.assertEqual(len(rows), 8)
        for row in rows:
            self.assertEqual(row["归因口径"], "OpenAPI 14 天归因")
            self.assertEqual((row["查询开始美西日"], row["查询截止美西日"]), (DAY, LAST))
            self.assertEqual(row["来源证据标识"], "'"+SOURCE)
            self.assertEqual(row["活动 ID"], "'9012345678901234567")
            self.assertEqual(row["广告组 ID"], "'102030405060708090")
        columns = ("美西业务日", "指标", "来源报表", "来源值", "广告组", "推广商品")
        self.assertCountEqual([tuple(r[k] for k in columns) for r in rows], [
            (DAY, "广告销售额", "关键词", "96.50", "0.00", "0.00"),
            (DAY, "订单", "关键词", "2", "0", "0"),
            (DAY, "件数", "关键词", "2", "0", "0"),
            ("2026-12-15", "广告销售额", "广告组", "20.00", "20.00", "8.02"),
            ("2026-12-17", "花费", "商品定向", PRECISE, "16.28", "16.28"),
            ("2026-12-17", "点击", "商品定向", "12", "11", "11"),
            ("2026-12-17", "曝光", "商品定向", "21", "20", "20"),
            ("2026-12-18", "广告销售额", "商品定向原词", "49.95", "8.02", "8.02"),
        ])
        self.at("reference-export").evaluate("""button=>{
          window.downloads=0;
          URL.createObjectURL=()=>{downloads++;throw Error('invalid release')};
          window.valid=false;
          button.click();
        }""")
        self.assertEqual(self.p.evaluate("downloads"), 0)
        self.assertEqual(self.p.evaluate("[requests,batches.length,reads.length]"), [1, 1, 0])

    def test_lower_cost_requires_single_branch_and_two_equal_baselines(self):
        self.mount(transform="""const t=r.items[0].reports;
          t.keyword.values.cost='0.00';t.keyword.values.clicks=0;""")
        self.flag().wait_for()
        self.assertIn("2 单",self.flag().inner_text())
        lines=[row for row in self.download() if row['美西业务日']==DAY and '低于' in row['核对项']]
        self.assertCountEqual([row['指标'] for row in lines],["花费","点击"])
        for state in ['missing','unavailable','ready']:
            with self.subTest(state=state):
                opposite="structuredClone(t.product)" if state=='ready' else (
                    "{status:'"+state+"',rows:null,source:null,received_at:null,values:null}")
                self.mount(transform="""const t=r.items[0].reports;
                  t.keyword.values.cost='0.00';t.keyword.values.clicks=0;t.target="""+opposite+";")
                self.flag().wait_for()
                self.assertFalse(any('低于' in row['核对项'] and row['美西业务日']==DAY for row in self.download()))

    def test_batch_paging_preserves_query_and_opens_day_beyond_first_table_page(self):
        self.mount(window=30, extra=31)
        self.flag().wait_for()
        self.assertEqual(self.batches(), [["2026-11-21", LAST, SOURCE]])
        self.assertFalse(self.flag("2026-11-13").count())
        self.at("filter").select_option("matched")
        self.at("reference-earlier").click()
        self.flag("2026-11-13").wait_for()
        self.assertEqual(self.dates(), ["2026-11-13"])
        self.assertEqual(self.batches(), [["2026-11-21", LAST, SOURCE],
                                          ["2026-11-13", "2026-11-20", SOURCE]])
        self.flag("2026-11-13").click()
        self.assertIn("$171.11", self.report("keyword").inner_text())
        self.assertIn("2 / 2", self.at("page").inner_text())
        rows = self.download()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["美西业务日"], row["归因口径"]), ("2026-11-13", "OpenAPI 30 天归因"))
        self.assertEqual((row["本批开始美西日"], row["本批截止美西日"]), ("2026-11-13", "2026-11-20"))
        self.assertEqual((row["查询开始美西日"], row["查询截止美西日"]), ("2026-11-13", LAST))
        self.assertEqual(self.p.evaluate("[input.data.start_date,input.data.end_date]"), ["2026-11-13", LAST])
        self.assertEqual(self.p.evaluate("[requests,batches.length,reads.length]"), [1, 2, 0])

    def test_late_batch_cannot_replace_an_earlier_page_or_its_cached_day(self):
        self.mount(extra=31, delay=True)
        self.p.wait_for_function("pending.length===1")
        self.at("reference-earlier").click()
        self.p.wait_for_function("pending.length===2")
        self.assertTrue(self.p.evaluate("batches[0].signal.aborted"))
        self.p.evaluate("pending[1]()")
        self.flag("2026-11-13").wait_for()
        self.p.evaluate("pending[0]()")
        self.assertEqual(self.dates(), ["2026-11-13"])
        self.flag("2026-11-13").click()
        self.assertIn("$171.11", self.report("keyword").inner_text())
        self.assertEqual(self.p.evaluate("[requests,batches.length,reads.length]"), [1, 2, 0])

    def test_same_day_and_metric_across_two_sources_keeps_separate_evidence(self):
        self.mount(window=1, transform="""
            const sides=r.items[0].reports;
            sides.target=structuredClone(sides.product);
            sides.target.values.sales="45.77"
        """)
        self.flag().wait_for()
        self.assertEqual(self.flag().count(), 1)
        rows = [r for r in self.download() if r["美西业务日"] == DAY and r["指标"] == "广告销售额"]
        self.assertCountEqual([(r["来源报表"], r["来源值"]) for r in rows],
                              [("关键词", "96.50"), ("商品定向", "45.77")])
        self.flag().click()
        self.assertIn("$45.77", self.report("target").inner_text())
        self.assertEqual(self.p.evaluate("reads.length"), 0)

    def test_reject_incomplete_wrong_window_and_bad_evidence_without_hiding_primary_table(self):
        for change in (
            "r.start_date='2026-12-13'", "r.end_date='2026-12-22'",
            "r.source_digest='f'.repeat(64)", "r.items.pop()", "r.items.reverse()",
            "r.items[1]=r.items[0]", "r.items[1].detail_digest=r.items[0].detail_digest",
            "r.items[4].window=1", "r.items[1].release_id++",
            "r.items[2].group_id='99'", "delete r.items[5].reports.target",
            "r.items[2].source_digest='e'.repeat(64)", "r.items[1].evidence_id='d'.repeat(64)",
            "r.items[3].reports.product.values.sales='999.99'",
            "r.items[0].reports.keyword.received_at='2026-12-21T12:00:00.123457-08:00'",
        ):
            with self.subTest(change=change):
                self.mount(transform=change)
                self.at("reference-error").wait_for()
                self.assertEqual(self.dates(), [])
                self.assertFalse(self.at("reference-export").is_visible())
                self.assertTrue(self.button().is_visible())
                self.assertEqual(self.p.evaluate("[requests,batches.length,reads.length]"), [1, 1, 0])

    def test_narrow_single_day_retry_outside_batch_does_not_reload_verified_dates(self):
        self.p.locator("main").evaluate("n=>n.style.width='790px'")
        self.mount(extra=31)
        self.flag().wait_for()
        self.at("next").click()
        old = "2026-11-13"
        self.p.evaluate("day=>{input.details[day].window=1}", old)
        self.button(old).click()
        self.at("sources-error").wait_for()
        self.assertFalse(self.report("keyword").count())
        self.p.evaluate("day=>{input.details[day].window=7}", old)
        self.at("sources-retry").click()
        self.assertIn("$171.11", self.report("keyword").inner_text())
        self.flag().click()
        self.assertIn("$96.50", self.report("keyword").inner_text())
        self.assertEqual(self.p.evaluate("reads.map(r=>[r.day,r.source])"), [[old, SOURCE]]*2)
        self.assertEqual(self.batches(), [["2026-11-21", LAST, SOURCE]])
        self.assertTrue(self.p.evaluate("""()=>[...document.querySelectorAll(
            'main,.gc-reference,.gc-flags,.gc-reports td')].every(n=>n.scrollWidth<=n.clientWidth+1)"""))

    def test_verified_batch_reopens_without_refetching_and_actions_still_work(self):
        self.mount()
        self.flag().wait_for()
        self.at("open").click()
        self.at("summary").wait_for(state="hidden")
        self.at("open").click()
        self.flag().wait_for()
        self.flag().click()
        self.assertIn("$96.50", self.report("keyword").inner_text())
        self.assertEqual(len(self.download()), 8)
        self.assertEqual(self.p.evaluate("[requests,batches.length,reads.length]"), [1, 1, 0])

    def test_collapse_and_draft_change_cancel_pending_batch(self):
        for action in ("box.open=false", "box.setDraftPending(true);box.setDraftPending(false)"):
            with self.subTest(action=action):
                self.mount(delay=True)
                self.p.wait_for_function("pending.length===1")
                self.p.evaluate("()=>{"+action+"}")
                self.p.wait_for_function("batches[0].signal.aborted")
                self.p.evaluate("pending[0]()")
                self.assertFalse(self.at("reference-flag").count())
                self.assertFalse(self.at("sources-detail").count())
                self.p.evaluate("window.delay=false")
                self.at("open").click()
                self.flag().wait_for()
                self.assertEqual(self.p.evaluate("[requests,batches.length,reads.length]"), [1, 2, 0])

    def test_without_reference_reader_keep_single_day_and_default_attribution_unchanged(self):
        self.mount(enabled=False)
        self.assertFalse(self.at("reference-flag").count())
        self.button().click()
        self.report("keyword").wait_for()
        self.assertEqual(self.p.evaluate("reads.map(r=>[r.day,r.source])"), [[DAY, SOURCE]])
        self.mount(window=None)
        self.assertFalse(self.at("sources").count())
        self.assertFalse(self.at("reference-export").count())
        self.assertEqual(self.p.evaluate("[requests,batches.length,reads.length]"), [1, 0, 0])
