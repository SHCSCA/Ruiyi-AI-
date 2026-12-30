"""Read-only task receipts. A timer tick and an accepted batch are distinct evidence."""
from datetime import timedelta, timezone

from psycopg import Error as DatabaseError

from lx_collect_routes import PATHS, SETTINGS
from v6_focus_api_ads import IDS, REPORTS, _jobs
from v6_focus_recheck_rules import CHECKPOINTS, LEGACY, ROLLING_FROM
from v6_metrics import PT
from w3_monitor_host import JOBS

_DAY = timedelta(days=1)
# Match regular SP worker slots only. Never infer a receipt from the fact that
# systemd was running, or credit a historical capture to the hourly worker.
_CAPTURE = """
    SELECT q.report_date,q.scope_id,max(b.received_at)
      FROM v6.sys_capture_checkpoint q
      JOIN v6.sys_batch b ON b.store_id=q.store_id AND b.batch_id=q.last_batch
                         AND b.endpoint=q.endpoint AND b.scope_id=q.scope_id
     WHERE q.store_id=%(store)s AND b.sid=%(sid)s
       AND q.endpoint=ANY(%(paths)s::text[]) AND q.report_date=ANY(%(dates)s::date[])
       AND q.status IN ('captured','checked') AND q.completed_at<=%(clock)s
       AND q.phase IN ('intraday','manual')
       AND extract(second FROM q.slot)=ANY(%(seconds)s::int[])
       AND b.source_kind='response' AND b.state IN ('empty','captured','checked')
       AND b.currency='USD' AND b.received_rows=b.expected_rows AND b.issues->'blocking'='[]'::jsonb
       AND b.scope->>'zone'='America/Los_Angeles' AND b.scope->>'profile_id'=%(profile)s
       AND b.first_day=q.report_date AND b.last_day=q.report_date
       AND b.received_at<=b.verified_at AND b.verified_at<=%(clock)s
       AND (NOT %(daily)s OR
            (q.slot AT TIME ZONE 'America/Los_Angeles')::date=%(run_day)s
            AND (q.phase='intraday' AND q.report_date=%(run_day)s OR
                 q.phase='manual' AND q.report_date<%(run_day)s))
     GROUP BY q.report_date,q.scope_id ORDER BY q.report_date DESC
"""
_RECHECK = """
    SELECT report_date, checked_at FROM v6.focus_recheck
     WHERE store_id=%s AND sid=%s AND scope_id=%s AND run_day=%s
       AND checkpoint=ANY(%s::int[]) AND checkpoint=run_day-report_date AND checked_at<=%s
     ORDER BY report_date DESC
"""
_MANUAL = """
    SELECT j.state,j.first_day,j.last_day,min(d.report_date),max(d.report_date),
           count(d.report_date),max(d.checked_at)
      FROM (SELECT job_id, state,first_day,last_day FROM v6.product_review_job
             WHERE store_id=%s AND sid=%s AND scope_id=%s AND updated_at<=%s
             ORDER BY created_at DESC,job_id DESC LIMIT 1) j
      LEFT JOIN v6.product_review_day d ON j.job_id=d.job_id
     GROUP BY j.state,j.first_day,j.last_day
"""
_PRODUCTS = """
    SELECT report_date,received_at FROM v6.focus_origin
     WHERE store_id=%s AND sid=%s AND scope_id=%s AND batch_id=ANY(%s::text[])
       AND received_at<=%s AND verified_at<=%s ORDER BY report_date DESC
"""
_CLOSE = """
    WITH first_release AS (
        SELECT store_id,sid,scope_id,batches,published_at FROM v6.focus_manifest
        WHERE store_id=%s AND sid=%s AND scope_id=%s AND last_day=%s
          AND release_id<=%s AND published_at<=%s
        ORDER BY release_id LIMIT 1
    )
    SELECT o.report_date,o.received_at FROM first_release m
    JOIN v6.focus_origin o USING(store_id,sid,scope_id)
    WHERE o.report_date=ANY(%s::date[]) AND o.batch_id=m.batches->>o.report_date::text
      AND o.received_at<=o.verified_at AND o.verified_at<=m.published_at
      AND (o.received_at AT TIME ZONE 'America/Los_Angeles')::date=%s
    ORDER BY o.report_date DESC
"""


def _run_day(key, clock):
    if key in ("focus-product","focus-recheck"):
        local = clock.astimezone(PT)
        if key == "focus-recheck":
            from v6_focus_calendar import planned_at
            return local.date() if clock >= planned_at(local.date()) else local.date() - _DAY
        return local.date() if (local.hour, local.minute) >= (0,22) else local.date() - _DAY
    _, _, minute, second = JOBS[key]
    # Before this hour's run the previous hour remains the last due slot.
    utc = clock.astimezone(timezone.utc)
    if (utc.minute, utc.second) < (minute, second):
        utc -= timedelta(hours=1)
    return utc.astimezone(PT).date()


def _manual(db, args):
    row = db.execute(_MANUAL, args).fetchone()
    if not row:
        return dict(expected=[], received=[], received_at=None, review_state="none")
    state, first, last, start, end, count, at = row
    return dict(expected=[first, last], received=[start, end] if count else [],
                reviewed_days=count, received_at=at, review_state=state)


def _daily(rows, dates, sid, profile):
    """Only count an entire set of receipt scopes. A single page never proves a complete day."""
    from v6_schedule import _scope
    complete = []
    latest = None
    for day in dates:
        expected = {_scope(job) for endpoint in IDS+REPORTS if day==dates[0] or endpoint not in SETTINGS
                    for job in _jobs(endpoint,sid,profile,day)}
        seen = {key:at for d,key,at in rows if d==day and key in expected}
        if seen:
            latest = max(seen.values()) if latest is None else max(latest,max(seen.values()))
        if seen.keys()==expected:
            complete.append(day)
    return dict(expected=dates,received=complete,received_at=latest)


def _proof(db, key, ctx, profile, now):
    store = ctx["store_id"]
    base = (store, ctx["sid"], ctx["scope_id"])
    if key == "product-review":
        return _manual(db, (*base, now))
    clock = ctx.get("ad_cutoff",now) if key in ("openapi-ads","openapi-negatives","focus-group-hours") else now
    day = _run_day(key, clock)
    dates = [day - age * _DAY for age in range(3)]
    if key == "focus-recheck":
        points = CHECKPOINTS if day >= ROLLING_FROM else LEGACY
        dates = [day - age * _DAY for age in points if day - age * _DAY >= ctx["first"]]
        rows = db.execute(_RECHECK, (*base, day, list(points), now)).fetchall()
    elif key == "focus-product" and day >= ROLLING_FROM:
        dates = [day, day - _DAY]
        rows = db.execute(_CLOSE, (*base, day, ctx["release_id"], ctx["published"], dates, day)).fetchall()
    elif key == "focus-product":
        days = [ctx["last"] - age * _DAY for age in range(3)]
        batches = [ctx["batches"][d] for d in days]
        rows = db.execute(_PRODUCTS, (*base, batches, ctx["published"], ctx["published"])).fetchall()
    else:
        if key == "openapi-negatives":
            ids, seconds, dates = (53,), [7], [day]
        else:
            ids = (27,) if key == "focus-group-hours" else IDS + REPORTS
            seconds = [3, 4, 5]
        records = db.execute(_CAPTURE, dict(store=store, sid=ctx["sid"], profile=profile,
                                         paths=[PATHS[i] for i in ids], seconds=seconds,
                                         dates=dates, clock=clock, daily=key=="openapi-ads", run_day=day)).fetchall()
        if key=="openapi-ads":
            return _daily(records,dates,ctx["sid"],profile)
        rows = [(d, max(at for seen,_,at in records if d==seen)) for d in dates if any(r[0]==d for r in records)]
    return dict(expected=dates, received=[d for d, _ in rows],
                received_at=max((at for _, at in rows), default=None))


def read(db, ctx, profile, now):
    result = []
    for key, (name, schedule, *_) in JOBS.items():
        try:
            with db.transaction():
                proof = _proof(db, key, ctx, profile, now)
        except (DatabaseError, ValueError, KeyError, TypeError):
            proof = None
        result.append(dict(key=key, name=name, schedule=schedule, proof=proof))
    return result
