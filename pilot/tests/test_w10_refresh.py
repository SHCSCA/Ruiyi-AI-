"""Admission, isolation, permissions and the read-back contract for the D0 worker."""
from configparser import ConfigParser
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import threading
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from v6_metrics import InvalidEvidence
from w10_projection import DOMAINS, replace_today
import w10_refresh as route

URI="/api/v2/operations/refresh-today"
ORIGIN="https://testserver"
BASE=Path(__file__).resolve().parents[1]


class Policy(TestCase):
    def test_one_timer_each_quarter_hour_and_one_local_collection_path(self):
        units=BASE/"ops/v6-ads-host"
        timer=ConfigParser()
        timer.read(units/"ruiyi-w10-today.timer",encoding="utf8")
        self.assertEqual(timer["Timer"]["OnCalendar"],"*-*-* *:01,16,31,46:00 UTC")
        self.assertEqual(timer["Timer"]["Persistent"],"false")
        self.assertEqual(timer["Timer"]["Unit"],"ruiyi-w10-today.service")
        tick=(units/timer["Timer"]["Unit"]).read_text("utf8")
        self.assertIn("w10_worker.py --tick",tick)
        self.assertIn("RestrictAddressFamilies=AF_UNIX",tick)
        self.assertNotIn("Credential",tick)
        self.assertIn("w10_worker.py --serve",(units/"ruiyi-w10-refresh.service").read_text("utf8"))
        with self.assertRaises(ValueError):
            route.command(b"manual 2026-12-28\n")

    def test_only_one_of_1464_calendar_cells_can_move(self):
        day=datetime(2026,12,28).date()
        calendars={k:{day-timedelta(days=i):str(i) for i in range(366)} for k in DOMAINS}
        calendars["parent"][day]="absent"
        prior={k:m.copy() for k,m in calendars.items()}
        ctx=dict(first=day-timedelta(days=365),last=day,closed_through=day-timedelta(days=1),
                 release_id=1000000002,manifest_sha256="0"*64,batches={day:"1"*64})
        self.assertEqual(len(replace_today(ctx,"2"*64,calendars)),64)
        self.assertEqual([(k,d) for k in prior for d in prior[k] if calendars[k][d]!=prior[k][d]],
                         [("product",day)])
        with self.assertRaisesRegex(InvalidEvidence,"intraday_replay"):
            replace_today(ctx,"2"*64,calendars)
        calendars["ads"].pop(ctx["first"])
        with self.assertRaisesRegex(InvalidEvidence,"intraday_calendar"):
            replace_today(ctx,"2"*64,calendars)

    @skipUnless(os.name=="posix","Unix worker")
    def test_180_seconds_boundary_and_future_clock(self):
        from w10_worker import delay
        now=datetime.now(timezone.utc)
        for age,expected in ((0,180),(0.01,180),(1,179),(179.99,1),(180,0),(300,0)):
            self.assertEqual(delay(now,now-timedelta(seconds=age)),expected)
        with self.assertRaises(InvalidEvidence):
            delay(now,now+timedelta(seconds=1))

    @skipUnless(os.name=="posix","Unix worker")
    def test_timer_and_button_do_not_queue(self):
        from w10_worker import Gate
        entered,finish=threading.Event(),threading.Event()
        def refresh(origin):
            entered.set()
            return finish.wait(5)
        op=Mock(side_effect=refresh)
        lock=Gate(op)
        thread=threading.Thread(target=lock.result,args=("timer",))
        thread.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(lock.result("manual"),dict(status="running"))
            op.assert_called_once_with("timer")
        finally:
            finish.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())


def private():
    import psycopg
    dsn=os.environ["RUIYI_V6_INTEGRATION_DSN"]
    matched=re.fullmatch(r"host=(/dev/shm/w6-dr-[\w-]+/socket) port=58917 dbname=ruiyi user=ruiyi",dsn)
    if not matched or os.getenv("W6_ISOLATED")!="1" or str(Path(matched[1]).resolve(strict=True))!=matched[1]:
        raise RuntimeError("requires private PG instance")
    for key,role in (("RUIYI_V6_DSN","ruiyi_pc_app"),("RUIYI_W5_DSN","ruiyi_web_reader")):
        if os.getenv(key)!=dsn.removesuffix("ruiyi")+role:
            raise RuntimeError("unexpected application identity")
    db=psycopg.connect(dsn,autocommit=True)
    if db.execute("""SELECT current_database(),current_user,current_setting('port'),
                   inet_server_addr() IS NULL""").fetchone()!=("ruiyi","ruiyi","58917",True):
        db.close()
        raise RuntimeError("isolated cluster not found")
    return db


@skipUnless(os.getenv("W10_ISOLATED")=="1","requires isolated W10 host")
class Admission(TestCase):
    def test_projection_turn_ends_with_transaction_and_releases_other_session(self):
        from w5_publish import writer_turn
        with private() as first,private() as second:
            statement="SELECT pg_try_advisory_xact_lock(hashtextextended('ruiyi:w5-project',0))"
            with writer_turn(first):
                with first.transaction():
                    first.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    self.assertEqual(first.execute(statement).fetchone(),(True,))
                    self.assertEqual(second.execute(statement).fetchone(),(False,))
                self.assertEqual(second.execute(statement).fetchone(),(False,))
            self.assertEqual(second.execute(statement).fetchone(),(True,))

    def test_durable_cross_session_cooldown_and_failed_reservation(self):
        import w10_worker as worker
        from v6_focus_job import LOCK as hourly
        with private() as first,private() as second:
            first.execute("""CREATE TABLE v6.focus_manifest(store_id text, release_id bigint,
                product_received_at timestamptz,last_day date)""")
            first.execute(worker.DDL)
            first.execute("""INSERT INTO v6.focus_manifest SELECT %s,1,clock_timestamp()-interval '10 min',
                    (clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date""",(worker.STORE,))
            fetch=Mock(return_value=dict(release_id=1500000030,published_at=datetime.now(timezone.utc)))
            for lock in (worker.LOCK,hourly):
                first.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))",(lock,))
                self.assertEqual(worker.once(second,"timer",fetch),dict(status="running"))
                first.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(lock,))
            fetch.assert_not_called()
            self.assertEqual(worker.once(first,"manual",fetch)["status"],"updated")
            cooldown=worker.once(second,"timer",fetch)
            self.assertEqual(cooldown["status"],"cooldown")
            self.assertTrue(0<cooldown["retry_after_seconds"]<=180)
            fetch.assert_called_once_with(first)
            first.execute("UPDATE v6.focus_refresh_guard SET last_success=clock_timestamp()-interval '5 min'")
            fetch.side_effect=InvalidEvidence("openapi_rate_limited")
            denied=worker.once(second,"timer",fetch)
            self.assertEqual((denied["status"],denied["reason"]),("unavailable","throttled"))
            self.assertEqual(worker.once(first,"manual",fetch)["status"],"unavailable")
            self.assertEqual(fetch.call_count,2)
            self.assertEqual(first.execute("SELECT state,release_id FROM v6.focus_refresh_guard").fetchall(),
                             [("unavailable",1500000030)])

    def test_http_login_origin_permission_csrf_parameters_and_publication(self):
        from fastapi.testclient import TestClient
        from w6_launch import app
        import w3_auth
        app.state.pc_session_scope="hosted"
        with private() as db,TestClient(app,base_url=ORIGIN,follow_redirects=False) as client, \
                patch.object(route,"command") as command:
            client.headers["Origin"]=ORIGIN
            self.assertEqual(client.post(URI).status_code,401)
            login=client.post("/api/v2/auth/login",json=dict(username="shc",password=os.environ["W10_ADMIN_PASSWORD"]))
            self.assertEqual(login.status_code,200)
            self.assertEqual(client.post(URI).status_code,403)
            client.headers["X-CSRF-Token"]=login.json()["csrf_token"]
            self.assertEqual(client.post(URI,headers={"Origin":"https://other.invalid"}).status_code,403)
            identify=w3_auth._identify
            def limited(request):
                actor,csrf=identify(request)
                return replace(actor,permissions=frozenset({"ads:read"}),admin=False),csrf
            with patch.object(w3_auth,"_identify",side_effect=limited):
                denied=client.post(URI)
                self.assertEqual(denied.status_code,403)
                self.assertEqual(denied.json()["missing_permission"],"overview:read")
            self.assertEqual(client.post(URI+"?days=2").status_code,422)
            self.assertEqual(client.post(URI,json={"asin":"all"}).status_code,422)
            command.assert_not_called()
            rid,stamp=db.execute("SELECT release_id,published_at FROM w5.publish_manifest WHERE head").fetchone()
            for reply,expected in ((dict(status="running"),"running"),
                                   (dict(status="cooldown",retry_after_seconds=83),"cooldown"),
                                   (dict(status="updated",release_id=rid+1),"unavailable"),
                                   (dict(status="updated",release_id=rid),"updated")):
                command.return_value=reply
                r=client.post(URI,json={})
                self.assertEqual(r.status_code,200)
                result=r.json()
                self.assertEqual((result["release_id"],result["status"]),(rid,expected))
                self.assertEqual(datetime.fromisoformat(result["published_at"]),stamp.replace(microsecond=0))
                self.assertEqual(result.get("retry_after_seconds"),reply.get("retry_after_seconds"))
            command.side_effect=TimeoutError()
            self.assertEqual(client.post(URI).json()["status"],"unavailable")
            self.assertEqual(client.post("/api/v2/auth/logout").status_code,200)
