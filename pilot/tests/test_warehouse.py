"""Exercise source projection and real PostgreSQL atomicity for rolling attribution."""
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
import json
import os
import unittest

import test_verify_lingxing_rolling as fixture
from assemble_reconciliation import PACIFIC, read_json
from lingxing_capture_batch import evidence_path, plan
from reconcile_30d import ScopeError
from warehouse import DSN_ENV, LISTING_ENV, SCOPE_ENV, WarehouseUnavailable, connect, initialize, publish, warehouse_status
from warehouse_capture import capture_window

END = fixture.END
FIRST = END - timedelta(days=13)
AS_OF = END + timedelta(days=1)
TEST_DSN = os.environ.get("RUIYI_WAREHOUSE_INTEGRATION_DSN")
PROFILE = 15
CAMPAIGN = 42


class WarehouseFixture:
    def __init__(self, case):
        base = fixture.RollingVerifyTest()
        base.setUp()
        case.addCleanup(base.doCleanups)
        self.base = base
        self.scope = read_json(base.scope)
        self.listing = read_json(base.listing)
        self.now = datetime.combine(AS_OF, datetime.min.time(), tzinfo=PACIFIC) + timedelta(hours=15)

    def seed(self, *, updated=False):
        base = self.base
        target, hour = (base.second, 11) if updated else (base.first, 9)
        identity = {"profile_id":PROFILE,"campaign_id":CAMPAIGN}
        catalog = {"sp_campaign_settings":"SP", "sd_campaign_settings":"SD", "sb_campaign_settings":"SB/SBV"}
        for day, names in plan(END,14).items():
            all_sources = {}
            for name in names:
                rows, meta = [], {}
                if name in catalog:
                    meta["budget_time_basis"] = "current_query_interval"
                    rows = [{**identity,"ad_type":catalog[name],"name":"sample","state":"enabled","budget_type":"daily",
                             "budget":"10","daily_budget":"10"}]
                elif name == "sb_creative_settings":
                    meta["creative_time_basis"] = "current_query_interval"
                    rows = [{**identity,"ad_group_id":7,"ad_creative_id":17,"creative_type":"VIDEO","ad_type":"SBV"}]
                elif name in ("sp_products","sd_products"):
                    window = "7d" if name == "sp_products" else "14d"
                    meta["attribution_window_coverage"] = {f"{field}_{window}":0 for field in ("orders","units","sales")}
                    if name == "sp_products" and (not updated or day != FIRST):
                        product = base.product(day, ad_orders=3, ad_units=11) if updated and day == END else base.product(day)
                        rows = [product]
                        if day == FIRST:
                            rows.extend((base.product(day,ad_group_id=8,ad_orders=None,ad_units=2),
                                         base.product(day,ad_group_id=9,child_asin="B000004444")))
                elif name in ("sp_campaigns","sd_campaigns","sb_campaigns","sb_creative_daily") and day == END:
                    stats = {**identity,"report_date":str(day),"spend":"6.2500" if updated else "4.2500",
                             "ad_sales":"25.0000","ad_orders":2}
                    rows = [stats]
                    if name == "sb_creative_daily":
                        rows = [{**stats,"ad_group_id":7,"ad_creative_id":17}]
                        if updated:
                            rows.append({**stats,"ad_group_id":7,"ad_creative_id":18})
                elif name == "sp_search_keywords" and day == END:
                    rows = [{"target_type":"keyword","target_id":91,"campaign_id":CAMPAIGN,"ad_group_id":7,
                             "query":"rain shower","match_type":"BROAD","clicks":5,"ad_orders":None if updated else 1,
                             "ad_units":7,"spend":"2.1000","ad_sales":"9.5000"}]
                all_sources[name] = {**base.source(rows,hour),**meta}
            base.write_capture(evidence_path(target,day),day,all_sources)
        return target

    def window(self, directory, **extra):
        return capture_window(self.scope,self.listing,directory,FIRST,END,now=self.now,**extra)


class WarehouseCaptureTest(unittest.TestCase):
    def test_projection_requires_full_source_windows_and_verified_store_mapping(self):
        fx = WarehouseFixture(self)
        directory = fx.seed()
        result = fx.window(directory)
        self.assertEqual((len(result.days),len(result.ads),len(result.campaigns),len(result.search_terms)),(14,15,4,1))
        self.assertEqual({row[2] for row in result.campaigns},{"SP","SD","SB","SBV"})
        self.assertEqual(result.search_terms[0][5:7],(None,None))
        self.assertEqual(result.search_terms[0][10:15],(5,1,7,Decimal("2.1000"),Decimal("9.5000")))
        self.assertEqual(sum(row[-1] for row in result.ads),3)
        last = evidence_path(directory,END)
        payload = read_json(last)
        payload["sid"] = fixture.SID+1
        last.write_text(json.dumps(payload),encoding="utf-8")
        with self.assertRaisesRegex(ScopeError,"sid 不一致"):
            fx.window(directory)
        last.unlink()
        with self.assertRaisesRegex(ScopeError,"缺少"):
            fx.window(directory)


@unittest.skipUnless(TEST_DSN,"requires isolated PostgreSQL warehouse")
class WarehousePostgresTest(unittest.TestCase):
    def test_atomic_three_fact_publication_replay_snapshots_and_rejected_updates(self):
        import psycopg

        fx = WarehouseFixture(self)
        initial = fx.window(fx.seed())
        corrected = fx.window(fx.seed(updated=True))
        with connect(TEST_DSN) as db:
            initialize(db)
            applied = publish(db,initial)
            repeated = publish(db,initial)
        self.assertEqual(applied["snapshot"],{"status":"saved","snapshot_date":str(AS_OF),"rows":14})
        self.assertEqual(repeated["snapshot"]["status"],"already_saved")
        self.assertEqual({key:(value["changed"],value["removed"]) for key,value in repeated["facts"].items()},
                         {key:(0,0) for key in ("ads","campaigns","search_terms")})
        broken = replace(corrected,campaigns=[(*row[:7],-1,*row[8:]) for row in corrected.campaigns])
        with connect(TEST_DSN) as db:
            with self.assertRaises(psycopg.IntegrityError):
                publish(db,broken)
        with connect(TEST_DSN) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM public.dwd_ads_daily").fetchone(),(15,))
            self.assertEqual(db.execute("SELECT ad_orders,ad_units FROM public.dwd_search_term_daily").fetchone(),(1,7))
        with connect(TEST_DSN) as db:
            update = publish(db,corrected)
        self.assertEqual(update["facts"]["ads"],{"changed":1,"unchanged":12,"removed":2})
        self.assertEqual(update["facts"]["search_terms"],{"changed":1,"unchanged":0,"removed":0})
        self.assertEqual(update["snapshot"]["status"],"already_saved")
        with connect(TEST_DSN) as db:
            with self.assertRaisesRegex(ScopeError,"早于或重叠"):
                publish(db,initial)
            with self.assertRaisesRegex(ScopeError,"范围与数仓绑定不同"):
                publish(db,replace(corrected,scope_sha256="a"*64))
            newest = db.execute("SELECT ad_orders,ad_units,is_provisional FROM public.dwd_ads_daily WHERE report_date=%s",(END,)).fetchone()
            snapshots = db.execute("SELECT report_date,ad_orders,ad_units FROM public.dwd_ads_snapshot WHERE report_date IN (%s,%s) ORDER BY report_date",
                                   (FIRST,END)).fetchall()
            video = db.execute("SELECT spend FROM public.dwd_campaign_daily WHERE ad_type='SBV'").fetchone()
            current_orders = db.execute("SELECT ad_orders,ad_units FROM public.dwd_search_term_daily").fetchone()
            sources, = db.execute("SELECT day_sources FROM public.dwd_ads_snapshot_manifest").fetchone()
        self.assertEqual(newest,(3,11,True))
        self.assertEqual(snapshots,[(FIRST,None,8),(END,1,6)])
        self.assertEqual(video,(Decimal("4.2500"),))
        self.assertEqual(current_orders,(None,7))
        self.assertEqual(sources,{str(day):source[0] for day,source in initial.days.items()})
        status = warehouse_status({DSN_ENV:TEST_DSN,SCOPE_ENV:str(fx.base.scope),LISTING_ENV:str(fx.base.listing)})
        self.assertEqual((status["status"],status["loaded_days"],status["snapshot_days"],status["partial_campaign_days"]),("ready",14,1,1))

    def test_non_test_database_refused_before_network(self):
        with self.assertRaises(WarehouseUnavailable):
            connect("host=/unused dbname=production")
