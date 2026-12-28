"""PC timing directory. All observation pairs are synthetic and stay in memory."""
from copy import deepcopy
import csv
import io
import unittest

import test_v6_timing_roster_ui as ui
from test_v6_timing_activity_ui import cid


OBSERVED, PRIOR = "2026-12-21", "2026-12-18"
FIRST, FLOOR = "2026-11-02", "2026-11-21"
BID, OLD_BID = "1.123456789012345678", "1.123456789012345677"
PERCENTAGE = "35.000000000007"
PRIVATE = "RAW-PRIVATE-DO-NOT-EXPORT"
CAMPAIGN = '@同名,"广告"'


def observations():
    now = ui.sample()
    now.update(first_day=FIRST, observed_day=OBSERVED)
    a, b = now["templates"]
    a["campaigns"] = a["campaigns"][:7]
    a["name"] = b["name"] = "=同名模板"
    facts = dict(base_value_type=0, range_type=2, base_strategy=3, base_bid=BID,
                 base_top_percentage="0.0000", base_product_page_percentage=PERCENTAGE,
                 base_rest_search_percentage=None)
    for template in (a, b):
        for c in template["campaigns"]:
            c.update(observed_at=OBSERVED+"T08:45:12-08:00", template_fields=facts.copy())
    items = a["campaigns"]
    items[0]["campaign_name"] = items[1]["campaign_name"] = CAMPAIGN
    items[2]["campaign_name"] = None
    items[3].update(daily_budget="1.00", base_budget="20.00")
    items[3]["template_fields"]["base_bid"] = "0.0500"
    items[5]["template_fields"]["base_bid"] = "0"
    items[6].update(template_fields=dict.fromkeys(facts), daily_budget=None)

    then = deepcopy(now)
    then.update(before_day=OBSERVED, search_first_day=FLOOR, observed_day=PRIOR,
                requested_day=PRIOR, membership_basis="daily_product_report")
    older, other = then["templates"]
    for t in then["templates"]:
        for c in t["campaigns"]:
            c["observed_at"] = PRIOR+"T07:21:04-08:00"
    older["name"] = "+旧名同键"
    prior = older["campaigns"]
    prior[0]["template_fields"]["base_bid"] = OLD_BID
    prior[3].update(daily_budget="20.00", base_budget="20")
    prior[3]["template_fields"]["base_bid"] = "0.05"
    prior[4]["base_budget"] = "19.999999999999"
    prior[5]["template_fields"]["base_bid"] = None
    # Campaign 1 has the same name but a different template key. Campaign 2
    # lacks earlier evidence. Campaign 9 exists only on the older observation.
    extra = dict(deepcopy(prior[2]), campaign_id=cid(9), campaign_name="旧版独有",
                 parents=["P0QA000001"], children=["B0QA000009"])
    prior.pop(2)
    other["campaigns"].append(prior.pop(1))
    older["campaigns"] = [extra, *reversed(prior)]
    return now, then


MOUNT = r"""([now,then])=>{
  Object.assign(window.pin,{start_date:'2026-12-17',end_date:'2026-12-17',
    operating_window:{start_date:now.first_day,end_date:pin.day}});
  Object.assign(window,{now,then,reads:[],priorReads:[],logs:[],pending:[],delayPrior:false});
  const read=async(signal,day)=>{
    reads.push({signal,day});
    const d=structuredClone(now);
    if(day){
      d.observed_day=d.requested_day=day;
      for(const t of d.templates)for(const c of t.campaigns)c.observed_at=day+'T08:45:12-08:00';
    }
    return d;
  };
  const readPrior=async(signal,before)=>{
    priorReads.push({signal,before});
    const reply=structuredClone(window.then);
    if(delayPrior)await new Promise(done=>pending.push(done));
    return reply;
  };
  const readLogs=async(signal,query)=>{
    logs.push(query);
    const {campaign_ids,...header}=query;
    return {...header,stage:pin.stage,timezone:now.timezone,currency:now.currency,
      published_at:pin.published_at,
      items:campaign_ids.split(',').map(campaign_id=>({campaign_id,days:[
        {day:query.end_date,intraday:false,log:{status:'empty',received_at:pin.published_at,events:[]}}
      ]}))};
  };
  const trigger=document.querySelector('#trigger');
  trigger.onclick=()=>PilotTimingRoster.open({origin:trigger,pin:window.pin,
    read,readPrior,readLogs,onSelect:c=>window.selected=c});
}"""


@unittest.skipIf(ui.sync_playwright is None, "requires local Chromium")
class BindingCompareUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ui.TimingRoster.setUpClass.__func__(cls)

    tearDown = ui.TimingRoster.tearDown

    def setUp(self):
        ui.TimingRoster.setUp(self)
        self.p.evaluate(MOUNT, observations())
        self.compare = self.modal.locator(".tr-compare-bindings")
        self.view = self.modal.locator(".tr-comparison")
        self.pairs = self.view.locator("tr[data-campaign-id]")
        self.changed = self.modal.locator(".tr-compare-changed")
        self.fields = self.modal.locator(".tr-binding-fields")
        self.save = self.modal.locator(".tr-binding-export")
        self.export = self.modal.locator(".tr-comparison-export")
        self.query = self.modal.locator(".tr-query")
        self.date = self.modal.get_by_label("美西观测日", exact=True)
        self.earlier = self.modal.locator(".tr-compare-date")
        self.back = self.modal.locator(".tr-show-bindings")

    def one(self, n):
        return self.modal.locator(f'tr[data-campaign-id="{cid(n)}"]')

    def ids(self):
        return self.pairs.evaluate_all("rows=>rows.map(r=>r.dataset.campaignId).sort()")

    def start(self):
        self.open.click()
        self.compare.click()
        self.pairs.first.wait_for()

    def download(self, button):
        with self.p.expect_download() as result:
            button.click()
        item = result.value
        self.assertIsNone(item.failure())
        text = item.path().read_text("utf-8-sig")
        self.assertNotIn(PRIVATE, text)
        for key in ("a"*64, "b"*64):
            self.assertNotIn(key, text)
        rows = list(csv.DictReader(io.StringIO(text)))
        for row in rows:
            self.assertFalse(any(v.lstrip().startswith(("=", "+", "-", "@")) for v in row.values()))
        return rows

    def test_current_fields_are_per_campaign_and_csv_obeys_filter_and_raw_precision(self):
        self.open.click()
        self.assertEqual(self.date.input_value(), OBSERVED)
        self.assertFalse(self.view.count())
        self.assertTrue(self.modal.locator(".tr-show-logs").is_visible())
        self.fields.click()
        self.assertEqual(self.one(0).locator("td").all_inner_texts()[1:],
                         ["0", "2", "3", BID, "0.0000%", PERCENTAGE+"%", "—"])
        self.assertEqual(self.one(6).locator("td").all_inner_texts()[1:], ["—"]*7)
        self.query.fill(cid(0))
        rows = self.download(self.save)
        self.assertEqual(len(rows), 1)
        for column, value in {
            "活动编号": "'"+cid(0), "模板名称": "'=同名模板", "活动名称": "'"+CAMPAIGN,
            "观测时间（美西）": OBSERVED+"T08:45:12-08:00",
            "基准类型码": "0", "范围码": "2", "基准策略码": "3", "基准竞价 USD": BID,
            "搜索首页顶部 %": "0.0000", "商品页面 %": PERCENTAGE, "其余搜索位置 %": "",
        }.items():
            self.assertEqual(rows[0][column], value)
        self.assertEqual(self.p.evaluate("[reads.length,priorReads.length,logs.length]"), [1, 0, 0])

    def test_match_by_campaign_and_template_keys_and_separate_observed_budget(self):
        self.start()
        self.assertEqual(self.p.evaluate("priorReads.map(r=>r.before)"), [OBSERVED])
        self.assertEqual(self.ids(), [cid(i) for i in range(7)])
        self.assertNotIn("旧版独有", self.view.inner_text())
        self.assertIn(PRIOR, self.view.inner_text())
        self.assertIn("模板关联改变", self.one(1).inner_text())
        self.assertIn("上次无绑定证据", self.one(2).inner_text())
        self.assertIn("观测预算不同", self.one(3).inner_text())
        self.assertIn("基准预算改变", self.one(4).inner_text())
        for i in (2, 5, 6):
            for claim in ("已关闭", "已停用", "已暂停", "已删除", "已解绑", "已启用"):
                self.assertNotIn(claim, self.one(i).inner_text())
        self.changed.check()
        self.assertEqual(self.ids(), [cid(0), cid(1), cid(4)])
        self.changed.uncheck()
        self.assertIn("$1.00", self.one(3).inner_text())
        self.assertIn("$20.00", self.one(3).inner_text())
        self.assertEqual(self.date.input_value(), OBSERVED)
        for width in (1280, 1366, 1536):
            self.p.set_viewport_size(dict(width=width, height=768))
            self.assertTrue(self.modal.evaluate("""e=>[e,...e.querySelectorAll('.tr-right,.tr-comparison')]
                .every(n=>n.scrollWidth<=n.clientWidth+1)&&e.getBoundingClientRect().right<=innerWidth"""), width)
        self.back.click()
        self.assertFalse(self.view.count())
        self.modal.locator(".tr-show-logs").click()
        self.modal.locator(".tr-log-summary").wait_for()
        self.assertEqual(self.p.evaluate("logs.map(q=>[q.observed_day,q.start_date,q.end_date])"),
                         [[OBSERVED, "2026-12-17", "2026-12-17"]])

    def test_comparison_csv_only_visible_pairs_and_no_implicit_missing_binding(self):
        self.start()
        self.changed.check()
        rows = self.download(self.export)
        self.assertEqual(len(rows), 3)
        self.assertEqual({r["活动编号"] for r in rows}, {"'"+cid(i) for i in (0, 1, 4)})
        self.changed.uncheck()
        self.modal.get_by_role("button", name="当前商品", exact=True).click()
        self.assertEqual(self.ids(), [cid(0)])
        first, = self.download(self.export)
        self.assertEqual((first["观测日"], first["对照日"], first["活动编号"]), (OBSERVED, PRIOR, "'"+cid(0)))
        self.assertEqual((first["上次基准竞价 USD"], first["本次基准竞价 USD"]), (OLD_BID, BID))
        self.assertEqual((first["上次模板名称"], first["本次模板名称"]), ("'+旧名同键", "'=同名模板"))
        self.modal.get_by_role("button", name="整个试点").click()
        self.query.fill(cid(2))
        missing, = self.download(self.export)
        self.assertEqual(missing["活动编号"], "'"+cid(2))
        self.assertTrue(all(not v for k, v in missing.items() if k.startswith("上次")))
        self.assertFalse(any(v in ("已关闭", "已删除", "已启用", OLD_BID) for v in missing.values()))
        self.assertNotIn("a"*64, self.modal.inner_text())

    def test_explicit_comparison_day_preserves_anchors_and_previous_lookup(self):
        self.start()
        self.assertEqual(self.earlier.input_value(), PRIOR)
        self.assertEqual([self.earlier.get_attribute(k) for k in ("min", "max")], [FIRST, "2026-12-20"])
        self.earlier.fill(OBSERVED)
        self.assertEqual(self.earlier.input_value(), PRIOR)
        self.earlier.fill("2026-11-10")
        self.assertEqual(self.ids(), [cid(i) for i in range(7)])
        self.assertIn("2026-11-10", self.view.inner_text())
        self.assertEqual(self.date.input_value(), OBSERVED)
        self.changed.check()
        self.assertFalse(self.pairs.count())
        self.assertTrue(self.export.is_disabled())
        self.modal.locator(".tr-prev-verified").click()
        self.assertEqual(self.ids(), [cid(i) for i in (0, 1, 4)])
        self.assertEqual(self.p.evaluate("reads.map(r=>r.day)"), [None, "2026-11-10"])
        self.assertEqual(self.p.evaluate("priorReads.map(r=>r.before)"), [OBSERVED])

    def test_internal_metadata_and_raw_template_ids_never_appear_in_dom_or_download(self):
        self.p.evaluate("""secret=>{
           for(const d of [now,then])for(const t of d.templates){
             t.uuid=secret;t.user_name=secret;
             for(const c of t.campaigns){c.operator_id=secret;c.raw_payload={note:secret};}
           }
        }""", PRIVATE)
        self.open.click()
        self.assertEqual(len(self.download(self.save)), 7)
        self.assertNotIn(PRIVATE, self.modal.inner_html())
        self.compare.click()
        self.pairs.first.wait_for()
        self.assertEqual(len(self.download(self.export)), 7)
        self.assertNotIn(PRIVATE, self.modal.inner_html())
        self.modal.locator(".tr-template").last.click()
        self.assertEqual(self.ids(), [cid(13), cid(14)])
        rows = self.download(self.export)
        self.assertEqual(len(rows), 2)
        self.assertFalse(any("'"+cid(1) in row.values() for row in rows))

    def test_short_search_window_and_no_prior_observation_preserve_current_bindings(self):
        self.p.evaluate("""()=>{
          now.first_day=then.first_day=then.search_first_day=pin.operating_window.start_date='2026-12-16';
          then.status='unavailable';then.templates=[];
          delete then.observed_day;delete then.requested_day;delete then.membership_basis;
        }""")
        self.open.click()
        self.compare.click()
        self.view.wait_for()
        self.assertNotIn(PRIOR, self.view.inner_text())
        self.assertFalse(self.pairs.count())
        self.assertFalse(self.export.is_visible())
        self.assertEqual(self.p.evaluate("priorReads.map(r=>r.before)"), [OBSERVED])
        self.back.click()
        self.assertIn("$20.00", self.one(0).inner_text())
        self.assertEqual(self.p.evaluate("reads.length"), 1)

    def test_older_entry_with_no_field_projection_is_unknown_and_never_a_zero_or_change(self):
        self.p.evaluate("""()=>{
            delete then.templates[0].campaigns.find(c=>c.campaign_id===now.templates[0].campaigns[0].campaign_id)
              .template_fields;
        }""")
        self.start()
        self.assertIn("7 项缺值", self.one(0).inner_text())
        self.changed.check()
        self.assertEqual(self.ids(), [cid(1), cid(4)])
        self.changed.uncheck()
        rows = self.download(self.export)
        first = next(r for r in rows if r["活动编号"] == "'"+cid(0))
        self.assertEqual((first["上次基准竞价 USD"], first["本次基准竞价 USD"]), ("", BID))
        self.assertEqual((first["上次基准类型码"], first["本次基准类型码"]), ("", "0"))

    def test_invalid_version_scope_search_bounds_or_receipt_day_never_offer_comparison(self):
        prior = observations()[1]
        for change in (
            "d.release_id++", "d.store_id='other'", "d.day=d.observed_day",
            "d.before_day=d.day", "d.search_first_day=d.first_day", "d.search_first_day='2026-11-22'",
            "d.requested_day=d.before_day", "delete d.observed_day",
            "d.requested_day=d.observed_day=d.before_day",
            "c.observed_at=d.before_day+'T07:21:04-08:00'",
            "c.children=['B0PRIVATE9']", "c.template_fields.base_value_type=true",
            "c.template_fields.base_bid=0.5", "c.template_fields.base_strategy=1000",
            "delete c.template_fields.range_type", "c.template_fields.base_bid='1.1234567890123456789'",
        ):
            with self.subTest(change=change):
                self.p.evaluate("d=>{window.then=d;const c=d.templates[0].campaigns[0];"+change+"}", prior)
                self.open.click()
                self.compare.click()
                self.view.get_by_role("alert").wait_for()
                self.assertFalse(self.pairs.count())
                self.assertFalse(self.export.is_visible())
                self.assertNotIn(OLD_BID, self.modal.inner_text())
                self.p.keyboard.press("Escape")
                self.modal.wait_for(state="detached")

    def test_change_observation_or_release_cancels_late_prior_reply(self):
        self.p.evaluate("window.delayPrior=true")
        self.open.click()
        self.compare.click()
        self.p.wait_for_function("pending.length===1")
        self.date.fill("2026-12-19")
        self.compare.wait_for()
        self.assertTrue(self.p.evaluate("priorReads[0].signal.aborted"))
        self.p.evaluate("pending[0]()")
        self.assertFalse(self.view.count())
        self.assertEqual(self.date.input_value(), "2026-12-19")
        self.compare.click()
        self.p.wait_for_function("pending.length===2")
        self.p.evaluate("""()=>{
            pin.release_id++;
            dispatchEvent(new Event("pilot-v6-context"));pending[1]();
        }""")
        self.modal.wait_for(state="detached")
        self.assertTrue(self.p.evaluate("priorReads[1].signal.aborted"))
        self.assertEqual(self.p.evaluate("priorReads.map(x=>x.before)"), [OBSERVED, "2026-12-19"])
        self.assertTrue(self.open.evaluate("e=>e===document.activeElement"))

    def test_close_while_loading_discards_rows_and_returns_focus(self):
        self.p.evaluate("window.delayPrior=true")
        self.open.click()
        self.compare.click()
        self.p.wait_for_function("pending.length===1")
        self.p.keyboard.press("Escape")
        self.modal.wait_for(state="detached")
        self.assertTrue(self.p.evaluate("priorReads[0].signal.aborted"))
        self.p.evaluate("pending[0]()")
        self.assertTrue(self.open.evaluate("e=>e===document.activeElement"))
        self.assertFalse(self.modal.count())
        self.assertFalse(self.p.evaluate("!!window.selected"))

    def test_close_cancels_evidence_before_the_browser_posts_its_close_event(self):
        self.p.evaluate("window.delayPrior=true")
        for i,action in enumerate((
                "d.querySelector('.tr-close').click()",
                "d.querySelector('.tr-query').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}))",
                "d.dispatchEvent(new Event('cancel',{cancelable:true}))",
                "d.click()")):
            self.open.click()
            self.compare.click()
            self.p.wait_for_function("pending.length==="+str(i+1))
            result=self.p.evaluate("()=>{const d=document.querySelector('dialog.troster');"+action+
                ";const seen=priorReads.at(-1).signal.aborted;pending.at(-1)();return [seen,d.isConnected];}")
            self.assertEqual(result,[True,False])
            self.assertTrue(self.open.evaluate("e=>e===document.activeElement"))
            self.assertFalse(self.modal.count())
