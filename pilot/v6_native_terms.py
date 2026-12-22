"""Project approved OpenAPI SP queryWordReports (#10) into a read-only term overlay.

The two target variants are one day's source. The ledger uses the provider's
unsuffixed fields; a window-specific value is never a replacement for them.
No account capture or projection is written by this adapter.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
import re

import v6_coverage_terms as coverage
import v6_focus as focus
import v6_group_archive as archive
import v6_group_sources as sources
from lx_contract import strict_loads
from v6_metrics import InvalidEvidence, PT, decimal
from v6_release import require
from v6_store import canonical, digest


_KINDS = ("keyword", "target")
_MEASURES = ("impressions", "clicks", "cost", "sales", "orders", "units")
_NUMBER = re.compile(r"[-+]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")

# Read the original position only for the requested group-day keys. Start
# from the ODS side as well as checking _native's independent DWD counts:
# a changed projected group cannot quietly turn a real original into zero.
_ROWS = """
    WITH wanted AS (
        SELECT * FROM unnest(%s::date[],%s::text[],%s::text[]) AS w(day,cid,gid)
    ), batches AS (
        SELECT * FROM unnest(%s::date[],%s::text[],%s::text[],%s::text[]) AS b(day,kind,bid,scope)
    ), originals AS MATERIALIZED (
        SELECT b.day,w.cid,w.gid,b.kind,b.bid,b.scope,r.page_no,r.row_no,
               p.observed_at,r.raw_payload
        FROM batches b
        JOIN v6.ods_record r ON r.batch_id=b.bid
        JOIN v6.ods_response p USING (batch_id,page_no)
        JOIN wanted w ON w.day=b.day
          AND r.raw_payload->>'campaign_id'=w.cid AND r.raw_payload->>'ad_group_id'=w.gid
        WHERE r.row_no BETWEEN 1 AND p.row_count AND r.raw_payload->>'profile_id'=%s
    )
    SELECT o.day,o.cid,o.gid,o.kind,o.bid,o.scope,o.page_no,o.row_no,o.observed_at,
           o.raw_payload::text,i.query_raw,i.term_hash,i.target_id,i.target_text,i.match_type,
           i.impressions,i.clicks,i.cost,i.sales,i.orders,i.units,
           (i.captured_at=o.observed_at AND i.raw_payload=o.raw_payload
            AND i.query_term=i.query_raw) IS TRUE
    FROM originals o
    LEFT JOIN v6.dwd_ad_search_term_daily i
      ON i.report_date=o.day AND i.batch_id=o.bid AND i.scope_id=o.scope AND i.target_type=o.kind
      AND i.store_id=%s AND i.sid=%s AND i.profile_id=%s AND i.ad_type='SP'
      AND i.source_report='SP_QUERY_WORD' AND i.campaign_id=o.cid AND i.ad_group_id=o.gid
      AND i.report_date BETWEEN %s AND %s
      AND i.target_id=o.raw_payload->>'target_id' AND i.match_type=o.raw_payload->>'match_type'
      AND i.query_term=o.raw_payload->>'query'
"""


def _check(ok):
    require(ok, "invalid_native_term_receipt")


def _stamp(when):
    return when.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _measure(raw, name, projected):
    if isinstance(raw[name],str):
        _check(_NUMBER.fullmatch(raw[name]))
    amount=decimal(raw[name],name)
    _check(amount>=0 and (projected is None or type(projected) in (int,Decimal) and projected==amount))
    if name in ("cost","sales"):
        return amount
    _check(amount==amount.to_integral_value() and amount<=2**53-1)
    return int(amount)


def _detail(raw,scope,key,kind,values):
    day,cid,gid=key
    query,term_hash,target,text,match,*amounts=values
    _check(isinstance(raw,dict) and raw.get("report_date")==str(day)
           and raw.get("currency_code") in (None,"USD")
           and raw.get("sponsored_type","sp") in ("sp","SP")
           and raw.get("target_type",kind)==kind
           and isinstance(query,str) and 0<len(query)<=2048 and query.strip()
           and query==raw.get("query") and digest(query)==term_hash
           and isinstance(target,str) and target.strip()
           and text==raw.get("target_text") and match==raw.get("match_type"))
    for name,expected in (("profile_id",scope[2]),("campaign_id",cid),("ad_group_id",gid),("target_id",target)):
        _check(type(raw.get(name)) in (str,int) and str(raw[name])==expected)
    for name,expected in (("sid",str(scope[1])),("profileId",scope[2]),("campaignId",cid),
                          ("adGroupId",gid),("targetId",target)):
        v=raw.get(name)
        _check(v is None or (type(v) in (str,int) and str(v)==expected))
    campaign_name,group_name=raw.get("campaign_name"),raw.get("ad_group_name")
    _check(all(v is None or isinstance(v,str) and "\x00" not in v
               for v in (campaign_name,group_name,target,text,match,query)))
    metrics=[_measure(raw,k,v) for k,v in zip(_MEASURES,amounts,strict=True)]
    return ("SP",cid,campaign_name,gid,group_name,query,kind,text,match,target,
            *metrics,None,None,None)


def _read(db,scope,pairs,counts):
    grouped=defaultdict(list)
    positions=set()
    identities=set()
    observed=Counter()
    sizes=Counter()
    dates=sorted(pairs)
    for start in range(0,len(dates),28):
        part=dates[start:start+28]
        batches=[(day,name,r.batch_id,r.scope_id) for day in part for name,r in pairs[day].items() if r.rows]
        if not batches:
            continue
        keys=sorted(k for k in counts if k[0] in part)
        args=(*[list(v) for v in zip(*keys,strict=True)],*[list(v) for v in zip(*batches,strict=True)],
              scope[2],*scope,part[0],part[-1])
        for day,cid,gid,kind,bid,source,page,ordinal,stamp,payload,*values,verified in db.execute(_ROWS,args):
            key=day,cid,gid
            _check(verified is True and key in counts and day in part and kind in _KINDS
                   and type(page) is int and page>0 and type(ordinal) is int and ordinal>0)
            ref=pairs[day][kind]
            pos=bid,page,ordinal
            _check((bid,source)==(ref.batch_id,ref.scope_id) and pos not in positions
                   and isinstance(stamp,datetime) and stamp.utcoffset() is not None
                   and ref.first_received_at<=stamp<=ref.received_at and ordinal<=ref.rows)
            positions.add(pos)
            raw=strict_loads(payload)
            detail=_detail(raw,scope,key,kind,values)
            identity=(*key,kind,detail[9],detail[8],detail[5])
            _check(identity not in identities)
            identities.add(identity)
            observed[key]+=1
            sizes[bid]+=1
            _check(observed[key]<=counts[key] and sizes[bid]<=ref.rows)
            grouped[day].append(((kind,page,ordinal),digest(canonical(raw)),detail))
    _check(all(observed[k]==n for k,n in counts.items()))
    return grouped


def _build(db,ctx,scope,products,through):
    sources._verified(ctx)
    _check(scope==archive._scope(db,ctx) and focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE
           and isinstance(through,datetime)
           and through.utcoffset() is not None and ctx["published"]<=through)
    opts=products["product"]
    parent,child=opts.get("parent_asin"),opts.get("child_asin")
    _check((parent or child) and focus.allowed(parent,child) and not opts.get("unassigned"))
    links=products["links"]
    for (day,cid,gid),(advertised,chosen) in links.items():
        _check(type(day) is date and ctx["first"]<=day<=ctx["last"] and day in ctx["batches"]
               and day in products["refs"] and chosen and set(chosen)<=set(advertised)<=focus.CHILDREN
               and all(isinstance(v,str) and coverage._ID.fullmatch(v) for v in (cid,gid))
               and (not parent or set(chosen)<=focus.members(parent)) and (not child or set(chosen)=={child})
               and opts.get("campaign_id") in (None,cid) and opts.get("ad_group_id") in (None,gid))
    pairs=coverage._openapi_days(db,ctx,scope,products,through)
    if not pairs:
        return {},[],{}
    _check(pairs.keys()<={k[0] for k in links} and all(set(pair)==set(_KINDS) for pair in pairs.values()))
    counts=coverage._native(db,scope,links,pairs)
    _check(set(counts)=={k for k in links if k[0] in pairs}
           and all(type(n) is int and n>=0 for n in counts.values()))
    originals=_read(db,scope,pairs,counts)
    selected,rows,proof={},[],{}
    for day,pair in sorted(pairs.items()):
        last=max(r.received_at for r in pair.values())
        trace=[[k,pair[k].batch_id,pair[k].scope_id,pair[k].contract_version,
                _stamp(pair[k].first_received_at),_stamp(pair[k].received_at)] for k in _KINDS]
        group_keys=sorted((c,g,n) for (d,c,g),n in counts.items() if d==day)
        token=digest(canonical(["openapi/sp-query/10/v1",*scope,str(day),ctx["batches"][day],trace,group_keys]))
        items=sorted(originals[day],key=lambda r:r[0])
        manifest=digest(canonical([token,[(p,h) for p,h,_ in items]]))
        selected[day]=(token,manifest,last,len(items),
                       "intraday" if last.astimezone(PT).date()==day else "ready" if items else "empty")
        account_rows=sum(r.rows for r in pair.values())
        proof[str(day)]=dict(source="openapi",capture_id=token,manifest=manifest,received_at=_stamp(last),
                             rows=len(items),account_rows=account_rows,account_empty=account_rows==0,batches=trace)
        # Overlay positions are scoped to this synthetic day, not ODS page
        # coordinates. Ordinal 1 is reserved for the account summary row.
        rows.extend((scope[0],token,index//200+1,index%200+2,*detail)
                    for index,(_,_,detail) in enumerate(items))
    return selected,rows,proof


def build(db,ctx,scope,products,through):
    """Return only native days, authorized term rows and a serializable private proof."""
    try:
        return _build(db,ctx,scope,products,through)
    except InvalidEvidence:
        raise
    except (TypeError,ValueError,AttributeError,KeyError,IndexError,ArithmeticError,RecursionError):
        raise InvalidEvidence("invalid_native_term_receipt") from None
