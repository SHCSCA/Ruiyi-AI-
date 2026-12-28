"""Offline PC search-word days: an ad-group membership need not have a query row."""
import shutil
import unittest

import test_v6_group_compare_ui as pc
import test_v6_scoped_words_ui as scoped


FIRST, UNLINKED, NO_MATCH, MISSING, EMPTY = [f"2026-12-{n}" for n in range(14, 19)]
PARENT, CHILD = "P0QA000001", "B0QA000001"
CAMPAIGN, GROUP = "9012345678901234", "9023456789012345"


FIXTURE = r"""()=>{
  const days=['2026-12-14','2026-12-15','2026-12-16','2026-12-17','2026-12-18'];
  const child='B0QA000001',parent='P0QA000001';
  const meta={store_id:'GOTONOVO-US',release_id:1000000045,stage:'preview',category:'ALL',
    start_date:days[0],end_date:days.at(-1)};
  const scope={ad_type:'SP',campaign_id:'9012345678901234',group_id:'9023456789012345'};
  const product={child_asin:child,parent_asin:parent,category:'ALL'};
  const published_at='2026-12-20T11:30:00-08:00',received='2026-12-19T16:08:14-08:00';
  const metrics={basis:'source',impressions:5,clicks:1,cost:'2.65',cpc:'2.65',orders:1,
    units:1,sales:'10.00',acos:'26.50',roas:'3.77'};
  const word={...scope,query:'  Shower  Faucet ',term_id:'c'.repeat(64),shared:false,child_asins:[child],
    product_count:1,linked_dates:[days[0]],first_observed:days[0],last_observed:days[0],
    observed_days:1,source_rows:1,match_types:['BROAD'],metrics};
  const cards=days.map((day,i)=>({day,product_matched:i!==1,product_status:'captured',
    product_source:i===2?'mcp':i===4?'group':'openapi',product_observed_at:received,
    product_after_release:false,product_intraday:false,
    status:i===4?'empty':i===3?'missing':'ready',rows:i===4?0:i===3?null:1,received_at:i===3?null:received,
    ...(i===4?{term_source:'group',term_empty_groups:1,term_expected_groups:1,
               term_received_groups:1,product_incomplete:true}:{})}));
  window.RuiyiFocus={enabled:true,release_kind:'focus',parents:[parent],children:[child],pairs:{[parent]:[child]}};
  Object.assign(window,{calls:[],changes:()=>{},tamperLog:false,slow:false});
  const json=d=>({status:200,ok:true,json:async()=>structuredClone(d)});
  window.fetch=async(url,opts)=>{
    const u=new URL(url,'https://offline.invalid'),path=u.pathname.replace('/api/v2/','');
    const q=Object.fromEntries(u.searchParams);
    calls.push({path,q});
    if(path==='products')return json({meta,level:'child',total:1,items:[{...product,title:'示例款',values:{}}]});
    if(path==='ads/product-terms'){
      const d={...meta,published_at,ad_type:'SP',campaign_id:null,group_id:null,search:'',
        source:'lingxing-mcp',attribution:'provider_default',independent_snapshot:true,timezone:'America/Los_Angeles',
        currency:'USD',status:'partial',observed_at:received,page:1,page_size:25,total:1,items:[word],
        covered_days:4,closed_days:4,intraday_days:0,expected_days:5,days:cards,evidence_id:'a'.repeat(64),
        targeted_as_of:'2026-12-20T20:00:00.000000+00:00',product:{...product,
          unassigned:false,channel:'SP',supported:true,metrics_basis:'group_on_linked_days',
          matched_days:4,covered_days:5,available_days:3,openapi_days:3,mcp_days:1,
          mcp_intraday_days:0,mcp_after_release_days:0,group_days:1,term_group_days:1}};
      if(q.term_id){
        d.daily_basis='whole_group';d.term=word;d.total=5;d.detail_date=days[0];d.target_total=1;
        d.targets=[{target_type:'keyword',target_text:'Shower',target_id:'120',match_type:'broad',metrics,page:1,row:2}];
        d.items=cards.map((r,i)=>({day:r.day,status:i===0?'ready':i===3?'missing':i===4?'empty':'no_record',
          metrics:i===0?metrics:null,received_at:r.received_at,source_rows:i===0?1:i===3?null:0,
          linked:r.product_matched,product_source:r.product_source,
          product_count:i===1?null:i===2?2:1,child_asins:i===1?[]:[child],
          ...(i===4?{term_group_received:true,term_group_empty:true,term_group_received_at:received}:{})}));
        changes(d);
      }
      return json(d);
    }
    if(path==='ads/execution-evidence'){
      const day=q.start_date;
      if(slow){window.heldSignal=opts.signal;await new Promise(done=>window.complete=done);}
      return json({...meta,...scope,start_date:day,end_date:day,published_at,product_scope:product,
        source:'lingxing-mcp',status:'ready',independent_snapshot:true,campaign_access:false,
        timezone:'America/Los_Angeles',historical_metrics:false,after_release:false,truncated:false,
        observed_at:published_at,first_day:day,last_day:day,total:1,
        items:[{...scope,day,local_time:day+' 23:02:33',time_ambiguous:false,object_type:'keyword',
          kind:'bid',before:'1.00',after:'1.20',success:true,changed:true,source:'分时策略',event_id:'e'.repeat(64),
          page:1,row:2,received_at:published_at}],...(tamperLog?{group_id:'999'}:{})});
    }
    throw Error('unexpected path');
  };
  window.PilotV6Products.open({...meta,level:'child',boundParent:parent,asin:child,tab:'terms',canOperate:true});
}"""


@unittest.skipIf(pc.sync_playwright is None, "requires offline Chromium")
class TermGroupLogUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pc.ComparisonUI.setUpClass.__func__(cls)

    tearDown = pc.ComparisonUI.tearDown

    def setUp(self):
        pc.ComparisonUI.setUp(self)
        self.p.set_content('<main style="width:1100px"><section id="tab-adsdata"></section></main>')
        for name in ("term-report", "products", "execution"):
            self.p.add_style_tag(path=pc.ROOT/(name+".css"))
        for name in ("term-group-day", "term-report", "group-compare", "execution", "products"):
            self.p.add_script_tag(path=pc.ROOT/(name+".js"))
        self.p.evaluate(FIXTURE)

    def at(self, k):
        return self.p.locator(f'[data-trp="{k}"]')

    def pick(self, day):
        self.p.locator(f'[data-trp="day"][data-date="{day}"]').click()

    def logs(self):
        return self.p.evaluate("calls.filter(r=>r.path==='ads/execution-evidence').map(r=>r.q)")

    def test_empty_missing_or_no_query_day_has_group_scope_but_no_term_amount_or_monitor(self):
        self.at("term").click()
        self.assertTrue(self.at("term-log").is_visible())
        self.assertTrue(self.at("join").is_visible())
        self.assertFalse(self.at("group-day-log").count())
        self.pick(UNLINKED)
        self.assertFalse(self.at("group-day-log").count())
        self.assertFalse(self.at("term-log").count())
        for day in (NO_MATCH, MISSING, EMPTY):
            self.pick(day)
            self.assertFalse(self.at("join").count())
            self.assertFalse(self.at("term-log").count())
            self.assertFalse(self.at("targets").count())
            self.assertNotIn("$", self.at("selected").inner_text())
            self.at("group-day-log").click()
            self.at("term-execution").get_by_text("23:02:33", exact=False).first.wait_for()
            self.assertIn("不能据此判断", self.p.locator("main").inner_text())
            self.assertEqual(self.logs()[-1], dict(store_id="GOTONOVO-US", release_id="1000000045",
                child_asin=CHILD, parent_asin=PARENT, category="ALL", campaign_id=CAMPAIGN,
                group_id=GROUP, ad_type="SP", start_date=day, end_date=day))
            self.at("term-return").click()
            self.assertIn(day, self.at("selected").inner_text())
            self.assertFalse(self.at("join").count())
        self.assertEqual(self.p.evaluate("calls.filter(r=>r.path==='ads/product-terms').length"), 2)
        self.assertEqual(len(self.logs()), 3)

    def test_same_day_action_has_no_visibility_beyond_authorized_group(self):
        self.p.evaluate("window.tamperLog=true")
        self.at("term").click()
        self.pick(MISSING)
        self.at("group-day-log").click()
        panel = self.at("term-execution")
        panel.get_by_role("alert").wait_for()
        self.assertNotIn("23:02:33", panel.inner_text())
        self.assertEqual(len(self.logs()), 1)

    def test_reselect_or_return_discards_old_trigger_and_delayed_log(self):
        self.at("term").click()
        self.pick(NO_MATCH)
        self.at("group-day-log").evaluate("n=>{window.earlier=n}")
        self.pick(EMPTY)
        self.p.evaluate("earlier.click()")
        self.assertEqual(self.logs(), [])
        self.p.evaluate("window.slow=true")
        self.at("group-day-log").click()
        self.p.wait_for_function("typeof complete==='function'")
        self.at("term-return").click()
        self.assertTrue(self.p.evaluate("heldSignal.aborted"))
        self.p.evaluate("complete()")
        self.assertFalse(self.at("term-execution").count())
        self.assertIn(EMPTY, self.at("selected").inner_text())
        self.assertNotIn("23:02:33", self.p.locator("main").inner_text())


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class ProductDayProof(unittest.TestCase):
    def scene(self, body):
        helper = (pc.ROOT / "term-group-day.js").read_text("utf8")
        scoped.ScopedWords().scene(helper + "\n" + body)

    def test_parent_scope_uses_only_children_confirmed_that_day_and_never_fakes_word_dates(self):
        self.scene(r"""
const second='B000000002',outside='B000000003';
window.RuiyiFocus.children=[child,second,outside];
window.RuiyiFocus.pairs={[parent]:[child,second]};
const picked={...select,child_asin:null};
let chosen=second,entered;
const openParent=()=>window.PilotTermReport.mount(host,{...opts,product:picked,
  request:async(path,q)=>{
    const d=sample(q);
    d.product.child_asin=null;
    if(q.term_id)d.items[3].child_asins=[chosen];
    return d;
  },join:()=>assert.fail('no monitoring from a group-only day'),
  groupDay:(node,item,day,published,proof)=>{entered={item,day,published,proof};}
},{ad_type:'SP',start_date:dates[0],end_date:dates.at(-1)});
await openParent();await press('term');await press('day',3);
assert.ok(!at('term-log')&&!at('targets')&&!at('join'));
await press('group-day-log');
assert.deepEqual(entered.item,{ad_type:'SP',campaign_id:c,group_id:g,product_count:1,shared:false,child_asins:[second]});
assert.deepEqual(entered.proof,{campaign_id:c,group_id:g,day:dates[3],linked:true,
  product_source:'group',product_count:1,child_asins:[second]});
assert.equal(entered.day,dates[3]);
assert.deepEqual(query.linked_dates,dates.slice(4,6));
await press('term-return');assert.match(text('selected'),/未取得/);
entered=null;chosen=outside;
await openParent();await press('term');await press('day',3);
assert.ok(!at('group-day-log')&&!at('join')&&!at('term-log')&&!entered);
chosen=second;delete window.RuiyiFocus.pairs;
await openParent();await press('term');await press('day',3);
assert.ok(!at('group-day-log')&&!entered);
""")

    def test_extra_entry_needs_pilot_scope_and_the_current_dated_roster(self):
        self.scene(r"""
window.RuiyiFocus.pairs={[parent]:[child]};
const fixedEmpty=(d,q)=>{
  d.days[2].term_empty_groups=1;
  if(q.term_id){d.items[2].term_group_empty=true;precise(d,q);}
};
await mount(fixedEmpty,true);await press('term');await press('day',2);
assert.ok(at('group-day-log')&&!at('term-log')&&!at('join'));
window.RuiyiFocus.pairs[parent]=[];
await press('group-day-log');assert.ok(!action&&!at('term-execution'));
window.RuiyiFocus.pairs[parent]=[child];
for(const change of [
  ()=>{window.RuiyiFocus.release_kind='legacy'},
  ()=>{window.RuiyiFocus.enabled=false},
]){
  change();await mount(fixedEmpty,true);await press('term');await press('day',2);
  assert.ok(!at('group-day-log')&&!at('term-log')&&!at('join')&&!action);
}
""")
