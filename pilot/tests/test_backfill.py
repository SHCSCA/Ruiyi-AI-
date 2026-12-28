"""Verify the backfill operator API and durable worker recovery with a fake provider."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

import test_lingxing_capture_batch as fixture
from w7_legacy_http import app
from lingxing_backfill_queue import DB_ENV, OPERATOR_ENV, claim, heartbeat, report_progress, state, submit
from lingxing_backfill_worker import execute_job, work
from lingxing_capture_batch import evidence_path
from lingxing_openapi_probe import OpenApi, PACIFIC, PRODUCT_PERFORMANCE_PATH, REPORT_PATH, SALES_PATH, TOKEN_PATH
from lingxing_schedule import schedule_tick
from warehouse import DSN_ENV, LISTING_ENV, SCOPE_ENV, SEARCH_DB_ENV, WarehouseUnavailable, WorkbenchUnavailable

URL = "/api/v1/sync/backfill"
END = fixture.END
OPERATOR_KEY = "a"*64


class BackfillTest(unittest.TestCase):
    def setUp(self):
        # Model the collecting host using the existing offline HTTP fixtures.
        self.enterContext(patch("lingxing_openapi_probe.WINDOWS_CLIENT",False))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "queue.sqlite3"
        self.runs = self.root / "runs"
        self.runs.mkdir()
        self.key = self.root / "key"
        self.key.write_text(OPERATOR_KEY,encoding="utf-8")
        self.enterContext(patch.dict(os.environ,{DB_ENV:str(self.path),OPERATOR_ENV:str(self.key)},clear=True))
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch("backfill_routes.previous_business_day",return_value=END))
        clock = self.enterContext(patch("lingxing_backfill_worker.datetime"))
        clock.now.return_value = datetime(2026,11,30,13,tzinfo=PACIFIC)
        self.first = END - timedelta(days=1)
        self.request = self.payload()
        self.headers = {"x-ruiyi-backfill-key":OPERATOR_KEY}

    def payload(self, first=None, last=END, **updates):
        return {"start_date":str(first or self.first),"end_date":str(last),"request_id":uuid4().hex,**updates}

    def post(self, body=None, headers=None):
        return self.client.post(URL,json=body or self.request,headers=self.headers if headers is None else headers)

    def provider(self):
        fake = fixture.BatchTest()
        fake.setUp()
        self.addCleanup(fake.doCleanups)
        transport = self.enterContext(fake.client())
        client = OpenApi(transport,fixture.APP_ID,fixture.CONFIG["LINGXING_OPENAPI_APP_SECRET"],sleep=fake.sleeps.append)
        return fake, client

    def test_operator_boundary_dates_pending_and_idempotent_requests(self):
        with patch("lingxing_backfill_worker.OpenApi",side_effect=AssertionError("unexpected upstream request")):
            work(self.path,self.runs,{})
        self.assertEqual(self.post(headers={}).status_code,403)
        self.assertEqual(self.post(headers={**self.headers,"origin":"https://elsewhere.example"}).status_code,403)
        self.assertEqual(self.post(headers={**self.headers,"sec-fetch-site":"cross-site"}).status_code,403)
        pending = self.post()
        self.assertEqual((pending.status_code,pending.json()["status"]),(503,"pending_configuration"))
        self.assertEqual(self.client.get(URL).json()["jobs"],[])
        heartbeat(self.path,"ready")
        self.assertEqual(self.post(self.payload(first=END-timedelta(days=14))).status_code,422)
        self.assertEqual(self.post(self.payload(last=END+timedelta(days=1))).status_code,422)
        self.assertEqual(self.post({**self.request,"app_secret":"disallowed"}).status_code,422)
        accepted = self.post()
        self.assertEqual(accepted.status_code,202)
        self.assertEqual(accepted.headers["cache-control"],"no-store")
        job = accepted.json()["job"]
        self.assertEqual((job["status"],job["planned_days"],job["pending_dates"]),("queued",2,[str(self.first),str(END)]))
        duplicate = self.post(self.payload())
        self.assertEqual((duplicate.status_code,duplicate.json()["job"]["id"]),(200,job["id"]))
        self.assertEqual(self.post(self.payload(first=END)).status_code,409)
        self.assertEqual(self.post({**self.request,"start_date":str(END)}).status_code,409)
        stored = self.client.get("/api/v1/sync/status").json()["backfill"]
        self.assertEqual(stored["jobs"],[job])
        self.assertNotIn(OPERATOR_KEY,self.client.get(URL).text)

    def test_failed_job_resumes_only_missing_dates_and_preserves_original_files(self):
        heartbeat(self.path,"ready")
        submitted = self.post().json()["job"]
        job = claim(self.path)
        fake, client = self.provider()
        fake.limited_date = str(END)
        execute_job(self.path,self.runs,job,client,42)
        failed, = state(self.path)["jobs"]
        self.assertEqual((failed["status"],failed["completed_days"],failed["pending_dates"],failed["failure_stage"],
                          failed["failure_kind"],failed["failed_sources"]),("failed",1,[str(END)],"capture","rate_limit",["sp_products"]))
        history = self.runs / job["id"]
        initial_file = evidence_path(history,self.first).read_bytes()
        self.assertEqual(fake.sleeps,[5,15,45])
        self.assertNotIn("mock response body",self.client.get(URL).text)
        retry = self.post(self.payload(retry_job_id=submitted["id"]))
        self.assertEqual((retry.status_code,retry.json()["job"]["id"]),(202,submitted["id"]))
        fake.limited_date = None
        fake.calls.clear()
        execute_job(self.path,self.runs,claim(self.path),client,42)
        done, = state(self.path)["jobs"]
        self.assertEqual((done["status"],done["completed_days"],done["reused_days"],done["attempts"]),("complete",2,1,2))
        self.assertEqual(evidence_path(history,self.first).read_bytes(),initial_file)
        self.assertEqual(len(list(history.glob("backfill-attempt-*.json"))),2)
        self.assertEqual(sum(route == TOKEN_PATH for route,_ in fake.calls),1)
        self.assertNotIn(str(self.first),{body.get("report_date") for _,body in fake.calls})
        self.assertEqual(self.post().json()["job"]["status"],"complete")

    def test_single_active_queue_and_interrupted_worker_resume(self):
        heartbeat(self.path,"ready")
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending = [pool.submit(submit,self.path,self.first,END,uuid4().hex,None) for _ in range(4)]
            jobs = [event.result() for event in pending]
        self.assertEqual(len({job[0]["id"] for job in jobs}),1)
        self.assertEqual(sum(not reused for _,reused in jobs),1)
        job = claim(self.path)
        fake, client = self.provider()

        class Interrupted(BaseException):
            pass

        def interrupt_after_first(path, job_id, completed, reused, pending):
            report_progress(path,job_id,completed,reused,pending)
            if completed == 1:
                raise Interrupted()

        with patch("lingxing_backfill_worker.report_progress",side_effect=interrupt_after_first), self.assertRaises(Interrupted):
            execute_job(self.path,self.runs,job,client,42)
        self.assertEqual(state(self.path)["jobs"][0]["status"],"running")
        self.assertEqual(state(self.path)["jobs"][0]["completed_days"],1)
        fake.calls.clear()
        execute_job(self.path,self.runs,claim(self.path),client,42)
        self.assertEqual([body.get("report_date") for route,body in fake.calls if route == REPORT_PATH],[str(END)])
        self.assertEqual(state(self.path)["jobs"][0]["reused_days"],1)

    def test_publication_failure_retries_same_complete_captures_without_new_provider_calls(self):
        heartbeat(self.path,"ready")
        submitted = self.post().json()["job"]
        scope, listing = self.root / "scope.json", self.root / "listing.json"
        for path in (scope, listing):
            path.write_text("{}",encoding="utf-8")
        env = {DSN_ENV:"fixture-dsn",SCOPE_ENV:str(scope),LISTING_ENV:str(listing)}
        fake, client = self.provider()
        with patch("lingxing_backfill_worker.publish_captures",side_effect=WarehouseUnavailable("simulated")):
            execute_job(self.path,self.runs,claim(self.path),client,42,warehouse_env=env)
        failed, = state(self.path)["jobs"]
        self.assertEqual((failed["status"],failed["failure_stage"],failed["completed_days"],failed["pending_dates"]),
                         ("failed","warehouse",2,[]))
        self.assertEqual(self.post(self.payload(retry_job_id=submitted["id"])).status_code,202)
        fake.calls.clear()
        with patch("lingxing_backfill_worker.publish_captures",return_value={"status":"published"}) as publication:
            execute_job(self.path,self.runs,claim(self.path),client,42,warehouse_env=env)
        directory = self.runs / submitted["id"]
        publication.assert_called_once_with("fixture-dsn",(scope,listing,None),directory,self.first,END,expected_sid=42)
        self.assertEqual(fake.calls,[])
        self.assertEqual(state(self.path)["jobs"][0]["reused_days"],2)
        self.assertEqual(len(list(directory.glob("warehouse-attempt-*.json"))),1)

    def test_workbench_publication_failure_reuses_committed_days(self):
        heartbeat(self.path,"ready")
        job = self.post().json()["job"]
        scope, listing = self.root / "scope.json", self.root / "listing.json"
        for path in (scope,listing):
            path.write_text("{}",encoding="utf-8")
        db = str(self.root / "search.sqlite3")
        env = {DSN_ENV:"fixture-dsn",SCOPE_ENV:str(scope),LISTING_ENV:str(listing),SEARCH_DB_ENV:db}
        fake, client = self.provider()
        with (patch("lingxing_backfill_worker.publish_captures",side_effect=lambda *a,**kw:{
                "status":"published","store_id":"US-VALIDATION"}),
              patch("lingxing_backfill_worker.project_search_terms",side_effect=[WorkbenchUnavailable("temporary"),{}]) as project):
            execute_job(self.path,self.runs,claim(self.path),client,42,warehouse_env=env)
            state_after, = state(self.path)["jobs"]
            self.assertEqual((state_after["failure_stage"],state_after["failure_kind"],state_after["pending_dates"]),
                             ("workbench","search_term_publish",[]))
            self.assertEqual(self.post(self.payload(retry_job_id=job["id"])).status_code,202)
            fake.calls.clear()
            execute_job(self.path,self.runs,claim(self.path),client,42,warehouse_env=env)
        self.assertEqual(project.call_count,2)
        project.assert_called_with("fixture-dsn",db,"US-VALIDATION",42,self.first,END)
        self.assertEqual(fake.calls,[])
        self.assertEqual(state(self.path)["jobs"][0]["status"],"complete")

    def test_scheduled_publication_collects_business_days_before_independent_period_audit(self):
        self.scheduled_operating()

    def test_scheduled_operating_report_captures_only_dates_after_the_verified_publication(self):
        self.scheduled_operating(SimpleNamespace(sales_end_date=END-timedelta(days=2)))

    def scheduled_operating(self, matrix=None):
        day = datetime(2026,11,30,3,tzinfo=PACIFIC)
        self.assertEqual(schedule_tick(self.path,"ready",day),"queued")
        job = claim(self.path)
        scope, listing = self.root / "scope.json", self.root / "listing.json"
        for path in (scope,listing):
            path.write_text("{}",encoding="utf-8")
        env = {DSN_ENV:"fixture-dsn",SCOPE_ENV:str(scope),LISTING_ENV:str(listing)}
        fake, client = self.provider()
        outcome = {"snapshot":{"status":"saved","snapshot_date":str(day.date())}}
        result = {"pending":[str(END)]} if matrix else {"pending":[]}
        with (patch("lingxing_backfill_worker.publish_captures",return_value=outcome) as publish,
              patch("lingxing_backfill_worker.published_matrix",return_value=matrix),
              patch("lingxing_backfill_worker.publish_operating_days",return_value=result) as operating,
              patch("lingxing_backfill_worker.audit_job") as audit):
            execute_job(self.path,self.runs,job,client,42,warehouse_env=env)
        daily = [body for route,body in fake.calls if route == SALES_PATH]
        self.assertEqual((len(daily),{body["type"] for body in daily}),(28,{1,3}))
        self.assertTrue(publish.call_args.kwargs["business_dir"].is_dir())
        audit.assert_called_once_with("fixture-dsn",42,END,client,scheduled_job_id=job["id"])
        performance = [body["start_date"] for route,body in fake.calls if route == PRODUCT_PERFORMANCE_PATH]
        record = state(self.path)["jobs"][0]
        if matrix:
            self.assertEqual(performance,[str(END-timedelta(days=1)),str(END)])
            operating.assert_called_once()
            self.assertEqual((record["status"],record["failure_stage"],record["failure_date"],record["failure_kind"]),
                             ("failed","operating",str(END),"operating_publish"))
        else:
            self.assertEqual(performance,[])
            operating.assert_not_called()
            self.assertEqual(record["status"],"complete")
