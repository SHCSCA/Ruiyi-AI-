"""Paired SP group-day observations inside the caller's pinned read snapshot.

Product selection authorizes a group. Neither side is allocated to a child,
filtered by a search phrase, or reconstructed from a page of displayed rows.
"""
from collections import defaultdict
from datetime import date,datetime
from decimal import Decimal,localcontext
from itertools import groupby

import v6_focus as focus
import v6_group_archive as archive
import v6_group_sources as sources
from v6_metrics import PT
from v6_release import days,require
from v6_store import canonical


_FIELDS=("impressions","clicks","cost","orders","units","sales")
_COUNTS={"impressions","clicks","orders","units"}


def _check(ok):
    require(ok,"invalid_group_comparison")


def _query(product):
    # The selectors already verified these captures. Bind the exact batch and
    # scope again, reading only the approved group, including inactive ads.
    table="product_day" if product else "term"
    columns=("impressions","clicks","spends","orders","ad_units","sales") if product else _FIELDS
    sums=", ".join(f"CASE WHEN count(i.{column})=count(*) THEN sum(i.{column})"
                   +("::bigint" if key in _COUNTS else "")+" END"
                   for key,column in zip(_FIELDS,columns,strict=True))
    proof=("count(DISTINCT i.ad_id),array_agg(DISTINCT i.child_asin)"
           if product else "count(*),NULL::text[]")
    checked=("AND b.tool_id='ad_campaign_product_report' AND b.status="
             "CASE WHEN b.row_count=0 THEN 'empty' ELSE 'checked' END" if product else "")
    return f"""
        SELECT b.report_day,b.capture_id,b.manifest_sha256,b.first_seen,b.last_seen,b.row_count,
               (b.first_seen<=b.last_seen AND b.last_seen<=b.sealed_at
                AND b.sealed_at<=statement_timestamp() {checked}) IS TRUE,g.*
        FROM unnest(%s::date[],%s::text[]) AS d(day,bid)
        JOIN lx_source.{table}_batch b ON b.report_day=d.day AND b.capture_id=d.bid
          AND b.store_id=%s AND b.sid=%s AND b.profile_id=%s
        CROSS JOIN LATERAL (
            SELECT count(*),{proof},{sums}
            FROM lx_source.{table}_item i
            WHERE i.store_id=b.store_id AND i.capture_id=b.capture_id AND i.ad_type='SP'
              AND i.campaign_id=%s AND i.group_id=%s
        ) g"""


_PRODUCT=_query(True)
_TERMS=_query(False)


def _blank(status):
    return dict(source=None,status=status,received_at=None,rows=None,values=None)


def _values(values):
    result=dict(zip(_FIELDS,values,strict=True))
    for key,v in result.items():
        if v is not None:
            _check(type(v) is int and 0<=v<=2**53-1 if key in _COUNTS
                   else type(v) is Decimal and v.is_finite())
    return result


def _side(day,source,at,total,n,values):
    _check(isinstance(at,datetime) and at.utcoffset() is not None and at.astimezone(PT).date()>=day
           and type(total) is int and type(n) is int and 0<=n<=total)
    status=("intraday" if at.astimezone(PT).date()==day else "ready" if n
            else "no_record" if total else "empty")
    return dict(source=source,status=status,received_at=at,rows=n,values=_values(values) if n else None)


def _account(db,scope,cid,gid,wanted,links,*,product):
    if not wanted:
        return {}
    result={}
    batches=[v[0] for v in wanted.values()]
    _check(len(batches)==len(set(batches)))
    args=(list(wanted),batches,*scope,cid,gid)
    for day,cap,manifest,lo,hi,total,valid,n,unique,children,*values in db.execute(
            _PRODUCT if product else _TERMS,args):
        _check(day in wanted and day not in result and valid is True and type(unique) is int and unique==n
               and wanted[day]==(cap,manifest,hi,total)
               and all(isinstance(t,datetime) and t.utcoffset() is not None for t in (lo,hi))
               and lo<=hi and lo.astimezone(PT).date()==hi.astimezone(PT).date())
        side=_side(day,"account",hi,total,n,values)
        if product and n:
            advertised,choices=links[day,cid,gid]
            _check(children and set(children)<=set(advertised))
            # A full OpenAPI roster can qualify the group while the independent
            # MCP snapshot has only other children. Do not present that amount.
            if not set(children).intersection(choices):
                side=_blank("unavailable")
        result[day]=side
    _check(result.keys()==wanted.keys())
    return result


def _exact(record,scope,key,link,*,product):
    day,cid,gid=key
    advertised,choices=link
    rows=record.rows
    seen=set()
    children=set()
    _check((rows or not product) and record.seen.astimezone(PT).date()>day)
    query=archive.roster.parameters if product else archive.words.parameters
    for no,(_,params,_,_) in enumerate(record.pages,1):
        _check(canonical(params)==canonical(query(scope[2],day,no,cid,gid)))
    if not rows:
        _check(sources.empty_words(record))
        return _side(day,"group",record.seen,0,0,None)
    with localcontext() as precision:
        precision.prec=70
        sums=[0,0,Decimal(0),0,0,Decimal(0)]
        for row in rows:
            if product:
                _check(len(row)==18 and row[:3]==("SP",cid,gid))
                children.add(row[4])
                identity=row[3]
            else:
                _check(len(row)==23 and row[:2]==(scope[0],"") and row[4:6]==("SP",cid) and row[7]==gid)
                identity=row[2:4]
            _check(identity not in seen)
            seen.add(identity)
            # Both wire projections have sales before orders. Null exposure
            # and delayed conversion fields must survive even with a header.
            impressions,clicks,cost,sales,orders,units=row[-9:-3]
            measures=_values((impressions,clicks,cost,orders,units,sales))
            for i,value in enumerate(measures.values()):
                sums[i]=None if sums[i] is None or value is None else sums[i]+value
    if product:
        _check(children==set(advertised) and children.intersection(choices))
    return _side(day,"group",record.seen,len(rows),len(rows),sums)


def _summed(day,stamp,total,records):
    if not records:
        return _side(day,"openapi",stamp,total,0,None)
    with localcontext() as context:
        context.prec=80
        amounts=[sum((row[k] for row in records),0 if k in _COUNTS else Decimal(0)) for k in _FIELDS]
    return _side(day,"openapi",stamp,total,len(records),amounts)


def _native_products(db,ctx,scope,native,links,cid,gid):
    """Batch adjacent authorized dates without selecting any intervening receipts."""
    from v6_native_product import build
    _check(len({ref.batch_id for ref in native.values()})==len(native))
    owners={a:p for p in focus.PARENTS for a in focus.members(p)}
    result={}
    for _,run in groupby(enumerate(sorted(native)),lambda pair:pair[1].toordinal()-pair[0]):
        span=[d for _,d in run]
        members={(d,a):owners[a] for d in span for a in links[d,cid,gid][0]}
        selected,facts,costs=build(db,ctx,scope,span,members)
        _check(selected.keys()==set(span))
        presented=defaultdict(set)
        for (d,a),entries in costs.items():
            _check((d,a) in members)
            if any(i[2:4]==(cid,gid) for i in entries):
                presented[d].add(a)
        items=defaultdict(list)
        for day,c,g,_,_,metrics in facts:
            _check(day in selected)
            if (c,g)==(cid,gid):
                items[day].append(metrics)
        for d in span:
            r=native[d]
            _check(selected[d]["capture_id"]==r.batch_id and selected[d]["last_seen"]==r.received_at
                   and presented[d].intersection(links[d,cid,gid][1]) and items[d])
            result[d]=_summed(d,r.received_at,r.rows,items[d])
    return result


def _originals(db,ctx,scope,products,dates,cid,gid):
    """Use the same authorized whole group and the same default values as the list."""
    from v6_ad_routes import PRODUCT
    refs=products.get("refs",{})
    native={}
    term_ids={}
    word_days={}
    for d in dates:
        if (d,cid,gid) not in products["links"]:
            continue
        ref=refs.get(d)
        if ref and ref.source=="response" and ref.state=="captured":
            _check((ref.day,ref.endpoint,ref.variant)==(d,PRODUCT,"") and d not in products["comparison_batches"])
            native[d]=ref
        if d in products.get("native_terms",{}):
            cap,manifest,at,count,_=products["native_terms"][d]
            proof=products["native_proof"][str(d)]
            _check((proof["capture_id"],proof["manifest"],proof["rows"])==(cap,manifest,count)
                   and proof["source"]=="openapi" and type(proof["account_empty"]) is bool
                   and cap not in term_ids and d not in products["common_terms"])
            term_ids[cap]=d
            total=proof["account_rows"]
            _check(type(total) is int and total>=count and proof["account_empty"]==(total==0))
            word_days[d]=(at,count,total)
    words=defaultdict(list)
    for row in products.get("group_rows",()):
        if row[1] not in term_ids:
            continue
        _check(len(row)==23 and row[0]==scope[0] and row[4:6]==("SP",cid) and row[7]==gid)
        words[term_ids[row[1]]].append(_values([row[i] for i in (14,15,16,18,19,17)]))
    series={}
    for d,(stamp,n,total) in word_days.items():
        _check(n==len(words[d]))
        series[d]=_summed(d,stamp,total,words[d])
    return _native_products(db,ctx,scope,native,products["links"],cid,gid),series


def compare(db,ctx,profile,dates,products,selected,cid,gid):
    """Use only the caller's release, membership proof and already-selected receipts."""
    sources._verified(ctx)
    scope=archive._scope(db,ctx)
    opts=products["product"]
    parent,child=opts.get("parent_asin"),opts.get("child_asin")
    _check(profile==scope[2] and all(isinstance(v,str) and archive._ID.fullmatch(v) for v in (cid,gid))
           and opts["campaign_id"]==cid and opts["ad_group_id"]==gid
           and (parent or child) and focus.allowed(parent,child) and not opts.get("unassigned")
           and 1<=len(dates)<=365 and all(type(d) is date and d in ctx["batches"] for d in dates)
           and ctx["first"]<=dates[0]<=dates[-1]<=ctx["last"] and list(dates)==days(dates[0],dates[-1]))
    links=products["links"]
    batches=products["comparison_batches"]
    common=products["common_terms"]
    rosters=products.get("group_roster",{})
    words=products.get("group_words",{})
    # Check every membership before reading product facts for any linked day.
    for day in dates:
        key=day,cid,gid
        if key not in links:
            continue
        advertised,choices=links[key]
        _check(choices and set(choices)<=set(advertised)<=focus.CHILDREN
               and (not child or set(choices)=={child}) and (not parent or set(choices)<=focus.members(parent)))
    promotion,terms=_originals(db,ctx,scope,products,dates,cid,gid)
    product_ids,term_ids={},{}
    for day in dates:
        key=day,cid,gid
        if key not in links:
            continue
        if day in promotion:
            _check(day not in batches and key not in rosters)
        elif day in batches:
            entry=batches[day]
            if not any(entry.get(k) for k in ("partial","pending","targeted_children")):
                product_ids[day]=(entry["capture_id"],entry["manifest_sha256"],entry["last_seen"],entry["row_count"])
        elif key in rosters:
            promotion[day]=_exact(rosters[key],scope,key,links[key],product=True)
        if day in terms:
            _check(day not in common and key not in words and selected.get(day)==products["native_terms"][day])
        elif day in common:
            _check(day in selected and common[day][:3]==selected[day][:3])
            term_ids[day]=common[day][:4]
        elif key in words:
            terms[day]=_exact(words[key],scope,key,links[key],product=False)
    promotion.update(_account(db,scope,cid,gid,product_ids,links,product=True))
    terms.update(_account(db,scope,cid,gid,term_ids,links,product=False))
    result=[]
    for day in dates:
        link=links.get((day,cid,gid))
        if day in terms:
            _check(day in selected and terms[day]["received_at"]==selected[day][2]
                   and terms[day]["rows"]==selected[day][3])
            if terms[day]["source"]=="group":
                _check(terms[day]["status"]==selected[day][4])
        result.append(dict(day=day,linked=bool(link),shared=bool(link and len(set(link[0]))>1),
                           product=promotion.get(day,_blank("unavailable" if link else "unlinked")),
                           terms=terms.get(day,_blank("missing" if link else "unlinked"))))
    return dict(campaign_id=cid,group_id=gid,basis="whole_group",days=result)
