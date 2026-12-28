"""Read-only evidence for one intraday comparison, inside a caller-owned PG snapshot.

The two report keys are for the server's later transactional recheck only.
They must not be returned to a browser. No scheduling or collection occurs here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, localcontext
import re

import v6_ad_cost_check as costs
from v6_deployment import DATABASE, STORE
from v6_metrics import InvalidEvidence, PT
from v6_release import product_scope, require


_CHANNELS = ("SP", "SB", "SBV")
_TABLES = {"sp": "product_day_batch", "brand": "brand_day_batch"}
_CLOCK = "SELECT clock_timestamp()"
_SNAPSHOT = """SELECT current_setting('transaction_read_only')='on' AND
               current_setting('transaction_isolation') IN ('repeatable read','serializable')"""


def _utc(stamp):
    require(isinstance(stamp, datetime) and stamp.utcoffset() is not None, "invalid_check_time")
    return stamp.astimezone(timezone.utc)


def _hour(stamp):
    # The two fall-back 01:00 hours have different UTC identities.
    return _utc(stamp).replace(minute=0,second=0,microsecond=0)


def _seal(db,key,scope,day,received,now):
    # The cost reader has already replayed each selected daily manifest.
    # Fetch only its private pin with that same ordering and transaction.
    table = _TABLES[key]
    rows = db.execute(f"""
        SELECT capture_id,first_seen,last_seen,sealed_at,status,row_count
        FROM lx_source.{table}
        WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day=%s
        ORDER BY last_seen DESC,sealed_at DESC,capture_id DESC LIMIT 2
        """, (*scope,day)).fetchall()
    require(1<=len(rows)<=2, "missing_intraday_seal")
    capture,first,last,sealed,status,n = rows[0]
    require(isinstance(capture,str) and re.fullmatch("[a-f0-9]{64}",capture) and
            status=="checked" and type(n) is int and n>0 and
            _utc(first)<=_utc(last)<=_utc(sealed)<=now and _utc(last)==_utc(received) and
            first.astimezone(PT).date()==day and last.astimezone(PT).date()==day and
            (len(rows)==1 or _utc(last)>_utc(rows[1][2])), "invalid_intraday_seal")
    return {"capture_id":capture,"last_seen":last}


def _inspect(db,ctx,scope,now):
    now=_utc(now)
    day=now.astimezone(PT).date()
    result=dict(status="waiting",day=day,product_at=None,channels=[],reports={},different_channels=[])
    require(db.info.dbname==DATABASE and ctx["stage"]=="preview" and ctx["store_id"].lower()==STORE
            and ctx["scope_id"]==product_scope(ctx["sid"]) and (ctx["store_id"],ctx["sid"])==scope[:2]
            and type(ctx["release_id"]) is int and ctx["release_id"]>0, "store_not_authorized")
    require(db.execute(_SNAPSHOT).fetchone()==(True,), "intraday_snapshot_required")
    require(costs.bound(db)==scope, "store_not_authorized")
    head=costs.current(db,scope[0])
    require(all(head[k]==ctx[k] for k in ("store_id","sid","stage","scope_id","release_id",
                                          "first","last","intraday","closed_through","batches"))
            and _utc(head["published"])==_utc(ctx["published"])<=now, "intraday_release_changed")
    require(head["first"]<=head["last"]<=day and
            (head["closed_through"] is None or head["closed_through"]<day), "invalid_intraday_day")
    if head["last"]!=day:
        return dict(result,reason="awaiting_today")
    require(head["intraday"] is True and day in head["batches"], "invalid_intraday_release")
    at,product=costs._products(db,head,day)
    require(_utc(at)<=now and at.astimezone(PT).date()==day, "invalid_intraday_product_time")
    result["product_at"]=at
    if _hour(at)!=_hour(now):
        return dict(result,reason="stale_product")

    profile=scope[2]
    channels=[costs._sponsored_products(db,head,profile,day,product),
              *costs._brands(db,head,profile,day,product)]
    require(tuple(r["channel"] for r in channels)==_CHANNELS, "invalid_intraday_channels")
    result["channels"]=channels
    behind=False
    differences=[]
    for row in channels:
        status=row["status"]
        if status not in ("matched","different"):
            require(status in ("missing","empty","pending","partial","unsplit","unavailable")
                    and row["difference"] is None, "invalid_intraday_channel")
            return dict(result,reason="incomplete_reports")
        left,right,delta=row["product_cost"],row["report_cost"],row["difference"]
        require(all(isinstance(x,Decimal) and x.is_finite() for x in (left,right,delta))
                and left==product[costs._COSTS[row["channel"]]], "invalid_intraday_amount")
        with localcontext() as arithmetic:
            arithmetic.prec=60
            require(left-right==delta and (status=="different")==(delta!=0),"invalid_intraday_difference")
        stamp=_utc(row["report_received_at"])
        require(stamp<=now and stamp.astimezone(PT).date()==day, "invalid_intraday_ad_time")
        if _hour(stamp)!=_hour(now):
            return dict(result,reason="stale_report")
        if delta!=0:
            differences.append(row["channel"])
            behind |= stamp<=_utc(at)

    sp_at,sb_at,video_at=(r["report_received_at"] for r in channels)
    require(_utc(sb_at)==_utc(video_at), "inconsistent_brand_time")
    result["reports"]={"sp":_seal(db,"sp",scope,day,sp_at,now),
                       "brand":_seal(db,"brand",scope,day,sb_at,now)}
    result["different_channels"]=differences
    # A slow read can finish in another UTC hour or even another Pacific day.
    if _hour(db.execute(_CLOCK).fetchone()[0])!=_hour(now):
        return dict(result,reason="hour_changed")
    # Receipt order describes transport, not the freshness of each channel.
    # Never net SP and brand deviations, even when the total agrees.
    return dict(result,status="mismatch" if differences else "matched",
                reason="report_not_newer" if behind else None)


def inspect_today(db,ctx,scope,now):
    """Use PG clock_timestamp() as now, current(db) as ctx and bound(db) as scope."""
    try:
        return _inspect(db,ctx,scope,now)
    except InvalidEvidence:
        raise
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, AttributeError):
        raise InvalidEvidence("invalid_intraday_evidence") from None
