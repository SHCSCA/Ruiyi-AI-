"""PC day-to-group drilldown from a product search report with zero term rows."""
import csv
import io
import unittest

import test_v6_group_compare_ui as comparison


DIRECTED, COMMON, NO_MATCH, MISSING, UNLINKED = [f"2025-12-{d}" for d in range(19, 24)]
CUTOFF = "2026-12-22T04:52:00.000000+00:00"
CAMPAIGN = "91822222222000001"
PROOF = "a"*64


def gid(i):
    return str(98111111111000000+i)


# All five dates are within this publication even though the quick annual
# preset no longer includes the first two. All data below are synthetic.
MOUNT = r"""async settings=>{
  const days=Array.from({length:settings?.days||5},(_,i)=>new Date(Date.UTC(2025,11,19+i)).toISOString().slice(0,10));
  const cid='91822222222000001',gid=i=>String(98111111111000000n+BigInt(i));
  const stamp='2026-12-16T19:04:59-08:00',received='2026-12-18T00:40:42-08:00';
  const published='2026-12-21T20:51:50-08:00',cut='2026-12-22T04:52:00.000000+00:00';
  const child='B0QA000000',parent='P0QA000000',selection={child_asin:child,parent_asin:parent,
    unassigned:false,category:'ALL'};
  window.RuiyiFocus={enabled:true,release_kind:'focus',children:[child],parents:[parent]};
  const initial={ad_type:'SP',start_date:days[0],end_date:days.at(-1)};
  const scope={store_id:'GOTONOVO-US',stage:'preview',release_id:1000000134,currency:'USD',
    timezone:'America/Los_Angeles',attribution:'provider_default',...initial,targeted_as_of:cut};
  const amount=i=>({cost:i===0?'2.600123456789':'1.25',clicks:1,orders:0,units:0,sales:'0.00',impressions:19});
  const reports=(index,i)=>({
    campaign_id:cid,group_id:gid(i),shared:i===1,
    product:{status:'ready',source:'account',received_at:stamp,rows:1,
      values:index===2&&settings?.sales?{...amount(i),orders:2,units:2,sales:'117.42'}:amount(i)},
    terms:index===3?{status:'missing',rows:null,values:null,source:null,received_at:null}:
      index===2&&settings?.sales?{status:'ready',rows:1,source:'openapi',received_at:received,
         values:{...amount(i),cost:'2.600123456790'}}:
      {status:index===2?'no_record':'empty',rows:0,source:index===0?'group':'openapi',
       received_at:received,values:null}
  });
  const cards=fixed=>days.map((day,i)=>({
    day,status:i===2&&settings?.sales?'ready':i<3?'empty':'missing',
    rows:i===2&&settings?.sales?1:i<3?0:null,received_at:i<3?received:null,
    term_provider:i===0?'mcp':i<3?'openapi':null,
    product_status:i<4?'captured':'missing',product_matched:i<4,
    product_source:i<4?'mcp':null,product_observed_at:i<4?stamp:null,
    product_intraday:false,product_after_release:false,
    ...(i?{}:{product_incomplete:true,term_source:'group',term_expected_groups:fixed?1:21,
       term_received_groups:fixed?1:21,term_empty_groups:fixed?1:21})
  }));
  Object.assign(window,{calls:[],signals:[],active:true,alter:()=>{},delay:false,pending:[]});
  const request=async(path,q,signal)=>{
    if(path!=='ads/product-terms')throw Error('unexpected request');
    calls.push(structuredClone(q));
    const fixed=!!q.group_id,evidence_id=(fixed?'b':'a').repeat(64);
    const data={...scope,evidence_id,campaign_id:q.campaign_id??null,group_id:q.group_id??null,
      search:q.search||'',independent_snapshot:true,source:'lingxing-mixed',status:'partial',
      observed_at:received,published_at:published,covered_days:3,closed_days:3,intraday_days:0,
      expected_days:days.length,days:cards(fixed),items:[],total:0,page:q.page,page_size:q.page_size,
      product:{...selection,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',
        matched_days:4,available_days:3,covered_days:4,openapi_days:0,mcp_days:4,mcp_intraday_days:0,
        mcp_after_release_days:0,group_days:0,term_group_days:1}};
    if(q.source_groups_day){
      signals.push(signal);
      const day=q.source_groups_day,index=days.indexOf(day),page=Number(q.source_groups_page);
      const total=index===0?21:1;
      data.group_day={...scope,evidence_id,day,basis:'whole_group',page,page_size:20,total,
        items:Array.from({length:total},(_,i)=>reports(index,i)).slice((page-1)*20,page*20)};
      alter(data.group_day,data);
      if(delay)await new Promise(done=>pending.push(done));
    }
    if(q.compare_group){
      const id=Number(BigInt(q.group_id)-BigInt(gid(0)));
      const blank={cost:null,sales:null,clicks:null,impressions:null,orders:null,units:null};
      const summary=Object.fromEntries(Object.keys(blank).map(k=>[k,{product:null,terms:null,
        comparable_days:0,different_days:0,difference:null}]));
      const unavailable={status:'unlinked',rows:null,values:null,source:null,received_at:null};
      data.comparison={...scope,evidence_id,group_id:q.group_id,campaign_id:q.campaign_id,
        basis:'whole_group',published_at:published,summary,days:days.map((day,i)=>{
          const {product,terms}=reports(i,id);
          return {day,shared:i<4&&id===1,linked:i<4,difference:blank,
            product:i<4?product:unavailable,terms:i<4?terms:unavailable};
        })};
    }
    return data;
  };
  await PilotTermReport.mount(document.querySelector('main'),{store:scope.store_id,stage:scope.stage,
    release:scope.release_id,product:selection,request,current:()=>active},initial);
}"""


@unittest.skipIf(comparison.sync_playwright is None, "requires offline Chromium")
class TermGroupDayUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        comparison.ComparisonUI.setUpClass.__func__(cls)

    tearDown = comparison.ComparisonUI.tearDown

    def setUp(self):
        comparison.ComparisonUI.setUp(self)
        self.p.add_script_tag(path=comparison.ROOT/"term-report.js")
        self.p.evaluate(MOUNT)
        self.coverage = self.p.locator("details.trp-receipts")
        self.panel = self.at("group-day-panel")
        self.rows = self.panel.locator("tr[data-group-id]")
        self.export = self.at("group-day-export")
        self.search = self.at("search")

    def at(self, key):
        return self.p.locator(f'[data-trp="{key}"]')

    def trigger(self, day=DIRECTED):
        return self.p.locator(f'[data-trp=group-day-open][data-day="{day}"]')

    def row(self, index=0):
        return self.panel.locator(f'tr[data-group-id="{gid(index)}"]')

    def select(self, index=0):
        return self.row(index).locator("[data-trp=group-day-select]")

    def expand(self):
        if not self.coverage.evaluate("e=>e.open"):
            self.coverage.locator("summary").click()

    def show(self, day=DIRECTED):
        self.expand()
        self.trigger(day).click()
        self.rows.first.wait_for()

    def queries(self):
        return self.p.evaluate("calls.filter(q=>q.source_groups_day)")

    def test_empty_terms_still_reach_comparison_and_return_to_pinned_product_filter(self):
        self.assertFalse(self.at("term").count())
        self.assertFalse(self.at("only-group").count())
        self.assertEqual(self.queries(), [])
        self.search.fill("  Tea  Cup ")
        self.at("search_mode").select_option("exact")
        self.at("match_type").select_option("BROAD")
        self.at("advanced").locator("summary").click()
        self.at("clicks_min").fill("1")
        self.at("include_partial").check()
        self.at("apply").click()
        self.show()
        self.assertEqual(self.at("group-day-open").count(), 4)
        self.assertFalse(self.trigger(UNLINKED).count())
        self.assertEqual(self.rows.count(), 20)
        q, = self.queries()
        original = self.p.evaluate("calls[1]")
        self.assertEqual(q, dict(original, page=1, targeted_as_of=CUTOFF, evidence_id=PROOF,
                                 source_groups_day=DIRECTED, source_groups_page=1))
        self.assertIn("共享", self.row(1).inner_text())
        self.assertIn("2.600123456789", self.row().inner_text())
        self.select().click()
        self.at("all-groups").wait_for()
        self.assertFalse(self.at("group-day-open").count())
        selected = self.p.evaluate("calls.find(q=>q.group_id&&!q.compare_group)")
        self.assertEqual([selected[k] for k in ("campaign_id", "group_id", "targeted_as_of")],
                         [CAMPAIGN, gid(0), CUTOFF])
        self.assertNotIn("evidence_id", selected)
        self.assertTrue(self.p.locator("[data-cmp=panel]").evaluate("e=>e.open"))
        self.p.locator("[data-cmp=summary]").wait_for()
        self.assertIn("定向组空回执", self.p.locator("[data-cmp=rows]").inner_text())
        self.at("all-groups").click()
        self.at("group-day-open").first.wait_for(state="attached")
        self.assertEqual(self.search.input_value(), "  Tea  Cup ")
        self.assertEqual(self.at("match_type").input_value(), "BROAD")
        self.assertEqual(self.at("clicks_min").input_value(), "1")
        self.assertTrue(self.at("include_partial").is_checked())
        restored = self.p.evaluate("calls.at(-1)")
        self.assertEqual(restored, dict(original, targeted_as_of=CUTOFF, evidence_id=PROOF))
        self.assertTrue(self.trigger().evaluate("e=>document.activeElement===e"))

    def test_older_business_day_opens_its_comparison_page_and_restores_trigger_focus(self):
        self.p.evaluate(MOUNT, {"days": 35})
        self.show()
        self.select().click()
        self.p.locator("[data-cmp=summary]").wait_for()
        self.assertIn("2 / 2", self.p.locator("[data-cmp=page]").inner_text())
        focused = self.p.locator(f'tr[data-cmp-day="{DIRECTED}"][aria-current="date"]')
        self.assertTrue(focused.is_visible())
        self.assertIn("定向组空回执", focused.inner_text())
        self.assertEqual(self.p.locator('tr[aria-current="date"]').count(), 1)
        self.assertEqual(self.p.evaluate("calls.at(-1).start_date"), DIRECTED)
        self.assertEqual(self.p.evaluate("calls.at(-1).end_date"), "2026-01-22")
        self.at("all-groups").click()
        self.trigger().wait_for()
        self.assertTrue(self.trigger().evaluate("e=>document.activeElement===e"))
        self.assertFalse(self.p.locator("[data-cmp=panel]").count())

    def test_distinguish_group_and_account_empty_no_match_and_missing_proof(self):
        self.expand()
        for day, label in ((DIRECTED, "定向组空回执"), (COMMON, "源报表为空"),
                           (NO_MATCH, "本组无匹配"), (MISSING, "缺原词回执")):
            self.trigger(day).click()
            self.row().wait_for()
            self.assertIn(label, self.row().inner_text())
        self.assertEqual([r["source_groups_day"] for r in self.queries()], [DIRECTED, COMMON, NO_MATCH, MISSING])

    def test_paging_and_export_include_each_group_once_without_inventing_term_values(self):
        self.show()
        self.assertTrue(self.at("group-day-prev").is_disabled())
        self.at("group-day-next").click()
        self.row(20).wait_for()
        self.assertEqual(self.rows.count(), 1)
        self.assertTrue(self.at("group-day-next").is_disabled())
        self.assertEqual([q["source_groups_page"] for q in self.queries()], [1, 2])
        with self.p.expect_download() as download:
            self.export.click()
        file = download.value
        self.assertIsNone(file.failure())
        rows = list(csv.DictReader(io.StringIO(file.path().read_text("utf-8-sig"))))
        self.assertEqual(len(rows), 21)
        self.assertEqual({v for row in rows for v in row.values() if v.startswith("'981111")},
                         {"'"+gid(i) for i in range(21)})
        for row in rows:
            self.assertIn("'"+CAMPAIGN, row.values())
            self.assertIn(DIRECTED, row.values())
            self.assertIn(CUTOFF, row.values())
            self.assertEqual(row["推广商品点击"], "1")
            self.assertEqual(row["推广商品广告销售额 USD"], "0.00")
            for field in ("原词点击", "点击差额", "原词花费 USD", "花费差额 USD",
                          "原词广告销售额 USD", "广告销售额差额 USD"):
                self.assertEqual(row[field], "")
        self.assertEqual(rows[0]["推广商品花费 USD"], "2.600123456789")
        self.at("group-day-prev").click()
        self.row().wait_for()
        self.assertEqual(self.rows.count(), 20)
        self.assertTrue(all(q["evidence_id"] == PROOF and q["targeted_as_of"] == CUTOFF for q in self.queries()))

    def test_zero_terms_after_search_do_not_mask_positive_group_sales_or_negative_cost_gap(self):
        self.p.evaluate(MOUNT, {"sales": True})
        self.search.fill("ZZ-no-match")
        self.at("apply").click()
        self.show(NO_MATCH)
        self.assertFalse(self.at("term").count())
        self.assertIn("广告销售额有差异", self.row().inner_text())
        with self.p.expect_download() as download:
            self.export.click()
        row, = csv.DictReader(io.StringIO(download.value.path().read_text("utf-8-sig")))
        self.assertEqual((row["推广商品广告销售额 USD"], row["原词广告销售额 USD"],
                          row["广告销售额差额 USD"]), ("117.42", "0.00", "117.42"))
        self.assertEqual((row["点击差额"], row["订单差额"], row["花费差额 USD"]),
                         ("0", "2", "-0.000000000001"))
        self.assertEqual(self.queries()[0]["search"], "ZZ-no-match")

    def test_incomplete_or_crossed_second_page_never_produces_partial_csv(self):
        self.show()
        self.p.evaluate("""()=>{
            window.exports=0;
            URL.createObjectURL=()=>{exports++;throw Error('partial download')};
            window.alter=d=>{
                if(d.page===2)d.items[0].group_id='98111111111000000';
            };
        }""")
        self.export.click()
        self.p.wait_for_function("calls.some(q=>q.source_groups_page===2)")
        self.panel.get_by_text("导出未完成", exact=False).wait_for()
        self.assertEqual(self.p.evaluate("window.exports"), 0)
        self.assertTrue(self.coverage.is_visible())

    def test_bad_day_release_scope_or_duplicate_cannot_replace_main_list(self):
        self.expand()
        cases = [
            "d.release_id++", "d.store_id='other'", "d.day='2025-12-20'", "d.evidence_id='f'.repeat(64)",
            "d.start_date=d.end_date", "d.targeted_as_of=d.targeted_as_of.replace('52:00','52:01')",
            "d.items[1]=d.items[0]", "d.items.pop()", "d.items[0].shared='false'",
            "d.items[0].terms.values=d.items[0].product.values", "response.release_id++",
        ]
        for change in cases:
            with self.subTest(change=change):
                self.p.evaluate("()=>{window.alter=(d,response)=>{"+change+"}}")
                self.trigger().click()
                self.at("group-day-error").wait_for()
                self.assertFalse(self.rows.count())
                self.assertFalse(self.p.locator("[data-trp=group-day-export]:visible:enabled").count())
                self.assertTrue(self.coverage.is_visible())
                self.assertEqual(self.p.evaluate("calls.filter(q=>!q.source_groups_day).length"), 1)

    def test_replacing_day_and_drafting_filters_ignore_late_responses(self):
        self.expand()
        self.p.evaluate("window.delay=true")
        self.trigger().click()
        self.p.wait_for_function("pending.length===1")
        self.p.evaluate("window.delay=false")
        self.trigger(MISSING).click()
        self.assertIn("缺", self.row().inner_text())
        self.assertTrue(self.p.evaluate("signals[0].aborted"))
        self.p.evaluate("pending[0]()")
        self.assertEqual(self.rows.count(), 1)
        self.assertIn("缺", self.row().inner_text())
        self.p.evaluate("window.delay=true")
        self.trigger(COMMON).click()
        self.p.wait_for_function("pending.length===2")
        self.search.fill("待应用")
        self.assertTrue(self.p.evaluate("signals.at(-1).aborted"))
        self.p.evaluate("pending[1]()")
        self.assertFalse(self.panel.is_visible())
        self.assertFalse(self.export.is_visible())
        self.assertTrue(self.coverage.is_visible())

    def test_close_while_export_pending_disables_detached_actions_and_discards_reply(self):
        self.show()
        self.export.evaluate("""b=>{
            window.oldExport=b;window.downloads=0;window.delay=true;
            URL.createObjectURL=()=>{downloads++;throw Error('stale export')};
        }""")
        self.select().evaluate("b=>{window.oldSelect=b}")
        self.export.click()
        self.p.wait_for_function("pending.length===1")
        self.at("group-day-close").click()
        self.assertTrue(self.p.evaluate("signals[1].aborted"))
        self.assertTrue(self.trigger().evaluate("e=>document.activeElement===e"))
        self.p.evaluate("()=>{pending[0]();oldSelect.click();oldExport.click()}")
        self.assertFalse(self.panel.is_visible())
        self.assertEqual(self.p.evaluate("[downloads,calls.length]"), [0, 3])
        self.p.evaluate("window.delay=false")
        self.trigger(COMMON).click()
        self.row().wait_for()
        self.p.evaluate("()=>{oldSelect.click();oldExport.click()}")
        self.assertEqual(self.p.evaluate("[downloads,calls.length]"), [0, 4])
        self.assertFalse(self.at("all-groups").count())
        self.assertIn("源报表为空", self.row().inner_text())
