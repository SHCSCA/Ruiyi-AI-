"""Exercise private question routing and evidence boundaries with published fixtures."""
import json
import os
import secrets
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import test_business_rules as fixture
from ai_mcp_routes import API, child_ranks
from asin_matrix import Advertising, settlement_display_enabled
from assemble_reconciliation import PACIFIC
from overview_evidence import DATA_ENV, DailyFact, OverviewEvidence
from search_terms import FIELDS, import_terms, replace_lingxing_days
from test_assemble_reconciliation import CHILD, PARENT, SID
from xiyou_rank_history import RANK_DB_ENV, write_snapshots


class AskTest(unittest.TestCase):
    def setUp(self):
        case = fixture.BusinessRulesTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.client, self.matrix, self.bundle = case.client, case.matrix, case.bundle
        self.store = self.matrix.store_id
        self.day = self.matrix.sales_end_date
        self.prior = self.day - timedelta(days=1)
        self.child = self.matrix.parents[0].children[0]
        self.child.rank_keywords = ["shower hose"]
        self.matrix.parents[0].advertising = Advertising(
            total_sales="100", spend="7", ad_sales="30", ad_orders=3, ad_units=3,
            acos_pct="23.33", tacos_pct="7.00", ad_order_value="10.00")
        self.bundle.write_text(self.matrix.model_dump_json(), encoding="utf-8")
        self.overview_path = self.bundle.with_name("overview.json")
        self.rank_path = self.bundle.with_name("ranks.sqlite3")
        os.environ.update({DATA_ENV: str(self.overview_path), RANK_DB_ENV: str(self.rank_path)})
        mapping = {child.child_asin: parent.parent_asin for parent in self.matrix.parents for child in parent.children}
        row = DailyFact(total_sales="80.50", total_orders=4, total_units=5, spend="10.0000", ad_sales="30.0000",
                        gross_profit="-0.1234", natural_orders=2)
        self.overview = OverviewEvidence(
            purpose="lingxing_overview_daily", store_id=self.store, sales_start_date=self.matrix.sales_start_date,
            sales_end_date=self.day, parent_by_child=mapping, settlement_status="Disbursed",
            facts={self.day: dict.fromkeys(mapping, row), self.prior: {CHILD: DailyFact(natural_orders=5)}})
        self.publish_overview()

    def publish_overview(self):
        self.overview_path.write_text(self.overview.model_dump_json(), encoding="utf-8")

    def post(self, query, **context):
        data = {"query": query, "store_id": self.store, "context": context}
        response = self.client.post(API, json=data)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        payload = response.json()
        self.assertEqual(payload["code"], 0)
        self.assertRegex(payload["request_id"], r"^[0-9a-f]{32}$")
        return payload["data"]

    def dates(self, first=None):
        return {"date_start": str(first or self.day), "date_end": str(self.day)}

    @patch.dict(os.environ, {"RUIYI_ENABLE_SETTLEMENT_PROFIT": "1"})
    def test_scope_capabilities_and_financial_summary_keep_missing_settlement_fields_null(self):
        self.assertEqual(self.client.get("/ask").status_code, 200)
        capabilities = self.client.get(API + "/capabilities").json()["data"]
        self.assertEqual((capabilities["scope"]["store_id"], capabilities["routing"]), (self.store, "rules"))
        self.assertEqual(capabilities["scope"]["families"][0]["children"][0]["keywords"], self.child.rank_keywords)
        result = self.post("店铺销售额跟毛利润是多少", **self.dates())
        self.assertEqual(result["status"], "ready")
        self.assertIn("ACOS 33.33%，TACOS 12.42%", result["answer_markdown"])
        self.assertIn("领星结算毛利润 -0.7404 USD", result["answer_markdown"])
        self.assertEqual(result["traces"][0]["evidence"]["settlement_status"], "Disbursed")
        self.overview.facts[self.day][CHILD] = DailyFact(total_orders=4)
        self.publish_overview()
        result = self.post("店铺汇总", **self.dates())
        self.assertEqual(result["status"], "partial")
        self.assertIn("领星结算毛利润 待覆盖（覆盖 5/6 个子体日）", result["answer_markdown"])
        parent = self.post("看父体归因", parent_asin=PARENT)
        self.assertEqual(parent["status"], "ready")
        self.assertIn("ACOS 23.33%", parent["answer_markdown"])
        self.assertEqual(self.post("看父体归因", parent_asin=PARENT, **self.dates())["status"], "range_unavailable")

    @patch.dict(os.environ, {"RUIYI_ENABLE_SETTLEMENT_PROFIT": "0"})
    def test_store_summary_is_ready_without_optional_settlement(self):
        self.overview.facts[self.day][CHILD] = self.overview.facts[self.day][CHILD].model_copy(
            update={"gross_profit": None})
        self.publish_overview()
        result = self.post("店铺汇总", **self.dates())
        self.assertEqual(result["status"], "ready")
        self.assertIn("ACOS 33.33%，TACOS 12.42%", result["answer_markdown"])
        self.assertNotIn("毛利润", result["answer_markdown"])
        evidence = result["traces"][0]["evidence"]
        self.assertNotIn("gross_profit", evidence["covered_child_days"])
        self.assertNotIn("settlement_status", evidence)

    def test_model_connection_has_no_business_data_and_does_not_leak_keys(self):
        route = "/api/v1/rules/model-test"
        params = {"store_id": self.store}
        self.assertEqual(self.client.post(route, params=params).json()["status"], "missing_key")
        canary = secrets.token_hex(24)
        with patch.dict(os.environ, {"RUIYI_DEEPSEEK_API_KEY": canary}), patch("ai_model_provider.HTTPSConnection") as outbound:
            conn = outbound.return_value
            remote = conn.getresponse.return_value
            remote.status = 200
            remote.read.return_value = json.dumps({"choices":[{"message":{"content":'{"check":"ok"}'}}]}).encode()
            result = self.client.post(route, params=params)
            self.assertEqual(result.json()["status"], "connected")
            self.assertEqual(result.json()["active_model"], "deepseek-flash")
            body = conn.request.call_args.kwargs["body"].decode()
            for private in (self.store, self.child.child_asin, canary):
                self.assertNotIn(private, body)
                self.assertNotIn(private, result.text)
            rejected = self.client.post(route, params=params, json={"key":canary})
            self.assertEqual(rejected.status_code, 400)
            self.assertNotIn(canary, rejected.text)
            remote.status = 401
            self.assertEqual(self.client.post(route, params=params).json()["status"], "unauthorized")

    def test_default_deepseek_without_key_uses_evidence_and_keeps_settlement_closed(self):
        self.assertFalse(settlement_display_enabled())
        caps = self.client.get(API + "/capabilities").json()["data"]
        self.assertEqual((caps["model_provider"], caps["model"], caps["provider_key_configured"],
                          caps["provider_status"], caps["routing"]), ("deepseek", "deepseek-flash", False, "missing_key", "rules"))
        self.assertIn("未配置", caps["provider_note"])
        self.assertFalse(self.client.get(fixture.RULES).json()["settlement_available"])
        with patch("ai_model_provider.HTTPSConnection") as outbound:
            for query, expected in [("你好", "ready"), ("总订单", "ready"), ("库存", "input_required"),
                                    ("与经营无关的问题", "unsupported_query")]:
                result = self.post(query, **self.dates())
                self.assertEqual((result["status"], result["model_provider"], result["routing"]),
                                 (expected, "deepseek", "rules"))
                self.assertFalse(result["provider_key_configured"])
                self.assertNotIn("毛利润", result["answer_markdown"])
                self.assertNotIn("gross_profit", json.dumps(result["traces"]))
            outbound.assert_not_called()

    def test_store_preference_environment_override_and_rules_only(self):
        canary = secrets.token_hex(24)
        values = self.client.get(fixture.RULES).json()["rules"]
        values["ai_model_config"]["provider"] = "openai"
        saved = self.client.put(fixture.RULES, params={"store_id": self.store}, json=values).json()
        self.assertEqual(saved["ai_runtime"]["model_provider"], "openai")
        caps = self.client.get(API + "/capabilities").json()["data"]
        self.assertEqual((caps["model_provider"], caps["routing"]), ("openai", "rules"))
        with patch.dict(os.environ, {"RUIYI_AI_MODEL_PROVIDER": "rules", "DEEPSEEK_API_KEY": canary,
                                     "OPENAI_API_KEY": canary}), patch("ai_model_provider.HTTPSConnection") as outbound:
            result = self.post("汇报最近情况")
            self.assertEqual((result["model_provider"], result["model"], result["routing"]), ("rules", None, "rules"))
            self.assertTrue(result["provider_overridden"])
            self.assertFalse(result["provider_key_configured"])
            self.assertEqual(self.client.get(fixture.RULES).json()["rules"]["ai_model_config"]["provider"], "openai")
            outbound.assert_not_called()
        for invalid in [{"RUIYI_AI_MODEL_PROVIDER": canary},
                        {"RUIYI_AI_BASE_URL": "https://user:" + canary + "@example.invalid"},
                        {"RUIYI_AI_MODEL": canary, "OPENAI_API_KEY": canary}]:
            with patch.dict(os.environ, invalid), patch("ai_model_provider.HTTPSConnection") as outbound:
                result = self.post("Please check performance")
                self.assertEqual((result["routing"], result["provider_status"]), ("rules", "invalid_config"))
                self.assertNotIn(canary, json.dumps(result))
                outbound.assert_not_called()
        for response in [self.client.post(API, json={"query": "你好", "api_key": canary}),
                         self.client.get(API + "/capabilities", params={"DEEPSEEK_API_KEY": canary})]:
            self.assertEqual(response.status_code, 422)
            self.assertNotIn(canary, response.text)

    def test_model_first_routes_simple_requests_and_validates_tool_plans(self):
        canary = secrets.token_hex(24)
        env = {"RUIYI_AI_MODEL_PROVIDER":"deepseek", "RUIYI_AI_MODEL":"test-router",
               "RUIYI_AI_BASE_URL":"https://model.example.invalid/v1", "RUIYI_DEEPSEEK_API_KEY":canary}
        with patch.dict(os.environ,env), patch("ai_model_provider.HTTPSConnection") as transport:
            connection = transport.return_value
            remote = connection.getresponse.return_value
            remote.status = 200

            def respond(content):
                remote.read.return_value = json.dumps({"choices":[{"message":{"content":json.dumps(content)}}]}).encode()

            caps = self.client.get(API + "/capabilities").json()["data"]
            self.assertEqual((caps["model"],caps["routing"],caps["provider_key_configured"]),
                             ("test-router","model_then_rules_or_tools",True))
            respond({"route":"rules","intents":["query_store_summary"]})
            baseline = self.post("店铺汇总", **self.dates())
            self.assertEqual((baseline["routing"],baseline["used_model"]),("model_rules","test-router"))
            transport.assert_called_once()
            self.assertIn("本次由只读规则回复",baseline["provider_note"])
            respond({"route":"rules","intents":[]})
            self.assertEqual(self.post("你好")["routing"],"model_rules")
            self.assertEqual(transport.call_count,2)
            self.assertEqual(self.post("查询当前汇总", intent="query_store_summary", **self.dates())["routing"],"rules")
            self.assertEqual(transport.call_count,2)
            question = "How are we doing?"
            respond({"route":"tools","intents":["query_store_summary"]})
            result = self.post(question, **self.dates())
            self.assertEqual(result["routing"], "model_tools")
            self.assertEqual((result["answer_markdown"],result["traces"]),(baseline["answer_markdown"],baseline["traces"]))
            method,path = connection.request.call_args.args
            sent = json.loads(connection.request.call_args.kwargs["body"])
            self.assertEqual((method,path,sent["model"],sent["messages"][-1]["content"]),
                             ("POST","/v1/chat/completions","test-router",question))
            for private in (canary,self.store,self.child.child_asin):
                self.assertNotIn(private,json.dumps(sent))
                self.assertNotIn(private,json.dumps(result["provider_note"]))
            respond({"route":"unsupported","intents":[]})
            self.assertEqual(self.post("修改广告竞价")["routing"],"model_unsupported")
            for bad in (
                {"route":"tools","intents":["query_store_summary"],"answer":canary},
                {"route":"tools","intents":["update_campaign"]},
                {"route":"tools","intents":[["query_store_summary"]]},
                {"route":"rules","intents":["query_store_summary","get_parent_attribution"]},
                None,
            ):
                respond(bad)
                fallback = self.post(question)
                self.assertEqual((fallback["routing"],fallback["status"],fallback["traces"]),("rules","unsupported_query",[]))
                self.assertNotIn(canary,json.dumps(fallback))
            remote.status=302
            self.assertEqual(self.post(question)["routing"],"rules")
            connection.getresponse.side_effect=TimeoutError(canary)
            failed=self.post("店铺汇总", **self.dates())
            self.assertEqual((failed["routing"],failed["provider_status"],failed["status"]),("rules","model_unavailable","ready"))
            self.assertNotIn(canary,json.dumps(failed))

    def test_model_plan_fetches_ranks_and_exact_child_keyword_orders(self):
        from ai_model_provider import ReadPlan
        import annual_workbench as annual
        db_path=self.bundle.with_name("annual.sqlite")
        stamp=str(self.day)
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("CREATE TABLE terms(word TEXT, day TEXT, owners TEXT, outside INTEGER, orders INTEGER)")
            db.executemany("INSERT INTO terms VALUES(?,?,?,?,?)",[
                ("shower hose",stamp,json.dumps([CHILD]),0,4),
                ("shower hose",stamp,json.dumps([CHILD,"B000000001"]),0,99),
                ("shower hose",stamp,json.dumps([CHILD]),1,60),
                ("shower hose",stamp,json.dumps(["B000000001"]),0,41),
                ("another word",stamp,json.dumps([CHILD]),0,19)])
        baseline=self.day-timedelta(days=7)
        write_snapshots(self.rank_path,CHILD,"shower hose",
                        {(self.day,"organic"):(19,"or",9),(baseline,"organic"):(10,"or",5)},datetime.now(timezone.utc))
        scope={"range_start":stamp,"closed_through":stamp}
        order=("get_asin_keyword_ranks","get_asin_keyword_orders")
        query=f"看看 {CHILD} 最新的关键词排名以及出单表现"
        with (patch.dict(os.environ,{"RUIYI_DEEPSEEK_API_KEY":"test-credential"}),
              patch.object(annual,"source",return_value=(db_path,)),
              patch.object(annual,"metadata",return_value={"scope":scope}),
              patch("ai_mcp_routes.request_plan",return_value=ReadPlan("tools",order)) as plan):
            response=self.post(query,**self.dates())
            plan.assert_called_once()
            self.assertEqual((response["routing"],response["intents"]),("model_tools",list(order)))
            self.assertEqual([row["source"] for row in response["traces"]],["xiyou","lingxing"])
            self.assertIn("自然位 10 → 19",response["answer_markdown"])
            self.assertIn("shower hose：4 单",response["answer_markdown"])
            self.assertNotIn("99 单",response["answer_markdown"])
            plan.return_value=ReadPlan("rules",("get_asin_keyword_ranks",))
            incomplete=self.post(query,**self.dates())
            self.assertEqual((incomplete["routing"],incomplete["intents"]),("model_tools",list(order)))
            missing=self.post("看看关键词排名以及出单表现",**self.dates())
            self.assertEqual(missing["required_fields"],["child_asin"])
            self.assertEqual(missing["status"],"input_required")
            plan.return_value=None
            fallback=self.post(query,**self.dates())
            self.assertEqual(fallback["intents"],list(order))
            self.assertEqual(fallback["provider_status"],"model_unavailable")

    def test_model_rank_query_uses_only_existing_read_only_mcp_adapter_for_gaps(self):
        seen=datetime.now(timezone.utc)

        def fetch(asin, words, day):
            self.assertEqual((asin,words,day),(CHILD,["shower hose"],self.day))
            write_snapshots(self.rank_path,asin,words[0],{(day,"organic"):(19,"or",9)},seen)
            return {"status":"OK","live_calls":1}

        with patch("ai_mcp_routes.refresh_daily",side_effect=fetch) as refresh:
            child_ranks(self.child,self.day,None)
            refresh.assert_not_called()
            _,text,traces=child_ranks(self.child,self.day,None,fetch_live=True)
            refresh.assert_called_once()
            self.assertIn("待覆盖 → 19",text)
            self.assertEqual(traces[0]["evidence"]["upstream_tool"],"get_asin_keywords_daily")
            child_ranks(self.child,self.day,None,fetch_live=True)
            refresh.assert_called_once()

    def test_workbench_and_standalone_pages_expose_provider_without_a_key_input(self):
        workbench = self.client.get("/workbench").text
        adapter = self.client.get("/v5-workbench.js").text
        standalone = self.client.get("/rules").text
        ask_page = self.client.get("/ask").text
        for field in ("ruleAIProvider", "ruleAIProviderNote", "mcpProviderHeader", "mcpProviderHint"):
            self.assertIn(f'id="{field}"', workbench)
            self.assertIn(f"'{field}'", adapter)
        self.assertIn('<option value="deepseek">DeepSeek</option>', workbench)
        self.assertIn("PilotV5.loadModelStatus()", workbench)
        self.assertIn("body.ai_model_config.provider", adapter)
        self.assertIn("ai_model_config", standalone)
        self.assertIn('["deepseek","DeepSeek"]', standalone)
        self.assertIn("showProvider(result.data)", ask_page)
        self.assertIn("provider-status", ask_page)
        for page in (workbench, standalone, adapter, ask_page):
            self.assertNotIn("DEEPSEEK_API_KEY", page)

    def test_chain_reads_lingxing_then_xiyou_at_explicit_snapshot_dates(self):
        baseline = self.day - timedelta(days=7)
        ranks = {(self.day, "organic"): (19, "or", 9), (baseline, "organic"): (10, "or", 5),
                 (self.day, "advertising"): (50, "sp", 6)}
        write_snapshots(self.rank_path, CHILD, "shower hose", ranks, datetime.now(timezone.utc))
        result = self.post("自然单为何下降？", child_asin=CHILD.lower(), **self.dates())
        self.assertEqual(result["status"], "partial")
        first, second = result["traces"]
        self.assertEqual((first["source"], second["source"]), ("lingxing", "xiyou"))
        self.assertEqual(first["evidence"]["inventory_date"], str(self.matrix.inventory_date))
        self.assertEqual(second["args"]["baseline_date"], str(baseline))
        self.assertFalse(second["cache_hit"])
        self.assertIn("自然单变化 -60.00%", result["answer_markdown"])
        self.assertIn("shower hose 自然位 10 → 19", result["answer_markdown"])
        self.assertIn("shower hose 广告位 待覆盖 → 50", result["answer_markdown"])
        outside = self.post("自然单", child_asin=CHILD, keyword="unbound word", **self.dates())
        self.assertEqual((outside["status"], outside["traces"]), ("invalid_scope", []))

    def test_search_requires_daily_receipts_exact_lingxing_rows_and_matching_aba_week(self):
        term_db = Path(os.environ["RUIYI_SEARCH_TERM_DB"])
        csv = ",".join(FIELDS) + f"\n{self.store},{self.day},12,10,,,BROAD,shower hose,99,0,,1,0\n"
        import_terms(term_db, csv.encode(), self.store)
        day = str(self.day)
        entries = {"source-1": (self.store, day, "source-1", "34", "45", CHILD, "shower", "EXACT",
                                "shower hose", 20, 2, 3, 12345, 100000),
                   "source-2": (self.store, day, "source-2", "34", "45", CHILD, "shower", "BROAD",
                                "shower hose extension", 30, 1, 1, 55000, 300000)}
        replace_lingxing_days(term_db, self.store, SID, {day: entries})
        cache = {"returned": True, "aba_week_start": str(self.day - timedelta(days=6)), "aba_week_end": day,
                 "aba_rank": 24800, "weekly_search_volume": 11200}
        with patch("ai_mcp_routes.fresh_evidence", return_value={"shower hose": cache}):
            result = self.post("是否需要否定？", keyword="Shower Hose", **self.dates())
            self.assertEqual(result["status"], "ready")
            answer = result["answer_markdown"]
            self.assertIn("点击 20，广告订单 2，花费 1.2345 USD", answer)
            self.assertIn("CVR 10.00%，ACOS 12.35%", answer)
            self.assertIn("ABA 排名 24800，周搜索量 11200", answer)
            self.assertEqual([row["cache_hit"] for row in result["traces"]], [False, True])
            gap = self.post("搜索词表现", keyword="shower hose", **self.dates(self.prior))
            self.assertEqual(gap["status"], "awaiting_evidence")
            self.assertIn("1/2 天", gap["answer_markdown"])
            cache["aba_week_end"] = str(self.day + timedelta(days=1))
            future = self.post("aba", keyword="shower hose", **self.dates())
            self.assertEqual(future["status"], "awaiting_evidence")
            self.assertNotIn("24800", future["answer_markdown"])
        replace_lingxing_days(term_db, self.store, SID, {day: {}})
        empty = self.post("搜索词表现", keyword="shower hose", **self.dates())
        self.assertEqual(empty["status"], "ready")
        self.assertIn("未找到", empty["answer_markdown"])

    def test_rejects_foreign_origin_unconfirmed_scope_and_arbitrary_tool_payloads(self):
        body = {"query": "店铺汇总", "store_id": self.store}
        self.assertEqual(self.client.post(API, json=body, headers={"origin": "https://elsewhere.test"}).status_code, 403)
        invalid = {"query": "库存", "context": {"intent": "get_asin_keyword_ranks", "tool_args": {"sid": 7}}}
        self.assertEqual(self.client.post(API, json=invalid).status_code, 422)
        today = datetime.now(PACIFIC).date()
        intraday = {"query": "店铺汇总", "context": {"date_start": str(today), "date_end": str(today)}}
        self.assertEqual(self.client.post(API, json=intraday).json()["data"]["status"], "awaiting_evidence")
        future = str(today + timedelta(days=1))
        bad_dates = {"query": "店铺汇总", "context": {"date_start": future, "date_end": future}}
        self.assertEqual(self.client.post(API, json=bad_dates).status_code, 422)
        self.assertEqual(self.client.post(API, json={**body, "store_id": "OTHER"}).json()["data"]["status"],
                         "store_unavailable")
        self.assertEqual(self.post("库存", child_asin="B0UNKNOWN1")["status"], "invalid_scope")
        with patch("ai_mcp_routes.load_evidence") as source:
            self.assertEqual(self.post("写入广告设置")["status"], "unsupported_query")
            self.assertEqual(self.post("流量反查")["status"], "contract_unavailable")
            self.assertEqual(self.post("关键词去重")["status"], "contract_unavailable")
            self.assertEqual(self.post("库存")["required_fields"], ["child_asin"])
            source.assert_not_called()
        self.bundle.unlink()
        self.assertEqual(self.post("店铺汇总")["status"], "awaiting_data")
