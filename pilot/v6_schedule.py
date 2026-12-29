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
from w12_ad_dispatch import stage

# Preserve one scheduler identity for the CLI and imported workers alike.
if __name__=="__main__":
    sys.modules.setdefault("v6_schedule",sys.modules[__name__])
from v6_schedule_tasks import (
    DAY,LEASE_SECONDS,StorageGuard,AdAuthorizationDenied,
    historical,ad_live,_previous,_due,_key,_stage,_restore,_cleanup,_failure,
    SharedGrant,Ads,_emit,_report,_lock,
)
from v6_schedule_driver import recover,_drive,_ids,_connection,_storage_defaults,main

MIB = 2**20
# The bulk negative endpoint has its own controlled intake and seal. No automatic bulk reads.
SUPPORTED = ({1, 2, 41} | DAILY | set(HOURS) | SETTINGS) - {53}
BY_PATH = {PATHS[i]: i for i in SUPPORTED}
HOURLY_DEFAULT = {1, 2, 4, 6, 10, 12, 13, 15, 20, *HOURS}
LOG_TYPES = set(v6_ad_facts.LEVELS) - {"portfolios"}


def require(ok, reason):
    if not ok:
        raise InvalidEvidence(reason)


def windows_ad_capture(action, ads):
    """Legacy OpenAPI ad jobs run on the server, including jobs using a relay."""
    return os.name == "nt" and action in ("once", "run") and bool(ads)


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
        WITH previous AS MATERIALIZED (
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
                   o.raw_payload->>'profileId','')=%s) FROM
                   (SELECT raw_payload FROM v6.ods_record r WHERE r.batch_id=p.batch_id OFFSET 0) o))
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
        with stage("validation"):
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
            with stage("database"):
                _stage(db, lease, actual, raw)
        pages.append(page)
    if replay is not None and (next(replay, None) is not None or progress.count != lease.total):
        raise queue.PageDrift("unexpected_ad_suffix")
    require(progress.status in ("complete", "empty") and progress.count == progress.expected,
            "unfinished_ad_job")
    for page in pages:
        page.meta["capture_state"] = progress.status
    return pages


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
        if lease.page:
            _cleanup(db,lease,batch,len(pages),preserve=True)
        else:
            _cleanup(db,lease,batch,len(pages))
        status = queue.finish(db, lease, batch)
        # Recheck after the potentially long projection. Roll back the entire transaction on withdrawal.
        _authorize(db, ctx, job.profile_id)
    return dict(outcome, status=status, state=info["state"], batch=batch,
                projection=projection, rows=info["rows"])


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


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        _emit({"status": "unavailable", "error_class": type(exc).__name__})
        raise SystemExit(2)
