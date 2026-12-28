"""One approved read-only-report gap window on the same test host as the live SP worker.

The latest three PT days belong exclusively to the periodic worker. Existing
receipts, including empty results, are retained. No catch-up of settings or
store-list discovery, no collection from the PC or automated permission resets.
"""
from datetime import date,timedelta
import json
import re
import sys
from types import SimpleNamespace
from os import environ
from v6_metrics import PT
from v6_deployment import DATA_RESERVE_MIB,HISTORY_LIMIT_MIB
from v6_release import require
from v6_api_ads_host import connection
from v6_primary import connection_options
from v6_focus_api_ads import _session
import v6_schedule as live
import v6_ad_backfill as backfill

# Only daily reports with a product-scoped PC reader and approved US scope.
REPORTS=frozenset((4,10,21,41))


def request(ctx,profile,now,first,last,reports,limit,seconds):
    today=now.astimezone(PT).date()
    require(type(first) is date and type(last) is date and ctx["last"]==today and
            max(ctx["first"],today-timedelta(days=365))<=first<=last<=today-timedelta(days=3)
            and (last-first).days<60,"outside_focus_history")
    require(isinstance(reports,(list,tuple)) and reports and len(reports)==len(set(reports))
            and all(type(i) is int and i in REPORTS for i in reports),"unsupported_history_source")
    require(type(limit) is int and 1<=limit<=100 and type(seconds) is int and 5<=seconds<=1200,
            "invalid_history_budget")
    policy=live.Policy(profile,tuple(sorted(reports)),hourly=(),history_days=1,ad_history_days=1,
                       storage_path="/data",min_free_mib=DATA_RESERVE_MIB,max_db_mib=HISTORY_LIMIT_MIB)
    return backfill.Request(first,last,policy,max_jobs=limit,max_requests=min(300,limit*3),max_seconds=seconds)


def execute(first,last,reports,*,limit=24,seconds=330,plan_sha256=None):
    # Journal only the normal queue report. Authentication material stays in
    # systemd's private credential directory. plan_sha256 pins the exact gaps.
    with connection() as (db,scope):
        ctx,profile=_session(db)
        require(scope[2]==profile,"invalid_history_binding")
        now=live._now(db)
        req=request(ctx,profile,now,first,last,reports,limit,seconds)
        mode=environ.get("RUIYI_FOCUS_OPENAPI")
        require(mode in ("direct","relay"),"missing_explicit_connector")
        if plan_sha256 is not None:
            # Never start if the window can overlap the normal :06 and :22 jobs.
            require(now.minute>=26 and now.minute*60+now.second+seconds<=59*60,
                    "outside_history_slot")
        args=SimpleNamespace(action="plan" if plan_sha256 is None else "run",connector=mode,
                             plan_sha256=plan_sha256)
        result,rc=backfill._execute(db,req,args,host_options=connection_options)
        return dict(result,returncode=rc)


def ranges(first,last):
    """Divide a finite history request into at most 96 report jobs per run."""
    require(type(first) is date and type(last) is date and 0<=(last-first).days<365,
            "invalid_history_dates")
    while first<=last:
        end=min(last,first+timedelta(days=31))
        yield first,end
        first=end+timedelta(days=1)


def window(first,last,*,pin=None):
    """Only placement, display-product and brand allocations. No arbitrary endpoint flags."""
    require(len(list(ranges(first,last)))==1,"invalid_history_dates")
    if pin is not None:
        require(type(pin) is str and re.fullmatch("[0-9a-f]{64}",pin),"invalid_history_pin")
    return execute(first,last,(4,21,41),limit=96,seconds=740,plan_sha256=pin)


def main(args):
    if len(args) not in (3,4) or args[0]!=("--plan" if len(args)==3 else "--fill"):
        return 2
    try:
        first,last=(date.fromisoformat(s) for s in args[1:3])
        require(args[1:3]==[str(first),str(last)],"invalid_history_dates")
        result=window(first,last,pin=args[3] if len(args)==4 else None)
        print(json.dumps({**result,"first":str(first),"last":str(last)},sort_keys=True))
        return result["returncode"]
    except Exception as exc:
        from v6_metrics import InvalidEvidence
        reason=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in {
            "outside_focus_history","outside_history_slot","invalid_history_binding",
            "invalid_history_dates","invalid_history_pin","replan_required","another_scheduler_active",
            "storage_guard","ad_profile_not_authorized"} else "unavailable"
        print(json.dumps(dict(status="withheld",reason=reason)))
        return 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
