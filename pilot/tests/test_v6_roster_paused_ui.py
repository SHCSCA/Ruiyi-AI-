"""Offline PC checks for separate template validity and observed SP serving status."""
import unittest

import test_v6_binding_compare_ui as comparison
import test_v6_timing_activity_ui as activity
from test_v6_timing_activity_ui import cid


PAUSED = "CAMPAIGN_PAUSED"
ENABLED = "CAMPAIGN_STATUS_ENABLED"
SPENT = "CAMPAIGN_OUT_OF_BUDGET"
CURRENT = {0:PAUSED, 1:ENABLED, 2:PAUSED, 3:ENABLED, 4:SPENT, 5:PAUSED, 6:None, 13:ENABLED, 14:None}
PREVIOUS = {0:ENABLED, 1:PAUSED, 3:PAUSED, 4:PAUSED, 5:PAUSED, 6:PAUSED, 9:PAUSED, 13:PAUSED, 14:ENABLED}
LABEL = {PAUSED:"已暂停", ENABLED:"可投放", SPENT:"预算用尽", None:""}


@unittest.skipIf(comparison.ui.sync_playwright is None, "requires local Chromium")
class PausedRoster(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        comparison.ui.TimingRoster.setUpClass.__func__(cls)

    tearDown = comparison.ui.TimingRoster.tearDown
    one = comparison.BindingCompareUI.one
    ids = comparison.BindingCompareUI.ids
    start = comparison.BindingCompareUI.start
    download = comparison.BindingCompareUI.download

    def setUp(self):
        comparison.BindingCompareUI.setUp(self)
        # The two templates have the same display name. The older page also
        # reorders rows, moves one campaign and contains an older-only ID.
        # Use exact string IDs throughout, including adjacent 17-digit values.
        self.p.evaluate("""maps=>{
          [window.now,window.then].forEach((data,i)=>{
            for(const t of data.templates)for(const c of t.campaigns){
              if(!Object.hasOwn(maps[i],c.campaign_id))throw Error('missing fixture key');
              c.serving_status=maps[i][c.campaign_id];
            }
          })
        }""", [{cid(i):value for i,value in obs.items()} for obs in (CURRENT,PREVIOUS)])
        self.templates = self.modal.locator(".tr-template")
        self.count = self.modal.locator(".tr-count .tr-paused")
        self.mine = self.modal.get_by_role("button",name="当前商品",exact=True)
        self.all = self.modal.get_by_role("button",name="整个试点",exact=True)

    def binding_export(self, indices):
        rows = self.download(self.save)
        self.assertEqual(len(rows),len(indices))
        self.assertEqual({r["活动编号"]:r["观测时活动状态"] for r in rows},
                         {"'"+cid(i):LABEL[CURRENT[i]] for i in indices})
        for r in rows:
            self.assertEqual(r["观测时间（美西）"],comparison.OBSERVED+"T08:45:12-08:00")
            # A paused campaign does not change the template's active state.
            self.assertEqual((r["状态码"],r["有效性码"]),("1","1"))

    def comparison_export(self, indices):
        rows = self.download(self.export)
        self.assertEqual(len(rows),len(indices))
        self.assertEqual({r["活动编号"]:(r["上次活动状态"],r["本次活动状态"]) for r in rows},
                         {"'"+cid(i):(LABEL[PREVIOUS.get(i)],LABEL[CURRENT[i]]) for i in indices})
        self.assertTrue(all((r["对照日"],r["观测日"])==(comparison.PRIOR,comparison.OBSERVED)
                            for r in rows))

    def test_paused_is_not_eligible_or_budget_exhausted_and_exports_by_id(self):
        self.open.click()
        self.one(0).wait_for()
        self.assertIn("3 个已暂停",self.count.inner_text())
        self.assertIn("3 个已暂停",self.templates.first.inner_text())
        self.assertNotIn("已暂停",self.templates.last.inner_text())
        for i in range(7):
            row=self.one(i)
            status=row.locator("td").nth(4)
            self.assertEqual(status.inner_text(),LABEL[CURRENT[i]] or "—")
            if CURRENT[i]==PAUSED:
                self.assertEqual(status.locator(".tr-paused").count(),1)
                self.assertEqual(status.locator(".tr-enabled,.tr-spent").count(),0)
                self.assertNotIn("可投放",row.inner_text())
        self.binding_export(range(7))
        self.fields.click()
        self.binding_export(range(7))
        self.fields.click()
        self.assertIn("已暂停",self.one(0).inner_text())
        self.assertEqual(self.p.evaluate("[reads.length,priorReads.length,logs.length]"),[1,0,0])

    def test_status_pair_and_missing_evidence_are_independent_of_setting_change(self):
        self.start()
        for i in (0,1,2,3,4,5,6):
            old=LABEL[PREVIOUS.get(i)] or "—"
            new=LABEL[CURRENT[i]] or "—"
            self.assertEqual(self.one(i).locator(".tr-compare-status").inner_text(),
                             f"活动状态 {old} → {new}",i)
        self.assertIn("上次无绑定证据",self.one(2).inner_text())
        self.assertIn("模板关联改变",self.one(1).inner_text())
        self.comparison_export(range(7))
        self.changed.check()
        self.assertEqual(self.ids(),[cid(i) for i in (0,1,4)])
        self.comparison_export([0,1,4])
        self.changed.uncheck()
        self.assertIn("已暂停 → 可投放", self.one(3).inner_text())
        for width in (1280,1366,1540):
            self.p.set_viewport_size(dict(width=width,height=768))
            self.assertTrue(self.modal.evaluate("""e=>[e,...e.querySelectorAll('.tr-right,.tr-comparison')]
                .every(n=>n.scrollWidth<=n.clientWidth+1)"""),width)

    def test_product_filter_and_switching_identically_named_templates_keep_status_local(self):
        self.open.click()
        self.mine.click()
        self.assertIn("1 个已暂停",self.count.inner_text())
        self.binding_export([0])
        self.all.click()
        self.query.fill(cid(1))
        self.assertEqual(self.count.count(),0)
        self.assertNotIn("已暂停",self.templates.first.inner_text())
        self.binding_export([1])
        self.query.fill("")
        self.templates.last.click()
        self.assertEqual(self.count.count(),0)
        self.binding_export([13,14])
        self.compare.click()
        self.one(13).wait_for()
        self.assertEqual(self.ids(),[cid(13),cid(14)])
        self.assertIn("已暂停 → 可投放",self.one(13).inner_text())
        self.comparison_export([13,14])
        self.mine.click()
        self.one(0).wait_for()
        self.assertEqual(self.ids(),[cid(0)])
        self.assertIn("可投放 → 已暂停",self.one(0).inner_text())
        self.comparison_export([0])
        self.back.click()
        self.binding_export([0])

    def test_late_prior_reply_and_detached_download_do_not_reveal_previous_template(self):
        self.p.evaluate("window.delayPrior=true")
        self.open.click()
        self.save.evaluate("button=>window.oldBinding=button")
        self.compare.click()
        self.p.wait_for_function("pending.length===1")
        self.templates.last.click()
        self.p.wait_for_function("pending.length===2")
        self.p.evaluate("()=>pending[1]()")
        self.one(13).wait_for()
        self.p.evaluate("async()=>{pending[0]();await new Promise(resolve=>setTimeout(resolve))}")
        self.assertTrue(self.p.evaluate("priorReads[0].signal.aborted"))
        self.assertEqual(self.ids(),[cid(13),cid(14)])
        self.comparison_export([13,14])
        self.export.evaluate("button=>window.oldComparison=button")
        self.back.click()
        self.p.evaluate("""()=>{
          window.downloads=0;
          URL.createObjectURL=()=>{downloads++;throw Error('stale export')};
          oldBinding.click();oldComparison.click();
        }""")
        self.assertEqual(self.p.evaluate("downloads"),0)



@unittest.skipIf(comparison.ui.sync_playwright is None, "requires local Chromium")
class StateEvents(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        comparison.ui.TimingRoster.setUpClass.__func__(cls)

    tearDown = activity.TimingActivityUI.tearDown
    one = activity.TimingActivityUI.one
    pick = activity.TimingActivityUI.pick
    start = activity.TimingActivityUI.start
    download = activity.TimingActivityUI.download

    def setUp(self):
        activity.TimingActivityUI.setUp(self)
        self.p.evaluate("""()=>{
          data.templates[0].campaigns[0].serving_status='CAMPAIGN_PAUSED';
          data.templates[0].campaigns[7].serving_status='CAMPAIGN_STATUS_ENABLED';
          window.eventAt=(time,origin,before,after)=>({at:pin.day+'T'+time+'-08:00',origin,before,after});
          window.alter=d=>{
            for(const item of d.items){
              const log=item.days[0].log;
              if(item.campaign_id===data.templates[0].campaigns[0].campaign_id)
                log.state_events=[eventAt('01:01:02','manual','enabled','paused'),
                  eventAt('03:10:22','schedule','paused','enabled'),
                  eventAt('08:40:31','other','enabled','paused')];
              if(item.campaign_id===data.templates[0].campaigns[7].campaign_id)
                log.state_events=[eventAt('08:54:03','manual','enabled','paused')];
            }
          };
        }""")

    def test_budget_and_state_events_interleave_without_affecting_budget_totals(self):
        self.start()
        self.search.fill(cid(0))
        row=self.one(0)
        times=["00:17:26","01:01:02","03:10:22","06:04:16","07:15:03","08:27:12","08:40:31"]
        self.assertEqual(row.locator(".tr-event time").all_inner_texts(),times)
        states=row.locator(".tr-state-event")
        self.assertEqual(states.count(),3)
        self.assertIn("活动 已启用 → 已暂停",states.nth(0).inner_text())
        self.assertIn("活动 已暂停 → 已启用",states.nth(1).inner_text())
        self.assertEqual(row.locator(".tr-unchanged").count(),1)
        for label in ("活动启停 3 条","分时改额 1 次","手动改额 1 次","其他改额 1 次","金额未变 1 次"):
            self.assertIn(label,self.summary.inner_text())
        rows=self.download()
        self.assertEqual([r["操作时间（美西）"][11:19] for r in rows],times)
        self.assertEqual(list(rows[0])[-3:],["观测时活动状态","调整前活动状态","调整后活动状态"])
        self.assertEqual({r["观测时活动状态"] for r in rows},{"已暂停"})
        state_rows=[r for r in rows if r["调整前活动状态"]]
        self.assertEqual([(r["来源"],r["调整前活动状态"],r["调整后活动状态"]) for r in state_rows],
                         [("手动修改","已启用","已暂停"),("分时调整","已暂停","已启用"),("其他来源","已启用","已暂停")])
        for r in state_rows:
            self.assertEqual((r["调整前 USD"],r["调整后 USD"],r["是否改额"]),("","",""))
        money=[r for r in rows if r["调整前 USD"]]
        self.assertEqual([r["是否改额"] for r in money],["否","是","是","是"])
        self.assertTrue(all(not r["调整前活动状态"] and not r["调整后活动状态"] for r in money))
        self.assertEqual(money[2]["调整后 USD"],"18.1250")
        self.pick(activity.PREVIOUS).click()
        self.assertFalse(row.locator(".tr-state-event").count())
        prior,=self.download()
        self.assertEqual(prior["观测时活动状态"],"已暂停")
        self.assertTrue(prior["模板观测时间（美西）"].startswith(activity.DAY))
        self.assertTrue(prior["操作时间（美西）"].startswith(activity.PREVIOUS))
        self.assertEqual(prior["调整后活动状态"],"")

    def test_state_only_receipt_has_no_extra_blank_row_or_invented_budget(self):
        self.start()
        self.search.fill(cid(7))
        self.one(7).locator(".tr-state-event").wait_for()
        self.assertIn("活动启停 1 条",self.summary.inner_text())
        for label in ("分时改额 0 次","手动改额 0 次","金额未变 0 次"):
            self.assertIn(label,self.summary.inner_text())
        event,=self.download()
        self.assertEqual(event["操作时间（美西）"],activity.DAY+"T08:54:03-08:00")
        self.assertEqual((event["观测时活动状态"],event["调整前活动状态"],event["调整后活动状态"]),
                         ("可投放","已启用","已暂停"))
        self.assertEqual((event["调整前 USD"],event["调整后 USD"],event["是否改额"]),("","",""))

    def test_same_second_keeps_both_transitions_and_budget_without_implying_order(self):
        self.p.evaluate("""()=>{window.alter=d=>{
          d.items[0].days[0].log.state_events=[eventAt('06:04:16','manual','enabled','paused'),
                                             eventAt('06:04:16','other','paused','enabled')];
        }}""")
        self.start()
        self.search.fill(cid(0))
        self.assertIn("同秒",self.one(0).inner_text())
        self.assertIn("活动启停 2 条",self.summary.inner_text())
        self.assertEqual(self.one(0).locator(".tr-state-event").count(),2)
        rows=self.download()
        self.assertEqual(len(rows),6)
        tied=[r for r in rows if r["操作时间（美西）"][11:19]=="06:04:16"]
        self.assertCountEqual([(r["调整后活动状态"],r["调整后 USD"]) for r in tied],
                              [("已暂停",""),("已启用",""),("","20.00")])

    def test_invalid_or_out_of_scope_state_never_displays_or_downloads(self):
        faults=["e.before='paused'","e.after='archived'","e.before='ENABLED'","delete e.after",
                "e.origin='invalid'","e.after='=1+1'","e.at='2026-12-21T07:05:02-08:00'",
                "e.at='2026-12-22T07:05:02-07:00'","e.at='2026-12-22T09:03:01-08:00'",
                "l.state_events.reverse()","l.state_events=[]","l.state_events=e",
                "d.items[1].days[0].log.state_events=[e]","d.items[2].days[0].log.state_events=[e]"]
        self.open.click()
        for fault in faults:
            with self.subTest(fault=fault):
                self.p.evaluate("""()=>{window.alter=d=>{
                  const l=d.items[0].days[0].log;
                  l.state_events=[eventAt('07:05:02','manual','enabled','paused'),
                                  eventAt('08:00:00','other','paused','enabled')];
                  const e=l.state_events[0];"""+fault+"}}")
                self.show.click()
                self.error.wait_for()
                self.assertTrue(self.save.is_disabled())
                self.assertFalse(self.activities.count())
                self.assertFalse(self.summary.count())
                self.assertNotIn("=1+1",self.view.inner_text())
                self.back.click()
