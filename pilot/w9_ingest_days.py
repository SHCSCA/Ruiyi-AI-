"""Preserve native campaign grain and the independently attributed SD product grain."""
from collections import defaultdict
from decimal import Decimal

from v6_release import require
from w9_ingest_catalog import BRANDS, identity, money

WINDOWS=(1,7,14,30)


def count(value):
    n=money(value)
    require(n is None or n==n.to_integral_value() and n<2**63,"invalid_ad_count")
    return None if n is None else int(n)


def metric(raw,brand):
    impr,clicks,spend=count(raw["impressions"]),count(raw["clicks"]),money(raw["cost"])
    require(None not in (impr,clicks,spend),"missing_ad_metric")
    def window(key,convert):
        if brand:
            # The single native brand figure occupies the brand comparison slot only.
            return [None,None,convert(raw.get(key)),None]
        return [convert(raw.get(f"{key}_{n}d")) for n in WINDOWS]
    return dict(impressions=impr,clicks=clicks,spend=spend,
                orders=window("orders",count),sales=window("sales",money))


def _fold(rows):
    def total(key,n):
        values=[r[key][n] for r in rows]
        return None if None in values else sum(values)
    amount={k:sum(r[k] for r in rows) for k in ("impressions","clicks","spend")}
    return dict(amount,**{k:[total(k,n) for n in range(4)] for k in ("orders","sales")})


def normalize(receipt,directory,mapping,control=None):
    endpoint,day=receipt.endpoint,str(receipt.day)
    native={3:"SP",11:"SB",21:"SD"}[endpoint]
    summaries={k:Decimal(0) for k in mapping} if endpoint==3 else {}
    seen=set()
    facts=defaultdict(list)
    complete=True
    for raw in receipt.rows:
        require(raw["report_date"]==day,"unexpected_ad_date")
        cid=identity(raw["campaign_id"])
        key=cid
        gid=child=None
        if endpoint==21:
            gid,child=identity(raw["ad_group_id"]),raw["asin"]
            key=cid,gid,identity(raw["ad_id"])
        require(key not in seen,"duplicate_ad_metric")
        seen.add(key)
        if endpoint==3:
            pid=directory.sp_portfolios.get(cid)
            if pid is not None:
                # The complete portfolio includes mixed campaigns. Only its total is emitted.
                cost=money(raw["cost"])
                require(cost is not None,"missing_portfolio_cost")
                summaries[pid]+=cost
            elif cid not in directory.sp_portfolios and money(raw["cost"])!=0:
                complete=False
        if cid in directory.blocked.get(native,()):
            complete=False
        item=directory.campaigns.get(cid)
        if not item:
            continue
        kind=item["ad_type"]
        require(kind==native or native=="SB" and kind in BRANDS,"conflicting_ad_channel")
        if endpoint==21:
            if directory.sd.get(key)!=child or child not in item["asins"]:
                complete=False
                continue
        facts[kind,cid,gid,child].append(metric(raw,endpoint==11))
    result=[dict(day=day,ad_type=kind,campaign_id=cid,group_id=gid,child_asin=child,**_fold(observed))
            for (kind,cid,gid,child),observed in sorted(facts.items())]
    if endpoint==21 and control is not None:
        _compare_sd(control,receipt,directory)
    portfolios=[dict(day=day,portfolio_id=k,spend=v) for k,v in sorted(summaries.items())]
    return result,portfolios,complete


def _compare_sd(control,receipt,directory):
    require(control.endpoint==19 and control.day==receipt.day,"invalid_sd_control")
    fields=("impressions","clicks","cost")
    def aggregate(rows):
        amounts=defaultdict(lambda:[Decimal(0)]*3)
        for raw in rows:
            cid=identity(raw["campaign_id"])
            if directory.campaigns.get(cid,{}).get("ad_type")!="SD":
                continue
            for n,k in enumerate(fields):
                v=money(raw[k])
                require(v is not None,"missing_sd_control")
                amounts[cid][n]+=v
        return amounts
    expected,actual=aggregate(control.rows),aggregate(receipt.rows)
    require(all(expected[c]==actual[c] for c in set(expected)|set(actual)),"sd_control_difference")
