"""Two finite test-host gap runs. Use the ordinary manual queue and write path."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json
import os
import re
import sys
from types import SimpleNamespace

import v6_ad_backfill as backfill
import v6_focus_ad_gaps as gaps
from v6_metrics import InvalidEvidence
from v6_release import require


_BJ = timezone(timedelta(hours=8))
_WINDOWS = {
    9: (date(2026,9,4), date(2026,10,5), datetime(2026,12,21,16,52,10,tzinfo=_BJ),
        datetime(2026,12,21,16,59,22,tzinfo=_BJ), 383),
    10: (date(2026,10,6), date(2026,11,6), datetime(2026,12,21,17,11,45,tzinfo=_BJ),
         datetime(2026,12,21,17,18,40,tzinfo=_BJ), 365),
}
_REPORTS = (4,21,41)
_MARGIN = 30


def request(ctx, profile, now, batch):
    require(type(batch) is int and batch in _WINDOWS, "invalid_sprint_batch")
    first, last, _, _, seconds = _WINDOWS[batch]
    req = gaps.request(ctx, profile, now, first, last, _REPORTS, 96, seconds)
    return replace(req, policy=replace(req.policy, ad_budget=18, endpoint_budget=10))


def check_slot(now, batch):
    _, _, first, end, seconds = _WINDOWS[batch]
    require(now.utcoffset() is not None and first <= now <= end-timedelta(seconds=seconds+_MARGIN),
            "outside_history_slot")


def execute(batch, *, pin=None):
    require(type(batch) is int and batch in _WINDOWS, "invalid_sprint_batch")
    require(pin is None or type(pin) is str and re.fullmatch("[a-f0-9]{64}",pin), "invalid_history_pin")
    with gaps.connection() as (db, scope):
        ctx, profile = gaps._session(db)
        require(scope == (ctx["store_id"],ctx["sid"],profile), "invalid_history_binding")
        now = gaps.live._now(db)
        req = request(ctx, profile, now, batch)
        mode = os.environ.get("RUIYI_FOCUS_OPENAPI")
        require(mode in ("direct","relay"), "missing_explicit_connector")
        if pin is not None:
            check_slot(now, batch)

        def options():
            # _execute has acquired the shared lock, rechecked the exact gap
            # pin and started its monotonic budget. Do not dispatch after a
            # slow re-plan if it could eat the transport reserve.
            require(pin is not None, "invalid_history_pin")
            check_slot(gaps.live._now(db), batch)
            return gaps.connection_options()

        args = SimpleNamespace(action="plan" if pin is None else "run",connector=mode,plan_sha256=pin)
        result, rc = backfill._execute(db,req,args,host_options=options)
        return dict(result,returncode=rc,batch=batch,first=str(req.first),last=str(req.last),
                    ad_budget=req.policy.ad_budget,endpoint_budget=req.policy.endpoint_budget)


def main(argv):
    if (len(argv) not in (2,3) or argv[0] != ("--plan" if len(argv)==2 else "--fill")
            or argv[1] not in ("9","10")):
        return 2
    try:
        result = execute(int(argv[1]),pin=argv[2] if len(argv)==3 else None)
        print(json.dumps(result,sort_keys=True))
        return result["returncode"]
    except Exception as exc:
        reason=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in {
            "outside_focus_history","outside_history_slot","invalid_history_binding","invalid_history_pin",
            "missing_explicit_connector","replan_required","another_scheduler_active",
            "storage_guard","ad_profile_not_authorized"} else "unavailable"
        print(json.dumps(dict(status="withheld",reason=reason)))
        return 3


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
