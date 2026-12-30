"""Boundary behavior of the designated preview's intake and publication limits."""
from datetime import datetime, timezone
import os
import unittest
from unittest.mock import MagicMock, patch

import v6_deployment as deployment
import v6_mcp_brand
import v6_mcp_product
import v6_recent_terms
import v6_schedule as scheduler
from v6_sampler_identity import SAMPLER_INSTANCE


class IntakeGuards(unittest.TestCase):
    def test_each_sampler_connection_gets_its_own_visible_public_label(self):
        db=MagicMock()
        db.execute.side_effect=lambda sql,args: MagicMock(fetchone=lambda:args)
        ctx=dict(store_id=deployment.STORE.upper(),stage="preview")
        with patch.dict(os.environ,{deployment.ENV:deployment.DEPLOYMENT,"PGAPPNAME":"ruiyi-pg-live49"}):
            scheduler._identify_sampler(db,ctx)
            scheduler._identify_sampler(db,ctx)
            a,b=[x.args[1][0] for x in db.execute.call_args_list]
            self.assertNotEqual(a,b)
            self.assertRegex(a,"^"+SAMPLER_INSTANCE+"$")
            self.assertLess(len(a),63)
            scheduler._identify_sampler(db,dict(ctx,store_id="wrong"))
            scheduler._identify_sampler(db,dict(ctx,stage="verified"))
            self.assertEqual(db.execute.call_count,2)

    def test_preview_storage_defaults(self):
        with patch.dict(os.environ, {deployment.ENV:deployment.DEPLOYMENT}):
            self.assertEqual(scheduler._storage_defaults(), ("/data", 4500, 24192))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(scheduler._storage_defaults(), (".", 2800, None))
        self.assertEqual(deployment.PRODUCT_LIMIT_MIB-deployment.REPORT_LIMIT_MIB, 50)
        self.assertEqual(deployment.REPORT_LIMIT_MIB, 24142)
        self.assertEqual(deployment.HISTORY_LIMIT_MIB, 23118)
        self.assertEqual(deployment.PROJECTION_LIMIT_MIB, 23054)
        self.assertEqual(deployment.PROJECTION_RESERVE_MIB, 4628)
        self.assertEqual(deployment.PROJECTION_MIN_FREE_MIB, 4629)

    def test_product_limit_and_filesystem_floor_are_independent(self):
        policy = scheduler.Policy(storage_path="/data", min_free_mib=deployment.DATA_RESERVE_MIB,
                                  max_db_mib=deployment.PRODUCT_LIMIT_MIB)
        db = MagicMock()
        with patch.object(scheduler.shutil, "disk_usage") as usage:
            usage.return_value.free = 4500 * scheduler.MIB
            limit = deployment.PRODUCT_LIMIT_MIB * scheduler.MIB
            db.execute.return_value.fetchone.return_value = (limit-1,)
            policy.guard(db)
            usage.assert_called_once_with("/data")
            db.execute.return_value.fetchone.return_value = (limit,)
            with self.assertRaisesRegex(scheduler.StorageGuard, "database_limit"):
                policy.guard(db)
            db.execute.return_value.fetchone.return_value = (1,)
            usage.return_value.free -= 1
            with self.assertRaisesRegex(scheduler.StorageGuard, "filesystem_reserve"):
                policy.guard(db)

    def test_all_three_reports_stop_at_the_same_byte(self):
        now = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
        limit = deployment.REPORT_LIMIT_MIB * scheduler.MIB
        for report in (v6_recent_terms, v6_mcp_brand, v6_mcp_product):
            for size, expected in ((limit-3072*scheduler.MIB, 'idle'), (limit-1, 'idle'),
                                   (limit, 'capacity'), (limit+1, 'capacity')):
                with self.subTest(report=report.__name__, size=size):
                    db = MagicMock(autocommit=True)
                    db.execute.return_value.fetchone.side_effect = [(True,), (now, size)]
                    db.execute.return_value.fetchall.return_value = []
                    with patch.object(report, '_scope', return_value=('GOTONOVO-US',123,456)), \
                         patch.object(v6_recent_terms, 'next_date', return_value=None) as due:
                        self.assertEqual(report.tick(db), {'status':expected})
                        self.assertEqual(due.call_count, int(expected=='idle'))

    def test_each_live_gate_accepts_old_limit_and_blocks_at_new_limit(self):
        from v6_ad_host import _capacity, _product_capacity, _Stop
        from v6_focus_job import _capacity as focus_job
        from v6_focus_capture import _capacity as focus_capture
        from v6_focus_release import _capacity as focus_publish
        from v6_report_gaps import _capacity as recovery
        from v6_metrics import InvalidEvidence
        db=MagicMock()
        with patch.dict(os.environ,{},clear=True), patch("shutil.disk_usage") as disk:
            disk.return_value.free=6_000*scheduler.MIB
            for check,maximum,error,reason in [
                    (recovery,deployment.HISTORY_LIMIT_MIB,InvalidEvidence,"history_near_capacity"),
                    (_capacity,deployment.REPORT_LIMIT_MIB,_Stop,"database_limit"),
                    *[(guard,deployment.PRODUCT_LIMIT_MIB,_Stop,"database_limit")
                      for guard in (_product_capacity,focus_job,focus_capture,focus_publish)]]:
                limit=maximum*scheduler.MIB
                for n in (limit-3072*scheduler.MIB,limit-1):
                    db.execute.return_value.fetchone.return_value=(n,)
                    check(db)
                for n in (limit,limit+1):
                    db.execute.return_value.fetchone.return_value=(n,)
                    with self.assertRaisesRegex(error,reason):
                        check(db)
            disk.return_value.free=4_500*scheduler.MIB-1
            for check in (_capacity,focus_capture,focus_publish,focus_job):
                with self.assertRaisesRegex(_Stop,"data_reserve"):
                    check(db)

    def test_projection_and_channel_intake_keep_the_same_strict_reserves(self):
        from v6_metrics import InvalidEvidence
        from w5_publish import capacity as publish
        from w9_source_live import capacity as channel
        db = MagicMock()
        limit = 23_054 * scheduler.MIB
        floor = 4_628 * scheduler.MIB
        with patch("shutil.disk_usage") as usage:
            for check, reason in ((publish, "projection_capacity"), (channel, "collector_capacity")):
                usage.return_value.free = floor+1
                for n in (limit-3072*scheduler.MIB, limit-1):
                    db.execute.return_value.fetchone.return_value = (n,)
                    check(db)
                db.execute.return_value.fetchone.return_value = (limit,)
                with self.assertRaisesRegex(InvalidEvidence, reason):
                    check(db)
                db.execute.return_value.fetchone.return_value = (limit-1,)
                usage.return_value.free = floor
                with self.assertRaisesRegex(InvalidEvidence, reason):
                    check(db)

    def test_admin_bootstrap_keeps_its_own_history_margin(self):
        from w3_install import PREFLIGHT
        self.assertIn("pg_database_size(current_database())>=23102::bigint*1048576", PREFLIGHT)
