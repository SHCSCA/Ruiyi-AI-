"""Desktop single-day overview against real V6 summaries and the bundled PC workbench."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_v6_overview_routes as fixture
import v5_workspace
import v6_pc_assets


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


class SingleDayUI(unittest.TestCase):
    def payload(self):
        # The release, account and PG adapter are synthetic. The actual FastAPI
        # serializer, authenticated PC bootstrap, scripts and styles run unchanged.
        store = "GOTONOVO-US"
        self.enterContext(patch.dict(os.environ, {"RUIYI_V6_PC_FAST": "1"}))
        self.enterContext(patch.object(fixture, "IDENTITY", (store, *fixture.IDENTITY[1:])))
        case = fixture.CompatibleViews()
        self.addCleanup(case.doCleanups)
        case.setUp()
        ctx = case.context
        yesterday = str(fixture.YESTERDAY)
        window = dict(start_date=ctx["first"], end_date=ctx["last"])
        scope = dict(status="ready", multi_store_enabled=False, today=fixture.TODAY, server_time=case.clock,
                     closed_through=ctx["closed_through"], timezone="America/Los_Angeles", stage=ctx["stage"],
                     release_id=ctx["release_id"], stores=[dict(store_id=store, stage=ctx["stage"], marketplace="US",
                        categories=["shower"], currency="USD", release_id=ctx["release_id"], operating_window=window)],
                     periods={"yesterday": dict(start_date=yesterday, end_date=yesterday)})
        user = SimpleNamespace(username="fixture", role="viewer")
        with patch("v6_read.snapshot", return_value=nullcontext()), patch("v6_data_routes.store_data", return_value=scope):
            html = v5_workspace.workbench(SimpleNamespace(state=SimpleNamespace(principal=user))).body.decode("utf8")
        self.assertIn("pilotBootData", html)
        assets = {v6_pc_assets.PREFIX + name: data.decode("utf8") for name, data in v6_pc_assets._ASSETS.items()
                  if v6_pc_assets.PREFIX + name in html}

        def summary(first, last=None, **extra):
            return case.get("overview/summary-cards", store_id=store, release_id=ctx["release_id"],
                            category="ALL", metric_mode="orders", start_date=first, end_date=last or first,
                            paired=True, **extra)

        with patch.object(fixture, "facts", case.variable_facts):
            responses = {day: summary(day) for day in [yesterday, "2026-11-29", "2026-12-01", "2026-11-23"]}
            responses["7d"] = summary("2026-11-24", yesterday)
        case.zero = True
        responses["2026-11-26"] = summary("2026-11-26")
        responses["2026-11-27"] = summary("2026-11-27", child_asin=fixture.CHILD)
        return dict(html=html, assets=assets, responses=responses)

    def test_metric_selection_and_keyboard(self):
        self.run_ui("cards")

    def test_pc_single_day_and_return_to_trend(self):
        self.run_ui("calendar")

    def test_metric_details_and_out_of_order_responses(self):
        self.run_ui("details")

    def run_ui(self, scenario):
        if not NODE or subprocess.run([NODE, "-e", "require('playwright')"], capture_output=True,
                                      timeout=10).returncode:
            self.skipTest("Requires Node.js and Playwright")
        result = subprocess.run([NODE, "-e", RUN], cwd=ROOT,
                                input=json.dumps(dict(self.payload(), scenario=scenario), ensure_ascii=False),
                                encoding="utf-8", timeout=50, capture_output=True)
        if result.returncode == 77:
            self.skipTest("Requires a local Chromium headless shell")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


RUN = r"""
const {chromium}=require('playwright'), fs=require('fs'), assert=require('node:assert/strict');
const {html,assets,responses,scenario}=JSON.parse(fs.readFileSync(0,'utf8'));
const origin='https://offline.invalid', yesterday='2026-11-30', prior='2026-11-29', today='2026-12-01';
const errors=[],reads=[],scripts=[];
async function serve(route){
  const u=new URL(route.request().url()),p=u.pathname,q=Object.fromEntries(u.searchParams);
  const json=data=>route.fulfill({json:data});
  if(u.origin!==origin){errors.push(p);return route.abort();}
  if(p==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
  if(assets[p])return route.fulfill({body:assets[p],contentType:p.endsWith('.js')?'text/javascript':'text/css'});
  if(/^\/v5-assets\/workbench-\w+\.css$/.test(p))
    return route.fulfill({body:fs.readFileSync('static/v5-vendor/workbench.css'),contentType:'text/css'});
  if(p==='/v5-assets/chart-4.4.1.js'){
    scripts.push(p);
    return route.fulfill({body:fs.readFileSync('static/v5-vendor/chart-4.4.1.js'),contentType:'text/javascript'});
  }
  if(p.endsWith('/stores')||p.endsWith('/auth/me'))errors.push('Unexpected PC bootstrap fallback '+p);
  if(p==='/api/v1/overview/summary-cards'){
    reads.push(q);
    const hit=responses[q.start_date===q.end_date?q.start_date:'7d'];
    if(!hit || q.start_date!==hit.start_date || q.end_date!==hit.end_date ||
       q.store_id!==hit.store_id || q.release_id!==String(hit.release_id) ||
       q.category!=='ALL'||q.metric_mode!=='orders'||q.paired!=='true'){
      errors.push('Unexpected summary '+u.search);
      return route.fulfill({status:409,json:{status:'unexpected_summary'}});
    }
    return json(hit);
  }
  return json({data:{},status:'unavailable'});
}

(async()=>{
  let browser;
  try {
    browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
      args:['--disable-background-networking']});
  }catch(e){
    if(e.message.includes("Executable doesn't exist"))return process.exit(77);
    throw e;
  }
  try{
    const ctx=await browser.newContext({offline:true,locale:'zh-CN',timezoneId:'Asia/Shanghai',
      viewport:{width:1440,height:930},serviceWorkers:'block'});
    const page=await ctx.newPage();
    page.setDefaultTimeout(4500);
    page.on('pageerror',e=>errors.push(e.message));
    await ctx.route('**/*',serve);
    // Pause only after JSON parsing so an otherwise unabortable old response
    // still reaches the production request guard after the user has moved on.
    await page.addInitScript(()=>{
      const parse=Response.prototype.json;
      Response.prototype.json=async function(){
        const body=await parse.call(this);
        if(window.delayDay&&body.start_date===window.delayDay&&body.cards){
          window.delayDay=null;
          await new Promise(resolve=>{window.resumeSummary=resolve;});
        }
        return body;
      };
    });
    const l=s=>page.locator(s),click=s=>l(s).click(),text=s=>l(s).innerText();
    const row=k=>'#pilotDayComparison [data-day-row="'+k+'"]';
    const value=(key,date)=>row(key)+' [data-day="'+date+'"][data-metric="'+key+'"]';
    const card=k=>'.lx-metric-card[onclick="toggleMetricCard(\''+k+'\')"]';
    const keys=()=>l('.ov-day-row').evaluateAll(rows=>rows.map(r=>r.dataset.dayRow));
    const preset=key=>click('#lxDatePresets [data-preset="'+key+'"]');
    const daily=async day=>{
      await l(value('sales',day)).waitFor();
      assert.equal(await text('#dateRangeText'),day+' - '+day);
      assert.equal(await l('#trendChart').isVisible(),false);
    };
    const custom=async day=>{
      await preset('custom');
      await l('#customStartInput').fill(day);
      await l('#customEndInput').fill(day);
      await click('#customDatePopover [onclick="applyCustomDateRange()"]');
      await daily(day);
    };
    const dialog=async(key,day)=>{
      await l('#pilotMetricBasis[open]').waitFor();
      assert.match(await text('#pilotBasisTitle'),new RegExp(key));
      assert.match(await text('#pilotBasisBody .released-scope'),new RegExp(day));
      assert.equal(await text('#pilotBasisBody tr.is-focus td:first-child'),key);
    };
    const close=()=>click('#pilotMetricBasis [aria-label="关闭指标口径"]');
    const delay=async(day,action)=>{
      await page.evaluate(date=>{window.delayDay=date;},day);
      await action();
      await page.waitForFunction(()=>!!window.resumeSummary);
    };
    const hold=key=>delay(prior,()=>click(value(key,prior)));
    const release=()=>page.evaluate(async()=>{
      window.resumeSummary();delete window.resumeSummary;
      await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
    });
    await page.goto(origin+'/workbench?view=overview&preset=yesterday');
    await daily(yesterday);
    assert.equal(reads.length,1);
    assert.equal(scripts.length,0);
    assert.deepEqual(await keys(),['sales','spend','acos']);
    assert.equal(await text(value('sales',yesterday)),'$2,223.00');
    assert.equal(await text(value('sales',prior)),'$2,117.00');
    assert.equal(await text(row('sales')+' .ov-day-delta'),'+$106.00');
    // The card and single-day row use the same two displayed operands.
    assert.equal(await text(row('acos')+' .ov-day-delta'),'+6.90 个百分点');
    assert.match(await text(card('acos')),/\+6\.90 个百分点/);
    assert.match(await text('#overviewSalesBasis summary'),/区间采集于/);

    if(scenario==='details'){
      await click(row('acos')+' [data-change-proof="acos"]');
      await dialog('ACOS',yesterday);
      const proof=await text('#pilotBasisBody .ov-ratio-proof');
      assert.match(proof,/25\.13% − 18\.23%/);
      assert.match(proof,/\+6\.90 个百分点/);
      assert.match(proof,/上期为美西 2026-11-29/);
      assert.doesNotMatch(proof,/未舍入/);
      await close();
      assert.equal(reads.length,1);
      await click(value('spend',yesterday));
      await dialog('广告花费',yesterday);
      await close();
      assert.equal(reads.length,1);
      await l(value('acos',prior)).press('Enter');
      await dialog('ACOS',prior);
      assert.equal(await text('#pilotBasisBody tr.is-focus td:last-child'),'18.23%');
      assert.equal(reads.at(-1).start_date,prior);
      await close();
      assert.equal(await text('#dateRangeText'),yesterday+' - '+yesterday);
      for(const target of [card('acos')+' .pilot-metric-i',
                           '#overviewSalesBasis button[aria-haspopup=dialog]',value('acos',yesterday)]){
        await hold('sales');
        await click(target);
        await dialog('ACOS',yesterday);
        await release();
        await dialog('ACOS',yesterday);
        await close();
        assert.deepEqual(await keys(),['sales','spend','acos']);
      }
      await hold('spend');
      await preset('today');
      await daily(today);
      await release();
      assert.equal(await l('#pilotMetricBasis[open]').count(),0);
      assert.equal(await text(value('sales',today)),'$2,117.00');
      await delay(yesterday,()=>preset('yesterday'));
      await custom('2026-11-23');
      await release();
      await daily('2026-11-23');
      assert.equal(await l(value('sales',yesterday)).count(),0);
      assert.equal(scripts.length,0);
    }
    if(scenario==='cards'){
      assert.equal(await l('#lxMetricCardsGrid .lx-metric-card').count(),8);
      const toggle=async(key,press)=>{
        await l(card(key)).press(press);
        assert.ok(await l(card(key)).evaluate(c=>document.activeElement===c),'Lost focus for '+key);
      };
      await toggle('roas','Enter');
      assert.deepEqual(await keys(),['sales','spend','acos','roas']);
      assert.equal(await text(value('roas',yesterday)),'3.98');
      await toggle('units','Space');
      assert.deepEqual(await keys(),['sales','spend','acos','roas']);
      await toggle('roas','Space');
      await toggle('sales','Enter');
      await toggle('spend','Space');
      await toggle('acos','Enter');
      assert.deepEqual(await keys(),['acos']);
      await click('#chartCompareModeSwitch [data-mode=time]');
      await toggle('acos','Space');
      assert.deepEqual(await keys(),['acos']);
      assert.match(await text('.ov-day-sources'),/2026-11-30[\s\S]+2026-11-29/);
      assert.match(await text('.ov-day-sources'),/\$300.00\s*÷\s*\$1,194.00/);
      await click('button[onclick="resetOverviewMetrics()"]');
      assert.deepEqual(await keys(),['sales','spend','acos']);
      assert.equal(await l('.ov-day-sources').count(),0);
      assert.equal(await l('#chartCompareModeSwitch .active').getAttribute('data-mode'),'metric');
      assert.equal(reads.length,1);
      assert.equal(scripts.length,0);
      for(const width of [1280,1540]){
        await page.setViewportSize({width,height:920});
        assert.equal(await l('#pilotDayComparison').evaluate(el=>el.scrollWidth<=el.clientWidth+1),true);
      }
    }
    if(scenario==='calendar'){
      const week=async()=>{
        await preset('7d');
        await page.waitForFunction(()=>window.Chart?.getChart('trendChart')?.data.labels.length===7);
        assert.equal(await l('#trendChart').isVisible(),true);
        assert.equal(await l('#pilotDayComparison').count(),0);
        assert.equal(await l('#chartActiveLegend').isVisible(),true);
        assert.equal(await text('#dateRangeText'),'2026-11-24 - 2026-11-30');
        assert.deepEqual(await page.evaluate(()=>Chart.getChart('trendChart').data.datasets.map(s=>s.data.length)),[7,7,7]);
        assert.equal(scripts.length,1);
      };
      await preset('today');
      await daily(today);
      assert.equal(scripts.length,0);
      assert.equal(await l('#pilotDayComparison').getAttribute('data-view'),'reference');
      assert.match(await text('#pilotDayComparison'),/盘中[\s\S]+暂不计算涨跌[\s\S]+01:02:03/);
      assert.equal(await text(value('sales',yesterday)),'$2,223.00');
      assert.equal(await l('.ov-day-delta,.ov-day-bars').count(),0);
      assert.equal(await l('[data-change-proof]').count(),0);
      assert.doesNotMatch(await text('#lxMetricCardsGrid'),/环比|持平|[+−-]\d/);
      await week();
      const chartPoint=async(dataset,index)=>{
        const target=await page.evaluate(([i,j])=>{
          const chart=Chart.getChart('trendChart'),point=chart.getDatasetMeta(i).data[j];
          const {x,y}=point.getProps(['x','y'],true);
          return {x:Math.min(x,chart.chartArea.right-2),y};
        },[dataset,index]);
        await l('#trendChart').click({position:target});
      };
      await chartPoint(0,5);
      await dialog('销售额',prior);
      await close();
      await click('#chartCompareModeSwitch [data-mode=time]');
      await chartPoint(1,6);
      await dialog('销售额','2026-11-23');
      await close();
      await click('#chartCompareModeSwitch [data-mode=metric]');
      assert.equal(await text('#dateRangeText'),'2026-11-24 - 2026-11-30');
      await custom('2026-11-23');
      assert.equal(await l('#pilotDayComparison').getAttribute('data-view'),'reference');
      assert.match(await text('.ov-day-foot'),/前一日超出该版本范围/);
      assert.equal(await l('.ov-day-before .ov-day-missing').count(),3);
      assert.equal(await l('.ov-day-delta,.ov-day-bars').count(),0);
      assert.equal(await page.evaluate(()=>!!Chart.getChart('trendChart')),false);
      await custom('2026-11-26');
      assert.equal(await text(value('sales','2026-11-26')),'$0.00');
      assert.equal(await text(row('sales')+' .ov-day-delta'),'持平');
      assert.equal(await text(row('acos')+' .ov-day-now'),'—');
      assert.equal(await text(row('acos')+' .ov-day-delta'),'—');
      assert.equal(await l(row('acos')+' .ov-day-bars').count(),0);
      await custom('2026-11-27');
      assert.match(await text(value('acos','2026-11-27')),/100.00%[\s\S]*分母为零/);
      assert.equal(await text(row('acos')+' .ov-day-delta'),'—');
      assert.equal(await l(row('acos')+' .ov-day-bars').count(),0);
      await click(value('acos','2026-11-27'));
      await dialog('ACOS','2026-11-27');
      assert.match(await text('#pilotBasisBody tr.is-focus'),/分母为零/);
      await close();
      await week();
      await preset('yesterday');
      await daily(yesterday);
      assert.deepEqual(await keys(),['sales','spend','acos']);
      assert.equal(await l('.ov-day-bars').count(),3);
      assert.equal(await l('#pilotDayComparison').count(),1);
    }
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e.stack,errors,reads);process.exitCode=1;});
"""
