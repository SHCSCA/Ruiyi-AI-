"""Check independent report scope, discrepancy math and durable audit alerts."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import os
import unittest

from test_assemble_reconciliation import CHILD, source
from assemble_reconciliation import PACIFIC
from lingxing_openapi_probe import PRODUCT_PERFORMANCE_PATH
from reconcile_30d import ScopeError
from warehouse import DSN_ENV, connect, initialize
from warehouse_audit import audit_job, audit_status, comparison, lingxing_period
from warehouse_capture import store_sales_fact

SID = 2346
END = date(2026,11,29)
FIRST = END-timedelta(days=29)
DSN = os.environ.get("RUIYI_AUDIT_INTEGRATION_DSN")


class Provider:
    def __init__(self):
        self.requests = []

    def authenticate(self):
        return "fixture-token"

    def offset_rows(self, token, path, params):
        self.requests.append((token,path,params))
        return [{"sids":[SID],"asins":[{"sid":SID,"asin":CHILD}],"currency_code":"USD","amount":"0",
                 "order_items":60,"ads_sp_cost":"180","ads_sd_cost":"60","shared_ads_sb_cost":"40","shared_ads_sbv_cost":"20",
                 "ads_sp_sales":"1800","ads_sd_sales":"600","shared_ads_sb_sales":"400","shared_ads_sbv_sales":"100",
                 "spend":"900","ad_sales_amount":"9999"}]


class AuditTest(unittest.TestCase):
    def test_exact_threshold_negative_reference_and_missing_days(self):
        self.assertEqual(comparison("spend",Decimal("101"),100,30)["status"],"passed")
        self.assertEqual(comparison("spend",Decimal("101.0001"),100,30)["status"],"difference")
        self.assertEqual(comparison("total_sales",-90,-100,30)["error_pct"],"10.0000")
        self.assertEqual(comparison("total_orders",0,0,30)["accuracy_pct"],"100.0000")
        zero = comparison("spend",1,0,30)
        self.assertEqual((zero["reason"],zero["error_pct"]),("zero_reference_nonzero_local",None))
        self.assertEqual(comparison("spend",None,0,29)["reason"],"local_days_missing")

    def test_period_uses_one_store_all_asins_and_only_matched_ad_types(self):
        api = Provider()
        totals,digest = lingxing_period(api,SID,FIRST,END)
        self.assertEqual(totals,{"spend":300,"ad_sales":2900,"total_sales":0,"total_orders":60})
        self.assertEqual(len(digest),64)
        token,path,params = api.requests[0]
        self.assertEqual((token,path,params["sid"],params["start_date"],params["end_date"],params["is_recently_enum"]),
                         ("fixture-token",PRODUCT_PERFORMANCE_PATH,str(SID),str(FIRST),str(END),False))
        self.assertNotIn("search_value",params)

    def test_business_totals_include_all_store_asins_and_require_both_sources(self):
        now = datetime(2026,11,30,12,tzinfo=PACIFIC)
        options = {"currency":"USD","collected_from":"2026-11-30T10:00:00-08:00","collected_to":"2026-11-30T10:01:00-08:00"}
        sales = source([{"child_asin":CHILD,"value":"5.25"},{"child_asin":"B000004444","value":"-0.25"}],**options)
        orders = source([{"child_asin":CHILD,"value":2},{"child_asin":"B000004444","value":3}],**options)
        values = {"sales_amount":sales,"sales_orders":orders}
        self.assertEqual(store_sales_fact(values,"FIXTURE-US",END,now)[2:4],(Decimal(5),Decimal(5)))
        self.assertIsNone(store_sales_fact({"sales_amount":sales},"FIXTURE-US",END,now))
        with self.assertRaisesRegex(ScopeError,"币种"):
            store_sales_fact({**values,"sales_orders":{**orders,"currency":"CAD"}},"FIXTURE-US",END,now)


@unittest.skipUnless(DSN,"requires isolated PostgreSQL audit database")
class AuditPostgresTest(unittest.TestCase):
    def test_coverage_gates_provider_and_warnings_deduplicate_after_complete_import(self):
        with connect(DSN) as db:
            initialize(db)
        api = Provider()
        store = "FIXTURE-AUDIT"
        with connect(DSN) as db,db.cursor() as cursor:
            cursor.execute("INSERT INTO public.dwd_store_scope VALUES (%s,%s,%s)",(store,SID,"a"*64))
            dates = [FIRST+timedelta(days=offset) for offset in range(30)]
            for day in dates[:-1]:
                self.fill_day(cursor,store,day)
        waiting = audit_job(DSN,SID,END,api)
        self.assertEqual(waiting["status"],"awaiting_coverage")
        self.assertEqual({row["covered_days"] for row in waiting["checks"]},{29})
        self.assertEqual(api.requests,[])
        with connect(DSN) as db,db.cursor() as cursor:
            self.fill_day(cursor,store,END)
        report = audit_job(DSN,SID,END,api)
        self.assertEqual(report["status"],"difference")
        checks = {row["metric"]:row for row in report["checks"]}
        self.assertEqual((Decimal(checks["spend"]["local"]),checks["spend"]["status"]),(Decimal(300),"passed"))
        self.assertEqual(Decimal(checks["ad_sales"]["local"]),Decimal(3000))
        self.assertEqual(checks["total_sales"]["reason"],"zero_reference_nonzero_local")
        self.assertEqual(checks["total_orders"]["status"],"passed")
        self.assertEqual(audit_job(DSN,SID,END,api),report)
        found = audit_status({DSN_ENV:DSN})
        self.assertEqual(found["latest"]["status"],"difference")
        self.assertEqual({item["metric"] for item in found["alerts"]},{"ad_sales","total_sales"})
        self.assertEqual(len(found["alerts"]),2)

    @staticmethod
    def fill_day(cursor,store,day):
        stamp = datetime.combine(day+timedelta(days=1),datetime.min.time(),tzinfo=PACIFIC)
        cursor.execute("INSERT INTO public.dwd_load_day VALUES (%s,%s,%s,%s,%s,0,0)",(store,day,"a"*64,stamp,stamp))
        cursor.execute("INSERT INTO public.dwd_store_sales_daily VALUES (%s,%s,100,2,%s)",(store,day,stamp))
        for kind,spend,sales in (("SP",6,60),("SD",2,20),("SB",2,20),("SBV",2,20)):
            cursor.execute("INSERT INTO public.dwd_campaign_daily VALUES (%s,%s,%s,5,45,%s,%s,1,NULL,NULL)",
                           (store,day,kind,spend,sales))
