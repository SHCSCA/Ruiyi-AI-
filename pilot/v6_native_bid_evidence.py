"""Compare two source observations without merging events or inferring execution.

The caller has already replayed each raw SP entry against every projected
change in one authorized group. Operate on this single read only. Never
look up an opposite source outside the granted dates.
"""
from datetime import timezone
from decimal import Decimal

from v6_metrics import PT


_ROLES={"keywords":"keyword","targets":"product_target"}
_SOURCES={"WebPage":"网页操作","history":"历史记录"}


def _amounts(row,raw,changes,source):
    """Before=unavailable is not sufficient: distinguish literal empty sentinels
    from absent fields, obscured values and group defaults using the original.
    """
    if (not row or row.get("kind")!="bid" or row.get("source_change")!="update"
            or row["action_types"]!=["BID_CHANGE"] or source not in _SOURCES
            or row["source"]!=_SOURCES[source] or row["before_basis"] is not None
            or row["after_basis"] is not None or row["after"] is None
            or len(changes)!=1 or changes[0].get("field_changed")!="BID_AMOUNT"):
        return None
    for side in ("before","after"):
        fields=raw.get("operate_"+side)
        if (not isinstance(fields,list) or len(fields)!=1 or fields[0].get("code")!="BID_AMOUNT"
                or "value" not in fields[0]):
            return None
    if raw["operate_after"][0]["value"]!=row["after"]:
        return None
    old=raw["operate_before"][0]["value"]
    if row["before"] is None:
        if old!=("" if source=="WebPage" else "null"):
            return None
        return None,Decimal(row["after"])
    if old!=row["before"] or Decimal(old)==Decimal(row["after"]):
        return None
    return Decimal(old),Decimal(row["after"])


def observe(index,original,published):
    """Keep ambiguous neighbours as blockers, including multi-field bids."""
    day,role,at,_,oid,_,_,key,raw,changes=original
    if role not in _ROLES or raw.get("change_type")!="update":
        return
    if not any(f.get("code")=="BID_AMOUNT" for side in ("operate_before","operate_after")
               for f in raw.get(side) or ()):
        return
    amount,detail=published
    event=amount or detail
    if (not event or event["object_type"]!=_ROLES[role] or not event["group_id"]
            or event["object_id"]!=oid or event["event_id"]!=key
            or at.astimezone(PT).date()!=day):
        return
    subject=(day,event["campaign_id"],event["group_id"],role,oid)
    source=raw.get("function_name")
    values=None if at.microsecond else _amounts(amount,raw,changes,source)
    if values is not None:
        # As in v6_log_pairs, a changed object label or a different kind of
        # field update disqualifies an otherwise close match.
        values=(*values,raw.get("object_name"),changes[0].get("context_note"))
    index.setdefault(subject,[]).append((at.astimezone(timezone.utc),source,key,values))


def compare(index):
    """Only an isolated pair of adjacent rows may be offered for inspection.

    Two seconds is the observed review window, not a provider guarantee.
    A cluster of three or more adjacent events cannot be split reliably.
    """
    links=[]
    for observations in index.values():
        ordered=sorted(observations,key=lambda item:item[0])
        for i in range(len(ordered)-1):
            earlier,source,web,values=ordered[i]
            later,other,history,check=ordered[i+1]
            gap=(later-earlier).total_seconds()
            if (source!="WebPage" or other!="history" or gap not in (1,2) or web==history
                    or values is None or values!=check
                    or i and (earlier-ordered[i-1][0]).total_seconds()<=2
                    or i+2<len(ordered) and (ordered[i+2][0]-later).total_seconds()<=2):
                continue
            links.append((later,dict(web_id=web,history_id=history,gap_seconds=int(gap),
                                     before_state="missing" if values[0] is None else "matched")))
    return [v for _,v in sorted(links,key=lambda p:(p[0],p[1]["history_id"]),reverse=True)]
