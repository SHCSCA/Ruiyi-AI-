"""Server-only historical reviews for the four approved product families.

The close and live collectors are independent. A review never moves today's
capture clock. An operator-selected range needs a publication-specific plan.
This module has no route in the PC application and never writes to Lingxing.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import hmac
import sys
import time

import v6_focus as focus
import v6_focus_capture as cap
import v6_focus_job as job
import v6_focus_openapi as api
import v6_focus_release as publication
import v6_focus_recheck_schedule as schedule
from v6_focus_recheck_rules import CHECKPOINTS, MONEY, compare, due, revision
from v6_focus_recheck_pacing import ticket
from v6_focus_schema import COLUMNS
import v6_primary as primary
from v6_metrics import InvalidEvidence, PERFORMANCE, PT
from v6_release import days, manifest_hash, require
from v6_store import canonical, digest
from w5_publish import capacity as _capacity


FIELDS=("child_asin","parent_asin","seller_skus",*COLUMNS)
DAY=timedelta(days=1)
MAX_RANGE=12


@dataclass(frozen=True,repr=False)
class Observation:
    at: datetime
    raw: bytes


def targets(today,first,completed,interval=None):
    """A same-day manual check also fulfills a matching regular milestone."""
    require(type(today) is date and type(first) is date and first<=today,"invalid_recheck_calendar")
    done={(d,k) for d,k in completed if k!=0}
    regular=due(today,first,done)
    if interval is None:
        return regular
    a,b=interval
    require(type(a) is date and type(b) is date and max(first,today-60*DAY)<=a<=b<today
            and (b-a).days<MAX_RANGE,"invalid_recheck_interval")
    seen={d for d,_ in completed}
    return {d:regular.get(d,0) for d in days(a,b) if d not in seen}


def _plan(db,scope,today,interval):
    legacy=cap._context(db,scope)
    head=publication.head(db,legacy)
    require(head["last"]==today and head["scope_id"]==focus.data_scope(scope[1])
            and head["closed_through"]==today-DAY,"stale_recheck_release")
    done=set(db.execute("""SELECT report_date,checkpoint FROM v6.focus_recheck
         WHERE store_id=%s AND sid=%s AND scope_id=%s AND run_day=%s""",
         (*scope[:2],head["scope_id"],today)).fetchall())
    selected=targets(today,head["first"],done,interval)
    pin=digest(canonical(["focus-recheck/1",head["store_id"],head["scope_id"],head["release_id"],
                         head["manifest_sha256"],str(today),[str(d) for d in interval] if interval else None,
                         [[str(d),k,head["batches"][d]] for d,k in selected.items()]]))
    return legacy,head,selected,pin


def _rows(db,head,day):
    cols=",".join("d."+name for name in FIELDS)
    raw=db.execute(f"""SELECT {cols} FROM v6.focus_release_day r
       JOIN v6.focus_product_daily d USING(store_id,scope_id,batch_id,report_date)
       WHERE r.store_id=%s AND r.scope_id=%s AND r.release_id=%s AND r.report_date=%s
         AND r.batch_id=%s AND d.sid=%s AND d.source_scope='asin' AND d.currency_code='USD'
       ORDER BY d.child_asin""",(head["store_id"],head["scope_id"],head["release_id"],
                               day,head["batches"][day],head["sid"])).fetchall()
    return [dict(zip(FIELDS,row,strict=True)) for row in raw]


def _new_manifest(db,prior,mapping):
    publication._window(mapping,prior["first"],prior["last"])
    signature=manifest_hash("preview",prior["store_id"],prior["scope_id"],mapping)
    return db.execute("""INSERT INTO v6.focus_manifest
              (store_id,sid,scope_id,previous_id,legacy_release_id,first_day,effective_day,last_day,
               product_received_at,batches,manifest_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING release_id""",
        (prior["store_id"],prior["sid"],prior["scope_id"],prior["release_id"],prior["legacy_release_id"],
         prior["first"],prior["effective_day"],prior["last"],prior["product_received_at"],
         canonical({str(d):k for d,k in mapping.items()}),signature)).fetchone()[0]


def _apply(db,scope,legacy,prior,selected,observations,started,now):
    """Run inside the publishing transaction. There is no network access here."""
    today=prior["last"]
    require(selected and selected.keys()==observations.keys() and
            started.astimezone(PT).date()==now.astimezone(PT).date()==today and
            prior["published"]<=started<=now,"invalid_recheck_time")
    mapping=prior["batches"].copy()
    evidence={}
    summary=[]
    for day,checkpoint in selected.items():
        obs=observations[day]
        require(checkpoint in (0,*CHECKPOINTS) and max(prior["first"],today-60*DAY)<=day<today and
                (not checkpoint or (today-day).days==checkpoint) and started<=obs.at<=now,
                "invalid_recheck_time")
        publication._verify_dates(db,prior,day,day)
        before=_rows(db,prior,day)
        _,after=api.decode(scope,day,api.query(scope[1],day),obs.raw)
        changes=revision(before,after)
        sha=digest(obs.raw)
        if changes:
            attrs=cap._attrs(scope,day,legacy,obs.at,None,origin=cap.OPENAPI_ORIGIN)
            key,added=cap.receipt(db,scope[0],cap.OPENAPI_ORIGIN,PERFORMANCE,obs.at,obs.raw,attrs)
            require(added and key!=mapping[day] and cap._latest(db,scope,day)==(key,obs.at),
                    "focus_receipt_not_unique")
            publication._materialize(db,scope,now,day,key,prior["scope_id"],closed_at=obs.at,reviewed=True)
            mapping[day]=key
        evidence[day]=(obs.at,sha,changes,before,after)
        summary.append(dict(day=str(day),checkpoint=checkpoint,children=len(changes),source_sha256=sha,
                            checked_at=obs.at.isoformat(),revised=bool(changes),
                            fields=sum(map(len,changes.values())),
                            amounts=sum(bool(MONEY.intersection(fields))
                                        for fields in changes.values())))
    old_id=prior["release_id"]
    new_id=old_id if mapping==prior["batches"] else _new_manifest(db,prior,mapping)
    for day,k in selected.items():
        stamp,sha,changes,_,_=evidence[day]
        # A match is evidenced in the command's redacted result only. No
        # history, ledger, receipt, publication or projection write is due.
        if not changes:
            continue
        expected=(scope[0],scope[1],prior["scope_id"],day,k,today,stamp,old_id,new_id,
                  prior["batches"][day],mapping[day],sha,changes)
        saved=db.execute("""INSERT INTO v6.focus_recheck
           (store_id,sid,scope_id,report_date,checkpoint,run_day,checked_at,prior_release_id,
            release_id,prior_batch_id,batch_id,source_sha256,changes)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
           RETURNING store_id,sid,scope_id,report_date,checkpoint,run_day,checked_at,prior_release_id,
                     release_id,prior_batch_id,batch_id,source_sha256,changes""",
           (*expected[:-1],canonical(changes))).fetchone()
        require(saved==expected,"recheck_readback_difference")
    current=publication.head(db,legacy)
    require(current["release_id"]==new_id and current["batches"]==mapping
            and current["product_received_at"]==prior["product_received_at"]
            and publication.head(db,legacy,old_id)==prior,"focus_publication_difference")
    for day,(_,_,changes,before,after) in evidence.items():
        publication._verify_dates(db,current,day,day)
        actual=_rows(db,current,day)
        require(not compare(after,actual) if changes else actual==before,"recheck_readback_difference")
        require(compare(before,actual)==changes
                and before==_rows(db,prior,day),"recheck_readback_difference")
    if new_id!=old_id:
        from w5_signal import published
        published(db)
    return dict(status="reviewed" if new_id==old_id else "revised",prior_release_id=old_id,
                release_id=new_id,days=summary,rows=28*len(selected))

@contextmanager
def _guard(db,name):
    require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(name,)).fetchone()==(True,),
            "focus_publisher_busy")
    try:
        yield
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                               (name,)).fetchone()==(True,),"focus_lock_lost")


# Faults isolated to the provider's single-day envelope may be retried
# independently. An authorization, connection, clock or locking error must
# end the entire pass before another provider request.
_LOCAL_ERRORS=frozenset({
    "incomplete_focus_products","focus_ratio_mismatch","duplicate_focus_product",
    "invalid_focus_payload","invalid_focus_measure","missing_focus_measure",
    "invalid_focus_count","invalid_focus_projection_sku","missing_recheck_measure",
    "focus_projection_difference","invalid_focus_bytes","invalid_focus_envelope",
    "recheck_readback_difference","focus_readback_difference",
})
_PASS_ERRORS=frozenset({
    "focus_publisher_busy","recheck_plan_changed","stale_recheck_release",
    "focus_publication_difference","focus_receipt_not_unique","invalid_recheck_time",
    "invalid_recheck_interval","invalid_recheck_approval","focus_hour_changed",
    "openapi_grant_rejected","openapi_rate_limited","openapi_rejected","collector_busy",
    "timing_priority","primary_temporarily_unavailable","wait_expired","hourly_priority",
    "missing_explicit_connector","focus_lock_lost","invalid_focus_scope","invalid_focus_request",
    "projection_capacity","ambiguous_focus_receipt","invalid_relay_config","invalid_api_account",
    "invalid_focus_pair","invalid_focus_response","invalid_recheck_slot","product_clock_changed",
    "unexpected_holder","services_unavailable","timing_offline","invalid_pilot_state",
})


def _reason(exc):
    if isinstance(exc,(InvalidEvidence,job._Deferred)):
        code=str(exc)
        if code in _LOCAL_ERRORS or code in _PASS_ERRORS:return code
    return "verification_failed"


@contextmanager
def _publishing(db,scope,today,interval,window,plan):
    # A nested transaction would only release a savepoint. Recheck the idle
    # autocommit session after I/O, before taking any publication locks.
    cap._service(db)
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        for name in ("v6:preview-daemon:"+scope[0],publication.LOCK):
            require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                               (name,)).fetchone()==(True,),"focus_publisher_busy")
        _capacity(db)
        require(job.bound(db)==scope and _plan(db,scope,today,interval)==plan,
                "recheck_plan_changed")
        yield window._clock()
        _capacity(db)
        window._clock()


def _commit(db,scope,today,interval,window,plan,selected,observed,started):
    """A scheduled commit owns one due day. A pinned repair owns its entire plan."""
    legacy,prior,planned,_=plan
    require(selected and selected.keys()==observed.keys(),"recheck_plan_changed")
    if interval is None:
        require(len(selected)==1 and all(age in CHECKPOINTS and planned.get(day)==age
                                         for day,age in selected.items()),"recheck_plan_changed")
    else:
        require(selected==planned,"recheck_plan_changed")
    with _publishing(db,scope,today,interval,window,plan) as now:
        result=_apply(db,scope,legacy,prior,selected,observed,started,now)
    return result


def _scheduled(db,scope,today,window,reader,original):
    """Exactly one whole day per transaction. Use the same RPC budget throughout."""
    _,prior,selected,_=original
    release=prior["release_id"]
    successful=[]
    pending={str(day):age for day,age in selected.items()}
    failures=[]
    interrupted=None
    waited=0
    for day,age in selected.items():
        try:
            with _guard(db,f"ruiyi:focus-product:{scope[0]}:{day}"):
                window.ready()
                with cap.snapshot(db):
                    plan=_plan(db,scope,today,None)
                    started=window._clock()
                    # A previous successful correction might have issued a new
                    # release in this loop. Nothing else may advance our head.
                    require(plan[1]["release_id"]==release and plan[2].get(day)==age
                            and plan[1]["published"]<=started and job.bound(db)==scope,
                            "recheck_plan_changed")
                with ticket() as delay:
                    waited+=delay or 0
                    params,raw=reader.read(scope[1],day,sorted(focus.CHILDREN),window._before_rpc)
                at=window._clock()
                api.decode(scope,day,params,raw)
                result=_commit(db,scope,today,None,window,plan,{day:age},{day:Observation(at,raw)},started)
                # Record success only after the transaction context committed.
                release=result["release_id"]
                successful.extend(result["days"])
                del pending[str(day)]
        except schedule.BeforeDispatch:
            # Raised only at a pre-wire guard. A network/validation error never
            # enters the continuation set and is never automatically repeated.
            interrupted="window_end"
            break
        except Exception as exc:
            reason=_reason(exc)
            if str(day) not in pending:
                # Releasing the session lock failed after COMMIT. Do not
                # report the already durable date as a failed review.
                interrupted=reason
                break
            failures.append(dict(day=str(day),checkpoint=age,reason=reason))
            if reason not in _LOCAL_ERRORS or db.closed:break
    return dict(status="partial" if failures or interrupted else
                ("reviewed" if release==prior["release_id"] else "revised"),
                prior_release_id=prior["release_id"],release_id=release,days=successful,
                rows=28*len(successful),pending=list(pending),failures=failures,quota_wait_ms=waited,
                **({"reason":interrupted} if interrupted else {}))



def run(db,*,interval=None,pin=None,plan_only=False):
    cap._service(db)
    require(not focus.independent() and (interval is None and pin is None or
            interval is not None and (plan_only or type(pin) is str and publication._HEX.fullmatch(pin))),
            "invalid_recheck_approval")
    since=time.monotonic()
    round_type=job._Round
    if interval is None and not plan_only:
        if schedule.release_requested():
            require(schedule.enabled(),"invalid_recheck_approval")
            round_type=schedule.ReleaseWindow
        elif schedule.enabled():
            activated=cap._clock(db)
            if schedule.morning(activated):
                return schedule.run(db,activated,since)
    with _guard(db,job.LOCK):
        with cap.snapshot(db):
            scope=job.bound(db)
            started=cap._clock(db)
            today=started.astimezone(PT).date()
            legacy,prior,selected,token=_plan(db,scope,today,interval)
            if plan_only or not selected:
                return dict(status="planned" if selected else "already_checked",plan=token,
                            release_id=prior["release_id"],dates={str(k):v for k,v in selected.items()})
            require(pin is None or hmac.compare_digest(token,pin),"recheck_plan_changed")
            _capacity(db)
        window=round_type(db,scope,started,time.sleep,since)
        with primary.session():
            reader=primary.current_primary()
            require(reader is not None,"missing_explicit_connector")
            reader.single_attempt=True
            if interval is None:
                return _scheduled(db,scope,today,window,reader,(legacy,prior,selected,token))
            # A separately pinned interval must still commit all its dates
            # together. The operator did not approve a subset of that range.
            observed={}
            for day in selected:
                with _guard(db,f"ruiyi:focus-product:{scope[0]}:{day}"):
                    window.ready()
                    with ticket():
                        params,raw=reader.read(scope[1],day,sorted(focus.CHILDREN),window._before_rpc)
                    at=window._clock()
                    api.decode(scope,day,params,raw)
                    observed[day]=Observation(at,raw)
        return _commit(db,scope,today,interval,window,(legacy,prior,selected,token),selected,observed,started)


def main(args):
    since=time.monotonic()
    try:
        if args in (["--due"],["--plan"]):
            options=dict(plan_only=args[0]=="--plan")
        elif len(args) in (3,4) and args[0]==("--plan" if len(args)==3 else "--repair"):
            dates=tuple(map(date.fromisoformat,args[1:3]))
            require([str(d) for d in dates]==args[1:3],"invalid_recheck_interval")
            options=dict(interval=dates,plan_only=len(args)==3,pin=args[3] if len(args)==4 else None)
        else:
            return 2
        with job.host_connection("check") as db:
            report=run(db,**options)
        if args==["--due"]:
            report.update(elapsed_ms=round((time.monotonic()-since)*1000))
        print(canonical(report),flush=True)
        return 0 if report["status"] in ("reviewed","revised","already_checked","planned") else 3
    except Exception as exc:
        reason=_reason(exc)
        print(canonical(dict(status="withheld",reason=reason)),flush=True)
        return 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
