"""Read-only supplemental annual evidence. Do not change official daily coverage."""
from datetime import timedelta
import re

from psycopg.errors import InsufficientPrivilege, QueryCanceled, UndefinedTable

from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_metrics import PT,bounds
from v6_release import product_scope,require


_WINDOW=365
_STATES={"captured","empty","partial","intraday_only","extracted_only","missing",
         "conflict","unprojected","outside","unavailable"}
_STABLE="""SELECT clock_timestamp(), current_setting('transaction_read_only')='on'
                   AND current_setting('transaction_isolation')='repeatable read'"""
_STOCK="""SELECT snapshot_date,count(*),bool_and(
             (captured_at AT TIME ZONE 'America/Los_Angeles')::date=snapshot_date
             AND child_asin ~ '^[A-Z0-9]{10}$' AND afn_fulfillable_quantity IS NOT NULL
             AND afn_fulfillable_quantity>=0 AND scope='selected_store')
           FROM v6.dwd_fba_inventory_daily
           WHERE store_id=%s AND sid=%s AND snapshot_date BETWEEN %s AND %s
                 AND captured_at<=%s GROUP BY snapshot_date"""
_NO_ACCESS=(InsufficientPrivilege,QueryCanceled,UndefinedTable)


def _stock(db,ctx,dates):
    """Row observations alone cannot prove completeness of the warehouse population."""
    eligible=max(ctx["first"],dates[-1])
    try:
        with db.transaction():
            readable=db.execute("""SELECT has_table_privilege(current_user,
                  to_regclass('v6.dwd_fba_inventory_daily'),'SELECT')""").fetchone()==(True,)
            states={} if readable else None
            if readable:
                for day,count,valid in db.execute(_STOCK,(ctx["store_id"],ctx["sid"],eligible,
                                                        dates[0],ctx["published"])):
                    require(eligible<=day<=dates[0] and day not in states and count>0,
                            "invalid_inventory_observation")
                    states[day]="partial" if valid is True else "conflict"
    except _NO_ACCESS:
        states=None
    return [dict(day=d,state="outside" if d<eligible else "unavailable" if states is None
                 else states.get(d,"missing")) for d in dates]


def _hours(db,ctx,scope,dates,now):
    import v6_timing_calendar
    try:
        with db.transaction():
            items=v6_timing_calendar.calendar(db,ctx,scope,dates[-1],dates[0],now)["days"]
            require([r["day"] for r in items]==dates,"timing_dates_changed")
    except _NO_ACCESS:
        items=None
    result=[]
    for i,d in enumerate(dates):
        lo,hi=bounds(d)
        n=(hi-lo)//timedelta(hours=1)
        if not items or d<ctx["first"]:
            result.append(dict(day=d,state="outside" if d<ctx["first"] else "unavailable",
                               expected_hours=n,verified_hours=None,missing_hours=None))
            continue
        item=items[i]
        good=item["verified_hours"]
        require(type(good) is int and 0<=good<=n==item["expected_hours"] and
                item["missing_hours"]==n-good,"invalid_annual_hours")
        result.append(dict(day=d,state="captured" if good==n else "partial" if good else "missing",
                           expected_hours=n,verified_hours=good,missing_hours=n-good))
    return result


def _project(feeds,dates):
    # Only the fixed calendar keys, labels and day-level states can leave here.
    safe=[]
    seen=set()
    for f in feeds:
        channel,ep,key=f["channel"],f["endpoint_id"],f["key"]
        require(channel in ("SP","SB","SD") and type(ep) is int and 1<=ep<=66
                and key not in seen and re.fullmatch(f"{channel.lower()}_{ep}(?:_keyword|_target)?",key)
                and isinstance(f["label"],str) and 0<len(f["label"])<=160
                and f["label"].startswith(channel+" "),"invalid_annual_source")
        seen.add(key)
        require([r["day"] for r in f["days"]]==dates and all(r["state"] in _STATES for r in f["days"]),
                "invalid_annual_evidence")
        safe.append(dict(key=key,label=f["label"],channel=channel,endpoint_id=ep,
                         days=[dict(day=r["day"],state=r["state"]) for r in f["days"]]))
    return safe


def evidence(db,ctx,section):
    require(section in ("reports","settings","timing"),"invalid_evidence_section")
    scope=bound(db)
    require(ctx["stage"]=="preview" and ctx["store_id"].lower()==STORE and
            ctx["scope_id"]==product_scope(ctx["sid"]) and scope[:2]==(ctx["store_id"],ctx["sid"]),
            "store_not_authorized")
    now,stable=db.execute(_STABLE).fetchone()
    end=ctx["closed_through"]
    require(stable is True and end and ctx["first"]<=end<=ctx["last"] and ctx["published"]<=now and
            end<ctx["published"].astimezone(PT).date(),"invalid_annual_cutoff")
    dates=[end-timedelta(days=i) for i in range(_WINDOW)]
    if section=="timing":
        feeds=[dict(key="timing",channel="ALL",endpoint_id=None,label="分时预算与出价快照",
                    days=_hours(db,ctx,scope,dates,now)),
               dict(key="inventory",channel="ALL",endpoint_id=None,label="FBA 库存",
                    days=_stock(db,ctx,dates))]
    else:
        if section=="reports":
            from v6_annual_native import calendar
        else:
            from v6_annual_settings import calendar
        result=calendar(db,ctx,scope,dates[-1],end,now)
        require(result["day_count"]==_WINDOW and len(result["feeds"])==(28 if section=="reports" else 14),
                "incomplete_evidence_index")
        feeds=_project(result["feeds"],dates)
    return dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage=ctx["stage"],section=section,
                timezone=PT.key,first=dates[-1],last=end,day_count=_WINDOW,checked_at=now,
                product_published_at=ctx["published"],feeds=feeds)
