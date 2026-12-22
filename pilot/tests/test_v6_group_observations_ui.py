"""Real desktop drawer and CSV export against synthetic group configuration receipts."""
import json
from datetime import date, timedelta
from unittest import TestCase

import test_v6_focus_hour_ui as hours
from v6_metrics import PT, bounds


# The existing panel fixture supplies the scoped product, permissions, dates
# and an independent mock of the #27 hourly performance endpoint.
FIXTURE = r"""
      const configPath='ads/focus-group-observations', oldFetch=window.fetch;
      const openConfig=()=>press(by('config-history'));
      const configPanel=()=>by('config-panel');
      const configCalls=()=>calls.filter(([p])=>p===configPath);
      const csvFiles=[];
      let blob, pendingConfig=false, resumeConfig, configSignal, configEdit, configStatus=200;
      URL.createObjectURL=value=>{blob=value;return 'blob:offline-only'};
      URL.revokeObjectURL=()=>{};
      HTMLAnchorElement.prototype.click=function(){csvFiles.push(blob.text())};
      const special=__CLOCK__;
      const startAt=(day,h)=>special?special[h]:day+'T'+String(h).padStart(2,'0')+':00:00-08:00';
      function observation(q){
        const day=q.start_date;
        const slots=Array.from({length:special?.length||24},(_,i)=>{
          const start=startAt(day,i), at=start.replace(':00:00-',':07:03-');
          const item={start,products:null,campaign:null,group:null,keywords:null,targets:null};
          if(![0,1,3].includes(i))return item;
          const status={at,state:'enabled',serving:'ELIGIBLE'};
          item.products=[{...status,id:'6124',asin:child_asin}];
          item.campaign=[{...status,id:q.campaign_id,
            serving:'CAMPAIGN_OUT_OF_BUDGET',budget:['20.00','1.00',null,'42.09'][i],
            strategy:'manual',placements:{top:'0',rest:null,product:'10',business:null}}];
          item.group=[{...status,id:q.ad_group_id,bid:i===0?'0.00':'0.73'}];
          item.keywords=[{...status,id:'7001',text:'Faucet synthetic',match:'exact',
                          bid:['0.61','0.84',null,'4.57'][i]}];
          item.targets=i===3?[]:[{...status,id:'7002',text:'asin = TEST',match:'manual',bid:null}];
          return item;
        }).filter(v=>Date.parse(v.start)<=Date.parse(published_at));
        return {...meta,...product,...campaign,start_date:day,end_date:day,ad_group_id:q.ad_group_id,
          published_at,source:'lingxing-openapi',basis:'group_settings',timezone:'America/Los_Angeles',
          currency:'USD',status:'partial',evidence_id:'9'.repeat(64),slots};
      }
      window.fetch=async(url,opts)=>{
        const parsed=new URL(url,'https://offline.invalid');
        if(parsed.pathname!=='/api/v2/'+configPath)return oldFetch(url,opts);
        const q=Object.fromEntries(parsed.searchParams);
        calls.push([configPath,q]);
        const reply=observation(q), code=configStatus;
        if(configEdit)configEdit(reply);
        if(pendingConfig){
          pendingConfig=false; configSignal=opts.signal;
          await new Promise(resolve=>resumeConfig=resolve);
        }
        return json(reply,code);
      };
      const configText=()=>configPanel()?.innerText||'';
      const snapshot=()=>by('config-snapshot')?.innerText||'';
      const compare=()=>by('config-changes')?.innerText||'';
      const hourOptions=()=>[...by('config-hour').options].map(o=>o.value);
"""


class GroupObservationsUi(TestCase):
    def run_script(self, script, *, day=None):
        clock = None
        if day:
            first, end = bounds(date.fromisoformat(day))
            clock = [(first+i*timedelta(hours=1)).astimezone(PT).isoformat(timespec="seconds")
                     for i in range((end-first)//timedelta(hours=1))]
        hours.FocusGroupHourUi().run_script(
            FIXTURE.replace("__CLOCK__", json.dumps(clock))+script, day=day)

    def test_lazy_single_day_and_exact_group_scope(self):
        self.run_script(r"""
      await openGroup(0);
      check(!by('config-history')&&!configCalls().length,'targeted-only receipt granted account settings');
      await choose(older);
      check(by('focus-hours')&&by('config-history')&&!configCalls().length,'eager fetch or missing controls');
      await openConfig();
      const [[,q]]=configCalls();
      check(q.store_id===meta.store_id&&q.release_id===String(meta.release_id)&&q.ad_type==='SP'&&
        q.parent_asin===parent_asin&&q.child_asin===child_asin&&q.category===category&&
        q.profile_id===campaign.profile_id&&q.campaign_id===campaign.campaign_id&&
        q.ad_group_id===ids[0]&&q.start_date===older&&q.end_date===older&&!q.window&&!q.group_id,
        'configuration scope changed');
      check(by('config-hour')&&by('config-hour').value===startAt(older,3),'latest observed slot not selected');
      check(hourOptions().length===24&&snapshot().includes('42.09')&&snapshot().includes('4.57'),'late snapshot');
      check(!requests(),'opening configurations should not fetch performance');
      await openConfig();
      check(!by('config-snapshot')&&(!configPanel()||configPanel().hidden),'collapse kept previous snapshot');
      await switchGroup(4);
      check(!by('config-history')&&!by('group-day').value,'period implicitly granted an observation');
      await choose(first); await openConfig();
      check(configCalls().at(-1)[1].ad_group_id===ids[4]&&by('config-hour').value===startAt(first,3),
            'previous group/date reused');
""")

    def test_changes_never_span_missing_roster_and_zero_is_not_missing(self):
        self.run_script(r"""
      await openGroup(1); await openConfig();
      const changes=compare();
      check(changes.includes('20.00')&&changes.includes('1.00')&&changes.includes('0.61')&&
        changes.includes('0.84'),'missing adjacent observed budget or bid');
      check(!changes.includes('42.09')&&!changes.includes('4.57'),'cross-gap inference');
      await change(by('config-hour'),startAt(other,0));
      check(snapshot().includes('0.00')&&snapshot().includes('0.61')&&snapshot().includes('20.00'),
        'zero bid or original amounts lost');
      check(snapshot().includes('Faucet synthetic')&&snapshot().includes('asin = TEST'),'wrong target contents');
      const target=[...by('config-snapshot').querySelectorAll('.vp-cfg-row')].find(x=>x.innerText.includes('asin = TEST'));
      check(target?.querySelector('.vp-cfg-bid strong').innerText==='—','missing bid was filled');
      check(snapshot().includes('已启用')&&snapshot().includes('活动预算已用尽'),'state and delivery collapsed');
      check(!snapshot().includes('null')&&!snapshot().includes('undefined'),'missing field rendered as raw JS');
      check(compare()===changes,'hour switch should not alter whole-day differences');
      await change(by('config-hour'),startAt(other,2));
      check(snapshot().includes('缺少可核实的商品归属')&&!snapshot().includes('0.84')&&
            !snapshot().includes('4.57')&&!snapshot().includes('Faucet synthetic'),
        'unobserved hour inherited earlier or later settings');
      check(configCalls().length===1,'hour switch refetched');
""")

    def test_only_one_unambiguous_matching_budget_change_supplies_a_log_time(self):
        self.run_script(r"""
      await openGroup(1);
      const when=other+'T01:04:05-08:00';
      const event={at:when,origin:'schedule',before:'20',after:'1.0',changed:true};
      const same={...event,at:other+'T01:04:04-08:00',before:'20',after:'20',changed:false};
      for(const [i,events] of [[same,event],[{...event,after:'2'}],[{...event,at:other+'T01:07:03-08:00'}],
                               [{...event,at:other+'T00:59:01-08:00'},event],[]].entries()){
        configEdit=x=>{x.budget_log={status:'received',received_at:published_at,events}};
        await openConfig();
        check(!!by('config-hour'),'rejected otherwise valid settings');
        check(!!by('config-match')===(i===0),'wrong association '+i);
        await press(by('config-export'));
        const text=await csvFiles.at(-1);
        check(text.includes(when)===(i===0),'incorrect exported time '+i);
        await openConfig();
      }
""")

    def test_intraday_uses_only_hours_reached_by_the_published_version(self):
        self.run_script(r"""
      await openGroup(4); await openConfig();
      check(hourOptions().length===9&&hourOptions().at(-1)===startAt(first,8),'published cutoff ignored');
      check(by('config-hour').value===startAt(first,3),'last reached hour with data expected');
      check(configCalls().length===1&&requests()===0,'unexpected provider route');
""", day="2026-12-15")

    def test_delivery_feedback_is_not_a_campaign_pause_or_an_inferred_missing_bid(self):
        self.run_script(r"""
      await openGroup(1);
      configEdit=d=>{
        const [a,b]=d.slots;
        b.campaign[0].serving='CAMPAIGN_STATUS_ENABLED';
        b.group[0].state='paused';
        b.targets[0].bid='6.94';
        b.keywords[0].id='7003';
      };
      await openConfig();
      const deltas=by('config-changes'),feedback=deltas.querySelector('.vp-cfg-service');
      check(feedback&&feedback.textContent.includes('投放反馈变化 1 项')&&
            feedback.textContent.includes('活动预算已用尽')&&feedback.textContent.includes('活动已启用'),
            'feedback not separated');
      check(compare().includes('设置变化 3 项')&&compare().includes('已启用 → 已暂停')&&
            !compare().includes('6.94')&&!compare().includes('0.84'),'compared null or mixed keyword IDs');
      await press(deltas.querySelector('button'));
      check(by('config-hour').value===startAt(other,1)&&snapshot().includes('6.94'),
            'wrong observation selected by the change link');
      await openConfig();
      configEdit=d=>{
        d.status='unavailable';
        for(const s of d.slots)for(const k of ['campaign','group','products','keywords','targets'])s[k]=null;
      };
      await openConfig();
      check(!by('config-hour')&&!by('config-export')&&configText().includes('未取得可核实'),
            'missing group-day presented as a zero or exportable list');
""")

    def test_fold_and_gap_hours_are_real_pt_intervals(self):
        for day, count in (("2026-03-08",23), ("2026-11-01",25)):
            with self.subTest(day=day):
                self.run_script(f"""
      await openGroup(4); await openConfig();
      const values=hourOptions();
      check(values.length==={count}&&new Set(values).size===values.length&&
            values.every((v,i)=>v===special[i]),'DST clock drift');
      if(values.length===25)check(values[1].slice(-6)!==values[2].slice(-6),'fold merged');
      else check(!values.some(v=>v.includes('T02:00:00')),'spring hour invented');
""", day=day)

    def test_permission_mismatch_invalid_evidence_and_late_replies(self):
        self.run_script(r"""
      await openGroup(1);
      configStatus=403; await openConfig();
      check(!by('config-export')&&!by('config-hour')&&!configText().includes('Faucet synthetic'),
        'permission failure leaked settings');
      await openConfig(); configStatus=200;
      for(const mutate of [
        d=>d.release_id++,d=>d.store_id='other',d=>d.ad_group_id=ids[3],d=>d.profile_id='998',
        d=>d.campaign_id='999',d=>d.child_asin='B0ZZZZZZZZ',d=>d.start_date=first,
        d=>d.published_at='2026-12-15T09:00:00-08:00',d=>d.slots.pop(),
        d=>d.slots[2].start=d.slots[1].start,d=>d.slots[0].products=null,
        d=>d.slots[1].group[0].id=ids[4],d=>d.slots[0].campaign[0].at=d.slots[1].start,
        d=>d.slots[0].keywords.push(d.slots[0].keywords[0]),d=>d.evidence_id='bad'
      ]){
        configEdit=mutate; await openConfig();
        check(!by('config-export')&&!by('config-hour')&&!configText().includes('Faucet synthetic'),
              'accepted invalid source '+String(mutate));
        await openConfig();
      }
      configEdit=null; pendingConfig=true; await openConfig(); await switchGroup(4);
      check(configSignal.aborted,'changing groups did not cancel');
      await choose(first); await openConfig(); resumeConfig(); await tick();
      check(by('config-hour').value===startAt(first,3),'stale previous group reply');
      await openConfig(); pendingConfig=true; await openConfig(); await choose(other);
      check(configSignal.aborted,'changing date did not cancel');
      resumeConfig(); await tick();
      check(!by('config-snapshot'),'stale previous day reply');
      pendingConfig=true; await openConfig(); await openConfig();
      check(configSignal.aborted,'collapse did not cancel');
      resumeConfig(); await tick();
      check(!by('config-snapshot'),'late reply reopened settings');
""")

    def test_export_uses_all_sources_and_hours_not_just_selected_snapshot(self):
        self.run_script(r"""
      await openGroup(1); await openConfig();
      const exportButton=by('config-export');
      await change(by('config-hour'),startAt(other,0));
      await press(by('config-export'));
      const csv=await csvFiles[0];
      check(csv&&csv.includes('20.00')&&csv.includes('42.09')&&csv.includes('0.61')&&
        csv.includes('0.84')&&csv.includes('4.57'),'CSV lost other hours');
      check(csv.includes('Faucet synthetic')&&csv.includes('asin = TEST')&&csv.includes(child_asin),
        'CSV lost sources');
      check(csv.includes(other)&&csv.includes(String(meta.release_id))&&csv.includes(campaign.campaign_id)&&
        csv.includes(ids[1])&&!csv.includes('undefined')&&!csv.includes('"null"'),'CSV scope or gaps');
      const lines=csv.trim().split(/\r?\n/);
      check(lines.length===121&&lines.slice(1).filter(s=>s.includes(startAt(other,2))&&s.includes('未核实')).length===5&&
        lines.some(s=>s.includes('无匹配')&&s.includes('商品定向'))&&
        lines.some(s=>s.includes('enabled')&&s.includes('CAMPAIGN_OUT_OF_BUDGET')),'CSV lost states or hours');
      check(configCalls().length===1,'export refetched');
      await openConfig();
      exportButton.click(); await tick();
      check(csvFiles.length===1,'old export is still active');
""")
