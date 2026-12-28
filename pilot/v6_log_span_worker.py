"""Read-only SP operation history, with one stored batch per actual provider query.

The frozen daily calendar is an eligibility check. Each request is issued
only for a missing role on every single date. A resumed partial set must be
the same seven-role window, never a consolidation of independently seen days.
"""
from datetime import date,timedelta
import hmac
import json
import sys

import v6_ad_backfill as fill
import v6_focus_log_gaps as gaps
import v6_log_span as span
from v6_log_diagnostic import DiagnosticMixin
import v6_queue as queue
from v6_schedule import SharedGrant,StorageGuard,_now,_lock,AdAuthorizationDenied
from v6_metrics import InvalidEvidence
from v6_release import require
from v6_store import digest,canonical


class WindowLane(DiagnosticMixin,fill.Lane):
    task=staticmethod(span.task)
    receive_impl=staticmethod(span.receive)
    complete_impl=staticmethod(span.complete)


def guard_history(db,ctx,req,*,retry_key=None):
    """Do not evade a validation hold by splitting or shifting the window.

    A captured sibling may retain archived prefix bytes indefinitely. For
    unfinished rows, only the explicit retry may inspect its own prior run.
    """
    held=db.execute("""SELECT q.task_key FROM v6.sys_capture_checkpoint q
        WHERE q.store_id=%s AND q.endpoint=%s AND q.phase='manual'
          AND q.report_date BETWEEN %s AND %s AND q.slot>%s
          AND q.status IN ('failed','pending','running','retry')
          AND (q.last_error='validation'
            OR EXISTS (SELECT FROM v6.sys_capture_page p WHERE p.store_id=q.store_id
                       AND p.task_key=q.task_key AND p.run_id<>q.run_id)
            OR EXISTS (SELECT FROM v6.sys_product_inflight i WHERE i.store_id=q.store_id
                       AND i.task_key=q.task_key AND i.run_id<>q.run_id))""",
        (ctx["store_id"],span.ads.LOG,req.first-timedelta(days=6),req.last,gaps.bounds(req.first)[0]))
    require(all(retry_key is not None and key==retry_key for key, in held),"prior_span_requires_review")


def _verified_fold(db,ctx,req):
    from v6_log_fold_prefix import FIRST, LAST
    require((req.first,req.last)==(FIRST,LAST),"invalid_review_window")
    from v6_log_fold_archive import verify_archive
    evidence=verify_archive(db,ctx,req.policy.profile,req.policy)
    job=next(j for j in span.jobs(ctx["sid"],req.policy.profile,FIRST,LAST) if j.operate_type=="campaigns")
    require(evidence.task==span.task(ctx,job) and queue.HASH.fullmatch(evidence.pin)
            and evidence.summary["publication"] is False and evidence.summary["ambiguous"]==6
            and evidence.summary["rows"]==7719 and evidence.summary["prefix_rows"]==6000,
            "invalid_review_archive")
    return evidence.task,evidence.pin


def eligibility(db,ctx,req,items,report,*,review_fold=False):
    today=_now(db)
    dates=req.dates(today)
    roles=set(span.ROLES)
    require(2<=len(dates)<=7 and req.sp_logs_only and not report["unavailable_ids"]
            and not report["unapproved_variants"] and report["storage"]=="ready"
            and report["total_scopes"]==len(items)==len(dates)*7,"unavailable_window")
    required={(d,k) for d in dates for k in roles}
    states={}
    for item in items:
        job=item.job
        key=(item.key.report_date,job.operate_type)
        require(key in required and job.endpoint_id==1 and job.sid==ctx["sid"]
                and job.sponsored_type=="sp" and job.profile_id==req.policy.profile
                and job.report_date==str(item.key.report_date) and item.key==fill.task(ctx,job),
                "invalid_window_role")
        required.remove(key)
        states[key]=item.state
    require(not required,"invalid_window_role")
    # A reviewed campaign quarantine does not authorize that task, another
    # date range, or any other validation failure. Siblings keep their own
    # original seven-day object filters, leases and publication checks.
    held,proof=_verified_fold(db,ctx,req) if review_fold else (None,None)
    guard_history(db,ctx,req,retry_key=held.task_key if held else None)
    # No two unfinished windows may overlap. Look back six days for a
    # possible earlier start. Only exact keys may resume staged bytes.
    jobs=span.jobs(ctx["sid"],req.policy.profile,req.first,req.last)
    tasks=[span.task(ctx,j) for j in jobs]
    pending=db.execute("""SELECT task_key FROM v6.sys_capture_checkpoint WHERE
             store_id=%s AND endpoint=%s AND phase='manual'
             AND report_date BETWEEN %s AND %s AND slot>%s AND status IN ('running','retry','pending')""",
            (ctx["store_id"],span.ads.LOG,req.first-timedelta(days=6),req.last,gaps.bounds(req.first)[0]))
    require(all(key in {t.task_key for t in tasks} for key, in pending),"overlapping_log_window")
    todo=[]
    trace=[]
    for job,task in zip(jobs,tasks,strict=True):
        old=queue.status(db,ctx["store_id"],task.task_key)
        grades={states[d,job.operate_type] for d in dates}
        info=(None if not old else [old["status"],old["attempt"],old["page"],old["offset"],old["total"],old["batch_id"]])
        trace.append([task.task_key,info])
        if held and task==held:
            require(job.operate_type=="campaigns" and grades=={"missing"}
                    and info==["failed",2,8,7719,7719,None] and old.get("reason")=="validation"
                    and old.get("lease_until") is None and not old.get("paused")
                    and (not old.get("gate_until") or old["gate_until"]<=today),
                    "invalid_review_archive")
            trace.append(["verified-campaign-quarantine/1",ctx["release_id"],proof])
            continue
        if old and old["status"]=="captured":
            require(len(grades)==1 and grades<=fill.DONE and old["batch_id"],"unverified_window_batch")
            continue
        require(grades=={"missing"},"window_has_originals")
        if old:
            require(old["status"] in ("pending","retry","running") and old["not_before"]<=today and
                    (old["lease_until"] is None or old["lease_until"]<=today)
                    and not old["paused"] and (not old["gate_until"] or old["gate_until"]<=today)
                    and (not old["page"] or old["total"]==old["offset"]),"unavailable_window_task")
        todo.append(fill.Item(job,task,"resume" if old else "missing"))
    signature=digest(canonical(["sp-operation-window/1",report["plan_sha256"],trace]))
    result=dict(status="planned",first=str(req.first),last=str(req.last),roles=len(jobs),tasks=len(todo),
                date_count=len(dates),plan_sha256=signature,seconds=req.max_seconds,publication=False)
    if held:
        require(held in tasks and all(i.job.operate_type!="campaigns" for i in todo),
                "invalid_review_archive")
        result.update(withheld_roles=["campaigns"],window_complete=False)
    return todo,result


def execute(first,last,*,seconds=230,cutoff=59,pin=None,review_fold=False):
    if pin is not None:
        require(type(pin) is str and queue.HASH.fullmatch(pin),"invalid_history_pin")
    with gaps.connection() as (db,scope):
        ctx,profile=gaps._session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        if pin is not None:
            _lock(db,ctx)
        req=gaps.request(ctx,profile,_now(db),first,last,seconds=seconds,cutoff_minute=cutoff)
        current,items,report=fill.plan(db,req)
        require(current["release_id"]==ctx["release_id"],"changed_window_version")
        todo,result=eligibility(db,ctx,req,items,report,review_fold=review_fold)
        if pin is None:
            return result
        require(hmac.compare_digest(result["plan_sha256"],pin),"replan_required")
        gaps.check_slot(req,_now(db),len(todo))
        budget=fill.Budget(req)
        done={}
        reason=None
        diagnostic=None
        lane=WindowLane(db,ctx,req.policy,dict(gaps.connection_options(),grant=SharedGrant()),budget)
        try:
            for item in todo:
                req.dates(_now(db))
                try:
                    observation=lane.capture(item)
                except (StorageGuard,AdAuthorizationDenied,fill.LimitReached) as exc:
                    reason=type(exc).__name__
                    break
                if observation.get("status") not in fill.DONE:
                    reason=observation.get("reason",observation["status"])
                    diagnostic=observation.get("diagnostic")
                    break
                done[item.job.operate_type]=observation
        finally:
            lane.close()
        result.update(status=("siblings_finished" if review_fold else "finished") if len(done)==len(todo) else "partial",completed=done,
                      reason=reason,requests=budget.used,remaining=len(todo)-len(done))
        if diagnostic:
            result["diagnostic"]=diagnostic
        return result


def main(args):
    if not args or args[0] not in ("--plan","--fill") or len(args)!=(6 if args[0]=="--fill" else 5):
        return 2
    try:
        result=execute(date.fromisoformat(args[1]),date.fromisoformat(args[2]),
                       seconds=int(args[3]),cutoff=int(args[4]),pin=args[5] if len(args)>5 else None)
    except Exception as exc:
        code=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in {
            "invalid_history_pin","outside_history_slot","invalid_history_budget","unavailable_window",
            "window_has_originals","replan_required","another_scheduler_active","unavailable_window_task",
            "overlapping_log_window","outside_focus_history","prior_span_requires_review"} else "unavailable"
        result=dict(status="withheld",reason=code)
    print(json.dumps(result,sort_keys=True))
    return 0 if result["status"] in ("finished","planned") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
