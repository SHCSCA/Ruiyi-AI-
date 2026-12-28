"""Bounded final pass over the two unverified roles for 2026-10-05..11."""
from datetime import date,datetime,timezone
from v6_log_span_retry import execute as retry
from v6_log_span_worker import execute as fill
from v6_metrics import InvalidEvidence
from v6_release import require
import json
import v6_log_diagnostic as diagnostic
from v6_focus_log_gaps import connection,_session
from v6_schedule import _now

START=date(2026,10,5)
END=date(2026,10,11)
def clock(latest):
    with connection() as (db,scope):
        ctx,profile=_session(db)
        now=_now(db).astimezone(timezone.utc)
        require(scope==(ctx["store_id"],ctx["sid"],profile) and ctx["release_id"]==1000000114
                and datetime(2026,12,21,9,51,40,tzinfo=timezone.utc)<=now<=datetime(2026,12,21,9,latest,0,tzinfo=timezone.utc),
                "outside_history_slot")

def run():
    clock(53)
    args=START,END,"negativeKeywords",75,59
    plan=retry(*args)
    require(plan["status"]=="planned" and plan["other_roles_retained"]==5 and plan["prior_pages"]==1
            and plan["prior_rows"]==1000 and plan["expected_rows"]==1898 and plan["restart_from_first_page"]
            and plan["tasks"]==1 and not plan["publication"],"unverified_window_batch")
    clock(54)
    result=retry(*args,pin=plan["plan_sha256"])
    if result["status"]!="finished":
        return result
    require(result["rows"]==1898,"unverified_window_result")
    print(json.dumps(dict(receipt=result["rows"],status="reviewed",calls=result["requests"])),flush=True)
    clock(56)
    q=fill(START,END,seconds=40,cutoff=59)
    require(q["status"]=="planned" and q["roles"]==7 and q["tasks"]==1 and not q["publication"],
            "unverified_window_result")
    clock(57)
    final=fill(START,END,seconds=40,cutoff=59,pin=q["plan_sha256"])
    return dict(status=final["status"],week=str(START),remaining=final.get("remaining"),
                reason=final.get("reason"),diagnostic=final.get("diagnostic"),
                calls=result["requests"]+final["requests"],originals_retained=5)

if __name__=="__main__":
    try:
        summary=run()
    except Exception as e:
        summary=dict(status="withheld",reason=diagnostic.reason(e))
    print(json.dumps(summary),flush=True)
    raise SystemExit(0 if summary["status"]=="finished" else 3)
