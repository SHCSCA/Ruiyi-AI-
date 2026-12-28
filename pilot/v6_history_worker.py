"""Finite, host-only calendar recovery of *missing* ad receipts.

A PostgreSQL receipt controls presence, never a process exit or a queue flag.
The requested calendar is fixed. A moving Pacific midnight can only remove
older dates from this request. It cannot silently widen its scope.
"""
from __future__ import annotations
import argparse
from datetime import date,timedelta,timezone
import time

import v6_gap_attempts as events
import v6_report_gaps as gaps
from v6_ad_host_audit import _services
from v6_ad_pulse import snapshot as pulse
from v6_context import current
from v6_lingxing_read import Reader
from v6_metrics import PT,InvalidEvidence
from v6_pc_capture import _scope
from v6_read import snapshot
from v6_release import require
from v6_store import canonical


DAY=timedelta(days=1)
LOCK="ruiyi:gotonovo-us:ad-history-writer"
TABLES={**gaps._TABLES,"terms":"term_batch"}
RETRY=(45,180)
# These failures describe a single source/day, not a permission to ingest it.
ISOLATED={
    "empty_term_original","unclosed_term_original","ambiguous_term_original",
    "nonempty_term_summary","nonempty_group_summary","verified_empty_term",
    "empty_recovery_report","no_positive_cost_control","no_positive_ad_evidence","missing_product_cost",
    "independent_daily_totals_differ","term_totals_not_matched","product_total_mismatch",
    "brand_total_mismatch","missing_product_measure","missing_brand_metric",
    "incomplete_recovery_summary","term_report_scope_mismatch",
    "invalid_term_capture","term_projection_mismatch","invalid_term_report",
    "invalid_term_page","invalid_term_manifest","invalid_term_metadata","bad_term_page_count",
    "bad_term_summary","non_unique_term_record","invalid_term_envelope","missing_term_capture",
    "non_unique_ad_page","incomplete_ad_report","report_total_changed","report_limit_reached",
    "product_page_drift","duplicate_ad","missing_product_page","product_missing_summary",
    "brand_header_changed","duplicate_brand_campaign","incomplete_brand_pages","brand_page_length",
    "invalid_brand_summary","invalid_product_count","invalid_group_number","invalid_group_count",
}
CAPACITY={"history_near_capacity","history_disk_reserve"}
DEFER=CAPACITY | {"business_day_changed","busy"}
GLOBAL={"invalid_recovery_clock","mcp_http_rejected","mcp_query_rejected","mcp_tool_unavailable",
        "store_not_authorized","store_binding_changed","recovery_context_changed",
        "mcp_connection_failed","already_running","invalid_report_scope","mcp_profile_mismatch",
        "invalid_recovery_header_scope",
        "invalid_brand_scope","wrong_product_day_scope","control_clock_changed","invalid_control_scope",
        "invalid_staged_term_scope","unexpected_term_scope","invalid_feed_scope"} | DEFER


def lock(db):
    require(db.autocommit and db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                                        (LOCK,)).fetchone()==(True,),"already_running")


def _selection(first,last,feeds):
    require(type(first) is date and type(last) is date and 0<=(last-first).days<365
            and feeds and set(feeds)<=TABLES.keys() and len(feeds)==len(set(feeds)),
            "bad_history_calendar")


def _window(ctx,first,last,now):
    today=now.astimezone(PT).date()
    lo=max(first,today-365*DAY,ctx["first"])
    hi=min(last,today-3*DAY,ctx["closed_through"])
    return lo,hi


def _present(db,scope,first,last,feeds):
    # Preserve even an empty, intraday or suspect ledger entry. Read validity
    # is checked separately by the annual inventory and daily page replay.
    occupied=set()
    for feed in feeds:
        sql=f"""SELECT DISTINCT report_day FROM lx_source.{TABLES[feed]}
                WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s"""
        for day, in db.execute(sql,(*scope,first,last)):
            occupied.add((day,feed))
    return occupied


def _priority(day,today):
    age=(today-day).days
    # The last eligible day cannot wait behind a month's worth of requests.
    if age==365:
        return -1,0
    if age<=30:
        return 0,age
    if age>=360:
        return 1,-age
    return 2,age


def plan(db,first,last,feeds):
    _selection(first,last,feeds)
    with snapshot(db):
        scope=_scope(db)
        ctx=current(db)
        now=gaps._stamp(db)
        lo,hi=_window(ctx,first,last,now)
        today=now.astimezone(PT).date()
        expired_end=min(last,today-366*DAY)
        require(lo<=hi or first<=expired_end,"outside_missing_day_window")
        expired=[]
        past=set()
        if first<=expired_end:
            past=_present(db,scope,first,expired_end,feeds)
            expired=[(first+i*DAY,k) for i in range((expired_end-first).days+1) for k in feeds
                     if (first+i*DAY,k) not in past]
        existing=_present(db,scope,lo,hi,feeds) if lo<=hi else set()
        log=events.latest(db,scope,lo,hi) if lo<=hi else {}
        pending=[]
        delayed=[]
        blocked=[]
        unknown=[]
        for i in range((hi-lo).days+1):
            d=hi-i*DAY
            for feed in feeds:
                key=d,feed
                if key in existing:
                    continue
                event=log.get(key)
                if event:
                    # Older workers wrote permanent holds even for lock
                    # contention and capacity guards. Recheck those guards;
                    # never reinterpret an unresolved start or a denial.
                    # The former product-zero check ran before any request.
                    # A real (even empty) response now has a separate reason.
                    preflight=(feed in ("sp","brand") and event.get("attempts")==1
                               and event.get("reason")=="no_positive_cost_control")
                    # Old readers rejected an empty page before archiving it.
                    # Reconcile these one-time markers through the original
                    # lookup. It replays any existing page before considering
                    # a fetch. The new reader never emits either legacy code.
                    legacy_empty=(feed=="terms" and
                                  (event.get("reason"),event.get("attempts")) in {
                                      ("empty_term_original",1),("prior_empty_response",0)})
                    if event["state"]=="held" and not (preflight or legacy_empty) and event.get("reason") not in DEFER:
                        blocked.append(key)
                        continue
                    if event["state"]=="started":
                        # A former lock owner exited, possibly during commit.
                        # Do not issue a second request on uncertain evidence.
                        unknown.append(key)
                        continue
                    if event["state"]=="retry" and event["retry_at"]>now:
                        delayed.append(event["retry_at"])
                        continue
                pending.append(key)
        pending.sort(key=lambda k:_priority(k[0],today))
    return dict(ctx=ctx,scope=scope,now=now,first=lo if lo<=hi else first,last=hi if lo<=hi else last,
                pending=pending,delayed=delayed,expired=expired,blocked=blocked,unknown=unknown,
                existing=len(existing)+len(past),log=log)


def summary(p):
    expired=p["expired"]
    return dict(first=str(p["first"]),last=str(p["last"]),present=p["existing"],
                candidates=len(p["pending"]),held=len(p["blocked"]),unresolved=len(p["unknown"]),
                expired=len(expired),expired_first=str(expired[0][0]) if expired else None,
                expired_last=str(expired[-1][0]) if expired else None,
                retry=len(p["delayed"]),release=p["ctx"]["release_id"])


def _reserved(db,p):
    # Do not start a page set that could compete with the top-of-hour jobs.
    now=p["now"]
    local=now.astimezone(PT)
    if local.minute<10 or local.minute>=56:
        return "hourly_priority"
    services,locks=_services(db)
    if not all(s["exclusive"] for s in services.values()):
        return "services_unavailable"
    if any(state!="idle" for state in locks.values()):
        return "collector_busy"
    state=pulse(db,p["scope"])
    if not state.online or state.pending:
        return "timing_priority"
    return None


def _record(db,p,day,key,state,reason,delay=None):
    with db.transaction():
        until=None if delay is None else gaps._stamp(db)+timedelta(seconds=delay)
        events.record(db,p["scope"],day,key,state,reason,until)


class CheckedReader:
    def __init__(self,db,day,today):
        self.db,self.day,self.today=db,day,today
        self.inner=None

    def fetch(self,tool,params,profile):
        require(params.get("report_date")==f"{self.day} - {self.day}","invalid_report_scope")
        require(gaps._stamp(self.db).astimezone(PT).date()==self.today,"business_day_changed")
        gaps._capacity(self.db)
        if self.inner is None:
            self.inner=Reader()
        # Initialization and contract discovery can cross a PT midnight.
        self.inner.schema(tool)
        require(gaps._stamp(self.db).astimezone(PT).date()==self.today,"business_day_changed")
        return self.inner.fetch(tool,params,profile)


def _network_retries(db,scope,day,key):
    # "started" also includes rolled-back capacity checks and, in old logs,
    # unsuccessful lock attempts. Only actual transport retries use this budget.
    n,=db.execute("""SELECT count(*) FROM lx_source.report_recovery_attempt
            WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day=%s AND feed=%s
              AND state='retry' AND reason='mcp_connection_failed'""",(*scope,day,key)).fetchone()
    require(type(n) is int and n>=0,"invalid_attempt_evidence")
    return n


def step(db,p):
    day,key=p["pending"][0]
    scope=p["scope"]
    # The day lock is reentrant on this session. The inner term reader
    # releases its own acquisition and the writer's xact lock ends at commit.
    name=f"ruiyi:ad-recovery:{scope[0]}:{scope[2]}:{key}:{day}"
    if db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(name,)).fetchone()!=(True,):
        return dict(day=str(day),feed=key,status="retry",reason="busy",wait_seconds=45)
    try:
        return _owned_step(db,p,day,key,scope)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                               (name,)).fetchone()==(True,),"recovery_lock_lost")


def _owned_step(db,p,day,key,scope):
    now=gaps._stamp(db)
    if now.astimezone(PT).date()!=p["now"].astimezone(PT).date():
        return dict(day=str(day),feed=key,status="replan",reason="business_day_changed")
    today=gaps._validate(p["ctx"],scope,key,day,now)
    require(_scope(db)==scope,"store_binding_changed")
    try:
        gaps._capacity(db)
    except InvalidEvidence as exc:
        if str(exc) not in CAPACITY:
            raise
        return dict(day=str(day),feed=key,status="waiting",reason=str(exc))
    _record(db,p,day,key,"started","collecting")
    result=dict(day=str(day),feed=key)
    try:
        reader=CheckedReader(db,day,today)
        if key=="terms":
            value=gaps._term_day(db,scope,day,reader)
        else:
            value=gaps.recover(db,day,key,reader,write=True,cross_check=True)
        if value["status"]=="committed":
            require((day,key) in _present(db,scope,day,day,[key]),"missing_committed_receipt")
            return value
        if key=="terms" and value["status"]=="held" and value.get("reason")=="verified_empty_term":
            require(value.get("rows")==0 and value.get("pages")==1 and value.get("source") in ("original","new"),
                    "invalid_term_capture")
            _record(db,p,day,key,"held","verified_empty_term")
            return dict(result,status="held",reason="verified_empty_term",source=value["source"])
        if value["status"]=="preserved":
            if (day,key) in _present(db,scope,day,day,[key]):
                return value
            _record(db,p,day,key,"held","prior_evidence")
            return dict(result,status="held",reason="prior_evidence")
        require(value["status"]=="busy","invalid_recovery_outcome")
        reason="busy"
    except InvalidEvidence as exc:
        name=str(exc)
        if (name in {"invalid_recovery_clock","control_clock_changed","outside_recovery_window",
                     "outside_missing_day_window","invalid_staged_term_scope","recovery_context_changed"}
                and gaps._stamp(db).astimezone(PT).date()!=today and _scope(db)==scope):
            name="business_day_changed"
        reason=name if name in ISOLATED or name in GLOBAL else "verification_failed"
    if reason in DEFER:
        delay=300 if reason in CAPACITY else 45
        _record(db,p,day,key,"retry",reason,delay)
        return dict(result,status="retry",reason=reason,wait_seconds=delay)
    if reason=="mcp_connection_failed":
        prior=_network_retries(db,scope,day,key)
        if prior<len(RETRY):
            delay=RETRY[prior]
            _record(db,p,day,key,"retry",reason,delay)
            return dict(result,status="retry",reason=reason,wait_seconds=delay)
    _record(db,p,day,key,"held",reason)
    return dict(result,status="held" if reason in ISOLATED else "stopped",reason=reason)


def run(db,first,last,feeds,*,write=False,pause=time.sleep):
    require(type(write) is bool and db.autocommit,"autocommit_required")
    _selection(first,last,feeds)
    if write:
        lock(db)
    initial=True
    previous=None
    busy={}
    while True:
        p=plan(db,first,last,feeds)
        if initial:
            yield dict(status="plan",**summary(p))
            if not write:
                return
            # The moving D-3 boundary must not expand the original request.
            last=p["last"]
            initial=False
        busy={k:at for k,at in busy.items() if at>p["now"] and k in p["pending"]}
        if busy:
            p["pending"]=[k for k in p["pending"] if k not in busy]
            p["delayed"].extend(busy.values())
        if not p["pending"]:
            if p["delayed"]:
                pause(max(1,min(60,(min(p["delayed"])-p["now"]).total_seconds())))
                continue
            review=p["blocked"] or p["unknown"] or p["expired"]
            yield dict(status="review" if review else "drained",**summary(p))
            return
        try:
            gaps._capacity(db)
            reason=_reserved(db,p)
        except InvalidEvidence as exc:
            if str(exc) not in CAPACITY:
                raise
            reason=str(exc)
        if reason:
            if reason!=previous:
                yield dict(status="waiting",reason=reason)
            previous=reason
            pause(300 if reason in CAPACITY else 45)
            continue
        previous=None
        result=step(db,p)
        if result.get("reason")=="busy":
            busy[p["pending"][0]]=gaps._stamp(db)+timedelta(seconds=result["wait_seconds"])
        yield result
        if result["status"]=="stopped":
            return
        pause(300 if result["status"]=="waiting" else 4)


def main():
    from v6_ad_host import host_connection
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first",type=date.fromisoformat,required=True)
    parser.add_argument("--last",type=date.fromisoformat,required=True)
    parser.add_argument("--feeds",nargs="+",choices=tuple(TABLES),required=True)
    parser.add_argument("--write-missing",action="store_true")
    parser.add_argument("--cross-check",action="store_true")
    args=parser.parse_args()
    try:
        require(not args.write_missing or args.cross_check,"independent_controls_required")
        with host_connection("history") as db:
            for event in run(db,args.first,args.last,args.feeds,write=args.write_missing):
                print(canonical(event),flush=True)
                if event["status"]=="stopped":
                    return 2
        return 0
    except Exception as exc:
        code=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in GLOBAL else type(exc).__name__
        print(canonical(dict(status="stopped",reason=code)),flush=True)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
