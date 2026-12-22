"""Read-only release checks plus a disposable PG collector-role test."""
from datetime import date,datetime,timedelta,timezone
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock
from uuid import uuid4

from test_v6_focus_schema import _target
import v6_focus_api_ads as lane
import v6_sp_log_rejection as note
from v6_metrics import PT
from v6_store import connect


DAY=date(2026,12,22)
SHOP,SID,PROFILE="GOTONOVO-US",7,"12"
CLOCK=datetime(2026,12,22,1,6,42,tzinfo=PT).astimezone(timezone.utc)
Q=dict(store_id=SHOP,sid=SID,last=DAY,release_kind="focus",published=CLOCK+timedelta(minutes=6))
JOB=next(lane._jobs(1,SID,PROFILE,DAY))
TASK=lane._task(SHOP,JOB,CLOCK,0)
KEY=(DAY,JOB.operate_type)
ID="D81B1153-22B0-0AC3-FA00-123456789ABC"
INFO=dict(reason="upstream",provider_status="provider_102",log_note=dict(reason="parameter",source="message"))
ROW=(DAY,KEY[1],TASK.scope_id,TASK.task_key,TASK.slot,CLOCK,CLOCK,1,102,"parameter","message")


class PublishedReasons(TestCase):
    def setUp(self):
        self.db=MagicMock(autocommit=True)
        self.db.info.dbname="ruiyi"
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.db.execute.return_value.fetchall.return_value=[ROW]

    def read(self,status="missing",profile=PROFILE,ctx=Q):
        report=dict(status=status,received_at=None)
        note.attach(self.db,ctx,profile,{KEY:report})
        return report.get("rejection")

    def test_only_matching_tasks_and_cutoffs_are_visible(self):
        self.assertEqual(self.read(),dict(code=102,reason="parameter",at=CLOCK,page=1))
        self.assertIsNone(self.read(profile="13"))
        self.assertIsNone(self.read(ctx=dict(Q,last=DAY+timedelta(days=1))))
        for field,wrong in [(0,DAY-timedelta(days=1)),(1,"keywords"),(2,"e"*64),(3,"c"*64),
                            (4,CLOCK),(5,Q["published"]+timedelta(seconds=1)),
                            (6,Q["published"]+timedelta(seconds=1)),(7,0),(8,429),(9,"bad"),(10,"other")]:
            with self.subTest(field=field):
                self.db.execute.return_value.fetchall.return_value=[(*ROW[:field],wrong,*ROW[field+1:])]
                self.assertIsNone(self.read())
        self.db.execute.return_value.fetchall.return_value=[ROW,ROW]
        self.assertIsNone(self.read())

    def test_received_and_empty_are_not_overwritten_by_rejections(self):
        for status in ("captured","received","empty","ambiguous","restricted"):
            self.assertIsNone(self.read(status))
        self.db.execute.assert_not_called()
        self.db.execute.side_effect=RuntimeError("not installed")
        self.assertIsNone(self.read())

    def test_previously_closed_day_needs_a_separate_task(self):
        now=CLOCK+timedelta(days=1)
        # The D+1 slot belongs to local midnight, even for a later invocation.
        task=lane._task(SHOP,JOB,now,1)
        at=task.slot+timedelta(minutes=8)
        self.db.execute.return_value.fetchall.return_value=[(*ROW[:3],task.task_key,task.slot,at,at,*ROW[7:])]
        self.assertIsNone(self.read())
        proof=self.read("needs_close",ctx=dict(Q,last=DAY+timedelta(days=1),published=now))
        self.assertEqual(proof["at"],at)

    def test_cannot_write_error_from_another_job_or_unknown_shape(self):
        exc=SimpleNamespace(log_request_id=ID,log_request_offset=0)
        for info in (dict(INFO,provider_status="http_429"),dict(INFO,reason="permission"),
                     dict(INFO,log_note=dict(reason="untrusted text",source="msg"))):
            note.record(self.db,TASK,JOB,exc,info)
        note.record(self.db,TASK,JOB,SimpleNamespace(log_request_offset=False),INFO)
        self.db.execute.assert_not_called()


class RejectionPostgres(TestCase):
    def test_collector_cannot_read_ids_and_pc_cannot_read_ids_or_invent_rejections(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires disposable PostgreSQL")
        _target(dsn)
        from psycopg.errors import InsufficientPrivilege
        api,pc=("test_diag_"+uuid4().hex for _ in range(2))
        with connect(dsn) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT to_regnamespace('lx_source'),to_regnamespace('v6')").fetchone(),(None,None))
            db.execute(f"""CREATE SCHEMA v6; CREATE SCHEMA lx_source;
                    CREATE ROLE {api} NOLOGIN; CREATE ROLE {pc} NOLOGIN;
                    GRANT USAGE ON SCHEMA v6,lx_source TO {api},{pc};
                    CREATE TABLE v6.sys_capture_checkpoint(
                     store_id text,task_key text,run_id uuid,attempt int,scope_id text,report_date date,slot timestamptz,
                     phase text,endpoint text,last_error text,status text,lease_id uuid,last_batch text,
                     page_no int,next_offset bigint,updated_at timestamptz,expected_rows bigint);
                    GRANT SELECT ON v6.sys_capture_checkpoint TO {api};""")
            ddl=Path(note.__file__).with_suffix(".sql").read_text("utf8")
            db.execute(ddl.replace("ruiyi_api_collector",api).replace("ruiyi_pc_app",pc))
            run=uuid4()
            stamp=db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
            stamp=(stamp-timedelta(hours=2)).replace(minute=15,second=0,microsecond=0)
            day=stamp.astimezone(PT).date()
            job=next(lane._jobs(1,SID,PROFILE,day))
            task=lane._task(SHOP,job,stamp,0)
            db.execute("""INSERT INTO v6.sys_capture_checkpoint VALUES
                (%s,%s,%s,1,%s,%s,%s,'intraday',%s,'upstream','retry',NULL,NULL,1,1000,%s,1800)""",
                (SHOP,task.task_key,run,task.scope_id,day,task.slot,job.path,stamp))
            db.execute(f"SET LOCAL ROLE {api}")
            class Alias:
                autocommit=True
                info=SimpleNamespace(dbname="ruiyi")
                execute=db.execute
                transaction=db.transaction
            lease=lane.queue.Lease(SHOP,job.path,task.scope_id,day,"intraday",task.slot,
                                   str(uuid4()),stamp,1,str(run),0,0,None)
            exc=SimpleNamespace(log_request_id=ID,log_request_offset=0)
            note.record(Alias,lease,job,exc,INFO)
            exc.log_request_offset=1000
            for _ in range(2):
                note.record(Alias,lease,job,exc,INFO)
            for role in (api,pc):
                db.execute(f"RESET ROLE; SET LOCAL ROLE {role}")
                with self.assertRaises(InsufficientPrivilege),db.transaction():
                    db.execute("SELECT request_id FROM lx_source.sp_log_rejection")
                with self.assertRaises(InsufficientPrivilege),db.transaction():
                    db.execute("DELETE FROM lx_source.sp_log_rejection")
            report=dict(status="missing",received_at=None)
            note.attach(Alias,dict(Q,last=day,published=db.execute("SELECT clock_timestamp()").fetchone()[0]),
                        PROFILE,{(day,job.operate_type):report})
            self.assertEqual(report["rejection"],dict(at=stamp,code=102,reason="parameter",page=2))
            self.assertNotIn(ID,str(report))
            db.execute("RESET ROLE")
            self.assertEqual(db.execute("SELECT page_no,page_offset,request_id FROM lx_source.sp_log_rejection").fetchall(),
                             [(2,1000,ID)])
