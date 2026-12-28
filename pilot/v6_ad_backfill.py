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


def _authorize(db, ctx, profile):
    live._authorize(db, ctx, profile)


def task(ctx, job):
    # Keep this queue domain disjoint from automatic jobs, including their publication fences.
    # The receipt itself still uses the original provider scope, never this task domain.
    require(job.endpoint_id in SUPPORTED and job.sid == ctx["sid"] and job.profile_id,
            "invalid_backfill_scope")
    domain = digest(canonical(["ad-backfill-v1", ctx["stage"], live._scope(job)]))
    day = date.fromisoformat(job.report_date)
    return queue.Task(ctx["store_id"], job.path, domain, day, "manual", bounds(day)[1])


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


@dataclass(frozen=True)
class Item:
    job: Job
    key: queue.Task
    state: str


def _status(receipt, queued):
    if queued is None:
        return receipt
    status, due, paused = queued
    if status == "captured":
        return receipt if receipt in DONE else "conflict"
    if receipt not in DUE:
        return "review_queue"
    if status == "failed":
        return "failed"
    if paused:
        return "paused"
    return "resume" if due else "waiting"


def _items(db, ctx, request, templates, now, *, states=None):
    calendar = request.dates(now)
    require(len(templates) * len(calendar) <= 4096, "split_backfill_range")
    inputs = []
    for day in calendar:
        for scope, template in sorted(templates.items(), key=lambda item: (item[1].endpoint_id, item[0])):
            job = replace(template, report_date=str(day))
            require(scope == live._scope(job) and job.profile_id == request.policy.profile
                    and job.endpoint_id in request.policy.ads, "template_scope_mismatch")
            inputs.append((scope, job, task(ctx, job)))
    if not inputs:
        return []
    if states is None:
        require(not request.sp_logs_only,"missing_sp_log_proof")
        states = _coverage(db, ctx, templates, request.first, request.last, now)
    if request.sp_logs_only:
        require(set(states)=={(t.report_date,scope) for scope,_,t in inputs},"missing_sp_log_proof")
    queued = {key: (status, ready, paused) for key, status, ready, paused in db.execute("""
        SELECT q.task_key,q.status,q.not_before<=%s AND (q.status IN ('pending','retry')
                OR q.status='running' AND q.lease_until<=%s),coalesce(g.paused,false)
        FROM v6.sys_capture_checkpoint q LEFT JOIN v6.sys_capture_gate g USING(store_id,endpoint)
        WHERE q.store_id=%s AND q.phase='manual' AND q.task_key=ANY(%s::text[])""",
        (now, now, ctx["store_id"], [t.task_key for _, _, t in inputs]))}
    scheduled = set(db.execute("""SELECT scope_id,report_date FROM v6.sys_capture_checkpoint
        WHERE store_id=%s AND scope_id=ANY(%s::text[]) AND report_date BETWEEN %s AND %s
          AND phase<>'intraday' AND status IN ('pending','running','retry')""",
        (ctx["store_id"], list(templates), request.first, request.last)).fetchall())
    result = []
    for scope, job, t in inputs:
        slot = t.report_date, scope
        state = _status(states.get(slot, "missing"), queued.get(t.task_key))
        if state in DUE and (scope, t.report_date) in scheduled:
            state = "scheduled"
        result.append(Item(job, t, state))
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


def plan(db, request):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute("SET LOCAL statement_timeout = '120s'")
        ctx = v6_context.current(db) if request.sp_logs_only else v6_context.binding(db)
        _authorize(db, ctx, request.policy.profile)
        now = live._now(db)
        request.dates(now)
        templates = live.approved(db, ctx, request.policy, now.astimezone(PT).date())
        if request.sp_logs_only:
            from v6_focus_log_gaps import selected
            templates,states,evidence=selected(db,ctx,request,now,templates)
            items=_items(db,ctx,request,templates,now,states=states)
            result=_report(ctx,request,templates,items,evidence=evidence)
        else:
            items = _items(db, ctx, request, templates, now)
            result = _report(ctx, request, templates, items)
        try:
            request.policy.guard(db)
            result["storage"] = "ready"
        except live.StorageGuard as exc:
            result["storage"] = str(exc)
        return ctx, items, result


class LimitReached(Exception):
    pass


class Budget:
    """Stop object for Ads.permit. Every real POST, including transport retries, needs a permit."""
    def __init__(self, request):
        self.deadline = time.monotonic() + request.max_seconds
        self.limit, self.used = request.max_requests, 0
        self.sp_logs_only=request.sp_logs_only

    def is_set(self):
        if self.used >= self.limit or time.monotonic() >= self.deadline:
            raise LimitReached()
        return False

    def wait(self, seconds):
        time.sleep(min(seconds, max(0, self.deadline - time.monotonic())))


def _receive(db, ctx, lease, job, policy, api=None, token=None):
    # The queue domain is intentionally private. Validate the real request separately before publishing ODS.
    require(lease.task_key == task(ctx, job).task_key and lease.phase == "manual"
            and job.profile_id == policy.profile and job.endpoint_id in policy.ads, "unapproved_lease")
    progress, pages, used = collect._Progress(), [], 0
    replay = live._restore(db, lease, policy) if lease.page else None
    while progress.status == "partial":
        require(progress.page < policy.max_pages, "ad_page_limit")
        params = job.request(1000, progress.page + 1, progress.count, progress.cursor)
        if replay is None:
            raw, stamp = collect._fetch(api, token, job, params, 1.1)
        else:
            entry = next(replay, None)
            if entry is None:
                raise queue.PageDrift("truncated_manual_receipt")
            saved, raw = entry
            stamp = collect._validate_observed(saved["observed"])
        used += len(raw)
        require(used <= policy.max_batch_mib * live.MIB, "ad_batch_limit")
        meta = collect._receipt(job, params, stamp, progress, collect._safe_body(raw), raw, 1000)
        if replay is not None and canonical(meta) != canonical(saved):
            raise queue.PageDrift("changed_manual_receipt")
        page = Page.parse(meta, raw)
        require(not page.extracted and page.observed >= lease.slot and all(
            str(row.get("profile_id", row.get("profileId"))) == policy.profile for row in page.data),
            "invalid_backfill_response")
        if replay is None:
            policy.guard(db)
            live._stage(db, lease, meta, raw)
        pages.append(page)
    if replay is not None and (next(replay, None) is not None or progress.count != lease.total):
        raise queue.PageDrift("extra_manual_receipt")
    require(progress.status in ("complete", "empty") and progress.expected == progress.count,
            "unfinished_backfill")
    for page in pages:
        page.meta["capture_state"] = progress.status
    return pages


def _complete(db, ctx, lease, job, pages):
    queue.renew(db, lease, lease_seconds=live.LEASE_SECONDS)
    with db.transaction():
        current = queue.assert_owner(db, lease)
        require(current.task_key == task(ctx, job).task_key and current.page == len(pages)
                and current.offset == current.total == sum(len(page.data) for page in pages),
                "invalid_manual_checkpoint")
        _authorize(db, ctx, job.profile_id)
        info = ingest(db, ctx["store_id"], ctx["sid"], pages, version=V3_VERSION)
        batch, state, scope = info["batch"], info["state"], live._scope(job)
        require(info["scope"] == scope and info["endpoint"] == job.path
                and info["first"] == info["last"] == job.report_date
                and info["rows"] == current.total, "wrong_backfill_batch")
        ok = state in DONE
        if state == "captured" and (job.endpoint_id in {4, 6, 10}
                                    or job.endpoint_id == 1 and job.sponsored_type == "sp"):
            report = live.v6_ad_facts.project(db, batch)
            ok = (report["status"] in ("projected", "replayed") and report["source_rows"] == current.total
                  and report["projected_rows"] > 0)
        if ok:
            # Read using the same receipt/projection contract as the operational gap report.
            day = lease.report_date
            states = _coverage(db, ctx, {scope: job}, day, day, live._now(db), expected=batch)
            ok = states.get((day, scope)) == state
        if not ok:
            queue.fail(db, lease, "validation", max_attempts=1)
            _authorize(db, ctx, job.profile_id)
            return {"status": "failed", "reason": "validation"}
        live._cleanup(db, lease, batch, len(pages))
        queue._update(db, lease, """status='captured',last_batch=%s,last_error=NULL,
            completed_at=clock_timestamp(),lease_id=NULL,lease_until=NULL""", (batch,))
        _authorize(db, ctx, job.profile_id)
    return {"status": state, "rows": current.total}


class _Unavailable(Exception):
    pass


class Lane(live.Ads):
    @staticmethod
    def task(ctx,job):
        return task(ctx,job)

    @staticmethod
    def receive(*args):
        return _receive(*args)

    @staticmethod
    def complete(*args):
        return _complete(*args)

    def authorize(self):
        if getattr(self.stop,"sp_logs_only",False) is True and time.monotonic()>=self.stop.deadline:
            raise LimitReached()
        super().authorize()

    def permit(self):
        super().permit()
        self.stop.is_set()
        self.stop.used += 1

    def capture(self, item):
        db, ctx, key = self.db, self.ctx, item.key
        self.stop.is_set()
        self.policy.guard(db)
        _authorize(db, ctx, self.policy.profile)
        if getattr(self.stop,"sp_logs_only",False) is True:
            require(item.job.endpoint_id==1 and item.job.sponsored_type=="sp"
                    and item.job.operate_type in live.LOG_TYPES and item.state in ("missing","resume"),
                    "unapproved_task")
        try:
            with db.transaction():
                require(item.job.profile_id == self.policy.profile and item.job.endpoint_id in self.policy.ads
                        and self.task(ctx,item.job) == key and item.state in DUE, "unapproved_task")
                queue.enqueue(db, key)
                lease = queue.claim(db, socket.gethostname(), store_id=key.store_id, endpoint=key.endpoint,
                                    scope_id=key.scope_id, task_key=key.task_key, phase="manual",
                                    lease_seconds=live.LEASE_SECONDS)
                if lease is None:
                    # Roll back speculative enqueue without reserving an undispatched request.
                    raise _Unavailable()
        except _Unavailable:
            return {"status": "waiting"}
        self.lease = lease
        phase = "connect"
        try:
            self.authorize()
            if lease.page:
                phase = "capture"
                pages = self.receive(db, ctx, lease, item.job, self.policy)
            else:
                if self.session is None or time.monotonic() >= self.expiry:
                    self.close()
                    session = live.api_session(**self.connection, sid=ctx["sid"], permit=self.permit)
                    self.api = session.__enter__()
                    self.session = session
                    self.expiry = time.monotonic() + 300
                phase = "auth"
                self.stop.is_set()
                with self.grant(self.api, authorize=self.authorize) as token:
                    phase = "capture"
                    pages = self.receive(db, ctx, lease, item.job, self.policy, self.api, token)
            phase = "write"
            self.policy.guard(db)
            if getattr(self.stop,"sp_logs_only",False) is True:
                # A response or projection can outlive its dispatch budget.
                # Keep the committed page checkpoint for an offline replay.
                self.authorize()
                with db.transaction():
                    result=self.complete(db,ctx,lease,item.job,pages)
                    self.authorize()
                    return result
            return self.complete(db, ctx, lease, item.job, pages)
        except queue.LeaseLost:
            return {"status": "lost_lease"}
        except live.AdAuthorizationDenied:
            self.close()
            return live._withdraw(db, lease)
        except Exception as exc:
            limited = isinstance(exc, LimitReached)
            reason = "incomplete" if limited else live._failure(exc, phase)
            try:
                with db.transaction():
                    state = queue.fail(db, lease, reason, max_attempts=1 if reason == "validation" else 8,
                                       retry_after=60 if reason in ("storage", "rate_limit") else 0)
                    if state == "retry" and reason != "pagination_drift":
                        # Preserve the reason and prior evidence, but never follow a partial stale cursor.
                        db.execute("""UPDATE v6.sys_capture_checkpoint SET run_id=gen_random_uuid(),
                            page_no=0,next_offset=0,expected_rows=NULL
                            WHERE store_id=%s AND task_key=%s AND run_id=%s AND phase='manual'
                              AND status='retry' AND lease_id IS NULL AND page_no>0
                              AND expected_rows IS DISTINCT FROM next_offset""", live._key(lease))
            except queue.LeaseLost:
                return {"status": "lost_lease"}
            return {"status": state, "reason": "budget" if limited else reason}
        finally:
            self.lease = None


def _recover(db, item, resume_auth):
    """No other queue domain, lease, cool-down or retained evidence is changed."""
    t = item.key
    with db.transaction():
        ctx = v6_context.binding(db)
        require(task(ctx, item.job) == t, "task_outside_plan")
        _authorize(db, ctx, item.job.profile_id)
        row = db.execute("""SELECT q.status,q.last_error FROM v6.sys_capture_checkpoint q
            JOIN v6.sys_capture_fence f USING(store_id,endpoint,scope_id,report_date,task_key,slot)
            WHERE q.store_id=%s AND q.task_key=%s AND q.scope_id=%s AND q.endpoint=%s
              AND q.report_date=%s AND q.phase='manual' AND q.last_batch IS NULL AND q.lease_id IS NULL
            FOR UPDATE OF q,f""", (t.store_id, t.task_key, t.scope_id, t.endpoint, t.report_date)).fetchone()
        require(row, "obsolete_task")
        status, reason = row
        if resume_auth:
            require(item.state == "paused" and status == "retry" and reason in queue.PAUSE
                    and queue.resume(db, t.store_id, t.endpoint) == 1, "endpoint_not_paused")
            _authorize(db, ctx, item.job.profile_id)
            return {"status": "endpoint_resumed"}
        require(item.state == status == "failed" and reason not in {"day_closed", "superseded"},
                "task_not_recoverable")
        result = db.execute("""UPDATE v6.sys_capture_checkpoint SET status='retry',attempt=0,
            run_id=gen_random_uuid(),page_no=0,next_offset=0,expected_rows=NULL,last_error=NULL,
            not_before=greatest(not_before,clock_timestamp()),updated_at=clock_timestamp()
            WHERE store_id=%s AND task_key=%s AND status='failed' AND lease_id IS NULL""",
            (t.store_id, t.task_key))
        require(result.rowcount == 1, "recovery_conflict")
        _authorize(db, ctx, item.job.profile_id)
        return {"status": "requeued"}


def _execute(db, request, args, *, host_options=None):
    if getattr(args, "connector", None) in ("direct", "relay"):
        require(not live.windows_ad_capture(args.action, request.policy.ads), "ad_collection_server_only")
    if request.sp_logs_only:
        require(args.action in ("plan","run") and host_options is not None,"invalid_sp_log_window")
    if args.action != "plan":
        # Acquire the very same session lock as preview, automatic product and advertising collection.
        # The dedicated CLI connection is closed when this invocation ends.
        live._lock(db, v6_context.binding(db))
    ctx, items, report = plan(db, request)
    if args.action == "plan":
        return report, 0 if report["storage"] == "ready" else 3
    require(args.plan_sha256 and queue.HASH.fullmatch(args.plan_sha256)
            and hmac.compare_digest(args.plan_sha256, report["plan_sha256"]), "replan_required")
    if report["storage"] != "ready":
        return {"status": "storage_guard"}, 3
    if args.action == "recover":
        item = next((r for r in items if r.key.task_key == args.task), None)
        require(item is not None, "task_outside_plan")
        return _recover(db, item, args.resume_auth), 0
    pending = [r for r in items if r.state in DUE]
    if request.sp_logs_only:
        from v6_focus_log_gaps import check_slot
        check_slot(request,live._now(db),len(pending))
    counts = Counter()
    attempts = 0
    budget = Budget(request)
    reason = None
    if pending:
        connection = dict(host_options() if host_options else live._connection(args), grant=live.SharedGrant())
        lane = Lane(db, ctx, request.policy, connection, budget)
        try:
            for item in pending[:request.max_jobs]:
                try:
                    request.dates(live._now(db))
                    result = lane.capture(item)
                except live.AdAuthorizationDenied:
                    reason = "ad_profile_not_authorized"
                    break
                except LimitReached:
                    reason = "budget"
                    break
                except live.StorageGuard:
                    reason = "storage"
                    break
                attempts += 1
                counts[result["status"]] += 1
                if result["status"] not in DONE:
                    reason = result.get("reason", result["status"])
                    break
        finally:
            lane.close()
    done = sum(counts[v] for v in DONE)
    remaining = sum(r.state not in DONE for r in items) - done
    complete = not remaining and not report["unavailable_ids"] and not report["unapproved_variants"]
    return dict(status="finished" if complete else "partial", reason=reason, attempted=attempts,
                requests=budget.used, results=dict(counts), remaining=remaining,
                unavailable_ids=report["unavailable_ids"], unapproved_variants=report["unapproved_variants"],
                publication=False), (
                    3 if reason == "storage" else 0 if complete else 2)


class _Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid_options")


def main(argv=None):
    p = _Arguments(description=__doc__, allow_abbrev=False)
    p.add_argument("action", choices=("plan", "run", "recover"))
    p.add_argument("--start-date", required=True)
    p.add_argument("--end-date", required=True)
    p.add_argument("--ad-ids", required=True)
    p.add_argument("--profile-id", required=True)
    p.add_argument("--storage-path", required=True)
    p.add_argument("--max-db-mib", required=True, type=int)
    p.add_argument("--min-free-mib", type=int, default=2800)
    p.add_argument("--max-pages", type=int, default=64)
    p.add_argument("--max-batch-mib", type=int, default=48)
    p.add_argument("--max-jobs", type=int, default=8)
    p.add_argument("--max-requests", type=int, default=24)
    p.add_argument("--max-seconds", type=int, default=300)
    p.add_argument("--ad-budget", type=int, default=12)
    p.add_argument("--endpoint-budget", type=int, default=6)
    p.add_argument("--plan-sha256")
    p.add_argument("--connector", choices=("direct", "relay"))
    p.add_argument("--relay-stdin", action="store_true")
    p.add_argument("--task")
    p.add_argument("--resume-auth", action="store_true")
    try:
        a = p.parse_args(argv)
        require((a.action == "run") == bool(a.connector) and (not a.relay_stdin or a.connector == "relay")
                and (a.action == "recover") == bool(a.task)
                and (not a.resume_auth or a.action == "recover")
                and (a.action != "plan") == bool(a.plan_sha256), "invalid_options")
        first, last = date.fromisoformat(a.start_date), date.fromisoformat(a.end_date)
        require((str(first), str(last)) == (a.start_date, a.end_date), "invalid_backfill_dates")
        policy = live.Policy(a.profile_id, tuple(sorted(live._ids(a.ad_ids))), max_pages=a.max_pages,
                             max_batch_mib=a.max_batch_mib, storage_path=a.storage_path,
                             min_free_mib=a.min_free_mib, max_db_mib=a.max_db_mib,
                             ad_budget=a.ad_budget, endpoint_budget=a.endpoint_budget)
        request = Request(first, last, policy, a.max_jobs, a.max_requests, a.max_seconds)
        require(not live.windows_ad_capture(a.action, policy.ads), "ad_collection_server_only")
        with connect() as db:
            result, rc = _execute(db, request, a)
    except Exception as exc:
        safe = {"ad_collection_server_only", "another_scheduler_active", "ad_profile_not_authorized", "history_requires_closed_day",
                "hourly_lookback_limit", "invalid_backfill_dates", "invalid_backfill_selection",
                "invalid_backfill_budget", "invalid_resource_limits", "invalid_options", "invalid_profile",
                "invalid_ad_selection", "storage_limits_required", "split_backfill_range", "replan_required",
                "task_outside_plan", "obsolete_task", "task_not_recoverable", "endpoint_not_paused",
                "unregistered_scope", "invalid_read_stage", "pg_backend_not_enabled", "unregistered_ad_contract"}
        code = str(exc) if isinstance(exc, InvalidEvidence) and str(exc) in safe else "unavailable"
        result, rc = {"status": "blocked", "reason": code}, 1
    print(canonical(result), flush=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
