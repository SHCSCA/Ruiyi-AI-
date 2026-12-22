"""Persistent, PT-bound Lingxing read scheduler. Schema installation and publishing policy stay separate."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
from threading import Event, Lock
import time

from lingxing_openapi_probe import GrantRejected, RateLimitError
import lx_collect as collect
from lx_collect_routes import DAILY, HOURS, Job, PATHS, SETTINGS
from lx_contract import V3_VERSION, endpoint_contract
import v6_ad_facts
import v6_day_revision
import v6_periods
from v6_context import binding
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds
import v6_queue as queue
from v6_release import head
from v6_sampler_identity import identify as _identify_sampler
from v6_store import Page, canonical, connect, digest, ingest, scope_of
from v6_transport import api_session
from v6_worker import failure_code, run_once

DAY = timedelta(days=1)
MIB = 2**20
# The bulk negative endpoint has its own controlled intake and seal. No automatic bulk reads.
SUPPORTED = ({1, 2, 41} | DAILY | set(HOURS) | SETTINGS) - {53}
BY_PATH = {PATHS[i]: i for i in SUPPORTED}
HOURLY_DEFAULT = {1, 2, 4, 6, 10, 12, 13, 15, 20, *HOURS}
LOG_TYPES = set(v6_ad_facts.LEVELS) - {"portfolios"}
LEASE_SECONDS = 300


def require(ok, reason):
    if not ok:
        raise InvalidEvidence(reason)


def windows_ad_capture(action, ads):
    """Legacy OpenAPI ad jobs run on the server, including jobs using a relay."""
    return os.name == "nt" and action in ("once", "run") and bool(ads)


class StorageGuard(RuntimeError):
    pass


@dataclass(frozen=True)
class Policy:
    profile: str | None = None
    ads: tuple[int, ...] = ()
    hourly: tuple[int, ...] = ()
    interval: int = 30
    history_days: int = 60
    ad_history_days: int = 60
    max_pages: int = 64
    max_batch_mib: int = 48
    min_free_mib: int = 2800
    max_db_mib: int | None = None
    storage_path: str = "."
    ad_budget: int = 12
    endpoint_budget: int = 6

    def __post_init__(self):
        require(not self.ads or re.fullmatch(r"[1-9][0-9]{0,30}", self.profile or ""), "invalid_profile")
        require(len(set(self.ads)) == len(self.ads) and set(self.ads) <= SUPPORTED
                and len(self.hourly) == len(set(self.hourly))
                and set(self.hourly) <= set(self.ads), "invalid_ad_selection")
        require(30 <= self.interval <= 3600 and self.interval % 30 == 0
                and 1 <= self.history_days <= 60 and 1 <= self.ad_history_days <= 60, "invalid_cadence")
        require(1 <= self.max_pages <= 250 and 1 <= self.max_batch_mib <= 256
                and self.min_free_mib >= 2048 and (self.max_db_mib is None or self.max_db_mib > 0)
                and 1 <= self.endpoint_budget <= min(self.ad_budget, 10)
                and self.ad_budget <= 18, "invalid_resource_limits")

    def guard(self, db):
        if shutil.disk_usage(self.storage_path).free < self.min_free_mib * MIB:
            raise StorageGuard("filesystem_reserve")
        if self.max_db_mib is not None:
            used = db.execute("SELECT pg_database_size(current_database())").fetchone()[0]
            if used >= self.max_db_mib * MIB:
                raise StorageGuard("database_limit")


def _now(db):
    return db.execute("SELECT clock_timestamp()").fetchone()[0]


def _release(db, ctx):
    prior = head(db, ctx["store_id"], ctx["scope_id"], ctx["stage"])
    require(prior and prior["closed_through"], "missing_closed_baseline")
    return prior


def _scope(job):
    scope = scope_of(job.path, job.filters)
    scope["profile_id"] = job.profile_id
    return digest(canonical(scope))


def _template(i, sid, profile, scope, today):
    """Rebuild a whitelist job. Never forward arbitrary stored filters into a request."""
    f = scope.get("filters", {})
    kwargs = {}
    if i == 1:
        if f.get("operate_type") not in LOG_TYPES:
            return None
        kwargs.update(sponsored_type=f.get("sponsored_type"), operate_type=f["operate_type"])
    if i in (10, 15):
        kwargs["target_type"] = f.get("target_type")
    if i in HOURS:
        kwargs["campaign_ids"] = tuple(f.get("campaign_ids") or ())
    try:
        job = Job(i, sid, str(today), profile, **kwargs)
    except (ValueError, TypeError):
        return None
    expected = scope_of(job.path, job.filters)
    if "profile_id" in scope:
        expected["profile_id"] = profile
    return job if canonical(scope) == canonical(expected) else None


class AdAuthorizationDenied(InvalidEvidence):
    """Local account registration is absent or was withdrawn. No endpoint-wide pause."""


def ad_authorized(db, ctx, profile):
    if not isinstance(profile, str) or not re.fullmatch(r"[1-9][0-9]{0,30}", profile):
        return False
    row = db.execute("""SELECT EXISTS(SELECT FROM v6.dim_stores
        WHERE store_id=%s AND sid=%s AND status=1 AND advertising_authorized IS TRUE
          AND marketplace='US' AND country_code='US' AND currency_code='USD'
          AND timezone='America/Los_Angeles' AND %s=ANY(profile_ids))""",
        (ctx["store_id"], ctx["sid"], profile)).fetchone()
    return row is not None and row[0] is True


def _authorize(db, ctx, profile):
    if not ad_authorized(db, ctx, profile):
        raise AdAuthorizationDenied("ad_profile_not_authorized")


def _withdraw(db, lease):
    # A local profile revocation affects this lease, not another profile on the same endpoint.
    # Keep the attempted run and its evidence. Recovery requires both registry and receipt validation.
    require(lease.endpoint in BY_PATH, "not_ad_task")
    try:
        with db.transaction():
            queue.assert_owner(db, lease)
            queue._update(db, lease, """status='failed',last_error='permission',
                lease_id=NULL,lease_until=NULL""", ())
    except queue.LeaseLost:
        return {"status": "lost_lease", "task": lease.task_key}
    return {"status": "failed", "task": lease.task_key, "reason": "ad_profile_not_authorized"}


def approved(db, ctx, policy, today):
    """Return execution templates only for an explicitly registered profile and proven scopes."""
    if not policy.ads:
        return {}
    _authorize(db, ctx, policy.profile)
    result = _historical_scopes(db, ctx, policy, today)
    _authorize(db, ctx, policy.profile)
    return result


def _historical_scopes(db, ctx, policy, today):
    """Offline discovery only. Historical receipts do not confer advertising authorization."""
    if not policy.ads:
        return {}
    version = V3_VERSION
    lookup = db.execute("""SELECT endpoint_id,endpoint,definition_hash,definition FROM v6.sys_contract
                           WHERE version=%s AND endpoint_id=ANY(%s::int[])""",
                        (version, list(policy.ads)))
    registered = set()
    for i, path, checksum, definition in lookup:
        spec = endpoint_contract(i, version)
        require(spec["path"] == path == PATHS[i] and digest(canonical(spec)) == checksum
                and canonical(definition) == canonical(spec), "ad_contract_mismatch")
        registered.add(i)
    require(registered == set(policy.ads), "unregistered_ad_contract")
    from v6_settings_reuse import sql as settings_read
    rows = db.execute(settings_read(db,"""
        WITH previous AS (
           SELECT DISTINCT ON (endpoint,scope_id) endpoint,batch_id,scope_id,scope,received_rows,received_at
           FROM v6.sys_batch
           WHERE store_id=%s AND sid=%s AND currency='USD' AND endpoint=ANY(%s::text[])
             AND verified_at<=statement_timestamp() AND received_at<=statement_timestamp()
             AND state IN ('captured','empty') AND source_kind='response' AND expected_rows=received_rows
             AND issues->'blocking'='[]'::jsonb AND page_count>0
           ORDER BY endpoint,scope_id,received_at DESC,batch_id)
        SELECT endpoint,scope_id,scope FROM previous p
        WHERE (scope->>'profile_id'=%s OR scope->>'profile_id' IS NULL)
          AND ((scope->>'profile_id' IS NOT NULL AND p.received_rows=0)
                OR (SELECT count(*)=p.received_rows AND bool_and(coalesce(o.raw_payload->>'profile_id',
                   o.raw_payload->>'profileId','')=%s) FROM v6.ods_record o WHERE o.batch_id=p.batch_id))
        ORDER BY received_at DESC,batch_id"""),
        (ctx["store_id"], ctx["sid"], [PATHS[i] for i in policy.ads], policy.profile, policy.profile))
    templates = {}
    campaigns = defaultdict(set)
    for path, scope_id, scope in rows:
        require(scope_id == digest(canonical(scope)), "invalid_ad_scope_digest")
        i = BY_PATH[path]
        job = _template(i, ctx["sid"], policy.profile, scope, today)
        if job is None:
            continue
        if i in HOURS:
            # Multiple approved subsets can overlap. Each campaign must appear once per report.
            campaigns[i].update(job.campaign_ids)
        else:
            templates[_scope(job)] = job
    for i, ids in campaigns.items():
        ids = sorted(ids)
        for start in range(0, len(ids), 50):
            job = Job(i, ctx["sid"], str(today), policy.profile, campaign_ids=tuple(ids[start:start + 50]))
            templates[_scope(job)] = job
    return templates


def historical(ctx, now, prior, policy, templates, previous):
    """Stable daily identities. Past observations of settings can never be recreated."""
    today = now.astimezone(PT).date()
    closed = prior["closed_through"]
    require(closed < today, "invalid_business_clock")
    store = ctx["store_id"]
    tasks = queue.plan(store, PERFORMANCE, ctx["scope_id"], now, history_days=policy.history_days,
                       include_today=False, first_unclosed=closed + DAY)
    result = [t for t in tasks if t.phase != "close" or t.report_date > closed]
    for scope, job in sorted(templates.items()):
        i = job.endpoint_id
        if i in SETTINGS:
            continue
        through = previous.get(scope)
        first = max(today - 60 * DAY, min(today, through + DAY)) if through else today - DAY
        plan = queue.plan(store, job.path, scope, now, include_today=False, first_unclosed=first,
                          history_days=policy.ad_history_days if i in DAILY else 1)
        for task in plan:
            if task.phase == "close":
                if not through or task.report_date > through:
                    result.append(task)
            else:
                # Spread report scopes within each rolling slot including short DST days.
                maximum = 100 if task.phase == "rolling14" else 1200
                result.append(replace(task, slot=task.slot + timedelta(seconds=int(scope[:8], 16) % maximum)))
    return result


def ad_live(ctx, now, policy, templates):
    today = now.astimezone(PT).date()
    tasks = []
    for scope, job in sorted(templates.items()):
        if job.endpoint_id in policy.hourly:
            task, = queue.plan(ctx["store_id"], job.path, scope, now, interval_seconds=3600, history_days=0)
        elif job.endpoint_id in SETTINGS:
            task = queue.Task(ctx["store_id"], job.path, scope, today, "intraday", bounds(today)[0])
        else:
            continue
        tasks.append(task)
    return tasks


def _previous(db, ctx, templates):
    if not templates:
        return {}
    return dict(db.execute("""SELECT scope_id,max(report_date) FROM v6.sys_capture_checkpoint
        WHERE store_id=%s AND phase='close' AND scope_id=ANY(%s::text[]) GROUP BY scope_id""",
        (ctx["store_id"], list(templates))).fetchall())


def _due(db, ctx, scopes, *, earliest=None, through=None):
    """Inspect only configured lanes. queue.claim rechecks the chosen row under lock."""
    if not scopes:
        return None
    guard = ""
    args = [ctx["store_id"], list(scopes)]
    if earliest is not None:
        guard = """AND q.endpoint=%s AND q.report_date BETWEEN %s AND %s
                   AND q.phase IN ('rolling14','rolling60','manual')"""
        args.extend([PERFORMANCE, earliest, through])
    row = db.execute("""
        SELECT q.task_key,q.scope_id FROM v6.sys_capture_checkpoint q
        WHERE q.store_id=%s AND q.scope_id=ANY(%s::text[]) AND q.not_before<=statement_timestamp()
          AND (q.status IN ('pending','retry') OR (q.status='running' AND q.lease_until<=statement_timestamp()))
          AND (q.phase<>'intraday' OR q.report_date=(statement_timestamp() AT TIME ZONE 'America/Los_Angeles')::date)
          AND NOT EXISTS (SELECT FROM v6.sys_capture_gate g WHERE g.store_id=q.store_id AND g.endpoint=q.endpoint
                       AND (g.paused OR g.not_before>statement_timestamp()))
          AND NOT EXISTS (SELECT FROM v6.sys_capture_fence f WHERE f.store_id=q.store_id AND f.endpoint=q.endpoint
                       AND f.scope_id=q.scope_id AND f.report_date=q.report_date AND f.slot>q.slot)
        """ + guard + """
        ORDER BY CASE q.phase WHEN 'intraday' THEN 0 WHEN 'close' THEN 1 WHEN 'manual' THEN 2
                            WHEN 'rolling14' THEN 3 ELSE 4 END, q.report_date DESC,q.slot DESC,q.task_key
        LIMIT 1""", args).fetchone()
    return row


def recent_mode():
    setting = os.environ.get("RUIYI_V6_RECENT_DAYS")
    require(setting in (None, "3"), "invalid_recent_window")
    return setting == "3"


def recent_tasks(ctx, now):
    # UTC hours remain distinct at Pacific DST fallback. The history lane
    # reserves D-1 00:00:01 and the close lane reserves 00:00:00. Phase is
    # not part of the queue key, so the first hourly correction needs its own slot.
    today = now.astimezone(PT).date()
    slot = now.astimezone(timezone.utc).replace(minute=0,second=1,microsecond=0)
    return [queue.Task(ctx["store_id"], PERFORMANCE, ctx["scope_id"], today-age*DAY,
                       "manual", slot.replace(second=2) if age == 1 and slot.astimezone(PT).hour == 0
                       else slot) for age in (1,2)]


def recent_once(db, ctx, policy, connection, prior, now):
    from v6_local_close import next_gap, validate_schedule
    validate_schedule(db,ctx)
    today = now.astimezone(PT).date()
    gap = next_gap(prior, today)
    if gap is not None:
        # Keep the existing publication chain contiguous. Do not use the
        # legacy backlog, fabricate a day, or publish today across a hole.
        task, = [t for t in recent_tasks(ctx,now) if t.report_date == gap]
        if now < task.slot:
            return {"status":"idle"}
        return run_once(db,ctx,task=queue.enqueue(db,task),phase_filter="manual",**connection)
    stamps=dict(db.execute("""SELECT first_day,received_at FROM v6.sys_batch
           WHERE store_id=%s AND scope_id=%s AND batch_id=ANY(%s::text[]) AND state='checked'
             AND verified_at IS NOT NULL AND first_day=last_day""",
           (ctx["store_id"],ctx["scope_id"],[prior["batches"][d] for d in prior["batches"]
                                              if today-2*DAY<=d<=today])).fetchall())
    if today not in stamps or int(now.timestamp())//3600>int(stamps[today].timestamp())//3600:
        live,=queue.plan(ctx["store_id"],PERFORMANCE,ctx["scope_id"],now,
                         interval_seconds=policy.interval,history_days=0)
        queue.enqueue(db,live)
    outcome=run_once(db,ctx,phase_filter="intraday",**connection)
    if outcome["status"]!="idle" or prior["last"]!=today:
        return outcome
    for task in recent_tasks(ctx,now):
        stamp=stamps.get(task.report_date)
        if stamp is None or int(stamp.timestamp())//3600 >= int(now.timestamp())//3600 or now<task.slot:
            continue
        # Never drain the old rolling/manual backlog. Claim only this day's
        # specific hourly slot and leave earlier work intact for audit.
        key=queue.enqueue(db,task)
        result=run_once(db,ctx,task=key,phase_filter="manual",**connection)
        if not result.get("reused"):
            return result
    return {"status":"idle"}


def product_once(db, ctx, policy, connection):
    policy.guard(db)
    prior = _release(db, ctx)
    now = _now(db)
    if recent_mode():
        return recent_once(db,ctx,policy,connection,prior,now)
    today = now.astimezone(PT).date()
    store, scope = ctx["store_id"], ctx["scope_id"]
    unclosed = prior["closed_through"] + DAY
    if unclosed < today:
        # No intraday or older release can supersede the first missing close.
        close = queue.Task(store, PERFORMANCE, scope, unclosed, "close", bounds(unclosed)[1])
        return run_once(db, ctx, task=queue.enqueue(db, close), **connection)
    require(unclosed == today, "invalid_business_clock")
    latest = db.execute("SELECT received_at FROM v6.sys_batch WHERE store_id=%s AND batch_id=%s",
                        (store, prior["batches"][prior["last"]])).fetchone()[0]
    # Cover each elapsed hour, including both Pacific fall-back hours. Waiting
    # 3600 s after a late response would accumulate network delay on every run.
    due_live = (int(now.timestamp()) // 3600 > int(latest.timestamp()) // 3600
                if policy.interval == 3600 else (now - latest).total_seconds() >= policy.interval)
    if not prior["intraday"] or due_live:
        # UI requests also use 30 s, independent of the automatic throttle.
        task, = queue.plan(store, PERFORMANCE, scope, now, interval_seconds=30, history_days=0)
        queue.enqueue(db, task)
    live = run_once(db, ctx, phase_filter="intraday", **connection)
    if live["status"] != "idle":
        return live
    # A later independent control may show changes after yesterday's first close.
    # Always acquire a new pair through the regular fenced worker. Never promote a control.
    try:
        revision = v6_day_revision.enqueue_if_due(db,ctx)
    except InvalidEvidence as exc:
        if str(exc) != "business_day_changed":
            raise
        return {"status":"idle"}
    if revision:
        return run_once(db,ctx,task=revision["task"],**connection)
    # Extend an initially short release by at most one adjacent day per successful verification.
    due = _due(db, ctx, [scope], earliest=prior["first"] - DAY, through=prior["closed_through"])
    return run_once(db, ctx, task=due[0], **connection) if due else {"status": "idle"}


def _key(lease):
    return lease.store_id, lease.task_key, lease.run_id


def _stage(db, lease, meta, raw):
    zipped = gzip.compress(raw, compresslevel=2, mtime=0)
    checksum = hashlib.sha256(zipped).digest()
    with db.transaction():
        queue.assert_owner(db, lease)
        _authorize(db, {"store_id": lease.store_id, "sid": meta["sid"]}, meta["profile_id"])
        db.execute("""INSERT INTO v6.sys_product_inflight
                 (store_id,task_key,run_id,page_no,meta,body_gzip,compressed_sha256)
                 VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s)""",
                   (*_key(lease), meta["page"], canonical(meta), zipped, checksum))
        stored = db.execute("""SELECT meta,body_gzip,compressed_sha256 FROM v6.sys_product_inflight
                      WHERE store_id=%s AND task_key=%s AND run_id=%s AND page_no=%s""",
                            (*_key(lease), meta["page"])).fetchone()
        require(stored == (meta, zipped, checksum), "ad_page_readback_mismatch")
        queue.checkpoint(db, lease, page=meta["page"], offset=meta["records_through_page"],
                         total=meta["total"], page_sha256=meta["sha256"])


def _restore(db, lease, policy):
    """Only an entire committed response may be replayed. Do not reuse a stale cursor."""
    if lease.total is None or lease.offset != lease.total:
        raise queue.PageDrift("unfinished_ad_response")
    require(lease.page <= policy.max_pages, "ad_page_limit")
    saved = db.execute("""SELECT i.page_no,i.meta,i.body_gzip,i.compressed_sha256,p.page_sha256
                     FROM v6.sys_product_inflight i JOIN v6.sys_capture_page p
                       USING(store_id,task_key,run_id,page_no)
                     WHERE i.store_id=%s AND i.task_key=%s AND i.run_id=%s ORDER BY i.page_no""",
                       _key(lease))
    seen = 0
    for n, (page, meta, zipped, checksum, raw_sha) in enumerate(saved, 1):
        if n != page or n > lease.page or hashlib.sha256(zipped).digest() != checksum:
            raise queue.PageDrift("ad_checkpoint_changed")
        raw = gzip.decompress(zipped)
        if digest(raw) != raw_sha:
            raise queue.PageDrift("ad_checkpoint_changed")
        seen = n
        yield meta, raw
    if seen != lease.page:
        raise queue.PageDrift("missing_ad_checkpoint")


def _receive(db, lease, job, policy, api=None, token=None):
    """Use the collector's request/identity/cursor chain and ingestion's byte-level parser."""
    require(lease.endpoint == job.path and _scope(job) == lease.scope_id
            and job.report_date == str(lease.report_date), "ad_task_scope_mismatch")
    progress = collect._Progress()
    replay = _restore(db, lease, policy) if lease.page else None
    pages, used = [], 0
    while progress.status == "partial":
        require(progress.page < policy.max_pages, "ad_page_limit")
        request = job.request(1000, progress.page + 1, progress.count, progress.cursor)
        if replay is None:
            raw, observed = collect._fetch(api, token, job, request, 1.1)
        else:
            entry = next(replay, None)
            if entry is None:
                raise queue.PageDrift("truncated_ad_checkpoint")
            meta, raw = entry
            observed = collect._validate_observed(meta["observed"])
        used += len(raw)
        require(used <= policy.max_batch_mib * MIB, "ad_batch_limit")
        body = collect._safe_body(raw)
        actual = collect._receipt(job, request, observed, progress, body, raw, 1000)
        if replay is not None and canonical(meta) != canonical(actual):
            raise queue.PageDrift("ad_receipt_changed")
        page = Page.parse(actual, raw)
        require(page.observed >= lease.slot and (lease.phase != "intraday"
                or page.observed.astimezone(PT).date() == lease.report_date), "capture_outside_slot")
        require(all(str(row.get("profile_id", row.get("profileId"))) == job.profile_id for row in page.data),
                "unverified_ad_profile")
        if replay is None:
            policy.guard(db)
            _stage(db, lease, actual, raw)
        pages.append(page)
    if replay is not None and (next(replay, None) is not None or progress.count != lease.total):
        raise queue.PageDrift("unexpected_ad_suffix")
    require(progress.status in ("complete", "empty") and progress.count == progress.expected,
            "unfinished_ad_job")
    for page in pages:
        page.meta["capture_state"] = progress.status
    return pages


def _cleanup(db, lease, batch, count):
    removed = db.execute("""DELETE FROM v6.sys_product_inflight i
        USING v6.sys_capture_page p,v6.ods_response o
        WHERE i.store_id=%s AND i.task_key=%s AND i.run_id=%s
          AND (i.store_id,i.task_key,i.run_id,i.page_no)=(p.store_id,p.task_key,p.run_id,p.page_no)
          AND o.batch_id=%s AND o.page_no=i.page_no AND o.body_sha256=p.page_sha256
          AND p.page_sha256=i.meta->>'sha256' AND i.compressed_sha256=sha256(i.body_gzip)
          AND o.gzip_sha256=sha256(o.body_gzip)""", (*_key(lease), batch)).rowcount
    require(removed == count, "inflight_digest_mismatch")


def _complete(db, ctx, lease, job, pages):
    queue.renew(db, lease, lease_seconds=LEASE_SECONDS)
    outcome = dict(task=lease.task_key, endpoint_id=job.endpoint_id, phase=lease.phase,
                   attempt=lease.attempt, day=str(lease.report_date))
    with db.transaction():
        queue.assert_owner(db, lease)
        require(job.sid == ctx["sid"] and lease.store_id == ctx["store_id"]
                and _scope(job) == lease.scope_id, "ad_task_scope_mismatch")
        _authorize(db, ctx, job.profile_id)
        reuse = job.endpoint_id in (48,49,50,51,52) and os.environ.get("RUIYI_REUSE_SP_SETTINGS")=="1"
        info = ingest(db, ctx["store_id"], ctx["sid"], pages, version=V3_VERSION,
                      **({"reuse_settings":True} if reuse else {}))
        batch = info["batch"]
        require(info["scope"] == lease.scope_id, "ad_scope_mismatch")
        ok = info["state"] in ("captured", "empty")
        projection = None
        if (info["state"] == "captured" and
                (job.endpoint_id in {4, 6, 10} or job.endpoint_id == 1 and job.sponsored_type == "sp")):
            report = v6_ad_facts.project(db, batch)
            projection = report["status"]
            ok = (projection in ("projected", "replayed") and report["source_rows"] == info["rows"]
                  and report["projected_rows"] > 0)
        if not ok:
            # Keep quarantined evidence in ODS. New observations and operators get separate keys.
            status = queue.fail(db, lease, "validation", max_attempts=1)
            _authorize(db, ctx, job.profile_id)
            return dict(outcome, status=status, reason="validation", batch=batch, projection=projection)
        _cleanup(db, lease, batch, len(pages))
        status = queue.finish(db, lease, batch)
        # Recheck after the potentially long projection. Roll back the entire transaction on withdrawal.
        _authorize(db, ctx, job.profile_id)
    return dict(outcome, status=status, state=info["state"], batch=batch,
                projection=projection, rows=info["rows"])


def _failure(exc, phase):
    if isinstance(exc, StorageGuard):
        return "storage"
    if isinstance(exc, queue.GatePaused):
        return "permission"
    if isinstance(exc, collect.CaptureError):
        code = str(exc)
        if code in {"http_401", "http_403"}:
            return "auth" if code == "http_401" else "permission"
        if code in {"http_429", "provider_3001008", "provider_2001005"}:
            return "rate_limit"
        if code in {"missing_cursor", "cursor_loop", "duplicate_identity", "repeated_page",
                    "total_drift", "missing_or_extra_rows"}:
            return "pagination_drift"
        return "upstream" if code.startswith(("http_5", "provider_")) else "validation"
    return failure_code(exc, phase)


class SharedGrant:
    """One in-memory credential for both read lanes. Never renew under an active capture."""
    def __init__(self):
        self.lock = Lock()
        self._token = None
        self._users = 0
        self._refresh = self._retry = 0.0

    @contextmanager
    def __call__(self, api, *, authorize=None):
        with self.lock:
            if authorize is not None:
                authorize()
            now = time.monotonic()
            if self._token is None or (not self._users and now >= self._refresh):
                if self._users or now < self._retry:
                    raise RateLimitError("authorization_cooldown")
                self._token = None
                try:
                    self._token = api.authenticate()
                finally:
                    # A failed exchange cannot cause a second lane to immediately re-authenticate.
                    self._retry = time.monotonic() + 120
                # This is a local renewal policy, not an assumption about a provider expiry field.
                self._refresh = time.monotonic() + 1800
            self._users += 1
            token = self._token
        try:
            yield token
        except (collect.CaptureError, GrantRejected) as exc:
            if isinstance(exc,GrantRejected) or str(exc) in {"http_401", "provider_2001005"}:
                with self.lock:
                    self._token = None
                    self._retry = max(self._retry, time.monotonic() + 120)
                if isinstance(exc,GrantRejected):
                    raise RateLimitError("authorization_cooldown") from exc
            raise
        finally:
            with self.lock:
                self._users -= 1


class Ads:
    """A single serial ad lane. Never share a connection or auth session with the product lane."""
    def __init__(self, db, ctx, policy, connection, stop):
        self.db, self.ctx, self.policy, self.stop = db, ctx, policy, stop
        self.connection = dict(connection)
        self.grant = self.connection.pop("grant")
        self.session = self.api = self.lease = None
        self.expiry = 0.0

    def close(self):
        current = self.session
        self.session = self.api = None
        if current is not None:
            current.__exit__(None, None, None)

    def authorize(self):
        _authorize(self.db, self.ctx, self.policy.profile)

    def permit(self):
        # ReadTransport calls this on every actual business POST, including SDK retries.
        while True:
            if self.stop.is_set():
                raise queue.LeaseLost("stopping")
            self.authorize()
            self.policy.guard(self.db)
            queue.renew(self.db, self.lease, lease_seconds=LEASE_SECONDS)
            wait = queue.reserve(self.db, self.lease, store_limit=self.policy.ad_budget,
                                 endpoint_limit=self.policy.endpoint_budget, window_seconds=60)
            if not wait:
                # reserve() can block on the shared rate lock. Check again just before dispatch.
                self.authorize()
                return
            self.stop.wait(min(wait, 15))

    def once(self, templates):
        if not ad_authorized(self.db, self.ctx, self.policy.profile):
            self.close()
            return {"status": "blocked", "reason": "ad_profile_not_authorized"}
        self.policy.guard(self.db)
        due = _due(self.db, self.ctx, templates)
        if not due:
            return {"status": "idle"}
        key, scope = due
        template = templates[scope]
        if (template.sid != self.ctx["sid"] or template.profile_id != self.policy.profile
                or template.endpoint_id not in self.policy.ads or _scope(template) != scope):
            return {"status": "blocked", "reason": "unapproved_ad_template"}
        lease = queue.claim(self.db, socket.gethostname(), store_id=self.ctx["store_id"], endpoint=template.path,
                            scope_id=scope, task_key=key, lease_seconds=LEASE_SECONDS)
        if not lease:
            return {"status": "idle"}
        self.lease = lease
        phase = "connect"
        try:
            require(template.endpoint_id not in SETTINGS or lease.phase == "intraday",
                    "historical_snapshot_not_supported")
            job = replace(template, report_date=str(lease.report_date))
            self.authorize()
            if not lease.page and (self.session is None or time.monotonic() >= self.expiry):
                self.close()
                session = api_session(**self.connection, sid=self.ctx["sid"], permit=self.permit)
                self.api = session.__enter__()
                self.session = session
                self.expiry = time.monotonic() + 300
            if lease.page:
                phase = "capture"
                pages = _receive(self.db, lease, job, self.policy)
            else:
                phase = "auth"
                with self.grant(self.api, authorize=self.authorize) as token:
                    phase = "capture"
                    pages = _receive(self.db, lease, job, self.policy, self.api, token)
            phase = "write"
            self.policy.guard(self.db)
            return _complete(self.db, self.ctx, lease, job, pages)
        except queue.LeaseLost:
            return {"status": "lost_lease", "task": key}
        except AdAuthorizationDenied:
            self.close()
            return _withdraw(self.db, lease)
        except Exception as exc:
            self.close()
            reason = _failure(exc, phase)
            try:
                state = queue.fail(self.db, lease, reason, retry_after=60 if reason in ("storage", "rate_limit") else 0,
                                   max_attempts=1 if reason == "validation" else 8)
            except queue.LeaseLost:
                return {"status": "lost_lease", "task": key}
            if isinstance(exc, StorageGuard):
                raise
            return dict(status=state, task=key, endpoint_id=template.endpoint_id, attempt=lease.attempt, reason=reason)
        finally:
            self.lease = None


def schedule(db, ctx, policy, now, *, audit=False):
    today = now.astimezone(PT).date()
    prior = _release(db, ctx)
    access = "not_requested"
    templates, historical_count = {}, None
    if policy.ads:
        try:
            templates = approved(db, ctx, policy, today)
            access, historical_count = "granted", len(templates)
        except AdAuthorizationDenied:
            access = "blocked"
            if audit:
                # Only a read-only plan may enumerate old evidence without a live grant.
                # It must never return those candidates as execution templates.
                try:
                    historical_count = len(_historical_scopes(db, ctx, policy, today))
                except InvalidEvidence:
                    historical_count = None
    if recent_mode():
        from v6_local_close import validate_schedule
        require(not policy.ads and policy.interval==3600 and policy.history_days==3,
                "invalid_recent_policy")
        validate_schedule(db,ctx)
        past = []
    else:
        past = historical(ctx, now, prior, policy, templates, _previous(db, ctx, templates))
    live = ad_live(ctx, now, policy, templates)
    product, = queue.plan(ctx["store_id"], PERFORMANCE, ctx["scope_id"], now, history_days=0)
    controls = [] if recent_mode() else v6_periods.planned(ctx,prior,now)
    planned = [*past, *live, product, *controls]
    if recent_mode():
        planned.extend(recent_tasks(ctx,now))
    require(len(planned) == len({t.task_key for t in planned}), "duplicate_plan")
    report = dict(status="plan", day=str(today), stage=ctx["stage"], interval=policy.interval,
                  release=prior["release_id"], ad_scopes=len(templates), ad_authorization=access,
                  historical_ad_scopes=historical_count,
                  ad_ids=sorted({j.endpoint_id for j in templates.values()}),
                  skipped_ids=sorted(set(policy.ads) - {j.endpoint_id for j in templates.values()}),
                  slots=dict(Counter(t.phase for t in planned)), product_window_seconds=30,
                  period_controls=len(controls))
    return templates, past, live, report


def _emit(data):
    print(canonical(data), flush=True)


def _report(outcome):
    # Never print provider messages, raw request parameters, account identifiers or tokens.
    keys = ("status", "task", "endpoint_id", "phase", "attempt", "day", "reason",
            "batch", "projection", "rows", "release", "state")
    safe = {k: outcome[k] for k in keys if k in outcome}
    if outcome.get('failed_at') in ('connect','auth','capture','control','write','publish'):
        safe['failed_at'] = outcome['failed_at']
    for k,low,high in (('provider_code',1,9999999999),('http_status',100,599)):
        v=outcome.get(k)
        if type(v) is int and low<=v<=high and not (k=='http_status' and 200<=v<300):
            safe[k]=v
    return safe


def _lock(db, ctx):
    # The bounded preview process and this scheduler cannot own the store concurrently.
    ok = db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                    ("v6:preview-daemon:" + ctx["store_id"],)).fetchone()[0]
    require(ok, "another_scheduler_active")


def recover(db, ctx, policy, key, *, resume_auth=False):
    """Explicit operator repair. Old run receipts, cooldowns, fences and releases stay intact."""
    require(key and queue.HASH.fullmatch(key), "invalid_recovery_task")
    _lock(db, ctx)
    store = ctx["store_id"]
    today = _now(db).astimezone(PT).date()
    with db.transaction():
        row = db.execute("""SELECT endpoint,scope_id,report_date,phase,slot,status,last_error
            FROM v6.sys_capture_checkpoint WHERE store_id=%s AND task_key=%s
              AND last_batch IS NULL AND status IN ('failed','retry') FOR UPDATE""", (store, key)).fetchone()
        require(row, "task_not_recoverable")
        endpoint, scope, day, phase, slot, status, reason = row
        request = queue.Task(store, endpoint, scope, day, phase, slot)
        length = v6_periods.control_length(ctx, request)
        if endpoint != PERFORMANCE:
            scopes = {k: job.path for k, job in approved(db, ctx, policy, today).items()}
            approved_scope = scopes.get(scope) == endpoint
        else:
            approved_scope = length is not None or (scope == ctx["scope_id"] and phase not in queue.PERIOD_PHASES)
        require(approved_scope and request.task_key == key, "unapproved_recovery_scope")
        fence = db.execute("""SELECT task_key FROM v6.sys_capture_fence WHERE store_id=%s AND endpoint=%s
                              AND scope_id=%s AND report_date=%s FOR UPDATE""", (store, endpoint, scope, day)).fetchone()
        require(fence == (key,) and reason not in {"superseded", "day_closed"}
                and (phase != "intraday" or day == today), "obsolete_recovery_task")
        if endpoint == PERFORMANCE and phase == "close":
            require(day == _release(db, ctx)["closed_through"] + DAY, "unneeded_close")
        if status == "retry":
            # Auth recovery clears only the shared endpoint gate. An obsolete
            # lease will still be retired before any provider request.
            require(resume_auth and reason in queue.PAUSE, "automatic_retry_pending")
            require(queue.resume(db, store, endpoint) == 1, "endpoint_not_paused")
            if endpoint != PERFORMANCE:
                _authorize(db, ctx, policy.profile)
            return {"status": "endpoint_resumed", "task": key}
        require(not resume_auth, "separate_recovery_required")
        if length is not None:
            require(v6_periods.aligned(ctx,request,length,_release(db,ctx)), "obsolete_recovery_task")
        changed = db.execute("""UPDATE v6.sys_capture_checkpoint SET status='retry',attempt=0,
            run_id=gen_random_uuid(),page_no=0,next_offset=0,expected_rows=NULL,
            last_error=NULL,updated_at=clock_timestamp(),not_before=greatest(not_before,clock_timestamp())
            WHERE store_id=%s AND task_key=%s AND status='failed' AND lease_id IS NULL""", (store, key))
        require(changed.rowcount == 1, "task_recovery_conflict")
        if endpoint != PERFORMANCE:
            _authorize(db, ctx, policy.profile)
        return {"status": "requeued", "task": key}


def _drive(db, ctx, policy, connection, ad_db, *, once=False):
    if connection.get("connector") in ("direct", "relay"):
        require(not windows_ad_capture("run", policy.ads), "ad_collection_server_only")
    _lock(db, ctx)
    _identify_sampler(db, ctx)
    stop = Event()
    connection = dict(connection, grant=SharedGrant())
    ads = None
    if ad_db is not None:
        require(binding(ad_db) == ctx, "inconsistent_scheduler_scope")
        ads = Ads(ad_db, ctx, policy, connection, stop)
    day, hour, future, guarded = None, None, None, False
    ads_enabled = False
    control_keys = ()
    templates, waiting = {}, []
    last = {}
    retire_at = 0.0
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ad-archive")
    try:
        while True:
            try:
                if future and future.done():
                    completed, future = future, None
                    result = completed.result()
                    if result["status"] != "idle":
                        _emit(_report(result))
                policy.guard(db)
                if guarded:
                    _emit({"status": "storage_recovered"})
                    guarded = False
                now = _now(db)
                today = now.astimezone(PT).date()
                # UTC bucket IDs distinguish the two 01:00 intervals on a 25-hour Pacific day.
                current_hour = int(now.timestamp()) // 3600
                # Detect withdrawals and new registrations during a long-lived run, not just at PT midnight.
                permitted = bool(policy.ads) and ad_authorized(db, ctx, policy.profile)
                if day != today or permitted != ads_enabled:
                    templates, past, _, report = schedule(db, ctx, policy, now)
                    ads_enabled = report["ad_authorization"] == "granted"
                    if past:
                        queue.enqueue_many(db, past)
                    _emit(report)
                    day, hour, waiting = today, None, []
                if ads and not ads_enabled and future is None:
                    ads.close()
                if time.monotonic() >= retire_at:
                    queue.retire(db, ctx["store_id"])
                    retire_at = time.monotonic() + 60
                if hour != current_hour:
                    waiting = ad_live(ctx, now, policy, templates)
                    hour = current_hour
                if waiting:
                    # If an earlier slot is still running, enqueue_many coalesces the task.
                    # Revisit this bucket until it has a stable key of its own.
                    keys = queue.enqueue_many(db, waiting)
                    waiting = [t for t, k in zip(waiting, keys) if t.task_key != k]
                if ads and templates and future is None:
                    future = executor.submit(ads.once, templates)
                product = product_once(db, ctx, policy, connection)
                # Closing and rolling work has precedence. Use the post-close release,
                # including when the scheduler started before a missing first edition.
                if product["status"] == "idle" and not recent_mode():
                    # Up to 30 daily inputs can change before the first run.
                    # Enqueue just the due selection. Later revisions change its
                    # key even if the same day's original control already ran.
                    release = _release(db,ctx)
                    as_of = _now(db)
                    controls = [t for t in v6_periods.planned(ctx,release,as_of) if t.slot <= as_of]
                    changed = [t for t in controls if t.task_key not in control_keys]
                    if changed:
                        queue.enqueue_many(db, changed)
                    control_keys = tuple(t.task_key for t in controls)
                    control = v6_periods.due(db, ctx)
                    if control:
                        policy.guard(db)
                        product = v6_periods.run(db,ctx,*control,**connection)
                safe = _report(product)
                if safe["status"] != "idle" and safe != last:
                    _emit(safe)
                    last = safe
                if once:
                    results = [product]
                    if policy.ads and not ads_enabled:
                        results.append({"status": "blocked"})
                    if future is not None:
                        completed, future = future, None
                        result = completed.result()
                        results.append(result)
                        _emit(_report(result))
                    return 0 if all(r["status"] in {"idle", "checked", "captured"} for r in results) else 2
                if product.get("phase") == "close" and product["status"] == "failed":
                    return 2
                stop.wait(3)
            except StorageGuard as exc:
                if not guarded:
                    _emit({"status": "storage_guard", "reason": str(exc)})
                    guarded = True
                if once:
                    return 3
                stop.wait(60)
    finally:
        stop.set()
        executor.shutdown(wait=True)
        if ads:
            ads.close()


def _ids(text):
    if not text:
        return ()
    require(re.fullmatch(r"[1-9][0-9]?(,[1-9][0-9]?)*", text), "invalid_ad_selection")
    return tuple(map(int, text.split(",")))


def _connection(args):
    require(args.connector in ("direct", "relay"), "choose_connector")
    result = dict(connector=args.connector, egress=os.environ["RUIYI_LX_EGRESS"])
    if args.connector == "relay":
        result["relay"] = (json.load(sys.stdin) if args.relay_stdin else
                           json.loads((Path(os.environ["CREDENTIALS_DIRECTORY"]) / "lx-relay").read_bytes()))
    else:
        require(not args.relay_stdin, "unexpected_relay_input")
    return result


def _storage_defaults():
    # Keep the same guards after a restart of the designated preview, even
    # if the launcher omits the storage arguments. CLI flags remain explicit.
    from v6_deployment import DATA_RESERVE_MIB, DEPLOYMENT, ENV, PRODUCT_LIMIT_MIB
    if os.environ.get(ENV) == DEPLOYMENT:
        return "/data", DATA_RESERVE_MIB, PRODUCT_LIMIT_MIB
    return ".", 2800, None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "once", "run", "recover"))
    parser.add_argument("--task")
    parser.add_argument("--resume-auth", action="store_true")
    parser.add_argument("--connector", choices=("direct", "relay"))
    parser.add_argument("--relay-stdin", action="store_true")
    parser.add_argument("--profile-id")
    parser.add_argument("--ad-ids", default="")
    parser.add_argument("--hourly-ids", help="Subset of selected ad IDs. Empty string means no hourly repeats.")
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--history-days", type=int, default=60)
    parser.add_argument("--ad-history-days", type=int, default=60)
    parser.add_argument("--max-pages", type=int, default=64)
    parser.add_argument("--max-batch-mib", type=int, default=48)
    volume, reserve, maximum = _storage_defaults()
    parser.add_argument("--min-free-mib", type=int, default=reserve)
    parser.add_argument("--max-db-mib", type=int, default=maximum)
    parser.add_argument("--storage-path", default=volume)
    parser.add_argument("--ad-budget", type=int, default=12)
    parser.add_argument("--endpoint-budget", type=int, default=6)
    args = parser.parse_args(argv)
    require(args.action == "recover" or not (args.task or args.resume_auth), "unexpected_recovery_option")
    ids = _ids(args.ad_ids)
    hourly = tuple(i for i in ids if i in HOURLY_DEFAULT) if args.hourly_ids is None else _ids(args.hourly_ids)
    policy = Policy(args.profile_id, ids, hourly, args.interval, args.history_days, args.ad_history_days,
                    args.max_pages, args.max_batch_mib, args.min_free_mib, args.max_db_mib,
                    args.storage_path, args.ad_budget, args.endpoint_budget)
    if windows_ad_capture(args.action, ids):
        _emit({"status": "blocked", "reason": "ad_collection_server_only"})
        return 2
    with connect() as db:
        if args.action == "plan":
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                ctx = binding(db)
                _, _, _, report = schedule(db, ctx, policy, _now(db), audit=True)
                try:
                    policy.guard(db)
                    report["storage"] = "ready"
                except StorageGuard as exc:
                    report["storage"] = str(exc)
                _emit(report)
                return 0 if report["storage"] == "ready" else 3
        ctx = binding(db)
        if args.action == "recover":
            _emit(recover(db, ctx, policy, args.task, resume_auth=args.resume_auth))
            return 0
        connection = _connection(args)
        if ids:
            with connect() as ad_db:
                return _drive(db, ctx, policy, connection, ad_db, once=args.action == "once")
        return _drive(db, ctx, policy, connection, None, once=args.action == "once")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        _emit({"status": "unavailable", "error_class": type(exc).__name__})
        raise SystemExit(2)
