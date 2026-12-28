"""Bounded expansion of a restored preview while the hourly live observer owns PT close.

A read-only observer connection supplies the original product pages. By default this
worker adds one adjacent older day at a time. Explicit rolling checks share its budget,
observation window and grant. It cannot write to the live database or to ads.
"""
import argparse
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from functools import partial
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time

from v6_context import current
from v6_metrics import PT, PERFORMANCE, InvalidEvidence
import v6_preview_rechecks as rolling
from v6_preview_replay import advance, _valid_pair
from v6_product_history import plan, enqueue
from v6_release import require, manifest_hash
from v6_schedule import Policy, SharedGrant, _lock
from v6_store import canonical, connect
from v6_worker import run_once


def clock(db):
    return db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT)


def open_window(now, observed):
    if not observed:
        return False
    stamp = datetime.fromisoformat(observed)
    if stamp.tzinfo is None:
        return False
    age=now.timestamp()-stamp.timestamp()
    return (4 <= now.astimezone(PT).minute < 54 and age >= 180
            and int(now.timestamp())//3600 == int(stamp.timestamp())//3600)


def storage(db, policy, root):
    policy.guard(db)
    require(shutil.disk_usage(root).free >= 2800*1024**2, "system_disk_guard")


def assert_unchanged(before,after,day):
    require(day+timedelta(days=1)==before["first"] and after["first"]==day
            and after["release_id"]>before["release_id"] and after["last"]==before["last"]
            and len(after["batches"])==1+len(before["batches"])
            and all(after["batches"].get(k)==v for k,v in before["batches"].items()),
            "changed_prior_history")


def baseline(db,src,*,initial,manifest):
    require(os.getenv("RUIYI_V6_STAGE")=="preview" and src.info.dbname!=db.info.dbname,
            "isolated_previews_required")
    require(src.info.host.startswith("/") and db.info.host.startswith("/")
            and (src.info.host,src.info.port)!=(db.info.host,db.info.port),
            "separate_local_clusters_required")
    actual=current(db)
    require(actual["release_id"]==initial and actual["stage"]=="preview" and
            manifest_hash("preview",actual["store_id"],actual["scope_id"],actual["batches"])==manifest,
            "unexpected_preview_baseline")
    require(not db.execute("SELECT EXISTS(SELECT FROM v6.sys_release_proof WHERE stage='verified')").fetchone()[0],
            "mixed_stages")
    with src.transaction():
        src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        observer=current(src)
        _valid_pair(observer,actual)
    return actual


def check_queue(db,ctx):
    row=db.execute("""SELECT
        EXISTS(SELECT FROM v6.sys_capture_checkpoint WHERE store_id=%s AND endpoint=%s
               AND status NOT IN ('checked','captured')),
        EXISTS(SELECT FROM v6.sys_capture_gate WHERE store_id=%s AND endpoint=%s
               AND (paused OR not_before>statement_timestamp()))""",
        (ctx["store_id"],PERFORMANCE,ctx["store_id"],PERFORMANCE)).fetchone()
    require(row==(False,False),"conflicting_task_or_gate")


def run(db,src,args,policy,*,emit):
    depth=getattr(args,"recheck_days",0)
    require(depth in (0,14,60),"invalid_recheck_window")
    storage(db,policy,Path.cwd())
    actual=baseline(db,src,initial=args.release_id,manifest=args.manifest)
    resume=getattr(args,"resume_adjacent",False)
    if not resume:
        check_queue(db,actual)
    dest=Path(db.execute("SHOW data_directory").fetchone()[0]).resolve(strict=True)
    require(dest.parent==Path(policy.storage_path).resolve(strict=True),"storage_path_mismatch")
    require(dest.stat().st_dev!=Path.cwd().stat().st_dev,"separate_disk_required")
    p=plan(db,args.first,policy)
    require(p["release_id"]==actual["release_id"],"unexpected_publication")
    # After a PT rollover only the observer can supply the missing close. A run
    # may wait for it, but this plan cannot authorize a manual collection.
    wait_close=bool(p["missing_days"] or depth) and p["blockers"]==["close_previous_day_first"]
    require(resume or p["can_enqueue"] or (not p["missing_days"] and (not depth or not p["blockers"]))
            or wait_close,"blocked_history_plan")
    info={}
    if resume:
        import v6_preview_resume
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            recovery=v6_preview_resume.inspect(db,actual,p)
        info.update(resume_adjacent=True,staged_rows=recovery.rows,attempt=recovery.attempt)
    pending=rolling.Schedule()
    if depth:
        if not wait_close:
            pending=rolling.schedule(db,actual,clock(db),depth)
        info.update(recheck_days=depth,rechecked=pending.checked,
                  rolling_remaining=pending.remaining if not wait_close else None,
                  rolling_due=str(pending.task.report_date) if pending.task else None)
    emit(state="plan",release=actual["release_id"],first=p["closed_first"],
         next=p["candidate_day"] if resume else info.get("rolling_due") or (p["candidate_day"] if p["can_enqueue"] else None),
         blockers=p["blockers"],
         readiness="waiting_for_close" if wait_close else
                   "observer_window_required" if p["missing_days"] or pending.remaining else "complete",
         remaining=p["missing_days"],limit=args.max_days,hours=args.hours,**info)
    if args.action=="plan":
        return 2 if wait_close else 0
    require(args.relay_stdin and args.connector=="relay","explicit_relay_required")
    _lock(db,actual)
    cfg=dict(connector="relay",egress=os.environ["RUIYI_LX_EGRESS"],relay=json.load(sys.stdin))
    until=time.monotonic()+args.hours*3600
    grant_hour=grant=None
    checkpoint=actual["release_id"]
    inserted=rechecked=0
    if resume:
        # A retry has a live queue identity. Do not pass it through enqueue or
        # change any fence, retry limit or existing evidence by hand.
        with rolling.pinned(db,actual):
            require(current(db)==actual,"preview_head_changed")
            with src.transaction():
                src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                observer=current(src)
                _valid_pair(observer,actual)
                require(observer["last"]==actual["last"] and observer["intraday"] and
                        observer["batches"][actual["last"]]==actual["batches"][actual["last"]],
                        "observer_alignment_required")
            now=clock(db)
            observed=db.execute("""SELECT received_at FROM v6.sys_batch WHERE batch_id=%s AND store_id=%s
                AND scope_id=%s AND state='checked' AND source_kind='response' AND received_at<=verified_at
                AND verified_at<=%s""",(actual["batches"][actual["last"]],actual["store_id"],
                                         actual["scope_id"],actual["published"])).fetchone()
            require(observed and open_window(now,observed[0].isoformat()) and now.date()==actual["last"],
                    "observer_window_closed")
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                require(v6_preview_resume.inspect(db,actual,p)==recovery,"retry_changed")
            def authorize_resume():
                require(time.monotonic()<until and open_window(clock(db),observed[0].isoformat()),
                        "observer_window_closed")
            grant=SharedGrant()
            grant_hour=int(now.timestamp())//3600
            authorize_resume()
            result=run_once(db,actual,task=recovery.task.task_key,grant=partial(grant,authorize=authorize_resume),**cfg)
            if result["status"]!="checked" or result.get("reused"):
                emit(state="stopped",reason=result.get("reason"),phase=result.get("failed_at"),
                     status=result["status"],day=str(recovery.task.report_date),review_required=True,
                     **{k:result[k] for k in ("http_status","provider_code") if type(result.get(k)) is int})
                return 2
            updated=current(db)
            assert_unchanged(actual,updated,recovery.task.report_date)
            v6_preview_resume.verify(db,recovery,actual,updated,result)
            inserted=1
            checkpoint=updated["release_id"]
            emit(state="resumed",release=checkpoint,first=str(updated["first"]),added=inserted,
                 attempt=result["attempt"],retained_rows=recovery.rows,remaining=p["missing_days"]-1)
    prior_wait=None
    while inserted+rechecked<args.max_days and time.monotonic()<until:
        storage(db,policy,Path.cwd())
        synced=advance(src,db,expected_release=checkpoint)
        if synced["status"]=="replayed":
            checkpoint=synced["release"]
            emit(state="observer_copy",**synced)
        now=clock(db)
        if not open_window(now,synced.get("observed")):
            marker=(int(now.timestamp())//3600,synced["source_release"],synced["status"])
            if prior_wait!=marker:
                emit(state="observer_window",source_release=marker[1],release=checkpoint)
                prior_wait=marker
            time.sleep(30)
            continue
        actual=current(db)
        require(actual["release_id"]==checkpoint,"unexpected_publication")
        check_queue(db,actual)
        p=plan(db,args.first,policy)
        if not p["missing_days"] and not depth:
            break
        require(p["release_id"]==checkpoint and (p["can_enqueue"] or
                (not p["missing_days"] and not p["blockers"])),"blocked_history_plan")
        now=clock(db)
        if not open_window(now,synced["observed"]):
            continue
        if depth:
            pending=rolling.schedule(db,actual,now,depth)
        task=pending.task
        if not task and not p["missing_days"]:
            if not pending.remaining:
                break
            time.sleep(30)
            continue
        candidate=task.report_date if task else date.fromisoformat(p["candidate_day"])
        hour=int(now.timestamp())//3600
        if hour!=grant_hour:
            grant=SharedGrant()
            grant_hour=hour
        window_closed=False
        def authorize():
            nonlocal window_closed
            if time.monotonic()>=until or not open_window(clock(db),synced["observed"]):
                window_closed=True
                raise InvalidEvidence("observer_window_closed")

        # Roll back if the final plan validation ran over the boundary. The
        # relay handshake can also take time, so check again inside SharedGrant
        # before either reusing or obtaining a credential.
        with rolling.pinned(db,actual) if task else nullcontext():
            with db.transaction():
                if task:
                    saved=rolling.enqueue(db,actual,task,depth,check_queue)
                else:
                    saved=enqueue(db,args.first,release_id=checkpoint,plan_sha256=p["plan_sha256"],policy=policy)
                require(saved["report_date"]==str(candidate),"unexpected_history_task")
                authorize()
            outcome=run_once(db,actual,task=saved["task"],grant=partial(grant,authorize=authorize),**cfg)
            if window_closed or outcome["status"]!="checked" or outcome.get("reused") or outcome.get("task")!=saved["task"]:
                emit(state="stopped",day=str(candidate),status=outcome["status"],
                     reason="observer_window_closed" if window_closed else outcome.get("reason"),
                     phase=outcome.get("failed_at"),review_required=True,
                     **{k:outcome[k] for k in ("http_status","provider_code") if type(outcome.get(k)) is int})
                return 2
            updated=current(db)
            if task:
                rolling.verify(db,actual,updated,task,outcome)
            else:
                assert_unchanged(actual,updated,candidate)
        checkpoint=updated["release_id"]
        if task:
            rechecked+=1
            emit(state="rechecked",release=checkpoint,day=str(candidate),phase=task.phase,
                 rechecked=rechecked,added=inserted,remaining=p["missing_days"],
                 rolling_remaining=pending.remaining-1)
            continue
        inserted+=1
        emit(state="checked",release=checkpoint,first=str(updated["first"]),added=inserted,
             remaining=p["missing_days"]-1)
        if p["missing_days"]==1 and not depth:
            break
    emit(state="end",release=checkpoint,added=inserted,first=str(current(db)["first"]),
         **(dict(rechecked=rechecked) if depth else {}))
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument("action",choices=("plan","run"),nargs="?",default="plan")
    parser.add_argument("--release-id",type=int,required=True)
    parser.add_argument("--manifest",required=True)
    parser.add_argument("--first",type=date.fromisoformat,required=True)
    parser.add_argument("--max-days",type=int,required=True,help="Total budget for historical additions and rechecks")
    parser.add_argument("--recheck-days",type=int,choices=(14,60),default=0,
                        help="Also process due product rechecks on existing closed days. Default: off.")
    parser.add_argument("--hours",type=int,required=True)
    parser.add_argument("--storage-path",type=Path,required=True)
    parser.add_argument("--min-free-mib",type=int,required=True)
    parser.add_argument("--max-db-mib",type=int,required=True)
    parser.add_argument("--resume-adjacent",action="store_true",help="Resume exactly one eligible complete adjacent-day retry")
    parser.add_argument("--connector",choices=("relay",))
    parser.add_argument("--relay-stdin",action="store_true")
    args=parser.parse_args()
    def emit(**info):
        print(canonical(dict(observed_at=datetime.now(PT).isoformat(timespec="seconds"),**info)),flush=True)
    try:
        require(1<=args.hours<=12 and 1<=args.max_days<=366 and args.min_free_mib>=20480
                and 0<args.max_db_mib<=14336 and re.fullmatch("[a-f0-9]{64}",args.manifest),
                "unsafe_preview_budget")
        policy=Policy(interval=3600,storage_path=str(args.storage_path),min_free_mib=args.min_free_mib,
                      max_db_mib=args.max_db_mib)
        with connect() as dest,connect(os.environ["RUIYI_V6_SOURCE_DSN"]) as source:
            source.execute("SET default_transaction_read_only=on")
            return run(dest,source,args,policy,emit=emit)
    except Exception as exc:
        code=str(exc) if isinstance(exc,InvalidEvidence) and re.fullmatch("[a-z_]{1,70}",str(exc)) else None
        emit(state="blocked",error=type(exc).__name__,reason=code)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
