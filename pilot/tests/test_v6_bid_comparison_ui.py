"""Isolated PC checks of observed web/history bid pairs; no server or SDK."""
import csv
from copy import deepcopy
import io
import unittest

import test_v6_timing_roster_ui as ui


CAMPAIGN = "9200000000000000001"
GROUP = "9300000000000000002"
KEYWORD = "9100000000000000001"
TARGET = "9100000000000000002"
OLD, TODAY = "2026-11-01", "2026-11-02"
PUBLISHED = TODAY+"T12:00:00-08:00"
WEB, HISTORY = "网页操作", "历史记录"
EXTRA_SOURCES = ("关键词抢位", "自动规则", "定时任务", "新版定时任务", "递增预算", "自定义设置")
WEB_KEY, HIST_KEY, WEB_TARGET, HIST_TARGET = (k*64 for k in "abcd")


def event(key, source, stamp, obj, before, after, row):
    return dict(event_id=key,day=stamp[:10],local_time=stamp[:19].replace("T"," "),
                occurred_at=stamp,time_ambiguous=False,received_at=PUBLISHED,
                page=1,row=row,ad_type="SP",campaign_id=CAMPAIGN,group_id=GROUP,
                campaign_name="卫浴",group_name="哑黑",object_id=obj,
                target_label="组合龙头" if obj==KEYWORD else "商品定向集合",match_type=None,
                success=None,action_types=["BID_CHANGE"],log_note=None,source_change="update",
                source=source,object_type="keyword" if obj==KEYWORD else "product_target",
                kind="bid",before=before,after=after,before_basis=None,after_basis=None,changed=None)


def sample():
    # Build raw UI inputs independently: changes to backend pairing must not
    # shadow a regression in the browser's own verification or filtering.
    amounts=[
        event(HIST_TARGET,HISTORY,TODAY+"T09:01:13-08:00",TARGET,None,"1.255",4),
        event(WEB_TARGET,WEB,TODAY+"T09:01:11-08:00",TARGET,None,"1.255",3),
        event(HIST_KEY,HISTORY,OLD+"T14:22:32-08:00",KEYWORD,"0.6500","0.75",2),
        event(WEB_KEY,WEB,OLD+"T14:22:31-08:00",KEYWORD,"0.65","0.7500",1)]
    pairs=[
        dict(web_id=WEB_TARGET,history_id=HIST_TARGET,gap_seconds=2,before_state="missing"),
        dict(web_id=WEB_KEY,history_id=HIST_KEY,gap_seconds=1,before_state="matched")]
    common=dict(days=[OLD,TODAY],intraday_days=[TODAY],observed_at=PUBLISHED,
                receipts=[dict(day=day,received_at=PUBLISHED,intraday=day==TODAY,
                               basis="daily",empty=False) for day in (OLD,TODAY)],truncated=False)
    return dict(store_id="GOTONOVO-US",stage="preview",release_id=1000000012,
                timezone="America/Los_Angeles",ad_type="SP",source="lingxing-openapi",
                campaign_id=CAMPAIGN,group_id=GROUP,campaign_access=True,independent_snapshot=True,
                historical_metrics=False,published_at=PUBLISHED,after_release=False,
                start_date=OLD,end_date=TODAY,first_day=OLD,last_day=TODAY,status="ready",
                unique_events=4,items=amounts,total=4,operations=dict(**deepcopy(common),items=[],total=0),
                bid_comparisons=pairs,**common)


RENDER = r"""n=>{
  const fields=['store_id','stage','release_id','timezone','ad_type','campaign_id',
    'group_id','campaign_access','published_at','start_date','end_date'];
  const envelope=Object.fromEntries(fields.map(k=>[k,n[k]]));
  Object.assign(envelope,{source:'lingxing-mcp',independent_snapshot:true,historical_metrics:false,
    items:[],total:0,truncated:false,status:'unavailable',reason:'missing_execution_receipts',
    native_operations:n});
  const panel=document.createElement('div');panel.textContent='Independent panel';
  window.live=true;
  document.querySelector('main').replaceChildren(
    window.PilotNativeOperations.render(envelope,panel,()=>window.live));
}"""


@unittest.skipIf(ui.sync_playwright is None, "requires local Chromium")
class BidComparisonUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ui.TimingRoster.setUpClass.__func__(cls)

    tearDown = ui.TimingRoster.tearDown

    def setUp(self):
        self.p=p=self.browser.new_page(locale="zh-CN",timezone_id="Asia/Shanghai",
              viewport={"width":1366,"height":820},service_workers="block")
        self.addCleanup(p.close)
        self.errors=[]
        p.set_default_timeout(3000)
        p.on("pageerror",lambda e:self.errors.append(str(e)))
        p.route("**/*",lambda route:(self.errors.append("unexpected network request"),route.abort()))
        p.set_content('<main class="exe" style="width:920px"></main>')
        p.add_style_tag(path=ui.STATIC/"execution.css")
        p.add_script_tag(path=ui.STATIC/"native-operations.js")
        self.events=self.at("event")
        self.summary=self.at("summary")
        self.button=self.summary.locator('[data-native-op=compare-bids]')
        self.panel=self.at("bid-comparisons")
        self.pairs=self.at("bid-pair")
        self.export=self.at("export-bids")
        self.warning=self.at("bid-comparison-error")

    def at(self,key):
        return self.p.locator(f'[data-native-op="{key}"]')

    def show(self,data=None):
        self.p.evaluate(RENDER,sample() if data is None else data)
        self.assertEqual(self.at("error").count(),0,"the base event ledger must remain valid")

    def ids(self):
        return self.events.evaluate_all("rows=>rows.map(e=>e.dataset.eventId)")

    def expand(self):
        self.assertTrue(self.button.is_visible())
        if not self.panel.is_visible():
            self.button.click()
        self.assertTrue(self.panel.is_visible())

    def download(self):
        with self.p.expect_download() as result:
            self.export.click()
        file=result.value
        self.assertIsNone(file.failure())
        table=list(csv.reader(io.StringIO(file.path().read_text('utf-8-sig'))))
        self.columns=table[0]
        self.assertTrue(all(len(row)==len(table[0]) for row in table))
        return table[1:]

    def test_pairs_keep_all_four_receipts_and_do_not_count_as_two_changes(self):
        self.show()
        raw=[HIST_TARGET, WEB_TARGET, HIST_KEY, WEB_KEY]
        self.assertEqual(self.ids(),raw)
        initial=self.summary.inner_text()
        self.assertIn("4 条操作",initial)
        self.assertFalse(self.warning.count())
        self.assertFalse(self.panel.is_visible())
        self.expand()
        self.assertEqual(self.pairs.count(),2)
        self.assertEqual(self.ids(),raw)
        text=self.panel.inner_text()
        for value in ("09:01:11","09:01:13","14:22:31","14:22:32","0.65","0.75","1.255"):
            self.assertIn(value,text)
        self.assertNotRegex(text,"执行成功|NaN|undefined|null")
        for width in (760,920,1080):
            self.p.locator("main").evaluate("(el,w)=>el.style.width=w+'px'",width)
            self.assertTrue(self.panel.evaluate("n=>n.scrollWidth<=n.clientWidth+1"),width)
        self.button.click()
        self.assertFalse(self.panel.is_visible())
        self.assertEqual(self.ids(),raw)
        self.assertIn("4 条操作",self.summary.inner_text())

    def test_missing_or_empty_metadata_keeps_unpaired_originals(self):
        for empty in (False,True):
            n=sample()
            if empty:
                n["bid_comparisons"]=[]
            else:
                del n["bid_comparisons"]
            self.show(n)
            self.assertEqual(self.events.count(),4)
            self.assertFalse(self.button.count())
            self.assertFalse(self.panel.count())
            self.assertFalse(self.warning.count())
            self.assertFalse(self.export.count())

    def test_source_filter_closes_pairs_and_old_download_loses_access(self):
        self.show()
        self.expand()
        self.export.evaluate("""node=>{
          window.oldDownload=node;window.files=0;
          URL.createObjectURL=()=>{files++;return 'blob:invalid'};
        }""")
        for label,visible,hidden in ((WEB,[WEB_TARGET,WEB_KEY],["09:01:13","14:22:32"]),
                                     (HISTORY,[HIST_TARGET,HIST_KEY],["09:01:11","14:22:31"])):
            self.at("source").select_option(label)
            self.assertEqual(self.ids(),visible)
            self.assertFalse(self.button.count())
            self.assertFalse(self.pairs.count())
            self.assertFalse(self.export.count())
            self.assertFalse(self.warning.count())
            for clock in hidden:
                self.assertNotIn(clock,self.at("results").text_content())
            self.p.evaluate("oldDownload.click()")
            self.assertEqual(self.p.evaluate("files"),0)
        self.at("reset").click()
        self.expand()
        self.export.evaluate("node=>{window.live=false;node.click()}")
        self.assertEqual(self.p.evaluate("files"),0)

    def test_new_module_filters_preserve_original_counts_and_unknown_result(self):
        n=sample()
        expected={WEB:[WEB_TARGET, WEB_KEY],HISTORY:[HIST_TARGET,HIST_KEY]}
        for i,label in enumerate((*EXTRA_SOURCES,"分时策略","其他来源"),10):
            key=f"{i:064x}"
            row=event(key,label,TODAY+f"T08:{i}:02-08:00",KEYWORD,"0.61","0.64",i)
            if label=="分时策略":
                row["action_types"]=["DAYPART_BID"]
            elif label=="递增预算":
                row.update(kind="budget",object_id=CAMPAIGN,group_id=None,group_name=None,
                           object_type="campaign",action_types=["BUDGET_CHANGE"],target_label="卫浴")
            elif label=="其他来源":
                row.update(function_name="PRIVATE_MODULE_01",module_name="PRIVATE_MODULE_02")
            n["items"].append(row)
            expected[label]=[key]
        n.update(total=len(n["items"]),unique_events=len(n["items"]))
        self.show(n)
        self.assertEqual(self.events.count(),12)
        self.assertIn("12 条操作",self.summary.inner_text())
        self.assertIn("其中分时 1 条",self.summary.inner_text())
        self.assertCountEqual(self.at("source").locator("option").evaluate_all(
            "a=>a.map(e=>e.value)"),["",*expected])
        self.expand()
        self.assertEqual(self.pairs.count(),2)
        for label,wanted in expected.items():
            with self.subTest(source=label):
                self.at("source").select_option(label)
                self.assertEqual(self.ids(),wanted)
                self.assertIn(f"{len(wanted)} 条操作",self.summary.inner_text())
                self.assertIn("其中分时 "+("1" if label=="分时策略" else "0")+" 条",
                              self.summary.inner_text())
                for event_row in self.events.all():
                    self.assertEqual(event_row.locator(".exe-action .lsh-sub").inner_text(),label)
                    self.assertIn("结果未知",event_row.inner_text())
                self.assertFalse(self.button.count())
                self.assertFalse(self.warning.count())
                self.assertNotIn("PRIVATE_MODULE",self.p.content())
        self.at("reset").click()
        self.assertEqual(self.events.count(),12)
        self.expand()
        self.assertEqual(self.pairs.count(),2)

    def test_sixty_position_adjustments_are_not_lost_across_pages(self):
        n=sample()
        rows=[event(f"{i+100:064x}",EXTRA_SOURCES[0],TODAY+f"T06:30:{i:02d}-08:00",
                    KEYWORD,"0.40","0.50",i+5) for i in range(60)]
        n["items"].extend(rows)
        n.update(total=64,unique_events=64)
        self.show(n)
        self.assertIn("64 条操作",self.summary.inner_text())
        self.at("source").select_option(EXTRA_SOURCES[0])
        seen=[]
        for i,size in enumerate((25,25,10)):
            if i:
                self.at("next").click()
            self.assertEqual(self.events.count(),size)
            self.assertIn("60 条操作",self.summary.inner_text())
            self.assertIn("其中分时 0 条",self.summary.inner_text())
            self.assertEqual(self.at("results").inner_text().count("结果未知"),size)
            self.assertFalse(self.button.count())
            seen.extend(self.ids())
        self.assertEqual(seen,[r["event_id"] for r in reversed(rows)])
        self.at("source").select_option(WEB)
        self.assertEqual(self.ids(),[WEB_TARGET,WEB_KEY])
        self.at("source").select_option(HISTORY)
        self.assertEqual(self.ids(),[HIST_TARGET,HIST_KEY])

    def test_new_modules_cannot_replace_web_in_a_history_pair(self):
        for label in EXTRA_SOURCES:
            with self.subTest(source=label):
                n=sample()
                n["items"][3]["source"]=label
                n["items"]=n["items"][2:]
                n.update(total=2,unique_events=2,bid_comparisons=[])
                self.show(n)
                self.assertEqual(self.ids(),[HIST_KEY, WEB_KEY])
                self.assertFalse(self.button.count())
                self.assertFalse(self.warning.count())
                n["bid_comparisons"]=[sample()["bid_comparisons"][1]]
                self.show(n)
                self.assertEqual(self.ids(),[HIST_KEY, WEB_KEY])
                self.assertTrue(self.warning.is_visible())
                self.assertFalse(self.button.count())
                self.assertFalse(self.export.count())

    def test_raw_module_codes_are_not_public_source_values(self):
        for name in ("GrabPosition","RuleEngine","timingTask","timingTaskNew","StepBudget",
                     "CustomSet","PRIVATE_MODULE_03","<img src=x onerror=alert(1)>"):
            with self.subTest(name=name):
                n=sample()
                n["items"][3]["source"]=name
                self.p.evaluate(RENDER,n)
                self.assertEqual(self.at("error").count(),1)
                self.assertFalse(self.events.count())
                self.assertNotIn(name,self.p.content())
                self.assertFalse(self.button.count())

    def test_day_object_and_kind_filters_scope_rows_and_csv(self):
        self.show()
        for day,obj,web,hist,other in ((OLD,KEYWORD,WEB_KEY,HIST_KEY,TARGET),
                                       (TODAY,TARGET,WEB_TARGET,HIST_TARGET,KEYWORD)):
            self.at("day").select_option(day)
            self.expand()
            self.assertEqual(self.pairs.count(),1)
            self.assertEqual(set(self.ids()),{web,hist})
            row,=self.download()
            cells={cell.lstrip("'") for cell in row}
            self.assertTrue({CAMPAIGN,GROUP,obj,day,web,hist}<=cells)
            self.assertNotIn(other,cells)
            self.assertNotIn(other,self.panel.text_content())
        self.at("reset").click()
        self.at("search").fill(KEYWORD)
        self.assertEqual(set(self.ids()),{WEB_KEY,HIST_KEY})
        self.expand()
        self.assertEqual(self.pairs.count(),1)
        self.at("search").fill("")
        self.at("kind").select_option("unknown")
        self.assertEqual(set(self.ids()),{WEB_TARGET,HIST_TARGET})
        self.expand()
        self.assertEqual(self.pairs.count(),1)
        self.at("kind").select_option("bid")
        self.assertEqual(set(self.ids()),{WEB_KEY,HIST_KEY})
        self.expand()
        self.assertEqual(self.pairs.count(),1)
        self.at("level").select_option("campaign")
        self.assertFalse(self.button.count())
        self.assertFalse(self.pairs.count())
        self.assertFalse(self.events.count())

    def test_csv_preserves_both_precise_prices_missing_before_and_untrusted_labels(self):
        n=sample()
        before="9007199254740992.000000000001"
        after="9007199254740992.000000000002"
        for r in n["items"][2:]:
            r.update(before=before,after=after,target_label='=1+1')
        for r in n["items"][:2]:
            r["target_label"]='<img src=x onerror=alert(1)>'
        self.show(n)
        self.expand()
        self.assertEqual(self.p.locator("img").count(),0)
        rows=self.download()
        self.assertEqual(len(rows),2)
        self.assertFalse(any(cell.lstrip().startswith(('=','+','@','-')) for row in rows for cell in row))
        values={next(cell.lstrip("'") for cell in row if cell.lstrip("'") in (TARGET,KEYWORD)):row for row in rows}
        self.assertEqual(values[KEYWORD].count(before),2)
        self.assertEqual(values[KEYWORD].count(after),2)
        self.assertNotIn("0.00",values[TARGET])
        self.assertEqual(values[TARGET].count("1.255"),2)
        missing=dict(zip(self.columns,values[TARGET],strict=True))
        self.assertEqual((missing["网页操作调整前 USD"],missing["历史记录调整前 USD"]),("",""))
        self.assertEqual(missing["相隔秒数"],"2")
        matched=dict(zip(self.columns,values[KEYWORD],strict=True))
        self.assertEqual(matched["操作对象"],"'=1+1")
        self.assertEqual(matched["相隔秒数"],"1")
        self.assertEqual((matched["网页操作时间（美西）"],matched["历史记录时间（美西）"]),
                         (OLD+"T14:22:31-08:00",OLD+"T14:22:32-08:00"))
        self.assertEqual((matched["网页操作行"],matched["历史记录行"]),("1","2"))
        for obj,row in values.items():
            self.assertIn("'"+obj,row)
            self.assertIn("'"+CAMPAIGN,row)
            self.assertIn("'"+GROUP,row)

    def test_fall_back_one_second_pair_retains_both_pacific_offsets(self):
        n=sample()
        for row,stamp in ((n["items"][3],OLD+"T01:59:59-07:00"),
                          (n["items"][2],OLD+"T01:00:00-08:00")):
            row.update(occurred_at=stamp,local_time=stamp[:19].replace("T"," "))
        self.show(n)
        self.at("day").select_option(OLD)
        self.assertEqual(self.ids(),[HIST_KEY,WEB_KEY])
        self.expand()
        self.assertEqual(self.pairs.count(),1)
        row,=self.download()
        text=" ".join(row)
        for value in ("01:59:59","-07:00","01:00:00","-08:00"):
            self.assertIn(value,text)

    def test_missing_before_is_distinct_for_keywords_as_well_as_targets(self):
        n=sample()
        for item,price in zip(n["items"][:2],("1.7","1.70")):
            item.update(object_type="keyword",after=price)
        self.show(n)
        self.at("kind").select_option("unknown")
        self.expand()
        self.assertIn("前值未返回",self.panel.inner_text())
        self.assertIn("仅后值相同",self.panel.inner_text())
        self.assertEqual(self.pairs.count(),1)
        row,=self.download()
        self.assertIn("1.7",row)
        self.assertIn("1.70",row)
        self.assertNotIn("0.00",row)

    def test_wrong_or_partial_claims_of_missing_bid_do_not_invent_a_zero(self):
        for i,change in enumerate((
            lambda a,b,p:p.update(before_state="matched"),
            lambda a,b,p:a.update(before="0.00"),
            lambda a,b,p:b.update(before="0.00"),
            lambda a,b,p:(a.update(object_type="product_ad"),b.update(object_type="product_ad")),
            lambda a,b,p:(a.update(after=None),b.update(after=None)),
            lambda a,b,p:b.update(after="1.255000000001"),
        )):
            with self.subTest(case=i):
                n=sample()
                change(n["items"][1],n["items"][0],n["bid_comparisons"][0])
                self.show(n)
                self.assertEqual(self.events.count(),4)
                self.assertTrue(self.warning.is_visible())
                self.assertFalse(self.button.count())

    def test_nearby_third_bid_on_same_target_prevents_ambiguous_link(self):
        for seconds,valid in ((33,False),(34,False),(35,True)):
            with self.subTest(second=seconds):
                n=sample()
                extra=dict(n["items"][2],source=WEB,event_id="e"*64,row=5,
                           occurred_at=OLD+f"T14:22:{seconds}-08:00",local_time=OLD+f" 14:22:{seconds}",
                           before="0.75",after="0.88")
                n["items"].insert(2,extra)
                n.update(total=5,unique_events=5)
                self.show(n)
                self.assertEqual(self.events.count(),5)
                self.assertEqual(self.button.is_visible(),valid)
                self.assertEqual(self.warning.is_visible(),not valid)

    def test_another_edit_prevents_single_field_pair(self):
        n=sample()
        source=n["items"][3]
        detail=dict(source,shared_event=True,omitted_fields=0,categories=["bid","state"],fields=[
            dict(label="竞价",before=source["before"],after=source["after"],changed=None),
            dict(label="状态",before="ENABLED",after="PAUSED",changed=None)])
        n["operations"].update(total=1,items=[detail])
        self.show(n)
        self.assertEqual(self.events.count(),4)
        self.assertTrue(self.warning.is_visible())
        self.assertFalse(self.button.count())
        self.assertFalse(self.pairs.count())

    def test_bad_pair_never_overwrites_valid_raw_log(self):
        def move(row,stamp):
            row.update(occurred_at=stamp,local_time=stamp[:19].replace("T"," "),day=stamp[:10])

        faults = [
            lambda a,b,p,all:p.update(web_id="bad"),
            lambda a,b,p,all:p.update(web_id="f"*64),
            lambda a,b,p,all:p.update(history_id=p["web_id"]),
            lambda a,b,p,all:p.update(web_id=p["history_id"],history_id=p["web_id"]),
            lambda a,b,p,all:p.update(gap_seconds=2),
            lambda a,b,p,all:p.update(gap_seconds="1"),
            lambda a,b,p,all:p.update(before_state="missing"),
            lambda a,b,p,all:p.update(before_state="invalid"),
            lambda a,b,p,all:all.append(deepcopy(p)),
            lambda a,b,p,all:b.update(object_id=str(int(KEYWORD)+1)),
            lambda a,b,p,all:b.update(object_type="product_target"),
            lambda a,b,p,all:b.update(source="其他来源"),
            lambda a,b,p,all:b.update(source_change="create"),
            lambda a,b,p,all:b.update(before=None),
            lambda a,b,p,all:b.update(before="0.66"),
            lambda a,b,p,all:b.update(after="0.750000000001"),
            lambda a,b,p,all:b.update(after=None),
            lambda a,b,p,all:b.update(action_types=["BID_CHANGE","STATE_TOGGLE"]),
            lambda a,b,p,all:move(b,OLD+"T14:22:30-08:00"),
            lambda a,b,p,all:move(b,OLD+"T14:22:31-08:00"),
            lambda a,b,p,all:move(b,TODAY+"T10:22:32-08:00"),
            lambda a,b,p,all:(move(a,OLD+"T01:17:10-07:00"),move(b,OLD+"T01:17:11-08:00")),
            lambda a,b,p,all:(move(b,OLD+"T14:22:34-08:00"),p.update(gap_seconds=3)),
            lambda a,b,p,all:(a.update(before=None,before_basis="group_default"),b.update(before=None),p.update(before_state="missing")),
            lambda a,b,p,all:(a.update(after="0.65"),b.update(after="0.6500")),
            lambda a,b,p,all:(a.update(after="9007199254740992.000000000001"),
                              b.update(after="9007199254740992.000000000002")),
        ]
        for i,mutate in enumerate(faults):
            with self.subTest(case=i):
                n=sample()
                pair=n["bid_comparisons"][1]
                mutate(n["items"][3],n["items"][2],pair,n["bid_comparisons"])
                self.show(n)
                self.assertEqual(self.events.count(),4)
                self.assertTrue(self.warning.is_visible())
                self.assertFalse(self.button.count())
                self.assertFalse(self.panel.count())
                self.assertFalse(self.export.count())
