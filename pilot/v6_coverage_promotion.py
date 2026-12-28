"""Daily SP evidence for an authorized product, on the caller's PG snapshot.

Reuse the product report selectors and per-child checks. An account receipt
never closes gaps for a child with no matching row, and an exact child query
says nothing about its siblings or the ownership of an advertising group.
"""
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import get_args

import v6_focus as focus
import v6_mcp_product_routes as sp
from v6_data_routes import Category
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_metrics import PT, InvalidEvidence
from v6_native_product import _native as _native  # compatibility for callers of the prior selector
from v6_group_sources import enabled
from v6_product_channels import _family
from v6_release import days, require


def _check(ok):
    require(ok, "invalid_product_promotion_coverage")


def _previous(db,ctx,scope,day,cap,members):
    """Previous verified SP snapshot only. Never select by matching monetary amounts."""
    if not cap.get("openapi") or day!=ctx["last"]:
        return None
    before=cap["first_seen"]-timedelta(microseconds=1)
    if before.astimezone(PT).date()!=day:
        return None
    from v6_native_product import build
    try:
        selected,_,_=build(db,ctx,scope,[day],{k:p for k,p in members.items() if k[0]==day},as_of=before)
    except InvalidEvidence:
        # An older snapshot can never supply the current value.
        return None
    prev=selected.get(day)
    if (prev and prev["capture_id"]!=cap["capture_id"] and prev["last_seen"]<=before
            and prev["report_scope"]==cap["report_scope"] and prev["report_contract"]==cap["report_contract"]
            and int(prev["last_seen"].timestamp())<int(cap["last_seen"].timestamp())):
        return prev
    return None


def _changes(day,members,prices,costs,cap,prior):
    result=[]
    with localcontext() as context:
        context.prec=90
        for key in sorted(k for k in members if k[0]==day):
            child=key[1]
            product=prices[key][2]
            rows=costs.get(key)
            if product is None or not rows or any(r[-1] is None for r in rows):
                continue
            total=sum((r[-1] for r in rows),Decimal(0))
            if total==product:
                continue
            record=dict(child_asin=child,product_cost=product,report_cost=total,difference=product-total)
            current=cap.get("activity",{}).get(child)
            previous=prior["activity"].get(child) if prior else None
            if previous and current and current.keys()==previous.keys():
                _check(total==sum(x[1] for x in current.values()))
                changed={k[:2] for k in current if current[k]!=previous[k]}
                record["previous"]=dict(received_at=prior["last_seen"],cost=sum(x[1] for x in previous.values()),
                    clicks=sum(x[0] for x in previous.values()),current_clicks=sum(x[0] for x in current.values()),
                    changed_groups=len(changed))
            result.append(record)
    return result


def daily(db, ctx, scope, dates, options, *, through):
    """Return counts and Decimal subtotals only, never advertising identifiers."""
    dates = list(dates)
    _check(enabled(ctx)
           and ctx["store_id"].lower() == STORE and ctx["scope_id"] == focus.data_scope(ctx["sid"])
           and focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE
           and 1 <= len(dates) <= 365 and all(type(d) is date for d in dates)
           and ctx["first"] <= dates[0] <= dates[-1] <= ctx["last"] and dates == days(dates[0], dates[-1])
           and isinstance(through, datetime) and through.utcoffset() == timedelta(0)
           and ctx["published"] <= through)
    parent, children = _family(options.parent_asin, options.child_asin)
    _check(options.ad_type == "SP" and not options.unassigned and options.category in get_args(Category)
           and options.campaign_id is None and options.ad_group_id is None
           and options.store_id in (None, ctx["store_id"]) and options.release_id in (None, ctx["release_id"])
           and scope == (ctx["store_id"], ctx["sid"], options.profile_id) and scope == bound(db))
    profile = scope[2]
    first, last = dates[0], dates[-1]
    members, prices = sp._members(db, ctx, options, first, last)
    _check(members.keys() == prices.keys() and len(members) == len(children) * len(dates)
           and len({ctx["batches"][d] for d in dates}) == len(dates))
    for (day, child), owner in members.items():
        batch, at, _ = prices[day, child]
        _check(first <= day <= last and owner == parent and child in children
               and batch == ctx["batches"][day] and at <= ctx["published"]
               and (at.astimezone(PT).date() == day if day == ctx["last"] else at.astimezone(PT).date() > day))

    selected, facts, costs = sp._product_reports(db, ctx, scope, dates, members)
    if len(selected) < len(dates):
        selected = sp._include_targeted(db, ctx, profile, selected, members, prices, facts, costs, through=through)
    _check(selected.keys() <= set(dates) and all(v["last_seen"] <= through for v in selected.values()))
    counts = Counter(row[0] for row in facts)
    subsets = {}
    checks = sp._spend_checks(dates, selected, prices, costs, subsets=subsets)
    missing = Counter()
    for key, (_, _, amount) in prices.items():
        lines = costs.get(key)
        if amount is not None and amount > 0 and (not lines or any(line[-1] is None for line in lines)):
            missing[key[0]] += 1

    result = {}
    for card in sp._calendar(dates, selected, counts, ctx["published"]):
        day = card["day"]
        check = checks[day]
        compared = check["compared_children"]
        # When just some children are comparable, the full product amount
        # must not be subtracted from or compared with a report subtotal.
        common = subsets[day] if compared and compared < check["children"] else check
        cap = selected.get(day)
        result[day] = dict(
            source=None if not cap else "openapi" if cap.get("openapi") else "targeted" if cap.get("targeted_children") else "account",
            received_at=card["received_at"], status=card["status"], rows=card["source_rows"],
            children=check["children"], compared=compared, different=check["different_children"],
            positive_missing=missing[day], product_cost=check["product_cost"],
            comparable_cost=common["product_cost"] if compared else None,
            report_cost=common["report_cost"] if compared else None)
        if check["different_children"]:
            previous=_previous(db,ctx,scope,day,cap,members)
            changes=_changes(day,members,prices,costs,cap,previous)
            _check(len(changes)==check["different_children"])
            result[day]["changes"]=changes
    return result
