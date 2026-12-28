"""PC timing roster operations. Synthetic in-memory responses only."""
import csv
import io
import unittest

import test_v6_timing_roster_ui as ui


DAY = ui.DAY
PREVIOUS = "2026-12-21"
FIRST = "2026-12-14"
BASE = 91822222222000000


def cid(index):
    return str(BASE + index)


MOUNT = r"""()=>{
  Object.assign(window.pin,{start_date:'2026-12-14',end_date:pin.day,
    operating_window:{start_date:'2026-12-14',end_date:pin.day}});
  window.lookups=[];
  window.logs=[];
  window.delayNext=false;
  window.failNext=null;
  window.alter=()=>{};
  const shift=(day,step)=>new Date(Date.parse(day)+step*86400000).toISOString().slice(0,10);
  const index=id=>data.templates.flatMap(t=>t.campaigns).findIndex(c=>c.campaign_id===id);
  const dayRecord=(id,day)=>{
    const i=index(id),intraday=day===pin.day;
    const received=(intraday?day:shift(day,1))+'T09:03:00-08:00';
    const stamp=h=>day+'T'+h+'-08:00';
    const events=[];
    const push=(time,origin,before,after,changed=true)=>{
      events.push({at:stamp(time),origin,before,after,changed});
    };
    const status=({1:'missing',2:'empty',3:'unverified',4:'restricted',5:'ambiguous',
      6:intraday?'received':'needs_close'})[i]||'received';
    const log={status,received_at:['received','empty'].includes(status)?received:null,events};
    if(i===0){
      if(intraday){
        push('00:17:26','schedule','1.0000','1',false);
        push('06:04:16','schedule','1.00','20.00');
        push('07:15:03','manual','20.00','18.1250');
        push('08:27:12','other','18.1250','7.006');
      }else push('15:52:23','manual','3.0','91.28');
    }
    if(i===1)log.rejection={at:received,code:102,reason:'parameter',page:1};
    if(i===2)log.latest_failed_refresh={at:received.replace('09:03','09:04'),code:102,reason:'parameter',page:1};
    if(i===13)push('03:05:19','schedule','2','32.45');
    return {day,intraday,log};
  };
  const roster=async(signal,request)=>{
    lookups.push({signal,request});
    const answer=structuredClone(data);
    answer.first_day=pin.operating_window.start_date;
    if(request!==undefined)answer.requested_day=request;
    answer.observed_day=request??window.defaultObservation??pin.day;
    for(const t of answer.templates)for(const c of t.campaigns)
      c.observed_at=answer.observed_day+'T08:45:12-08:00';
    return answer;
  };
  const readLogs=async(signal,query)=>{
    logs.push({signal,query:structuredClone(query)});
    const {campaign_ids,...header}=query;
    const days=[];
    for(let d=query.end_date;d>=query.start_date&&days.length<9;d=shift(d,-1))days.push(d);
    const result={...header,stage:'preview',timezone:'America/Los_Angeles',currency:'USD',
      published_at:pin.published_at,items:campaign_ids.split(',').map(campaign_id=>
        ({campaign_id,days:days.map(day=>dayRecord(campaign_id,day))}))};
    alter(result);
    if(window.failNext){const status=failNext;failNext=null;throw {status};}
    if(window.delayNext){delayNext=false;await new Promise(done=>window.finish=done);}
    return result;
  };
  const trigger=document.querySelector('#trigger');
  trigger.onclick=()=>PilotTimingRoster.open({origin:trigger,pin:window.pin,
    campaignId:window.campaignId,read:roster,readLogs,onSelect:c=>window.selected=c});
}"""


@unittest.skipIf(ui.sync_playwright is None, "requires local Chromium")
class TimingActivityUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ui.TimingRoster.setUpClass.__func__(cls)

    tearDown = ui.TimingRoster.tearDown

    def setUp(self):
        ui.TimingRoster.setUp(self)
        self.p.evaluate(MOUNT)
        self.show = self.modal.locator(".tr-show-logs")
        self.back = self.modal.locator(".tr-show-bindings")
        self.view = self.modal.locator(".tr-log-view")
        self.summary = self.view.locator(".tr-log-summary")
        self.save = self.view.locator(".tr-log-export")
        self.search = self.modal.locator(".tr-query")
        self.activities = self.view.locator("tr[data-campaign-id]")
        self.templates = self.modal.locator(".tr-template")
        self.error = self.view.locator('.tr-log-gap[role="alert"]')

    def one(self, n):
        return self.view.locator(f'tr[data-campaign-id="{cid(n)}"]')

    def pick(self, day):
        return self.view.locator(f'.tr-log-day[data-day="{day}"]')

    def start(self):
        self.open.click()
        self.show.click()
        self.summary.wait_for()

    def queries(self):
        return self.p.evaluate("logs.map(entry=>entry.query)")

    def download(self):
        with self.p.expect_download() as result:
            self.save.click()
        item = result.value
        self.assertIsNone(item.failure())
        return list(csv.DictReader(io.StringIO(item.path().read_text("utf-8-sig"))))

    def test_lazy_query_sorted_large_ids_daily_events_and_bindings(self):
        self.p.evaluate("pin.child_asin='B0QA000007'")
        self.open.click()
        self.assertEqual(self.rows.count(), 13)
        self.assertEqual(self.rows.first.get_attribute("data-campaign-id"), cid(7))
        self.assertEqual(self.queries(), [])
        self.show.click()
        self.summary.wait_for()
        self.assertEqual(self.queries(), [dict(store_id=ui.PIN["store_id"], release_id=ui.PIN["release_id"],
            observed_day=DAY,template_key="a"*64,start_date="2026-12-16",end_date=DAY,
            campaign_ids=",".join(cid(i) for i in range(13)))])
        self.assertEqual(self.view.locator(".tr-log-day").count(), 7)
        self.assertEqual(self.pick(DAY).get_attribute("aria-pressed"), "true")
        self.assertEqual(self.activities.count(), 13)
        row = self.one(0)
        self.assertEqual(row.locator(".tr-event").count(), 4)
        self.assertEqual(row.locator(".tr-unchanged").count(), 1)
        self.assertEqual(row.locator(".tr-event time").all_inner_texts(),
                         ["00:17:26","06:04:16","07:15:03","08:27:12"])
        for source, count in (("schedule",2),("manual",1),("other",1)):
            self.assertEqual(row.locator(".tr-"+source).count(), count)
        self.assertIn("$18.125", row.inner_text())
        self.assertIn("$7.006", row.inner_text())
        self.assertIn("9 / 13",self.summary.inner_text()) # missing, unverified, restricted and ambiguous
        self.assertEqual(self.summary.inner_text().count("1 次"), 4)
        self.assertIn("102",self.one(1).inner_text())
        self.assertIn("09:04:00",self.one(2).inner_text())
        self.assertEqual(len({self.one(n).locator(".tr-ops").inner_text() for n in range(1,7)}),6)
        for n in range(1,7):
            self.assertFalse(self.one(n).locator(".tr-event").count())
        for width in (1280,1366,1540):
            self.p.set_viewport_size({"width":width,"height":800})
            self.assertTrue(self.modal.evaluate("""n=>[n,...n.querySelectorAll(
              '.tr-log-view,.tr-log-bar,.tr-log-summary,.tr-scroll,.tr-ops')]
              .every(e=>e.scrollWidth<=e.clientWidth+1)"""),width)
        self.pick(PREVIOUS).click()
        self.assertEqual(self.one(0).locator(".tr-event time").inner_text(), "15:52:23")
        self.assertIn("$91.28",self.one(0).inner_text())
        self.assertNotIn("08:27:12",self.one(0).inner_text())
        self.assertEqual(len(self.queries()),1)
        self.back.click()
        self.assertFalse(self.view.count())
        self.assertEqual(self.rows.count(),13)
        self.assertEqual(self.p.evaluate("lookups.length"),1)
        self.assertEqual(len(self.queries()),1)

    def test_selected_log_day_changes_independently_of_the_template_clock(self):
        self.p.evaluate("Object.assign(pin,{start_date:'2026-12-19',end_date:'2026-12-21'});window.defaultObservation='2026-12-18'")
        self.start()
        first, = self.queries()
        self.assertEqual((first["observed_day"],first["start_date"],first["end_date"]),
                         ("2026-12-18","2026-12-19",PREVIOUS))
        self.assertEqual(self.view.locator(".tr-log-day").count(),3)
        self.assertEqual(self.pick(PREVIOUS).get_attribute("aria-pressed"),"true")
        self.assertFalse(self.pick(DAY).count())
        self.pick("2026-12-19").click()
        self.assertEqual(len(self.queries()),1)
        self.assertEqual(self.modal.locator(".tr-date").input_value(),"2026-12-18")
        self.modal.locator(".tr-date").fill(DAY)
        self.show.click()
        self.summary.wait_for()
        self.assertEqual(self.queries()[-1]["observed_day"], DAY)
        self.assertEqual(self.queries()[-1]["end_date"], PREVIOUS)
        self.assertEqual(self.p.evaluate("pin.end_date"), PREVIOUS)

    def test_previous_week_is_clamped_and_returned_week_reuses_only_its_receipts(self):
        self.start()
        older=self.view.locator(".tr-log-older")
        newer=self.view.locator(".tr-log-newer")
        self.assertTrue(newer.is_disabled())
        older.click()
        self.pick("2026-12-15").wait_for()
        self.assertEqual(self.view.locator(".tr-log-day").count(),2)
        self.assertEqual(self.queries()[-1]["start_date"],FIRST)
        self.assertEqual(self.queries()[-1]["end_date"],"2026-12-15")
        self.assertTrue(older.is_disabled())
        self.pick(FIRST).click()
        self.assertEqual(len(self.queries()),2)
        newer.click()
        self.assertEqual(self.one(0).locator(".tr-event").count(),4)
        self.assertEqual(len(self.queries()),2)

    def test_filtered_day_export_includes_only_matching_campaigns_and_never_formula_text(self):
        self.p.evaluate("""()=>{
          data.templates[0].name='=1+1';
          data.templates[0].campaigns[0].campaign_name='@TEST';
        }""")
        self.start()
        self.modal.locator(".tr-tools .tr-switch button").last.click()
        self.assertEqual(self.activities.count(),1)
        rows=self.download()
        self.assertEqual(len(rows),4)
        self.assertEqual({r["活动编号"] for r in rows},{"'"+cid(0)})
        self.assertEqual({r["日志日期（美西）"] for r in rows},{DAY})
        self.assertEqual({r["模板名称（观测时）"] for r in rows},{"'=1+1"})
        self.assertEqual({r["广告活动（观测时）"] for r in rows},{"'@TEST"})
        self.assertEqual([r["是否改额"] for r in rows],["否","是","是","是"])
        self.assertEqual([r["调整后 USD"] for r in rows],["1","20.00","18.1250","7.006"])
        self.assertEqual(len({r["来源"] for r in rows}),3)
        self.pick(PREVIOUS).click()
        prior,=self.download()
        self.assertEqual(prior["日志日期（美西）"],PREVIOUS)
        self.assertTrue(prior["操作时间（美西）"].startswith(PREVIOUS))
        self.assertTrue(prior["模板观测时间（美西）"].startswith(DAY))
        self.assertEqual(prior["调整后 USD"],"91.28")
        self.modal.locator(".tr-tools .tr-switch button").first.click()
        self.search.fill(cid(1))
        missing,=self.download()
        self.assertEqual(missing["活动编号"],"'"+cid(1))
        self.assertEqual(missing["操作时间（美西）"],"")
        self.assertEqual(missing["调整后 USD"],"")
        self.assertTrue(missing["缺失回执拒绝登记（美西）"].startswith(DAY))
        self.search.fill(cid(2))
        empty,=self.download()
        self.assertNotEqual(missing["操作回执"],empty["操作回执"])
        self.assertNotEqual(empty["后续刷新被拒登记（美西）"],"")
        self.assertEqual(len(self.queries()),1)

    def test_late_template_reply_cannot_replace_new_template_or_its_download(self):
        self.p.evaluate("window.delayNext=true")
        self.open.click()
        self.show.click()
        self.p.wait_for_function("typeof finish==='function'")
        self.assertTrue(self.save.is_disabled())
        self.templates.last.click()
        self.summary.wait_for()
        self.assertEqual(self.queries()[-1]["template_key"],"b"*64)
        self.assertEqual(self.activities.count(),2)
        self.assertTrue(self.p.evaluate("logs[0].signal.aborted"))
        self.p.evaluate("async()=>{finish();await new Promise(r=>setTimeout(r))}")
        self.assertIn("03:05:19", self.one(13).inner_text())
        self.assertEqual(self.one(0).count(),0)
        self.assertEqual({r["活动编号"] for r in self.download()},{"'"+cid(13),"'"+cid(14)})
        self.assertEqual(len(self.queries()),2)
        self.assertEqual(self.p.evaluate("lookups.length"),1)

    def test_close_or_version_switch_aborts_pending_read_and_detached_download(self):
        for i in range(2):
            self.p.evaluate("()=>{window.delayNext=true;delete window.finish}")
            self.open.click()
            self.show.click()
            self.p.wait_for_function("typeof finish==='function'")
            if not i:
                self.p.keyboard.press("Escape")
            else:
                self.p.evaluate("()=>{pin.release_id++;dispatchEvent(new Event('pilot-v6-context'))}")
            self.modal.wait_for(state="detached")
            self.p.evaluate("async()=>{finish();await new Promise(r=>setTimeout(r))}")
            self.assertTrue(self.p.evaluate("logs.at(-1).signal.aborted"))
            self.assertFalse(self.view.count())
        self.p.evaluate("pin.release_id=data.release_id")
        self.start()
        self.save.evaluate("node=>window.stale=node")
        self.search.fill(cid(3))
        self.p.evaluate("""()=>{
          window.saved=0;URL.createObjectURL=()=>{saved++;return 'blob:invalid'};
          stale.click();
        }""")
        self.assertEqual(self.p.evaluate("saved"),0)
        self.assertEqual(self.one(3).count(),1)

    def test_twenty_per_page_mixed_id_lengths_and_only_displayed_ids_exported(self):
        self.p.evaluate("""()=>{
          const list=data.templates[0].campaigns;
          for(let i=0;i<10;i++){
            const item=structuredClone(list[8]);
            item.campaign_id=String(101+i);
            list.push(item);
          }
          list.at(-1).campaign_id='8';
        }""")
        self.start()
        self.assertEqual(self.activities.count(),20)
        pages=self.view.locator('.tr-log-pages button')
        self.assertTrue(pages.first.is_disabled())
        first=self.activities.evaluate_all("rows=>rows.map(x=>x.dataset.campaignId)")
        self.assertEqual(self.queries()[0]["campaign_ids"],",".join(sorted(first)))
        self.assertEqual({r["活动编号"].lstrip("'") for r in self.download()},set(first))
        pages.last.click()
        self.summary.wait_for()
        self.assertTrue(pages.last.is_disabled())
        self.assertEqual(self.activities.count(),3)
        self.assertEqual(self.queries()[1]["campaign_ids"],"108,109,8")
        self.assertEqual({r["活动编号"] for r in self.download()},{"108","109","8"})
        pages.first.click()
        self.assertEqual(self.activities.count(),20)
        self.assertEqual(len(self.queries()),2)

    def test_search_during_loading_discards_late_results(self):
        self.p.evaluate("window.delayNext=true")
        self.open.click()
        self.show.click()
        self.p.wait_for_function("typeof finish==='function'")
        self.search.fill(cid(0))
        self.summary.wait_for()
        self.assertTrue(self.p.evaluate("logs[0].signal.aborted"))
        self.assertEqual(self.queries()[-1]["campaign_ids"],cid(0))
        self.p.evaluate("async()=>{finish();await new Promise(r=>setTimeout(r))}")
        self.assertEqual(self.activities.count(),1)
        self.assertEqual({r["活动编号"] for r in self.download()},{"'"+cid(0)})
        self.assertEqual(len(self.queries()),2)

    def test_incomplete_or_invalid_scope_clock_and_amount_never_expose_a_day(self):
        changes = [
            "d.release_id++", "d.store_id='OTHER'", "d.stage='verified'", "d.template_key='b'.repeat(64)",
            "d.observed_day='2026-12-20'", "d.start_date='2026-12-17'", "d.end_date='2026-12-21'",
            "d.currency='EUR'", "d.timezone='UTC'", "d.published_at='2026-12-22T09:22:31-08:00'",
            "d.items.pop()", "d.items.reverse()", "d.items[0].campaign_id=d.items[1].campaign_id",
            "d.items[0].days.pop()", "d.items[0].days.reverse()", "r.intraday=false", "r.day='2026-12-21'",
            "l.status='missing'", "l.received_at='2026-12-22T09:23:55-08:00'",
            "l.events.reverse()", "l.events.push(l.events[3])", "e.origin='invalid'", "e.changed=true",
            "e.before='=1+1'", "e.after=1", "e.at='2026-12-22T00:03:00-07:00'",
            "e.at='2026-12-21T01:03:00-08:00'", "l.events[3].at='2026-12-22T09:04:00-08:00'",
            "d.items[1].days[0].log.events=[e]", "d.items[1].days[0].log.rejection.at=d.published_at+'x'",
        ]
        self.open.click()
        for i,change in enumerate(changes):
            with self.subTest(case=change):
                self.p.evaluate("()=>{window.alter=d=>{const r=d.items[0].days[0],l=r.log,e=l.events[0];"+change+"}}")
                self.show.click()
                self.error.wait_for()
                self.assertFalse(self.activities.count())
                self.assertTrue(self.save.is_disabled())
                self.assertFalse(self.summary.count())
                self.back.click()
        self.assertEqual(len(self.queries()),len(changes))

    def test_failed_read_only_retries_explicitly_and_for_same_scope(self):
        self.p.evaluate("window.failNext=503")
        self.open.click()
        self.show.click()
        self.error.wait_for()
        self.assertTrue(self.save.is_disabled())
        self.assertEqual(len(self.queries()),1)
        self.view.locator(".tr-log-retry").click()
        self.summary.wait_for()
        self.assertEqual(len(self.queries()),2)
        self.assertEqual(self.queries()[0],self.queries()[1])
        self.back.click()
        self.p.evaluate("window.failNext=403")
        self.templates.last.click()
        self.show.click()
        self.error.wait_for()
        self.assertFalse(self.view.locator(".tr-log-retry").count())
        self.assertTrue(self.save.is_disabled())
        self.assertEqual(len(self.queries()),3)
