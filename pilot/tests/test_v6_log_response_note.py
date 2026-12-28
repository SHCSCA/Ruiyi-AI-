"""No HTTP, PostgreSQL, credentials or account lookups are used here."""
import json
from types import SimpleNamespace
from unittest import TestCase

from lx_collect_routes import PATHS
from v6_log_response_note import attach, summarize


def envelope(**kw):
    return json.dumps(dict({"code": 102}, **kw), ensure_ascii=False).encode("utf-8")


class LogResponseNote(TestCase):
    def test_status_alone_is_not_evidence(self):
        for body in (envelope(), envelope(message="请求错误"), envelope(message="102"),
                     envelope(error_details=[]), envelope(message="Date shown as an example"),
                     envelope(message="并非权限不足"), envelope(msg="不是今天数据未生成")):
            self.assertEqual(summarize(body), dict(reason="unclassified", source="none"))

    def test_cases_from_explicit_text_only(self):
        for text, reason in (
                ("当日数据尚未生成", "day_not_ready"),
                ("Today’s data is not available", "day_not_ready"),
                ("操作日志不支持查询当天数据", "today_excluded"),
                ("只支持查询昨天及以前的数据", "today_excluded"),
                ("结束日期不能大于昨天", "today_excluded"),
                ("end_date: 必须早于当前日期", "today_excluded"),
                ("结束日期不能大于今天", "date_range"),
                ("开始时间不能大于结束时间", "date_range"),
                ("日期范围不能超过7天", "date_range"),
                ("参数错误：结束时间格式错误。", "date_argument"),
                ("start_date不能为空", "date_argument"),
                ("参数不合法", "parameter"),
                ("广告账户未授权", "permission"),
                ("Permission denied", "permission"),
                ("access_token过期", "authentication"),
                ("访问过于频繁", "rate_limit"),
                ("Too many requests", "rate_limit"),
                ("每日调用次数已达上限", "quota")):
            with self.subTest(reason=reason):
                self.assertEqual(summarize(envelope(message=text)), dict(reason=reason, source="message"))
                self.assertEqual(summarize(envelope(code="102", msg=text)), dict(reason=reason, source="msg"))

    def test_detail_precedence_conflicts_and_multiple_sources(self):
        details=[dict(field="end_date",msg="必须小于当前日期")]
        self.assertEqual(summarize(envelope(code="0102",error_details=details)),
                         dict(reason="today_excluded",source="error_details"))
        details[0]["field"]="unknown_field"
        self.assertEqual(summarize(envelope(error_details=details)),dict(reason="unclassified",source="none"))
        for detail in (["今天数据暂未生成"], {"msg":"今天数据暂未生成"},
                       [{"error_message":"今天数据暂未生成"}], "今天数据暂未生成"):
            self.assertEqual(summarize(envelope(message="参数错误", error_details=detail)),
                             dict(reason="day_not_ready", source="error_details"))
        self.assertEqual(summarize(envelope(message="无权限", error_details=["请求太频繁"])),
                         dict(reason="conflicting", source="multiple"))
        self.assertEqual(summarize(envelope(message="无权限", msg="未授权")),
                         dict(reason="permission", source="multiple"))

    def test_unrecognized_fields_cannot_create_evidence_or_escape(self):
        note = summarize(envelope(message="private text", error_details=[{"message":"private reference",
                              "value":"无权限","URL":"Too many requests"}],
                              generated_message="invalid signature", note="无权限"))
        self.assertEqual(note,dict(reason="unclassified",source="none"))
        self.assertEqual(summarize(envelope(message="user details: Permission denied")),
                         dict(reason="unclassified",source="none"))
        self.assertEqual(summarize(envelope(message="private reference", error_details=[{"message":"无权限"}])),
                         dict(reason="permission",source="error_details"))

    def test_ambiguous_malformed_oversize_and_success_documents_are_rejected(self):
        for raw in (b'{"code":102,"code":102}', b'{"code":102,"msg":"a","msg":"b"}',
                    b'{"code":102,"data":NaN}', b'\xff', b'[', None, {}, b'[]',
                    b'['*4096+b']'*4096, b' '*65537, envelope(success=True),
                    envelope(success="false"), envelope(data=[{}]), envelope(data={"msg":"无权限"}),
                    envelope(code=102.0), envelope(code=True), envelope(code=429), envelope(code=0),
                    envelope(code="00000000102")):
            self.assertIsNone(summarize(raw))
        self.assertEqual(summarize(envelope(message=" "*300+"无权限",error_details=["无权限"]*33)),
                         dict(reason="unclassified",source="none"))

    def test_only_pinned_sp_log_observations_reach_result(self):
        job=SimpleNamespace(endpoint_id=1, path=PATHS[1], sponsored_type="sp")
        orig=dict(reason="upstream",status="retry",provider_status="provider_102")
        note=summarize(envelope(message="未授权"))
        exc=SimpleNamespace(log_note=note)
        result=orig.copy()
        attach(result,job,exc)
        self.assertEqual(result,{**orig,"log_note":dict(reason="permission",source="message")})
        note["source"]="private reference"
        self.assertEqual(result["log_note"],dict(reason="permission",source="message"))
        for change in (dict(endpoint_id=2),dict(path=PATHS[6]),dict(sponsored_type="sb")):
            result=orig.copy()
            attach(result,SimpleNamespace(**{**vars(job),**change}),SimpleNamespace(log_note=summarize(envelope())))
            self.assertEqual(result,orig)
        for invalid in (None,"private text",{"reason":"private","source":"msg"},
                        {"reason":"permission","source":"private"},
                        {"reason":"conflicting","source":"msg"},
                        {"reason":"permission","source":"msg","private":"sensitive"},
                        {"reason":[],"source":"msg"}):
            result=orig.copy()
            attach(result,job,SimpleNamespace(log_note=invalid))
            self.assertEqual(result,orig)
        result={**orig,"provider_status":"provider_1020"}
        attach(result,job,SimpleNamespace(log_note=summarize(envelope())))
        self.assertNotIn("log_note",result)
