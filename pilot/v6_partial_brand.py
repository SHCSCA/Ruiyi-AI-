"""Intraday ad reports with both measured rows and explicitly missing fields.

One compressed observation keeps the exact API bytes for every page. Both the
summary and the individual rows are re-parsed on read; provisional numbers
never enter the sealed daily tables or its collector cursor.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date,datetime,timezone
from functools import lru_cache
from typing import NamedTuple
import gzip
from io import BytesIO
from zlib import error as ZlibError

from lx_contract import strict_loads
from v6_lingxing_pg import bound,receipt
import v6_mcp_brand as brand
import v6_mcp_product as product
from v6_metrics import PT,InvalidEvidence
from v6_release import require
from v6_store import canonical,digest

_KIND="brand-intraday-partial/1"
_ORIGIN="lingxing-mcp"
_TOOL=brand.CAMPAIGN


class Layout(NamedTuple):
    kind: str
    tool: str
    source: object


BRAND=Layout(_KIND,_TOOL,brand)
PRODUCT=Layout("product-intraday-partial/1",product.AD_PRODUCT,product)


def _iso(stamp):
    return stamp.astimezone(timezone.utc).isoformat()


class _Replay:
    """An in-memory page iterator, sharing every validation with the collector."""
    def __init__(self,packets,tool):
        self.tool=tool
        self.packets=packets
        self.index=0

    def clock(self):
        return self.packets[max(0,self.index-1)][0]

    def fetch(self,tool,params,profile):
        require(self.index<len(self.packets) and tool==self.tool,"partial_brand_missing_page")
        _,query,raw=self.packets[self.index]
        self.index+=1
        require(canonical(query)==canonical(params),"partial_brand_request")
        return raw,None


def _inspect(scope,day,packets,layout=BRAND):
    require(layout in (BRAND,PRODUCT) and 0<len(packets)<=layout.source.MAX_PAGES and all(
        isinstance(t,datetime) and t.utcoffset() is not None and t.astimezone(PT).date()==day
        for t,_,_ in packets),"partial_brand_time")
    replay=_Replay(packets,layout.tool)
    pages,head=layout.source.collect(scope,day,replay,replay.clock,pause=lambda _:None,allow_partial=True)
    rows=[row for _,_,_,items in pages for row in items]
    sparse=sum(product.is_conversion_pending(r) or (layout==BRAND and brand.is_sparse(r)) for r in rows)
    require(replay.index==len(packets) and 0<sparse<len(rows),"partial_brand_mixture")
    return pages,head,rows


def _fingerprint(scope,day,packets,layout=BRAND):
    # A retry may have a fresh envelope. Every returned data field, including
    # the repeated summary, participates in the content comparison.
    if layout==PRODUCT:
        # Preserve the full byte identity of a multi-page SP report. This
        # never serializes binary floating point or reuses the brand digest.
        bodies=[digest(raw) for _,_,raw in packets]
    else:
        bodies=[digest(canonical(strict_loads(raw)["data"]["data"])) for _,_,raw in packets]
    return digest(canonical([layout.kind,*scope,str(day),bodies]))


def _pack(scope,day,pages,layout=BRAND):
    trace=[]
    compressed=[]
    packets=[]
    for stamp,q,raw,_ in pages:
        payload=gzip.compress(raw,compresslevel=3,mtime=0)
        compressed.append(payload)
        packets.append((stamp,q,raw))
        trace.append([_iso(stamp),q,len(payload),len(raw),digest(raw)])
    attrs=dict(kind=layout.kind,sid=scope[1],profile=scope[2],day=str(day),
               fingerprint=_fingerprint(scope,day,packets,layout),trace=trace)
    return b"".join(compressed),attrs


def _restore(scope,day,key,stamp,inserted,body,sha,attrs,layout=BRAND):
    require(digest(body)==sha and digest(canonical([scope[0],_ORIGIN,layout.tool,sha,attrs]))==key
            and isinstance(attrs,dict) and attrs.get("kind")==layout.kind and attrs.get("sid")==scope[1]
            and attrs.get("profile")==scope[2] and attrs.get("day")==str(day)
            and isinstance(attrs.get("trace"),list) and 0<len(attrs["trace"])<=layout.source.MAX_PAGES,
            "partial_brand_proof")
    # Verify the live database bytes and their scope on every request. Only
    # cache decoding of immutable, small receipts. A changed body, timestamp,
    # query, day or version cannot hit a previous decode.
    # A complete SP day normally has four 3 MiB pages. Bound both the
    # compressed key and expansion, never the validity of a larger observation.
    small = len(body)<=2*1024**2 and len(attrs["trace"])<=4 and all(
        isinstance(block,list) and len(block)==5 and type(block[3]) is int and
        0<block[3]<=4*1024**2 for block in attrs["trace"])
    if not small:
        return _decode(scope,day,key,stamp,inserted,body,attrs,layout)
    return deepcopy(_cached(scope,day,key,stamp,inserted,body,canonical(attrs),layout))


@lru_cache(maxsize=6)
def _cached(scope,day,key,stamp,inserted,body,metadata,layout=BRAND):
    return _decode(scope,day,key,stamp,inserted,body,strict_loads(metadata),layout)


def _decode(scope,day,key,stamp,inserted,body,attrs,layout=BRAND):
    offset=0
    packets=[]
    try:
        for at,q,length,size,rawsha in attrs["trace"]:
            require(type(length) is int and 0<length<=len(body)-offset and
                    type(size) is int and 0<size<=16*1024**2,"partial_brand_length")
            with gzip.GzipFile(fileobj=BytesIO(body[offset:offset+length]),mode="rb") as stream:
                raw=stream.read(size+1)
            require(len(raw)==size and digest(raw)==rawsha,"partial_brand_payload")
            packets.append((datetime.fromisoformat(at),q,raw))
            offset+=length
    except (TypeError,ValueError,OverflowError,EOFError,OSError,ZlibError) as exc:
        raise InvalidEvidence("partial_brand_archive") from exc
    require(offset==len(body) and packets[0][0]==stamp and packets[-1][0].utcoffset() is not None
            and packets[-1][0]<=inserted,"partial_brand_receipt_time")
    _,summary,rows=_inspect(scope,day,packets,layout)
    require(attrs.get("fingerprint")==_fingerprint(scope,day,packets,layout),"partial_brand_checksum")
    result=dict(partial=True,rows=rows,row_count=len(rows),capture_id=key,
                manifest_sha256=digest(canonical([layout.kind,key,attrs["fingerprint"]])),
                first_seen=stamp,last_seen=packets[-1][0])
    return result,summary


def _latest(db,store,first,last,skip,layout=BRAND):
    # Restrict before loading compressed content, and choose only one source
    # for each day. Read paths never join raw snapshots into product totals.
    return db.execute("""
        WITH recent AS MATERIALIZED (
            SELECT DISTINCT ON (attrs->>'day') receipt_id,store_id
            FROM lx_source.receipt
            WHERE store_id=%s AND origin=%s AND object_name=%s AND attrs->>'kind'=%s
              AND attrs->>'day' BETWEEN %s AND %s AND NOT (attrs->>'day'=ANY(%s::text[]))
            ORDER BY attrs->>'day',acquired_at DESC,received_at DESC,receipt_id DESC
        )
        SELECT r.receipt_id,r.acquired_at,r.received_at,r.content,r.byte_sha256,r.attrs
        FROM recent s JOIN lx_source.receipt r USING(store_id,receipt_id)
        ORDER BY r.acquired_at""",
        (store,_ORIGIN,layout.tool,layout.kind,str(first),str(last),[str(d) for d in skip])).fetchall()


def save(db,scope,day,pages,totals,layout=BRAND):
    from psycopg.pq import TransactionStatus
    require(db.info.transaction_status==TransactionStatus.INTRANS and scope==bound(db)
            and type(day) is date,"partial_brand_scope")
    restored,summary,rows=_inspect(scope,day,[(t,q,raw) for t,q,raw,_ in pages],layout)
    require(pages==restored and totals==summary,"partial_brand_projection")
    body,attrs=_pack(scope,day,pages,layout)
    with db.transaction():
        lock=canonical([layout.kind,*scope,str(day)])
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(lock,))
        now=db.execute("SELECT clock_timestamp()").fetchone()[0]
        require(now.astimezone(PT).date()==day and pages[-1][0]<=now,"partial_brand_rollover")
        previous=_latest(db,scope[0],day,day,(),layout)
        if previous:
            old,_=_restore(scope,day,*previous[0],layout=layout)
            if previous[0][-1]["fingerprint"]==attrs["fingerprint"]:
                return dict(status="partial",reused=True,rows=len(rows),pages=len(pages),day=str(day))
            require(old["last_seen"]<pages[0][0],"partial_brand_stale")
        key,created=receipt(db,scope[0],_ORIGIN,layout.tool,pages[0][0],body,attrs)
        loaded=_latest(db,scope[0],day,day,(),layout)
        require(created and len(loaded)==1 and loaded[0][0]==key,"partial_brand_insert")
        saved,head=_restore(scope,day,*loaded[0],layout=layout)
        require(saved["rows"]==rows and head==totals and saved["last_seen"]==pages[-1][0],
                "partial_brand_readback")
        require(db.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date").fetchone()
                ==(day,),"partial_brand_rollover")
        return dict(status="partial",reused=False,rows=len(rows),pages=len(pages),day=str(day))


def with_partial(db,ctx,profile,first,last,selected,layout=BRAND):
    scope=ctx["store_id"],ctx["sid"],profile
    require(ctx["stage"]=="preview" and ctx["first"]<=first<=last<=ctx["last"]
            and (last-first).days<365 and all(first<=d<=last for d in selected),"partial_brand_range")
    if len(selected)==(last-first).days+1:
        return selected
    if not db.execute("SELECT to_regclass('lx_source.receipt') IS NOT NULL").fetchone()[0]:
        return selected
    require(bound(db)==scope,"partial_brand_binding")
    results=selected.copy()
    for records in _latest(db,scope[0],first,last,selected,layout):
        day=date.fromisoformat(records[-1]["day"])
        require(first<=day<=last and day not in results,"partial_brand_duplicate")
        results[day],_=_restore(scope,day,*records,layout=layout)
    return results
