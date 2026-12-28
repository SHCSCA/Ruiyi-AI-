"""Read-only sizing of the three independent historical reports.

Inside v6_read.snapshot(db), call audit(db,current(db),bound(db)).
Only a measurement from the actual PostgreSQL data volume is a disk input.
This module does not acquire a writer lock, collect, seal or alter a limit.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta

import v6_annual_coverage as coverage
import v6_annual_sources as sources
import v6_history_footprint as footprint
import v6_history_worker as worker
from v6_metrics import PT
from v6_release import require


_FEEDS=("sp","brand","terms")
_REPORTS=frozenset(("ready","empty","intraday","partial","pending","invalid","missing",
                    "outside","unavailable","extracted","held_review","held_conflict",
                    "held_incomplete","held_empty"))
_ORIGINALS=frozenset(("recoverable","recoverable_empty","conflict","invalid",
                      "intraday_only","already_sealed_day"))
_DAY=timedelta(days=1)


def _check(test):
    require(test,"invalid_history_forecast")


def _coverage(report,plan,sizes):
    first,last=report["first"],report["last"]
    ctx=plan["ctx"]
    _check(type(first) is date and type(last) is date and (last-first).days==364
           and report["expected"]==365 and report["timezone"]==PT.key
           and ctx["release_id"]==report["release_id"] and ctx["closed_through"]==last
           and report["stage"]==ctx["stage"]=="preview" and report["store_id"]==ctx["store_id"]
           and (sizes["first"],sizes["last"])==(str(first),str(last)))
    stamps=(plan["now"],report["checked_at"],datetime.fromisoformat(sizes["as_of"]))
    _check(all(isinstance(v,datetime) and v.utcoffset() is not None for v in stamps))
    today=stamps[0].astimezone(PT).date()
    _check(last<today and all(v.astimezone(PT).date()==today for v in stamps))
    days=[last-i*_DAY for i in range(365)]
    groups=report["feeds"]
    _check(len(groups)==4 and {g["key"] for g in groups}=={"product",*_FEEDS})
    states={}
    for g in groups:
        _check([r["day"] for r in g["days"]]==days and all(r["state"] in _REPORTS for r in g["days"]))
        states[g["key"]]={r["day"]:r["state"] for r in g["days"]}
    return states,today


def _original_days(unsealed,calendar):
    evidence={}
    for status,summary in unsealed.items():
        _check(status in _ORIGINALS and summary["days"]==len(summary["dates"])
               and type(summary["rows"]) is int and summary["rows"]>=0)
        for value in summary["dates"]:
            d=date.fromisoformat(value)
            _check(d in calendar and d not in evidence)
            evidence[d]=status
    return evidence


def _projection_cost(reusable,unsealed,sizes):
    if not reusable:
        return 0
    group=unsealed["recoverable"]
    # The existing inventory reports only the combined row count. When
    # some of those originals are held we cannot attribute the remaining rows.
    if group["days"]!=reusable or group["rows"]<reusable:
        return None
    total=0
    for name,weight in (("term_batch",reusable),("term_item",group["rows"])):
        stats=sizes["relations"][name]
        population,amount=stats["population"],stats["total_bytes"]
        if not population or not amount:
            return None
        total+=(weight*amount+population-1)//population
    return total


def _candidates(plan,feed):
    result={}
    for kind in ("pending","blocked","unknown","expired"):
        for day,key in plan[kind]:
            if key==feed:
                _check(day not in result)
                result[day]=kind
    # Worker.delayed contains times, not keys. A stale retry entry may have
    # since acquired a real batch, so only inspect it on an unfilled day.
    for (day,key),entry in plan["log"].items():
        if key==feed and entry["state"]=="retry" and entry["retry_at"]>plan["now"]:
            result.setdefault(day,"delayed")
    return result


def _feed(feed,calendar,today,plan,sizes,originals,unsealed):
    queued=_candidates(plan,feed)
    _check(queued.keys()<=calendar.keys())
    classes=Counter()
    unknown_demand=0
    for day,state in calendar.items():
        task=queued.get(day)
        age=(today-day).days
        if state in ("ready","empty"):
            bucket="verified"
        elif state=="outside":
            bucket="outside"
        elif task=="unknown":
            bucket="unresolved"
        elif task=="blocked" or state.startswith("held_") and task!="pending":
            bucket="held"
        elif age>365 or task=="expired":
            bucket="expired"
        elif age<3:
            bucket="rolling"
        elif state=="unavailable" and task in ("pending","delayed"):
            # A timed-out inventory is not proof that the worker's queue
            # will write nothing, or that every queued day needs new pages.
            bucket="unresolved"
            unknown_demand+=1
        elif state not in ("missing","held_review") or task not in ("pending","delayed"):
            bucket="unresolved"
        elif feed=="terms" and day in originals:
            bucket={"recoverable":"reuse","recoverable_empty":"empty_original"}.get(originals[day],"unresolved")
        else:
            bucket="new"
        classes[bucket]+=1
    _check(sum(classes.values())==365)
    sample=[]
    for row in sizes["feeds"][feed]["days"]:
        d=date.fromisoformat(row["day"])
        _check(d in calendar)
        if row["state"]=="counted" and calendar[d]=="ready":
            value=row["estimated"]["total_bytes"]
            if type(value) is int and value>0:
                sample.append(value)
    sample.sort()
    unit=dict(mean=sum(sample)//len(sample) if sample else None,
              p90=sample[(9*len(sample)-1)//10] if sample else None)
    reuse=_projection_cost(classes["reuse"],unsealed,sizes)
    costs={}
    for mode,amount in unit.items():
        fresh=0 if not classes["new"] else amount*classes["new"] if amount is not None else None
        known=sum(x for x in (fresh,reuse) if x is not None)
        costs[mode]=dict(new_bytes=fresh,known_bytes=known,
                         estimated_bytes=known if fresh is not None and reuse is not None and not unknown_demand else None)
    delayed=sum(task=="delayed" and calendar[d]=="missing" for d,task in queued.items())
    return dict(states=dict(Counter(calendar.values())),verified_days=classes["verified"],
                planned_days=sum(task=="pending" for task in queued.values()),retry_days=delayed,
                new_days=classes["new"],reusable_days=classes["reuse"],empty_original_days=classes["empty_original"],
                held_days=classes["held"],unresolved_days=classes["unresolved"],expired_days=classes["expired"],
                unconfirmed_demand_days=unknown_demand,
                rolling_days=classes["rolling"],outside_days=classes["outside"],sample_days=len(sample),
                mean_bytes=unit["mean"],p90_bytes=unit["p90"],projection_bytes=reuse,scenarios=costs)


def forecast(coverage,plan,footprint,unsealed,*,disk_free_bytes=None):
    """Use same-snapshot module results before public/date serialization."""
    calendars,today=_coverage(coverage,plan,footprint)
    originals=_original_days(unsealed,calendars["terms"])
    used=footprint["database_bytes"]
    gate,reserve=footprint["recovery_limit_bytes"],footprint["disk_reserve_bytes"]
    _check(all(type(v) is int and v>0 for v in (used,gate,reserve))
           and (disk_free_bytes is None or type(disk_free_bytes) is int and disk_free_bytes>=0))
    headroom=gate-used
    disk=None if disk_free_bytes is None else disk_free_bytes-reserve
    capacity=dict(database_bytes=used,recovery_limit_bytes=gate,recovery_remaining_bytes=headroom,
                  report_limit_bytes=footprint["report_limit_bytes"],disk_reserve_bytes=reserve,
                  disk_free_bytes=disk_free_bytes,disk_remaining_bytes=disk)
    feeds={k:_feed(k,calendars[k],today,plan,footprint,originals,unsealed) for k in _FEEDS}
    scenarios={}
    for mode in ("mean","p90"):
        costs=[f["scenarios"][mode] for f in feeds.values()]
        known=sum(s["known_bytes"] for s in costs)
        estimate=known if all(s["estimated_bytes"] is not None for s in costs) else None
        # Equality cannot qualify for a new hosted collector session. Even
        # below both thresholds this is a data-only estimate, not clearance.
        state=("limit_reached" if headroom<=known or disk is not None and disk<=known else
               "unknown" if estimate is None or disk is None else "below_limits")
        scenarios[mode]=dict(known_bytes=known,estimated_bytes=estimate,state=state,
                             database_after_bytes=None if estimate is None else used+estimate,
                             disk_free_after_bytes=None if estimate is None or disk_free_bytes is None
                             else disk_free_bytes-estimate)
    products=Counter(calendars["product"].values())
    return dict(first=str(coverage["first"]),last=str(coverage["last"]),release_id=coverage["release_id"],
                as_of=footprint["as_of"],capacity=capacity,
                product=dict(states=dict(products),verified_days=products["ready"]+products["empty"]),
                feeds=feeds,scenarios=scenarios,
                notes=[
                    "每类按美西业务日分开统计。已核含闭日后确认的空表，未据此推算任何金额。",
                    "仅估三类独立广告日报的可补日，含已排期重试。计划数与日历分类不可相加。",
                    "可复用原件只估新增搜索词投影。样本不足或行数无法拆分时，总估算保留为空。",
                    "采用已补历史日的表空间分摊均值及各来源第 90 百分位，受共享表行宽和空闲页影响。",
                    "未计待复核和滚动日期、额外对照回执、其他采集、日志、WAL、临时文件或备份。",
                    "低于保护线仅指估算部分，不代表全年数据可全部写入。磁盘未实测时无法核实盘上余量。"])


def audit(db,ctx,scope,*,disk_free_bytes=None):
    """Read an existing store-hosted repeatable-read, read-only transaction."""
    last=ctx["closed_through"]
    _check(type(last) is date)
    first=last-364*_DAY
    sizes=footprint.audit(db,ctx,scope,first,last)
    plan=worker.plan(db,first,last,_FEEDS)
    _check(plan["scope"]==scope and plan["ctx"]["release_id"]==ctx["release_id"])
    annual=coverage.annual(db,ctx)
    unsealed=sources._unsealed_terms(db,scope,first,last)
    return forecast(annual,plan,sizes,unsealed,disk_free_bytes=disk_free_bytes)
