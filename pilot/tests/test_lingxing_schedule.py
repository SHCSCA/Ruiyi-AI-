"""Verify the Pacific schedule, single queue and bounded reuse of captured work."""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from test_assemble_reconciliation import SID, SPEC, source
from assemble_reconciliation import PACIFIC
from lingxing_backfill_queue import BackfillConflict, SCHEDULE_ENV, claim, heartbeat, report_progress, state, submit
from lingxing_backfill_worker import publish_job, work
from lingxing_openapi_probe import OPENAPI_ENV_KEYS
from lingxing_schedule import readiness, schedule_tick, scheduled_at
from warehouse import DSN_ENV, LISTING_ENV, SCOPE_ENV

DAY = date(2027, 3, 14)


def moment(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=PACIFIC)


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "queue.sqlite3"
        heartbeat(self.db,"ready")
        self.start, self.end = DAY-timedelta(days=14), DAY-timedelta(days=1)

    def test_pacific_deadline_tracks_dst_and_missed_hour_uses_first_valid_time(self):
        self.assertEqual(scheduled_at(date(2027,3,13)).astimezone(timezone.utc).isoformat(),"2027-03-13T10:30:00+00:00")
        self.assertEqual(scheduled_at(DAY).isoformat(),"2027-03-14T03:00:00-07:00")
        self.assertEqual(scheduled_at(date(2027,3,15)).astimezone(timezone.utc).isoformat(),"2027-03-15T09:30:00+00:00")
        self.assertEqual(scheduled_at(date(2027,11,7)).isoformat(),"2027-11-07T02:30:00-08:00")
        self.assertEqual(schedule_tick(self.db,"ready",moment(DAY,1,59)),"waiting_time")
        self.assertEqual(state(self.db)["jobs"],[])
        self.assertEqual(schedule_tick(self.db,"ready",moment(DAY,3)),"queued")
        first, = state(self.db)["jobs"]
        self.assertEqual((first["start_date"], first["end_date"], first["scheduled_for"], first["planned_days"]),
                         (str(self.start),str(self.end),str(DAY),14))
        self.assertEqual(schedule_tick(self.db,"ready",moment(DAY,9)),"queued")
        self.assertEqual(state(self.db)["scheduled"]["next_at"],"2027-03-15T02:30:00-07:00")
        self.assertEqual(len(state(self.db)["jobs"]),1)

    def test_waits_for_other_manual_window_then_adopts_same_window_without_duplicate(self):
        earlier, _ = submit(self.db,self.end,self.end,uuid4().hex,None)
        self.assertEqual(schedule_tick(self.db,"ready",moment(DAY,6)),"waiting_queue")
        self.assertIsNone(state(self.db)["scheduled"]["last_job"])
        claimed = claim(self.db,schedule_day=DAY)
        self.assertEqual(claimed["id"],earlier["id"])
        report_progress(self.db,claimed["id"],1,0,[],result="complete")
        manual, _ = submit(self.db,self.start,self.end,uuid4().hex,None)
        self.assertEqual(schedule_tick(self.db,"ready",moment(DAY,6,3)),"queued")
        self.assertEqual(state(self.db)["scheduled"]["last_job"]["id"],manual["id"])
        self.assertEqual(len(state(self.db)["jobs"]),2)
        self.assertIsNone(claim(self.db,schedule_day=DAY,scheduled_allowed=False))
        self.assertEqual(claim(self.db,schedule_day=DAY)["scheduled_for"],str(DAY))

    def test_retry_limits_and_expires_old_schedule_without_synthesizing_snapshot(self):
        start = moment(DAY,6)
        self.assertEqual(schedule_tick(self.db,"ready",start),"queued")
        job = claim(self.db,schedule_day=DAY)
        pending = job["pending_dates"]
        for attempt, delay in ((1,5),(2,15),(3,None)):
            self.assertEqual(job["attempts"],attempt)
            with patch("lingxing_backfill_queue.stamp", return_value=start.isoformat()):
                failure = ("workbench",None,"search_term_publish",[]) if attempt == 1 else (
                    "capture",str(self.start),"rate_limit",[],
                )
                report_progress(self.db,job["id"],0,0,pending,result="failed",failure=failure)
            if delay is None:
                self.assertEqual(schedule_tick(self.db,"ready",start+timedelta(hours=1)),"failed")
                break
            self.assertEqual(schedule_tick(self.db,"ready",start+timedelta(minutes=delay-1)),"waiting_retry")
            start += timedelta(minutes=delay)
            self.assertEqual(schedule_tick(self.db,"ready",start),"queued")
            job = claim(self.db,schedule_day=DAY)
        self.assertEqual(len(state(self.db)["jobs"]),1)
        alert, = state(self.db)["failure_alerts"]
        self.assertEqual((alert["failed_attempts"],alert["kind"],alert["job_id"]),(3,"rate_limit",job["id"]))
        tomorrow = DAY+timedelta(days=1)
        with self.assertRaisesRegex(BackfillConflict,"定时窗口已结束"):
            submit(self.db,self.start,self.end,uuid4().hex,job["id"],as_of=tomorrow)

        self.assertEqual(schedule_tick(self.db,"ready",moment(tomorrow,3)),"queued")
        self.assertIsNone(claim(self.db,schedule_day=tomorrow+timedelta(days=1)))
        recent = state(self.db)["scheduled"]["last_job"]
        self.assertEqual((recent["status"],recent["failure_kind"]),("failed","snapshot_window_elapsed"))
        self.assertEqual(len(state(self.db)["jobs"]),2)

    def test_worker_waits_without_openapi_and_requires_warehouse_snapshot_for_scheduled_job(self):
        env = {SCHEDULE_ENV:"1"}
        with patch("lingxing_backfill_worker.OpenApi",side_effect=AssertionError("unexpected provider call")):
            work(self.db,self.root,env)
        self.assertEqual((state(self.db)["scheduled"]["status"],state(self.db)["jobs"]),("pending_configuration",[]))
        self.assertEqual(readiness(env,"ready",SID),"awaiting_scope")
        scope, listing = self.root / "scope.json", self.root / "listing.json"
        scope.write_text(json.dumps(SPEC),encoding="utf-8")
        rows = [{"parent_asin":p,"child_asin":c} for p,children in SPEC["parents"].items() for c in children]
        listing.write_text(json.dumps({"purpose":"source_probe","marketplace":"US","currency":"USD","timezone":PACIFIC.key,
                                       "sid":SID,"sources":{"listing":source(rows)}}),encoding="utf-8")
        env.update({DSN_ENV:"fixture-dsn",SCOPE_ENV:str(scope),LISTING_ENV:str(listing)})
        self.assertEqual(readiness(env,"ready",SID+1),"invalid_scope")
        with patch("lingxing_schedule.warehouse_status",return_value={"status":"ready"}):
            self.assertEqual(readiness(env,"ready",SID),"ready")
        self.assertEqual(publish_job(self.root,self.start,self.end,SID,{},str(DAY))[2],"warehouse_publish")
        with patch("lingxing_backfill_worker.publish_captures",return_value={"snapshot":{"status":"window_not_due"}}):
            self.assertEqual(publish_job(self.root,self.start,self.end,SID,env,str(DAY))[2],"snapshot_window_elapsed")
        with patch("lingxing_backfill_worker.publish_captures",return_value={"snapshot":{"status":"saved","snapshot_date":str(DAY)}}):
            self.assertIsNone(publish_job(self.root,self.start,self.end,SID,env,str(DAY)))

    def test_ready_worker_enters_existing_capture_path_once_for_the_due_window(self):
        env = {SCHEDULE_ENV:"1",**dict(zip(OPENAPI_ENV_KEYS,("0"*16,"fixture-secret",str(SID))))}
        with (patch("lingxing_backfill_worker.datetime") as clock,
              patch("lingxing_backfill_worker.readiness",return_value="ready") as eligibility,
              patch("lingxing_backfill_worker.OpenApi") as provider,
              patch("lingxing_backfill_worker.execute_job") as execution):
            clock.now.return_value = moment(DAY,3)
            work(self.db,self.root,env)
            eligibility.assert_called_once_with(env,"ready",SID)
            path, runs, job, connector, sid = execution.call_args.args
            self.assertEqual((path,runs,connector,sid),(self.db,self.root,provider.return_value,SID))
            self.assertEqual(execution.call_args.kwargs,{"warehouse_env":env})
            self.assertEqual((job["scheduled_for"],job["status"],job["start_date"],job["end_date"]),
                             (str(DAY),"running",str(self.start),str(self.end)))
            report_progress(self.db,job["id"],14,0,[],result="complete")
            work(self.db,self.root,env)
            self.assertEqual(execution.call_count,1)
            self.assertEqual(state(self.db)["scheduled"]["status"],"complete")
