"""Failing worker diagnostics must be numeric, scoped and free of request data."""
from contextlib import nullcontext
from datetime import date
import gzip
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import httpx
import lingxing_openapi_probe as probe
from test_v6_store import SID, STORE, item, page
from v6_schedule import SharedGrant
import v6_worker as worker


class FailedProbe(unittest.TestCase):
    def request(self,responses,*,success_code=0):
        sleep=MagicMock()
        api=probe.OpenApi(None,None,None,sleep=sleep)
        send=MagicMock(side_effect=responses)
        with self.assertRaises(probe.ProbeError) as error:
            api.request(send,success_code=success_code,declined="test",
                        rate_limit_codes=(probe.RATE_LIMIT,probe.PRODUCT_PERFORMANCE_RATE_LIMIT))
        return error.exception, [c.args[0] for c in sleep.call_args_list]

    def test_business_codes_do_not_report_successful_http_status(self):
        for wire,expected in ((10342,10342),("0102",102),(2001005,2001005)):
            with self.subTest(wire=wire):
                exc,delays=self.request([httpx.Response(200,json={"code":wire,"msg":"private"})])
                self.assertEqual(exc.provider_code,expected)
                self.assertIsNone(exc.http_status)
                self.assertEqual(worker.failure_details(exc),dict(provider_code=expected))
                self.assertNotIn("private",str(exc))
                self.assertEqual(delays,[])

    def test_unrecognized_body_http_success_and_non_status_numbers_are_omitted(self):
        samples=[{"code":True},{"code":None},{"code":"105 secret"},{"code":1.05},
                 {"code":10**11},{"other_status":401},["500"]]
        for response in [httpx.Response(200,json=x) for x in samples]+[httpx.Response(200,content=b"not JSON")]:
            exc,_=self.request([response])
            self.assertEqual(worker.failure_details(exc),{})
        exc,_=self.request([httpx.Response(200,json={"code":0})],success_code=200)
        self.assertEqual(worker.failure_details(exc),{})
        for o in (probe.ProbeError("HTTP 500, 103"), probe.RateLimitError("local_request_budget"),
                  probe.ProbeError("example",provider_code=True,http_status=200),
                  probe.ProbeError("example",provider_code="103",http_status="403"),
                  probe.ProbeError("example",provider_code=0,http_status=999),
                  httpx.ReadTimeout("HTTP 500, 103"),ValueError("private 401")):
            self.assertEqual(worker.failure_details(o),{})

    def test_http_errors_never_forward_provider_payload(self):
        for status in (302,400,401,httpx.codes.FORBIDDEN,500):
            exc,delays=self.request([httpx.Response(status,json={"code":102,"msg":"private"})])
            self.assertEqual(worker.failure_details(exc),dict(http_status=int(status)))
            self.assertIs(type(exc.http_status),int)
            self.assertIsNone(exc.provider_code)
            self.assertEqual(delays,[])

    def test_retry_sequence_reports_only_final_error_without_extra_attempts(self):
        for response,expected in (
                (httpx.Response(429),dict(http_status=429)),
                (httpx.Response(200,json={"code":"103"}),dict(provider_code=103)),
                (httpx.Response(200,json={"code":3001008}),dict(provider_code=3001008))):
            exc,delays=self.request([response]*4)
            self.assertEqual(worker.failure_details(exc),expected)
            self.assertEqual(delays,[5,15,45])
            self.assertEqual(worker.failure_code(exc,"control"),"rate_limit")
        exc,delays=self.request([httpx.Response(502),httpx.Response(503),httpx.Response(504)])
        self.assertEqual(worker.failure_details(exc),dict(http_status=504))
        self.assertEqual(delays,[1,3])
        self.assertEqual(worker.failure_code(exc,"control"),"network")
        exc,delays=self.request([httpx.Response(429),httpx.Response(200,json={"code":102})])
        self.assertEqual(worker.failure_details(exc),dict(provider_code=102))
        self.assertEqual(delays,[5])


class WorkerControl(unittest.TestCase):
    def test_scheduler_diagnostics_only_allow_numeric_status_and_known_phase(self):
        from v6_schedule import _report
        self.assertEqual(_report(dict(status="retry",provider_code=123,http_status=503,failed_at="capture",
                                      msg="private",url="discard",profile_id="private")),
                         dict(status="retry",provider_code=123,http_status=503,failed_at="capture"))
        for invalid in (0,True,"503",99999999999):
            self.assertEqual(_report(dict(provider_code=invalid,http_status=invalid,failed_at="private")), {})
        self.assertNotIn("http_status",_report(dict(http_status=200)))
    def run_control(self,response):
        # A complete staged first receipt needs just the independent second capture.
        first=page([item("B000000001")])
        lease=SimpleNamespace(store_id=STORE,task_key="fixture",report_date=date.fromisoformat(first.meta["request"]["start_date"]),
                              run_id="staged",phase="manual",page=1,offset=1,total=1)
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[(first.meta,gzip.compress(first.body))]
        ctx=dict(store_id=STORE,sid=SID,scope_id="scope",stage="preview")
        transport=MagicMock()
        transport.post.return_value=response
        api=probe.OpenApi(transport,None,None,clock=lambda:first.observed.timestamp()+86400,sleep=MagicMock())
        api.signed_query=MagicMock(return_value={})
        api.authenticate=MagicMock(return_value="private-auth-fixture")
        grant=SharedGrant()
        with patch.object(worker.queue,"claim",return_value=lease), \
             patch.object(worker.queue,"fail") as fail, \
             patch.object(worker,"api_session",return_value=nullcontext(api)), \
             patch.object(worker,"ingest",return_value=dict(state="checked",scope="scope",batch="old")) as sink, \
             patch.object(worker,"append") as publish, \
             patch.object(worker,"readback",return_value={"status":"retry"}):
            result=worker.run_once(db,ctx,task="fixture",connector="relay",egress="unused",grant=grant)
        self.assertEqual(result["failed_at"],"control")
        self.assertNotIn("private",json.dumps(result))
        self.assertNotIn("http:",json.dumps(result))
        self.assertNotIn("https:",json.dumps(result))
        self.assertEqual(transport.post.call_count,1)
        self.assertEqual(transport.post.call_args.kwargs["json"]["length"],2000)
        self.assertEqual(transport.post.call_args.kwargs["json"]["start_date"],first.meta["request"]["start_date"])
        self.assertEqual(sink.call_count,1)
        self.assertEqual(sink.call_args.args[3][0].body,first.body)
        publish.assert_not_called()
        api.authenticate.assert_called_once()
        return result,fail.call_args.args[2],api,grant

    def test_refused_control_reuses_first_page_and_keeps_upstream_retry(self):
        result,code,_,_=self.run_control(httpx.Response(200,json={"code":999,"msg":"private details"}))
        self.assertEqual(code,"upstream")
        self.assertEqual(result,dict(status="retry",failed_at="control",error_class="ProbeError",provider_code=999))

    def test_wrapped_grant_failure_keeps_original_status_and_shared_cooldown(self):
        for response,expected in ((httpx.Response(401),dict(http_status=401)),
                                  (httpx.Response(200,json={"code":2001005}),dict(provider_code=2001005))):
            result,code,api,grant=self.run_control(response)
            self.assertEqual(code,"rate_limit")
            self.assertEqual(result,dict(status="retry",failed_at="control",error_class="RateLimitError",**expected))
            with self.assertRaises(probe.RateLimitError) as caught:
                with grant(api):
                    self.fail("should still be cooling down")
            self.assertEqual(worker.failure_details(caught.exception),{})
            api.authenticate.assert_called_once()
