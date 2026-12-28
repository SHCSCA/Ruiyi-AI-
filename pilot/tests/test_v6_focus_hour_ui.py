"""Read-only SP group-hour control inside the real PC drawer, with offline receipts."""
from unittest import TestCase
from unittest.mock import patch
import test_v6_verified_group_days as groups


FIXTURE=r"""
      const path27='ads/focus-group-hours', existing=window.fetch;
      const panel=()=>by('focus-hour-panel');
      const bars=()=>[...panel().querySelectorAll('[data-vp="focus-hour-bar"]')];
      const info=()=>by('focus-hour-values').innerText;
      const requests=()=>calls.filter(c=>c[0]===path27).length;
      const openGroup=idx=>press(document.querySelector('[data-group-id="'+ids[idx]+'"]'));
      const toggle=()=>press(by('focus-hours'));
      const choose=day=>change(by('group-day'),day);
      const all=Array.from({length:24},(_,i)=>i);
      let selected=[0,10], clock=24, empty='missing', edit=null, hold=false, resolveHours, sig;
      function amount(n,rows=1){
        return {rows,values:{impressions:String(n*20),clicks:String(n*2),cost:String(n),orders:String(n),sales:String(n*3)},
          display:{cpc:n?'0.50':null,acos:n?'33.33':null,roas:n?'3.00':null}};
      }
      function sample(q) {
        const today=q.start_date===published_at.slice(0,10), n=selected.length;
        const sum=selected.reduce((a,b)=>a+b,0);
        const full=!today&&clock===24&&n===24;
        const status=n?(today?'intraday':full?'ready':'partial'):empty;
        return {...meta,...product,...campaign,start_date:q.start_date,end_date:q.end_date,
          ad_group_id:q.ad_group_id,published_at,source:'lingxing-openapi',endpoint_id:27,basis:'whole_group',
          timezone:'America/Los_Angeles',source_timezone:null,attribution_window:null,currency:'USD',
          evidence_id:'a'.repeat(64),received_at:['missing','conflict'].includes(status)?null:published_at,
          status,intraday:today,pt_hours:clock,observed_hours:n,
          items:all.map(hour=>({hour,metrics:selected.includes(hour)?amount(hour):null,
            clock_issue:clock===25&&hour===1?'ambiguous_fall_hour':clock===23&&hour===2?'nonexistent_spring_hour':null})),
          group_observed:n?amount(sum,n):null,group_daily:amount(275),daily_received_at:published_at,
          hourly_minus_daily:full?{cost:'1.00',clicks:'2',impressions:'20'}:null};
      }
      window.fetch=async(url,opts)=>{
        const parsed=new URL(url,'https://offline.invalid'), q=Object.fromEntries(parsed.searchParams);
        if(parsed.pathname!=='/api/v2/'+path27)return existing(url,opts);
        calls.push([path27,q]);
        const x=sample(q);
        if(edit)edit(x);
        if(hold){hold=false;sig=opts.signal;await new Promise(done=>resolveHours=done);}
        return json(x);
      };
      window.PilotV6Products.open({...meta,asin:child_asin,boundParent:parent_asin,level:'child',category});
      await tick();await press(by('expand-groups'));
"""


class FocusGroupHourUi(TestCase):
    def run_script(self,script,*,day=None,published=None):
        harness,marker,_=groups.RUN.partition("      window.PilotV6Products.open(")
        self.assertTrue(marker)
        if day:
            first=harness.index("      const days=Array.from")
            stop=harness.index("      const meta=",first)
            harness=harness[:first]+f"      const first='{day}',end=first,days=[first],other=first,latest=first,older=first;\n"+harness[stop:]
        if published:
            harness=harness.replace('2026-12-15T08:00:00-08:00',published)
        end="""
      check(!calls.some(([path])=>['ads/hours','ads/daypart','ads/hour-index'].includes(path)),'legacy endpoint');
    });
    assert.deepEqual(faults,[]);
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1});
"""
        with patch.object(groups,"RUN",harness+FIXTURE+script+end):
            groups.VerifiedGroupDays().test_product_to_group_calendar_execution_and_terms()

    def test_only_verified_single_native_day_opens_group_hourly_on_demand(self):
        self.run_script(r"""
      await openGroup(0);
      check(!by('focus-hours')&&!requests(),'targeted-only proof');
      await choose(older);
      check(panel().hidden&&!requests(),'eager hours');
      await toggle();
      const [path,q]=calls.at(-1);
      check(path===path27&&q.release_id===String(meta.release_id)&&q.store_id===meta.store_id&&
        q.parent_asin===parent_asin&&q.child_asin===child_asin&&q.category===category&&
        q.campaign_id===campaign.campaign_id&&q.profile_id===campaign.profile_id&&q.ad_group_id===ids[0]&&
        q.ad_type==='SP'&&q.start_date===older&&q.end_date===older&&!q.window&&!q.group_id,'scope');
      check(bars().length===24&&panel().innerText.includes('已见小计')&&
        !panel().innerText.includes('小时合计 − 广告组日报'),'partial');
      check(panel().scrollWidth<=panel().clientWidth+1&&bars()[0].clientWidth>16,'PC clipping');
      check(info().includes('10:00–11:00')&&info().includes('$10.00'),'initial hour');
      await press(bars()[0]);
      check(info().includes('$0.00')&&bars()[0].querySelector('.vp-zero-hour'),'zero erased');
      await press(bars()[1]);
      check(info().includes('未返回')&&!info().includes('$0.00')&&bars()[1].querySelector('.vp-no-hour'),'missing became zero');
      await press(by('focus-hour-sales'));
      check(requests()===1&&bars()[10].getAttribute('aria-label').includes('$30.00'),'metric refetched');
      await toggle();
      check(panel().hidden&&!bars().length,'collapse retains old values');
      await switchGroup(4);
      check(!by('focus-hours')&&by('group-day').value===''&&requests()===1,'auto-pick on range');
      await choose(first);selected=all;
      await press(by('tab-group'));
      check(by('panel-group').innerText.includes('缺少此明细'),'fixture should deny campaign-wide details');
      await toggle();
      check(bars().length===24&&panel().innerText.includes('小时合计 − 广告组日报')&&
        panel().innerText.includes('+$1.00')&&panel().innerText.includes('$275.00'),'group-only comparison');
      await toggle();
      edit=x=>{x.group_daily=amount(277);x.hourly_minus_daily={cost:'-1.00',clicks:'-2',impressions:'-20'}};
      await toggle();
      check(panel().innerText.includes('−$1.00'),'negative cost delta');
""")

    def test_intraday_without_an_explicit_range_selection(self):
        self.run_script(r"""
      await openGroup(4);
      check(!requests()&&by('focus-hours'),'missing single-day shortcut');
      selected=all;
      await toggle();
      check(bars().length===24&&panel().innerText.includes('盘中小计')&&
        !panel().innerText.includes('小时合计 − 广告组日报'),'intraday merged into full');
""",day="2026-12-15")

    def test_dst_clock_has_24_source_labels_without_a_full_day_claim(self):
        for day,clock,hour in (("2026-03-08",23,2),("2026-11-01",25,1)):
            with self.subTest(day=day):
                self.run_script(f"""
      await openGroup(4);selected=all;clock={clock};await toggle();
      check(bars().length===24&&panel().innerText.includes('美西当日有 {clock} 小时')&&
          !panel().innerText.includes('小时合计 − 广告组日报'),'DST unsafe totals');
      await press(bars()[{hour}]);
      check(info().includes('偏移待核'),'missing DST issue');
""",day=day)

    def test_empty_missing_conflict_and_unmatched_are_not_zero(self):
        self.run_script(r"""
      await openGroup(1);selected=[];
      for(const [status,part] of [['missing','未取得'],['empty','报表为空'],['no_record','没有匹配'],['conflict','冲突']]){
        empty=status;await toggle();
        check(!bars().length&&panel().innerText.includes(part)&&!panel().innerText.includes('$0.00'),'empty state '+status);
        await toggle();
      }
""")

    def test_rejects_stale_malformed_mixed_or_duplicated_receipts(self):
        self.run_script(r"""
      await openGroup(1);
      for(const mutate of [
        d=>d.campaign_id='123',d=>d.ad_group_id=ids[0],d=>d.profile_id='77',
        d=>d.parent_asin='B0F0000001',d=>d.child_asin='B0F0000001',d=>d.category='ALL',
        d=>d.start_date=first,d=>d.release_id++,d=>d.published_at=first+'T12:00:00-08:00',
        d=>d.received_at='2026-12-16T01:00:00-08:00',d=>d.endpoint_id=26,
        d=>d.daily_received_at=other+'T08:00:00-08:00',
        d=>d.attribution_window=7,d=>d.observed_hours++,d=>d.items[2].hour=1,
        d=>d.items[3].clock_issue='ambiguous_fall_hour',d=>d.items.pop(),d=>d.group_observed.values.cost='1000',
        d=>d.status='ready',d=>d.hourly_minus_daily={cost:'0',clicks:'0',impressions:'0'},
      ]){
        edit=mutate;await toggle();
        check(!bars().length&&panel().querySelector('[role=alert]'),'accepted '+String(mutate));
        await toggle();
      }
      edit=null;hold=true;await toggle();await choose(other);
      check(sig.aborted,'old request not cancelled');
      resolveHours();await tick();
      check(panel().hidden&&!bars().length,'stale receipt shown');
      hold=true;await toggle();await toggle();
      check(sig.aborted,'collapse left a request open');
      resolveHours();await tick();
      check(panel().hidden&&!bars().length,'late collapse');
""")
