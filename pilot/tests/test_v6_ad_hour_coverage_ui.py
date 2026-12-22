"""PC-only hourly snapshot coverage, using fictional Pacific dates and local scripts."""
import shutil
import subprocess
import unittest

import test_v6_ad_pulse_ui as pulse


NODE = shutil.which("node")
COVERAGE = r"""
const range=(start,end)=>({start,end});
const h=(d,hh)=>d+'T'+hh+':00:00-08:00';
const days=[
  {day,expected:16,covered:5,missing:[range(h(day,'02'),h(day,'06')),range(h(day,'09'),h(day,'16'))]},
  {day:yesterday.day,expected:24,covered:0,missing:[range(h(yesterday.day,'00'),h(day,'00'))]},
  {day:'2026-12-12',expected:24,covered:24,missing:[]}
];
const partial={...state,hour_coverage:days};
"""


@unittest.skipUnless(NODE, "Requires Node.js")
class HourCoverageUI(unittest.TestCase):
    run_js = pulse.AdPulseUI.run_js

    def test_gaps_reload_existing_status_and_do_not_count_the_running_hour(self):
        self.run_js(COVERAGE + r"""
await mount(partial);
assert.deepEqual(calls,[['ads/capture-status',{}]]);
assert.equal(at('hour-gap').textContent,'今日缺 11 小时快照');
assert.equal(at('status').textContent,'整轮已核对');
const [current,prior,earlier]=host.all('hour-day');
assert.match(current.textContent,/今日 2026-12-14.*已覆盖 5 \/ 16 小时.*02:00–06:00.*09:00–16:00/);
assert.match(prior.textContent,/昨日 2026-12-13.*已覆盖 0 \/ 24 小时.*00:00–24:00/);
assert.match(earlier.textContent,/前日 2026-12-12.*已覆盖 24 \/ 24 小时/);
assert.match(at('hours').textContent,/操作日志可能后补.*无法替代当时的配置快照/);
assert.doesNotMatch(at('hours').textContent,/操作丢失|遗漏操作|undefined|null/);
at('details').open=true;
response={...state,hour_coverage:[{...days[0],covered:16,missing:[]},...days.slice(1)]};
await press('reload');
assert.equal(at('details').open,true);assert.equal(at('hour-gap'),undefined);
assert.match(at('hours').textContent,/已覆盖 16 \/ 16 小时/);
assert.match(at('hours').textContent,/00:00–24:00/);
assert.equal(submitted,0);assert.equal(loads,0);
assert.equal(calls.length,2);
await press('request');
assert.equal(submitted,1);assert.equal(calls.length,2);
assert.equal(at('hours'),undefined);assert.equal(at('hour-gap'),undefined);
await mount(state);
assert.equal(at('status').textContent,'整轮已核对');
assert.equal(at('hour-gap'),undefined);assert.equal(at('hours'),undefined);
""")

    def test_dst_spring_and_fall_use_real_elapsed_hours_including_the_repeated_one(self):
        self.run_js(COVERAGE + r"""
const complete=(day,n=24)=>({day,expected:n,covered:n,missing:[]});
const sample=(server_time,rows)=>({...state,day:rows[0].day,server_time,last_success:null,last_heartbeat:null,
 status:'unavailable',hour_coverage:rows,yesterday:{day:rows[1].day,status:'pending'}});
const f='2026-11-01',s='2026-03-08';
const fold=range(f+'T01:00:00-07:00',f+'T01:00:00-08:00');
const gap=range(s+'T01:00:00-08:00',s+'T03:00:00-07:00');
const one=(day,n,interval)=>({...complete(day,n),covered:n-1,missing:[interval]});
await mount(sample(f+'T01:30:10-08:00',[one(f,2,fold),complete('2026-10-31'),complete('2026-10-30')]));
assert.equal(at('hour-gap').textContent,'今日缺 1 小时快照');
assert.match(at('hours').textContent,/1 \/ 2 小时.*01:00 UTC-07:00 至 01:00 UTC-08:00（1 小时）/);
await mount(sample(f+'T01:30:10-07:00',[one(f,1,range(f+'T00:00:00-07:00',fold.start)),
  complete('2026-10-31'),complete('2026-10-30')]));
assert.match(at('hours').textContent,/0 \/ 1 小时.*01:00 UTC-07:00/);
await mount(sample('2026-11-02T00:59:59-08:00',[complete('2026-11-02',0),one(f,25,fold),complete('2026-10-31')]));
assert.equal(at('hour-gap'),undefined);
assert.match(at('hours').textContent,/尚无已结束的小时.*24 \/ 25 小时/);
await mount(sample('2026-03-09T00:00:00-07:00',[complete('2026-03-09',0),one(s,23,gap),complete('2026-03-07')]));
assert.match(at('hours').textContent,/22 \/ 23 小时.*01:00 UTC-08:00 至 03:00 UTC-07:00（1 小时）/);
await mount(sample(s+'T03:00:00-07:00',[one(s,2,gap),complete('2026-03-07'),complete('2026-03-06')]));
assert.equal(at('hour-gap').textContent,'今日缺 1 小时快照');
const invalid=one(s,2,range(gap.start,s+'T02:00:00-08:00'));
await mount(sample(s+'T03:00:00-07:00',[invalid,complete('2026-03-07'),complete('2026-03-06')]));
assert.equal(at('status').textContent,'状态待核');
""")

    def test_reject_wrong_period_counts_offsets_non_hour_boundaries_and_duplicate_hours(self):
        self.run_js(COVERAGE + r"""
for(const alter of [
 x=>x.pop(),x=>x.reverse(),x=>x[0].covered='5',x=>x[0].expected=17,x=>x[2].expected=23,
 x=>x[0].covered=null,x=>x[0].covered=17,x=>x[0].covered=-1,x=>x[0].covered=4,
 x=>x[0].missing[0].start=day+'T02:01:00-08:00',x=>x[0].missing[0].end=day+'T06:00:00-07:00',
 x=>x[0].missing[1].end=h(day,'17'),x=>x[0].missing[1].start=h(day,'05'),
 x=>x[0].missing.reverse(),x=>x[0].missing=[range(h(day,'05'),h(day,'09')),range(h(day,'09'),h(day,'16'))],
 x=>x[0].missing=[range(h(day,'05'),h(day,'11')),range(h(day,'10'),h(day,'15'))],
 x=>x[0].missing=[range(h(yesterday.day,'23'),h(day,'10'))],
 x=>x[2].missing=[{start:'secret',end:'secret'}]
]){
 const copy=structuredClone(days);alter(copy);await mount({...state,hour_coverage:copy});
 assert.equal(at('status').textContent,'状态待核',String(alter));
 assert.ok(!at('hours')&&!at('hour-gap')&&!at('request'));
 assert.ok(!host.textContent.includes('secret'));
}
assert.equal(submitted,0);assert.equal(loads,0);
""")

    def test_timeline_in_the_bundled_pc_template_with_a_real_serialized_response(self):
        if subprocess.run([NODE, "-e", "require('playwright')"], capture_output=True, timeout=10).returncode:
            self.skipTest("Requires Playwright")
        from dataclasses import replace
        from datetime import datetime, timedelta, timezone
        import json
        import os
        from unittest.mock import patch

        import test_v6_ad_pulse as api
        import v5_workspace
        import v6_pc_assets

        case = api.API()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.role = "admin"
        lo = datetime(2026, 12, 15, 8, tzinfo=timezone.utc)
        today = lo.date()
        now = lo + timedelta(hours=16, minutes=57)
        stamp = lo + 16 * api.H
        run = replace(api.R, day=today, started=stamp, received=stamp + timedelta(seconds=3),
                      finished=stamp + timedelta(seconds=4))
        case.read.return_value = replace(api.S, now=now, heartbeat=now, last=run, success=run)
        db = case.conn.return_value.__enter__.return_value
        db.execute.return_value.fetchall.return_value = [
            row for hour in (0, 1, 2, 16) for row in api.observed(lo + hour * api.H)]
        reply = case.client.get(api.STATUS, params=api.ARGS)
        self.assertEqual(reply.status_code, 200)
        state = reply.json()
        self.assertEqual(state["hour_coverage"][0]["covered"], 3)
        release = dict(**api.CTX, first=today - 14 * api.DAY, closed_through=today - api.DAY)
        with patch("v6_context.enabled", return_value=True), patch("v6_store.connect"), \
                patch("v6_context.current", return_value=release), patch.dict(os.environ, RUIYI_V6_PC_FAST="1"), \
                patch("v5_workspace.datetime") as clock:
            clock.now.side_effect = lambda tz: now.astimezone(tz)
            html = v5_workspace.workbench().body.decode("utf8")
        assets = {v6_pc_assets.PREFIX + name: data.decode("utf8") for name, data in v6_pc_assets._ASSETS.items()
                  if v6_pc_assets.PREFIX + name in html}
        data = json.dumps(dict(html=html, assets=assets, state=state), ensure_ascii=False)
        run = subprocess.run([NODE, "-e", BROWSER], input=data, cwd=pulse.ASSETS.parents[1], encoding="utf8",
                             capture_output=True, timeout=35)
        if run.returncode == 77:
            self.skipTest("Requires local Chromium")
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)


BROWSER = r"""
const {chromium}=require('playwright'), fs=require('fs'), assert=require('node:assert/strict');
const {html,assets,state}=JSON.parse(fs.readFileSync(0,'utf8'));
const domain='https://offline.invalid', errors=[], reads=[];
const {store_id,stage,release_id,day}=state, pin={store_id,stage,release_id};
async function serve(route){
 const req=route.request(),url=new URL(req.url()),p=url.pathname;
 if(url.origin!==domain||req.method()!=='GET'){errors.push(p);return route.abort();}
 if(p==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
 if(assets[p])return route.fulfill({body:assets[p],contentType:p.endsWith('.js')?'text/javascript':'text/css'});
 if(/^\/v5-assets\/workbench-\w+\.css$/.test(p))
   return route.fulfill({body:fs.readFileSync('static/v5-vendor/workbench.css'),contentType:'text/css'});
 const json=data=>route.fulfill({json:data});
 if(p==='/api/v1/auth/me')return json({data:{user:{role:'admin'}}});
 if(p==='/api/v1/stores')return json({data:{stores:[{...pin,categories:[],operating_window:{end_date:day}}]}});
 if(p==='/api/v2/ads/capture-status'){reads.push(Object.fromEntries(url.searchParams));return json(state);}
 return json({...pin,status:'unavailable',data:{}});
}
(async()=>{
 let browser;
 try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
   args:['--disable-background-networking']});}
 catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
 try{
   const ctx=await browser.newContext({offline:true,serviceWorkers:'block',locale:'zh-CN',timezoneId:'Asia/Shanghai',
     viewport:{width:1280,height:880}});
   await ctx.route('**/*',serve);
   const page=await ctx.newPage();
   page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(4000);
   await page.goto(domain+'/workbench?view=ad-timeline&panel=execution&preset=7d');
   const item=name=>page.locator('[data-pulse="'+name+'"]');
   await item('hour-gap').waitFor();
   assert.equal(await item('hour-gap').innerText(),'今日缺 13 小时快照');
   assert.equal(await item('hours').isVisible(),false);
   const detail=item('details').locator('summary');
   await detail.press('Enter');
   await item('hours').waitFor();
   assert.equal(await item('hour-day').count(),3);
   assert.match(await item('hour-day').first().innerText(),/已覆盖 3 \/ 16 小时[\s\S]*03:00–16:00/);
   assert.equal(await item('worker').isVisible(),true);
   assert.equal(await item('request').isVisible(),true);
   assert.deepEqual(reads,[{store_id,release_id:String(release_id)}]);
   for(const width of [1280,1540]){
     await page.setViewportSize({width,height:900});
     assert.ok(await item('root').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
   }
   await detail.click();
   assert.equal(await item('hours').isVisible(),false);
   assert.equal(reads.length,1);assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
"""
