"""Read-only handoff between a fixed history calendar and the rolling PT window.

The date boundary comes from PostgreSQL, independently of the arrival of the
first product release of the new day. Never enqueue, fetch, or seal anything.
"""
from datetime import date, timedelta

from psycopg.errors import QueryCanceled

import v6_annual_coverage as annual
from v6_context import current
from v6_data_routes import public
from v6_deployment import STORE
from v6_gap_attempts import latest
from v6_lingxing_pg import bound
from v6_metrics import PT
from v6_read import snapshot
from v6_release import days, product_scope, require


_DAY=timedelta(days=1)
_FEEDS=("product","sp","brand","terms")
_CLOCK="""SELECT clock_timestamp(),current_setting('transaction_read_only')='on'
          AND current_setting('transaction_isolation') IN ('repeatable read','serializable')"""
_TABLES="""SELECT relname FROM pg_catalog.pg_class
           WHERE relnamespace=to_regnamespace('lx_source') AND relkind='r'"""


def _attempts(db,scope,dates,feeds,now):
    # The annual reader performs the extra original-page replay required
    # before accepting a held empty search-term response.
    annual._apply_holds(db,scope,dates,feeds,now)
    missing=[(row,feed["key"]) for feed in feeds if feed["key"]!="product"
             for row in feed["days"] if row["state"] in ("missing","held_review")]
    if not missing:
        return
    attempts=latest(db,scope,dates[-1],dates[0])
    for row,key in missing:
        entry=attempts.get((row["day"],key))
        if not entry:
            continue
        if entry["attempted_at"]>now:
            row.update(annual._cell("invalid"))
        elif entry["state"] in ("started","retry"):
            # A started request may have died during commit. This is not
            # evidence that the day has never been requested.
            row["attempt"]=entry["state"]
        elif entry["reason"] in ("term_totals_not_matched","product_total_mismatch",
                                 "brand_total_mismatch","brand_header_changed"):
            row["state"]="held_conflict"


def _inventory(db,ctx,scope,dates,now):
    installed={name for name, in db.execute(_TABLES)}
    # The published product version can lag the server date. Restrict reads
    # to its real closed interval, while preserving every requested day.
    active=[d for d in dates if ctx["closed_through"] and ctx["first"]<=d<=ctx["closed_through"]]
    feeds=[]
    for key in _FEEDS:
        data={}
        if active:
            if key!="product" and not annual._TABLES[key]<=installed:
                data={d:annual._cell("unavailable") for d in active}
            else:
                try:
                    with db.transaction():
                        data=(annual.product_days(db,ctx,active) if key=="product" else
                              annual.ad_days(db,ctx,scope,key,active,now))
                except QueryCanceled:
                    data={d:annual._cell("unavailable") for d in active}
        require(set(data)==set(active),"rollover_days_mismatch")
        feeds.append(dict(key=key,days=[dict(day=d,**data.get(d,annual._cell("outside"))) for d in dates]))
    if active and "report_recovery_attempt" in installed:
        try:
            with db.transaction():
                _attempts(db,scope,active,feeds,now)
        except QueryCanceled:
            for feed in feeds[1:]:
                for row in feed["days"]:
                    if row["state"]=="missing" or row["state"].startswith("held_"):
                        row.update(annual._cell("unavailable"))
    return [dict(day=d,**{f["key"]:{k:v for k,v in f["days"][i].items() if k!="day"} for f in feeds})
            for i,d in enumerate(dates)]


def read(db,ctx,previous_last):
    """Inspect up to seven newly aged-out days. Dates are newest first.

    previous_last is the *inclusive* right edge of the last history request,
    not the publication date or the day of its last successful receipt.
    """
    require(type(previous_last) is date,"invalid_previous_calendar")
    with snapshot(db):
        now,stable=db.execute(_CLOCK).fetchone()
        require(stable is True,"rollover_snapshot_required")
        scope=bound(db)
        require(ctx["stage"]=="preview" and ctx["store_id"].lower()==STORE
                and (ctx["store_id"],ctx["sid"])==scope[:2] and ctx["scope_id"]==product_scope(scope[1])
                and ctx["published"]<=now,"store_not_authorized")
        pinned=current(db,scope[0],release_id=ctx["release_id"])
        require(all(pinned[k]==ctx[k] for k in ("store_id","sid","scope_id","stage","release_id",
                    "first","last","closed_through","published","batches")),"rollover_release_changed")
        today=now.astimezone(PT).date()
        last=today-3*_DAY
        span=(last-previous_last).days
        require(span>=0,"previous_calendar_ahead")
        first=max(previous_last+_DAY,last-6*_DAY) if span else None
        dates=days(first,last)[::-1] if span else []
        rows=_inventory(db,pinned,scope,dates,now) if dates else []
        omitted=span-len(rows)
        complete=not omitted and all(r[k]["state"]=="ready" for r in rows for k in _FEEDS)
        return public(dict(status="unchanged" if not rows else "ready" if complete else "review",
                           version=pinned["release_id"],published_at=pinned["published"],
                           checked_at=now,timezone=PT.key,today=today,previous_last=previous_last,
                           first=first,last=last,day_count=len(rows),omitted_days=omitted,days=rows))
