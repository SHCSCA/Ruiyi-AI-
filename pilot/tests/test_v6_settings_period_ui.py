"""Use the real PC product drawer with synthetic, date-bound settings and target evidence."""
from unittest import TestCase
from unittest.mock import patch

import test_v6_verified_group_days as groups


# Keep the production component paths and the existing product-to-group proof
# fixture. Only the synthetic settings API and our test actions differ.
SETUP=r"""
      const settings='ads/focus-settings', targets='ads/focus-target-days';
      const existingFetch=window.fetch;
      let nextDelay='',deferred,signal,badDate=false,denyNext=false,bindingFields={};
      function selection(q){
        return {...meta,...product,...campaign,ad_group_id:q.ad_group_id??null,
          start_date:q.start_date,end_date:q.end_date,published_at,
          currency:'USD',timezone:'America/Los_Angeles',source:'lingxing-openapi'};
      }
      const evidence=(q)=>String(q.start_date===q.end_date?days.indexOf(q.start_date)+1:8).repeat(64);
      function snapshot(q){
        const stamp='2026-12-14T07:06:05-08:00';
        const base={observed_at:stamp,state:'enabled',serving_status:null};
        const group=q.ad_group_id;
        const ids=group?[48,49,50,51,52]:[48,50];
        const items=group?[{...base,kind:'keyword',target_id:'551',text:'keyword '+q.start_date+'/'+q.end_date,
                           resolved_text:null,match_type:'exact',bid:'2.40'}]:[];
        const d={...selection(q),basis:'snapshot',rule_definition:null,evidence_id:evidence(q),
          snapshot_date:'2026-12-14',outside_period:true,campaign_access:true,group_access:!!group,
          campaign:{...base,daily_budget:'41',strategy:'manual',targeting_type:'manual',placement_adjustments:[]},
          group:group?{...base,default_bid:'2.00'}:null,status:'ready',reason:null,items,total:items.length,
          page:1,page_size:25,has_more:false,coverage:ids.map(endpoint_id=>({endpoint_id,
            state:endpoint_id===52?'empty':'captured',observed_at:stamp}))};
        if(q.include_timing)d.timing_binding={
          source:'lingxing-mcp',basis:'observed_binding',day:q.end_date,received_at:q.end_date+'T10:30:00-08:00',
          templates:[{name:'Template '+q.end_date,status:1,template_type:2,start_date:null,end_date:null,
                      timezone:'PST',base_budget:'50.25'}],rule_definition:null,evidence_id:'f'.repeat(64),...bindingFields};
        return d;
      }
      function daily(q){
        const rows=days.filter(d=>q.start_date<=d&&d<=q.end_date).map(day=>({
          day,status:'empty',intraday:false,metrics:null,received_at:published_at}));
        return {...selection(q),kind:'keyword',target_id:'551',settings_page:1,settings_page_size:25,
          settings_evidence_id:evidence(q),basis:'target_on_linked_days',endpoint_id:7,
          evidence_id:'d'.repeat(64),attribution:'provider_default',days:rows,status:'unavailable',
          expected_days:rows.length,linked_days:rows.length,observed_days:0,intraday_days:0,summary:null};
      }
      window.fetch=async(url,opts)=>{
        const u=new URL(url,'https://offline.invalid'),path=u.pathname.replace('/api/v2/','');
        if(![settings,targets].includes(path))return existingFetch(url,opts);
        const q=Object.fromEntries(u.searchParams);
        calls.push([path,q]);
        if(denyNext){denyNext=false;return json({},403);}
        const d=path===settings?snapshot(q):daily(q);
        if(badDate){badDate=false;Object.assign(d,{start_date:first,end_date:end});}
        if(nextDelay===(q.include_timing?'binding':path)){
          nextDelay='';signal=opts.signal;await new Promise(resolve=>deferred=resolve);
        }
        return json(d);
      };
      function checked(path,period,id=ids[4],kind=''){
        const [route,q]=calls.at(-1);
        check(route===path&&q.start_date===(period||first)&&q.end_date===(period||end)&&
              q.store_id===meta.store_id&&q.release_id===String(meta.release_id)&&
              q.campaign_id===campaign.campaign_id&&q.profile_id===campaign.profile_id&&
              q.ad_type==='SP'&&q.parent_asin===parent_asin&&q.child_asin===child_asin&&
              (q.ad_group_id??null)===id&&q.category===category,'wrong period or ownership');
        if(kind==='binding')check(q.include_timing==='1'&&q.evidence_id===evidence(q),'wrong template pin');
        else if(path===targets)check(q.settings_evidence_id===evidence(q)&&q.settings_page==='1'&&
          q.target_id==='551'&&q.kind==='keyword','wrong target or settings pin');
        else check(!q.include_timing&&!q.evidence_id&&q.page==='1','stale settings pin');
      }
      const td=k=>dialog().querySelector('[data-td="'+k+'"]');
      const keyword=()=>dialog().querySelector('[data-target-days="551"]');
      const selectDay=day=>change(by('group-day'),day);
      async function templates(){
        const n=calls.length;
        await press(td('templates').querySelector('summary'));
        for(let i=0;i<20&&calls.length===n;i++)await tick();
        check(calls.length===n+1,'template read missing or repeated');
      }
      async function stale(changeDate){
        const count=calls.length;
        await selectDay(changeDate);
        check(signal.aborted&&calls.length===count+1,'old load not cancelled');
        deferred();await tick();
        checked(settings,changeDate);
        check(!td('drill')&&!dialog().querySelector('[role=alert]')&&
          by('panel-settings').innerText.includes('keyword '+(changeDate||first)+'/'+(changeDate||end))&&
          !by('panel-settings').innerText.includes('Template '),'detached observation returned');
      }
      window.PilotV6Products.open({...meta,asin:child_asin,boundParent:parent_asin,level:'child',category});
      await tick();
      await press(by('expand-groups'));
"""


class GroupSettingPeriod(TestCase):
    def run_scenario(self, script):
        harness,marker,_=groups.RUN.partition("      window.PilotV6Products.open(")
        self.assertTrue(marker)
        harness=harness.replace("'execution','products'","'execution','target-days','focus-settings','products'")
        end="""
    });
    assert.deepEqual(faults,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        with patch.object(groups,"RUN",harness+SETUP+script+end):
            groups.VerifiedGroupDays().test_product_to_group_calendar_execution_and_terms()

    def test_settings_binding_and_daily_target_share_the_selected_day(self):
        self.run_scenario(r"""
      await press(document.querySelector('[data-group-id="705"]'));
      await selectDay(older);
      await press(by('tab-settings'));checked(settings,older);
      check(by('group-day').value===older&&by('panel-settings').innerText.includes('快照在所选区间外')&&
        by('panel-settings').innerText.includes('2026-12-14'),'snapshot was silently redated');
      await templates();checked(settings,older,ids[4],'binding');
      check(td('templates').innerText.includes('Template '+older),'wrong effective template day');
      await press(keyword());checked(targets,older);
      check(td('rows').children.length===1&&td('rows').innerText.includes(older),'wrong target day');
      await selectDay('');checked(settings,null);
      check(!td('drill')&&!td('templates').open&&!by('group-day').value,'old target drill survived clear');
      await templates();checked(settings,null,ids[4],'binding');
      check(td('templates').innerText.includes('Template '+end),'period binding missing');
      await press(keyword());checked(targets,null);
      check(td('rows').children.length===7,'period target rows stayed single-day');
      await press(td('back'));await press(by('tab-execution'));checkMain(ids[4]);
      await press(by('close'));
      await press(by('campaign-settings'));checked(settings,null,null);
      check(!by('group-day')&&!keyword(),'campaign-only settings inherited a sibling');
""")

    def test_supplement_shows_binding_only_and_rejects_inconsistent_status(self):
        self.run_scenario(r"""
      await press(document.querySelector('[data-group-id="705"]'));
      await selectDay(older);await press(by('tab-settings'));
      bindingFields={phase:'snapshot',status:'partial'};
      await templates();checked(settings,older,ids[4],'binding');
      const box=td('templates').innerText;
      check(box.includes('补充快照')&&box.includes('不能证明策略已执行')&&box.includes('Template '+older)&&
        box.includes('10:30:00')&&!box.includes('最近一次关联'),'manual snapshot misrepresented');
      await selectDay('');
      bindingFields={phase:'snapshot',status:'ready'};
      await templates();
      check(td('retry-timing')&&!td('templates').innerText.includes('Template '),'snapshot accepted as complete');
      bindingFields={};
      await press(td('retry-timing'));
      check(td('templates').innerText.includes('最近一次关联')&&!td('templates').innerText.includes('补充快照'),
        'legacy receipt incorrectly labelled');
""")

    def test_restricted_sibling_has_its_own_picker_and_does_not_expand_access(self):
        self.run_scenario(r"""
      await press(document.querySelector('[data-group-id="705"]'));
      await selectDay(older);await press(by('tab-settings'));checked(settings,older);
      const detached=by('group-day');
      await switchGroup(1);checked(settings,other,ids[1]);
      check(daysShown()===other&&by('group-day').value===other,'wrong sibling period');
      const count=calls.length;
      await change(detached,first);await selectDay(first);await selectDay('');
      check(calls.length===count,'forged or obsolete day was used');
      await switchGroup(0);
      check(daysShown()===latest+','+older&&by('group-day').value===latest&&
        by('panel-settings').innerText.includes('只有定向组凭证')&&calls.at(-1)[0]===term,
        'a group-only observation widened the settings scope');
      await selectDay(older);checked(settings,older,ids[0]);
      denyNext=true;
      await templates();checked(settings,older,ids[0],'binding');
      check(td('retry-timing')&&!td('templates').innerText.includes('Template '),'failed day fell back');
      await press(td('retry-timing'));checked(settings,older,ids[0],'binding');
      await press(by('tab-execution'));checkDay(ids[0],older);
""")

    def test_stale_config_template_and_daily_replies_cannot_repaint_the_drawer(self):
        self.run_scenario(r"""
      await press(document.querySelector('[data-group-id="705"]'));
      await selectDay(first);nextDelay=settings;
      await press(by('tab-settings'));
      await stale(older);
      nextDelay='binding';await templates();await stale(other);
      nextDelay=targets;await press(keyword());await stale('');
      badDate=true;await selectDay(first);checked(settings,first);
      check(by('panel-settings').querySelector('[role=alert]')&&!keyword(),'cross-day reply accepted');
      await selectDay(other);badDate=true;await templates();
      check(td('retry-timing'),'cross-day template accepted');
      badDate=true;await press(keyword());
      check(td('retry')&&!td('rows'),'cross-day target accepted');
""")

    def test_native_day_filter_narrows_the_settings_view(self):
        self.run_scenario(r"""
      nativeMode='wide';
      await press(document.querySelector('[data-group-id="705"]'));
      await change(by('panel-execution').querySelector('[data-native-op="day"]'),other);
      await press(by('tab-settings'));checked(settings,other);
      check(by('group-day').value===other,'lost the native operation day');
      await press(by('tab-execution'));checkMainDate();
      function checkMainDate(){
        const [path,q]=calls.at(-1);
        check(path===execution&&q.start_date===other&&q.end_date===other,'execution returned to another day');
      }
""")
