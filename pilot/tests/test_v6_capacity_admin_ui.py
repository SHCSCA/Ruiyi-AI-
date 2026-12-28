"""Capacity belongs to the current test database, not a product release or date filter."""
from pathlib import Path
from datetime import datetime
import json
import os
import shutil
import subprocess
import unittest
from unittest.mock import MagicMock, patch

import test_v6_window_checks_ui as windows


CASE = r"""
let role='admin',page='sync',reply,success=true;
const mib=1048576;
const info=(bytes=12000*mib)=>{
 const guard=n=>{
   const remaining=n*mib-bytes;
   return {limit_mib:n,remaining_bytes:remaining,state:remaining<=0?'blocked':remaining<=1024*mib?'near':'ok'};
 };
 return {store_id:'TEST-US',timezone:'America/Los_Angeles',observed_at:'2026-12-14T22:32:10-08:00',
   verified_at:'2026-12-14T21:32:10-08:00',product_source:'snapshot',terms_source:'snapshot',
   database_bytes:bytes,product:guard(13000),terms:guard(12950),
   disk:{total_bytes:80000*mib,free_bytes:12500*mib,reserve_mib:4500,remaining_bytes:8000*mib,state:'ok'}};
};
const liveContext=()=>({...context(),role,view:page});
window.PilotV5.releaseContext=liveContext;
const render=()=>window.PilotV6Sync.load(liveContext());
const initial=fetch, capacityCalls=[];
fetch=async(url,opt)=>{
 if(url.pathname!=='/api/v2/sync/capacity')return initial(url,opt);
 capacityCalls.push([url,opt]);
 assert.equal(opt.method,'GET');
 assert.equal(opt.cache,'no-store');
 assert.equal(url.search,'?store_id=TEST-US');
 return {ok:success,status:success?200:403,json:async()=>await reply};
};
const opens=()=>click('capacity'),reload=()=>click('capacity-refresh');
const hasEntry=()=>html().includes('data-ry="capacity"');
const text=()=>dialog.innerHTML;
reply=info();
"""


@unittest.skipUnless(shutil.which('node'), 'Requires Node.js for PC frontend checks')
class CapacityAdmin(unittest.TestCase):
    run_js = windows.WindowChecks.run_js

    def test_limited_to_admin_with_no_initial_read_or_version_argument(self):
        self.run_js(CASE + r"""
for (role of ['viewer','operator',null]){
  await render();assert.ok(!hasEntry());await opens();assert.equal(capacityCalls.length,0);
}
role='admin';page='overview';await render();await opens();assert.equal(capacityCalls.length,0);
page='sync';await render();assert.ok(hasEntry());assert.equal(capacityCalls.length,0);
await opens();assert.equal(capacityCalls.length,1);
assert.match(text(),/2026-12-14 22:32:10 美西/);
assert.match(text(),/2026-12-14 21:32:10 美西/);
assert.match(text(),/当前全库读数/);
assert.doesNotMatch(text(),/版本 #304/);
assert.match(text(),/12,000 MiB/);assert.match(text(),/12.21 GiB/);
assert.match(text(),/剩余 1,000 MiB/);assert.match(text(),/剩余 950 MiB/);
assert.match(text(),/采集暂停线 13,000 MiB/);assert.match(text(),/采集暂停线 12,950 MiB/);
assert.doesNotMatch(text(),/全库上限|余量充足/);
assert.match(text(),/采集器预留 4,500 MiB/);
assert.match(text(),/采集暂停线 13,000 MiB − 已用 12,000 MiB/);
assert.match(text(),/可用 12,500 MiB − 采集器预留 4,500 MiB/);
assert.match(text(),/暂停线由采集程序设置/);
assert.match(text(),/余量不能相加/);
assert.match(text(),/剩余 8,000 MiB/);
assert.match(text(),/data-capacity-status="near"/);
assert.match(text(),/接近保护线/);
assert.equal((text().match(/<progress /g)||[]).length,3);
await click('close');assert.equal(dialog.open,false);assert.equal(text(),'');
""")

    def test_exact_boundaries_partial_mib_and_disk_reserve(self):
        self.run_js(CASE + r"""
await render();
reply=info(12950*mib);await opens();
assert.match(text(),/data-capacity-status="blocked"/);
assert.match(text(),/剩余 0 MiB/);
assert.match(text(),/搜索词、SP 商品与品牌日报 · 达到保护线/);
assert.doesNotMatch(text(),/已停止|已停采/);
reply=info(13000*mib-1);await reload();assert.match(text(),/剩余 不足 1 MiB/);
reply=info(13000*mib+1);await reload();assert.match(text(),/超出 不足 1 MiB/);
reply=info(10000*mib);reply.disk.free_bytes=4500*mib;
reply.disk.remaining_bytes=0;reply.disk.state='near';
await reload();assert.match(text(),/数据盘 · 接近保护线/);assert.doesNotMatch(text(),/数据盘 · 低于预留量/);
reply.disk.free_bytes--;reply.disk.remaining_bytes--;reply.disk.state='blocked';
await reload();assert.match(text(),/数据盘 · 低于预留量/);
assert.match(text(),/低于预留 不足 1 MiB/);
reply=info(10000*mib);await reload();assert.match(text(),/data-capacity-status="ok"/);
""")

    def test_unknown_config_missing_measurement_and_stale_snapshot(self):
        self.run_js(CASE + r"""
await render();
reply=info(10000*mib);
reply.disk={total_bytes:null,free_bytes:null,reserve_mib:null,remaining_bytes:null,state:'unknown'};
reply.product_source='unknown';
reply.product={limit_mib:null,remaining_bytes:null,state:'unknown'};
await opens();assert.match(text(),/未取得磁盘读数/);assert.match(text(),/设置待确认/);
assert.doesNotMatch(text(),/剩余 0 MiB|>0 GiB|13,000 MiB/);
reply=info(10000*mib);
reply.verified_at='2026-12-13T22:32:10-08:00';
await reload();assert.doesNotMatch(text(),/阈值需复核/);
reply.verified_at='2026-12-13T22:32:09-08:00';
await reload();assert.match(text(),/阈值需复核/);assert.match(text(),/10,000 MiB/);
assert.match(text(),/12.21 GiB/);
reply=info(10000*mib);reply.product_source='runtime';reply.terms_source='unknown';reply.verified_at=null;
await reload();assert.match(text(),/运行设置/);assert.match(text(),/设置待确认/);
assert.doesNotMatch(text(),/12,950 MiB/);
reply=info(10000*mib);reply.terms.remaining_bytes=0;
await reload();assert.match(text(),/余量未核实/);assert.doesNotMatch(text(),/剩余 0 MiB/);
""")

    def test_stale_threshold_takes_precedence_over_suggesting_a_confirmed_pause(self):
        self.run_js(CASE + r"""
live=snapshots(405,{server_time:'2026-11-04T09:15:12-08:00',latest_task:{status:'checked'}});
await render();assert.equal(capacityCalls.length,0);
assert.match(html(),/距查询 3 小时 15 分钟.*今日最近商品任务 · 已核批次/);
reply=info(12950*mib);reply.verified_at='2026-12-13T22:32:09-08:00';
await opens();
assert.match(text(),/<strong>阈值需复核<\/strong>/);
assert.match(text(),/按登记值估算.*搜索词、SP 商品与品牌日报 · 达到保护线/);
assert.match(text(),/容量读数无法确认任务是否暂停/);
assert.doesNotMatch(text(),/已停采|对应采集暂停|已触及采集保护线/);
assert.doesNotMatch(html(),/MiB|GiB|已停采|达到保护线/);
role='operator';await render();assert.equal(text(),'');
assert.doesNotMatch(html(),/容量|MiB|GiB|保护线/);assert.equal(capacityCalls.length,1);
""")

    def test_no_stale_numbers_or_error_diagnostics_after_failure(self):
        self.run_js(CASE + r"""
await render();await opens();
for(const extra of [{store_id:'wrong'},{database_bytes:null},{database_bytes:0},
 {observed_at:'2026-12-14T22:32:10-07:00'},{timezone:'UTC'},{observed_at:'<script>'}]){
 reply={...info(),...extra};await reload();
 assert.match(text(),/容量未能核实/);assert.doesNotMatch(text(),/12,000 MiB|<script>|>0 MiB/);
}
success=false;reply={detail:'DO_NOT_SHOW server diagnostics'};await reload();
assert.doesNotMatch(text(),/DO_NOT_SHOW/);assert.match(text(),/重新读取/);
success=true;reply=info();await reload();
assert.match(text(),/12,000 MiB/);
""")

    def test_close_and_role_change_abort_pending_reads(self):
        self.run_js(CASE + r"""
await render();
let done;
reply=new Promise(resolve=>{done=resolve;});
const read=opens();await reload();assert.equal(capacityCalls.length,1);
await click('close');assert.ok(capacityCalls.at(-1)[1].signal.aborted);done(info());await read;
assert.equal(dialog.open,false);assert.equal(text(),'');
reply=new Promise(resolve=>{done=resolve;});
const old=opens();
role='viewer';await render();assert.ok(!hasEntry());assert.ok(capacityCalls.at(-1)[1].signal.aborted);
done(info());await old;assert.equal(dialog.open,false);assert.equal(text(),'');
""")

    def test_offline_pc_template_with_serialized_database_and_disk_observations(self):
        node = shutil.which("node")
        if subprocess.run([node, "-e", "require('playwright')"], capture_output=True,
                          timeout=10).returncode:
            self.skipTest("Requires local Playwright")
        import v5_workspace
        import v6_capacity
        from v6_data_routes import public

        day = datetime.fromisoformat('2026-12-14T22:08:00-08:00')
        release = dict(first=day.date().replace(year=2025), closed_through=day.date().replace(day=13),
                       stage="preview", release_id=79)
        with patch("v6_context.enabled", return_value=True), patch("v6_store.connect"), \
                patch("v6_context.current", return_value=release), \
                patch.dict(os.environ, RUIYI_V6_PC_FAST="0"):
            html = v5_workspace.workbench().body.decode("utf8")
        stub = MagicMock()
        stub.execute.return_value.fetchone.side_effect = [(day, 12033*1024**2, day), (True,)]
        config = dict(verified_at=datetime.fromisoformat('2026-12-14T20:00:00-08:00'),
                      sampler_name='ruiyi-pg-live40',
                      terms_limit_mib=12950, product_limit_mib=13000, backend_pid=1, reserve_mib=4500)
        with patch.object(v6_capacity, "_settings", return_value=config), \
                patch.object(v6_capacity, "_disk", return_value=(80000*1024**2, 12738*1024**2)):
            data = public(v6_capacity._measure(stub, "TEST-US", True))
        test = subprocess.run([node, "-e", RENDER], cwd=Path(__file__).resolve().parents[1],
                              input=json.dumps([html,data]), encoding="utf8", timeout=40, capture_output=True)
        if test.returncode == 77:
            self.skipTest("Requires local Chromium headless shell")
        self.assertEqual(test.returncode, 0, test.stderr + test.stdout)


RENDER = r"""
const fs=require('node:fs'),assert=require('node:assert/strict'),{chromium}=require('playwright');
const [html,report]=JSON.parse(fs.readFileSync(0,'utf8'));
const domain='https://offline.invalid',requests=[],errors=[];
const pin={release_id:79,store_id:'TEST-US',stage:'preview'};
const start='2025-12-14',end='2026-12-14',stamp='2026-12-14T22:08:00-08:00';
const snapshot={...pin,server_today:end,received_at:stamp,server_time:stamp,published_at:stamp,last_closed:'2026-12-13',
   start_date:start,end_date:end,intraday:true,audit_history:[],rows:1660,closed_coverage:{days:365,native:365,matched:363}};
let role='admin',fail=false;
async function respond(route){
 const req=route.request(),u=new URL(req.url()),p=u.pathname;
 if(u.origin!==domain)return route.abort();
 if(p==='/workbench')return route.fulfill({body:html,contentType:'text/html'});
 if(/^\/v6-assets\/[\w.-]+\.(js|css)$/.test(p)||/^\/v5-(shell|workbench)\.js$/.test(p)||
    /^\/v5-assets\/workbench-[a-z0-9]+\.css$/.test(p)){
   const file=p.startsWith('/v5-assets')?'v5-vendor/workbench.css':p.slice(1).replace('v6-assets','v6');
   return route.fulfill({body:fs.readFileSync('static/'+file),contentType:p.endsWith('css')?'text/css':'text/javascript'});
 }
 const json=body=>route.fulfill({json:body});
 if(p==='/api/v1/auth/me')return json({data:{user:{role,username:'ui-demo'}}});
 if(p==='/api/v1/stores')return json({data:{stores:[{...pin,categories:[],operating_window:{start_date:start,end_date:end}}]}});
 if(p==='/api/v1/user/preferences/columns')return json({data:{revision:1,columns:['sales']}});
 if(p==='/api/v2/sync')return json(snapshot);
 if(p==='/api/v2/audit/checks')return json({...pin,page:1,page_size:25,items:[],total:0});
 if(p==='/api/v2/sync/capacity'){
   requests.push([req.method(),u.search]);
   if(fail)return route.fulfill({status:503,json:{detail:'server_details_not_for_display'}});
   return json(report);
 }
 return json({data:{}});
}
(async()=>{
 let browser;
 try{browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
   args:['--disable-background-networking']});}
 catch(e){if(e.message.includes("Executable doesn't exist"))return process.exit(77);throw e;}
 try{
   const p=await browser.newPage({offline:true,locale:'zh-CN',viewport:{width:1280,height:880}});
   p.setDefaultTimeout(3500);
   p.on('pageerror',error=>errors.push(error.message));
   await p.route('**/*',respond);
   const open=()=>p.goto(domain+'/workbench?view=sync&preset=7d');
   const trigger=p.locator('[data-ry=capacity]'),result=p.locator('dialog[open]');
   const wait=()=>result.locator('[data-capacity-status=near]').waitFor();
   await open();await trigger.waitFor();
   assert.equal(requests.length,0);
   await trigger.click();await wait();
   assert.match(await result.innerText(),/12,033 MiB/);
   assert.match(await result.innerText(),/剩余 967 MiB/);
   assert.match(await result.innerText(),/剩余 917 MiB/);
   assert.match(await result.innerText(),/剩余 8,238 MiB/);
   assert.match(await result.innerText(),/2026-12-14 22:08:00 美西/);
   assert.equal(await result.evaluate(d=>d.scrollWidth-d.clientWidth),0);
   if(process.env.RUIYI_CAPACITY_TEST_SNAPSHOT)await p.screenshot({path:process.env.RUIYI_CAPACITY_TEST_SNAPSHOT});
   fail=true;
   await result.locator('[data-ry=capacity-refresh]').click();
   await result.locator('[role=alert]').waitFor();
   assert.doesNotMatch(await result.innerText(),/server_details_not_for_display|12,033/);
   fail=false;await result.locator('[data-ry=capacity-refresh]').click();await wait();
   await p.keyboard.press('Escape');await result.waitFor({state:'hidden'});
   await p.locator('.ry-capacity').waitFor({state:'detached'});
   assert.deepEqual(requests,Array(3).fill(['GET','?store_id=TEST-US']));
   role='viewer';await open();await p.locator('.ry-stats').waitFor();
   assert.equal(await trigger.count(),0);
   assert.equal(requests.length,3);
   assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
"""
