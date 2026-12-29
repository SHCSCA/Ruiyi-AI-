"""Bounded one-time repair of the pilot term window. No settings or channel reports."""
from collections import Counter
from datetime import date, timedelta
import json
import os
import sys
from types import SimpleNamespace

import v6_ad_backfill as gaps
from v6_api_ads_host import connection
from v6_deployment import DATA_RESERVE_MIB, HISTORY_LIMIT_MIB
from v6_focus_api_ads import _session
from v6_metrics import PT
from v6_primary import connection_options
from v6_release import require
import v6_schedule as live

FIRST=date(2026,11,30)
LAST=date(2026,12,17)
DAY=timedelta(days=1)
BUDGET=610


def expected():
    # Dec 6 already has both query originals. Dec 12 has all three.
    return {(FIRST+i*DAY,endpoint,variant) for i in range((LAST-FIRST).days+1)
            for endpoint,variant in ((6,""),(10,"keyword"),(10,"target"))
            if FIRST+i*DAY!=date(2026,12,12) and not (endpoint==10 and FIRST+i*DAY==date(2026,12,6))}


def request(ctx,profile,now):
    stamp=now.astimezone(PT)
    require(ctx["last"]==stamp.date() and ctx["first"]<=FIRST and LAST<=stamp.date()-3*DAY and
            stamp.date()-FIRST<=365*DAY and ctx["closed_through"]>=LAST,"outside_search_calendar")
    policy=live.Policy(profile,(6,10),hourly=(),history_days=1,ad_history_days=1,
                       storage_path="/data",min_free_mib=max(DATA_RESERVE_MIB,4629),
                       max_db_mib=min(HISTORY_LIMIT_MIB,19982),ad_budget=12,endpoint_budget=6)
    return gaps.Request(FIRST,LAST,policy,max_jobs=49,max_requests=70,max_seconds=BUDGET)


def review(items,report):
    require(not report["unavailable_ids"] and not report["unapproved_variants"] and
            report["storage"]=="ready" and len(items)==54,"search_scope_unavailable")
    selected=set()
    summary=Counter()
    for r in items:
        key=(r.key.report_date,r.job.endpoint_id,r.job.target_type or "")
        if r.state in gaps.DONE:
            continue
        require(r.state in ("missing","extracted_only") and key in expected() and key not in selected,
                "unapproved_search_gap")
        selected.add(key)
        summary[str(key[1])]+=1
    require(len(selected)==report["eligible"]<=49,"search_scope_changed")
    return dict(summary)


def run(db,scope):
    ctx,profile=_session(db)
    require(scope==(ctx["store_id"],ctx["sid"],profile),"search_binding_changed")
    req=request(ctx,profile,live._now(db))
    bound,items,report=gaps.plan(db,req)
    require((bound["store_id"],bound["sid"],bound["stage"])==(scope[0],scope[1],"preview"),
            "search_binding_changed")
    selected=review(items,report)
    print(json.dumps(dict(event="search_plan",by_endpoint=selected,states=report["states"],
                          plan_sha256=report["plan_sha256"],storage=report["storage"])),flush=True)
    now=live._now(db)
    require(now.minute>=26 and now.minute*60+now.second+BUDGET<=53*60,"outside_search_slot")
    mode=os.environ.get("RUIYI_FOCUS_OPENAPI")
    require(mode in ("direct","relay"),"missing_explicit_connector")
    args=SimpleNamespace(action="run",connector=mode,plan_sha256=report["plan_sha256"])
    return gaps._execute(db,req,args,host_options=connection_options)


if __name__=="__main__":
    if sys.argv[1:]!=["--apply"]:
        raise SystemExit(2)
    try:
        with connection() as (db,scope):
            result,code=run(db,scope)
        print(json.dumps(result),flush=True)
        raise SystemExit(code)
    except Exception as ex:
        from pathlib import Path
        import traceback
        print(json.dumps(dict(status="withheld",kind=type(ex).__name__,sqlstate=getattr(ex,"sqlstate",None),
               frames=[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(ex.__traceback__)[-7:]])))
        raise SystemExit(3)
