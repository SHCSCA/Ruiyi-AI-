"""Bounded, opt-in historical advertising receipts. Never publish, mutate ads or backdate settings."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import date,timedelta
import hmac
import socket
import time

import lx_collect as collect
from lx_collect_routes import ATTRIBUTION, DAILY, HOURS, Job, PATHS
from lx_contract import V3_VERSION
import v6_context
import v6_queue as queue
import v6_schedule as live
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import days, require
from v6_store import Page, canonical, connect, digest, ingest

SUPPORTED = frozenset(DAILY | set(HOURS) | {1, 2, 41})
DUE = {"missing", "intraday_only", "extracted_only", "resume"}
DONE = {"captured", "empty"}



@dataclass(frozen=True)
class Request:
    first: date
    last: date
    policy: live.Policy
    max_jobs: int = 8
    max_requests: int = 24
    max_seconds: int = 300
    sp_logs_only: bool = False
    cutoff_minute: int = 59

    def __post_init__(self):
        p = self.policy
        require(type(self.first) is date and type(self.last) is date and
                0 <= (self.last - self.first).days < 60, "invalid_backfill_dates")
        require(p.profile and p.ads and set(p.ads) <= SUPPORTED and not p.hourly
                and all(type(i) is int for i in p.ads), "invalid_backfill_selection")
        require(p.storage_path and p.max_db_mib and p.min_free_mib >= 2048,
                "storage_limits_required")
        require(all(type(v) is int for v in (self.max_jobs, self.max_requests, self.max_seconds))
                and 1 <= self.max_jobs <= 100 and 1 <= self.max_requests <= 300
                and 1 <= self.max_seconds <= 1800, "invalid_backfill_budget")
        require(type(self.sp_logs_only) is bool and type(self.cutoff_minute) is int
                and (not self.sp_logs_only and self.cutoff_minute==59 or self.sp_logs_only
                     and p.ads==(1,) and (self.last-self.first).days<7
                     and (self.cutoff_minute in (5,20) or 27<=self.cutoff_minute<=59)),
                "invalid_sp_log_window")

    def dates(self, now):
        today = now.astimezone(PT).date()
        require(self.last < today, "history_requires_closed_day")
        if self.sp_logs_only:
            require(today-timedelta(days=365)<=self.first<=self.last<=today-timedelta(days=3),
                    "outside_focus_history")
        if set(self.policy.ads) & HOURS.keys():
            require((today - self.first).days <= 60, "hourly_lookback_limit")
        return days(self.first, self.last)


def _channel(job):
    i = job.endpoint_id
    if i == 1:
        return job.sponsored_type.upper()
    return "SP" if i <= 10 else "SB" if i <= 17 or i==41 else "SD"


def _hourly(db, ctx, jobs, first, last, stamp, expected):
    """One complete, single-page receipt per exact authorized campaign list, PT day and profile."""
    if not jobs:
        return {}
    rows = db.execute("""
        WITH ranked AS (
            SELECT b.*,rank() OVER (PARTITION BY b.scope_id,b.first_day
                   ORDER BY b.received_at DESC,b.contract_version DESC) AS priority
            FROM v6.sys_batch b WHERE b.store_id=%s AND b.sid=%s AND b.scope_id=ANY(%s::text[])
              AND b.first_day=b.last_day AND b.first_day BETWEEN %s AND %s
              AND b.received_at<=%s AND b.verified_at<=%s)
        SELECT b.first_day,b.scope_id,b.scope,b.state,b.source_kind,b.received_at,b.verified_at,b.batch_id,
               b.currency='USD' AND b.issues->'blocking'='[]'::jsonb AND b.expected_rows=b.received_rows
               AND b.endpoint=b.scope->>'endpoint' AND b.page_count=1 AND b.received_rows=x.n
               AND x.n=x.last_no AND (x.n=0 OR x.valid) AND p.total=x.n AND p.row_count=x.n
               AND p.observed_at=b.received_at AND p.request->>'report_date'=b.first_day::text
               AND (p.request-'report_date')=(b.scope->'filters') AND (b.state='empty')=(x.n=0)
        FROM ranked b LEFT JOIN v6.ods_response p ON p.batch_id=b.batch_id AND p.page_no=1
        CROSS JOIN LATERAL (
            SELECT count(*) AS n,coalesce(max(o.row_no),0) AS last_no,
               bool_and(coalesce(o.page_no=1 AND o.raw_payload->>'report_date'=b.first_day::text
                   AND o.raw_payload->>'profile_id'=b.scope->>'profile_id'
                   AND o.raw_payload->>'hour' ~ '^(0?[0-9]|1[0-9]|2[0-3])$'
                   AND o.raw_payload->>'campaign_id' IN (
                        SELECT jsonb_array_elements_text(b.scope#>'{filters,campaign_ids}')),false)) AS valid
            FROM v6.ods_record o WHERE o.batch_id=b.batch_id
        ) x WHERE b.priority=1""",
        (ctx["store_id"], ctx["sid"], list(jobs), first, last, stamp, stamp))
    result = {}
    for day, scope, doc, state, source, observed, verified, batch, valid in rows:
        key = day, scope
        if (key in result or not valid or state not in DONE or digest(canonical(doc)) != scope
                or expected is not None and expected != batch):
            state = "conflict"
        result[key] = _state(day, state, source, observed, verified)
    return result


def _state(day, state, source, first_seen, verified):
    if state not in DONE:
        return state
    if not first_seen or not verified or first_seen > verified:
        return "conflict"
    if source != "response":
        return "extracted_only" if source == "extracted" else "conflict"
    if first_seen < bounds(day)[1]:
        return "intraday_only"
    return state


def _coverage(db, ctx, templates, first, last, stamp, *, expected=None, fresh_since=None):
    """Use the UI's identity and projection guards at the latest acquisition cutoff, not a release."""
    from v6_ad_archive import daily
    from v6_ad_routes import Scope, select_batches

    selected, refs, hours = defaultdict(set), {}, {}
    for scope, j in templates.items():
        if j.endpoint_id in HOURS:
            hours[scope] = j
        else:
            selected[_channel(j)].add(j.endpoint_id)
    result = _hourly(db, ctx, hours, first, last, stamp, expected)
    view = {**ctx, "published": stamp}
    for ad_type, ids in selected.items():
        profile = next(iter(templates.values())).profile_id
        q = Scope(first, last, profile, ad_type=ad_type)
        primary = ids & {1, 4, 6, 10} if ad_type == "SP" else set()
        records = []
        if primary:
            records.extend(select_batches(db, view, first, last, profile,
                                          [PATHS[i] for i in sorted(primary)]).values())
        if ids - primary:
            records.extend(daily(db, view, q, sorted(ids - primary)))
        for r in records:
            refs[ad_type, r.endpoint, r.variant, r.day] = r
    batches = {r.batch_id for r in refs.values() if r.state in DONE}
    observed = {}
    if batches:
        observed = {bid: (stamp, verified) for bid, stamp, verified in db.execute("""
            SELECT b.batch_id,min(p.observed_at),b.verified_at FROM v6.sys_batch b
            JOIN v6.ods_response p USING(batch_id)
            WHERE b.store_id=%s AND b.sid=%s AND b.batch_id=ANY(%s::text[])
            GROUP BY b.batch_id""", (ctx["store_id"], ctx["sid"], sorted(batches)))}
    for scope, j in templates.items():
        if j.endpoint_id in HOURS:
            continue
        for day in days(first, last):
            ref = refs[_channel(j), j.path, j.operate_type or j.target_type, day]
            state = "conflict" if expected is not None and ref.batch_id != expected else ref.state
            seen,verified=observed.get(ref.batch_id, (None, None))
            grade=_state(day,state,ref.source,seen,verified)
            if fresh_since is not None and grade in DONE and seen<fresh_since:
                grade="revision_due"
            result[day, scope] = grade
    return result


def _report(ctx, request, templates, items, *, evidence=None):
    p = request.policy
    selected = {j.endpoint_id for j in templates.values()}
    by_id, missing_variants = {}, {}
    for i in sorted(p.ads):
        variants = [j for j in templates.values() if j.endpoint_id == i]
        counts = Counter(v.state for v in items if v.job.endpoint_id == i)
        details = {"scopes": len(variants), "states": dict(counts)}
        if i in (10, 15):
            details["unavailable_targets"] = sorted({"keyword", "target"} - {j.target_type for j in variants})
            if details["unavailable_targets"]:
                missing_variants[str(i)] = details["unavailable_targets"]
        if i == 1:
            details["approved_logs"] = sorted(j.sponsored_type + "/" + j.operate_type for j in variants)
            channels=("sp",) if request.sp_logs_only else ("sp","sb","sd")
            absent = {c + "/" + t for c in channels for t in live.LOG_TYPES} - set(details["approved_logs"])
            if absent:
                missing_variants[str(i)] = sorted(absent)
        if i in HOURS:
            details["approved_campaigns"] = sum(len(j.campaign_ids) for j in variants)
        details["show_detail"] = i in ATTRIBUTION
        by_id[str(i)] = details
    pending = [r for r in items if r.state in DUE]
    missing = sorted(set(p.ads) - selected)
    # Re-plan after each bounded run. A change of authorization, gaps or caps invalidates approval.
    checksum = digest(canonical(["ad-backfill-plan-v1", V3_VERSION, ctx["store_id"], ctx["sid"], ctx["stage"],
        str(request.first), str(request.last), asdict(p), request.max_jobs, request.max_requests,
        request.max_seconds, [(r.key.task_key, r.state) for r in items]]))
    if request.sp_logs_only:
        require(evidence and queue.HASH.fullmatch(evidence),"missing_sp_log_proof")
        checksum=digest(canonical(["focus/sp-log/1",checksum,ctx["scope_id"],request.cutoff_minute,evidence]))
    blocked = [r.key.task_key for r in items if r.state in {"failed", "paused"}]
    return dict(status="plan", read_only=True, stage=ctx["stage"], first=str(request.first),
                last=str(request.last), plan_sha256=checksum, endpoints=by_id, unavailable_ids=missing,
                unapproved_variants=missing_variants,
                total_scopes=len(items), eligible=len(pending), states=dict(Counter(r.state for r in items)),
                recovery_keys=blocked[:10], recovery_count=len(blocked),
                jobs_this_run=min(len(pending), request.max_jobs), request_ceiling=request.max_requests,
                page_ceiling_per_job=p.max_pages, seconds=request.max_seconds, publication=False)
