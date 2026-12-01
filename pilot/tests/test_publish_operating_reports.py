"""Exercise verified publication from raw captures through the existing operating APIs."""
from contextlib import redirect_stdout
import csv
from datetime import timedelta
from decimal import Decimal
import io
import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import test_verify_first_week as first_week
from app import app
from asin_matrix_routes import ENV_FILE
from lingxing_capture_batch import evidence_path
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


class OperatingReportCheckTest(unittest.TestCase):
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
