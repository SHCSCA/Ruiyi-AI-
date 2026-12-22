"""Closed-day independent timing observations for the bound advertising account.

The caller supplies current(db), bound(db) and the PG observation time inside
one read-only repeatable snapshot. No run details or identifiers are returned.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from itertools import groupby
import re

import v6_ad_pulse as pulse
from v6_metrics import PT, bounds
from v6_release import require


def _valid(scope,run,rows,first,last,now):
    if (run.phase not in ("hour","refresh") or run.error is not None or run.retry is not None
            or type(run.day) is not date or not first<=run.day<=last
            or not all(isinstance(t,datetime) and t.utcoffset() is not None
                       for t in (run.started,run.received,run.finished))):
        return False
    # Compare instants in UTC even if a caller supplies a Pacific-zone datetime.
    # Comparing local datetime objects can conflate the two fall-back 01:00s.
    start,received,finish=(t.astimezone(timezone.utc) for t in (run.started,run.received,run.finished))
    lo,hi=bounds(run.day)
    if not (lo<=start<=received<=finish<hi and finish<=now):
        return False
    return pulse._verified_hour(scope,run,rows)


def _record(day,verified):
    lo,hi=bounds(day)
    expected=(hi-lo)//pulse.HOUR
    missing=[]
    for offset in range(expected):
        hour=lo+offset*pulse.HOUR
        if hour not in verified:
            missing.append(hour.astimezone(PT).isoformat(timespec="seconds"))
    return dict(day=day,expected_hours=expected,verified_hours=expected-len(missing),
                missing_hours=len(missing),missing_pt=missing)


def calendar(db,ctx,scope,first=None,last=None,now=None):
    """Count each actual elapsed hour once. Latest closed business day first."""
    pulse._validate(ctx,scope)
    require(len(scope)==3 and isinstance(scope[2],str) and re.fullmatch("[1-9][0-9]{0,30}",scope[2]),
            "invalid_timing_profile")
    if now is None:
        now=pulse.clock(db)
    require(isinstance(now,datetime) and now.utcoffset() is not None,"invalid_timing_clock")
    now=now.astimezone(timezone.utc)
    today=now.astimezone(PT).date()
    closed=ctx.get("closed_through",today-pulse.DAY)
    last=closed if last is None else last
    require(type(last) is date and type(closed) is date and last<=closed<today,"invalid_timing_closed_day")
    first=last-364*pulse.DAY if first is None else first
    require(type(first) is date and 0<=(last-first).days<365,"invalid_timing_calendar_range")
    # The pulse query verifies scope, original-byte SHA and the actual request
    # in PG. Its run/member/page order permits one pass with no per-day reads.
    rows=db.execute(pulse._HOUR_PAGES,(*scope,first,last,bounds(first)[0],bounds(last)[1],now))
    verified=set()
    for _,group in groupby(rows,key=lambda row:row[0]):
        records=list(group)
        header=records[0][:13]
        if any(row[:13]!=header for row in records):
            continue
        try:
            run=pulse.Run(*header[1:])
            if _valid(scope,run,[row[13:] for row in records],first,last,now):
                verified.add(pulse._hour(run.started))
        except (ValueError,TypeError,KeyError,IndexError,AttributeError,ArithmeticError):
            # A malformed run provides no positive evidence. Driver failures
            # propagate, rather than appearing as a year of collection gaps.
            continue
    count=(last-first).days+1
    return dict(day_count=count,days=[_record(last-i*pulse.DAY,verified) for i in range(count)])
