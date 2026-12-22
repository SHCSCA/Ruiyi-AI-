"""Offline desktop history for six independent, release-pinned SP observations."""
from copy import deepcopy
import csv
from datetime import datetime, timezone
import io
import unittest

import test_v6_group_source_panel as source


DAY = source.DAY
PHASES = ("intraday", "next_day", "second_day")
NAMES = ("盘中末版", "次日首版", "两日后首版", "查看版")
LABELS = {"group": "广告组", "product": "推广商品", "keyword": "关键词", "target": "商品定向",
          "keyword_terms": "关键词原词", "target_terms": "商品定向原词"}
GAP = dict(status="missing", rows=None, values=None, received_at=None, source=None)


def sample(window=7):
    data = source.fixture(window)
    current = data["details"][DAY]
    history = dict(day=DAY, current_digest=current["detail_digest"], items=[])
    for i, phase in enumerate(PHASES):
        stamp = ("2026-12-14T23:59:58.999997-08:00", "2026-12-15T00:10:12.000007-08:00",
                 "2026-12-16T00:30:14.123456-08:00")[i]
        cutoff = datetime.fromisoformat(stamp).astimezone(timezone.utc).isoformat(timespec="microseconds")
        sides = deepcopy(current["reports"])
        for side in sides.values():
            side["received_at"] = stamp
            if i == 0:
                side["status"] = "intraday"
        sides["keyword"]["values"].update(sales=("5.0001", "5.000100", "23.00")[i], clicks=2+i)
        if i == 0:
            sides["keyword"]["values"]["cost"] = "2.020000000000000001"
        if i == 1:
            sides["keyword_terms"] = GAP.copy()
            sides["target_terms"] = dict(status="empty", source="openapi", received_at=stamp, rows=0, values=None)
        if i == 2:
            sides["keyword_terms"]["values"]["sales"] = None
            sides["target_terms"] = dict(GAP, status="unavailable")
        history["items"].append(dict(phase=phase, status="ready", published_at=stamp, targeted_as_of=cutoff,
                                     release_id=1000000020+i, reports=sides, detail_digest="def"[i]*64))
    data["response"] = dict(deepcopy(current), history=history)
    return data


MOUNT = r"""([data,windowDays,hasHistory])=>{
  window.example=data;
  window.isCurrent=true;
  window.calls=[];
  window.waiting=[];
  window.delay=false;
  window.box=PilotGroupCompare.create({
    data:data.data,windowDays,current:()=>isCurrent,request:async()=>structuredClone(data.d),
    sources:async day=>structuredClone(data.details[day]),
    history:hasHistory?async (day,source,detail,signal)=>{
      calls.push({day,source,detail,signal});
      const result=structuredClone(example.response);
      if(delay)await new Promise(resolve=>waiting.push(resolve));
      return result;
    }:undefined
  });
  document.querySelector("main").replaceChildren(box);
}"""


@unittest.skipIf(source.comparison.sync_playwright is None, "requires local Playwright")
class ReferenceHistoryUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source.comparison.ComparisonUI.setUpClass.__func__(cls)

    setUp = source.SourcePanel.setUp
    tearDown = source.SourcePanel.tearDown
    at = source.SourcePanel.at
    button = source.SourcePanel.button
    report = source.SourcePanel.report

    def mount(self, window=7, *, data=None, reader=True, day=DAY):
        self.p.evaluate(MOUNT, [data or sample(window), window, reader])
        self.at("open").click()
        self.at("summary").wait_for()
        self.button(day).click()
        self.report("keyword").wait_for()

    def cells(self, role):
        return self.at("history-view").locator(f'tr[data-version-report="{role}"] td')

    def show(self):
        self.at("history-open").click()
        self.at("history-metric").wait_for()

    def export(self):
        with self.p.expect_download() as result:
            self.at("history-export").click()
        file = result.value
        self.assertIn(DAY, file.suggested_filename)
        return list(csv.DictReader(io.StringIO(file.path().read_text("utf-8-sig"))))

    def test_daily_sources_and_history_have_separate_state_and_return_focus(self):
        self.mount(14)
        summary = self.at("summary").inner_text()
        initial = self.report("keyword").inner_text()
        self.assertEqual(self.p.evaluate("calls.length"), 0)
        self.show()
        self.assertEqual(self.p.evaluate("calls.map(c=>[c.day,c.source,c.detail])"),
                         [[DAY, source.SOURCE, "c"*64]])
        view = self.at("history-view")
        self.assertFalse(self.at("sources-export").is_visible())
        self.assertFalse(self.report("keyword").is_visible())
        self.assertEqual(self.at("history-metric").input_value(), "sales")
        self.assertEqual(view.locator("tbody tr").count(), 6)
        for i, label in enumerate(NAMES):
            title = view.locator("thead th").nth(i+1).inner_text()
            self.assertIn(label, title)
            self.assertIn("F-"+str((20, 21, 22, 32)[i]), title)
        cells = self.cells("keyword")
        self.assertEqual(cells.locator("strong").all_inner_texts(), ["$5.0001", "$5.0001", "$23.00", "$96.50"])
        self.assertEqual(cells.evaluate_all("cells=>cells.map(c=>c.classList.contains('gc-value-changed'))"),
                         [False, False, True, True])
        self.assertEqual(cells.nth(0).locator("time").get_attribute("datetime"),
                         "2026-12-14T23:59:58.999997-08:00")
        self.assertIn("缺回执", self.cells("keyword_terms").nth(1).inner_text())
        self.assertIn("指标未返回", self.cells("keyword_terms").nth(2).inner_text())
        self.assertIn("本组无匹配", self.cells("target").nth(1).inner_text())
        self.assertIn("未核实", self.cells("target_terms").nth(2).inner_text())
        self.assertIn("空回执", self.cells("target_terms").nth(1).inner_text())
        for width in (790, 900, 1080):
            self.p.locator("main").evaluate("(el,w)=>el.style.width=w+'px'", width)
            self.assertTrue(self.p.evaluate("""()=>[...document.querySelectorAll(
              'main,.gc-table,.gc-version-table th,.gc-version-table td')].every(n=>n.scrollWidth<=n.clientWidth+1)"""), width)
        self.at("history-metric").select_option("clicks")
        self.assertEqual(cells.locator("strong").all_inner_texts(), ["2", "3", "4", "1"])
        self.assertEqual(self.at("summary").inner_text(), summary)
        self.at("history-back").click()
        self.assertEqual(self.at("history-view").count(), 0)
        self.assertTrue(self.at("history-open").evaluate("el=>el===document.activeElement"))
        self.assertTrue(self.at("sources-export").is_visible())
        self.assertEqual(self.report("keyword").inner_text(), initial)
        self.show()
        self.assertEqual(self.at("history-metric").input_value(), "sales")
        self.assertEqual(self.p.evaluate("calls.length"), 1)

    def test_csv_keeps_all_phases_and_metrics_even_after_metric_change(self):
        data = sample(30)
        self.mount(30, data=data)
        self.show()
        self.at("history-metric").select_option("orders")
        rows = self.export()
        self.assertEqual(len(rows), 24)
        stages = [*data["response"]["history"]["items"], data["details"][DAY]]
        by_key = {(line["时点"], line["来源报表"]): line for line in rows}
        self.assertEqual(len(by_key), 24)
        for name, item in zip(NAMES, stages, strict=True):
            for role, label in LABELS.items():
                line = by_key[name, label]
                side = item["reports"][role]
                self.assertEqual(line["美西业务日"], DAY)
                self.assertEqual(line["归因口径"], "OpenAPI 30 天归因")
                self.assertEqual(line["查看版本"], str(data["d"]["release_id"]))
                self.assertEqual(line["活动 ID"], "'"+data["d"]["campaign_id"])
                self.assertEqual(line["广告组 ID"], "'"+data["d"]["group_id"])
                self.assertEqual(line["时点版本"], str(item["release_id"]))
                self.assertEqual(line["时点截止（UTC）"], item["targeted_as_of"])
                self.assertEqual(line["美西接收时间"], side["received_at"] or "")
                self.assertEqual(line["源行数"], "" if side["rows"] is None else str(side["rows"]))
                self.assertEqual(line["明细证据标识"], "'"+item["detail_digest"])
                self.assertEqual(line["查看版来源证据标识"], "'"+source.SOURCE)
                for k, column in (("cost", "花费 USD"), ("sales", "广告销售额 USD"), ("orders", "订单"),
                                  ("units", "件数"), ("clicks", "点击"), ("impressions", "曝光")):
                    amount = (side["values"] or {}).get(k)
                    self.assertEqual(line[column], "" if amount is None else str(amount))

    def test_no_intraday_entry_and_no_export_without_an_independent_earlier_result(self):
        self.mount(day="2026-12-21")
        self.assertFalse(self.at("history-open").count())
        self.mount(reader=False)
        self.assertFalse(self.at("history-open").count())
        for items in ([], [dict(phase="next_day", status="unavailable")]):
            with self.subTest(items=items):
                data = sample()
                data["response"]["history"]["items"] = items
                self.mount(data=data)
                self.at("history-open").click()
                self.assertIn("没有可独立核实", self.at("history-view").inner_text())
                self.assertFalse(self.at("history-export").count())
                self.at("history-back").click()
                self.assertTrue(self.at("sources-export").is_visible())

    def test_unavailable_phase_hides_identity_and_breaks_adjacent_change_highlighting(self):
        data = sample()
        stages = data["response"]["history"]["items"]
        stages[1] = dict(phase="next_day", status="unavailable")
        self.mount(data=data)
        self.show()
        self.assertEqual(self.cells("keyword").nth(1).inner_text().strip(), "—")
        self.assertNotIn("F-21", self.at("history-view").inner_text())
        self.assertNotIn("gc-value-changed", self.cells("keyword").nth(2).get_attribute("class") or "")
        rows = self.export()
        absent = [line for line in rows if line["时点"] == NAMES[1]]
        self.assertEqual(len(absent), 6)
        for line in absent:
            self.assertEqual(line["状态"], "未核实")
            for key in ("时点版本", "时点截止（UTC）", "美西接收时间", "源行数", "花费 USD", "明细证据标识"):
                self.assertEqual(line[key], "")
        del stages[1]
        self.mount(data=data)
        self.show()
        self.assertEqual(self.cells("keyword").count(), 3)
        self.assertNotIn(NAMES[1], self.at("history-view").inner_text())
        self.assertEqual(len(self.export()), 18)

    def test_rejects_stale_current_data_and_crossed_release_day_time_or_source(self):
        self.mount()
        pristine = sample()["response"]
        changes = (
            "r.window=1", "r.release_id--", "r.group_id='88'", "r.campaign_id='90'", "r.shared=true",
            "r.source_digest='9'.repeat(64)", "r.detail_digest='9'.repeat(64)",
            "r.reports.keyword.values.sales='0.01'", "h.day='2026-12-13'", "h.current_digest=a.detail_digest",
            "h.items.reverse()", "h.items.push(a)", "b.phase='intraday'", "b.release_id=a.release_id",
            "a.release_id=1", "a.detail_digest=r.source_digest", "b.detail_digest=r.evidence_id",
            "c.release_id=r.release_id", "b.detail_digest=a.detail_digest", "b.detail_digest=r.detail_digest",
            "b.published_at='2026-12-15T00:10:12.000006-08:00'",
            "b.targeted_as_of='2026-12-15T08:10:12.000008+00:00'",
            "b.published_at='2026-12-15T00:10:12.000007-07:00'",
            "b.published_at=c.published_at;b.targeted_as_of=c.targeted_as_of",
            "c.reports.keyword.received_at='2026-12-16T00:30:14.123457-08:00'",
            "a.reports.group.status='ready'", "b.reports.product.status='intraday'",
            "b.reports.group=a.reports.group", "delete c.reports.target_terms",
            "a.reports.keyword.source='account'", "a.reports.product=a.reports.target",
            "c.reports.keyword.values.orders='1'", "b.status='unavailable'",
            "h.items[0]={phase:'intraday',status:'unavailable',release_id:1}",
        )
        for mutation in changes:
            with self.subTest(mutation=mutation):
                self.p.evaluate("r=>{example.response=r;const h=r.history,[a,b,c]=h.items;"+mutation+"}", pristine)
                self.at("history-open").evaluate("el=>el.click()")
                self.at("history-error").wait_for(timeout=1000)
                self.assertFalse(self.at("history-export").count())
                self.assertFalse(self.at("history-metric").count())
                self.at("history-back").evaluate("el=>el.click()")
        self.at("history-open").click()
        self.at("history-error").wait_for()
        self.p.evaluate("r=>example.response=r", pristine)
        self.at("history-retry").click()
        self.at("history-metric").wait_for()
        self.assertEqual(self.cells("group").count(), 4)

    def test_cancel_on_back_switch_or_draft_and_never_export_a_detached_view(self):
        self.mount()
        self.p.evaluate("window.delay=true")
        self.at("history-open").click()
        self.at("history-back").click()
        self.assertTrue(self.p.evaluate("calls[0].signal.aborted"))
        self.at("history-open").click()
        self.p.evaluate("waiting[0]()")
        self.assertEqual(self.at("history-metric").count(), 0)
        self.button("2026-12-15").click()
        self.assertTrue(self.p.evaluate("calls[1].signal.aborted"))
        self.p.evaluate("waiting[1]()")
        self.assertFalse(self.at("history-view").count())
        self.report("keyword").wait_for()
        self.button().click()
        self.at("history-open").click()
        self.p.evaluate("()=>{box.setDraftPending(true);box.setDraftPending(false);waiting[2]();delay=false;}")
        self.assertTrue(self.p.evaluate("calls[2].signal.aborted"))
        self.at("open").click()
        self.assertFalse(self.at("history-view").count())
        self.button().click()
        self.show()
        self.at("history-export").evaluate("""b=>{
          window.stale=b;window.exports=0;URL.createObjectURL=()=>{window.exports++;throw Error()};
          window.isCurrent=false;b.click();window.isCurrent=true;
        }""")
        self.at("history-back").click()
        self.p.evaluate("stale.click()")
        self.assertEqual(self.p.evaluate("window.exports"), 0)
