"""Bounded, read-only collection for the isolated V6 preview, including two PT midnights.

Use a separate PG session lock for a single scheduler per store. Interactive
refresh requests are merged by the durable queue. All requests still use
the same worker, business-day clock, validation, lease and generation checks.
"""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import sys
import time

from v6_context import binding
from v6_metrics import InvalidEvidence, PERFORMANCE, PT
from v6_queue import enqueue, plan, retire
from v6_release import head
from v6_store import canonical, connect
from v6_schedule import SharedGrant
from v6_worker import run_once


def dispatch(db,ctx,interval,connection):
    store,scope=ctx["store_id"],ctx["scope_id"]
    now=db.execute("SELECT clock_timestamp()").fetchone()[0]
    today=now.astimezone(PT).date()
    current=head(db,store,scope,ctx["stage"])
    if current is None or not current["closed_through"]:
        raise InvalidEvidence("missing_preview_baseline")
    retire(db,store)
    unclosed=current["closed_through"]+timedelta(days=1)
    if unclosed<today:
        due=plan(store,PERFORMANCE,scope,now,history_days=1,include_today=False,
                 first_unclosed=unclosed)
        oldest=min(due,key=lambda job:job.report_date)
        key=enqueue(db,oldest)
        return run_once(db,ctx,task=key,**connection)
    # The interval is an automatic cadence. A manual request may arrive sooner.
    latest=db.execute("SELECT received_at FROM v6.sys_batch WHERE batch_id=%s",
                      (current["batches"][current["last"]],)).fetchone()[0]
    # Re-align hourly observations after manual refreshes and slow responses.
    # Epoch buckets keep both fall-back 01:00 observations distinct.
    if not current["intraday"] or int(now.timestamp())//interval > int(latest.timestamp())//interval:
        task,=plan(store,PERFORMANCE,scope,now,history_days=0,interval_seconds=30)
        enqueue(db,task)
    return run_once(db,ctx,phase_filter="intraday",**connection)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--connector",choices=("direct","relay"),required=True)
    p.add_argument("--hours",type=int,required=True,choices=range(1,49))
    p.add_argument("--interval",type=int,default=3600)
    p.add_argument("--min-free-mib",type=int,default=2800)
    p.add_argument("--relay-stdin",action="store_true")
    p.add_argument("--local-receipts",action="store_true",
                   help="Keep sanitized progress in the private stage, independent of the SSH session.")
    a=p.parse_args()
    if not 900<=a.interval<=3600 or a.min_free_mib<2048:
        raise InvalidEvidence("invalid_resource_limits")
    if a.local_receipts:
        fd = os.open("../m3-scheduler.jsonl",os.O_APPEND|os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            os.dup2(fd,sys.stdout.fileno())
        finally:
            os.close(fd)
    config={"connector":a.connector,"egress":os.environ["RUIYI_LX_EGRESS"],"grant":SharedGrant()}
    if a.connector=="relay":
        config["relay"]=(json.load(sys.stdin) if a.relay_stdin else
                          json.loads((Path(os.environ["CREDENTIALS_DIRECTORY"])/"lx-relay").read_bytes()))
    deadline=time.monotonic()+3600*a.hours
    failures=0
    last=None
    with connect() as db:
        ctx=binding(db)
        if ctx["stage"]!="preview":
            raise InvalidEvidence("isolated_preview_only")
        tag="v6:preview-daemon:"+ctx["store_id"]
        if not db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(tag,)).fetchone()[0]:
            raise InvalidEvidence("another_scheduler_active")
        while time.monotonic()<deadline:
            if shutil.disk_usage(".").free<a.min_free_mib*1024**2:
                print(canonical({"status":"storage_guard"}),flush=True)
                return 3
            result=dispatch(db,ctx,a.interval,config)
            state=result["status"]
            marker=(result.get("task"),state,result.get("attempt"))
            if state!="idle" and marker!=last:
                print(canonical(result),flush=True)
                last=marker
                failures=failures+1 if state in ("retry","failed") else 0
            if failures>=5 or state=="failed" or result.get("reason") in ("auth","permission"):
                return 2
            time.sleep(min(10,max(0,deadline-time.monotonic())))
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(canonical({"status":"unavailable","error_class":type(exc).__name__}),flush=True)
        raise SystemExit(2)
