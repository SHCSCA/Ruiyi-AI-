"""Read-only post-cutover observations for the two hosted advertising services.

The caller owns the read-only PG snapshot.  No credentials, raw identifiers,
network access, job submission or lock acquisition are needed here.  The
heartbeat is per store, not per process.  A session lock and application name
prove the named session was visible, not that a particular process wrote a row.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from v6_ad_pulse import HEALTH, _hour
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT
from v6_release import require


_DAY = timedelta(days=1)
_LANES = ("timing", "reports")
# These four transaction locks are expected to disappear during idle periods.
_WORK = {"timing": "pc-timing", "terms": "term-hour",
         "sp": "product-day-hour", "brand": "brand-day-hour"}
_FEEDS = {"terms": ("term", "ad_page"), "sp": ("product_day", "product_day_page"),
          "brand": ("brand_day", "brand_day_page")}
_ERRORS = frozenset({"network", "provider", "verification", "changed", "no_roster", "clock", "unavailable"})

_CLOCK = """SELECT clock_timestamp(), current_setting('transaction_read_only')='on',
                   current_setting('transaction_isolation') IN ('repeatable read','serializable')"""

# Only aggregate counts leave PG. Do not depend on access to query text,
# client addresses, backend_start, or the activity state of another role.
_LOCKS = """
WITH keys AS (
    SELECT n,app,hashtextextended(k,0) AS h FROM unnest(%s::text[],%s::text[])
    WITH ORDINALITY AS t(k,app,n)
), sessions AS MATERIALIZED (
    SELECT pid,application_name FROM pg_catalog.pg_stat_activity
    WHERE datname=current_database()
), held AS (
    SELECT pid,classid::bigint AS hi,objid::bigint AS lo,mode
    FROM pg_catalog.pg_locks WHERE database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())
      AND locktype='advisory' AND objsubid=1 AND granted
)
SELECT k.n,(SELECT count(*) FROM sessions WHERE application_name=k.app),
       count(l.pid),count(*) FILTER (WHERE a.application_name=k.app AND l.mode='ExclusiveLock')
FROM keys k LEFT JOIN held l ON l.hi=((k.h>>32)&4294967295) AND l.lo=(k.h&4294967295)
LEFT JOIN sessions a ON a.pid=l.pid GROUP BY k.n,k.app ORDER BY k.n
"""

_BEAT = """SELECT count(*),max(last_seen) FROM lx_source.timing_heartbeat WHERE store_id=%s"""
_RUNS = """
WITH scoped AS (
    SELECT * FROM lx_source.timing_run WHERE store_id=%s AND sid=%s AND profile_id=%s
), picked AS (
    SELECT * FROM scoped WHERE finished_at>=%s
    UNION (SELECT * FROM scoped WHERE phase IN ('hour','refresh') ORDER BY finished_at DESC LIMIT 1)
    UNION (SELECT * FROM scoped WHERE phase IN ('hour','refresh') AND error_code IS NULL
           ORDER BY finished_at DESC LIMIT 1)
    UNION (SELECT * FROM scoped WHERE error_code IS NOT NULL ORDER BY finished_at DESC LIMIT 1)
)
SELECT t.report_day,t.phase,t.started_at,t.received_at,t.finished_at,t.error_code,t.retry_at,
       t.campaign_count,t.budget_count,t.bid_count,t.page_count,
       (m.n=t.shard_count+1+(t.phase<>'close')::int AND m.pages=t.page_count
        AND m.received=t.received_at AND m.valid) IS TRUE
FROM picked t CROSS JOIN LATERAL (
    SELECT count(*) n,sum(a.page_count) pages,max(a.last_seen) received,
           bool_and(a.sid=t.sid AND a.profile_id=t.profile_id AND a.first_day=t.report_day
               AND a.last_day=t.report_day AND a.first_seen>=t.started_at
               AND a.reviewed_at<=t.finished_at AND a.status IN ('checked','empty')) valid
    FROM lx_source.timing_member m JOIN lx_source.ad_capture a USING(store_id,capture_id)
    WHERE m.store_id=t.store_id AND m.run_id=t.run_id
) m
ORDER BY t.finished_at,t.started_at
"""


def _batch_sql(key):
    # Names are from the fixed allowlist. Projected counts and page totals
    # are independent of the batch header. No receipt bodies leave PG.
    table, pages = _FEEDS[key]
    # Only SP and brand have an explicit recovery marker.  A term receipt
    # may have been sealed later from a pre-existing unsealed original.
    recovered = "NULL::boolean" if key=="terms" else "b.recovered"
    return f"""
        SELECT b.report_day,b.first_seen,b.last_seen,b.sealed_at,b.row_count,b.page_count,
               i.n,p.n,p.rows,p.first_page,p.last_page,{recovered} AS recovered
        FROM lx_source.{table}_batch b
        CROSS JOIN LATERAL (
            SELECT count(*) AS n FROM lx_source.{table}_item x
            WHERE x.store_id=b.store_id AND x.capture_id=b.capture_id
        ) i
        CROSS JOIN LATERAL (
            SELECT count(*) AS n,sum(row_count) AS rows,min(page_no) AS first_page,max(page_no) AS last_page
            FROM lx_source.{pages} x WHERE x.store_id=b.store_id AND x.capture_id=b.capture_id
        ) p
        WHERE b.store_id=%s AND b.sid=%s AND b.profile_id=%s
          AND (b.report_day BETWEEN %s AND %s OR b.sealed_at>=%s)
        ORDER BY b.last_seen,b.sealed_at
    """


def _utc(stamp):
    require(isinstance(stamp, datetime) and stamp.utcoffset() is not None, "invalid_audit_time")
    return stamp.astimezone(timezone.utc)


def _pt_day(stamp):
    return stamp.astimezone(PT).date()


def _services(db):
    names = [f"ruiyi:gotonovo-us:ads-host:{lane}" for lane in _LANES]
    apps = [f"ruiyi-ads-{lane}" for lane in _LANES]
    names.extend("ruiyi:gotonovo-us:"+name for name in _WORK.values())
    apps.extend("ruiyi-ads-"+("timing" if key=="timing" else "reports") for key in _WORK)
    rows = db.execute(_LOCKS, (names, apps)).fetchall()
    require([row[0] for row in rows] == list(range(1,len(names)+1)), "invalid_service_observation")
    services, work = {}, {}
    for key, (_,connections,holders,matched) in zip(_LANES, rows[:2], strict=True):
        services[key] = dict(connections=connections, lock_holders=holders, matching_holders=matched,
                             exclusive=connections==holders==matched==1)
    for key, (_,_,holders,matched) in zip(_WORK, rows[2:], strict=True):
        work[key] = "idle" if not holders else "held" if holders==matched==1 else "unexpected_holder"
    return services, work


def _timing(db, scope, switched, now, owner):
    number, beat = db.execute(_BEAT,(scope[0],)).fetchone()
    if beat is not None:
        beat = _utc(beat)
    fresh = number==1 and beat is not None and switched<=beat<=now and beat>=now-HEALTH
    rows = db.execute(_RUNS, (*scope,_hour(switched))).fetchall()
    slots = set()
    latest = success = last_error = None
    new = errors = wrong = duplicates = invalid = closes = refreshes = 0
    for day,phase,started,received,finished,reason,retry,campaigns,budgets,bids,pages,verified in rows:
        started,finished = _utc(started),_utc(finished)
        require(phase in ("hour","refresh","close"), "invalid_timing_phase")
        post = started>=switched
        age = (_pt_day(started)-day).days
        bad_day = (age not in (1,2) if phase=="close" else age!=0) or _pt_day(started)!=_pt_day(finished)
        if post and bad_day:
            wrong+=1
        latest = dict(day=day,phase=phase,started_at=started,finished_at=finished,after_switch=post)
        if reason is not None:
            latest.update(status="error",reason=reason if reason in _ERRORS else "unknown",
                          retry_at=_utc(retry) if retry is not None else None)
            last_error=latest
            errors+=int(post)
            continue
        if not verified or bad_day or received is None or not started<=_utc(received)<=finished<=now:
            latest["status"]="invalid"
            invalid+=int(post)
            continue
        latest.update(status="confirmed",received_at=_utc(received),campaigns=campaigns,
                      budget_events=budgets,bid_events=bids,pages=pages)
        # A requested refresh may legitimately follow a scheduled run in the
        # same hour. Closing the preceding day has its own daily identity.
        if phase!="refresh":
            slot=(phase,day if phase=="close" else _hour(started))
            duplicates+=int(post and slot in slots)
            slots.add(slot)
        if phase=="close":
            closes+=int(post)
        else:
            success=latest
            new+=int(post)
            refreshes+=int(post and phase=="refresh")
    current=success is not None and _hour(success["started_at"])==_hour(now)
    return dict(heartbeat_rows=number,last_heartbeat=beat,heartbeat_fresh=fresh,
                effective_heartbeat=owner and fresh,latest_run=latest,latest_success=success,
                latest_error=last_error,errors_since_switch=errors,confirmed_since_switch=new,
                refreshes_since_switch=refreshes,closes_since_switch=closes,
                current_hour="missing" if not current else "new" if success["after_switch"] else "already_confirmed",
                wrong_day=wrong,duplicates=duplicates,invalid=invalid)


def _report(db,scope,key,switched,now):
    today=_pt_day(now)
    days={today-i*_DAY:dict(day=today-i*_DAY,batches=0,new_batches=0,new_rows=0,
                           received_at=None,sealed_at=None,rows=None,state="missing") for i in range(3)}
    samples=db.execute(_batch_sql(key),(*scope,today-2*_DAY,today,_hour(switched))).fetchall()
    seen=set()
    history, candidates, prior_days = [], [], set()
    duplicates=wrong=invalid=transitional=written=projected=0
    for day,first,last,sealed,n,pages,actual,total_pages,page_rows,lo,hi,recovered in samples:
        first,last,sealed=map(_utc,(first,last,sealed))
        post=first>=switched
        age=(_pt_day(first)-day).days
        seal_age=(_pt_day(sealed)-day).days
        same_day=_pt_day(first)==_pt_day(last)
        shape=(first<=last<=sealed<=now and n==actual==page_rows and pages==total_pages==hi and lo==1)
        # A fresh receipt and a late seal are distinct. Age is evaluated at
        # receipt, never at audit time: a normal batch does not turn into a
        # backfill when an audit runs several days later.
        late_seal=last<switched<=sealed
        historical=recovered is True
        candidate=key=="terms" and (3<=age<=365 or (1<=age<=2 and 3<=seal_age<=365))
        if historical or candidate:
            duplicate=day in prior_days
            prior_days.add(day)
            if not post and sealed<switched:
                continue
            bad_day=not same_day or (historical and not 3<=age<=365)
            valid=shape and not bad_day and n>0
            wrong+=int(bad_day)
            invalid+=int(not valid)
            duplicates+=int(duplicate)
            item=dict(day=day,row_count=n,page_count=pages,received_at=last,sealed_at=sealed,
                      actual_rows=actual,actual_pages=total_pages,late_seal=late_seal,
                      after_switch=post,duplicate=duplicate,
                      state="invalid" if not valid else "candidate" if candidate else "recovered")
            (candidates if candidate else history).append(item)
            continue
        prior_days.add(day)
        if first<switched<=sealed:
            transitional+=1
        bad_day=not same_day or not 0<=age<=2
        valid=not bad_day and shape
        if post:
            wrong+=int(bad_day)
            invalid+=int(not valid)
            written+=1
            projected+=actual
        slot=day,_hour(last)
        duplicates+=int(post and slot in seen)
        seen.add(slot)
        if day not in days:
            continue
        r=days[day]
        r["batches"]+=1
        r["new_batches"]+=int(post)
        r["new_rows"]+=actual if post else 0
        state=("invalid" if not valid else "older_hour" if _hour(last)!=_hour(now) else
               "new" if post else "already_confirmed" if sealed<switched else "crossing")
        r.update(state=state,received_at=last,sealed_at=sealed,rows=actual)
    return dict(days=list(days.values()),new_batches=written,new_rows=projected,
                confirmed_this_hour=sum(r["state"] in ("new","already_confirmed") for r in days.values()),
                recovered=history,historical_candidates=candidates,
                crossing_batches=transitional,duplicates=duplicates,wrong_day=wrong,invalid=invalid)


def audit(db,ctx,scope,switched_at):
    """Observe the hosted processes and sealed rows. Never invoke a collector.

    Counts are per sealed snapshot, not additive business metrics. Explicit
    empty reports have zero actual rows, missing reports have no row count.
    Historical candidates lack a recovery marker and need independent review.
    Historical batches never satisfy an hourly observation or add to new_rows.
    """
    try:
        require(db.info.dbname==DATABASE and ctx["stage"]=="preview" and ctx["store_id"].lower()==STORE
                and (ctx["store_id"],ctx["sid"])==scope[:2] and scope==bound(db),"store_not_authorized")
        stamp,readonly,stable=db.execute(_CLOCK).fetchone()
        require(readonly is True and stable is True,"audit_snapshot_required")
        now=_utc(stamp)
        switched=_utc(datetime.fromisoformat(switched_at) if isinstance(switched_at,str) else switched_at)
        require(switched<=now,"invalid_audit_time")
        services, locks=_services(db)
        timing=_timing(db,scope,switched,now,services["timing"]["exclusive"])
        reports={key:_report(db,scope,key,switched,now) for key in _FEEDS}
        return dict(timezone=PT.key,observed_at=now,switched_at=switched,services=services,
                    transaction_locks=locks,timing=timing,reports=reports)
    except Exception:
        # Do not propagate driver messages, raw evidence or connection details.
        raise InvalidEvidence("ad_host_audit_unavailable") from None
