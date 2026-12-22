"""Offline PC round trips from SP campaign rows to the strategy roster and back."""
import unittest

import test_v6_budget_cards_ui as cards
import test_v6_budget_history_ui as history
import test_v6_timing_roster_ui as timing


# Distinct in the API, but equal if converted to a JavaScript Number.
SOURCE = "91822222222000001"
TARGET = "91822222222000002"
PARENT, CHILD = "B0QA000018", "B0QA000014"
OTHER_PARENT, OTHER_CHILD = "B0QA000019", "B0QA000015"


ROSTER = r"""
([source, target, parent, child, otherParent, otherChild]) => {
  window.PilotTimingRoster={open:options=>{window.roster=options;}};
  RuiyiFocus.parents.push(otherParent);
  RuiyiFocus.children.push(otherChild);
  RuiyiFocus.pairs={[parent]:[child],[otherParent]:[otherChild]};
  window.queries=[];
  const fetchBudget=window.fetch;
  window.fetch=async (url,opts)=>{
    const u=new URL(url,'https://offline.invalid'), q=Object.fromEntries(u.searchParams);
    const response=await fetchBudget(url,opts);
    const other=q.parent_asin===otherParent;
    if(u.pathname==='/api/v2/products' && other){
      const d=await response.json();
      d.level='parent';
      d.items=[{parent_asin:otherParent,title:'另一试点父体',child_count:1,values:{}}];
      return {...response,json:async()=>d};
    }
    if(u.pathname!=='/api/v2/ads/campaigns')return response;
    queries.push(q);
    const d=await response.json();
    d.meta.summary_only=!q.search;
    if(other)Object.assign(d.meta,{parent_asin:otherParent,child_asin:null});
    // A text search also returns IDs that merely contain the selection.
    const ids=q.search ? ['3'+target,...(window.omitExact?[]:[target]),target+'5'] : [source,target];
    d.items=ids.map(id=>{
      const row=structuredClone(d.items[0]);
      row.campaign_id=row.budget_context.campaign_id=id;
      row.child_asins=[other?otherChild:child];
      row.parent_asins=[other?otherParent:parent];
      return row;
    });
    d.total=d.items.length;
    return {...response,json:async()=>d};
  };
  showList();
}
"""


@unittest.skipIf(cards.sync_playwright is None, "requires local Playwright")
class RosterNavigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cards.CampaignBudget.setUpClass.__func__(cls)

    tearDown = cards.CampaignBudget.tearDown

    def setUp(self):
        cards.CampaignBudget.setUp(self)
        p = self.page
        p.evaluate(cards.FIXTURE.replace("start_date:day", "start_date:'2026-10-25'"))
        p.evaluate(history.HISTORY)
        p.evaluate(ROSTER, [SOURCE, TARGET, PARENT, CHILD, OTHER_PARENT, OTHER_CHILD])
        p.locator('[data-vp=window-14]').click()
        trigger = self.row(SOURCE).locator('[data-vp=campaign-strategy]')
        trigger.click()
        self.assertEqual(trigger.evaluate("b=>[roster.origin===b,roster.campaignId]"), [True, SOURCE])
        self.assertEqual(p.evaluate("[roster.pin.parent_asin,roster.pin.child_asin,roster.pin.day]"),
                         [PARENT, CHILD, "2026-11-01"])
        self.assertEqual(p.evaluate("reads"), [])

    def row(self, campaign):
        return self.page.locator(f'[data-campaign-id="{campaign}"]').locator('xpath=ancestor::tr[1]')

    def choose(self, parent=PARENT, child=CHILD):
        self.page.evaluate("""([campaign_id,p,c])=>roster.onSelect({
          campaign_id,parents:[p],children:[c]})""", [TARGET, parent, child])

    def assert_selected(self, parent, child):
        p = self.page
        days = p.locator('[data-vp=budget-days]:visible')
        days.get_by_text("45.25", exact=False).first.wait_for()
        self.assertEqual(days.count(), 1)
        self.assertEqual(days.locator('.vp-operation').count(), 2)
        self.assertIn("06:10:45", days.inner_text())
        self.assertEqual(p.locator('[data-vp=window-14]').get_attribute("aria-pressed"), "true")
        for cid in ('3'+TARGET, TARGET, TARGET+'5'):
            expanded = self.row(cid).locator('[data-vp=budget-history]').get_attribute('aria-expanded')
            self.assertEqual(expanded, "true" if cid == TARGET else "false", cid)
        search, = p.evaluate("queries.filter(q=>q.search)")
        read, = p.evaluate("reads.map(r=>r.q)")
        self.assertEqual(search["search"], TARGET)
        self.assertEqual(read["campaign_id"], TARGET)
        for q in (search, read):
            self.assertEqual((q["parent_asin"], q.get("child_asin")), (parent, child))
            self.assertEqual((q["start_date"], q["end_date"], q["window"], q["release_id"]),
                             ("2026-10-25", "2026-11-01", "14", "1000000198"))

    def test_same_product_selects_exact_campaign_and_opens_its_log(self):
        self.choose()
        self.assert_selected(PARENT, CHILD)
        self.assertEqual(self.page.evaluate("calls.filter(p=>p==='products').length"), 1)

    def test_another_pilot_parent_drops_the_old_child_and_keeps_window(self):
        self.choose(OTHER_PARENT, OTHER_CHILD)
        self.assert_selected(OTHER_PARENT, None)
        self.assertEqual(self.page.evaluate("calls.filter(p=>p==='products').length"), 2)
        previous = self.page.evaluate("calls")
        self.choose()
        self.assertEqual(self.page.evaluate("calls"), previous)

    def test_real_dialog_highlights_the_source_and_links_to_a_sibling_campaign(self):
        p = self.page
        p.add_style_tag(path=cards.ROOT / "timing-roster.css")
        p.add_script_tag(path=cards.ROOT / "timing-roster.js")
        data = timing.sample()
        data.update(release_id=1000000198, day="2026-11-01", published_at="2026-11-01T02:30:00-08:00")
        template = data["templates"][0]
        data["templates"] = [template]
        template["campaigns"] = [dict(c, campaign_id=cid, parents=[PARENT], children=[CHILD],
                                      observed_at="2026-11-01T01:49:01-07:00")
                                 for c, cid in zip(template["campaigns"], [SOURCE, TARGET])]
        p.evaluate("""data=>{
          window.PilotV5={releaseContext:()=>({...roster.pin,release_kind:'focus',role:'viewer'})};
          const m=RuiyiFocus;
          m.pairs.P0QA000001=Array.from({length:13},(_,i)=>'B0TEST'+String(i).padStart(4,'0'));
          m.pairs.P0QA000002=Array.from({length:13},(_,i)=>'B1TEST'+String(i).padStart(4,'0'));
          m.parents=Object.keys(m.pairs);
          m.children=Object.values(m.pairs).flat();
          const directory=window.fetch;
          window.fetch=async (url,opts)=>{
            const u=new URL(url,'https://offline.invalid');
            if(u.pathname!=='/api/v2/ads/timing-roster')return directory(url,opts);
            calls.push('ads/timing-roster');
            window.rosterQuery=Object.fromEntries(u.searchParams);
            return {ok:true,json:async()=>data};
          };
        }""", data)
        # Rebuild the row's handler with the real module in place of the spy.
        p.locator('[data-vp=window-14]').click()
        self.row(SOURCE).locator('[data-vp=campaign-strategy]').click()
        modal = p.get_by_role("dialog", name="分时策略")
        self.assertEqual(modal.locator('tr[aria-current=true]').get_attribute('data-campaign-id'), SOURCE)
        modal.get_by_role("button", name="查看广告活动 "+TARGET, exact=True).click()
        self.assertEqual(modal.count(), 0)
        self.assert_selected(PARENT, CHILD)
        self.assertEqual(p.evaluate("rosterQuery"), dict(store_id="GOTONOVO-US", release_id="1000000198"))
        self.assertEqual(p.evaluate("calls.filter(v=>v==='ads/timing-roster').length"), 1)

    def test_substrings_alone_never_open_any_budget(self):
        self.page.evaluate("window.omitExact=true")
        self.choose()
        self.row('3'+TARGET).wait_for()
        self.assertEqual(self.page.evaluate("queries.at(-1).search"), TARGET)
        self.assertEqual(self.page.evaluate("reads"), [])
        self.assertEqual(self.page.locator('[data-vp=budget-history][aria-expanded=true]').count(), 0)

    def test_stale_selection_after_window_change_cannot_reopen_the_old_scope(self):
        p = self.page
        p.locator('[data-vp=window-30]').click()
        self.row(SOURCE).wait_for()
        previous = p.evaluate("calls")
        self.choose()
        self.choose(OTHER_PARENT, OTHER_CHILD)
        self.assertEqual(p.evaluate("calls"), previous)
        self.assertEqual(p.evaluate("queries.at(-1).window"), "30")
        self.assertEqual(p.evaluate("reads"), [])
