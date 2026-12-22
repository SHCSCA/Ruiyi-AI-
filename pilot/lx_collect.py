"""Page-level, read-only Lingxing ad collection into a private, replayable spool.

Pass a configured OpenApi instance and an in-memory token from the verified
worker. No global proxy changes, credential files, implicit redirects or mutation
routes. The response bytes are captured before JSON parsing or row projection.
"""
from contextlib import contextmanager
from datetime import datetime
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time

from lingxing_openapi_probe import (
    API_ORIGIN, PACIFIC, ProbeError, RateLimitError, TransientRequestError, provider_code, require_ad_host,
)
from lx_collect_routes import (
    AUDIENCES, CURSOR, DAILY, HOURS, SINGLE, Job, jobs_for_day, plan_for_day,
)
from lx_contract import VERSION, endpoint_contract, redact_sensitive, strict_loads

__all__ = ["Job", "jobs_for_day", "plan_for_day", "collect", "iter_pages", "business_rows"]


class CaptureError(ProbeError):
    """Safe for task records. Never include the endpoint response or signed URL."""


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _encode(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")


def _directory(root, job):
    if type(job) is not Job or endpoint_contract(job.endpoint_id)["path"] != job.path:
        raise CaptureError("route_unverified")
    if redact_sensitive(job.scope) != job.scope:
        raise CaptureError("unexpected_credentials")
    return Path(root) / job.key


def _private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or (os.name != "nt" and (path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid())):
        raise CaptureError("private_directory_required")


@contextmanager
def _exclusive(directory):
    """Release automatically even when the process dies between two pages."""
    path = directory / ".lock"
    if path.is_symlink():
        raise CaptureError("invalid_lock")
    with open(path, "a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                if not handle.tell():
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise CaptureError("job_already_running") from None
        yield


def _atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, prefix=".stage-") as handle:
        tmp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        # Windows may hold a short-lived reader handle while a progress monitor
        # copies the last complete manifest. Never unlink the valid destination.
        for retry in range(7):
            try:
                os.replace(tmp, path)
                break
            except PermissionError as exc:
                if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32) or retry==6:
                    raise
                time.sleep(0.025 * 2**retry)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


def _read(path):
    if path.is_symlink() or not path.is_file():
        raise CaptureError("missing_or_unsafe_page")
    return path.read_bytes()


def _fetch(api, token, job, params, delay):
    require_ad_host()
    response = signed = None
    headers = {"Authorization": "Bearer " + token}
    if job.endpoint_id in CURSOR:
        headers["X-API-VERSION"] = "2"

    def send():
        nonlocal response, signed
        # An interrupted retry must not report identifiers from a previous response.
        response = signed = None
        # Applies to the first call of every job and to every retry.
        api.sleep(delay)
        signed = api.signed_query(token, params)
        response = api.transport.post(
            API_ORIGIN + job.path, json=params, params=signed,
            headers=headers, follow_redirects=False,
        )
        return response

    # Reuse the existing finite 429, provider throttle, transport and 5xx retry budgets.
    try:
        api.request(send, success_code=0, declined="广告只读查询未通过")
    except (RateLimitError, TransientRequestError):
        raise
    except ProbeError:
        if response is not None:
            if response.status_code != 200:
                raise CaptureError(f"http_{response.status_code}") from None
            try:
                body = strict_loads(response.content)
                code = provider_code(body) if isinstance(body, dict) else None
            except (ValueError, RecursionError, ProbeError):
                code = None
            if code is not None:
                error=CaptureError(f"provider_{code}")
                if code==102 and job.endpoint_id==1 and job.sponsored_type=="sp":
                    from v6_log_response_note import annotate
                    annotate(error, job, params, response.content, token=token, signed=signed,
                             headers=getattr(response, "headers", None))
                raise error from None
        raise CaptureError("upstream_protocol_error") from None
    return response.content, datetime.fromtimestamp(api.clock(), PACIFIC).isoformat(timespec="microseconds")


def _safe_body(raw):
    try:
        payload = strict_loads(raw)
    except (ValueError, RecursionError):
        raise CaptureError("ambiguous_json") from None
    if not isinstance(payload, dict) or provider_code(payload) != 0:
        raise CaptureError("invalid_envelope")
    # Pagination tokens are not OAuth tokens. Preserve them only in the original
    # response. Never copy their plaintext into diagnostics or SQL request fields.
    content = {k: v for k, v in payload.items() if k not in {"next_token", "nextToken"}}
    if redact_sensitive(content) != content:
        raise CaptureError("unexpected_credentials")
    for name in ("next_token", "nextToken"):
        token = payload.get(name)
        if token not in (None, "") and (
            not isinstance(token, str) or not token.strip() or len(token) > 4096 or redact_sensitive(token) != token
        ):
            raise CaptureError("invalid_cursor")
    return payload


def business_rows(endpoint_id, payload):
    """Strictly identify the row boundary, including nested analytics and file descriptors."""
    value = payload.get("data")
    if endpoint_id in {40, 45, 46}:
        value = value.get("list") if isinstance(value, dict) else None
    if endpoint_id == 66 and isinstance(value, dict):
        value = [value] if value else []
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise CaptureError("invalid_row_container")
    return value


def _total(n):
    if type(n) is not int or n < 0:
        raise CaptureError("invalid_total")
    return n


def _check_scopes(job, rows):
    i, day = job.endpoint_id, job.report_date
    campaigns = {str(c) for c in job.campaign_ids}
    for r in rows:
        if i in DAILY or i in HOURS or i in AUDIENCES or i == 41:
            if r.get("report_date") != day:
                raise CaptureError("day_mismatch")
        if i in HOURS and (not re.fullmatch(r"[0-9]{1,2}", str(r.get("hour"))) or int(r["hour"]) > 23):
            raise CaptureError("hour_mismatch")
        if i == 1:
            # Preserve the wire type. An SP campaign negative is never a group record.
            accepted = ("campaigns", "sbCampaigns") if (
                job.sponsored_type == "sb" and job.operate_type == "campaigns"
            ) else (job.operate_type,)
            campaign_negative=False
            if job.sponsored_type=="sp" and job.operate_type=="negativeKeywords":
                from v6_sp_log_kinds import is_campaign_negative
                campaign_negative=is_campaign_negative(r)
            if (r.get("sponsored_type") != job.sponsored_type or
                    (r.get("operate_type") not in accepted and not campaign_negative)
                    or str(r.get("operate_time", ""))[:10] != day):
                raise CaptureError("operation_scope_mismatch")
        if i == 2 and str(r.get("actionAt", ""))[:10] != day:
            raise CaptureError("rule_date_unverified")
        profile = r.get("profile_id", r.get("profileId"))
        if profile is not None and job.profile_id and str(profile) != job.profile_id:
            raise CaptureError("profile_mismatch")
        if i in HOURS and profile is None:
            raise CaptureError("missing_hourly_profile")
        if i == 53 and job.campaign_id is not None:
            if type(r.get("campaign_id")) not in (int, str) or str(r["campaign_id"]) != str(job.campaign_id):
                raise CaptureError("campaign_mismatch")
            if job.profile_id and str(r.get("profile_id")) != job.profile_id:
                raise CaptureError("profile_mismatch")
        if campaigns and str(r.get("campaign_id")) not in campaigns:
            raise CaptureError("campaign_mismatch")
        if i == 39 and str(r.get("advertiser_id")) != str(job.advertiser_id):
            raise CaptureError("advertiser_mismatch")
        if i in (44, 66) and (
            r.get("country") != job.country or str(r.get("data_start_time", ""))[:10] != day
            or r.get("report_period") != ("DAY" if i == 44 else "WEEK")
        ):
            raise CaptureError("aba_scope_mismatch")


# Keep the signed-off natural keys for high-volume projections separate from
# provider event rows: two same-second events can legitimately share their text.
_COMMON = ("profile_id", "campaign_id")
_GROUP = (*_COMMON, "ad_group_id")
_KEYS = {
    **dict.fromkeys((3, 11, 19, 48, 54, 60), _COMMON),
    **dict.fromkeys((5, 13, 20, 49, 55, 61), _GROUP),
    **dict.fromkeys((6, 21, 50, 62), (*_GROUP, "ad_id")),
    **dict.fromkeys((7, 51, 58), (*_GROUP, "keyword_id")),
    **dict.fromkeys((8, 22, 52, 53, 59, 63, 64), (*_GROUP, "target_id")),
    **dict.fromkeys((10, 15), (*_GROUP, "target_id", "match_type", "query")),
    4: (*_COMMON, "placement_type"),
    12: (*_COMMON, "placement_type", "creative_type"),
}


def _check_keys(i, rows, seen):
    if i not in _KEYS:
        return
    for row in rows:
        if not all(k in row for k in _KEYS[i]):
            raise CaptureError("missing_identity")
        # Do not round an ID to a floating point representation, or case-fold a query.
        key = tuple(None if row[k] is None else str(row[k]) for k in _KEYS[i])
        identity = hashlib.sha256(_encode(key)).digest()[:16]
        if identity in seen:
            raise CaptureError("duplicate_identity")
        seen.add(identity)


class _Progress:
    def __init__(self):
        self.page = self.count = 0
        self.expected = self.cursor = None
        self.keys, self.cursors, self.pages = set(), set(), set()
        self.status = "partial"

    def advance(self, job, payload, rows, limit):
        i = job.endpoint_id
        if payload.get("error_details"):
            raise CaptureError("partial_provider_error")
        if len(rows) > limit and i not in SINGLE:
            raise CaptureError("oversized_page")
        if rows:
            digest = _digest(json.dumps(rows, default=str, sort_keys=True, separators=(",", ":")).encode())
            if digest in self.pages:
                raise CaptureError("repeated_page")
            self.pages.add(digest)
        _check_scopes(job, rows)
        _check_keys(i, rows, self.keys)

        count = self.count + len(rows)
        cursor = payload.get("next_token") or None
        total = payload.get("total")
        if i == 2:
            # AutoRuleLogs reports only the *current* page count. Missing
            # next_token, not count == total, is the end-of-stream marker.
            if _total(total) != len(rows) or (not rows and cursor):
                raise CaptureError("rule_page_count")
            final = cursor is None
            self.expected = count if final else None
        elif i in (40, 66):
            # A single aggregate response can carry a subtotal row and total=0.
            # ABA returns download metadata only, never follow its external URL.
            if cursor:
                raise CaptureError("unexpected_cursor")
            self.expected, final = count, True
        else:
            if i in (45, 46):
                nested = _total(payload["data"].get("total"))
                if total is not None and nested != _total(total):
                    raise CaptureError("nested_total_mismatch")
                total = nested
            if self.expected is not None and self.expected != total:
                raise CaptureError("total_drift")
            self.expected = _total(total)
            final = count == total
            if count > total or (not final and (not rows or i in SINGLE)):
                raise CaptureError("missing_or_extra_rows")
            if i in CURSOR and not final and not cursor:
                raise CaptureError("missing_cursor")
            if i in SINGLE and cursor:
                raise CaptureError("unexpected_cursor")
        # Some Lingxing routes return a token on the final nonempty page even
        # when the full advertised count is met. Such a token is never followed.
        if cursor and cursor in self.cursors and (i in CURSOR or i == 2):
            raise CaptureError("cursor_loop")
        if cursor:
            self.cursors.add(cursor)
        self.cursor = cursor if not final and (i in CURSOR or i == 2) else None
        self.page += 1
        self.count = count
        if final:
            self.status = "empty" if not count else "evidence_only" if i == 66 else "complete"


def _request_meta(request):
    public = dict(request)
    for key in ("nextToken", "next_token"):
        if key in public:
            public["cursor_sha256"] = _digest(public.pop(key).encode())
    return public


def _receipt(job, params, observed, progress, payload, raw, size):
    rows = business_rows(job.endpoint_id, payload)
    progress.advance(job, payload, rows, params.get("limit", size))
    i = job.endpoint_id
    return {
        **job.scope, "scope": job.scope, "scope_key": job.key, "contract_version": VERSION,
        "page": progress.page, "index": progress.page - 1, "page_size": size, "offset_kind": "page" if i == 38 else "rows",
        "request": _request_meta(params), "request_sha256": _digest(_encode(params)),
        "request_id": payload.get("request_id"), "observed": observed,
        "response_time": payload.get("response_time"), "source_updated_at": None,
        "records": len(rows), "records_through_page": progress.count,
        "total_scope": "page" if i == 2 else "summary" if i in (40, 66) else "result",
        "page_total": payload.get("total"), "total": progress.expected,
        "pagination_complete": progress.status != "partial", "status": progress.status,
        "sha256": _digest(raw), "file": f"{progress.page:07}.json.gz",
    }


def _manifest(directory, job, progress, *, failure=None):
    result = {
        "scope_key": job.key, "scope": job.scope, "pages": progress.page,
        "records": progress.count, "total": progress.expected,
        "status": "partial" if failure else progress.status, "failure": failure,
        "pagination_complete": not failure and progress.status != "partial",
        # Publication requires a separate field, mapping and read-back gate.
        "publishable": False,
    }
    _atomic(directory / "manifest.json", _encode(result))
    return result


def _validate_observed(value):
    try:
        stamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise CaptureError("invalid_capture_time") from None
    if stamp.utcoffset() is None:
        raise CaptureError("missing_offset")
    return value


def _resume(directory, job, progress, size=None):
    """Revalidate every committed page, including request -> cursor -> body links."""
    if (directory / "invalid.json").exists():
        raise CaptureError("new_batch_required")
    notices = sorted(directory.glob("*.receipt.json"))
    summary = directory / "manifest.json"
    if summary.exists():
        previous = strict_loads(_read(summary))
        if previous["scope_key"] != job.key or previous["pages"] > len(notices):
            raise CaptureError("truncated_batch")
    for page, notice in enumerate(notices, 1):
        if progress.status != "partial" or notice.name != f"{page:07}.receipt.json":
            raise CaptureError("page_gap")
        recorded = strict_loads(_read(notice))
        if size is None:
            size = recorded["page_size"]
        if recorded["page_size"] != size:
            raise CaptureError("page_size_changed")
        raw = gzip.decompress(_read(directory / f"{page:07}.json.gz"))
        params = job.request(size, page, progress.count, progress.cursor)
        computed = _receipt(job, params, _validate_observed(recorded["observed"]), progress, _safe_body(raw), raw, size)
        if computed != recorded:
            raise CaptureError("page_evidence_mismatch")
        yield recorded, raw


def iter_pages(root, job):
    """Yield committed, revalidated (receipt, body) pairs in order, including partial runs.

    Keep the import transaction unpublished until fully exhausted; a missing suffix
    or invalid original is fatal. An empty or metadata-only job is never evidence of
    a complete, published set.
    """
    directory = _directory(root, job)
    if not directory.is_dir() or directory.is_symlink() or directory.parent.is_symlink():
        raise CaptureError("missing_capture")
    with _exclusive(directory):
        progress = _Progress()
        index = sorted(directory.glob("*.receipt.json"))
        state = strict_loads(_read(index[-1]))["status"] if index else "partial"
        for notice, raw in _resume(directory, job, progress):
            yield {**notice, "capture_state": state}, raw
        if not progress.page:
            raise CaptureError("no_committed_pages")


def _preserve_error(directory, job, page, observed, raw, code, *, safe):
    # Only non-secret response bytes may be retained. Credential-bearing and
    # ambiguous responses are represented by digest, not by a reserialized body.
    issue = dict(scope_key=job.key, page=page, observed=observed, sha256=_digest(raw),
                 reason=code, body_retained=safe, status="invalid")
    if safe:
        _atomic(directory / f"{page:07}.rejected.json.gz", gzip.compress(raw, mtime=0))
    _atomic(directory / "invalid.json", _encode(issue))


def collect(api, token, job, root, *, sink=None, page_size=1000, max_pages=10000, delay=1.1):
    """Capture or resume one request scope. Give each re-observation a fresh root.

    A sink must be idempotent and durably commit (receipt, raw) before returning.
    Failures leave the exact page staged for retry. With no sink this only prepares
    an offline private archive. A database worker must supply its transactional sink.
    max_pages is the new-page budget per invocation, never a declaration of total.
    """
    if type(page_size) is not int or not 1 <= page_size <= 1000:
        raise ValueError("分页长度范围为 1 至 1000")
    if type(max_pages) is not int or max_pages < 1 or not math.isfinite(delay) or delay < 0:
        raise ValueError("分页上限或调用间隔无效")
    directory = _directory(root, job)
    _private(directory.parent)
    _private(directory)
    with _exclusive(directory):
        progress = _Progress()
        for _ in _resume(directory, job, progress, page_size):
            pass
        pending = directory / "pending.json"
        if pending.exists():
            staged = strict_loads(_read(pending))
            if staged["page"] == progress.page:
                # Crash after receipt commit, before pending marker removal.
                if staged != strict_loads(_read(directory / f"{progress.page:07}.receipt.json")):
                    raise CaptureError("staged_page_mismatch")
                pending.unlink()
        for _ in range(max_pages):
            if progress.status != "partial":
                break
            page = progress.page + 1
            params = job.request(page_size, page, progress.count, progress.cursor)
            raw_path = directory / f"{page:07}.json.gz"
            if pending.exists():
                staged = strict_loads(_read(pending))
                if staged["page"] != page or staged["page_size"] != page_size:
                    raise CaptureError("invalid_pending_page")
                observed = _validate_observed(staged["observed"])
                raw = gzip.decompress(_read(raw_path))
            else:
                try:
                    raw, observed = _fetch(api, token, job, params, delay)
                except ProbeError as error:
                    failure = (str(error) if isinstance(error, CaptureError)
                               else getattr(error, "failure_kind", "request_failed"))
                    _manifest(directory, job, progress, failure=failure)
                    raise
            try:
                data = _safe_body(raw)
            except (ProbeError, ValueError, RecursionError) as error:
                reason = str(error) if isinstance(error, CaptureError) else "invalid_response"
                _preserve_error(directory, job, page, observed, raw, reason, safe=False)
                raise CaptureError(reason) from None
            try:
                receipt = _receipt(job, params, observed, progress, data, raw, page_size)
            except CaptureError as error:
                _preserve_error(directory, job, page, observed, raw, str(error), safe=True)
                raise
            if pending.exists():
                if staged != receipt:
                    raise CaptureError("staged_page_mismatch")
            else:
                _atomic(raw_path, gzip.compress(raw, mtime=0))
                _atomic(pending, _encode(receipt))
            if sink is not None:
                # Sink errors remain visible to the caller. Do not consume page N+1.
                if sink(strict_loads(_encode(receipt)), raw) is False:
                    raise CaptureError("sink_not_committed")
            os.replace(pending, directory / f"{page:07}.receipt.json")
            _manifest(directory, job, progress)
        summary = _manifest(directory, job, progress)
        if summary["pagination_complete"]:
            # Compatible with v6_store.manifest_groups(). Unfinished runs never
            # produce a completed receipt. Retain the original per-page status.
            rows = []
            for number in range(1, progress.page + 1):
                item = strict_loads(_read(directory / f"{number:07}.receipt.json"))
                rows.append({**item, "capture_state": progress.status})
            _atomic(directory / "receipt.json", _encode(rows))
        return summary
