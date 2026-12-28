"""Read the last wire result only. Network and signing are replaced locally."""
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import lx_collect as capture
from lingxing_openapi_probe import OpenApi, ProbeError
from lx_collect_routes import Job
from v6_log_response_note import attach


ID = "A12b4567-8abc-DEF0-0000-bbccaaff0011"
OTHER = "ABCD1234-5678-9ABC-1234-000000000000"
LOG = Job(1, 1, "2026-12-21", "21", sponsored_type="sp", operate_type="campaigns")


def reply(body=None, status=200, headers=None):
    if body is None:
        body = {}
    if isinstance(body, dict):
        body = json.dumps(dict({"code": 102, "message": "参数错误"}, **body), ensure_ascii=False).encode()
    return SimpleNamespace(status_code=status, is_success=(status == 200), content=body, headers=headers or {})


class PrivateFailure(TestCase):
    def setUp(self):
        self.enterContext(patch.object(capture, "require_ad_host", return_value=None))
        self.transport = Mock()
        self.api = OpenApi(self.transport, "mock", "mock", sleep=lambda _: None)
        self.api.signed_query = Mock(return_value={})

    def error(self, result, *, job=LOG, token="fake", params=None):
        if params is None:
            params = job.request(1000, 1, 0, None)
        self.transport.post.reset_mock(side_effect=True)
        self.transport.post.side_effect = [result]
        with self.assertRaises(capture.CaptureError) as raised:
            capture._fetch(self.api, token, job, params, 0)
        self.transport.post.assert_called_once()
        return raised.exception

    def test_exact_non_rfc_identifier_does_not_change_public_note_or_message(self):
        for offset in (0, 413, 1000):
            params = LOG.request(1000, 2 if offset else 1, offset, None)
            exc = self.error(reply({"code": "102", "request_id": ID}), params=params)
            self.assertEqual((exc.log_request_id, exc.log_request_offset), (ID, offset))
            self.assertEqual(str(exc), "provider_102")
            self.assertNotIn(ID, repr(exc))
            item = dict(provider_status="provider_102")
            attach(item, LOG, exc)
            self.assertEqual(item, dict(provider_status="provider_102",
                                       log_note=dict(reason="parameter", source="message")))

    def test_no_ids_from_text_aliases_or_conflicting_fields(self):
        for body in ({"requestId": ID}, {"message": ID}, {"trace_id": ID}, {"error_details": {"request_id": ID}},
                     {"request_id": ID, "requestId": OTHER}, {"request_id": ID, "request-id": None},
                     {"request_id": ID, "access_token": ID}, {"request_id": ID, "message": "Bearer " + ID},
                     *({"request_id": x} for x in (ID+"\n", " "+ID, "A"*32, "X"+ID[1:], ID+"?", None, 102, [], {}))):
            with self.subTest(body=body):
                exc = self.error(reply(body))
                self.assertFalse(hasattr(exc, "log_request_id"))
                self.assertEqual(exc.log_request_offset, 0)
        for headers in ({"X-Request-Id": OTHER}, {"Authorization": "Bearer " + ID}):
            self.assertFalse(hasattr(self.error(reply({"request_id": ID}, headers=headers)), "log_request_id"))
        for secret in (ID, ID.lower(), ID.upper().replace("-", "")):
            self.assertFalse(hasattr(self.error(reply({"request_id": ID}), token=secret), "log_request_id"))
        self.api.signed_query.return_value = {"app_key": ID.lower()}
        self.assertFalse(hasattr(self.error(reply({"request_id": ID})), "log_request_id"))

    def test_fixed_request_types_and_scope_are_required(self):
        for changes in ({"offset": -1}, {"offset": 2**63}, {"offset": False}, {"offset": 0.0},
                        {"length": 1000.0}, {"length": 100}, {"sid": True}, {"log_source": "api"},
                        {"operate_type": "targets"}, {"end_date": "2026-12-22"}, {"next_token": ""}):
            with self.subTest(changes=changes):
                params = {**LOG.request(1000, 1, 0, None), **changes}
                exc = self.error(reply({"request_id": ID}), params=params)
                self.assertFalse(hasattr(exc, "log_request_id"))
                self.assertFalse(hasattr(exc, "log_request_offset"))
        for job in (Job(1, 1, LOG.report_date, "21", sponsored_type="sd", operate_type="campaigns"),
                    Job(2, 1, LOG.report_date, "21")):
            exc = self.error(reply({"request_id": ID}), job=job)
            self.assertFalse(hasattr(exc, "log_request_id"))
            self.assertFalse(hasattr(exc, "log_request_offset"))

    def test_only_the_final_rejected_response_is_used(self):
        for obj in (reply({"request_id": ID, "success": True}), reply({"request_id": ID, "data": [{}]}),
                    reply({"request_id": ID, "code": 30101}), reply({"request_id": ID}, status=403),
                    reply({"request_id": ID, "message": "a"*65536}),
                    reply(('{"code":102,"request_id":"%s","request_id":"%s"}' % (ID, OTHER)).encode())):
            exc = self.error(obj)
            self.assertFalse(hasattr(exc, "log_request_id"))
            self.assertFalse(hasattr(exc, "log_request_offset"))
        self.transport.post.reset_mock()
        self.transport.post.side_effect = [reply({"request_id": ID}, status=503), reply({"request_id": OTHER})]
        with self.assertRaises(capture.CaptureError) as raised:
            capture._fetch(self.api, "fake", LOG, LOG.request(1000, 1, 0, None), 0)
        self.assertEqual(raised.exception.log_request_id, OTHER)
        self.assertEqual(self.transport.post.call_count, 2)
        self.transport.post.side_effect = [reply({"request_id": ID}, status=503), ProbeError("refused")]
        with self.assertRaisesRegex(capture.CaptureError, "^upstream_protocol_error$"):
            capture._fetch(self.api, "fake", LOG, LOG.request(1000, 1, 0, None), 0)
