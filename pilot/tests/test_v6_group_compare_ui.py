"""Offline, real browser coverage for the two SP whole-group attribution modes."""
import csv
from datetime import date, datetime, timedelta
from decimal import Decimal
import io
import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from v6_compare_totals import summarize
from v6_data_routes import public
from v6_metrics import PT


ROOT=Path(__file__).resolve().parents[1]/"static"/"v6"
FIRST=date(2026,12,14)
LAST=FIRST+timedelta(days=7)
STAMP=datetime(2026,12,21,12,tzinfo=PT)
TARGET=datetime(2026,12,21,9,tzinfo=PT)
FIELDS=("impressions","clicks","cost","orders","units","sales")


def fixture(window=None):
    info=dict(store_id="GOTONOVO-US",release_id=1000000032,stage="preview",currency="USD",
              timezone=PT.key,ad_type="SP",start_date=FIRST,end_date=LAST,
              campaign_id="9012345678901234567",group_id="102030405060708090",
              published_at=STAMP,evidence_id="a"*64,targeted_as_of="2026-12-21T20:00:00.000000+00:00")
    def receipt(status,cost="1.1234",clicks=1):
        if status in ("missing","unavailable","unlinked"):
            return dict(status=status,rows=None,received_at=None,source=None,values=None)
        n=int(status in ("ready","intraday"))
        metrics=dict(zip(FIELDS,(20,clicks,Decimal(cost),1,1,Decimal("8.02")))) if n else None
        return dict(status=status,rows=n,received_at=TARGET,source="openapi",values=metrics)
    rows=[]
    for i,status in enumerate(("ready","empty","no_record","missing","unavailable","ready","unlinked","intraday")):
        product=receipt(status if status in ("intraday","unlinked") else "ready")
        if i==1:
            product["values"].update(cost=Decimal("1024.012"),clicks=30)
        if i==2:
            product["values"].update(cost=Decimal("0.0008"),clicks=0)
        if i==3:
            product["values"].update(cost=Decimal("16.28"),clicks=11)
        if i==4:
            product["values"].update(cost=None,clicks=2)
        if i==7:
            product["values"].update(cost=Decimal("818.88"),clicks=222)
        terms=receipt(status,cost="1.1233")
        if i==5:
            terms["values"]["cost"]=None
        rows.append(dict(day=FIRST+timedelta(days=i),linked=i!=6,shared=i==1,product=product,terms=terms))
    report=dict(info,days=[dict(day=r["day"],product_matched=r["linked"]) for r in rows])
    comparison=summarize(dict(campaign_id=info["campaign_id"],group_id=info["group_id"],
                              basis="whole_group",days=rows),info)
    if window is not None:
        comparison.update(window=window,attribution="openapi_window")
    else:
        report.update(attribution="provider_default")
        for meta,r in zip(report["days"],rows):
            term=r["terms"]
            meta.update(rows=term["rows"],term_provider=term["source"],received_at=term["received_at"],
                        status=term["status"],product_source=r["product"]["source"],
                        product_observed_at=r["product"]["received_at"])
    return public(dict(data=report,d=comparison))


SETUP=r"""o=>{
  window.n=0;
  const root=document.querySelector('main');
  window.mount=(input,windowDays,delay=false)=>{
    const box=window.PilotGroupCompare.create({
      data:input.data,windowDays,current:()=>true,
      request:async()=>{
        n++;
        if(delay)await new Promise(resolve=>{window.proceed=resolve;});
        return structuredClone(input.d);
      },
      attribution:()=>{throw Error('unexpected attribution');}
    });
    root.replaceChildren(box);window.box=box;
  };
}"""


@unittest.skipIf(sync_playwright is None,"requires local Playwright")
class ComparisonUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw=sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        try:
            cls.browser=pw.chromium.launch(headless=True,
                    executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                raise unittest.SkipTest("requires installed Chromium")
            raise
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.faults=[]
        context=self.browser.new_context(offline=True,service_workers="block",timezone_id="Asia/Shanghai",
                                         viewport=dict(width=1366,height=768))
        self.addCleanup(context.close)
        context.route("**/*",lambda route:(self.faults.append("unexpected network"),route.abort()))
        self.p=p=context.new_page()
        p.on("pageerror",lambda error:self.faults.append(str(error)))
        p.set_default_timeout(2500)
        p.set_content('<main class="trp" style="margin-left:265px;width:900px"></main>')
        for f in ("term-report.css","group-compare.css"):
            p.add_style_tag(path=ROOT/f)
        p.add_script_tag(path=ROOT/"group-compare.js")
        p.evaluate(SETUP)

    def tearDown(self):
        self.assertEqual(self.faults,[])

    def at(self,key):
        return self.p.locator('[data-cmp="'+key+'"]')

    def mount(self,window=None,data=None,expected=True,delay=False):
        if data is None:data=fixture(window)
        self.p.evaluate("([input,n,delay])=>mount(input,n??undefined,delay)",[data,window,delay])
        self.at("open").click()
        if delay:self.p.wait_for_function("typeof window.proceed==='function'")
        else:self.at("summary" if expected else "error").wait_for()

    def test_known_product_gaps_do_not_change_comparable_totals_or_invent_zero(self):
        self.mount(7)
        self.assertIn("OpenAPI 7 天归因",self.at("open").inner_text())
        self.assertIn("整组",self.at("open").inner_text())
        self.assertEqual(self.at("attribution").count(),0)
        self.assertIn("可比 1 / 8 天",self.at("summary").inner_text())
        self.assertIn("$0.0001",self.at("summary").inner_text())
        known=self.at("known-outside").inner_text()
        for label in ("原词缺口 4 天","43","$1,040.2928","已知 3 天","OpenAPI","共享组",
                      "原词空回执 1 天","本组无匹配 1 天","缺原词回执 1 天","原词待核实 1 天"):
            self.assertIn(label,known)
        self.assertNotIn("818.88",known)
        self.assertNotIn("222",known)
        for k,count,text in (("report_empty",1,"源报表为空"),("no_record",1,"本组无匹配"),
                            ("receipt",2,"缺回执"),("metric",1,"指标未返回"),("intraday",1,"盘中"),
                            ("missing",5,"本组无匹配"),("unlinked",1,"未核关联"),("shared",1,"共享组")):
            self.at("filter").select_option(k)
            self.assertEqual(self.at("rows").locator("tr").count(),count)
            self.assertIn(text,self.at("rows").inner_text())
            self.assertEqual(self.at("rows").locator("tr td:nth-child(4) strong").first.inner_text(),"—")
        self.assertEqual(self.p.evaluate("n"),1)
        self.assertTrue(self.p.locator("main").evaluate("n=>n.scrollWidth<=n.clientWidth"))

    def test_default_label_and_window_filter_exports_include_basis_and_scope(self):
        for window in (None,1,7,14,30):
            self.mount(window)
            label=f"OpenAPI {window} 天归因" if window else "领星默认归因"
            self.assertIn(label,self.at("open").inner_text())
            self.at("filter").select_option("report_empty")
            with self.p.expect_download() as dl:
                self.at("export").click()
            export=dl.value
            self.assertIn(label,export.suggested_filename)
            rows=list(csv.DictReader(io.StringIO(export.path().read_text("utf-8-sig"))))
            self.assertEqual(len(rows),1)
            row=rows[0]
            self.assertEqual(row["归因口径"],label)
            self.assertIn("广告组",row["统计范围"])
            self.assertEqual(row["整组推广商品"],"1024.012")
            self.assertEqual(row["组内全部原词"],"")
            self.assertEqual(row["差额（推广商品减原词）"],"")
            self.assertEqual(row["对照状态"],"源报表为空")
            self.assertEqual(row["整组推广商品来源"],"OpenAPI")
            self.assertEqual(row["组内全部原词来源"],"OpenAPI")

    def test_reject_cross_scope_cutoff_and_attribution_without_loading_mcp_splits(self):
        for key,value in (("window",1),("window","7"),("attribution","provider_default"),
                           ("release_id",1),("evidence_id","f"*64)):
            data=fixture(7);data["d"][key]=value
            self.mount(7,data,False)
            self.assertEqual(self.at("export").count(),0)
        for window in (None,7):
            for field in ("product","terms"):
                data=fixture(window)
                data["d"]["days"][0][field]["received_at"]="2026-12-22T13:00:00-08:00"
                self.mount(window,data,False)
        for source in ("account","group"):
            data=fixture(7)
            data["d"]["days"][0]["product"]["source"]=source
            self.mount(7,data,False)
        self.mount(None,fixture(7),False)
        self.mount(3,fixture(3),False)
        data=fixture(7)
        data["d"]["days"][0]["terms"].update(status="intraday",received_at="2026-12-14T12:00:00-08:00")
        self.mount(7,data,False)

    def test_draft_hides_old_exports_and_late_response_never_replaces_current_data(self):
        self.mount(7,delay=True)
        self.p.evaluate("()=>{box.setDraftPending(true);box.setDraftPending(false);proceed()}")
        self.assertEqual(self.at("summary").count(),0)
        self.mount(14)
        self.p.evaluate("()=>box.setDraftPending(true)")
        self.assertFalse(self.at("export").is_visible())
        self.p.evaluate("()=>box.setDraftPending(false)")
        self.at("open").click()
        self.assertIn("OpenAPI 14 天归因",self.at("open").inner_text())
        self.assertEqual(self.p.evaluate("n"),2)
