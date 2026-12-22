"""Bounded SP log failure diagnostics. Never emit provider text or exception details.

For the window worker derive WindowLane from (DiagnosticMixin, fill.Lane),
keep its task method and declare receive_impl and complete_impl as static
methods. Surface only the returned diagnostic object on a failed capture.
"""
import re

import lx_collect as collect
import v6_ad_backfill as fill
from v6_ad_routes import LOG,VARIANTS
from v6_metrics import InvalidEvidence
import v6_queue as queue
import v6_schedule as live


_FIXED={"invalid_retry_scope","unavailable_retry_task","unverified_window_batch","window_has_originals",
        "replan_required","another_scheduler_active","invalid_history_budget","outside_focus_history",
        "invalid_history_pin","outside_history_slot","invalid_history_binding","invalid_window_role",
        "storage_guard","overlapping_log_window","unavailable_window","unavailable_window_task","prior_span_requires_review",
        "unapproved_sp_log_scope","ad_profile_not_authorized","sp_log_span_already_observed",
        "ad_contract_mismatch","unapproved_lease","retry_lease_changed","retry_readback_mismatch",
        "invalid_span_clock","invalid_span_identity","invalid_span_response","invalid_span_receipt",
        "invalid_span_original","outside_sp_log_span","invalid_operation_time","nonexistent_pacific_time",
        "ambiguous_pacific_time","invalid_span_selection","invalid_span_projection","invalid_manual_checkpoint",
        "wrong_backfill_batch","row_readback_mismatch","page_readback_mismatch","invalid_operation_evidence",
        "missing_or_extra_rows","repeated_page","invalid_total","total_drift","ad_page_limit","ad_batch_limit",
        "invalid_row_container","invalid_envelope","ambiguous_json","upstream_protocol_error","invalid_cursor",
        "partial_totals_changed","partial_archive_changed","partial_clock_mismatch",
        "invalid_partial_chain","invalid_partial_permits","invalid_partial_digest","invalid_partial_source",
        "partial_events_missing","partial_restart_refused","partial_projection_invalid","unexpected_credentials","invalid_capture_time","missing_offset","unrecognized_rows",
        "sensitive_response_requires_private_review","not_success_response","inflight_digest_mismatch"}
_GENERIC={"permission","auth","network","rate_limit","storage","validation","incomplete","lost_lease",
          "budget","upstream","timeout","unknown","pagination_drift","waiting","ad_profile_not_authorized"}


def reason(exc):
    if isinstance(exc,(InvalidEvidence,collect.CaptureError,queue.PageDrift)):
        code=str(exc)
        if code in _FIXED:
            return code
        if isinstance(exc,collect.CaptureError) and re.fullmatch(r"http_[1-5][0-9]{2}|provider_[0-9]{1,10}",code):
            return code
    if isinstance(exc,live.StorageGuard):
        return "storage_guard"
    if isinstance(exc,fill.LimitReached):
        return "budget"
    if isinstance(exc,queue.LeaseLost):
        return "lost_lease"
    if getattr(exc,"sqlstate",None)=="55P03":
        return "retry_busy"
    return "unavailable"


def phase(exc,default):
    # The underlying worker intentionally replaces errors with a generic
    # queue verdict. Record only a fixed phase, never source text or locals.
    stages={("v6_log_partial_review","verify"):"prefix",("lx_collect","_fetch"):"fetch",("lx_collect","_safe_body"):"response",
            ("lx_collect","_receipt"):"pagination",("v6_log_span","_operation"):"operation",
            ("v6_log_span","_pages"):"validation",("v6_log_span","_readback"):"readback",
            ("v6_schedule","_stage"):"staging",("v6_store","parse"):"response"}
    tb=exc.__traceback__
    while tb:
        name=tb.tb_frame.f_globals.get("__name__"),tb.tb_frame.f_code.co_name
        if name in stages:
            return stages[name]
        tb=tb.tb_next
    return default


def details(db,lease,exc,default):
    """Return a page number only for a fresh attempt that failed before staging it."""
    where=phase(exc,default)
    result=dict(phase=where,code=reason(exc))
    if lease and lease.page==0 and where in ("fetch","response","pagination","operation","staging"):
        try:
            previous=queue.status(db,lease.store_id,lease.task_key)
            n=previous.get("page") if previous else None
            if (type(n) is int and 0<=n<64 and previous.get("status")=="running"
                    and previous.get("attempt")==lease.attempt):
                result["page"]=n+1
        except Exception:
            # Diagnostics must not interfere with failure accounting.
            pass
    return result


class DiagnosticMixin:
    """Observe the worker's underlying error before it becomes a queue reason."""
    def receive(self,*args):
        try:
            return self.receive_impl(*args)
        except Exception as exc:
            self._observation=details(self.db,self.lease,exc,"response")
            raise

    def complete(self,*args):
        try:
            return self.complete_impl(*args)
        except Exception as exc:
            self._observation=details(self.db,self.lease,exc,"write")
            raise

    def capture(self,item):
        self._observation=None
        result=super().capture(item)
        if result["status"] in fill.DONE:
            return result
        generic=result.get("reason",result["status"])
        fallback=generic if generic in _GENERIC else "unavailable"
        note=self._observation or dict(phase="connection",code=fallback)
        if note["code"]=="unavailable":
            note=dict(note,code=fallback)
        role=item.job.operate_type
        return dict(result,diagnostic=dict(note,role=role if role in VARIANTS[LOG] else "unknown"))
