"""Explicit-window SP group comparison, inside the caller's read-only snapshot.

All three selected report batches are release-bound. Only the exact authorized
group is read, without applying product or query filters to the financial rows.
"""
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
import re

from lx_contract import strict_loads
import v6_ad_routes as ads
import v6_focus as focus
from v6_group_archive import _scope
from v6_group_compare import _blank, _side, _FIELDS, _COUNTS
from v6_group_sources import _verified
from v6_metrics import InvalidEvidence, PT, decimal
from v6_release import days, require
from v6_store import canonical, digest


_HASH=re.compile("[a-f0-9]{64}")
_ID=re.compile(ads.ID)
_NUMBER=re.compile(r"[-+]?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?")
_ROLES=((ads.PRODUCT,""),(ads.QUERY,"keyword"),(ads.QUERY,"target"))


def _check(valid):
    require(valid,"invalid_native_group_window")


def _utc(instant):
    _check(isinstance(instant,datetime) and instant.utcoffset() is not None)
    return instant.astimezone(timezone.utc)


def _columns(window):
    _check(type(window) is int and window in ads.WINDOWS)
    return tuple(k if k in ads.BASE else f"{k}_{window}d" for k in _FIELDS)


def _sql(product,columns):
    # select_batches has already verified full-account pagination, profile
    # and counts. Check the ODS and projected group in *both* directions:
    # moved rows, changed values and missing original positions must all fail.
    endpoint=ads.PRODUCT if product else ads.QUERY
    identity=("d.ad_id=o.r->>'ad_id' AND d.child_asin=o.r->>'asin' AND d.seller_sku=o.r->>'sku'"
              if product else """d.target_type=o.kind AND d.target_id=o.r->>'target_id'
              AND d.query_raw=o.r->>'query' AND d.query_term=d.query_raw
              AND d.match_type=o.r->>'match_type' AND d.target_text=o.r->>'target_text'""")
    checks=("d.source_report='SP_PRODUCT_AD'" if product else
            "d.source_report='SP_QUERY_WORD' AND d.term_hash=encode(sha256(convert_to(d.query_raw,'UTF8')),'hex')")
    return f"""
        WITH picked AS (
          SELECT * FROM unnest(%(days)s::date[],%(bids)s::text[],%(keys)s::text[],%(kinds)s::text[])
            AS b(day,bid,key,kind)
        ), originals AS MATERIALIZED (
          SELECT b.day,b.bid,b.kind,o.page_no,o.row_no,p.row_count,p.observed_at,o.raw_payload AS r
            FROM picked b JOIN v6.ods_record o ON o.batch_id=b.bid
            LEFT JOIN v6.ods_response p USING(batch_id,page_no)
            WHERE o.raw_payload->>'campaign_id'=%(cid)s AND o.raw_payload->>'ad_group_id'=%(gid)s
        ), projected AS MATERIALIZED (
          SELECT d.* FROM picked b JOIN v6.{ads.TABLE[endpoint]} d
            ON d.batch_id=b.bid AND d.scope_id=b.key AND d.report_date=b.day
          WHERE d.store_id=%(store)s AND d.sid=%(sid)s AND d.ad_type='SP'
            AND d.profile_id=%(profile)s AND d.campaign_id=%(cid)s AND d.ad_group_id=%(gid)s
            AND d.report_date BETWEEN %(start)s AND %(end)s
        )
        SELECT o.day,o.bid,o.kind,o.page_no,o.row_no,o.row_count,o.observed_at,o.r::text,
               ({checks} AND {identity} AND d.captured_at=o.observed_at) IS TRUE,
               {','.join('d.'+k for k in columns)}
        FROM originals o FULL JOIN projected d ON o.bid=d.batch_id AND o.r=d.raw_payload
        ORDER BY o.day,o.kind,o.page_no,o.row_no
    """


def _batch(ctx,key,r):
    _check(r is not None and (r.day,r.endpoint,r.variant)==key)
    if r.state=="missing" and not r.reason and r.batch_id is None:
        return "missing"
    if r.state not in ads.OK or r.source!="response":
        return "unavailable"
    day=key[0]
    lo,hi=_utc(r.first_received_at),_utc(r.received_at)
    cutoff=_utc(ctx["published"])
    live=day==cutoff.astimezone(PT).date()
    _check(_HASH.fullmatch(r.batch_id or "") and _HASH.fullmatch(r.scope_id or "")
           and isinstance(r.contract_version,str) and r.contract_version.strip()
           and type(r.rows) is int and r.rows>=0 and (r.state=="empty")== (r.rows==0)
           and lo<=hi<=cutoff and day<=lo.astimezone(PT).date()==hi.astimezone(PT).date()
           and (lo.astimezone(PT).date()==day)==live
           and (r.reason=="intraday_as_of_release" if live else r.reason is None))
    return "ok"


def _identity(raw,scope,day,cid,gid,kind,advertised):
    _check(type(raw) is dict and raw.get("report_date")==str(day)
           and raw.get("currency_code") in (None,"USD") and raw.get("sponsored_type","sp") in ("sp","SP"))
    for name,alias,wanted in (("profile_id","profileId",scope[2]),("campaign_id","campaignId",cid),
                              ("ad_group_id","adGroupId",gid)):
        _check(type(raw.get(name)) in (int,str) and str(raw[name])==wanted
               and str(raw.get(alias,wanted))==wanted)
    _check(str(raw.get("sid",scope[1]))==str(scope[1]))
    if not kind:
        ad,child,sku=str(raw["ad_id"]),raw["asin"],raw["sku"]
        _check(_ID.fullmatch(ad) and child in advertised and isinstance(sku,str) and sku.strip())
        return ad,child,sku
    target=str(raw["target_id"])
    _check(raw.get("target_type",kind)==kind and _ID.fullmatch(target)
           and str(raw.get("targetId",target))==target and isinstance(raw["match_type"],str)
           and isinstance(raw["target_text"],str) and raw["target_text"].strip()
           and isinstance(raw["query"],str) and raw["query"].strip())
    return target,raw["match_type"],raw["query"]


def _measure(raw,column,v,field):
    value=raw.get(column)
    if value is None and v is None:
        return None
    _check(type(v) in (int,Decimal) and (not isinstance(value,str) or _NUMBER.fullmatch(value)))
    n=decimal(value,field)
    _check(n>=0 and n==v)
    if field in _COUNTS:
        _check(n==n.to_integral_value() and n<=2**53-1)
        return int(n)
    return n


def _rows(db,scope,cid,gid,columns,good,links):
    groups=defaultdict(list)
    children=defaultdict(set)
    identities=set()
    positions=set()
    trace=[]
    for product in (True,False):
        refs=[r for r in good.values() if (r.endpoint==ads.PRODUCT)==product and r.rows]
        if not refs:
            continue
        indexed={r.batch_id:r for r in refs}
        args=dict(days=[r.day for r in refs],bids=list(indexed),keys=[r.scope_id for r in refs],
                  kinds=[r.variant for r in refs],start=min(r.day for r in refs),end=max(r.day for r in refs),
                  store=scope[0],sid=scope[1],profile=scope[2],cid=cid,gid=gid)
        for day,bid,kind,page,row,size,at,payload,valid,*values in db.execute(_sql(product,columns),args):
            r=indexed.get(bid)
            pos=bid,page,row
            _check(valid is True and r and (day,kind)==(r.day,r.variant)
                   and type(page) is int and page>0 and type(row) is type(size) is int
                   and 1<=row<=size<=r.rows and pos not in positions
                   and _utc(r.first_received_at)<=_utc(at)<=_utc(r.received_at))
            positions.add(pos)
            raw=strict_loads(payload)
            identity=_identity(raw,scope,day,cid,gid,kind,links[day][0])
            key=(day,kind,identity)
            _check(key not in identities)
            identities.add(key)
            if product:
                children[day].add(identity[1])
            groups[bid].append([_measure(raw,c,v,k) for c,v,k in zip(columns,values,_FIELDS,strict=True)])
            _check(len(groups[bid])<=r.rows)
            trace.append([*pos,_utc(at).isoformat(),digest(canonical(raw))])
    for day,kids in children.items():
        _check(set(links[day][1])<=kids)
    return groups,trace


def _sum(day,refs,groups):
    rows=[row for r in refs for row in groups[r.batch_id]]
    with localcontext() as ctx:
        ctx.prec=100
        sums=[None if any(x is None for x in field) else sum(field,0 if k in _COUNTS else Decimal(0))
              for k,field in zip(_FIELDS,zip(*rows,strict=True),strict=True)] if rows else None
    return _side(day,"openapi",max(_utc(r.received_at) for r in refs),sum(r.rows for r in refs),len(rows),sums)


def _reports(db,scope,cid,gid,columns,day,links,parts,good,groups,pin):
    # A half-present term pair must stay blank in the comparison. Its one
    # verified shard can still be inspected separately. Bind these extra
    # original rows only to the drill-down, not the existing list signature.
    extra={r.batch_id:r for state,r in parts if state=="ok" and r.batch_id not in good}
    additional=[]
    if extra:
        more,additional=_rows(db,scope,cid,gid,columns,extra,links)
        groups.update(more)
    reports={}
    for name,(state,r) in zip(("product","keyword_terms","target_terms"),parts,strict=True):
        reports[name]=_sum(day,[r],groups) if state=="ok" else _blank(state)
    return dict(source_reports=reports,reports_digest=digest(canonical(
        ["sp-group-sources/1",pin,str(day),additional])))


def compare(db,ctx,scope,cid,gid,dates,window,verified_links,*,refs=None,source_day=None,source_days=None):
    """Caller proves each whole group with focus_links inside this same transaction."""
    _verified(ctx)
    columns=_columns(window)
    _check(scope==_scope(db,ctx) and focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE
           and all(type(x) is str and _ID.fullmatch(x) for x in (scope[2],cid,gid))
           and scope[2] not in (cid,gid) and 1<=len(dates)<=365 and all(type(d) is date for d in dates)
           and list(dates)==days(dates[0],dates[-1]) and ctx["first"]<=dates[0]<=dates[-1]<=ctx["last"])
    _check(source_day is None or type(source_day) is date and source_day in dates)
    if source_days is not None:
        _check(source_day is None and isinstance(source_days,(list,tuple)) and 1<=len(source_days)<=31
               and all(type(d) is date and d in dates and (d-source_days[0]).days==i
                       for i,d in enumerate(source_days)))
    links={}
    for day in dates:
        _check(day in ctx["batches"] and (day,cid,gid) in verified_links)
        advertised,selected=verified_links[day,cid,gid]
        _check(selected and set(selected)<=set(advertised)<=focus.CHILDREN
               and len(set(selected))==len(selected) and len(set(advertised))==len(advertised))
        links[day]=sorted(advertised),sorted(selected)
    if refs is None:
        refs=ads.select_batches(db,ctx,dates[0],dates[-1],scope[2],[ads.PRODUCT,ads.QUERY])
    good,by_day,trace,seen={},{},[],set()
    requested={}
    for day in dates:
        parts=[]
        for endpoint,variant in _ROLES:
            key=day,endpoint,variant
            ref=refs.get(key)
            state=_batch(ctx,key,ref)
            if state=="ok":
                _check(ref.batch_id not in seen)
                seen.add(ref.batch_id)
            parts.append((state,ref))
        trace.append([str(day),links[day],[r.evidence() for _,r in parts]])
        if day==source_day or source_days and day in source_days:
            requested[day]=parts
        valid=[r for s,r in parts if s=="ok"]
        _check(len({r.scope_id for r in valid})==len(valid))
        _check(len({r.contract_version for r in valid})<=1)
        sides=[]
        for part in (parts[:1],parts[1:]):
            if all(s=="ok" for s,_ in part):
                chosen=[r for _,r in part]
                good.update({r.batch_id:r for r in chosen})
                sides.append(chosen)
            else:
                sides.append("missing" if any(s=="missing" for s,_ in part)
                             and not any(s=="unavailable" for s,_ in part) else "unavailable")
        by_day[day]=sides
    try:
        groups,records=_rows(db,scope,cid,gid,columns,good,links)
        result=[]
        for day,(left,right) in by_day.items():
            def side(value):
                return _blank(value) if type(value) is str else _sum(day,value,groups)
            result.append(dict(day=day,linked=True,shared=len(links[day][0])>1,
                               product=side(left),terms=side(right)))
        pin=digest(canonical(["sp-group-explicit/1",*scope,ctx["release_id"],ctx["manifest_sha256"],
                              _utc(ctx["published"]).isoformat(),cid,gid,window,trace,records]))
        comparison=dict(campaign_id=cid,group_id=gid,basis="whole_group",days=result,evidence_id=pin)
        if source_day is not None:
            comparison.update(_reports(db,scope,cid,gid,columns,source_day,links,requested[source_day],good,groups,pin))
        if source_days is not None:
            comparison["report_days"]={day:_reports(db,scope,cid,gid,columns,day,links,
                                                    requested[day],good,groups,pin) for day in source_days}
        return comparison
    except (KeyError,ValueError,TypeError,ArithmeticError,AttributeError,IndexError):
        raise InvalidEvidence("invalid_native_group_window") from None
