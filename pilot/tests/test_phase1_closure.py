import unittest
from decimal import Decimal
from contextlib import closing
from datetime import date
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

import annual_workbench
from verify_lingxing_parity import amounts, Comparisons


class ClosureTests(unittest.TestCase):
    def test_distinct_sales_and_ad_scopes(self):
        def row(child, sales, orders, units, spend, attributed, clicks, ad_orders):
            return dict(child_asin=child,total_sales=sales,total_orders=orders,total_units=units,spend=spend,
                        ad_sales=attributed,ad_clicks=clicks,ad_orders=ad_orders,ad_units=ad_orders)
        actual = amounts([row("a","105.19",10,12,"4.95","14.00",8,2),row("b","99.80",6,7,"9","12",4,1)],{"a"})
        self.assertEqual(actual["sales"],Decimal("204.99"))
        self.assertEqual(actual["units"],19)
        self.assertEqual(actual["acos"],Decimal("35.36"))
        self.assertEqual(actual["tacos"],Decimal("4.71"))
        self.assertEqual(actual["natural_order_share"],80)
        self.assertEqual(actual["cpc"],Decimal(".62"))

    def test_missing_evidence_cannot_match_zero(self):
        result=Comparisons()
        result.check("金额","缺少",None,Decimal(0))
        self.assertEqual(result.failed["金额"],1)
        result.check("金额","分","0.0100",Decimal(".01"))
        self.assertEqual(result.failed["金额"],1)

    def test_both_shells_load_shared_date_presets(self):
        from v5_workspace import workbench
        import product_workbench_routes as products
        with patch.object(products,"scoped_matrix",return_value=("scope_empty",None)), patch.object(annual_workbench,"source",return_value=None):
            for html in (workbench().body,products.directory().body):
                self.assertIn(b'/v5-shell.js',html)
        shell=(Path(__file__).parents[1]/"static"/"v5-shell.js").read_text(encoding="utf-8")
        for key in ('yesterday','this_month','last_month','annual','custom'):
            self.assertIn(key,shell)

    def test_shell_clock_static_assets_and_private_data_have_separate_contracts(self):
        from datetime import datetime
        from fastapi.testclient import TestClient
        from w7_legacy_http import app
        import sync_status
        import v5_workspace
        with TestClient(app) as client, patch.object(sync_status, "xiyou_status", return_value={"business_date":"2000-01-01"}):
            response = client.get("/api/v1/sync/status")
            data = response.json()
            observed = datetime.fromisoformat(data["server_time"])
            self.assertEqual(str(observed.astimezone(sync_status.PACIFIC).date()), data["business_date"])
            self.assertEqual(response.headers["cache-control"], "no-store")
            shell = client.get("/workbench").text
            self.assertNotIn('href="https://fonts.googleapis.com', shell)
            self.assertNotIn('src="/v5-assets/tailwind', shell)
            css = "/v5-assets/workbench-" + v5_workspace.CSS_VERSION + ".css"
            self.assertIn(css, shell)
            self.assertIn("immutable", client.get(css).headers["cache-control"])
            asset = client.get("/v5-shell.js")
            self.assertEqual(client.get("/v5-shell.js", headers={"If-None-Match":asset.headers["etag"]}).status_code, 304)
            self.assertIn("sidebarPacificClock", shell)

    def test_direct_sales_requires_product_spend_and_same_sku_attribution(self):
        from publish_annual_workbench import verified_direct_sales
        row = dict(spend="10.00", ads_sp_cost="8", ads_sd_cost="2", shared_ads_sb_cost="0", shared_ads_sbv_cost="0")
        parts = {"sp": [("8.00", "19.43")], "sd": [(2, "2.59")]}
        self.assertEqual(verified_direct_sales(row, parts), Decimal("22.02"))
        self.assertIsNone(verified_direct_sales(dict(row, shared_ads_sb_cost="1"), parts))
        self.assertIsNone(verified_direct_sales(row, {"sp": [("8", "19.43")]}))
        self.assertIsNone(verified_direct_sales(row, dict(parts, sd=[(2, None)])))
        self.assertIsNone(verified_direct_sales(row, dict(parts, sd=[(8, "2.59")])))

    def test_rank_latest_independent_of_selected_range_and_by_rank_type(self):
        from xiyou_rank_history import latest_rank_records, SCHEMA
        with TemporaryDirectory() as root:
            path = Path(root) / "ranks.sqlite"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(SCHEMA)
                for kind, day, rank in (("organic","2026-12-02",81),("organic","2026-12-03",75),
                                        ("advertising","2026-12-02",19),("advertising","2026-12-08",2)):
                    db.execute("INSERT INTO rank_snapshots VALUES(?,?,?,?,?,?,?,?,?)",
                               ("US","B0F2YYR78B","faucet",kind,day,day,rank,"p1",1))
            result = latest_rank_records(path, "B0F2YYR78B", ["faucet"], date(2026,12,7))
        self.assertEqual(result["faucet"]["organic"], {"rank_date":"2026-12-03","rank":75})
        self.assertEqual(result["faucet"]["advertising"], {"rank_date":"2026-12-02","rank":19})

    def test_ad_group_name_retains_full_identity(self):
        from collect_ad_group_names import collect
        api = SimpleNamespace(authenticate=lambda:"mock",
                              ad_settings_rows=lambda token,path,sid:[
                                  {"profile_id":65722,"campaign_id":99111,"ad_group_id":83849849585,
                                   "name":"真实广告组"}])
        result = collect(api, 6508)
        self.assertEqual(result["names"]["SB/65722/99111/83849849585"], "真实广告组")
        self.assertEqual(len(result["names"]),3)
