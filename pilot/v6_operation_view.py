"""Read and present the closed-day supplement without changing the monetary ledger."""
from __future__ import annotations
from psycopg.errors import QueryCanceled
from v6_deployment import STORE
from v6_execution_routes import _event,_merge
from v6_lingxing_pg import bound
from v6_log_supplement import LOG,_filter,_stored
from v6_metrics import InvalidEvidence
from v6_release import require
from v6_store import canonical

_MAX_SCAN=20000
_MAX_DISPLAY=5000

# The row key is the digest of the provider operation ID alone. Do not
# restrict the primary ledger by date, campaign, group or ad type here.
# Returning just an existence flag keeps repeated hourly observations bounded.
_UNVERIFIED_OVERLAP="""
    SELECT EXISTS (
        SELECT 1 FROM lx_source.ad_capture c
        JOIN lx_source.ad_row r USING(store_id,capture_id)
        WHERE c.store_id=%s AND c.sid=%s AND c.profile_id=%s AND c.tool_id=%s
          AND c.filters->'operate_type' IN ('["budget"]'::jsonb,'["bid"]'::jsonb)
          AND r.object_key=ANY(%s::text[])
    )
"""


def _dates(db,scope,start,end):
    identity=_filter(scope[2],start)
    del identity["report_date"]
    results=db.execute("""SELECT DISTINCT ON (first_day) first_day,expected,
           (first_seen AT TIME ZONE 'America/Los_Angeles')::date=first_day AS intraday
         FROM lx_source.ad_capture WHERE store_id=%s AND sid=%s
         AND profile_id=%s AND tool_id=%s AND first_day=last_day AND first_day BETWEEN %s AND %s
         AND filters-'report_date'=%s::jsonb ORDER BY first_day,last_seen DESC,capture_id DESC""",
          (*scope,LOG,start,end,canonical(identity))).fetchall()
    require(len({d for d,_,_ in results})==len(results) and all(start<=d<=end and n>=0 for d,n,_ in results),
            "invalid_operation_window")
    require(sum(n for _,n,_ in results)<=_MAX_SCAN,"range_too_large")
    return results


def _operations(db,scope,base):
    from v6_operation_summary import project

    dates=_dates(db,scope,base["start_date"],base["end_date"])
    if not dates:
        return None
    selected={row["event_id"]:row for row in base["items"]}
    seen=set()
    items=[]
    receipts=[]
    last=None
    for d,count,intraday in dates:
        capture=_stored(db,scope,d,intraday=intraday)
        require(capture and capture["rows"]==count,"invalid_operation_window")
        last=max(last or capture["last"],capture["last"])
        receipts.append(dict(day=str(d),received_at=capture["last"],intraday=intraday))
        for row in capture["events"]:
            key=row["event_id"]
            require(key not in seen,"repeated_operation_id")
            seen.add(key)
            if key in selected:
                # A single provider operation can be returned by both filters.
                # Its identity, success and overlapping bid fields must agree.
                old=selected[key]
                original=(row["row"],key,row["campaign_id"],row["group_id"],row["raw"])
                _merge([old,_event(original,old["kind"],row["page"],row["at"],scope[2])])
            item=project(row,scope[2])
            if not base.get("campaign_access",True):
                if (not base.get("group_id") or item["group_id"]!=base["group_id"]
                    or item["object_type"] not in {"ad_group","product_ad","keyword","product_target",
                                                   "auto_target","negative_keyword","negative_target","audience"}
                    or {"budget","placement"}.intersection(item["categories"])):
                    continue
            if (base["ad_type"] and item["ad_type"]!=base["ad_type"]
                or base["campaign_id"] and item["campaign_id"]!=base["campaign_id"]
                or base["group_id"] and item["group_id"]!=base["group_id"] and
                   not (item["group_id"] is None and item["object_type"]=="campaign")):
                continue
            items.append(dict(item,shared_event=key in selected))
    items.sort(key=lambda r:(r["local_time"],r["event_id"]),reverse=True)
    visible=items[:_MAX_DISPLAY]
    # _CATALOG.versions has already checked every primary observation of
    # selected IDs, even outside this query. An unselected ID may still be in
    # a conflicting, invalid or truncated primary result. It cannot safely be
    # presented as a separate event without verified primary evidence.
    unpaired=[item["event_id"] for item in visible if not item["shared_event"]]
    if unpaired:
        require(db.execute(_UNVERIFIED_OVERLAP,(*scope,LOG,unpaired)).fetchone()==(False,),
                "unverified_primary_operation")
    return dict(days=[str(d) for d,_,_ in dates],intraday_days=[str(d) for d,_,live in dates if live],
                observed_at=last,receipts=receipts,items=visible,
                total=len(items),truncated=len(items)>_MAX_DISPLAY)


def attach(db,ctx,base,profile):
    if not base.get("start_date") or base.get("reason") in ("missing_source_schema","outside_profile"):
        return base
    try:
        # The caller has a read-only snapshot. A timeout must roll back this
        # savepoint before it can continue with coverage and timing evidence.
        with db.transaction():
            scope=bound(db)
            require(ctx["store_id"].lower()==STORE and scope[:2]==(ctx["store_id"],ctx["sid"]) and
                    (not profile or profile==scope[2]) and ctx["stage"]=="preview" and
                    base["store_id"]==scope[0] and base["release_id"]==ctx["release_id"],"store_not_authorized")
            try:
                result=_operations(db,scope,base)
            except (InvalidEvidence,TypeError,KeyError,IndexError,AttributeError,ValueError,ArithmeticError) as err:
                reason="range_too_large" if str(err)=="range_too_large" else "invalid_operation_receipt"
                return dict(base,operations_error=reason)
    except QueryCanceled:
        return dict(base,operations_error="operation_query_timeout")
    return dict(base,operations=result) if result is not None else base
