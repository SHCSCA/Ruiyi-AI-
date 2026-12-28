"""Bounded read-only SP negative snapshots on the same test-host queue."""
from datetime import datetime,timezone
import json
import re
import sys

from v6_focus_negative_job import execute
from v6_metrics import InvalidEvidence
from v6_release import require

MAX_JOBS=10
SECONDS=135


def _clock():
    return datetime.now(timezone.utc)


def _room(now):
    stamp=now.astimezone(timezone.utc)
    # OpenAPI :06, product :22, earliest SP history :26:10.
    # Including network timeout, always release this lane before history.
    return stamp.minute==22 and 36<=stamp.second<=59


def tick():
    require(_room(_clock()),"outside_negative_slot")
    plan=execute("active",MAX_JOBS,SECONDS)
    require(plan["status"]=="planned" and 0<=plan["jobs"]<=2*plan["eligible"]
            and plan["jobs"]+plan["retained"]==2*plan["selected"] and plan["selected"]==plan["eligible"],
            "invalid_negative_plan")
    if not plan["jobs"]:
        return dict(status="complete",jobs=0,retained=plan["retained"],eligible=plan["eligible"],
                    day=plan["day"],release_id=plan["release_id"])
    require(_room(_clock()),"outside_negative_slot")
    return execute("active",MAX_JOBS,SECONDS,pin=plan["plan_sha256"])


def main(argv):
    if argv!=["--today"]:
        return 2
    try:
        result=tick()
    except Exception as exc:
        reason=str(exc) if isinstance(exc,InvalidEvidence) and re.fullmatch("[a-z_]{1,50}",str(exc)) else "unavailable"
        result=dict(status="withheld",reason=reason)
    print(json.dumps(result,sort_keys=True))
    return 0 if result["status"] in ("complete","partial") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
