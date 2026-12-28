"""Pacific clock repetition must not be presented as an empty activity history.

No computer sessions, real store data or live requests are used. The synthetic
responses go through the actual desktop adapters and receipt drawer.
"""
from datetime import date, datetime, timezone
from unittest import TestCase
from unittest.mock import MagicMock, patch

import test_v6_native_operations_ui as ledger
import test_v6_verified_group_days as drawer
from v6_execution_routes import _attach_native

DAY=date(2026,11,1)
STAMP=datetime(2026,11,2,9,tzinfo=timezone.utc)


class ClockNotice(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.ctx=dict(store_id=ledger.SCOPE[0],sid=ledger.SCOPE[1],stage="preview",
                      release_id=1000000021,release_kind="focus",published=STAMP,manifest_sha256="a"*64)
        self.data=dict(store_id=self.ctx["store_id"],release_id=self.ctx["release_id"],stage="preview",
                       timezone="America/Los_Angeles",published_at=STAMP,ad_type="SP",
                       campaign_id=ledger.C,group_id=ledger.G,campaign_access=True,start_date=DAY,
                       end_date=DAY,items=[{"event_id":"mcp-only"}],source="lingxing-mcp")
        self.enterContext(patch("v6_execution_routes.bound",return_value=ledger.SCOPE))
        self.enterContext(patch("v6_focus.independent",return_value=True))
        self.enterContext(patch("v6_campaigns.require_focus_group",return_value=ledger.SCOPE[2]))

    def report(self,held,response=None):
        def eligible(*args,**kw):
            if self.data["campaign_access"]:
                kw["withheld_days"].extend(held)
            else:
                self.assertNotIn("withheld_days",kw)
            return response
        with patch("v6_native_operations.read",side_effect=eligible) as native:
            result=_attach_native(self.db,self.ctx,ledger.SCOPE[2],self.data)
        native.assert_called_once()
        return result

    def test_single_day_without_native_events_is_not_an_empty_receipt(self):
        self.assertEqual(self.report([str(DAY)]),dict(self.data,native_withheld_days=[str(DAY)]))
        self.assertIs(self.report([]),self.data)
        self.data["campaign_access"]=False
        self.assertIs(self.report([str(DAY)]),self.data)

    def test_contradictory_or_invalid_days_never_leak(self):
        self.data["start_date"]=date(2026,10,31)
        for held in (["2026-10-31"],["2025-11-02"],[str(DAY),str(DAY)],["private"],[None]):
            with self.subTest(held=held):
                self.assertEqual(self.report(held),dict(self.data,native_operations_error="invalid_operation_receipt"))
        combined=dict(self.data,days=[str(DAY)],source="lingxing-openapi",observed_at=STAMP)
        self.assertIn("native_operations_error",self.report([str(DAY)],combined))
        combined["days"]=["2026-10-31"]
        self.assertEqual(self.report([str(DAY)],combined),dict(self.data,native_operations=combined,
                                                             native_withheld_days=[str(DAY)]))
        self.ctx["published"]=datetime(2026,11,2,7,59,tzinfo=timezone.utc)
        self.assertIn("native_operations_error",self.report([str(DAY)]))


class DrawerNotice(TestCase):
    def setUp(self):
        if not ledger.NODE:
            self.skipTest("requires local Node.js")

    def test_clock_warning_alone_preserves_the_independent_mcp_panel(self):
        ledger.NativeOperationsUi().scene(r"""
window.RuiyiFocus={enabled:true,release_kind:'focus'};
const d='2026-11-01';
const payload={...envelope(),start_date:d,end_date:d,native_withheld_days:[d]};
delete payload.native_operations;
await window.PilotExecution.mount(host,{store:payload.store_id,release:payload.release_id,
  stage:payload.stage,request:async()=>payload},scope(payload));
assert.match(text('withheld'),/2026-11-01.*美西时钟回拨.*暂不展示/);
assert.match(host.textContent,/尚未取得领星预算与出价回执/);
assert.ok(!at('panel')&&!at('event')&&!at('error'));
assert.doesNotMatch(host.textContent,/已载入 0 条操作|未发生操作。$/);
for(const patch of [{campaign_access:false},{native_withheld_days:[]},{native_withheld_days:[d,d]},
    {native_withheld_days:['private']},{start_date:'2026-10-31',native_withheld_days:['2026-10-31']}]) {
  const p=panel();host.replaceChildren(window.PilotNativeOperations.render({...payload,...patch},p));
  assert.ok(at('error')&&!at('withheld')&&p.isConnected);
  assert.doesNotMatch(host.textContent,/private/);
}
render(source(),{native_withheld_days:[d]});
assert.ok(at('error')&&!at('withheld')&&!at('panel'));
render();assert.ok(!at('error')&&!at('withheld')&&at('panel'));
""")

    def test_held_and_missing_dates_have_distinct_totals_and_filters(self):
        ledger.NativeOperationsUi().scene(r"""
const n=source(),d='2026-11-01';
for(const section of [n,n.operations]){
  section.days=section.days.filter(x=>x!==d);
  section.receipts=section.receipts.filter(x=>x.day!==d);
  section.items=section.items.filter(x=>x.day!==d);
  section.total=section.items.length;
}
n.unique_events=2;n.first_day=n.days[0];
render(n,{native_withheld_days:[d]});
assert.deepEqual(ids(),[1,4].map(eventId));
assert.match(text('coverage'),/已核回执 1 \/ 3 天.*缺完整回执 1 天.*时区待核 1 天/);
assert.match(at('date-row',1).textContent,/美西回拨.*时区待核/);
change('day',d);
assert.match(text('summary'),/时区待核/);
assert.doesNotMatch(text('summary'),/缺完整回执|0 条/);
assert.match(text('empty'),/无法可靠排序/);
assert.equal(ids().length,0);
change('day','2026-10-31');
assert.match(text('summary'),/缺完整回执/);assert.doesNotMatch(text('empty'),/无法可靠排序/);
press('reset');assert.deepEqual(ids(),[1,4].map(eventId));
""")

    def test_product_fields_distinguish_held_campaign_from_group_no_match(self):
        # Reuse the existing offline product / roster harness up to the first
        # user action, then supply only the two new response variants.
        harness,split,_=drawer.RUN.partition("      window.PilotV6Products.open(")
        self.assertTrue(split)
        start="const days=Array.from({length:7},(_,i)=>'2026-12-'+String(i+7).padStart(2,'0'));"
        self.assertIn(start,harness)
        harness=harness.replace(start,"const days=['2026-10-26','2026-10-27','2026-10-28','2026-10-29',"
                                      "'2026-10-30','2026-10-31','2026-11-01'];")
        scenario=r"""
      const upstream=window.fetch;
      window.fetch=async(url,opts)=>{
        const response=await upstream(url,opts);
        const {pathname,searchParams:q}=new URL(url,'https://offline.invalid');
        if(pathname==='/api/v2/ads/execution-evidence'&&q.get('end_date')===end)
          return json({...await response.json(),campaign_access:true,native_withheld_days:[end]});
        if(pathname==='/api/v2/ads/timeline'&&q.get('include_campaign')==='true'&&q.get('end_date')===end)
          return json({...await response.json(),status:'partial',evidence:[
            {day:end,state:'unprojected',variant:'campaigns',endpoint:'/pb/openapi/newad/apiLogStandard',
             reason:'ambiguous_pacific_time',received_at:published_at,batch_id:'d'.repeat(64)}
          ]});
        return response;
      };
      window.PilotV6Products.open({...meta,asin:child_asin,boundParent:parent_asin,level:'child',category});
      await tick();
      await press(by('expand-groups'));
      await press(document.querySelector('[data-group-id="705"]'));
      await change(by('group-day'),end);
      const executionPanel=by('panel-execution');
      check(executionPanel.querySelector('[data-native-op=withheld]')?.innerText.includes(end),
            'single-day native warning vanished in product drawer');
      check(executionPanel.querySelector('[data-exec=event]')?.innerText.includes('分时策略'),
            'independent MCP evidence hidden');
      await press(by('tab-timeline'));
      checkOpenApi(ids[4],end);
      check(!by('field-withheld'),'group-only fields exposed the campaign notice');
      const scopeControl=()=>by('panel-timeline').querySelector('select[aria-label=操作层级]');
      await change(scopeControl(),'all');
      checkOpenApi(ids[4],end,true);
      const fields=by('panel-timeline');
      check(by('field-withheld')?.innerText.includes('时区偏移')&&
            fields.innerText.includes('不能据此判断当天未发生操作')&&
            !fields.innerText.includes('该范围没有返回匹配操作'),'held fields were labeled empty');
      await press(fields.querySelector('.vp-evidence summary'));
      for(let i=0;i<5&&!fields.querySelector('.vp-evidence table');i++)await tick();
      check(fields.querySelector('.vp-evidence')?.innerText.includes('美西回拨 · 时区待核'),
            'receipt details confused the held day with a missing report');
      await change(scopeControl(),'group');
      check(!by('field-withheld')&&!dialog().innerText.includes('回拨'),'stale campaign warning');
      await change(by('group-day'),older);
      await change(scopeControl(),'all');
      check(!by('field-withheld')&&!dialog().innerText.includes('回拨'),'unrelated day inherited a warning');
    });
    assert.deepEqual(faults,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        with patch.object(drawer,"RUN",harness+scenario):
            drawer.VerifiedGroupDays().test_product_to_group_calendar_execution_and_terms()
