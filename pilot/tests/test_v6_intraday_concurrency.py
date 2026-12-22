"""Opt-in local PG concurrency test. Only a fresh test_ry656[_...] cluster is eligible.

The login must have CREATEDB. Committed fixtures live in a new, uniquely named
child database so independent sessions see real commits and advisory locks.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import count
import os
import re
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import v6_intraday_refresh as refresh
import v6_queue as queue
import v6_store as store
from v6_metrics import InvalidEvidence, PERFORMANCE, PT
from v6_release import product_scope


SCOPE=("GOTONOVO-US",61,"611123456")
BASE=datetime(2026,11,1,9,12,35,tzinfo=timezone.utc)
LOCAL={"127.0.0.1","::1","localhost"}


def _isolated():
    dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
    if not dsn:
        return None
    params=conninfo_to_dict(dsn)
    host=params.get("host","")
    if (not re.fullmatch(r"test_ry656(?:_[a-z0-9_]*)?",params.get("dbname",""))
            or not (host in LOCAL or host.startswith("/") and "," not in host)
            or params.get("service") or os.environ.get("PGSERVICE")
            or params.get("hostaddr",os.environ.get("PGHOSTADDR","")) not in ("","127.0.0.1","::1")):
        return None
    return dsn


def _drop(admin,name,oid):
    # Never target the supplied database, reuse a name, or terminate another backend.
    if (not re.fullmatch("test_ry656_intraday_[0-9a-f]{32}",name) or name==admin.info.dbname or
            admin.execute("SELECT oid FROM pg_database WHERE datname=%s",(name,)).fetchone()!=(oid,)):
        raise RuntimeError("refusing unexpected scratch database")
    admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


class IntradayConcurrency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base=_isolated()
        if not base:
            raise unittest.SkipTest("requires local disposable test_ry656 integration DSN")
        admin=store.connect(base)
        cls.addClassCleanup(admin.close)
        if admin.execute("""SELECT current_database()=%s AND
                 ((inet_server_addr() IS NULL AND inet_client_addr() IS NULL) OR
                  (inet_server_addr() IN ('127.0.0.1'::inet,'::1'::inet)
                   AND inet_client_addr() IN ('127.0.0.1'::inet,'::1'::inet)))""",
                 (conninfo_to_dict(base)["dbname"],)).fetchone()!=(True,):
            raise RuntimeError("unexpected integration target")
        name="test_ry656_intraday_"+uuid4().hex
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
        oid,=admin.execute("SELECT oid FROM pg_database WHERE datname=%s",(name,)).fetchone()
        cls.addClassCleanup(_drop,admin,name,oid)
        cls.dsn=make_conninfo(base,dbname=name)
        with store.connect(cls.dsn) as db:
            if db.info.dbname!=name or db.execute("SELECT to_regnamespace('v6')").fetchone()!=(None,):
                raise RuntimeError("unexpected scratch database")
            store.install(db,*SCOPE[:2])
            queue.install(db)
        cls.sequence=count()

    def setUp(self):
        # Each test has a disjoint business date. No committed row is reset.
        self.now=BASE+timedelta(days=next(self.sequence))
        self.day=self.now.astimezone(PT).date()
        self.hour=self.now.replace(minute=0,second=0,microsecond=0)
        self.slot=self.hour+timedelta(seconds=1)
        self.ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],scope_id=product_scope(SCOPE[1]),
                      stage="preview",release_id=12,intraday=True,last=self.day,
                      batches={self.day:"a"*64})
        self.proof=dict(status="mismatch",day=self.day,product_at=self.hour,
            different_channels=["SP"],reports={k:dict(capture_id=store.digest(k),last_seen=self.now)
                                               for k in ("sp","brand")})
        self.domain=(SCOPE[0],PERFORMANCE,self.ctx["scope_id"],self.day)
        self.auto=queue.Task(*self.domain,"intraday",self.slot)
        self.manual,=queue.plan(*self.domain[:3],self.now,interval_seconds=30,history_days=0)
        self.db=self.enterContext(store.connect(self.dsn))
        for func,value in (("_service",None),("_capacity",None),("_pinned",True),("_clock",self.now)):
            self.enterContext(patch.object(refresh,func,return_value=value))

    def submit(self,db):
        return refresh._submit(db,self.ctx,SCOPE,self.now,self.proof)

    def rows(self):
        return self.db.execute("""SELECT task_key,slot,status,attempt FROM v6.sys_capture_checkpoint
            WHERE store_id=%s AND endpoint=%s AND scope_id=%s AND report_date=%s""",self.domain).fetchall()

    def race(self,*kinds):
        barrier=Barrier(len(kinds),timeout=12)
        def worker(kind):
            with store.connect(self.dsn) as db:
                barrier.wait()
                if kind=="manual":
                    return queue.enqueue(db,self.manual)
                return self.submit(db)
        with ThreadPoolExecutor(max_workers=len(kinds)) as pool:
            return list(pool.map(worker,kinds,timeout=30))

    def test_competing_automatic_checks_commit_once(self):
        results=self.race(*(["auto"]*6))
        self.assertEqual(results.count("queued"),1)
        self.assertLessEqual(set(results),{"queued","busy","already_requested"})
        self.assertEqual(self.rows(),[(self.auto.task_key,self.slot,"pending",0)])

    def test_simultaneous_manual_refresh_and_automatic_check_share_actual_key(self):
        automatic,manual_key=self.race("auto","manual")
        winner=self.auto if automatic=="queued" else self.manual
        self.assertIn(automatic,("queued","busy"))
        self.assertEqual(manual_key,winner.task_key)
        self.assertEqual(self.rows(),[(winner.task_key,winner.slot,"pending",0)])

    def test_uncommitted_manual_job_blocks_auto_then_remains_the_only_job(self):
        with store.connect(self.dsn) as manual:
            with manual.transaction():
                self.assertEqual(queue.enqueue(manual,self.manual),self.manual.task_key)
                self.assertEqual(self.submit(self.db),"busy")
                self.assertEqual(self.rows(),[])
        self.assertEqual(self.submit(self.db),"busy")
        self.assertEqual(self.rows(),[(self.manual.task_key,self.manual.slot,"pending",0)])

    def test_terminal_automatic_task_is_not_rearmed_on_restart_or_new_release(self):
        self.assertEqual(self.submit(self.db),"queued")
        for status in ("checked","failed"):
            # Independent rollback-only branches from the same committed job.
            with store.connect(self.dsn) as db,db.transaction(force_rollback=True):
                db.execute("""UPDATE v6.sys_capture_checkpoint SET status=%s,
                          attempt=1,completed_at=clock_timestamp() WHERE store_id=%s AND task_key=%s""",
                           (status,SCOPE[0],self.auto.task_key))
                newer=dict(self.ctx,release_id=13,batches={self.day:"d"*64})
                self.assertEqual(refresh._submit(db,newer,SCOPE,self.now,self.proof),"already_requested")
                self.assertEqual(db.execute("""SELECT task_key,status,attempt FROM v6.sys_capture_checkpoint
                          WHERE store_id=%s AND report_date=%s""",(SCOPE[0],self.day)).fetchall(),
                                 [(self.auto.task_key,status,1)])

    def test_pause_and_rate_cooldown_both_suppress_enqueue(self):
        for paused,reason in ((True,"permission"),(False,"rate_limit")):
            with self.db.transaction(force_rollback=True):
                self.db.execute("""INSERT INTO v6.sys_capture_gate(store_id,endpoint,paused,reason,not_before)
                    VALUES (%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s))""",
                    (SCOPE[0],PERFORMANCE,paused,reason,-60 if paused else 60))
                self.assertEqual(self.submit(self.db),"paused")
                self.assertEqual(self.rows(),[])

    def test_newer_completed_slot_and_fence_suppress_stale_task(self):
        key=queue.enqueue(self.db,self.manual)
        self.db.execute("""UPDATE v6.sys_capture_checkpoint SET status='checked',
                        completed_at=clock_timestamp() WHERE store_id=%s AND task_key=%s""",(SCOPE[0],key))
        self.db.execute("""INSERT INTO v6.sys_capture_fence(store_id,endpoint,scope_id,report_date,slot,task_key)
                         VALUES (%s,%s,%s,%s,%s,%s)""",(*self.domain,self.manual.slot,key))
        self.assertEqual(self.submit(self.db),"superseded")
        self.assertEqual(self.rows(),[(key,self.manual.slot,"checked",0)])

    def test_concurrent_gate_writer_fences_automatic_submit(self):
        with store.connect(self.dsn) as writer,writer.transaction():
            # Even an empty statement holds the real queue guard's shared lock.
            writer.execute("UPDATE v6.sys_capture_gate SET paused=false WHERE false")
            with self.assertRaisesRegex(InvalidEvidence,"^queue_changed$"):
                self.submit(self.db)
            self.assertEqual(self.rows(),[])
        self.assertEqual(self.submit(self.db),"queued")


if __name__=="__main__":
    unittest.main()
