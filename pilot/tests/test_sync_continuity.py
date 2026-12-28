"""Verify that scheduled backfills match consecutive frozen snapshots for the active store."""
from datetime import timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from test_lingxing_schedule import DAY, moment
from test_assemble_reconciliation import SPEC
from w7_legacy_http import app
from lingxing_backfill_queue import DB_ENV, claim, heartbeat, report_progress
from lingxing_schedule import schedule_tick
from sync_continuity import continuity_status, summarize_days
from warehouse import DSN_ENV, LISTING_ENV, SCOPE_ENV, configured_store, connect, initialize

DSN = os.environ.get("RUIYI_AUDIT_INTEGRATION_DSN")


def day_sources(day):
    return {str(day-timedelta(days=offset)): "a"*64 for offset in range(1,15)}


class ContinuityTest(unittest.TestCase):
    def test_future_tick_and_unlinked_or_incomplete_snapshots_are_not_verified(self):
        with patch("sync_continuity.warehouse_inputs", return_value=None):
            env = {DSN_ENV:"fixture-dsn", DB_ENV:"queue.sqlite3"}
            self.assertEqual(continuity_status(env,now=moment(DAY,1,59))["end_date"],str(DAY-timedelta(days=1)))
            self.assertEqual(continuity_status(env,now=moment(DAY,3))["end_date"],str(DAY))
        job = {"id":"a"*32,"status":"complete","start_date":str(DAY-timedelta(days=14)),
               "end_date":str(DAY-timedelta(days=1)),"completed_days":14}
        for sources, job_id, expected in (({},job["id"],"invalid_manifest"), (day_sources(DAY),None,"unlinked")):
            status, count, rows = summarize_days(DAY,DAY,{str(DAY):job},{DAY:(job_id,sources)})
            self.assertEqual((status,count,rows[0]["snapshot_status"]),("gaps",0,expected))


@unittest.skipUnless(DSN, "requires isolated PostgreSQL audit database")
class ContinuityPostgresTest(unittest.TestCase):
    def test_sync_status_requires_seven_consecutive_matching_jobs_and_snapshots(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        scope, listing, queue = root/"scope.json", root/"listing.json", root/"queue.sqlite3"
        store, sid = "FIXTURE-CONTINUITY", 3268
        spec = {**SPEC,"store_id":store,"lingxing_sid":sid}
        scope.write_text(json.dumps(spec),encoding="utf-8")
        listing.write_text("{}",encoding="utf-8")
        env = {DSN_ENV:DSN,SCOPE_ENV:str(scope),LISTING_ENV:str(listing),DB_ENV:str(queue),
               "RUIYI_ANNUAL_INDEX":str(root/"missing.sqlite")}
        heartbeat(queue,"ready")
        with connect(DSN) as db:
            initialize(db)
            db.execute("INSERT INTO public.dwd_store_scope VALUES (%s,%s,%s)",configured_store((scope,listing)))

        def finish(day):
            self.assertEqual(schedule_tick(queue,"ready",moment(day,3)),"queued")
            job = claim(queue,schedule_day=day)
            with connect(DSN) as db:
                db.execute("""INSERT INTO public.dwd_ads_snapshot_manifest
                    (store_id,snapshot_date,start_date,end_date,day_sources,scheduled_job_id)
                    VALUES (%s,%s,%s,%s,%s::jsonb,%s)""",
                           (store,day,job["start_date"],job["end_date"],json.dumps(day_sources(day)),job["id"]))
            report_progress(queue,job["id"],14,0,[],result="complete")

        for offset in range(6,0,-1):
            finish(DAY-timedelta(days=offset))
        now = moment(DAY,3)
        with (patch.dict(os.environ,env,clear=True),
              patch("sync_status.continuity_status",side_effect=lambda active: continuity_status(active,now=now)),
              TestClient(app) as client):
            current = client.get("/api/v1/sync/status").json()["continuity"]
            self.assertEqual((current["status"],current["verified_days"]),("awaiting_today",6))
            self.assertEqual(current["days"][-1]["snapshot_status"],"missing")
            finish(DAY)
            current = client.get("/api/v1/sync/status").json()["continuity"]
            self.assertEqual((current["status"],current["verified_days"]),("verified",7))
            gap = DAY-timedelta(days=3)
            with connect(DSN) as db:
                db.execute("UPDATE public.dwd_ads_snapshot_manifest SET scheduled_job_id=NULL WHERE store_id=%s AND snapshot_date=%s",
                           (store,gap))
            current = client.get("/api/v1/sync/status").json()["continuity"]
            self.assertEqual((current["status"],current["verified_days"]),("gaps",6))
            self.assertEqual(current["days"][3]["snapshot_status"],"unlinked")
            scope.write_text(json.dumps({**spec,"lingxing_sid":sid+1}),encoding="utf-8")
            self.assertEqual(client.get("/api/v1/sync/status").json()["continuity"]["verified_days"],0)
