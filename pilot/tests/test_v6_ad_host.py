"""No service manager, network connection, host credential or real PG is used here."""
from contextlib import contextmanager, redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
import unittest

from psycopg.conninfo import conninfo_to_dict
import v6_ad_host as host


ADDRESS="192.0.2.23"
UID=610
SECRET="dummy' test-only \\ password"
HOME=Path.cwd()/"fixture-systemd-credentials"
IDLE=host.reports.CycleResult(("idle",)*9)
RETRY=host.reports.CycleResult(("idle",)*8+("failed",))
PENDING=host.reports.CycleResult(("idle","pending","pending")+("idle",)*6)


class Host(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,{"CREDENTIALS_DIRECTORY":str(HOME),
            "RUIYI_DB_HOST":ADDRESS,"RUIYI_V6_STORE":"other","RUIYI_V6_STAGE":"verified"}))
        self.guard=self.enterContext(patch.object(host,"_runtime",return_value=UID))
        self.ready=self.enterContext(patch.object(host.lingxing,"credential_ready",return_value=True,create=True))
        self.enterContext(patch.object(host.lingxing.Reader,"__init__",side_effect=AssertionError("no network")))
        self.tick=self.enterContext(patch.object(host.timing,"tick",return_value={"status":"committed"}))
        self.cycle=self.enterContext(patch.object(host.reports,"cycle_result",return_value=IDLE))
        self.refresh=self.enterContext(patch.object(host,"_refresh",return_value=("unchanged",None)))
        self.extra=self.enterContext(patch.object(host,"_operations",return_value=("idle",None)))
        self.pause=self.enterContext(patch.object(host.time,"sleep"))
        self.disk=self.enterContext(patch.object(host.shutil,"disk_usage",
                              return_value=SimpleNamespace(free=(host.DATA_RESERVE_MIB+1)*host._MIB)))
        self.password=self.enterContext(patch.object(host,"_password",return_value=SECRET))
        self.scope=self.enterContext(patch.object(host,"_scope",return_value=("GOTONOVO-US",11,"22")))
        self.installed=self.enterContext(patch.object(host.timing,"installed",return_value=True))
        self.db=MagicMock()
        self.db.info=SimpleNamespace(dbname="ruiyi",user="ruiyi_pc_app",port=5432,host=ADDRESS)
        self.db.autocommit=True
        self.ok=True
        self.lock=True
        self.used=(host.REPORT_LIMIT_MIB-1)*host._MIB
        self.keys=[]
        self.closed=False
        def execute(sql,args=None):
            if sql.startswith("SET TRANSACTION"):
                self.assertIn("READ ONLY",sql)
                return
            if "pg_catalog.pg_roles" in sql:
                self.assertIn("inet_server_addr()=inet_client_addr()",sql)
                self.assertIn("inet_server_addr()=%s::inet",sql)
                self.assertIn("current_setting('search_path')='pg_catalog'",sql)
                self.assertIn("NOT rolsuper",sql)
                self.assertEqual(args,("ruiyi","ruiyi_pc_app",ADDRESS))
                answer=self.ok
            elif "pg_try_advisory_lock" in sql:
                self.keys.append(args[0])
                answer=self.lock
            elif "pg_database_size" in sql:
                answer=self.used
            else:
                self.fail("unexpected SQL")
            return SimpleNamespace(fetchone=lambda:(answer,))
        self.db.execute.side_effect=execute
        @contextmanager
        def connection(dsn):
            self.entry=conninfo_to_dict(dsn)
            self.closed=False
            try:
                yield self.db
            finally:
                self.closed=True
        self.connect=self.enterContext(patch.object(host,"connect",side_effect=connection))

    def run_mode(self,mode,code=0):
        out=StringIO()
        with redirect_stdout(out):
            self.assertEqual(host.main([mode]),code)
        self.assertNotIn("password",out.getvalue())
        self.assertNotIn("fixture-secret",out.getvalue())
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_check_only_inspects_bound_pg_and_uses_no_advisory_or_network(self):
        self.assertEqual(self.run_mode("check"),[dict(service="check",status="ready")])
        self.assertEqual(self.keys,[])
        self.tick.assert_not_called()
        self.cycle.assert_not_called()
        self.pause.assert_not_called()
        self.disk.assert_called_once_with("/data")
        self.assertTrue(self.closed)
        self.assertEqual(self.entry["hostaddr"],ADDRESS)
        self.assertEqual(self.entry["password"],SECRET)
        self.assertEqual(self.entry["require_auth"],"scram-sha-256")
        self.assertEqual(self.entry["port"],"5432")
        self.assertEqual(os.environ["RUIYI_LX_MCP_CREDENTIAL"],"lingxing_mcp_key")
        self.assertEqual(os.environ[host.ENV],host.DEPLOYMENT)
        self.assertEqual(os.environ["RUIYI_V6_STORE"],"GOTONOVO-US")
        self.assertEqual(os.environ["RUIYI_V6_STAGE"],"preview")
        self.assertNotIn(SECRET,os.environ.values())
        self.assertFalse(any("INSERT" in c.args[0] for c in self.db.execute.call_args_list))

    def test_independent_session_locks_and_one_off_workers(self):
        for lane in ("timing","reports"):
            self.run_mode("once-"+lane)
            self.assertTrue(self.closed)
            self.assertEqual(self.entry["application_name"],"ruiyi-ads-"+lane)
            self.assertEqual(self.keys[-1],"ruiyi:gotonovo-us:ads-host:"+lane)
        self.tick.assert_called_once_with(self.db)
        self.cycle.assert_called_once_with(self.db)
        self.refresh.assert_not_called()
        self.extra.assert_not_called()
        self.pause.assert_not_called()
        self.lock=False
        for mode in ("once-timing","once-reports","timing","reports"):
            self.assertEqual(self.run_mode(mode,2)[0]["status"],"already_running")
            self.assertTrue(self.closed)
        self.assertEqual(len(self.keys),6)
        self.tick.assert_called_once()
        self.cycle.assert_called_once()

    def test_history_connection_has_no_worker_lock_and_checks_guards(self):
        with host.host_connection() as db:
            self.assertIs(db,self.db)
            self.assertFalse(self.closed)
            self.assertEqual(self.entry["application_name"],"ruiyi-ads-history")
        self.assertTrue(self.closed)
        self.assertFalse(self.keys)
        self.scope.assert_called_once_with(self.db)
        self.disk.assert_called_once_with("/data")

    def test_no_job_for_untrusted_host_scope_privileges_or_exhausted_storage(self):
        for address in ("localhost","::1","0.0.0.0","127.0.0.1","224.0.0.1","10.0.0.1 port=3"):
            with patch.dict(os.environ,RUIYI_DB_HOST=address):
                self.assertEqual(self.run_mode("once-timing",2)[0]["status"],"host_config")
        self.connect.assert_not_called()
        for name,value in (("dbname","other"),("port",5431),("user","postgres"),("host","192.0.2.25")):
            with patch.object(self.db.info,name,value):
                self.assertEqual(self.run_mode("once-reports",2)[0]["status"],"database_identity")
        self.ok=False
        self.assertEqual(self.run_mode("once-reports",2)[0]["status"],"database_identity")
        self.ok=True
        self.installed.return_value=False
        self.assertEqual(self.run_mode("once-reports",2)[0]["status"],"warehouse_binding")
        self.installed.return_value=True
        self.used=host.REPORT_LIMIT_MIB*host._MIB
        self.assertEqual(self.run_mode("once-reports",2)[0]["status"],"database_limit")
        self.disk.return_value.free=host.DATA_RESERVE_MIB*host._MIB
        self.assertEqual(self.run_mode("once-timing",2)[0]["status"],"data_reserve")
        self.tick.assert_not_called()
        self.cycle.assert_not_called()

    def test_cadence_and_bounded_logs_preserve_worker_semantics(self):
        self.pause.side_effect=[None,RuntimeError("fixture-secret")]
        self.cycle.side_effect=[IDLE,RETRY]
        self.assertEqual([r["status"] for r in self.run_mode("reports",2)],["cycle","retry","unavailable"])
        self.assertEqual([call.args[0] for call in self.pause.call_args_list],[90,300])
        self.assertEqual([c.args for c in self.refresh.call_args_list],[(self.db,None)]*2)
        self.assertTrue(self.closed)
        self.tick.return_value={"status":"deferred","reason":"fixture-secret"}
        self.assertEqual(self.run_mode("once-timing",2)[0]["status"],"deferred")
        self.pause.side_effect=RuntimeError("fixture-secret")
        self.run_mode("timing",2)
        self.pause.assert_called_with(25)
        self.connect.side_effect=ValueError("fixture-secret")
        self.assertEqual(self.run_mode("check",2)[0]["status"],"unavailable")
        self.assertEqual(self.run_mode("other",2)[0]["status"],"invalid_command")

    def test_other_day_or_term_retry_cannot_suppress_current_comparison(self):
        self.pause.side_effect=RuntimeError("fixture-secret")
        self.cycle.return_value=RETRY
        self.refresh.return_value=("matched","mark")
        out=self.run_mode("reports",2)
        self.assertEqual([r["status"] for r in out],["matched","retry","unavailable"])
        self.refresh.assert_called_once_with(self.db,None)
        self.pause.assert_called_once_with(300)
        self.extra.assert_not_called()

    def test_supplement_never_runs_in_parallel_with_failed_queue_retry(self):
        self.cycle.side_effect=[RETRY,IDLE,IDLE]
        self.pause.side_effect=[None,None,RuntimeError("fixture-secret")]
        self.extra.side_effect=[("archived","slot"),("idle","slot")]
        out=self.run_mode("reports",2)
        self.assertEqual([r["status"] for r in out if r["service"]=="operation_log"],["archived"])
        self.assertEqual([call.args[1] for call in self.extra.call_args_list],[None,"slot"])

    def test_pending_only_preserves_five_minute_cadence_and_passes_hour_marker(self):
        self.cycle.side_effect=[PENDING,PENDING]
        self.pause.side_effect=[None,RuntimeError("fixture-secret")]
        self.extra.side_effect=[("archived","hour"),("idle","hour")]
        out=self.run_mode("reports",2)
        self.assertEqual([r["status"] for r in out if r["service"]=="operation_log"],["archived"])
        self.assertEqual([c.args for c in self.extra.call_args_list],[(self.db,None),(self.db,"hour")])
        self.assertEqual([c.args for c in self.pause.call_args_list],[(300,),(300,)])
        self.assertEqual(self.refresh.call_count,2)
        self.extra.reset_mock()
        self.refresh.reset_mock()
        self.cycle.side_effect=None
        self.cycle.return_value=PENDING
        self.run_mode("once-reports")
        self.extra.assert_not_called()
        self.refresh.assert_not_called()

    def test_failed_busy_capacity_and_short_cycles_block_logs_even_with_pending(self):
        states=[("pending",)*8+(bad,) for bad in ("failed","busy","capacity","rate_limit","unknown")]
        states.extend([("busy",)+("idle",)*8,("capacity",),("idle",)*8])
        self.cycle.side_effect=[host.reports.CycleResult(s) for s in states]
        self.pause.side_effect=[None]*(len(states)-1)+[RuntimeError("fixture-secret")]
        self.run_mode("reports",2)
        self.extra.assert_not_called()
        self.assertEqual(self.refresh.call_count,len(states))

    def test_daily_hook_only_runs_after_commit_and_does_not_spam(self):
        self.pause.side_effect=[None,None,RuntimeError("fixture-secret")]
        self.cycle.side_effect=[IDLE,IDLE,IDLE]
        self.refresh.side_effect=[("queued","mark"),("unchanged","mark"),("matched","next")]
        out=self.run_mode("reports",2)
        self.assertEqual([r["status"] for r in out if r["service"]=="product_recheck"],["queued","matched"])
        self.assertEqual([c.args[1] for c in self.refresh.call_args_list],[None,"mark","mark"])
        self.refresh.reset_mock()
        self.pause.side_effect=RuntimeError("stop")
        self.cycle.side_effect=None
        self.run_mode("timing",2)
        self.refresh.assert_not_called()


class Credentials(unittest.TestCase):
    def test_only_systemd_files_and_offline_key_check(self):
        home=SimpleNamespace(st_mode=stat.S_IFDIR|0o500,st_uid=UID)
        key=SimpleNamespace(st_mode=stat.S_IFREG|0o400,st_uid=UID,st_size=64)
        pg=SimpleNamespace(st_mode=stat.S_IFREG|0o400,st_uid=UID,st_size=len(SECRET))
        def info(name):
            self.assertIn(name,(HOME,HOME/"lingxing_mcp_key"))
            return home if name==HOME else key
        with patch.dict(os.environ,CREDENTIALS_DIRECTORY=str(HOME)),patch.object(Path,"lstat",info), \
             patch.object(Path,"resolve",return_value=HOME) as resolved, \
             patch.object(os,"O_NOFOLLOW",1,create=True),patch.object(os,"O_NONBLOCK",2,create=True), \
             patch.object(os,"open",return_value=7) as opened,patch.object(os,"fstat",return_value=pg), \
             patch.object(os,"fdopen",side_effect=lambda *args:BytesIO(SECRET.encode())) as stream, \
             patch.object(host.lingxing,"credential_ready",return_value=True,create=True) as ready:
            self.assertEqual(host._password(UID),SECRET)
            self.assertEqual(opened.call_args.args[0],HOME/"pg_password")
            ready.assert_called_once_with()
            for obj,key_name,value in ((home,"st_mode",stat.S_IFDIR|0o777),(key,"st_uid",998),
                    (pg,"st_mode",stat.S_IFREG|0o600),(pg,"st_size",0),
                    (key,"st_mode",stat.S_IFLNK|0o400),(pg,"st_size",4097),
                    (ready,"return_value",False),(resolved,"return_value",HOME.parent)):
                with patch.object(obj,key_name,value),self.assertRaisesRegex(host._Stop,"credentials"):
                    host._password(UID)
            for raw in (b"",b"bad\0",b"bad\n",b"bad\r",b"\xff"):
                stream.side_effect=lambda *args:BytesIO(raw)
                pg.st_size=len(raw)
                with self.assertRaisesRegex(host._Stop,"credentials"):
                    host._password(UID)

    def test_service_identity_and_process_guards(self):
        pwd=Mock()
        resource=Mock()
        with patch.object(host.sys,"platform","linux"),patch.dict(host.sys.modules,pwd=pwd,resource=resource), \
             patch.object(os,"geteuid",return_value=UID,create=True),patch.object(os,"umask") as mask:
            pwd.getpwuid.return_value.pw_name="other"
            with self.assertRaisesRegex(host._Stop,"service_identity"):
                host._runtime()
            pwd.getpwuid.return_value.pw_name="ruiyi-pilot"
            self.assertEqual(host._runtime(),UID)
            mask.assert_called_once_with(0o077)
            resource.setrlimit.assert_called_once_with(resource.RLIMIT_CORE,(0,0))
