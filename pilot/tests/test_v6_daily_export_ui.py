"""Exercise the directed daily report and download links in an offline PC shell."""
import unittest

import test_v6_pc_early_read as early
import test_v6_same_day_ui as same_day


@unittest.skipUnless(early.NODE, "requires Node")
class DailyExportUI(unittest.TestCase):
    def check(self, scenario):
        # Reuse the directed release and Chromium harness. Only the daily
        # response and CSV downloads need additional, authorized fixtures.
        setup, tail = same_day.BROWSER.split("    await page.goto(", 1)
        setup = setup.replace("    await page.route('**/*',respond);", ROUTES)
        early.PcEarlyRead.check_js(self, setup+HELPERS+scenario+
                                   "    assert.deepEqual(errors,[]);\n"+tail[tail.index("  }finally{"):])

    def test_last_day_details_period_summary_and_no_download_for_late_or_invalid_details(self):
        self.check(EXPORT)

    def test_daily_scope_survives_reload_history_and_same_day_release_switch(self):
        self.check(PIN)

    def test_invalid_or_ambiguous_owners_and_dedicated_links(self):
        self.check(BOUNDARY)


ROUTES = r"""
    const downloads=[],ledgers=[];
    let override={},defer;
    const revision=n=>String(n).repeat(64);
    await page.route('**/*',async route=>{
      const u=new URL(route.request().url()),q=Object.fromEntries(u.searchParams);
      if(u.origin!==origin)return route.abort();
      if(u.pathname==='/api/v1/daily/export'||q.export==='csv'){
        downloads.push([u.pathname,q]);
        return route.fulfill({body:'CSV',headers:{'content-type':'text/csv',
          'content-disposition':'attachment; filename=fixture.csv'}});
      }
      if(u.pathname!=='/api/v1/daily/period-logs')return respond(route);
      ledgers.push(q);
      const end=q.end_date,closed=end<head.today;
      const period={start_date:end,end_date:end,days:1,provisional:!closed,observed_days:1,
        metrics:[],sources:{},covered_days:{sales:1,spend:1},sales:'13.00',spend:'2.00',
        compare_base:q.compare_base,export_revision:closed?revision(+q.release_id-1e9):null};
      const rows=[];
      for(let d=Date.parse(end);d>=Date.parse(q.start_date);d-=86400000){
        const day=new Date(d).toISOString().slice(0,10);
        rows.push({...period,start_date:day,end_date:day});
      }
      const data={...version(q),start_date:q.start_date,end_date:q.end_date,stage:'preview',
        timezone:'America/Los_Angeles',sales_scope:'lingxing_asin',ad_scope:'lingxing_asin',
        currency:'USD',category:q.category,parent_asin:q.parent_asin,granularity:q.granularity,
        metric_mode:q.metric_mode,paired:true,child_asin:null,is_intraday:!closed,items:rows,
        selected_period:period,parents:[{parent_asin:owner,category:'shower'}],...override};
      if(defer)await defer;
      return route.fulfill({json:data});
    });
"""

HELPERS = r"""
    const detail=l('#dailyDetailExport'),filter=l('#dailyParentFilter');
    const ready=()=>l('html[data-pilot-ready]').waitFor();
    const go=async query=>{await page.goto(origin+'/workbench?view=daily&'+query);await ready()};
    const download=async button=>{
      await Promise.all([page.waitForEvent('download'),button.click()]);
      return downloads.at(-1);
    };
    const summary=l('#tab-daily [onclick="exportDailyCsv()"]');
    const params=()=>Object.fromEntries(new URL(page.url()).searchParams);
    const yesterday='2026-12-13',preset=n=>l('#lxDatePresets [data-preset="'+n+'"]').click();
    const awaitLedger=()=>l('#dailyLogBody .released-ratio').first().waitFor();
"""

EXPORT = r"""
    await go('preset=7d');
    await detail.waitFor();
    assert.match(await detail.innerText(),/2026-12-13.*子体明细/);
    const [path,one]=await download(detail);
    assert.equal(path,'/api/v1/daily/export');
    assert.equal(one.report_date,yesterday);assert.equal(one.revision,revision(1));
    const [period,all]=await download(summary);
    assert.equal(period,'/api/v1/daily/period-logs');
    assert.deepEqual([all.start_date,all.end_date,all.granularity],['2026-12-07',yesterday,'day']);
    let resume;
    defer=new Promise(done=>resume=done);
    await filter.selectOption(owner);
    await detail.waitFor({state:'hidden'});
    await page.evaluate(()=>{PilotV5.exportDaily(true);PilotV5.exportDaily()});
    resume();defer=null;
    await detail.waitFor();
    assert.equal(downloads.length,2);
    assert.equal((await download(detail))[1].parent_asin,owner);
    // A stale handler must not turn a request for a single day into a
    // period summary, including during the open day and weekly views.
    await preset('today');await awaitLedger();
    assert.ok(!await detail.isVisible());
    await page.evaluate(()=>PilotV5.exportDaily(true));
    await preset('yesterday');await detail.waitFor();
    await l('#dailyGranularitySwitch [data-gran=week]').click();await awaitLedger();
    assert.ok(!await detail.isVisible());
    await page.evaluate(()=>PilotV5.exportDaily(true));
    assert.equal((await download(summary))[1].granularity,'week');
    assert.equal(downloads.length,4);
    // A current release with a different selection must not enable exports.
    override={parent_asin:'ALL'};
    await l('#dailyGranularitySwitch [data-gran=day]').click();await awaitLedger();
    assert.ok(!await detail.isVisible());
    await page.evaluate(()=>{PilotV5.exportDaily(true);PilotV5.exportDaily()});
    await nav('adsdata');await atVersion(1);
    assert.equal(downloads.length,4);
"""

PIN = r"""
    await go('preset=7d');
    await detail.waitFor();await filter.selectOption(owner);await detail.waitFor();
    await preset('yesterday');await detail.waitFor();
    assert.deepEqual(params(),{view:'daily',parent_asin:owner,preset:'yesterday'});
    await page.reload();await ready();await detail.waitFor();
    assert.equal((await versionOf()).start_date,yesterday);assert.equal(await filter.inputValue(),owner);
    head=release(2);
    await latest.click();
    await page.waitForFunction(()=>PilotV5.releaseContext().release_id===1000000002);
    await detail.waitFor();
    const [,next]=await download(detail);
    assert.deepEqual([next.release_id,next.parent_asin,next.report_date,next.revision],
      [String(f(2)),owner,yesterday,revision(2)]);
    const prior=first.stores[0];
    await page.evaluate(([item,scope])=>PilotV5.applyRelease({...item,...item.operating_window,
      last_closed:scope.closed_through,server_today:scope.today,server_time:scope.server_time},{mode:'history'}),[prior,first]);
    await detail.waitFor();
    assert.deepEqual(params(),{view:'daily',parent_asin:owner,start_date:yesterday,end_date:yesterday,
      release_id:String(f(1))});
    shell=shell.replace('data-v6-release="','data-v6-pinned="1" data-v6-release="');
    await page.reload();await ready();await detail.waitFor();
    assert.equal((await versionOf()).historyPinned,true);
    const [,old]=await download(detail);
    assert.deepEqual([old.release_id,old.parent_asin,old.report_date,old.revision],
      [String(f(1)),owner,yesterday,revision(1)]);
    await preset('7d');await detail.waitFor();
    assert.equal(params().start_date,'2026-12-07');assert.equal(params().release_id,String(f(1)));
    await nav('adsdata');await atVersion(1);
    assert.equal(params().parent_asin,undefined);
    await page.goBack();await detail.waitFor();
    assert.deepEqual([params().parent_asin,(await versionOf()).start_date],[owner,'2026-12-07']);
"""

BOUNDARY = r"""
    for(const value of ['P999999999',child,owner+'&parent_asin='+owner]){
      await go('preset=7d&parent_asin='+value);
      await atVersion(1);
    }
    assert.equal(ledgers.length,0);
    await go('preset=7d&detail='+child);
    await detail.waitFor();
    const previous=page.url();
    await page.evaluate(()=>applyDatePreset('yesterday'));
    await detail.waitFor();
    assert.equal(page.url(),previous);
"""
