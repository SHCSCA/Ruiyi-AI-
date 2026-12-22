"""Passive, bounded evidence for rejected SP operation-log reads.

An error number, date of dispatch or lack of sales never implies a cause.
Read only the final error envelope already in hand. Nothing here opens a
connection, retries, persists an error body, or changes a queue verdict.
"""
from __future__ import annotations

from collections.abc import Mapping
import re

from lx_collect_routes import Job, PATHS
from lx_contract import redact_sensitive, strict_loads


_MAX_BYTES = 65536
_TEXT = ("message", "msg")
_DETAIL_TEXT = (*_TEXT, "error_message", "error_msg", "reason", "description")
_SOURCES = frozenset((*_TEXT, "error_details", "none", "multiple"))
_DATE = r"(?:start_?date|end_?date|report_?date|开始日期|结束日期|开始时间|结束时间|查询日期|查询时间|日期|时间)"
_DATE_FIELDS = frozenset(("start_date", "end_date", "report_date", "startDate", "endDate", "reportDate"))
_TODAY = r"(?:今天|今日|当天|当日|当前日期)"
_YESTERDAY = r"(?:昨天|昨日|前一天)"
# Each rule describes the provider's explicit wording, not a documented
# mapping for code 102. Full matches avoid recognizing text in arbitrary
# echoes, credentials, URLs, hints about other errors, or negated examples.
_RULES = (
    ("day_not_ready", rf"{_TODAY}(?:的)?(?:操作日志|报表|数据)(?:尚未|暂未|还未|未)(?:生成|准备好|就绪|更新|同步|开放|出齐)(?:，请稍后再试)?"
                      r"|(?:today(?:['’]s)?|current day) (?:data|report|logs?) (?:is |are )?not (?:yet )?(?:ready|available)"),
    ("today_excluded", rf"(?:本接口|该接口|操作日志|查询日期|查询范围)?(?:暂不支持|不支持|不允许|不可|不能)(?:查询|获取|选择)?{_TODAY}(?:的)?(?:数据|操作日志|日期|日志)?"
                       rf"|{_DATE}(?:(?:不能|不可|不得)(?:为|是|包含|大于等于|大于或等于|>=)|(?:必须|需)(?:小于|早于)){_TODAY}"
                       rf"|(?:{_DATE})(?:不能大于|不能超过|最晚为|最晚只能为){_YESTERDAY}"
                       rf"|(?:本接口|该接口|操作日志|查询范围)?(?:仅|只)(?:能|支持|可)(?:查询|获取)?{_YESTERDAY}(?:及|和|或)(?:以前|之前)(?:的)?(?:数据|日志)?"
                       r"|(?:today|current day) (?:is )?(?:not supported|not allowed)"),
    ("date_range", rf"{_DATE}(?:范围|区间|跨度|间隔)?(?:有误|错误|非法|不合法|不正确|不在允许范围内|超出限制|超出范围|过大)"
                   rf"|{_DATE}(?:范围|区间|跨度|间隔)?(?:不可|不能|不得)(?:大于|超过|晚于|早于)(?:{_DATE}|{_TODAY}|[0-9]{{1,4}}天)"
                   r"|invalid date range|date range (?:is )?(?:invalid|too large)"),
    ("date_argument", rf"{_DATE}(?:参数)?(?:不能为空|必填|格式错误|格式不正确|不能为空值|格式不合法)"
                      r"|(?:invalid|missing) (?:start_?date|end_?date|report_?date|date format)"),
    ("permission", r"(?:接口|用户|当前用户|帐号|账号|应用|店铺|广告账号|广告账户)?(?:无权限|权限不足|未授权|未开通权限|授权已过期|无访问权限)"
                   r"|无权访问(?:此|该)接口|permission denied|access denied|unauthorized|forbidden"),
    ("authentication", r"(?:access[_ ]?token|token|签名|令牌|身份验证)(?:无效|已过期|过期|错误|失败|失效)"
                       r"|(?:invalid|expired) (?:access[_ ]?token|token|signature)|authentication failed"),
    ("rate_limit", r"(?:接口|请求|调用|访问|查询)(?:频率过高|过于频繁|太频繁|被限流|频率超限)"
                   r"|请求限流|触发限流|too many requests|rate limit(?: exceeded)?"),
    ("quota", r"(?:接口|每日|今日|当日|每天|日)?(?:调用|查询|请求)?(?:次数|额度|配额)(?:超限|已用尽|已达上限|超过限制|不足)"
              r"|(?:daily )?quota exceeded"),
    ("parameter", r"(?:请求|输入|传入|接口)?参数(?:校验失败|验证失败|异常|不合法|无效|有误|错误|不正确)"
                  r"|(?:invalid|missing) parameters?|parameter (?:error|validation failed)"),
)
_PATTERNS = tuple((key, re.compile(expr, re.IGNORECASE | re.ASCII)) for key, expr in _RULES)
_REASONS = frozenset(key for key, _ in _RULES) | {"unclassified", "conflicting"}


def _diagnostics(doc):
    for field in _TEXT:
        yield field, doc.get(field)
    details = doc.get("error_details")
    if isinstance(details, list) and len(details) > 32:
        return
    for item in details if isinstance(details, list) else [details]:
        if isinstance(item, dict):
            field = item.get("field")
            for key in _DETAIL_TEXT:
                detail = item.get(key)
                yield "error_details", detail
                if isinstance(field, str) and field in _DATE_FIELDS and isinstance(detail, str) and len(detail) <= 128:
                    yield "error_details", field + detail.strip()
        else:
            yield "error_details", item


def _classify(value):
    if type(value) is not str or not 0 < len(value) <= 256:
        return None
    text = value.strip().rstrip(".。!！")
    text = re.sub(r"^(?:请求)?参数(?:校验失败|验证失败|不合法|错误|有误)[：:]\s*", "", text)
    text = re.sub(rf"^({_DATE})\s*[：:]?\s*", r"\1", text, flags=re.ASCII | re.IGNORECASE)
    return next((key for key, pattern in _PATTERNS if pattern.fullmatch(text)), None)


def _rejection(raw: bytes) -> dict | None:
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_BYTES:
        return None
    try:
        doc = strict_loads(raw)
    except (ValueError, RecursionError, OverflowError):
        return None
    if not isinstance(doc, dict):
        return None
    code = doc.get("code")
    if not (type(code) is int and code == 102 or type(code) is str and re.fullmatch(r"0{0,7}102", code)):
        return None
    if doc.get("success") is not None and doc["success"] is not False:
        return None
    if doc.get("data") not in (None, [], {}):
        return None
    return doc


def _summary(doc):
    hits = {(reason, source) for source, value in _diagnostics(doc)
            if (reason := _classify(value)) is not None}
    # A generic "parameter error" wrapper can carry a specific detail.
    if any(reason != "parameter" for reason, _ in hits):
        hits = {(reason, source) for reason, source in hits if reason != "parameter"}
    if not hits:
        return dict(reason="unclassified", source="none")
    if len({reason for reason, _ in hits}) > 1:
        return dict(reason="conflicting", source="multiple")
    reason, source = next(iter(hits))
    return dict(reason=reason, source=source if len(hits) == 1 else "multiple")


def summarize(raw: bytes) -> dict[str, str] | None:
    """Call only for an existing #1 HTTP 200 failure. Return enum values only."""
    doc = _rejection(raw)
    return _summary(doc) if doc is not None else None


# Lingxing's OpenAPI chain number is not necessarily an RFC UUID.
_REQUEST_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def _request_id(doc, token, signed, headers):
    # Only the exact root field is a source. Aliases and HTTP headers may
    # invalidate it, never supply one. Never search error text for IDs.
    value = doc.get("request_id")
    if type(value) is not str or not _REQUEST_ID.fullmatch(value) or redact_sensitive(doc) != doc:
        return None
    candidate = value.lower().replace("-", "")
    if not isinstance(signed, Mapping):
        return None
    for secret in (token, *signed.values()):
        if isinstance(secret, str) and candidate in secret.lower().replace("-", ""):
            return None
    for fields in (doc, headers if isinstance(headers, Mapping) else {}):
        for key, other in fields.items():
            name = re.sub("[-_]", "", key.lower())
            if name in ("requestid", "xrequestid"):
                if type(other) is not str or other.lower() != value.lower():
                    return None
            elif name in ("authorization", "xmcpkey", "setcookie", "cookie", "accesstoken", "refreshtoken"):
                if isinstance(other, str) and candidate in other.lower().replace("-", ""):
                    return None
    return value


def annotate(error, job, params, raw, *, token, signed, headers=None):
    """Annotate the final SP log rejection privately, never its string or public note."""
    if type(job) is not Job or job.endpoint_id != 1 or job.path != PATHS[1] or job.sponsored_type != "sp":
        return
    doc = _rejection(raw)
    error.log_note = _summary(doc) if doc is not None else None
    if doc is None or type(params) is not dict:
        return
    offset = params.get("offset")
    if type(offset) is not int or not 0 <= offset < 2**63:
        return
    expected = job.request(1000, 1, offset, None)
    if (params.keys() != expected.keys() or any(
            type(params[k]) is not type(v) or params[k] != v for k, v in expected.items())):
        return
    error.log_request_offset = offset
    try:
        request = _request_id(doc, token, signed, headers)
    except (ValueError, RecursionError, TypeError, AttributeError, OverflowError):
        return
    if request is not None:
        error.log_request_id = request


def attach(info: dict, job, exc) -> None:
    """Copy a previously summarized rejection into one collector result only."""
    if (getattr(job, "endpoint_id", None) != 1 or getattr(job, "path", None) != PATHS[1]
            or getattr(job, "sponsored_type", None) != "sp"
            or info.get("provider_status") != "provider_102"):
        return
    note = getattr(exc, "log_note", None)
    if type(note) is not dict or set(note) != {"reason", "source"}:
        return
    reason, source = note["reason"], note["source"]
    if (type(reason) is str and reason in _REASONS and type(source) is str and source in _SOURCES
            and (reason == "unclassified") == (source == "none")
            and (reason != "conflicting" or source == "multiple")):
        info["log_note"] = dict(reason=reason, source=source)
