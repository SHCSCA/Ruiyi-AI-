"""Prove ownership on the entire configuration roster before exposing any labels."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re

import v6_focus as focus
from v6_metrics import decimal
from v6_release import require
from w4_ads_common import ID, safe

BRANDS=("SB","SBV")
CHANNELS=("SP",*BRANDS,"SD")
STATES={"ENABLED","PAUSED","ARCHIVED"}
OWNER={a:p for p in focus.PARENTS for a in focus.members(p)}


def identity(value):
    require(type(value) in (str,int) and ID.fullmatch(str(value)),"invalid_ad_id")
    return str(value)


def portfolio_scope(mapping):
    require(isinstance(mapping,dict) and len(mapping)==len(focus.PARENTS)==4
            and set(mapping.values())==focus.PARENTS and len(OWNER)==28,
            "invalid_portfolio_scope")
    approved={identity(pid):parent for pid,parent in mapping.items()}
    require(len(approved)==4,"duplicate_portfolio")
    return approved


def status(row):
    state=str(row.get("state","")).upper()
    require(state in STATES,"unverified_ad_state")
    return state


def money(value):
    if value is None or value=="":
        return None
    amount=decimal(value,"amount")
    require(0<=amount<Decimal("1e20") and amount.as_tuple().exponent>=-18,"invalid_ad_amount")
    return amount


def classify_creative(value):
    if not isinstance(value,str):
        return None
    code=value.strip().upper().replace("_","")
    if code in ("VIDEO","BRANDVIDEO","SBV"):
        return "SBV"
    if code in ("PRODUCTCOLLECTION","MANUALCOLLECTION","STORESPOTLIGHT"):
        return "SB"
    return None


def brand_kind(campaign,creatives):
    labels={classify_creative(item.get("creative_type")) for item in creatives}
    if labels=={"SBV"}:
        return "SBV"
    if labels=={"SB"}:
        return "SB"
    # #11 reports a single brand campaign. Mixed or unknown creatives never imply a video split.
    return classify_creative(campaign.get("creative_type")) or "SB"


def method(row,targets):
    raw=str(row.get("targeting_type","")).upper()
    if raw=="AUTO":
        return "AUTO"
    if raw=="MANUAL":
        return {frozenset({51}):"MANUAL_KW",frozenset({52}):"MANUAL_ASIN"}.get(frozenset(targets),"MANUAL")
    return None


def index(rows,key):
    result={}
    for raw in rows:
        ident=identity(raw[key])
        require(ident not in result,"duplicate_ad_identity")
        result[ident]=raw
    return result


@dataclass(repr=False)
class Directory:
    campaigns: dict
    sd: dict
    blocked: dict
    sp_portfolios: dict


def _members(rows,kind):
    groups=defaultdict(set)
    for raw in rows:
        group=identity(raw["ad_group_id"])
        items=raw.get("asin")
        if kind=="SB":
            require(isinstance(items,list),"invalid_brand_products")
        else:
            items=[items]
        require(all(isinstance(a,str) and re.fullmatch("[A-Z0-9]{10}",a) for a in items),
                "invalid_promoted_product")
        groups[group].update(items)
    return groups


def build(settings,mapping,profile,methods=None,*,saved_portfolios=None):
    approved=portfolio_scope(mapping)
    portfolios=saved_portfolios or index(settings[47].rows,"portfolio_id")
    require(approved.keys()<=portfolios.keys(),"unconfirmed_portfolio")
    campaigns,sd={},{}
    blocked=defaultdict(set)
    for channel,head,group,product in (("SP",48,49,50),("SB",54,55,57),("SD",60,61,62)):
        if saved_portfolios and channel!="SP":
            continue
        require(settings[head].day==settings[group].day==settings[product].day,
                "mixed_ad_snapshot_dates")
        groups=defaultdict(dict)
        for gid,r in index(settings[group].rows,"ad_group_id").items():
            groups[identity(r["campaign_id"])][gid]=r
        products=defaultdict(list)
        for item in settings[product].rows:
            products[identity(item["campaign_id"])].append(item)
        for cid,r in index(settings[head].rows,"campaign_id").items():
            raw_pid=r.get("portfolio_id")
            pid=None if raw_pid in (None,"",0,"0") else identity(raw_pid)
            if pid and pid not in approved:
                continue
            items=products.get(cid,[])
            # A retired advert may have lost its ASIN. Never drop just that child
            # and turn the remaining, potentially mixed, campaign into a pilot one.
            if channel!="SB" and any(not isinstance(v.get("asin"),str) or
                                     v["asin"] not in OWNER for v in items):
                continue
            members=_members(items,channel)
            all_items=set().union(*members.values())
            if not pid and not all_items.intersection(OWNER):
                continue
            # An approved portfolio owns an entire brand campaign. Additional pilot families can
            # restrict visibility. No creative ASIN or creative detail is persisted on this path.
            parents={OWNER[a] for a in all_items.intersection(OWNER)}
            if channel=="SB" and pid:
                parents.add(approved[pid])
            else:
                if not all_items<=OWNER.keys():
                    continue
                if (not all_items or not members.keys()<=groups[cid].keys()
                        or pid and approved[pid] not in parents):
                    if pid:
                        blocked[channel].add(cid)
                    continue
            if not parents:
                continue
            kind=brand_kind(r,items) if channel=="SB" else channel
            permitted=parents.union(*(focus.members(p) for p in parents))
            def label(text):
                return safe(text,profile,permitted)
            if kind=="SD":
                for item in items:
                    key=cid,identity(item["ad_group_id"]),identity(item["ad_id"])
                    require(key not in sd,"duplicate_display_product")
                    sd[key]=item["asin"]
            targets=set()
            listed=[]
            if kind not in BRANDS:
                for gid,children in sorted(members.items()):
                    entry=groups[cid][gid]
                    targets.update((methods or {}).get((cid,gid),()))
                    listed.append(dict(group_id=gid,name=label(entry.get("name")),status=status(entry),
                                       default_bid=money(entry.get("default_bid")),asins=sorted(children)))
            budget=r.get("daily_budget") if kind=="SP" else (
                r.get("budget") if str(r.get("budget_type","")).upper()=="DAILY" else None)
            require(cid not in campaigns,"ambiguous_campaign_identity")
            campaigns[cid]=dict(campaign_id=cid,ad_type=kind,parents=sorted(parents),
                asins=[] if kind in BRANDS else sorted(all_items),portfolio_id=pid,
                portfolio_name=label(portfolios[pid].get("name")) if pid else None,
                name=label(r.get("name")),status=status(r),method=method(r,targets) if kind=="SP" else None,
                daily_budget=money(budget),template=None,base_budget=None,observed_day=str(settings[head].day),
                groups=listed)
    # Internal join keys only. The output contains no foreign or mixed campaign identity.
    owners={identity(row["campaign_id"]):str(row["portfolio_id"]) if
            str(row.get("portfolio_id")) in approved else None for row in settings[48].rows}
    return Directory(campaigns,sd,blocked,owners)
