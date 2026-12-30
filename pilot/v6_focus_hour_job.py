"""Read-only Lingxing SP ad-group hourly reports for verified pilot campaigns.

The test server derives all identifiers. The PC connection only verifies the
published product/campaign associations. Only the existing OpenAPI collector
can write a receipt, and it uses the regular queue, rate gates and staging.
"""
from contextlib import ExitStack
from datetime import timedelta
import json
import sys
import time

import v6_focus_api_ads as ads
import v6_schedule as live
import v6_primary as primary
import v6_queue as queue
from lx_collect_routes import Job
from v6_ad_host import host_connection
from v6_api_ads_host import connection
from v6_context import current
from v6_deployment import PROJECTION_LIMIT_MIB, PROJECTION_MIN_FREE_MIB
from v6_focus_hour_roster import discover
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT
from v6_release import require

ENDPOINT=27
_DAY=timedelta(days=1)


def _jobs(ctx,profile,today,age,ids):
    require(type(age) is int and age in (0,1,2) and today==ctx["last"]
            and isinstance(ids,tuple) and all(type(x) is int and x>0 for x in ids)
            and ids==tuple(sorted(set(ids))),"invalid_hour_scope")
    day=today-age*_DAY
    require(day in ctx["batches"],"invalid_hour_scope")
    return [Job(ENDPOINT,ctx["sid"],str(day),profile,campaign_ids=ids[i:i+50])
            for i in range(0,len(ids),50)]


def _rosters(reader,ctx,profile,today):
    with reader.transaction():
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        reader.execute("SET LOCAL statement_timeout='25s'")
        pinned=current(reader,release_id=ctx["release_id"])
        require(pinned==ctx and bound(reader)==(ctx["store_id"],ctx["sid"],profile),
                "hour_binding_changed")
        from w3_ad_clock import advertising
        pinned=advertising(reader,pinned)
        selections=[]
        for age in (0,1,2):
            audit={}
            ids=discover(reader,pinned,profile,today-age*_DAY,audit=audit)
            selections.append((age,_jobs(ctx,profile,today,age,ids),audit.get("reason")))
        return selections


def _prepare(db,ctx,profile,reader):
    now=live._now(db)
    today=now.astimezone(PT).date()
    require(ctx["last"]==today and ctx["published"]<=now,"awaiting_today_release")
    policy=live.Policy(profile,(ENDPOINT,),hourly=(ENDPOINT,),history_days=1,ad_history_days=1,
                       storage_path="/data",min_free_mib=PROJECTION_MIN_FREE_MIB,
                       max_db_mib=PROJECTION_LIMIT_MIB,
                       max_pages=1)
    # Historical contract approval proves availability of this endpoint only.
    # Never reuse the old campaign list. A fresh dated #6/#50 proof is required.
    require(bool(live.approved(db,ctx,policy,today)),"unverified_hour_contract")
    policy.guard(db)
    selections=_rosters(reader,ctx,profile,today)
    require(current(db)==ctx,"hour_binding_changed")
    plans=[]
    report=[]
    for age,jobs,reason in selections:
        if not jobs:
            report.append(dict(day=str(today-age*_DAY),age=age,campaigns=0,
                               status="no_eligible_campaign",reason=reason or "no_exclusive_match"))
        for job in jobs:
            task=ads._task(ctx["store_id"],job,now,age)
            prior=queue.status(db,task.store_id,task.task_key)
            item=ads._Item(job,task,age,"due")
            entry=dict(item.public(),campaigns=len(job.campaign_ids))
            if prior and prior["status"] in ("captured","checked"):
                grade=ads.backfill._coverage(db,ctx,{task.scope_id:job},task.report_date,
                        task.report_date,now,expected=prior["batch_id"]).get((task.report_date,task.scope_id))
                ok=bool(prior["batch_id"]) and grade in (ads.backfill.DONE if age else ("intraday_only",))
                entry.update(status="retained" if ok else "blocked",reason="same_slot" if ok else "receipt_conflict")
            elif prior and prior["status"]=="failed":
                entry.update(status="blocked",reason=prior["reason"] or "failed_task")
                if age==2 and prior["reason"]=="validation":
                    from w12_hours import reviewed
                    isolated=reviewed(db,ctx,task,job,now)
                    if isolated:
                        entry.update(status="retained",reason="reviewed_isolation",isolated_groups=isolated)
            else:
                plans.append((item,entry))
            report.append(entry)
    return now,policy,plans,report


class _HourlyLane(ads._Lane):
    def __init__(self,db,ctx,policy,now,deadline,plans):
        super().__init__(db,ctx,policy,now,deadline)
        self._allowed={item.task.task_key:item for item,_ in plans}

    def _check_item(self,item):
        super()._check_item(item)
        require(self._allowed.get(item.task.task_key)==item and item.job.endpoint_id==ENDPOINT,
                "invalid_hour_scope")

    def _commit(self,lease,job,pages):
        result=super()._commit(lease,job,pages)
        if result["status"]=="captured":
            # Reject a duplicate native hour, cross-profile row or invalid
            # amount before the transaction commits the batch and queue state.
            from w12_hours import record,verify_batch
            _,blocked=verify_batch(self.db,job,result["batch"],result["state"],result["rows"])
            record(self.db,lease,result["batch"],pages,blocked,"capture")
            if blocked:
                result["isolated_groups"]=len(blocked)
        return result


def run(db,reader,*,collect=False):
    deadline=time.monotonic()+150
    ctx,profile=ads._session(db)
    live._lock(db,ctx)
    try:
        require(current(db)==ctx,"hour_binding_changed")
        now,policy,plans,report=_prepare(db,ctx,profile,reader)
        attempts=0
        if collect and plans:
            lane=_HourlyLane(db,ctx,policy,now,deadline,plans)
            with ExitStack() as stack:
                api=None
                stopped=False
                for item,entry in plans:
                    if stopped or time.monotonic()>=deadline:
                        entry.update(status="deferred",reason="prior_failure_or_time_limit")
                        continue
                    lane.authorize()
                    if api is None:
                        api=stack.enter_context(primary.connect(ctx["sid"]))
                    try:
                        attempts+=1
                        entry.update(lane.capture(item,api,None))
                    except ads._Expired:
                        entry.update(status="deferred",reason="time_budget")
                    if entry["status"] not in ("captured","empty"):
                        stopped=True
        ok=all(r["status"] in ("captured","empty","retained","no_eligible_campaign") for r in report)
        gaps=[r["day"] for r in report if r["status"]=="no_eligible_campaign"
              and r["reason"]!="no_exclusive_match"]
        status="incomplete" if not ok else "missing_evidence" if gaps else "complete"
        return dict(ads._summary(ctx,now,"ready",report),endpoint_id=ENDPOINT,attempted=attempts,
                    missing_evidence=gaps,status="planned" if not collect else status)
    finally:
        release=db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                           ("v6:preview-daemon:"+ctx["store_id"],)).fetchone()
        require(release==(True,),"hour_lock_lost")


def main(args):
    if args not in (["--plan"],["--rolling"]):
        return 2
    try:
        with connection() as (db,_), host_connection("check") as reader:
            out=run(db,reader,collect=args==["--rolling"])
    except Exception as e:
        safe={"invalid_hour_scope","hour_binding_changed","unverified_hour_contract",
              "awaiting_today_release","invalid_hourly_receipt","another_scheduler_active",
              "ad_profile_not_authorized","ad_contract_mismatch","unregistered_ad_contract"}
        reason=str(e) if isinstance(e,InvalidEvidence) and str(e) in safe else "hour_service_unavailable"
        print(json.dumps(dict(status="withheld",reason=reason)))
        return 3
    print(json.dumps(out,sort_keys=True))
    if out["status"]=="missing_evidence":
        return 4
    return 0 if out["status"] in ("planned","complete") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
