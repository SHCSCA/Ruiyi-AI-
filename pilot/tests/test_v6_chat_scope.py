"""PG drawer and rule settings. No live DB, provider or model credentials."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

import business_rules as business
import business_rules_routes as settings
import v6_chat as chat
import v6_read as read
from v6_metrics import PT


DAY = date(2026, 12, 6)
TODAY = date(2026, 12, 14)
STORE = "DEMO-US"
CTX = dict(store_id=STORE, sid=80, scope_id="scope", release_id=7, stage="preview", first=date(2026, 11, 1),
           last=DAY, closed_through=DAY)
CHAT = "/api/v1/ai/mcp-chat"
RULES = "/api/v1/rules"


class Language(unittest.TestCase):
    def test_uses_pinned_closed_day_for_rolling_presets(self):
        selected = chat.Context(date_start=DAY, date_end=DAY)
        for text, dates in [
            ("近 7 天的销售额", (date(2026, 11, 30), DAY)),
            ("过去三十日的订单", (date(2026, 11, 7), DAY)),
            ("12 月 6 日的销售额", (DAY, DAY)),
            ("2026 年 12 月 5 日至 12 月 6 日", (date(2026, 12, 5), DAY)),
            ("昨天", (date(2026, 12, 13),)*2),
            ("所选区间销售额", (DAY, DAY)),
            ("子体 B000000001 的 ACOS", (DAY, DAY)),
        ]:
            self.assertEqual(chat.interval(text, TODAY, selected, closed_through=DAY), dates)
        cross = chat.Context(date_start=date(2025, 12, 25), date_end=date(2026, 1, 5))
        self.assertEqual(chat.interval("12/31 至 1/2", TODAY, cross),
                         (date(2025, 12, 31), date(2026, 1, 2)))

    def test_partially_recognized_or_conflicting_dates_never_revert_to_selection(self):
        selected = chat.Context(date_start=DAY, date_end=DAY)
        for text in ("12月6日和7日", "本周和上个月", "昨天及周一", "12月6日至8号", "近7天及12/06",
                     "上季度", "下周", "12/6和12/7", "12月32日", "过去两天"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                chat.interval(text, TODAY, selected, closed_through=DAY)

    def test_category_names_match_workbench_and_use_longest_nonoverlapping_alias(self):
        selected = chat.Context(date_start=DAY, date_end=DAY, category="faucet")
        for text, category in [("花洒", "shower"), ("淋浴花洒类", "shower"),
                               ("浴缸龙头", "tub"), ("浴缸水龙头", "tub"), ("浴缸龙头类", "tub"),
                               ("面盆水龙头类", "faucet"), ("待分类", "unclassified"), ("花洒类商品", "shower"),
                               ("未分类", "unclassified"), ("全部卫浴品类", "ALL"),
                               ("当前品类", "faucet"), ("全店", "ALL")]:
            with self.subTest(text=text):
                q = chat.scope(None, CTX, text+"销售额", selected, DAY, DAY)
                self.assertEqual(q.category, category)
        for text in ("花洒和浴缸龙头", "全店和淋浴", "其他品类", "某个类目", "其他类别", "花洒和其他品类"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                chat.scope(None, CTX, text+"销售额", selected, DAY, DAY)

    def test_asin_resolution_is_pinned_and_ambiguous_levels_block(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True, True)
        selected = chat.Context(date_start=DAY, date_end=DAY)
        for text in ("B000000001 销售额", "父体子体 B000000001 销售额"):
            with self.assertRaises(ValueError):
                chat.scope(db, CTX, text, selected, DAY, DAY)
        item = chat.scope(db, CTX, "子 ASIN B000000001 销售额", selected, DAY, DAY)
        self.assertEqual((item.parent, item.child), (None, "B000000001"))
        sql, args = db.execute.call_args.args
        self.assertIn("v6.sys_release_day", sql)
        self.assertIn("r.release_id=%s", sql)
        self.assertIn(7, args)
        self.assertIn("d.sid=%s", sql)
        self.assertIn(80, args)
        selected = selected.model_copy(update={"parent_asin":"P000000001"})
        child = chat.scope(db, CTX, "子体 B000000001 销售额", selected, DAY, DAY)
        self.assertEqual((child.parent,child.child), ("P000000001","B000000001"))


class Drawer(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(chat.router)
        self.client = TestClient(app)
        self.db = self.enterContext(patch.object(chat, "connect")).return_value.__enter__.return_value
        self.current = self.enterContext(patch.object(chat, "current", return_value=CTX))
        self.window = self.enterContext(patch.object(chat, "Window"))
        self.window.return_value.membership = {"sha256":"a"*64, "unique_children":1, "partial_children":0,
            "changed_parent_children":0, "examples":[], "missing_child_days":0}
        self.enterContext(patch.object(chat, "datetime")).now.return_value = datetime(2026, 12, 14, tzinfo=PT)
        self.body = {"store_id": STORE, "release_id": 7,
                     "context": {"category": "ALL", "date_start": "2026-12-01", "date_end": str(DAY)}}

    def test_capability_cannot_silently_use_latest_release(self):
        out = self.client.get(CHAT+"/capabilities", params=dict(store_id=STORE, release_id=7))
        self.assertEqual(out.json()["data"]["active_model"], "经营数据复核 · 只读")
        self.current.assert_called_once_with(self.db, STORE, release_id=7)

    def test_evidence_link_and_direct_sentinels_follow_explicit_day_and_child(self):
        self.db.execute.return_value.fetchone.return_value = (False, True)
        row = dict.fromkeys(read.FIELDS, 0)
        row.update(n=1, days=1, spend=Decimal("0.125"), ads_sp_cost=Decimal("0.125"), acos=1, tacos=1, roas=0)
        self.window.return_value.overview.return_value = {
            "total": read._metrics(row, DAY, DAY, True),
            "meta": {"captured_at": "2026-12-07T12:34:56-08:00", "is_intraday": False}}
        out = self.client.post(CHAT, json={**self.body, "query": "12/06 子体 B00TOP0001 的三率"})
        data = out.json()["data"]
        self.assertEqual(data["status"], "ready")
        self.assertIn("ACOS 100.00%（领星同粒度直返）", data["answer_markdown"])
        self.assertIn("TACOS 100.00%（领星同粒度直返）", data["answer_markdown"])
        self.assertIn("ROAS 0.00（领星同粒度直返）", data["answer_markdown"])
        address = urlsplit(data["evidence_url"])
        self.assertEqual(address.path, "/api/v1/overview/summary-cards")
        self.assertEqual(parse_qs(address.query), {k: [str(v)] for k, v in data["scope"].items()})
        self.assertEqual(data["scope"]["start_date"], str(DAY))
        self.assertEqual(data["scope"]["child_asin"], "B00TOP0001")
        self.assertEqual(data["scope"]["membership_hash"], "a"*64)

    def test_moving_child_explains_excluded_dates_without_reporting_full_scope(self):
        self.db.execute.return_value.fetchone.return_value = (False, True)
        self.window.return_value.membership.update(changed_parent_children=1, partial_children=1, examples=[
            {"child_asin":"B00TOP0001", "assignment_history":[
                dict(start_date="2026-12-01", end_date="2026-12-05", parent_asin="P000000001",
                     category="shower", included=True),
                dict(start_date=str(DAY), end_date=str(DAY), parent_asin="P000000002",
                     category="tub", included=False)]}])
        self.window.return_value.overview.return_value = {
            "total": read._metrics(dict.fromkeys(read.FIELDS, 0) | dict(n=5, days=5),
                                   date(2026,12,1), DAY, True),
            "meta":{"captured_at":"2026-12-07T12:34:56-08:00", "is_intraday":False}}
        self.body["context"]["parent_asin"] = "P000000001"
        result = self.client.post(CHAT, json={**self.body,"query":"子体 B00TOP0001 的三率"}).json()["data"]
        self.assertEqual(result["status"], "unsupported")
        self.assertNotIn("metrics",result)
        self.assertIn("2026-12-06 P000000002", result["answer_markdown"])
        self.assertIn("未计入",result["answer_markdown"])
        self.assertEqual(self.window.call_args.args[2].parent, "P000000001")
        history = self.client.post(CHAT, json={**self.body,"query":"子体 B00TOP0001 换过父体吗"}).json()["data"]
        self.assertEqual(history["status"], "ready")
        self.assertNotIn("metrics", history)
        self.assertIn("2026-12-01 至 2026-12-05 P000000001", history["answer_markdown"])
        self.assertIn("2026-12-06 P000000002", history["answer_markdown"])
        self.assertNotIn("销售额",history["answer_markdown"])
        self.db.execute.return_value.fetchone.return_value = (True, False)
        family = self.client.post(CHAT, json={**self.body,"query":"父体 P000000001 成员有哪些变化"}).json()["data"]
        self.assertEqual(family["status"], "ready")
        self.assertIn("1 个仅在部分日期计入", family["answer_markdown"])
        self.assertIn("子体 B00TOP0001", family["answer_markdown"])

    def test_unsupported_or_missing_date_cannot_return_unrelated_totals(self):
        for query in ("12 月 6 日和 7 日的订单", "昨天的销售额", "淋浴和浴缸的销售额", "昨天广告订单",
                      "近7天销售额与转化率", "修改预算", "预测销售"):
            data = self.client.post(CHAT, json={**self.body, "query": query}).json()["data"]
            self.assertEqual(data["status"], "unsupported")
            self.assertNotIn("evidence_url", data)
        self.window.assert_not_called()
        self.assertEqual(self.client.post(CHAT, json={**self.body, "query": "三率", "release_id": 2**63}).status_code, 422)

    def test_unsupported_scopes_explain_why_and_never_query_an_unfiltered_window(self):
        cases = {
            "广告渠道": [
                "昨天只看SP销售额","近7天SB和SD广告花费","品牌广告销售额","商品推广的 ACOS",
                "展示型推广 ROAS","品牌推广视频的三率","Sponsored Products ACOS",
                "Sponsored Brands Video ROAS","sponsored display 广告花费","display ads TACOS",
                "ＳＰ广告费","SPACOS","sbv 广告销售额","DSP 三率","站外销售额",
                "子体 B00SP00001 的 SB 销售额",
            ],
            "排除": [
                "不含花洒的广告销售额","除水龙头以外的销售额","除浴缸外的订单",
                "剔除浴缸类后三率","非花洒类销售额","广告花费不包括子体 B00SP00001",
                "ROAS excluding shower","TACOS without faucet","non-shower ACOS",
            ],
            "归因窗口": [
                "14 天归因销售额","按 1 日归因的 ACOS","广告花费和归因窗口 7 天的 ROAS",
                "三十天归因三率","同品广告销售额","7-day attribution ROAS","TACOS lookback",
                "12/06 的 14d 归因销售额","近七天按十四日归因的销售额",
            ],
            "归属范围":["未归属销售额","待归属订单","无父体三率"],
        }
        for reason, queries in cases.items():
            for query in queries:
                with self.subTest(query=query):
                    result = self.client.post(CHAT,json={**self.body,"query":query}).json()["data"]
                    self.assertEqual(result["status"],"unsupported")
                    self.assertIn(reason,result["answer_markdown"])
                    self.assertNotIn("metrics",result)
                    self.assertNotIn("evidence_url",result)
                    self.assertEqual(result["traces"],[])
        self.window.assert_not_called()
        self.assertTrue(all(call.args[0].startswith("SET TRANSACTION") for call in self.db.execute.call_args_list))

    def test_channel_letters_in_an_asin_and_business_dates_do_not_change_the_scope(self):
        self.db.execute.return_value.fetchone.return_value = (False, True)
        for asin, question, n in [
            ("B00SP00001","12月6日子体 B00SP00001 的广告归因销售额",1),
            ("SP00000001","12/06 SP00000001 的 ROAS",1),
            ("B0SBV00001","近7天 B0SBV00001 广告销售额",7),
            ("B0SD000001","近7天归因销售额 B0SD000001",7),
            ("B0DSP00001","12月6日归因销售额 B0DSP00001",1),
        ]:
            with self.subTest(question=question):
                start = DAY-timedelta(days=n-1)
                row = dict.fromkeys(read.FIELDS,0)
                row.update(n=n,days=n,spend=Decimal("1.25"),ad_sales_amount=Decimal("5.00"),
                           amount=Decimal("10.00"),acos=Decimal(".25"),tacos=Decimal(".125"),roas=4)
                self.window.return_value.overview.return_value = {
                    "total":read._metrics(row,start,DAY,True),
                    "meta":{"captured_at":"2026-12-07T03:21:00-08:00","is_intraday":False}}
                result = self.client.post(CHAT,json={**self.body,"query":question}).json()["data"]
                self.assertEqual(result["status"],"ready")
                self.assertEqual(result["metrics"]["roas"],"4.00")
                scope = parse_qs(urlsplit(result["evidence_url"]).query)
                self.assertEqual(scope["child_asin"],[asin])
                self.assertEqual(scope["start_date"],[str(start)])
                self.assertEqual(scope["release_id"],["7"])


class RulePanel(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(settings.router)
        self.client = TestClient(app)
        self.enterContext(patch.dict(os.environ, {"RUIYI_STORAGE_BACKEND": "v6_pg"}))
        matrix = SimpleNamespace(store_id=STORE, parents=[], category_return_rates={}, settlement=None)
        self.matrix = self.enterContext(patch.object(settings, "rules_matrix", return_value=("ready", matrix)))
        self.blocked = [self.enterContext(patch.object(settings, name, side_effect=AssertionError(name)))
                        for name in ("effective_provider", "key_directory", "test_connection", "save_key", "profile_path")]
        self.state = business.RulesState(business.defaults({}), 4)
        self.state.values.ai_model_config.provider = "openai"
        self.current = self.enterContext(patch.object(settings, "current_rules", return_value=self.state))
        self.actor = self.enterContext(patch("v6_profiles.actor", return_value="admin"))
        self.save = self.enterContext(patch.object(settings, "save_rules", return_value=self.state))

    def tearDown(self):
        for action in self.blocked:
            action.assert_not_called()

    def put(self, data, version=4):
        return self.client.put(RULES, params={"store_id": STORE}, json=data,
                               headers={"If-Match": f'"{version}"', "Origin": "http://testserver"})

    def test_saved_provider_preserved_and_only_operating_thresholds_writable(self):
        data = self.client.get(RULES).json()
        self.assertEqual(data["ai_runtime"]["model_provider"], "rules")
        self.assertFalse(data["model_key_storage_ready"])
        self.assertEqual(data["rules"]["ai_model_config"]["provider"], "openai")
        data["rules"]["inventory_dos_alerts"]["warn_days"] = 40
        self.assertEqual(self.put(data["rules"]).status_code, 200)
        self.assertNotIn("ai_model_config", self.save.call_args.args[2].model_fields_set)
        self.assertEqual(self.save.call_args.args[2].inventory_dos_alerts.warn_days, 40)
        self.assertEqual(self.save.call_args.kwargs["actor"], "admin")
        self.assertTrue(self.actor.call_args.kwargs["admin"])
        self.save.reset_mock()
        data["rules"]["ai_model_config"]["provider"] = "deepseek"
        self.assertEqual(self.put(data["rules"]).status_code, 409)
        self.assertEqual(self.put(data["rules"], 3).status_code, 412)
        self.save.assert_not_called()

    def test_model_actions_stop_before_configuration_or_external_access(self):
        self.assertEqual(self.client.post(RULES+"/model-test").status_code, 410)
        self.assertEqual(self.client.put(RULES+"/model-key", json={}).status_code, 410)
        self.current.assert_not_called()
        self.matrix.assert_not_called()
        self.save.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_settings_script_hides_unloaded_samples_and_provider(self):
        source = (Path(__file__).resolve().parents[1]/"static"/"v6"/"settings.js").read_text("utf8")
        fixture = r"""
const assert = require('node:assert/strict');
const node = () => ({style:{setProperty(){},removeProperty(){}},setAttribute(){},append(){},before(){},addEventListener(){}});
const model=node(), save=node(), grid=node(), heading={textContent:"1. 预设值"};
let render, onContext;
const panel={dataset:{},querySelector:key=>({'#ruleAIProvider':{closest:()=>model},'.grid':grid,
    '#ruleCategoryTitle':heading,'button[onclick="saveRules()"]':save}[key])};
global.document={documentElement:{hasAttribute:()=>true},getElementById:()=>panel,createElement:node};
global.window={addEventListener:(event,fn)=>{if(event==='pilot-v6-context')onContext=fn;}};
global.MutationObserver=class {constructor(callback){render=callback;} observe(){}};
"""
        checks = r"""
assert.equal(model.hidden,true); assert.equal(model.inert,true);
assert.equal(grid.hidden,true); assert.equal(save.hidden,true);
render(); assert.equal(grid.hidden,false); assert.equal(save.hidden,false);
onContext({detail:{view:'rules'}}); assert.equal(grid.hidden,true); assert.equal(save.hidden,true);
"""
        out = subprocess.run(["node", "-"], input=fixture+source+checks, text=True, encoding="utf8",
                             capture_output=True, timeout=10)
        self.assertEqual(out.returncode, 0, out.stderr)
