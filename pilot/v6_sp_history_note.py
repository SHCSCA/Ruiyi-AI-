"""The provider can return SP campaign history entries without an action."""
import re
from datetime import datetime

from lx_collect_routes import PATHS
from v6_metrics import PT

FLAG="sp_history_no_action"
BLOCKER="required_null:change_type"
BLANK="invalid_value:operate_after[].value"
PORTFOLIO="sp_portfolio_after_empty"
GROUP_BID="sp_group_status_unreported"


def is_note(row):
    # Explicit empty detail, never an omitted field or an unknown edit.
    return (row.get("function_name")=="history" and row.get("operate_type")=="campaigns"
            and row.get("sponsored_type")=="sp" and "change_type" in row and row["change_type"] is None
            and "ad_group_id" in row and row["ad_group_id"] is None
            and row.get("operate_before")==[] and row.get("operate_after")==[]
            and all(type(row.get(k)) is int and 0<row[k]<10**31 for k in ("profile_id","campaign_id","object_id"))
            and row["campaign_id"]==row["object_id"])


def _blank_portfolio(row):
    old=row.get("operate_before")
    new=row.get("operate_after")
    return (row.get("function_name")=="WebPage" and row.get("operate_type")=="campaigns"
            and row.get("sponsored_type")=="sp" and row.get("change_type")=="update"
            and "ad_group_id" in row and row["ad_group_id"] is None
            and all(type(row.get(k)) is int and 0<row[k]<10**31 for k in ("profile_id","campaign_id","object_id"))
            and row["campaign_id"]==row["object_id"] and isinstance(old,list) and len(old)==len(new)==1
            and old[0].get("code")==new[0].get("code")=="PORTFOLIO_ID"
            and isinstance(old[0].get("value"),str) and re.fullmatch("[1-9][0-9]{0,30}",old[0]["value"])
            and new[0].get("value")=="")


def partial_group_bid(row):
    # A bid change in the same source row is independent of the status.
    # A blank status cannot establish a pause, enable or deletion.
    old,new=row.get("operate_before"),row.get("operate_after")
    codes={"STATUS","DEFAULT_BID_AMOUNT"}
    if (row.get("function_name")!="WebPage" or row.get("change_type")!="update"
            or row.get("operate_type")!="adGroups" or row.get("sponsored_type")!="sp"
            or not all(type(row.get(k)) is int and 0<row[k]<10**31 for k in
                       ("profile_id","campaign_id","ad_group_id","object_id"))
            or row["object_id"]!=row["ad_group_id"] or not all(isinstance(side,list) and len(side)==2
               and all(isinstance(x,dict) and isinstance(x.get("value"),str)
                       and isinstance(x.get("code"),str) for x in side)
               and {x["code"] for x in side}==codes for side in (old,new))):
        return False
    before,after=({x["code"]:x["value"] for x in side} for side in (old,new))
    return (before["STATUS"].lower() in ("enabled","paused") and after["STATUS"]==""
            and all(re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?",v["DEFAULT_BID_AMOUNT"])
                    for v in (before,after)))


def review(pages,scope,sid,start,end,blockers):
    if not blockers or not blockers<={BLOCKER,BLANK}:
        return {}
    profile=scope.get("profile_id")
    role=(scope.get("filters") or {}).get("operate_type")
    if (scope.get("endpoint")!=PATHS[1] or scope.get("zone")!=PT.key or not isinstance(profile,str)
            or not re.fullmatch("[1-9][0-9]{0,30}",profile) or (end-start).days>6
            or role not in ("campaigns","adGroups")
            or scope.get("filters")!={"sid":str(sid),"operate_type":role,"sponsored_type":"sp",
                                     "log_source":"all"}):
        return {}
    n=empty=0
    for p in pages:
        if p.extracted or p.path!=("data",) or p.meta.get("endpoint_id")!=1:
            return {}
        for row in p.data:
            note=row.get("change_type") is None
            blank=BLANK in blockers and any(isinstance(x.get("value"),str) and not x["value"].strip()
                                            for x in row.get("operate_after") or [])
            if not (note or blank):
                continue
            if (row.get("operate_type")!=role or note and not is_note(row)
                    or blank and not (_blank_portfolio(row) or partial_group_bid(row))
                    or str(row["profile_id"])!=profile):
                return {}
            stamp=row.get("operate_time")
            if not isinstance(stamp,str) or not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d",stamp):
                return {}
            try:
                day=datetime.fromisoformat(stamp).date()
            except ValueError:
                return {}
            if not start<=day<=end:
                return {}
            n+=int(note)
            empty+=int(blank)
    if bool(n)!=(BLOCKER in blockers) or bool(empty)!=(BLANK in blockers):
        return {}
    return {key:value for key,value in ((FLAG,n),(PORTFOLIO if role=="campaigns" else GROUP_BID,empty)) if value}
