"""Date hints for authorized SP product group rows. Never an authorization token.

The caller owns a repeatable-read product snapshot. Terms and execution routes
still have to prove access for the exact dates when the user opens either one.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import v6_campaigns as campaigns
import v6_focus as focus
from v6_group_archive import _cutoff
import v6_mcp_terms as terms
import v6_product_terms as products
from v6_release import days, require


def _check(ok):
    require(ok,"unverified_group_review")


def _observed(metrics):
    # Configuration, identity-only and all-zero waiting observations are not
    # product activity. Zero spend with positive clicks or impressions is.
    if not isinstance(metrics,dict):
        return False
    return any(type(value) in (int,Decimal) and value>0
               for value in (metrics.get("impressions"),metrics.get("clicks"),metrics.get("cost")))


def _links(db,ctx,profile,dates,options,items,grouped,selected,*,through=None,proof=None):
    _check(focus.independent() and ctx.get("release_kind")=="focus"
           and options.ad_type=="SP" and options.profile_id in (None,profile)
           and options.store_id in (None,ctx["store_id"]) and options.release_id in (None,ctx["release_id"])
           and 1<=len(dates)<=365 and all(type(d) is date for d in dates)
           and ctx["first"]<=dates[0]<=dates[-1]<=ctx["last"]
           and list(dates)==days(dates[0],dates[-1]))
    campaigns.require_focus_product(options.parent_asin,options.child_asin,options.unassigned)
    _check(profile and campaigns._focus_profile(db,ctx,profile)==profile)
    eligible=set(dates)
    observed={}
    for item in items:
        cid,gid=key=item["campaign_id"],item["ad_group_id"]
        _check(campaigns.ID.fullmatch(cid) and campaigns.ID.fullmatch(gid)
               and options.campaign_id in (None,cid) and options.ad_group_id in (None,gid)
               and key not in observed)
        activity=observed[key]=set()
        if item.get("configuration_only"):
            continue
        for day,metrics in grouped.get(key,()):
            _check(day in eligible)
            receipt=selected.get(day)
            if receipt and not receipt.get("pending") and _observed(metrics):
                activity.add(day)
    # Never feed targeted product receipts into the roster selector. Only
    # complete-scope sources can prove that no other product owns this group.
    links,refs,supplemental=products.focus_links(db,ctx,profile,dates,options) if any(observed.values()) else ({},{},{})
    from v6_group_sources import extend
    exact=extend(db,ctx,profile,dates,options,links,refs,supplemental,**_cutoff(through)) if refs else {}
    if proof is not None:
        proof.update(links=links,refs=refs,supplemental=supplemental,group_roster=exact)
    result=[]
    for (cid,gid),activity in observed.items():
        linked=[]
        shared=[]
        for day in sorted(activity):
            proof=links.get((day,cid,gid))
            if not proof:
                continue
            if "targeted_children" in selected[day]:
                # A targeted record can coexist with the native full report.
                # The product-specific request itself proves no exclusivity.
                native=refs.get(day)
                if (day,cid,gid) not in exact and (
                        not native or native.state!="captured" or native.source!="response"):
                    continue
            advertised,choices=proof
            _check(choices and set(choices)<=set(advertised)<=focus.CHILDREN
                   and (not options.child_asin or set(choices)=={options.child_asin})
                   and (not options.parent_asin or set(choices)<=focus.members(options.parent_asin)))
            linked.append(day)
            if len(set(advertised))>1:
                shared.append(str(day))
        result.append((linked,shared))
    return result


def attach(db,ctx,profile,dates,options,items,grouped,selected,*,through=None):
    """Annotate the current page only. Keep failed optional reads out of the main transaction."""
    if not items:
        return items
    for item in items:
        item["review"]=dict(status="unavailable",term_status="unavailable",
                            linked_dates=[],term_dates=[],shared_dates=[])
    try:
        with db.transaction():
            proof={}
            linked=_links(db,ctx,profile,dates,options,items,grouped,selected,proof=proof,**_cutoff(through))
    except Exception:
        # The product evidence is independently verified. Neither a private
        # driver error nor partial eligibility should surface in the report.
        return items

    term_days=set()
    exact_terms=set()
    empty_terms=set()
    term_status="verified"
    if any(active for active,_ in linked):
        try:
            with db.transaction():
                # A verified empty term receipt is reviewable too. Only dates
                # are used; no count or query from another group is exported.
                scope=ctx["store_id"],ctx["sid"],profile
                from v6_group_sources import enabled
                if enabled(ctx):
                    from v6_coverage_terms import _openapi_days,_fallback
                    native=_openapi_days(db,ctx,scope,proof,through or ctx["published"])
                    actual=set(native)|set(_fallback(db,scope,[(d,) for d in dates if d not in native]))
                else:
                    actual=set(terms._period(db,scope,dates))
                _check(actual<=set(dates))
                from v6_group_sources import choose,empty_words
                keys={(d,it["campaign_id"],it["ad_group_id"])
                      for it,(active,_) in zip(items,linked,strict=True) for d in active}
                records=choose(db,ctx,keys,actual,**_cutoff(through))
                empty_terms={k for k,record in records.items() if empty_words(record)}
                exact_terms=set(records)
                term_days=actual
        except Exception:
            term_status="unavailable"
            term_days=exact_terms=empty_terms=set()
    for item,(active,shared) in zip(items,linked,strict=True):
        item["review"]=dict(status="verified",term_status=term_status,linked_dates=list(map(str,active)),
                            term_dates=[str(d) for d in active if d in term_days or
                                        (d,item["campaign_id"],item["ad_group_id"]) in exact_terms],shared_dates=shared)
        empty=[str(d) for d in active if (d,item["campaign_id"],item["ad_group_id"]) in empty_terms]
        if empty:
            item["review"]["empty_term_dates"]=empty
    return items
