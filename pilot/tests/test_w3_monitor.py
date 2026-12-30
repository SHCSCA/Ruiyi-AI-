"""W3 monitor contract and failure-mode checks. No service or provider calls."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import w3_monitor as monitor
import w3_monitor_host as host
import w3_monitor_schedule as schedule
from v6_ad_routes import Batch
from v6_deployment import DATA_RESERVE_MIB, HISTORY_LIMIT_MIB
from v6_metrics import PT


BASE = "/api/v2/admin/audit/"
DAY = date(2026, 12, 22)
NOW = datetime(2026, 12, 22, 9, 1, tzinfo=PT)
SHOP = monitor.STORE.upper()
SCOPE = dict(store_id=SHOP, sid=1234, scope_id="audit-scope", release_id=1_000_000_007,
             stage="preview", release_kind="focus", published=NOW,
             first=DAY - timedelta(days=10), last=DAY)


class MonitorSignals(TestCase):
    def test_different_boundaries_and_missing_host(self):
        size = HISTORY_LIMIT_MIB * monitor.MIB
        free = DATA_RESERVE_MIB * monitor.MIB
        edge = monitor._capacity(size, (free * 2, free))
        self.assertEqual(edge["history"]["state"], "blocked")
        self.assertEqual(edge["disk"]["state"], "near")
        over = monitor._capacity(size - 1, (free * 2, free - 1))
        self.assertEqual(over["history"]["remaining_bytes"], 1)
        self.assertEqual(over["disk"]["state"], "blocked")
        unknown = monitor._capacity(size, (None, None))
        self.assertEqual(unknown["disk"]["state"], "unknown")
        self.assertIsNone(unknown["disk"]["remaining_bytes"])

    def test_live_timer_and_exit_require_own_heartbeat_and_bound_server(self):
        sample = ("192.0.2.5 123 192.0.2.10 22\nMounted on 1B-blocks Avail\n"
                  "/data 900 70\n/data 900 70\n\n---\n"
                  "Id=ruiyi-focus-product.timer\nLoadState=loaded\nActiveState=active\n"
                  "LastTriggerUSec=Tue 2026-12-22 17:22:00 UTC\n\n"
                  "Id=ruiyi-focus-product.service\nLoadState=loaded\nResult=success\n")
        timers, space = host._remote_info(sample, "192.0.2.10")
        self.assertEqual(space, (900, 70))
        self.assertEqual(timers["focus-product"]["last_trigger"].hour, 17)
        self.assertIsNone(timers["focus-product"]["success"])
        self.assertIsNone(timers["openapi-ads"]["timer"])
        self.assertEqual(host._remote_info(sample, "192.0.2.20"), ({}, (None, None)))
        self.assertEqual(host._remote_info(sample.replace("/data 900", "/ 900"),
                                           "192.0.2.10")[1], (None, None))

    def test_six_jobs_preserve_unreceived_days_and_manual_idle(self):
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = []
        db.execute.return_value.fetchone.return_value = None
        ctx = dict(SCOPE, first=DAY-timedelta(days=90),
                   batches={DAY-timedelta(days=n): str(n) for n in (0, 1, 2)})
        jobs = {row["key"]: row["proof"] for row in schedule.read(db, ctx, "123", NOW)}
        self.assertEqual(len(jobs), 6)
        self.assertEqual(jobs["product-review"]["review_state"], "none")
        self.assertEqual(jobs["openapi-ads"]["received"], [])
        self.assertEqual(jobs["focus-recheck"]["expected"],
                         [DAY-timedelta(days=n+1) for n in (3, 8, 15, 30, 60)])
        self.assertEqual(schedule._run_day("focus-product", NOW.replace(hour=0)), DAY-timedelta(days=1))
        self.assertEqual(schedule._run_day("focus-product", NOW.replace(hour=0, minute=22)), DAY)
        self.assertEqual(schedule._run_day("focus-recheck", NOW.replace(hour=18, minute=35)), DAY)

    def test_review_day_changes_at_seven_beijing_in_winter_and_summer(self):
        from zoneinfo import ZoneInfo
        for d in (date(2026,12,30),date(2027,6,17)):
            now=datetime(d.year,d.month,d.day,7,0,tzinfo=ZoneInfo("Asia/Shanghai"))
            self.assertEqual(schedule._run_day("focus-recheck",now),d-timedelta(days=1))
            self.assertEqual(schedule._run_day("focus-recheck",now-timedelta(seconds=1)),d-timedelta(days=2))
        self.assertIn("07:00",host.JOBS["focus-recheck"][1])

    def test_cooldown_lower_bound_never_overrides_provider(self):
        db = MagicMock()
        future = NOW + timedelta(hours=8)
        db.execute.return_value.fetchone.return_value = (NOW, future, NOW)
        info = monitor._cooled(db, SCOPE, NOW, True)
        self.assertEqual(info["retry_at"], future)
        self.assertFalse(info["may_request"])
        db.execute.return_value.fetchone.return_value = (None, None, NOW)
        self.assertEqual(monitor._cooled(db, SCOPE, NOW, True)["retry_at"], NOW+timedelta(hours=6))
        db.execute.return_value.fetchone.return_value = (None, None, None)
        self.assertFalse(monitor._cooled(db, SCOPE, NOW, False)["may_request"])
        self.assertFalse(monitor._cooled(db, SCOPE, NOW+timedelta(days=1), True)["may_request"])
        self.assertTrue(monitor._cooled(db, SCOPE, NOW, True)["may_request"])

    def test_rejection_window_uses_only_matching_scope_and_clock(self):
        db = MagicMock()
        reject = monitor.rejection
        slot = datetime(2026, 12, 22, 10, 0, 3, tzinfo=timezone.utc)
        event = slot + timedelta(minutes=6)
        job = reject.Job(1, SCOPE["sid"], str(DAY), "123", sponsored_type="sp", operate_type="keywords")
        scope = reject._scope(job)
        key = reject.Task(SHOP, job.path, scope, DAY, "intraday", slot).task_key
        record = (DAY,"keywords",scope,key,slot,event,event,1,102,"parameter","message")
        db.execute.return_value.fetchall.return_value = [
            record, (*record[:3],"wrong-key",*record[4:]), (*record[:6],NOW+timedelta(seconds=1),*record[7:])
        ]
        self.assertEqual(monitor._rejections(db, SCOPE, "123"), dict(count=1,first=event,last=event))
        self.assertEqual(monitor._rejections(db, SCOPE, "124")["count"], 0)


class MonitorRoutes(TestCase):
    def setUp(self):
        self.user = SimpleNamespace(role="admin")
        app = FastAPI()
        app.state.pc_on_pg_host = True

        @app.middleware("http")
        async def account(request, call_next):
            request.state.principal = self.user
            return await call_next(request)

        app.include_router(monitor.router)
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict("os.environ", {monitor.ENV: monitor.DEPLOYMENT,
                                                   "RUIYI_W3_TEMPLATE_ONCE": "0"}))
        self.enterContext(patch.object(monitor.focus, "independent", return_value=True))
        self.enterContext(patch.object(monitor.focus, "data_scope", return_value=SCOPE["scope_id"]))
        self.enterContext(patch.object(monitor, "current", return_value=SCOPE))
        self.enterContext(patch.object(monitor, "advertising", return_value=SCOPE))
        self.enterContext(patch.object(monitor, "bound", return_value=(SHOP, 1234, "123")))
        self.db = MagicMock()
        self.db.info.dbname = monitor.DATABASE
        self.db.execute.return_value.fetchone.return_value = (NOW, "192.0.2.10", monitor.MIB)
        self.db.execute.return_value.fetchall.return_value = []
        self.db.__enter__.return_value = self.db
        self.connect = self.enterContext(patch.object(monitor, "connect", return_value=self.db))
        self.observe = self.enterContext(patch.object(host, "observe", return_value=({}, (None, None))))
        self.enterContext(patch.object(schedule, "read", return_value=[dict(key=key) for key in host.JOBS]))
        self.enterContext(patch.object(monitor, "_cooled", return_value=None))

    def test_enforced_roles_paused_gate_and_only_one_w2_request(self):
        worker = self.enterContext(patch.object(monitor.once, "trigger", new_callable=AsyncMock))
        worker.return_value = {"status":"no_verified_gap"}
        params = dict(store_id=SHOP, release_id=SCOPE["release_id"])
        for role in ("operator", "viewer"):
            self.user.role = role
            self.assertEqual(self.client.get(BASE+"receipts").status_code, 403)
            self.assertEqual(self.client.get(BASE+"capacity").status_code, 403)
            self.assertEqual(self.client.post(BASE+"supplement", params=params).status_code, 403)
        self.user.role = "admin"
        self.assertEqual(self.client.post(BASE+"supplement", params=params).status_code, 409)
        worker.assert_not_awaited()
        with patch.dict("os.environ", {"RUIYI_W3_TEMPLATE_ONCE": "1"}):
            self.assertEqual(self.client.post(BASE+"supplement", params=params).status_code, 200)
        worker.assert_awaited_once()
        self.connect.assert_not_called()
        self.observe.assert_not_called()

    def test_capacity_is_bound_read_only_and_no_client_store(self):
        self.assertEqual(self.client.get(BASE+"capacity?store_id=other").status_code, 422)
        self.connect.assert_not_called()
        result = self.client.get(BASE+"capacity")
        self.assertEqual(result.status_code, 200)
        self.db.execute.assert_any_call("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        self.assertEqual(result.json()["database_bytes"], monitor.MIB)
        self.assertEqual(result.json()["history"]["limit_mib"], 23_118)
        self.assertEqual(result.json()["disk"]["state"], "unknown")
        self.assertEqual(result.json()["archive"]["cleanup"], "paused")
        self.assertEqual(len(result.json()["jobs"]), 6)
        self.assertIn("no-store", result.headers["cache-control"])

    def test_fixed_registry_and_three_distinct_102_states(self):
        items = [dict(dict.fromkeys(monitor._SAFE_FIELDS, 0), id=i, internal="must-not-leak")
                 for i in range(1, 67)]
        source = dict(contract_verified_count=66, contract="sample", contract_complete=True,
                      as_of=NOW, items=items)
        self.enterContext(patch.object(monitor, "inventory", return_value=source))
        kinds = monitor.VARIANTS[monitor.LOG]
        accepted = {(DAY,monitor.LOG,k): Batch(DAY,monitor.LOG,k,state="empty",batch_id="sample",
                    scope_id="scope",source="response",received_at=NOW,first_received_at=NOW,
                    rows=0,reason="intraday_as_of_release") for k in kinds[:2]}
        self.enterContext(patch.object(monitor, "select_batches", return_value=accepted))

        def attach(db, ctx, profile, parts, *, include_recovery):
            self.assertTrue(include_recovery)
            parts[DAY,kinds[1]]["recovered_after_rejection"] = dict(code=102)
            parts[DAY,kinds[2]]["rejection"] = dict(code=102)

        self.enterContext(patch.object(monitor.rejection, "attach", side_effect=attach))
        read = self.client.get(BASE+"receipts?log_day="+str(DAY))
        self.assertEqual(read.status_code, 200)
        self.assertNotIn("must-not-leak", read.text)
        self.assertEqual(len(read.json()["coverage"]["items"]), 66)
        records = read.json()["operations"]["items"]
        self.assertEqual([r.get("receipt_state") for r in records[:3]],
                         ["normal_empty", "recovered_after_rejection", "temporary_rejection"])
        self.assertEqual(records[3]["status"], "unverified")
        self.assertIsNone(read.json()["supplement"])
        self.assertEqual(self.client.get(BASE+"receipts?log_day=2027-01-01").status_code, 422)
