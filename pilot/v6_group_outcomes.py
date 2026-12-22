"""Advisory outcome for a *visible* historical product group.

The hold table contains neither times nor receipt bytes. Its rows must never
authorize access, change a calendar, or count toward a historical export.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

import v6_focus as focus
from v6_campaigns import require_focus_product
from v6_group_archive import WORDS, _scope
from v6_group_hold import _validate
from v6_metrics import PT
from v6_release import require

_PUBLIC = {"group_roster_not_exclusive": "unverified_roster",
           "empty_group_words": "unverified_empty", "missing_product_measure": "missing_measure"}
_READ = """
    SELECT transaction_timestamp(),h.report_day,h.campaign_id,h.group_id,h.product_batch,h.reason
    FROM unnest(%s::date[],%s::text[],%s::text[],%s::text[]) AS w(day,cid,gid,batch)
    JOIN lx_source.focus_group_hold h ON h.store_id=%s AND h.sid=%s AND h.profile_id=%s
       AND (h.report_day,h.campaign_id,h.group_id,h.product_batch)=(w.day,w.cid,w.gid,w.batch)
    WHERE NOT EXISTS (
       SELECT FROM lx_source.receipt r WHERE r.store_id=h.store_id AND r.origin='lingxing-mcp'
         AND r.attrs->>'kind'=%s AND r.attrs->>'day'=to_char(h.report_day,'YYYY-MM-DD')
         AND r.attrs->>'campaign'=h.campaign_id AND r.attrs->>'group'=h.group_id
         AND r.attrs->>'batch'=h.product_batch
    )
    ORDER BY h.report_day,h.campaign_id,h.group_id
"""


def _check(ok):
    require(ok, "invalid_group_recovery_hint")


def _read(db, ctx, profile, dates, options, items, grouped, selected):
    _check(focus.independent() and ctx.get("release_kind")=="focus" and ctx["stage"]=="preview"
           and options.ad_type=="SP" and options.campaign_id and options.profile_id in (None,profile)
           and options.store_id in (None,ctx["store_id"]) and options.release_id in (None,ctx["release_id"]))
    require_focus_product(options.parent_asin,options.child_asin,options.unassigned)
    first,last=dates[0],dates[-1]
    _check(ctx["first"]<=first<=last<=ctx["last"] and len(dates)==(last-first).days+1<=365)
    candidates={}
    for idx,item in enumerate(items):
        review=item.get("review") or {}
        if (review.get("status")!="verified" or review.get("term_status")!="verified"
                or item.get("configuration_only")):
            continue
        cid,gid=key=item["campaign_id"],item["ad_group_id"]
        _check(cid==options.campaign_id and options.ad_group_id in (None,gid))
        for d,metrics in grouped.get(key,()):
            _check(type(d) is date and first<=d<=last and d in ctx["batches"])
            if (d>ctx["last"]-timedelta(days=3) or str(d) in review["term_dates"]
                    or d not in selected or selected[d].get("pending")
                    or not isinstance(metrics,dict) or type(metrics.get("clicks")) is not int
                    or metrics["clicks"]<=0):
                continue
            k=(d,cid,gid,ctx["batches"][d])
            _check(candidates.setdefault(k,idx)==idx)
    if not candidates:
        return {}
    scope=_scope(db,ctx)
    _check(scope==(ctx["store_id"],ctx["sid"],profile))
    args=(*[list(col) for col in zip(*sorted(candidates),strict=True)], *scope, WORDS)
    result=defaultdict(list)
    seen=set()
    stamp=None
    for at,day,cid,gid,batch,reason in db.execute(_READ,args):
        key=(day,cid,gid,batch)
        _validate(*key,reason)
        _check(key in candidates and key not in seen and isinstance(at,datetime) and at.utcoffset() is not None
               and at>=ctx["published"] and (stamp is None or stamp==at))
        stamp=at
        seen.add(key)
        idx=candidates[key]
        if reason=="group_roster_not_exclusive" and str(day) in items[idx]["review"]["linked_dates"]:
            continue
        result[idx].append(dict(day=str(day),status=_PUBLIC[reason]))
    return {i:dict(checked_at=stamp.astimezone(PT).isoformat(timespec="seconds"),
                   days=sorted(rows,key=lambda r:r["day"])) for i,rows in result.items()}


def attach(db,ctx,profile,dates,options,items,grouped,selected):
    """Keep the optional, current snapshot separate from historical evidence."""
    for item in items:
        item.pop("recovery",None)
    try:
        with db.transaction():
            hints=_read(db,ctx,profile,dates,options,items,grouped,selected)
    except Exception:
        # An unavailable or malformed diagnostic does not invalidate product amounts.
        return
    for index,value in hints.items():
        items[index]["recovery"]=value
