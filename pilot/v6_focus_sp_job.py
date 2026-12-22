"""One finite test-host pass over positive-SP gaps of a pinned pilot release.

No timer, current-day refresh, new product discovery or account-wide action.
A second run derives the remaining set from verified PostgreSQL evidence.
"""
from datetime import timedelta
import re
import sys
import time

import v6_focus as focus
from v6_ad_host import host_connection
from v6_campaigns import Options
from v6_context import current
from v6_focus_capture import _service,_clock
from v6_focus_sp_receipt import capture,supplement
from v6_history_worker import _reserved
from v6_history_requests import Requests
from v6_lingxing_pg import bound
from v6_lingxing_read import Reader
from v6_mcp_product_routes import _members,_selected
from v6_metrics import PT,InvalidEvidence
from v6_read import snapshot
from v6_release import require
from v6_report_gaps import _capacity
from v6_store import canonical

LOCK="ruiyi:gotonovo-us:four-parents:sp-gap-pass-v1"
DAY=timedelta(days=1)


def plan(db,release):
    _service(db)
    with snapshot(db):
        scope=bound(db)
        today=_clock(db).astimezone(PT).date()
        ctx=current(db,release_id=release)
        require(focus.independent() and scope[:2]==(ctx["store_id"],ctx["sid"])
                and ctx["store_id"].lower()=="gotonovo-us" and ctx["stage"]=="preview"
                and ctx.get("release_kind")=="focus" and ctx["release_id"]==release
                and ctx["scope_id"]==focus.data_scope(scope[1]),"invalid_focus_sp_binding")
        first=max(today-365*DAY,ctx["first"],ctx["closed_through"]-364*DAY)
        last=min(today-3*DAY,ctx["closed_through"]-2*DAY)
        require(first<=last,"outside_recovery_window")
        selected=_selected(db,ctx,scope[2],first,last)
        members,prices=_members(db,ctx,Options(profile_id=scope[2],ad_type="SP"),first,last)
        require(len(members)==((last-first).days+1)*len(focus.CHILDREN) and members.keys()==prices.keys()
                and all(first<=d<=last and c in focus.members(parent) and prices[d,c][-1] is not None
                        for (d,c),parent in members.items()),"missing_focus_sp_membership")
        saved=supplement(db,ctx,scope[2],selected,members,prices)
        different=sum(head["spends"]!=prices[k][-1] for k,(_,head,_) in saved.items())
        queue=sorted((k for k,(_,_,cost) in prices.items()
                     if cost>0 and k[0] not in selected and k not in saved),
                     key=lambda k:(-k[0].toordinal(),k[1]))
        info=dict(version=release,first=str(first),last=str(last),store_days=len(selected),
                  verified=len(saved),different=different,remaining=len(queue))
        return scope,today,queue,info


def _available(db,scope,today,pause):
    # Yield to current-day acquisition including the independent product timer.
    for attempt in range(81):
        stamp=_clock(db)
        local=stamp.astimezone(PT)
        require(local.date()==today,"business_day_changed")
        _capacity(db)
        why=_reserved(db,dict(scope=scope,now=stamp))
        if why is None and not (19<=local.minute<26 or local.minute>=54):
            return
        require(why in (None,"collector_busy","hourly_priority","timing_priority"),
                "focus_sp_service_not_ready")
        require(attempt<80,"focus_sp_slot_unavailable")
        pause(15)


def run(db,release,*,write=False,pause=time.sleep,emit=lambda _:None):
    _service(db)
    require(type(write) is bool,"invalid_focus_sp_job")
    require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                       (LOCK,)).fetchone()==(True,),"already_running")
    try:
        scope,today,queue,info=plan(db,release)
        if not write or not queue or info["different"]:
            return dict(info,status="review" if info["different"] else "planned" if queue else "complete")
        emit(dict(info,status="started"))
        transport=Requests(db,scope,today,pause,Reader,emit)
        created=rows=0
        held=0
        def wait_slot(binding):
            require(binding==scope,"invalid_focus_sp_binding")
            _available(db,scope,today,pause)
        for i,(day,child) in enumerate(queue,1):
            try:
                result=transport.call(lambda reader:capture(db,day,child,reader=reader,
                                      release_id=release,wait_slot=wait_slot),lambda:wait_slot(scope))
            except InvalidEvidence as exc:
                if str(exc)!="missing_product_measure":
                    raise
                # A missing detail field invalidates this child-day. Keep it
                # absent and visible in the final PG gap audit. Never skip an
                # identity, capacity, amount or account error.
                held+=1
                emit(dict(status="held",day=str(day),child=child,reason="missing_product_measure",
                          processed=i,created=created,remaining=len(queue)-i+held))
                if i<len(queue):
                    pause(1.5)
                continue
            require(result.get("day")==str(day) and result.get("child")==child and child in focus.members(result["parent"])
                    and result["rows"]>0 and result["status"] in ("matched","different"),"invalid_focus_sp_result")
            created+=int(result["created"])
            rows+=result["rows"]
            state=dict(processed=i,created=created,rows=rows,remaining=len(queue)-i+held)
            if result["status"]!="matched":
                return dict(state,status="review",day=str(day))
            if i==1 or i%25==0:
                emit(dict(state,status="collecting"))
            if i<len(queue):
                pause(1.5)
        # Reconstruct from the original pages after commit. Never infer success
        # just from the number of attempted requests.
        ending,final_day,_,after=plan(db,release)
        require(scope==ending and today==final_day and info["first"]==after["first"]
                and info["last"]==after["last"],"focus_sp_window_changed")
        return dict(after,status="review" if after["different"] or after["remaining"] else "complete",
                    created=created,rows=rows)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                               (LOCK,)).fetchone()==(True,),"focus_sp_lock_lost")


def main(args):
    if (len(args)!=2 or args[0] not in ("--plan","--missing-positive")
        or not re.fullmatch("[0-9]{10}",args[1]) or not focus.MIN_RELEASE<=int(args[1])<=focus.MAX_RELEASE):
        return 2
    focus.enable(independent=True)
    try:
        with host_connection("check") as db:
            status=run(db,int(args[1]),write=args[0]=="--missing-positive",
                       emit=lambda event:print(canonical(event),flush=True))
        print(canonical(status),flush=True)
        return 0 if status["status"] in ("complete","planned") else 3
    except Exception as exc:
        reason=str(exc) if isinstance(exc,InvalidEvidence) and re.fullmatch("[a-z0-9_]{1,80}",str(exc)) else "host_failure"
        print(canonical(dict(status="stopped",reason=reason)),flush=True)
        return 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
