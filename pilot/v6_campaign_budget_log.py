"""Release-pinned SP campaign budget operations after whole-campaign authorization.

A budget operation is a recorded field pair, never an execution-success claim.
The caller owns the read transaction and the product/day authorization proof.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
from itertools import groupby
import re

import v6_focus as focus
import v6_native_operations as native
from v6_metrics import PT, InvalidEvidence
from v6_release import require


_BAD=(InvalidEvidence, ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, RecursionError)


def _blank(status):
    return dict(status=status,received_at=None,events=[])


def _invalid(exc):
    return _blank("ambiguous" if str(exc)=="ambiguous_pacific_time" else "unverified")


def _operation(scope,campaign,entry):
    day,role,at,_,oid,_,_,_,raw,_=entry
    native._check(role=="campaigns" and oid==campaign and at.astimezone(PT).date()==day
                  and raw.get("ad_group_id") in (None,"") and raw.get("operate_type")=="campaigns"
                  and str(raw.get("profileId",scope[2]))==scope[2])
    # Creation, archive and IN_BUDGET are not budget edits. _originals
    # independently replayed the raw pair sequence against the projection.
    if raw.get("change_type")!="update":
        return None
    counts=[sum(x.get("code")=="BUDGET_AMOUNT" for x in raw[key])
            for key in ("operate_before","operate_after")]
    if not any(counts):
        return None
    native._check(counts==[1,1])
    primary,detail=native._event(scope,campaign,None,True,entry)
    # An entirely unchanged log has no projected BUDGET_CHANGE. Its paired
    # original fields are still evidence. A multi-field update can have both
    # a primary amount and a detail record, but must appear only once here.
    if detail is not None:
        pair,=[x for x in detail["fields"] if x["label"]=="每日预算"]
    else:
        native._check(primary and primary["kind"]=="budget")
        pair=primary
    old,new=pair["before"],pair["after"]
    native._check(all(isinstance(v,str) and native._MONEY.fullmatch(v) for v in (old,new)))
    origin={"TimingTactics":"schedule","WebPage":"manual"}.get(raw["function_name"],"other")
    return dict(at=at.astimezone(PT).isoformat(timespec="seconds"),origin=origin,
                before=old,after=new,changed=Decimal(old)!=Decimal(new))


def _state_change(scope,campaign,entry):
    """Only pair an explicit campaign toggle. The budget ledger proves neither state."""
    raw=entry[8]
    if raw.get("change_type")!="update":
        return None
    # _operation already checked role, campaign, profile, group and date.
    for key in ("operate_before","operate_after"):
        if sum(x.get("code")=="STATUS" for x in raw[key])!=1:
            return None
    _,detail=native._event(scope,campaign,None,True,entry)
    if not detail:
        return None
    fields=[x for x in detail["fields"] if x["label"]=="状态"]
    if len(fields)!=1:
        return None
    old,new=(fields[0].get(k) for k in ("before","after"))
    if not (isinstance(old,str) and isinstance(new,str) and {old.lower(),new.lower()}=={"enabled","paused"}):
        return None
    return dict(at=entry[2].astimezone(PT).isoformat(timespec="seconds"),
                origin={"TimingTactics":"schedule","WebPage":"manual"}.get(raw["function_name"],"other"),
                before=old.lower(),after=new.lower())


def _span(db,ctx,scope,campaign,dates,*,include_states=False):
    withheld=[]
    pending=set()
    calendar,chosen=native._calendar(db,ctx,scope,dates[0],dates[-1],
        authorized_campaign=campaign,withheld_days=withheld,campaign_only=True,needs_close=pending)
    report={d:_blank("ambiguous" if str(d) in withheld else "needs_close" if d in pending else "missing")
            for d in dates}
    for row in calendar:
        day=date.fromisoformat(row["day"])
        native._check(day in report and report[day]["status"]=="missing")
        report[day]=dict(status="empty" if row["empty"] else "received",
                         received_at=row["received_at"].astimezone(PT).isoformat(timespec="seconds"),events=[])
    # A NULL group matches no group branches. The only selected shard is
    # campaigns. No repeated reads for neighboring days in the same span.
    ordered=[]
    states=[]
    for entry in native._originals(db,scope,chosen,campaign,None,True):
        day=entry[0]
        native._check(day in report and report[day]["status"]=="received")
        event=_operation(scope,campaign,entry)
        if event is not None:
            ordered.append((entry[2].astimezone(timezone.utc),day,event))
        if include_states:
            change=_state_change(scope,campaign,entry)
            if change is not None:
                states.append((entry[2].astimezone(timezone.utc),day,change))
    for _,day,event in sorted(ordered,key=lambda e:e[0]):
        items=report[day]["events"]
        if items and items[-1]["at"]==event["at"]:
            # No reliable secondary order can be expressed at second precision.
            report[day]=_blank("ambiguous")
        elif report[day]["status"]=="received":
            items.append(event)
    for _,day,change in sorted(states,key=lambda e:e[0]):
        if report[day]["status"]=="received":
            report[day].setdefault("state_events",[]).append(change)
    return report


def read(db,ctx,scope,campaign_id,authorized_days,*,include_states=False):
    """Return only proved dates; never select receipts across an authorization hole."""
    require(focus.independent() and ctx.get("release_kind")=="focus" and ctx.get("stage")=="preview"
            and type(ctx.get("release_id")) is int and focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE
            and isinstance(ctx.get("published"),datetime) and ctx["published"].utcoffset() is not None
            and isinstance(scope,tuple) and len(scope)==3 and isinstance(scope[0],str)
            and scope[0].lower()==native.STORE and type(scope[1]) is int and scope[1]>0
            and type(scope[2]) is str and re.fullmatch(native.ads.ID,scope[2])
            and scope[:2]==(ctx["store_id"],ctx["sid"]) and ctx["scope_id"]==focus.data_scope(ctx["sid"])
            and type(campaign_id) is str and re.fullmatch(native.ads.ID,campaign_id)
            and scope[2]!=campaign_id and isinstance(authorized_days,(set,frozenset)) and len(authorized_days)<=7
            and all(type(d) is date and ctx["first"]<=d<=ctx["last"] for d in authorized_days)
            and scope==native.bound(db),"invalid_campaign_budget_scope")
    result={}
    for _,run in groupby(enumerate(sorted(authorized_days)),lambda r:r[1].toordinal()-r[0]):
        dates=[d for _,d in run]
        try:
            result.update(_span(db,ctx,scope,campaign_id,dates,include_states=include_states))
        except _BAD as exc:
            # Isolate a bad original without exposing it or losing good days.
            # No external fetch, no older receipt substitution.
            if len(dates)==1:
                result[dates[0]]=_invalid(exc)
                continue
            for day in dates:
                try:
                    result.update(_span(db,ctx,scope,campaign_id,[day],include_states=include_states))
                except _BAD as individual:
                    result[day]=_invalid(individual)
    return result
