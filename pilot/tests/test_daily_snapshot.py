"""Exercise scoped morning snapshots and distinguish missing and zero denominators."""
import csv
import io
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import test_overview_metrics as fixture
from assemble_reconciliation import PACIFIC
from overview_evidence import DATA_ENV, DailyFact
from xiyou_rank_history import RANK_DB_ENV, write_snapshots

API = "/api/v1/daily/snapshot"
EXPORT = "/api/v1/daily/export"
ANOMALIES = "/api/v1/daily/anomalies"
PERIODS = "/api/v1/daily/period-logs"
BRIEF = "/api/v1/daily/morning-brief"
FIRST = fixture.CHILD
SECOND = "B0CHILD002"


class DailySnapshotTest(unittest.TestCase):
    def setUp(self):
        self.case = fixture.OverviewMetricsTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.client = self.case.client
        self.source = self.case.evidence
        self.path = self.case.path
        self.date = self.case.last
        self.params = {"category":"shower","parent_asin":"b0parent01"}
        self.enterContext(patch.dict(os.environ,{DATA_ENV:str(self.path)}))
        self.clock = self.enterContext(patch("daily_snapshot.datetime"))
        self.clock.now.return_value = datetime(2026,12,1,12,tzinfo=PACIFIC)

    def seed(self):
        for offset in range(8):
            day = self.date - timedelta(days=7-offset)
            if offset < 6:
                rows = ((40,5,5,4,1,1),(10,5,5,3,1,1))
            elif offset == 6:
                rows = ((80,40,8,30,4,15),(20,20,2,10,1,5))
            else:
                rows = ((200,25,20,19,5,25),(50,15,5,11,1,5))
            self.source.facts[day] = {
                child: DailyFact(total_sales=str(sales),total_orders=orders,spend=str(spend),natural_orders=natural,
                                 ad_orders=ads,ad_clicks=clicks)
                for child,(sales,orders,spend,natural,ads,clicks) in zip((FIRST,SECOND),rows)
            }
        self.path.write_text(self.source.model_dump_json(),encoding="utf-8")

    def test_yesterday_gap_and_snapshot_bases_preserve_weighted_rates(self):
        self.assertEqual(self.client.get("/daily").status_code,200)
        self.assertEqual(self.client.get(API,params=self.params).json()["status"],"awaiting_evidence")
        self.seed()
        response = self.client.get(API,params=self.params)
        self.assertEqual(response.headers["cache-control"],"no-store")
        data = response.json()
        self.assertEqual((data["report_date"],data["expected_date"],data["lag_days"],data["child_count"]),
                         ("2026-11-29","2026-11-30",1,2))
        self.assertTrue(data["provisional"])
        metrics = {item["metric"]:item for item in data["metrics"]}
        self.assertEqual([item["value"] for item in metrics.values()],
                         ["250.0000",40,"25.0000","75.00","0.83","20.00"])
        self.assertEqual((metrics["orders"]["baseline"],metrics["orders"]["change_pct"]),(60,"-33.33"))
        self.assertEqual(metrics["natural_order_share"]["change_points"],"8.33")
        self.assertEqual(metrics["cvr"]["change_points"],"-5.00")
        weekly = self.client.get(API,params={**self.params,"compare_base":"avg7"}).json()
        self.assertEqual((weekly["baseline_start_date"],weekly["baseline_end_date"]),("2026-11-22","2026-11-28"))
        self.assertEqual([item["baseline"] for item in weekly["metrics"]],
                         ["57.1429","17.14","10.0000","68.33","2.19","53.13"])
        self.assertEqual(self.client.get(API,params={**self.params,"category":"faucet"}).json()["status"],"scope_empty")
        self.assertEqual(self.client.get(API,params={**self.params,"store_id":"DEMO"}).json()["status"],"store_unavailable")

    def test_missing_click_coverage_and_zero_denominator_do_not_replace_report_date(self):
        self.seed()
        self.source.facts[self.date - timedelta(days=1)][FIRST].ad_clicks = None
        self.source.facts[self.date][FIRST].ad_clicks = 0
        self.source.facts[self.date][SECOND].ad_clicks = 0
        self.path.write_text(self.source.model_dump_json(),encoding="utf-8")
        data = self.client.get(API,params={**self.params,"compare_base":"avg7"}).json()
        self.assertEqual(data["report_date"],"2026-11-29")
        cpc,cvr = data["metrics"][-2:]
        for metric in (cpc,cvr):
            self.assertTrue(metric["input_covered"])
            self.assertEqual(metric["baseline_covered_days"],6)
            self.assertIsNone(metric["value"])
            self.assertIsNone(metric["baseline"])
        sparse = self.client.get(API,params={"category":"faucet"}).json()
        self.assertEqual(sparse["report_date"],data["report_date"])
        self.assertTrue(all(item["value"] is None for item in sparse["metrics"]))

    def test_units_mode_uses_native_quantity_without_changing_order_based_ratios(self):
        self.seed()
        for index, child in enumerate((FIRST,SECOND),1):
            self.source.facts[self.date][child].total_units = index * 28
            self.source.facts[self.date - timedelta(days=1)][child].total_units = index * 23
        self.path.write_text(self.source.model_dump_json(),encoding="utf-8")
        ordered = self.client.get(API,params=self.params).json()
        units = self.client.get(API,params={**self.params,"metric_mode":"units"}).json()
        self.assertEqual(units["report_date"],ordered["report_date"])
        self.assertEqual(units["metrics"][1]["metric"],"units")
        self.assertEqual((units["metrics"][1]["value"],units["metrics"][1]["baseline"]),(84,69))
        self.assertEqual(units["metrics"][2:],ordered["metrics"][2:])
        ledger = self.client.get(PERIODS,params={**self.params,"metric_mode":"units","limit":2}).json()
        self.assertEqual(ledger["metric_mode"],"units")
        self.assertEqual((ledger["items"][0]["units"],ledger["items"][1]["units"]),(None,84))

    def test_export_preserves_same_scope_source_quantities_and_revision(self):
        settlement = patch.dict(os.environ, {"RUIYI_ENABLE_SETTLEMENT_PROFIT": "1"})
        settlement.start()
        self.addCleanup(settlement.stop)
        self.seed()
        first = self.source.facts[self.date][FIRST]
        first.total_units, first.ad_units, first.gross_profit = 0, 8, "-1.25"
        self.source.facts[self.date][SECOND].total_orders = None
        self.path.write_text(self.source.model_dump_json(),encoding="utf-8")
        order_view = self.client.get(API,params=self.params).json()
        units_view = self.client.get(API,params={**self.params,"metric_mode":"units"}).json()
        self.assertEqual(order_view["export_revision"],units_view["export_revision"])
        params = {**self.params,"report_date":order_view["report_date"],"revision":order_view["export_revision"]}
        download = self.client.get(EXPORT,params=params)
        self.assertEqual((download.status_code,download.headers["cache-control"]),(200,"no-store"))
        self.assertEqual(download.headers["etag"],f'"{order_view["export_revision"]}"')
        self.assertIn(f'{self.date}-shower-B0PARENT01.csv"',download.headers["content-disposition"])
        self.assertTrue(download.content.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.DictReader(io.StringIO(download.content.decode("utf-8-sig"),newline="")))
        self.assertEqual([row["child_asin"] for row in rows],[FIRST,SECOND])
        present, sparse = rows
        self.assertEqual((present["report_date"],present["parent_asin"],present["currency"],present["timezone"]),
                         (str(self.date),"B0PARENT01","USD",PACIFIC.key))
        self.assertEqual([present[key] for key in ("total_orders","total_units","ad_orders","ad_units","gross_profit")],
                         ["25","0","5","8","-1.2500"])
        self.assertEqual((sparse["total_orders"],sparse["total_units"],sparse["ad_units"],sparse["natural_orders"]),
                         ("","","",""))
        self.assertIn("ad_units",sparse["missing_fields"].split("|"))
        self.assertNotIn("total_units",present["missing_fields"].split("|"))
        empty = self.client.get(EXPORT,params={"category":"faucet"})
        self.assertEqual((empty.status_code,empty.json()["status"]),(404,"awaiting_daily_evidence"))
        future = self.client.get(EXPORT,params={**self.params,"report_date":"2026-12-01"})
        self.assertEqual((future.status_code,future.json()["status"]),(404,"date_unavailable"))
        first.ad_units = 9
        self.path.write_text(self.source.model_dump_json(),encoding="utf-8")
        changed = self.client.get(EXPORT,params=params)
        self.assertEqual((changed.status_code,changed.json()["status"]),(409,"export_changed"))

    def test_anomalies_check_exact_thresholds_use_live_stock_rule_and_open_child(self):
        self.seed()
        self.clock.now.return_value = datetime(2026,11,30,12,tzinfo=PACIFIC)
        matrix = self.case.case.matrix
        matrix.inventory_date = self.date
        first, second = matrix.parents[0].children
        first.dos_days, second.dos_days = 15, 20
        self.case.case.bundle.write_text(matrix.model_dump_json(),encoding="utf-8")
        current, prior = self.source.facts[self.date], self.source.facts[self.date - timedelta(days=1)]
        current[FIRST].spend, current[SECOND].spend = "10.0008", "2.50"
        current[FIRST].natural_orders, current[FIRST].total_orders = 13, 30
        prior[FIRST].natural_orders, prior[FIRST].total_orders = 1, 3
        current[SECOND].natural_orders, current[SECOND].total_orders = 5, 10
        self.path.write_text(self.source.model_dump_json(),encoding="utf-8")

        response = self.client.get(ANOMALIES,params=self.params)
        self.assertEqual(response.headers["cache-control"],"no-store")
        data = response.json()
        self.assertEqual((data["status"],data["report_date"],data["baseline_date"]),("ready","2026-11-29","2026-11-28"))
        self.assertEqual(data["coverage"],{"inventory":2,"spend":2,"natural_order_share":2})
        stock, spend, natural = data["items"]
        self.assertEqual([row["type"] for row in data["items"]],
                         ["LOW_STOCK_CRIT","SPEND_JUMP","NATURAL_SHARE_CHANGE"])
        self.assertEqual(stock["evidence"]["threshold_days"],20)
        self.assertEqual(spend["evidence"]["change_pct"],"25.01")
        self.assertTrue(spend["evidence"]["provisional"])
        self.assertEqual(natural["evidence"]["change_points"],"10.00")
        for row in data["items"]:
            self.assertEqual(row["drawer_id"], FIRST)
            self.assertEqual(parse_qs(urlparse(row["target_url"]).query)["detail"],[FIRST])
            self.assertIn("领星 MCP",row["diagnosis_prompt"])
            self.assertIn("西柚 MCP",row["diagnosis_prompt"])

        store = {"store_id":matrix.store_id}
        rules = self.client.get("/api/v1/rules",params=store).json()["rules"]
        rules["inventory_dos_alerts"]["crit_days"] = 15
        self.assertEqual(self.client.put("/api/v1/rules",params=store,json=rules).status_code,200)
        self.assertEqual([row["type"] for row in self.client.get(ANOMALIES,params=self.params).json()["items"]],
                         ["SPEND_JUMP","NATURAL_SHARE_CHANGE"])

    def test_anomalies_never_substitute_an_old_day_and_report_missing_coverage(self):
        self.seed()
        matrix = self.case.case.matrix
        matrix.inventory_date = self.date - timedelta(days=1)
        self.case.case.bundle.write_text(matrix.model_dump_json(),encoding="utf-8")
        late = self.client.get(ANOMALIES,params=self.params).json()
        self.assertEqual((late["status"],late["report_date"],late["items"]),("awaiting_daily_evidence","2026-11-30",[]))

        self.clock.now.return_value = datetime(2026,11,30,12,tzinfo=PACIFIC)
        current, prior = self.source.facts[self.date], self.source.facts[self.date - timedelta(days=1)]
        prior[FIRST].spend = "0"
        current[FIRST].total_orders = 0
        current[SECOND].spend = None
        current[SECOND].natural_orders = 0
        self.path.write_text(self.source.model_dump_json(),encoding="utf-8")
        partial = self.client.get(ANOMALIES,params=self.params).json()
        self.assertEqual(partial["status"],"partial")
        self.assertEqual(partial["coverage"],{"inventory":0,"spend":0,"natural_order_share":1})
        only, = partial["items"]
        self.assertEqual((only["child_asin"],only["type"],only["evidence"]["change_points"]),
                         (SECOND,"NATURAL_SHARE_CHANGE","-50.00"))
        empty = self.client.get(ANOMALIES,params={**self.params,"category":"faucet"}).json()
        self.assertEqual((empty["status"],empty["items"]),("scope_empty",[]))

        matrix.inventory_date = self.date
        self.case.case.bundle.write_text(matrix.model_dump_json(),encoding="utf-8")
        self.path.unlink()
        stock = self.client.get(ANOMALIES,params=self.params).json()
        self.assertEqual((stock["status"],stock["daily_evidence_status"]),("partial","awaiting_evidence"))
        self.assertTrue(any(row["type"] == "LOW_STOCK_CRIT" for row in stock["items"]))

    def seed_ledger(self):
        self.seed()
        for rows in self.source.facts.values():
            rows[FIRST].ad_sales, rows[SECOND].ad_sales = "20.0000", "10.0000"
            rows[FIRST].gross_profit, rows[SECOND].gross_profit = "3.1200", "-5.1200"
        self.path.write_text(self.source.model_dump_json(),encoding="utf-8")

    def test_period_ledger_recomputes_ratios_keeps_closed_dates_and_preserves_profit_sign(self):
        self.seed_ledger()
        response = self.client.get(PERIODS,params={**self.params,"granularity":"week"})
        self.assertEqual(response.headers["cache-control"],"no-store")
        data = response.json()
        self.assertEqual((data["status"],data["cutoff_date"],data["limit"]),("ready","2026-11-30",6))
        self.assertEqual(data["profit_basis"]["field"],"grossProfit")
        self.assertEqual(data["profit_basis"]["order_status"],"Disbursed")
        current, prior = data["items"][:2]
        self.assertEqual([current[k] for k in ("start_date","end_date","calendar_end_date","period_to_date","days","observed_days")],
                         ["2026-11-30","2026-11-30","2026-12-06",True,1,0])
        self.assertIsNone(current["spend"])
        self.assertEqual([prior[k] for k in ("start_date","end_date","period_to_date","days","observed_days","provisional")],
                         ["2026-11-23","2026-11-29",False,7,7,True])
        metrics = ("sales","orders","natural_order_share","spend","ad_clicks","cpc","ad_orders","cvr","acos","roas","tacos","settlement_profit")
        self.assertEqual([prior[k] for k in metrics],
                         ["600.0000",150,"70.00","85.0000",60,"1.42",21,"35.00","40.48","2.47","14.17","-14.0000"])
        self.assertEqual(set(prior["covered_days"].values()),{7})
        daily = self.client.get(PERIODS,params=self.params).json()
        self.assertEqual((daily["granularity"],len(daily["items"]),daily["items"][1]["ad_clicks"]),("day",14,30))
        monthly = self.client.get(PERIODS,params={**self.params,"granularity":"month"}).json()
        self.assertEqual(len(monthly["items"]),6)
        november = monthly["items"][0]
        self.assertEqual((november["start_date"],november["end_date"],november["covered_days"]["sales"],november["sales"]),
                         ("2026-11-01","2026-11-30",8,None))
        self.assertEqual(self.client.get(PERIODS,params={**self.params,"limit":1}).json()["status"],"awaiting_daily_evidence")

    def test_selected_period_cards_follow_ledger_granularity_and_end_date(self):
        self.seed_ledger()
        base = {**self.params, "start_date": "2026-11-22", "end_date": "2026-11-29", "compare_base": "t2"}
        expected = {
            "day": ("2026-11-29", 1, "250.0000", 40),
            "week": ("2026-11-23", 7, "600.0000", 150),
            "month": ("2026-11-22", 8, "650.0000", 160),
        }
        for granularity, (start, days, sales, orders) in expected.items():
            with self.subTest(granularity=granularity):
                data = self.client.get(PERIODS, params={**base, "granularity": granularity}).json()
                selected = data["selected_period"]
                metrics = {item["metric"]: item["value"] for item in selected["metrics"]}
                self.assertEqual((selected["start_date"], selected["end_date"], selected["days"]),
                                 (start, base["end_date"], days))
                self.assertEqual((metrics["sales"], metrics["orders"]), (sales, orders))
                self.assertEqual(metrics["cpc"], data["items"][0]["cpc"])

    def test_period_ledger_checks_profit_status_evidence_gaps_and_calendar_boundaries(self):
        self.seed_ledger()
        self.source.settlement_status = "DisbursedAndPreSettled"
        self.source.facts[self.date][FIRST].ad_sales = None
        for row in self.source.facts[self.date].values():
            row.ad_clicks = 0
        self.path.write_text(self.source.model_dump_json(),encoding="utf-8")
        data = self.client.get(PERIODS,params={**self.params,"limit":2}).json()
        row = data["items"][1]
        self.assertEqual((row["ad_clicks"],row["cpc"],row["cvr"],row["acos"],row["settlement_profit"]),(0,None,None,None,None))
        self.assertIsNone(row["roas"])
        self.assertEqual([row["covered_days"][k] for k in ("cpc","cvr","acos","settlement_profit")],[1,1,0,0])
        self.assertIsNone(data["profit_basis"]["order_status"])
        self.assertEqual(self.client.get(PERIODS,params={**self.params,"category":"faucet"}).json()["status"],"scope_empty")
        month_params = {**self.params, "granularity": "month"}
        self.assertEqual(self.client.get(PERIODS, params={**month_params, "limit": 13}).status_code, 200)
        self.assertEqual(self.client.get(PERIODS, params={**month_params, "limit": 14}).status_code, 422)
        self.assertEqual(self.client.get(PERIODS,params={**self.params,"limit":0}).status_code,422)
        self.assertEqual(self.client.get(PERIODS,params={**self.params,"granularity":"quarter"}).status_code,422)

        self.clock.now.return_value = datetime(2024,4,2,12,tzinfo=PACIFIC)
        data = self.client.get(PERIODS,params={**self.params,"granularity":"month","limit":3}).json()
        april, march, february = data["items"]
        self.assertEqual((april["end_date"],april["calendar_end_date"],april["period_to_date"]),("2024-04-01","2024-04-30",True))
        self.assertEqual((march["days"],february["end_date"],february["days"]),(31,"2024-02-29",29))

    def publish_brief_ranks(self, snapshots):
        matrix = self.case.case.matrix
        matrix.parents[0].children[0].rank_keywords = ["rain shower"]
        self.case.case.bundle.write_text(matrix.model_dump_json(),encoding="utf-8")
        rank_file = self.path.with_name("brief-ranks.sqlite3")
        self.enterContext(patch.dict(os.environ,{RANK_DB_ENV:str(rank_file)}))
        stamp = datetime(2026,12,1,12,tzinfo=timezone.utc)
        write_snapshots(rank_file,FIRST,"rain shower",snapshots,stamp)
        write_snapshots(rank_file,FIRST,"unbound term",snapshots,stamp)
        write_snapshots(rank_file,SECOND,"rain shower",snapshots,stamp)
        return rank_file

    def test_morning_brief_composes_same_day_lingxing_alerts_and_scoped_xiyou_moves(self):
        self.seed()
        self.clock.now.return_value = datetime(2026,11,30,12,tzinfo=PACIFIC)
        self.case.case.matrix.inventory_date = self.date
        prior = self.date - timedelta(days=1)
        self.publish_brief_ranks({(self.date,"organic"):(10,"or",1),(prior,"organic"):(30,"or",3),
                                 (self.date,"advertising"):(50,"sp",5),(prior,"advertising"):(15,"sb",2),
                                 (self.date - timedelta(days=7),"organic"):(80,"or",8)})
        with patch("xiyou_rank_history.refresh_daily",side_effect=AssertionError("unexpected provider call")), \
             patch("xiyou_rank_history.live_read",side_effect=AssertionError("unexpected provider call")):
            response = self.client.get(BRIEF,params=self.params)
        self.assertEqual(response.headers["cache-control"],"no-store")
        data = response.json()
        self.assertEqual((data["status"],data["report_date"],data["baseline_date"],data["metrics_ready"]),
                         ("ready","2026-11-29","2026-11-28",6))
        self.assertEqual(data["ranking"],{"status":"ready","compared_series":2,"configured_series":2})
        text = data["brief_text"]
        self.assertIn("总销售额  USD 250.0000",text)
        self.assertIn("自然单占比  75.00%（较前一日 +8.33 个百分点）",text)
        self.assertIn("B0CHILD001  FBA 可售 15 天",text)
        self.assertIn("广告位 15 → 50（下降 35 位）",text)
        self.assertIn("自然位 30 → 10（上升 20 位）",text)
        self.assertNotIn("80 → 10",text)
        self.assertNotIn("unbound term",text)
        self.assertNotIn("B0CHILD002 · rain shower",text)
        self.assertLess(text.index("广告位 15"),text.index("自然位 30"))

    def test_morning_brief_preserves_missing_sections_and_never_uses_stale_yesterday(self):
        self.seed()
        matrix = self.case.case.matrix
        matrix.inventory_date = self.date
        self.case.case.bundle.write_text(matrix.model_dump_json(),encoding="utf-8")
        no_brief = self.client.get(BRIEF,params=self.params).json()
        self.assertEqual((no_brief["status"],no_brief["brief_text"]),("awaiting_daily_evidence",None))
        day = self.date + timedelta(days=1)
        rank_file = self.publish_brief_ranks({(day,"organic"):(17,"or",2),(self.date,"organic"):(17,"or",2)})
        partial = self.client.get(BRIEF,params=self.params).json()
        self.assertEqual((partial["status"],partial["report_date"],partial["metrics_ready"]),("partial","2026-11-30",0))
        self.assertEqual(partial["ranking"],{"status":"partial","compared_series":1,"configured_series":2})
        self.assertIn("总销售额  —（证据待补）",partial["brief_text"])
        self.assertIn("可比排名持平，其余排名待补。",partial["brief_text"])
        self.assertNotIn("250.0000",partial["brief_text"])
        self.assertIsNone(self.client.get(BRIEF,params={**self.params,"category":"faucet"}).json()["brief_text"])
        rank_file.write_bytes(b"invalid sqlite")
        self.clock.now.return_value = datetime(2026,11,30,12,tzinfo=PACIFIC)
        corrupt = self.client.get(BRIEF,params=self.params).json()
        self.assertEqual((corrupt["status"],corrupt["ranking"]["status"]),("partial","history_unavailable"))
        self.assertIn("排名快照暂不可读。",corrupt["brief_text"])
        self.assertIn("总销售额  USD 250.0000",corrupt["brief_text"])
