"""CLI and long-lived host worker. The scheduler owns binding, clocks and approvals."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
from threading import Event
import time

from v6_metrics import PT, PERFORMANCE
from v6_release import require
import v6_queue as queue
import v6_periods


def recover(db, ctx, policy, key, *, resume_auth=False):
    """Explicit operator repair. Old run receipts, cooldowns, fences and releases stay intact."""
    require(key and queue.HASH.fullmatch(key), "invalid_recovery_task")
    from v6_schedule import _lock,_now,approved,_release,_authorize,DAY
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
    from v6_schedule import (windows_ad_capture,_lock,_identify_sampler,SharedGrant,binding,Ads,
                             _emit,_report,_now,ad_authorized,schedule,ad_live,product_once,
                             recent_mode,_release,StorageGuard)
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
    from v6_schedule import (Policy,HOURLY_DEFAULT,windows_ad_capture,_emit,connect,binding,
                             schedule,_now,recover,_drive,StorageGuard,_connection,_storage_defaults)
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
