"""SP term coverage by authorized group-day within one product read snapshot."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta

import v6_ad_routes as ads
from v6_ad_routes import OK
import v6_focus as focus
import v6_group_archive as archive
from v6_group_compare import _exact
import v6_group_sources as sources
from v6_mcp_terms import _HASH, _ID
import v6_mcp_terms as mcp
from v6_metrics import PT
from v6_release import require


# Bind the original seal for every requested group. An unmatched group in
# a non-empty account report is different from an empty account report.
# Count raw rows at source grain, not distinct phrases or product ads.
_COUNTS = """
    SELECT w.day,w.cid,w.gid,b.capture_id,b.manifest_sha256,b.last_seen,b.row_count,g.n
    FROM unnest(%s::date[],%s::text[],%s::text[],%s::text[]) AS w(day,cid,gid,bid)
    JOIN lx_source.term_batch b ON b.report_day=w.day AND b.capture_id=w.bid
      AND b.store_id=%s AND b.sid=%s AND b.profile_id=%s
      AND b.first_seen<=b.last_seen AND b.last_seen<=b.sealed_at AND b.sealed_at<=statement_timestamp()
    CROSS JOIN LATERAL (
      SELECT count(*) AS n FROM lx_source.term_item i
      WHERE i.store_id=b.store_id AND i.capture_id=b.capture_id AND i.ad_type='SP'
        AND i.campaign_id=w.cid AND i.group_id=w.gid
    ) g
"""


def _check(ok):
    require(ok,"invalid_product_term_coverage")


# The selector already verified the complete raw pages and DWD projection.
# Restrict the count to these pinned batches and the caller's authorized
# (business day, campaign, group) tuples. Never select the query text.
_NATIVE_COUNTS = """
    SELECT w.day,w.cid,w.gid,b.kind,b.bid,b.scope,count(i.batch_id)
    FROM unnest(%s::date[],%s::text[],%s::text[]) AS w(day,cid,gid)
    JOIN unnest(%s::date[],%s::text[],%s::text[],%s::text[]) AS b(day,kind,bid,scope)
      ON b.day=w.day
    LEFT JOIN v6.dwd_ad_search_term_daily i
      ON i.report_date=w.day AND i.batch_id=b.bid AND i.scope_id=b.scope AND i.target_type=b.kind
      AND i.store_id=%s AND i.sid=%s AND i.profile_id=%s AND i.ad_type='SP'
      AND i.source_report='SP_QUERY_WORD' AND i.campaign_id=w.cid AND i.ad_group_id=w.gid
      AND i.report_date BETWEEN %s AND %s
    GROUP BY w.day,w.cid,w.gid,b.kind,b.bid,b.scope
"""


def _hash(value):
    return isinstance(value,str) and _HASH.fullmatch(value)


def _stamps(day,first,last,cutoff):
    return (all(isinstance(t,datetime) and t.utcoffset() is not None for t in (first,last,cutoff))
            and first<=last<=cutoff and day<=first.astimezone(PT).date()==last.astimezone(PT).date())


def _openapi_days(db,ctx,scope,products,through):
    """One complete OpenAPI keyword + target pair, or neither, per day.

    prepare() can establish account membership from either verified product
    source. An exact group roster alone does not authorize a native lookup.
    """
    eligible=set()
    for day in {k[0] for k in products["links"]}:
        ref=products["refs"][day]
        common=products.get("supplemental",{}).get(day)
        if common is not None:
            if (not any(k in common for k in ("targeted_children","partial","pending"))
                    and _hash(common.get("capture_id")) and _hash(common.get("manifest_sha256"))
                    and type(common.get("row_count")) is int and common["row_count"]>0
                    and _stamps(day,common.get("first_seen"),common.get("last_seen"),through)):
                eligible.add(day)
        elif ref.source=="response" and ref.state=="captured":
            _check(ref.day==day and ref.endpoint==ads.PRODUCT and ref.variant==""
                   and _hash(ref.batch_id) and _hash(ref.scope_id)
                   and type(ref.rows) is int and ref.rows>0 and ctx["published"]<=through
                   and _stamps(day,ref.first_received_at,ref.received_at,ctx["published"]))
            eligible.add(day)
    if not eligible:
        return {}
    picked=ads.select_batches(db,ctx,min(eligible),max(eligible),scope[2],[ads.QUERY])
    pairs={}
    seen=set()
    for day in sorted(eligible):
        pair={kind:picked.get((day,ads.QUERY,kind)) for kind in ads.VARIANTS[ads.QUERY]}
        # Broken selected evidence must stop the read, even when the other
        # shard is missing. Only real gaps can switch the entire day to MCP.
        _check(all(r is None or r.state in ("missing","intraday_only") or
                   r.state in OK and r.source in ("response","extracted") for r in pair.values()))
        if any(r is None or r.state not in OK or r.source!="response" for r in pair.values()):
            continue
        for kind,r in pair.items():
            _check((r.day,r.endpoint,r.variant)==(day,ads.QUERY,kind)
                   and _hash(r.batch_id) and _hash(r.scope_id) and r.batch_id not in seen
                   and type(r.rows) is int and r.rows>=0 and (r.state=="empty")== (r.rows==0)
                   and _stamps(day,r.first_received_at,r.received_at,ctx["published"])
                   and r.received_at<=through)
            seen.add(r.batch_id)
        _check(len({r.contract_version for r in pair.values()})==1 and pair["keyword"].contract_version)
        _check(len({r.scope_id for r in pair.values()})==2)
        if any((r.received_at.astimezone(PT).date()==day)!=(ctx["published"].astimezone(PT).date()==day)
               for r in pair.values()):
            continue
        pairs[day]=pair
    return pairs


def _native(db,scope,links,pairs):
    groups=sorted(k for k in links if k[0] in pairs)
    counts=dict.fromkeys(groups,0)
    batches=[(day,kind,r.batch_id,r.scope_id) for day,pair in pairs.items()
             for kind,r in pair.items() if r.state=="captured"]
    if not batches:
        return counts
    wanted={(day,c,g,k) for day,c,g in groups for k,r in pairs[day].items() if r.state=="captured"}
    args=(*[list(col) for col in zip(*groups,strict=True)],*[list(col) for col in zip(*batches,strict=True)],
          *scope,min(pairs),max(pairs))
    totals=Counter()
    for day,c,g,kind,bid,key,n in db.execute(_NATIVE_COUNTS,args):
        row=day,c,g,kind
        _check(row in wanted and type(n) is int and n>=0)
        wanted.remove(row)
        ref=pairs[day][kind]
        totals[bid]+=n
        _check((bid,key)==(ref.batch_id,ref.scope_id) and totals[bid]<=ref.rows)
        counts[day,c,g]+=n
    _check(not wanted)
    return counts


def _fallback(db,scope,links):
    """Do not load a shadow account seal for an already covered native day."""
    pending=sorted({k[0] for k in links})
    result={}
    start=0
    for i,day in enumerate(pending,1):
        if i==len(pending) or pending[i]!=day+timedelta(days=1):
            result.update(mcp._period(db,scope,pending[start:i]))
            start=i
    return result


def _account(db,scope,links,common,through):
    wanted={key for key in links if key[0] in common}
    if not wanted:
        return {}
    keys=sorted(wanted)
    result={}
    matched=Counter()
    args=(*[list(v) for v in zip(*keys,strict=True)],[common[k[0]][0] for k in keys],*scope)
    for day,cid,gid,bid,proof,at,total,n in db.execute(_COUNTS,args):
        key=day,cid,gid
        _check(key in wanted and key not in result and type(total) is int and type(n) is int
               and 0<=n<=total and isinstance(at,datetime) and at.utcoffset() is not None and at<=through
               and common[day][:4]==(bid,proof,at,total))
        local=at.astimezone(PT).date()
        state="intraday" if local==day else "ready" if total else "empty"
        _check(local>=day and state==common[day][4])
        matched[day]+=n
        _check(matched[day]<=total)
        result[key]=n
    _check(result.keys()==wanted)
    return result


def daily(db,ctx,scope,dates,products,common,*,through):
    """Count only approved links returned by prepare, never discovery candidates.

    common is None for lazy MCP fallback, or the unprojected _period result.
    A zero after projection alone
    cannot prove an empty report. The cutoff is also used for exact receipts.
    """
    sources._verified(ctx)
    _check(scope==archive._scope(db,ctx) and isinstance(through,datetime) and through.utcoffset() is not None)
    opts,refs,links=products["product"],products["refs"],products["links"]
    parent,child=opts.get("parent_asin"),opts.get("child_asin")
    _check((parent or child) and focus.allowed(parent,child) and not opts.get("unassigned"))
    period=set(dates)
    _check(1<=len(dates)==len(period)<=365 and all(type(d) is date for d in period)
           and ctx["first"]<=min(period)<=max(period)<=ctx["last"] and period<=ctx["batches"].keys()
           and period==refs.keys() and (common is None or common.keys()<=period))
    native={d for d,ref in refs.items() if ref.state in OK}
    supplemental=set(products.get("supplemental",{}))
    blocked=set(products.get("blocked_days",()))
    roster=products.get("group_roster",{})
    scoped={k[0] for k in roster}
    full=native|supplemental
    _check(roster.keys()<=links.keys() and (supplemental|blocked)<=period
           and not native&supplemental and not scoped&full)
    linked=Counter()
    for (day,cid,gid),(advertised,chosen) in links.items():
        _check(day in period and (refs[day].state=="captured" or day in supplemental or (day,cid,gid) in roster)
               and all(isinstance(v,str) and _ID.fullmatch(v) for v in (cid,gid))
               and (not opts.get("campaign_id") or opts["campaign_id"]==cid)
               and (not opts.get("ad_group_id") or opts["ad_group_id"]==gid)
               and chosen and set(chosen)<=set(advertised)<=focus.CHILDREN
               and (not parent or set(chosen)<=focus.members(parent))
               and (not child or set(chosen)=={child}))
        linked[day]+=1
    pairs=_openapi_days(db,ctx,scope,products,through)
    native_rows=_native(db,scope,links,pairs)
    fallback={k:v for k,v in links.items() if k[0] not in pairs}
    if common is None:
        common=_fallback(db,scope,fallback)
    else:
        common={d:v for d,v in common.items() if d not in pairs and linked[d]}
    _check(all(isinstance(row,tuple) and len(row)==5 and type(row[3]) is int
               and all(_hash(v) for v in row[:2]) for row in common.values())
           and len({row[0] for row in common.values()})==len(common))
    counts=_account(db,scope,fallback,common,through)
    exact=sources.choose(db,ctx,fallback,common,through=through)
    result={}
    for d in dates:
        present=linked[d]>0 and d in common
        result[d]=dict(source="account" if present else None,
                       received_at=common[d][2] if present else None,linked=linked[d],
                       with_rows=0,empty=0,no_match=0,missing=linked[d],rows=0 if present else None,
                       partial=d in blocked or d not in full,
                       intraday=present and common[d][4]=="intraday")
        if d in pairs:
            at=max(r.received_at for r in pairs[d].values())
            result[d].update(source="openapi",received_at=at,rows=0,intraday=at.astimezone(PT).date()==d)
    for (d,cid,gid),n in native_rows.items():
        card=result[d]
        card["missing"]-=1
        card["with_rows" if n else "no_match" if any(r.rows for r in pairs[d].values()) else "empty"]+=1
        card["rows"]+=n
    for (d,cid,gid),n in counts.items():
        card=result[d]
        card["missing"]-=1
        card["with_rows" if n else "no_match" if common[d][3] else "empty"]+=1
        card["rows"]+=n
    for key,record in exact.items():
        d=key[0]
        _check(key in fallback and d not in common and d<=ctx["closed_through"]
               and isinstance(record.seen,datetime) and record.seen.utcoffset() is not None and record.seen<=through)
        side=_exact(record,scope,key,links[key],product=False)
        card=result[d]
        card["source"]="group"
        card["partial"]=True
        card["received_at"]=max(card["received_at"] or side["received_at"],side["received_at"])
        card["missing"]-=1
        n=side["rows"]
        card["with_rows" if n else "empty"]+=1
        card["rows"]=(card["rows"] or 0)+n
    return result
