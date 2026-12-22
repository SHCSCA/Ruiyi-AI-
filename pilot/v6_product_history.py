"""Inspect a published product calendar and submit at most one older, adjacent PT day."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, timedelta
import hmac
from pathlib import Path

import v6_queue as queue
from v6_context import binding
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds
from v6_release import head, manifest_hash, require
from v6_schedule import Policy, StorageGuard
from v6_store import canonical, connect, digest

DAY = timedelta(days=1)
AUTO_DAYS = 60


def _clock(db):
    return db.execute("SELECT clock_timestamp()").fetchone()[0]


def _inventory(db, ctx, release, now):
    """Inspect only the pinned manifest. Never generate a row per requested missing date."""
    closed, first, last = release["closed_through"], release["first"], release["last"]
    require(closed is not None and first <= closed and release["published"] <= now
            and closed == last - DAY * int(release["intraday"])
            and closed < now.astimezone(PT).date(), "invalid_closed_calendar")
    rows = db.execute("""
        SELECT d.report_date,b.batch_id,b.source_kind,b.received_at,b.verified_at,b.scope
        FROM v6.sys_release_day d JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
        WHERE d.store_id=%s AND d.scope_id=%s AND d.release_id=%s AND b.sid=%s
          AND b.endpoint=%s AND b.currency='USD' AND b.state='checked'
          AND b.first_day=d.report_date AND b.last_day=d.report_date
          AND b.expected_rows=b.received_rows AND b.received_rows>0 AND b.page_count>0
          AND b.issues->'blocking'='[]'::jsonb ORDER BY d.report_date""",
        (ctx["store_id"], ctx["scope_id"], release["release_id"], ctx["sid"], PERFORMANCE))
    sources = Counter()
    n = 0
    for day, key, source, received, verified, scope in rows:
        n += 1
        require(day == first + DAY * (n - 1) and release["batches"].get(day) == key
                and digest(canonical(scope)) == ctx["scope_id"]
                and source in {"response", "extracted", "legacy"} and verified is not None
                and received <= verified <= release["published"], "invalid_release_evidence")
        captured = received.astimezone(PT).date()
        if day <= closed:
            require(captured > day, "not_a_closed_receipt")
            sources[source] += 1
        else:
            require(captured == day, "invalid_intraday_receipt")
        require(ctx["stage"] == "preview" or source == "response", "verified_requires_response")
    require(n == len(release["batches"]) == (last - first).days + 1 and
            sum(sources.values()) == (closed - first).days + 1, "release_day_gap")
    return {k: sources[k] for k in ("response", "extracted", "legacy")}


def _calendar(first, release, today):
    require(type(first) is date and first < today, "first_must_be_closed")
    start, closed = release["first"], release["closed_through"]
    missing = max(0, (start - first).days)
    adjacent = start - DAY if missing else None
    blockers = []
    if closed != today - DAY:
        blockers.append("close_previous_day_first")
    if adjacent is not None and (today - adjacent).days <= AUTO_DAYS:
        blockers.append("automatic_window")
    return dict(requested_first=str(first), closed_first=str(start), closed_through=str(closed),
                closed_days=(closed - start).days + 1, missing_days=missing,
                missing_first=str(first) if missing else None,
                missing_last=str(adjacent) if adjacent else None,
                candidate_day=str(adjacent) if adjacent else None), adjacent, blockers


def _task(ctx, day):
    # Stable for the life of the day, including a new PT date or release.
    # slot is part of the queue identity, phase is not. Reserve midnight itself for close.
    return queue.Task(ctx["store_id"], PERFORMANCE, ctx["scope_id"], day,
                      "manual", bounds(day)[1] + timedelta(seconds=1))


def _queue_state(db, task):
    key = (task.store_id, task.endpoint, task.scope_id, task.report_date)
    rows = db.execute("""SELECT phase,status,count(*) FROM v6.sys_capture_checkpoint
        WHERE store_id=%s AND endpoint=%s AND scope_id=%s AND report_date=%s
        GROUP BY phase,status ORDER BY phase,status""", key).fetchall()
    fenced, paused, cooling = db.execute("""SELECT
        EXISTS(SELECT FROM v6.sys_capture_fence
            WHERE store_id=%s AND endpoint=%s AND scope_id=%s AND report_date=%s),
        EXISTS(SELECT FROM v6.sys_capture_gate WHERE store_id=%s AND endpoint=%s AND paused),
        EXISTS(SELECT FROM v6.sys_capture_gate WHERE store_id=%s AND endpoint=%s
            AND not_before>clock_timestamp())""", (*key, *key[:2], *key[:2])).fetchone()
    flags = [name for name, blocked in (("existing_task", rows), ("day_fenced", fenced),
             ("endpoint_paused", paused), ("endpoint_cooldown", cooling)) if blocked]
    return [dict(phase=p, status=s, count=n) for p, s, n in rows], flags


def _store(db, ctx, *, lock):
    # Guard all four write sources before the final read, including an absent
    # checkpoint or gate. The collection role has read-only store access.
    if lock:
        queue.guard_writes(db)
    row = db.execute("""SELECT status=1 AND marketplace='US' AND country_code='US'
        AND currency_code='USD' AND timezone='America/Los_Angeles'
        FROM v6.dim_stores WHERE store_id=%s AND sid=%s""",
        (ctx["store_id"], ctx["sid"])).fetchone()
    require(row == (True,), "inactive_product_scope")
    # A manual product checkpoint has no stage column. Never submit to a shared stage queue.
    return db.execute("""SELECT EXISTS(SELECT FROM v6.sys_release r
        JOIN v6.sys_release_proof p USING(release_id)
        WHERE r.store_id=%s AND r.scope_id=%s AND p.stage<>%s)""",
        (ctx["store_id"], ctx["scope_id"], ctx["stage"])).fetchone()[0]


def _inspect(db, ctx, first, policy, *, writing=False, expected=None):
    require(isinstance(policy, Policy) and not policy.ads, "invalid_history_policy")
    mixed = _store(db, ctx, lock=writing)
    release = head(db, ctx["store_id"], ctx["scope_id"], ctx["stage"])
    require(release is not None, "missing_release")
    if expected is not None:
        require(release["release_id"] == expected, "release_changed")
    now = _clock(db)
    today = now.astimezone(PT).date()
    sources = _inventory(db, ctx, release, now)
    calendar, adjacent, blocked = _calendar(first, release, today)
    if mixed:
        blocked.append("mixed_release_stages")
    task = _task(ctx, adjacent) if adjacent else None
    existing = []
    if task:
        existing, flags = _queue_state(db, task)
        blocked.extend(flags)
    try:
        policy.guard(db)
        storage = "ready"
    except (StorageGuard, OSError) as exc:
        storage = str(exc) if isinstance(exc, StorageGuard) else "filesystem_unavailable"
        blocked.append("storage")
    report = dict(status="plan", read_only=True, stage=ctx["stage"], as_of_day=str(today),
                  release_id=release["release_id"], closed_sources=sources, storage=storage,
                  existing=existing, blockers=blocked, can_enqueue=bool(task and not blocked),
                  **calendar)
    manifest = manifest_hash(ctx["stage"], ctx["store_id"], ctx["scope_id"], release["batches"])
    report["plan_sha256"] = digest(canonical(["v6-product-history-v1", ctx["store_id"], ctx["sid"],
        ctx["scope_id"], manifest, release["published"].isoformat(), task.task_key if task else None,
        str(Path(policy.storage_path).resolve()), policy.min_free_mib, policy.max_db_mib, report]))
    return report, task


def plan(db, first, policy=None):
    """Supply an idle connection for a read-only snapshot."""
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return _inspect(db, binding(db), first, policy or Policy())[0]


def enqueue(db, first, *, release_id, plan_sha256, policy=None):
    """One transactional queue insertion. May be nested in a READ COMMITTED rollback harness."""
    require(type(release_id) is int and release_id > 0 and isinstance(plan_sha256, str)
            and queue.HASH.fullmatch(plan_sha256), "explicit_plan_required")
    policy = policy or Policy()
    with db.transaction():
        require(db.execute("SHOW transaction_isolation").fetchone() == ("read committed",),
                "fresh_read_required")
        ctx = binding(db)
        # Same keys and order as the publisher. Fail fast if a publication is in progress.
        for stage in ("preview", "verified"):
            result = db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                (canonical(["v6-release", ctx["store_id"], ctx["scope_id"], stage]),)).fetchone()
            require(result == (True,), "publication_busy")
        report, task = _inspect(db, ctx, first, policy, writing=True, expected=release_id)
        require(hmac.compare_digest(report["plan_sha256"], plan_sha256), "replan_required")
        require(report["can_enqueue"] and task is not None, "not_enqueueable")
        # _inspect(..., writing=True) holds the short transaction guard.
        require(not _queue_state(db, task)[1], "queue_changed")
        require(queue.enqueue(db, task) == task.task_key, "wrong_queue_key")
        saved = db.execute("""SELECT phase,status,slot,not_before,attempt,lease_id,last_batch,task_key
            FROM v6.sys_capture_checkpoint
            WHERE store_id=%s AND endpoint=%s AND scope_id=%s AND report_date=%s""",
            (task.store_id, task.endpoint, task.scope_id, task.report_date)).fetchall()
        require(saved == [("manual", "pending", task.slot, task.slot, 0, None, None, task.task_key)],
                "queue_readback_failed")
        require(str(_clock(db).astimezone(PT).date()) == report["as_of_day"], "business_day_changed")
    return dict(status="enqueued", stage=ctx["stage"], release_id=release_id, task=task.task_key,
                report_date=str(task.report_date), phase="manual", published=False)


def _date(value):
    day = date.fromisoformat(value)
    if str(day) != value:
        raise ValueError("canonical_date_required")
    return day


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", nargs="?", default="plan", choices=("plan", "enqueue"))
    parser.add_argument("--first", type=_date, required=True)
    parser.add_argument("--release-id", type=int)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--storage-path", default=".")
    parser.add_argument("--min-free-mib", type=int, default=2800)
    parser.add_argument("--max-db-mib", type=int)
    args = parser.parse_args(argv)
    try:
        policy = Policy(storage_path=args.storage_path, min_free_mib=args.min_free_mib, max_db_mib=args.max_db_mib)
        with connect() as db:
            if args.action == "plan":
                require(args.release_id is None and args.plan_sha256 is None, "unexpected_confirmation")
                result = plan(db, args.first, policy)
            else:
                result = enqueue(db, args.first, release_id=args.release_id,
                                 plan_sha256=args.plan_sha256, policy=policy)
    except InvalidEvidence as exc:
        print(canonical(dict(status="blocked", reason=str(exc))))
        return 2
    except Exception as exc:
        reason = "queue_busy" if getattr(exc, "sqlstate", None) == "55P03" else "database_unavailable"
        print(canonical(dict(status="blocked", reason=reason)))
        return 2
    print(canonical(result))
    return 3 if result.get("storage", "ready") != "ready" else 0


if __name__ == "__main__":
    raise SystemExit(main())
