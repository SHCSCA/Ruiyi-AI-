"""Read-only day-by-day OpenAPI receipt inventory at the selected publication.

Captured and empty describe observed report scopes, not hourly completeness,
ASIN coverage or spend. Snapshots, independent MCP reports and current campaign
rosters are deliberately not used to infer historical daily availability.
"""
from collections import defaultdict
from datetime import date, datetime, timezone

from lx_collect_routes import PATHS
import v6_ad_archive as archive
import v6_ad_hours as hours
import v6_ad_routes as ads
from v6_annual_sources import _grade
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_metrics import PT, bounds
from v6_release import days, require
from v6_store import canonical


# #17 identifies brand creatives. A purchased ASIN and an advertised ASIN can
# differ, and SD matched targets (#24) are not customer search terms.
_DAILY = {
    "SP": {1:"操作日志", 3:"活动日报", 4:"广告位日报", 5:"广告组日报",
           6:"推广商品日报", 7:"关键词日报", 8:"商品定位日报", 9:"已购买商品日报", 10:"用户搜索词日报"},
    "SB": {1:"操作日志", 11:"活动日报", 12:"广告位日报", 13:"广告组日报",
           14:"投放日报", 15:"用户搜索词日报", 16:"已购买商品日报", 17:"广告创意日报"},
    "SD": {1:"操作日志", 19:"活动日报", 20:"广告组日报", 21:"推广商品日报",
           22:"商品定位日报", 23:"已购买商品日报", 24:"匹配目标日报"},
}
_HOURLY = {"SP":{26:"广告位",27:"广告组",29:"投放"}, "SB":{}, "SD":{34:"活动"}}
_PROJECTED = (1,4,6,10)
_READ_ONLY = """SELECT current_setting('transaction_read_only')='on' AND
                        current_setting('transaction_isolation')='repeatable read'"""
# A nonempty range capture alone cannot prove which dates actually had
# log rows. Inspect only the chosen day, object level, scope and batch. Do not
# count projected fields as distinct business operations.
_LOG_DAYS = """
WITH picked AS (
    SELECT * FROM jsonb_to_recordset(%s::jsonb) p(bid text,scope text,day date,kind text)
)
SELECT DISTINCT p.bid,p.day,p.kind
FROM picked p JOIN v6.dwd_ad_operation_timeline d
  ON d.batch_id=p.bid AND d.scope_id=p.scope AND d.event_date_pst=p.day AND d.object_type=p.kind
WHERE d.store_id=%s AND d.sid=%s AND d.profile_id=%s AND d.ad_type='SP'
  AND d.event_date_pst BETWEEN %s AND %s
"""


def _combine(states):
    """All required roles must be proven before calling the day captured."""
    if states<=ads.OK:
        return "captured" if "captured" in states else "empty"
    if states=={"missing"}:
        return "missing"
    for state in ("conflict","unprojected","extracted_only","intraday_only"):
        if state in states:
            return state
    return "partial"


def _roles(endpoint):
    if endpoint==1:
        return ads.VARIANTS[ads.LOG]
    if endpoint in (10,15):
        return ("keyword","target")
    return ("",)


def _log_days(db,scope,refs,first,last):
    selected=[dict(bid=r.batch_id,scope=r.scope_id,day=str(r.day),kind=ads.LEVELS[r.variant])
              for r in refs if r.endpoint==ads.LOG and r.state=="captured"]
    if not selected:
        return set()
    return set(db.execute(_LOG_DAYS,(canonical(selected),*scope,first,last)))


def _daily(db,ctx,scope,channel,first,last):
    profile=scope[2]
    projected=_PROJECTED if channel=="SP" else ()
    refs=[]
    if projected:
        refs.extend(ads.select_batches(db,ctx,first,last,profile,[PATHS[i] for i in projected]).values())
    ids=[i for i in _DAILY[channel] if i not in projected]
    q=ads.Scope(first,last,profile,store_id=scope[0],release_id=ctx["release_id"],ad_type=channel)
    refs.extend(archive.daily(db,ctx,q,ids))
    slots=defaultdict(dict)
    observed=_log_days(db,scope,refs,first,last) if channel=="SP" else set()
    identities={}
    for r in refs:
        endpoint=archive.ID.get(r.endpoint)
        require(endpoint in _DAILY[channel] and first<=r.day<=last and
                r.variant in _roles(endpoint),"outside_annual_ad_scope")
        key=(endpoint,r.day)
        require(r.variant not in slots[key],"duplicate_annual_ad_slot")
        grade=_grade(r)
        if (channel=="SP" and endpoint==1 and r.variant=="campaigns" and
                r.state=="unprojected" and r.reason=="ambiguous_pacific_time"):
            grade="partial"
        if r.state in ads.OK or r.state=="intraday_only":
            require(r.batch_id and r.scope_id and r.received_at and r.first_received_at and
                    r.first_received_at<=r.received_at<=ctx["published"] and
                    type(r.rows) is int and r.rows>=0 and
                    (r.state=="intraday_only" or (r.state=="empty")== (r.rows==0)),
                    "invalid_annual_ad_receipt")
            # A multi-day SP operation batch can legitimately recur on
            # several dates. Daily endpoints and log variants cannot.
            signature=(endpoint,r.variant,r.scope_id,r.received_at,r.first_received_at,r.rows,
                       None if channel=="SP" and endpoint==1 else r.day)
            require(identities.setdefault(r.batch_id,signature)==signature,"ambiguous_annual_ad_receipt")
            if (r.first_received_at.astimezone(PT).date()!=r.received_at.astimezone(PT).date()
                    or r.first_received_at<bounds(r.day)[0]):
                grade="conflict"
            elif (channel=="SP" and endpoint==1 and grade=="captured"
                  and (r.batch_id,r.day,ads.LEVELS[r.variant]) not in observed):
                grade="partial"
        slots[key][r.variant]=grade
    result={}
    for endpoint in _DAILY[channel]:
        for day in days(first,last):
            roles=slots[endpoint,day]
            require(set(roles)==set(_roles(endpoint)),"missing_annual_ad_slot")
            result[endpoint,day]=_combine(set(roles.values()))
    return result


def _hours(db,ctx,profile,endpoint,first,last):
    # The validated request manifest names specific campaigns. A receipt for
    # one such request says nothing about other campaigns or unobserved hours.
    headers=hours._headers(db,ctx,endpoint,first,last,profile=profile)
    by_day=defaultdict(set)
    batches={}
    for (day,account,campaign),ref in headers.items():
        require(first<=day<=last and account==profile and ref["day"]==str(day) and
                ref["endpoint_id"]==endpoint and campaign in ref["request_ids"] and
                ref["state"] in (*ads.OK,"intraday_only","conflict"),"invalid_annual_hour_scope")
        require(batches.setdefault(ref["batch_id"],day)==day,"ambiguous_annual_hour_receipt")
        state=ref["state"]
        stamp=datetime.fromisoformat(ref["received_at"])
        if stamp.utcoffset() is None or stamp>ctx["published"] or stamp<bounds(day)[0]:
            state="conflict"
        elif state in ads.OK and stamp<bounds(day)[1]:
            state="intraday_only"
        by_day[day].add(state)
    return {day:_combine(states) for day,states in by_day.items()}


def calendar(db,ctx,scope,first,last,now):
    """Return only labels and states. Use current() and bound() in one v6_read.snapshot."""
    require(type(first) is date and type(last) is date and 0<=(last-first).days<365 and
            isinstance(now,datetime) and now.utcoffset() is not None,"invalid_annual_range")
    require(ctx["stage"]=="preview" and ctx["store_id"].lower()==STORE and
            scope[:2]==(ctx["store_id"],ctx["sid"]) and scope==bound(db),"store_not_authorized")
    require(db.execute(_READ_ONLY).fetchone()==(True,),"annual_read_snapshot_required")
    cutoff=ctx["published"]
    require(isinstance(cutoff,datetime) and cutoff.utcoffset() is not None and
            cutoff.astimezone(timezone.utc)<=now.astimezone(timezone.utc) and
            ctx["first"]<=ctx["last"] and type(ctx["release_id"]) is int and ctx["release_id"]>0,
            "invalid_annual_publication")
    closed=ctx["closed_through"]
    require(closed is None or ctx["first"]<=closed<=ctx["last"] and
            closed<cutoff.astimezone(PT).date(),"invalid_annual_closure")
    dates=days(first,last)[::-1]
    active=[d for d in dates if closed and ctx["first"]<=d<=closed]
    inside=set(active)
    feeds=[]
    for channel,names in _DAILY.items():
        results={}
        if active:
            lo,hi=active[-1],active[0]
            results=_daily(db,ctx,scope,channel,lo,hi)
            for endpoint in _HOURLY[channel]:
                for day,state in _hours(db,ctx,scope[2],endpoint,lo,hi).items():
                    results[endpoint,day]=state
        labels={**names,**{i:name+"小时回包（按活动）" for i,name in _HOURLY[channel].items()}}
        for endpoint,label in labels.items():
            feeds.append(dict(key=f"{channel.lower()}_{endpoint}",label=f"{channel} {label}",
                              endpoint_id=endpoint,channel=channel,
                              days=[dict(day=d,state=results.get((endpoint,d),"missing") if d in inside else "outside")
                                    for d in dates]))
    return dict(day_count=len(dates),feeds=feeds)
