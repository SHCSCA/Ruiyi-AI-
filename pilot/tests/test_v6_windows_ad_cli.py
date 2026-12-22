"""CLI boundaries only. No PG connection, credential read, or upstream client."""
from contextlib import redirect_stdout
from io import StringIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import v6_ad_backfill as history
from v6_metrics import InvalidEvidence
import v6_schedule as schedule


ADS = ["--ad-ids", "6", "--profile-id", "77"]
BACKFILL = [*ADS, "--start-date", "2026-12-06", "--end-date", "2026-12-07",
            "--storage-path", "/fixture", "--max-db-mib", "5120"]
PIN = ["--plan-sha256", "b"*64]


class WindowsAdCLI(unittest.TestCase):
    def setUp(self):
        self.os = SimpleNamespace(name="nt", environ={})
        self.enterContext(patch.object(schedule, "os", self.os))
        self.connect = self.enterContext(patch.object(schedule, "connect"))
        self.history_connect = self.enterContext(patch.object(history, "connect"))
        self.session = self.enterContext(patch.object(schedule, "api_session"))
        self.transport = self.enterContext(patch.object(schedule, "_connection"))
        self.lock = self.enterContext(patch.object(schedule, "_lock"))
        self.queue = self.enterContext(patch.object(schedule.queue, "enqueue_many"))
        self.stdin = self.enterContext(patch.object(schedule.sys, "stdin", StringIO("private fixture")))
        self.addCleanup(self.session.assert_not_called)
        self.addCleanup(self.queue.assert_not_called)
        self.addCleanup(self.lock.assert_not_called)

    def blocked(self, module, argv, expected):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(module.main(argv),expected)
        self.assertEqual(json.loads(output.getvalue()),
                         {"status":"blocked","reason":"ad_collection_server_only"})
        self.assertEqual(self.stdin.tell(),0)
        self.connect.assert_not_called()
        self.history_connect.assert_not_called()
        self.transport.assert_not_called()

    def test_windows_blocks_both_schedulers_before_pg_or_relay(self):
        for flags in (["--connector","direct"],["--connector","relay"],["--connector","relay","--relay-stdin"]):
            for mode in ("once","run"):
                with self.subTest(flags=flags,mode=mode):
                    self.blocked(schedule,[mode,*ADS,*flags],2)
            self.blocked(history,["run",*BACKFILL,*PIN,*flags],1)

    def test_connector_entrypoints_stop_before_capture_locks_and_queue(self):
        policy=schedule.Policy("77",(6,))
        job=SimpleNamespace(policy=policy)
        for connector in ("direct","relay"):
            with self.assertRaisesRegex(InvalidEvidence,"ad_collection_server_only"):
                schedule._drive(MagicMock(),{},policy,{"connector":connector},MagicMock(),once=True)
            with self.assertRaisesRegex(InvalidEvidence,"ad_collection_server_only"):
                history._execute(MagicMock(),job,SimpleNamespace(action="run",connector=connector))
        self.transport.assert_not_called()

    def test_windows_product_only_runs_still_dispatch_without_advertising(self):
        with patch.object(schedule,"binding",return_value={}), patch.object(schedule,"_drive",return_value=0) as drive:
            for mode in ("once","run"):
                self.assertEqual(schedule.main([mode,"--connector","direct"]),0)
                self.assertEqual(drive.call_args.args[2].ads,())
                self.assertIsNone(drive.call_args.args[4])
                self.assertEqual(drive.call_args.kwargs["once"],mode=="once")
        self.assertEqual(self.connect.call_count,2)
        self.assertEqual(self.transport.call_count,2)

    def test_windows_read_plans_and_existing_recovery_remain_available(self):
        with patch.object(schedule,"binding",return_value={}),patch.object(schedule,"_now"), \
                patch.object(schedule.Policy,"guard"),patch.object(schedule,"schedule",return_value=((),(),(),{})) as plan, \
                patch.object(schedule,"recover",return_value={"status":"requeued"}) as recover, \
                patch.object(history,"_execute",return_value=({"status":"fixture"},0)) as execute,redirect_stdout(StringIO()):
            self.assertEqual(schedule.main(["plan",*ADS]),0)
            self.assertTrue(plan.call_args.kwargs["audit"])
            self.assertEqual(schedule.main(["recover",*ADS,"--task","c"*64]),0)
            recover.assert_called_once()
            self.assertEqual(history.main(["plan",*BACKFILL]),0)
            self.assertEqual(execute.call_args.args[2].action,"plan")
            self.assertEqual(history.main(["recover",*BACKFILL,*PIN,"--task","d"*64]),0)
            self.assertEqual(execute.call_args.args[2].action,"recover")
        self.transport.assert_not_called()

    def test_server_keeps_advertising_modes_and_connector_selection(self):
        self.os.name="posix"
        with patch.object(schedule,"binding",return_value={}),patch.object(schedule,"_drive",return_value=0) as drive, \
                patch.object(history,"_execute",return_value=({"status":"fixture"},0)) as execute,redirect_stdout(StringIO()):
            for connector in ("direct","relay"):
                for mode in ("once","run"):
                    self.assertEqual(schedule.main([mode,*ADS,"--connector",connector]),0)
                    self.assertIsNotNone(drive.call_args.args[4])
                    self.assertEqual(drive.call_args.args[2].ads,(6,))
                    self.assertEqual(self.transport.call_args.args[0].connector,connector)
                self.assertEqual(history.main(["run",*BACKFILL,*PIN,"--connector",connector]),0)
                self.assertEqual(execute.call_args.args[2].connector,connector)
