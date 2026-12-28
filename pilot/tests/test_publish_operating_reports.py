"""Exercise verified publication from raw captures through the existing operating APIs."""
from contextlib import redirect_stdout
import csv
from datetime import datetime, timedelta
from decimal import Decimal
import io
import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import test_verify_first_week as first_week
from w7_legacy_http import app
from asin_matrix_routes import ENV_FILE
from fba_snapshot import publish_snapshot
from lingxing_capture_batch import day_summary, evidence_path, plan
from lingxing_openapi_probe import PACIFIC
from operating_day import prepare_day, publish_operating_days
from operating_report_store import publish
from overview_evidence import DATA_ENV
from publish_operating_reports import main, rebuild
from reconcile_30d import ScopeError
from warehouse import DSN_ENV, LISTING_ENV, SCOPE_ENV, connect, initialize, store_identity

DSN = os.environ.get("RUIYI_AUDIT_INTEGRATION_DSN")


def sample(test):
    week = first_week.FirstWeekTest()
    test.addCleanup(week.doCleanups)
    week.setUp()
    children = week.scope.parent_by_child
    for day in week.scope.days:
        path = evidence_path(week.captures, day)
        payload = json.loads(path.read_bytes())
        payload["sources"]["sales_units"] = week.rolling.source([
            {"child_asin":child,"value":4} for child in children
        ],8)
        payload["sources"]["product_performance"] = week.rolling.source([
            {"child_asin":child,"total_orders":2,"total_units":4,"ad_orders":int(child == first_week.fixture.CHILD)}
            for child in children
        ],8)
        path.write_text(json.dumps(payload),encoding="utf-8")
    # Historical files in the same directory do not enter a new verified release.
    old = week.scope.start-timedelta(days=1)
    evidence_path(week.captures, old).write_text("{}",encoding="utf-8")
    week.invoke(0)
    return week


def rolling_days(week):
    rolling = week.rolling
    ads, sales, performance = (rolling.root/name for name in ("daily-ads","daily-sales","daily-performance"))
    for folder in (ads,sales,performance):
        folder.mkdir()
    blue = week.scope.end + timedelta(days=1)
    brand = blue + timedelta(days=1)
    missing = brand + timedelta(days=1)
    schedule = plan(missing,3)
    child = first_week.fixture.CHILD
    children = week.scope.parent_by_child
    now = datetime.now(PACIFIC)
    ended = now - timedelta(hours=1)

    def source(rows):
        return {"status":"records_returned" if rows else "empty_source","source_rows":len(rows),"records":rows,
                "collected_from":(ended-timedelta(seconds=1)).isoformat(),"collected_to":ended.isoformat(),
                "currency":"USD"}

    def performance_row(asin, day):
        row = {"child_asin":asin,"total_orders":3,"total_units":5,"ad_orders":1}
        if day == brand:
            row.update(ads_sp_cost="2",ads_sd_cost="0",shared_ads_sb_cost="0.25",shared_ads_sbv_cost="0.50",
                       ads_sp_sales="50",ads_sd_sales="0",shared_ads_sb_sales="6",
                       shared_ads_sbv_sales="10" if asin == child else None)
        return row

    sid = first_week.fixture.SID
    with connect(DSN) as db:
        for day,names in schedule.items():
            nodes = {name:source([]) for name in names}
            if day == brand:
                nodes["sb_campaigns"] = source([{"report_date":str(day),"clicks":3,"spend":"1.00",
                                               "ad_sales":"0","ad_orders":0,"ad_units":0}])
            ad_file = evidence_path(ads,day)
            rolling.write_capture(ad_file,day,nodes,sid=sid)
            digest = day_summary(json.loads(ad_file.read_bytes()),sid,day,names)["data_sha256"]
            db.execute("INSERT INTO public.dwd_load_day VALUES (%s,%s,%s,%s,%s,0,0)",
                       (week.scope.store,day,digest,ended-timedelta(seconds=1),ended))
            if day == missing:
                continue
            db.execute("""INSERT INTO public.dwd_ads_daily VALUES
                (%s,%s,'SP','42','7',%s,%s,120,7,2.3142,NULL,6,56.1250,true)""",
                (week.scope.store,day,child,children[child]))
            rolling.write_capture(evidence_path(sales,day),day,{
                "sales_amount":source([{"child_asin":asin,"value":"18"} for asin in children]),
            },sid=sid)
            rolling.write_capture(evidence_path(performance,day),day,{
                "product_performance":source([performance_row(asin,day) for asin in children]),
            },sid=sid)
    return (schedule,ads,sales,performance),blue,brand,missing


class OperatingReportCheckTest(unittest.TestCase):
    def test_rolling_day_uses_confirmed_zero_sales_and_matching_product_ad_totals(self):
        week = sample(self)
        directory = week.rolling.root
        day = week.scope.end + timedelta(days=1)
        captured = datetime.combine(day + timedelta(days=1),datetime.min.time(),tzinfo=PACIFIC)
        sid = first_week.fixture.SID
        children = sorted(week.scope.parent_by_child)
        paid = {"spend":"4","ad_sales":"5","ads_sp_cost":"3","ads_sd_cost":"0",
                "shared_ads_sb_cost":"1","shared_ads_sbv_cost":"0","ads_sp_sales":"4",
                "ads_sd_sales":"0","shared_ads_sb_sales":"1","shared_ads_sbv_sales":"0",
                "ad_orders":1,"ad_units":2,"ad_clicks":4}
        for aligned in (True, False):
            with self.subTest(aligned=aligned):
                inputs = plan(day,1)[day]
                nodes = {name:week.rolling.source([],8) for name in inputs}
                nodes["sales_amount"] = {**week.rolling.source(
                    [{"child_asin":children[0],"value":"12.50"}],8),"currency":"USD"}
                nodes["product_performance"] = {**week.rolling.source([
                    {**paid,"child_asin":child,"total_sales":"0" if child != children[2] else "3",
                     "ad_sales":"7" if not aligned and child == children[0] else "5",
                     "total_orders":2,"total_units":3} for child in children
                ],8),"currency":"USD"}
                for node in nodes.values():
                    node.update(collected_from=captured.isoformat(),collected_to=captured.isoformat())
                week.rolling.write_capture(evidence_path(directory,day),day,nodes,sid=sid)
                result = prepare_day(week.scope,sid,day,inputs,directory,directory,directory,captured)
                self.assertEqual(result.facts[children[0]]["total_sales"],"12.5000")
                self.assertEqual(result.facts[children[1]]["total_sales"],"0.0000")
                self.assertNotIn("total_sales",result.facts[children[2]])
                self.assertEqual(result.facts[children[0]].get("ad_clicks"),4 if aligned else None)
                self.assertEqual(result.facts[children[1]]["ad_units"],2)
                self.assertTrue(result.uses_product_ads)
                self.assertEqual(result.brand_pending,not aligned)

    def test_check_rebuilds_exact_accepted_evidence_without_connecting(self):
        week = sample(self)
        args = ["--scope",str(week.rolling.scope),"--first-week-report",str(week.output),
                "--captures",str(week.captures),"--baseline",str(week.baseline),"--check"]
        with (redirect_stdout(io.StringIO()) as output,
              patch("publish_operating_reports.publish",side_effect=AssertionError("unexpected publication"))):
            self.assertEqual(main(args),0)
        self.assertEqual(json.loads(output.getvalue()), {
            "status":"verified","end_date":str(week.scope.end),"parents":3,"business_days":30,"profit_ready_children":0,
        })
        with self.assertRaisesRegex(ScopeError,"与首周核验报告不同"):
            rebuild(week.rolling.scope.read_bytes(),week.output.read_bytes(),week.captures,
                    week.baseline.read_bytes()+b"\r\n")
        path = evidence_path(week.captures,week.scope.start)
        path.write_bytes(path.read_bytes()+b"\n")
        with self.assertRaisesRegex(ScopeError,"与首周核验报告不同"):
            rebuild(week.rolling.scope.read_bytes(),week.output.read_bytes(),week.captures,week.baseline.read_bytes())


@unittest.skipUnless(DSN, "requires isolated PostgreSQL audit database")
class OperatingReportPostgresTest(unittest.TestCase):
    def test_publication_is_atomic_idempotent_and_visible_to_all_three_pages(self):
        week = sample(self)
        package = rebuild(week.rolling.scope.read_bytes(),week.output.read_bytes(),week.captures,week.baseline.read_bytes())
        with connect(DSN) as db:
            initialize(db)
        with self.assertRaisesRegex(ScopeError,"先在试点数仓入库"):
            publish(DSN,*package)
        with connect(DSN) as db:
            db.execute("INSERT INTO public.dwd_store_scope VALUES (%s,%s,%s)",store_identity(package[0]))
        result = publish(DSN,*package)
        self.assertEqual((result["status"],result["active"]),("published",True))
        repeated = publish(DSN,*package)
        self.assertEqual(repeated,{**result,"status":"already_published"})
        with connect(DSN) as db:
            rows = db.execute("""SELECT end_date,sha256,source_sha256 FROM public.dwd_operating_report_publication
                                WHERE store_id=%s""",(week.scope.store,)).fetchall()
        self.assertEqual(rows,[(week.scope.end,result["sha256"],package[-1])])

        legacy = evidence_path(week.captures,week.scope.start-timedelta(days=1))
        env = {DSN_ENV:DSN,SCOPE_ENV:str(week.rolling.scope),LISTING_ENV:str(week.rolling.listing),
               ENV_FILE:str(legacy),DATA_ENV:str(legacy)}
        with patch.dict(os.environ,env,clear=True), TestClient(app) as client:
            matrix = client.get("/api/v1/ads/parent-matrix").json()
            self.assertEqual((matrix["status"],matrix["sales_end_date"]),("ready",str(week.scope.end)))
            parent = next(item for item in matrix["parents"] if item["advertising"]["ad_orders"])
            self.assertEqual((parent["fba_available"],parent["advertising"]["ad_orders"],
                              parent["advertising"]["ad_units"]),(6,30,90))
            self.assertIsNone(parent["settlement_gross_profit"])
            overview = client.get("/api/v1/overview/summary-cards").json()
            self.assertEqual((overview["status"],overview["end_date"]),("ready",str(week.scope.end)))
            total = next(item["value"] for item in overview["cards"] if item["metric"] == "sales")
            self.assertEqual(Decimal(total),Decimal(1800))
            for mode, count in (("orders",12),("units",24)):
                daily = client.get("/api/v1/daily/snapshot",params={"metric_mode":mode}).json()
                self.assertEqual((daily["status"],daily["report_date"]),("ready",str(week.scope.end)))
                self.assertEqual(next(item["value"] for item in daily["metrics"] if item["metric"] == mode),count)
            exported = client.get("/api/v1/daily/export",params={"store_id":week.scope.store,
                "report_date":daily["report_date"],"revision":daily["export_revision"]})
            self.assertEqual(exported.status_code,200)
            rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"),newline="")))
            sold = next(row for row in rows if row["child_asin"] == first_week.fixture.CHILD)
            self.assertEqual((sold["total_orders"],sold["total_units"],sold["ad_orders"],sold["ad_units"]),
                             ("2","4","1","3"))
            self.assertEqual(client.get("/api/v1/ads/parent-matrix",
                                       params={"store_id":"OTHER-STORE"}).json()["status"],"store_unavailable")

            inputs,sp_day,sb_day,missing = rolling_days(week)
            expected = {"status":"awaiting_business_evidence","days":{str(sp_day):"published",str(sb_day):"published"},
                        "pending":[str(missing)],"brand_pending":[str(sb_day)]}
            self.assertEqual(publish_operating_days(DSN,package[0],*inputs),expected)
            self.assertEqual(publish_operating_days(DSN,package[0],*inputs),
                             {**expected,"days":dict.fromkeys(expected["days"],"unchanged")})
            with connect(DSN) as db:
                db.execute("""UPDATE public.dwd_operating_day SET facts=facts #- ARRAY[%s,'spend']
                    WHERE store_id=%s AND report_date=%s""",(first_week.fixture.CHILD,week.scope.store,sb_day))
            self.assertEqual(publish_operating_days(DSN,package[0],*inputs),
                             {**expected,"days":{str(sp_day):"unchanged",str(sb_day):"published"}})
            with connect(DSN) as db:
                db.execute("UPDATE public.dwd_load_day SET source_sha256=%s WHERE store_id=%s AND report_date=%s",
                           ("f"*64,week.scope.store,sp_day))
            with self.assertRaisesRegex(ScopeError,"与数仓当前版本不一致"):
                publish_operating_days(DSN,package[0],*inputs)

            stores, = client.get("/api/v1/stores").json()["data"]["stores"]
            self.assertEqual(stores["end_date"],str(week.scope.end))
            self.assertEqual(stores["operating_window"],
                             {"start_date":str(week.scope.start+timedelta(days=2)),"end_date":str(sb_day)})
            overview = client.get("/api/v1/overview/summary-cards").json()
            self.assertEqual((overview["end_date"],overview["window_days"],overview["brand_allocation_pending_days"]),
                             (str(sb_day),30,1))
            total = next(item["value"] for item in overview["cards"] if item["metric"] == "sales")
            self.assertEqual(Decimal(total),Decimal(1896))
            daily = client.get("/api/v1/daily/snapshot").json()
            self.assertEqual((daily["report_date"],daily["brand_allocation_pending"]),(str(sb_day),True))
            metrics = {item["metric"]:item["value"] for item in daily["metrics"]}
            self.assertEqual((metrics["sales"],metrics["orders"],metrics["spend"],metrics["cvr"]),
                             ("108.0000",18,"16.5000",None))
            cards = client.get("/api/v1/overview/summary-cards",params={"date_preset":"custom",
                               "start_date":str(sb_day),"end_date":str(sb_day)}).json()["cards"]
            self.assertIsNone(next(card["value"] for card in cards if card["metric"] == "acos"))
            for day,ad_units in ((sp_day,"6"),(sb_day,"")):
                result = client.get("/api/v1/daily/export",params={"report_date":str(day)})
                self.assertEqual(result.status_code,200)
                rows = list(csv.DictReader(io.StringIO(result.content.decode("utf-8-sig"),newline="")))
                row = next(item for item in rows if item["child_asin"] == first_week.fixture.CHILD)
                self.assertNotIn("gross_profit",row)
                self.assertEqual((row["total_orders"],row["total_units"],row["ad_orders"],row["ad_units"]),
                                 ("3","5","",ad_units))
                self.assertEqual((row["spend"],row["ad_sales"]),("2.7500","66.0000") if day == sb_day
                                 else ("2.3142","56.1250"))
                if day == sb_day:
                    incomplete = next(item for item in rows if item["child_asin"] != first_week.fixture.CHILD)
                    self.assertEqual((incomplete["spend"],incomplete["ad_sales"]),("2.7500",""))
            with patch("daily_morning_brief.previous_business_day",return_value=sb_day):
                brief = client.get("/api/v1/daily/morning-brief").json()
            self.assertIn("108.0000",brief["brief_text"])
            self.assertIn("部分 SB/SBV 广告分摊指标待核验",brief["brief_text"])

            asins = week.scope.parent_by_child
            inactive = sorted(asins)[-1]
            shared = sorted(asins)[-2]
            child_asin = first_week.fixture.CHILD
            captured_to = datetime.combine(sb_day + timedelta(days=1), datetime.min.time(), tzinfo=PACIFIC)
            stock_path = evidence_path(week.rolling.root, sb_day)
            stock_fields = {"afn_fulfillable_quantity":61,"afn_reserved_quantity":0,"afn_inbound_working_quantity":24,
                            "afn_inbound_shipped_quantity":3,"afn_inbound_receiving_quantity":2}
            stock = [{"child_asin":asin,"scope":"selected_store","seller_sku":"sku-"+asin,**stock_fields}
                     for asin in asins]
            stock.append({"child_asin":shared,"scope":"shared_pool_pending","seller_sku":"shared",**stock_fields})
            week.rolling.write_capture(stock_path,sb_day,{
                "listing":week.rolling.source([{"child_asin":asin,"parent_asin":parent,"status":int(asin != inactive)}
                                                for asin,parent in asins.items()],8),
                "fba_inventory":{**week.rolling.source(stock,8),"stock_time_basis":"current_query_interval",
                                 "collected_from":captured_to.isoformat(),"collected_to":captured_to.isoformat()},
            },sid=first_week.fixture.SID)
            self.assertEqual(publish_snapshot(DSN,package[0],stock_path,sb_day),"published")
            self.assertEqual(publish_snapshot(DSN,package[0],stock_path,sb_day),"unchanged")
            readback = client.get("/api/v1/ads/parent-matrix").json()
            self.assertEqual(readback["inventory_captured_to"],captured_to.isoformat())
            self.assertEqual(readback["sales_end_date"],str(week.scope.end))
            children = {child["child_asin"]:child for family in readback["parents"] for child in family["children"]}
            self.assertEqual((children[child_asin]["fba_available"],children[child_asin]["fba_inbound"],
                              children[child_asin]["dos_days"]),(61,5,15))
            self.assertEqual(children[child_asin]["inventory_detail"]["avg_daily_units_30d"],"4.0667")
            self.assertIsNone(children[shared]["fba_available"])
            self.assertEqual(children[shared]["inventory_detail"]["available_blocker"],"unresolved_shared_inventory")
            self.assertFalse(children[inactive]["inventory_detail"]["listing_active"])
            self.assertEqual(client.post(f"/api/v1/asins/{inactive}/refresh-ranks",
                                         params={"store_id": week.scope.store}).json()["status"],"listing_inactive")
            with connect(DSN) as db:
                db.execute("""UPDATE public.dwd_operating_day SET facts=facts #- ARRAY[%s,'total_units']
                    WHERE store_id=%s AND report_date=%s""",(child_asin,week.scope.store,sb_day))
                saved_date, = db.execute("""SELECT matrix->>'inventory_date' FROM public.dwd_operating_report_publication
                    WHERE store_id=%s""", (week.scope.store,)).fetchone()
            self.assertEqual(saved_date,str(week.scope.inventory_date))
            detail = client.get(f"/api/v1/asins/{child_asin}/detail").json()["profile"]
            self.assertIsNone(detail["dos_days"])
            self.assertEqual(detail["inventory_detail"]["missing_sales_dates"],[str(sb_day)])
