"""Keep one complete identity observation per PT day until ad metrics are published.

The original pages live in the existing append-only receipt ledger. The small
link table contains identities only. It cannot supply a spend, a ratio, a
positive-traffic association or a watermark to any of the metrics collectors.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import gzip
from itertools import groupby
import json
from pathlib import Path
import re

from v6_lingxing_pg import bound, receipt
from v6_metrics import PT
from v6_release import require
from v6_store import canonical, digest

_FORMAT = "ad-identities-gzip/1"
_HEADER = "lx_source.pending_metric_page"
_HASH = re.compile(r"[a-f0-9]{64}")


def install(db):
    """Additive migration, run separately from collection."""
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('lx_source.pending-metrics/1',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf8"))


def _definition(brand):
    import v6_mcp_brand as sb
    import v6_mcp_product as sp
    require(type(brand) is bool, "invalid_pending_tool")
    return (sb.CAMPAIGN,sb,0,7) if brand else (sp.AD_PRODUCT,sp,3,9)


def _utc(t):
    return t.astimezone(timezone.utc).isoformat()


def _attrs(scope, day, no, total, query, rawsha):
    return dict(kind=_FORMAT, sid=scope[1], profile=scope[2], day=str(day),
                page=no, total=total, query=query, raw_sha256=rawsha)


def _hash_links(links):
    # Arrays of labels, identifiers, integers and nulls only. Canonical
    # encoding avoids sending the raw report to the UI on every page turn.
    return digest(json.dumps(links,ensure_ascii=False,separators=(",",":"),allow_nan=False))


def _manifest(scope, day, tool, total, parts):
    return digest(canonical([_FORMAT,*scope,str(day),tool,total,parts]))


def _validate(scope, day, pages, totals, brand):
    from v6_mcp_product import _pending_page
    tool,mod,id_at,width = _definition(brand)
    require(type(day) is date and 0<len(pages)<=mod.MAX_PAGES,"pending_page_count")
    total = sum(len(rows) for _,_,_,rows in pages)
    require(0<total and len(pages)==(total+mod.LENGTH-1)//mod.LENGTH,"incomplete_pending_day")
    seen=set()
    previous=None
    for no,(stamp,q,raw,projected) in enumerate(pages,1):
        require(isinstance(stamp,datetime) and stamp.utcoffset() is not None
                and 0<=(stamp.astimezone(PT).date()-day).days<=2
                and (previous is None or previous<=stamp and
                     previous.astimezone(PT).date()==stamp.astimezone(PT).date())
                and canonical(q)==canonical(mod.parameters(scope[2],day,no)),"pending_request_mismatch")
        args=(no,raw) if brand else (raw,no)
        n,summary,rows=mod._parse(scope,day,*args,allow_pending=True)
        require(n==total and summary==totals and rows==projected and _pending_page(summary,rows),
                "pending_projection_mismatch")
        for entity in rows:
            require(len(entity)==width+9 and entity[id_at] not in seen,"pending_duplicate_identity")
            seen.add(entity[id_at])
        previous=stamp
    return tool,total


def _inventory(db, scope, first, last, skip, brand):
    """Verify ordered receipt references, content hashes and all returned links."""
    tool,mod,id_at,width=_definition(brand)
    rows=db.execute("""
        SELECT p.report_day,p.page_no,p.report_rows,p.entities,p.manifest_sha256,
               p.receipt_id,r.acquired_at,r.byte_sha256,r.attrs,
               (r.origin='lingxing-mcp' AND r.object_name=p.tool_id
                AND r.byte_sha256=encode(sha256(r.content),'hex')
                AND r.acquired_at<=r.received_at) IS TRUE
          FROM lx_source.pending_metric_page p
          LEFT JOIN lx_source.receipt r USING(store_id,receipt_id)
         WHERE p.store_id=%s AND p.sid=%s AND p.profile_id=%s AND p.tool_id=%s
           AND p.report_day BETWEEN %s AND %s AND NOT (p.report_day=ANY(%s::date[]))
         ORDER BY p.report_day,p.page_no
    """,(*scope,tool,first,last,list(skip)))
    result={}
    for day,group in groupby(rows,key=lambda r:r[0]):
        trace,entities,seen=[],[],set()
        parts=list(group)
        total=parts[0][2]
        require(first<=day<=last and day not in skip and day not in result
                and 1<=total<=mod.MAX_PAGES*mod.LENGTH and
                len(parts)==(total+mod.LENGTH-1)//mod.LENGTH,"incomplete_pending_inventory")
        start=previous=None
        for i,(_,no,n,links,signature,key,stamp,sha,attrs,ok) in enumerate(parts,1):
            require(ok and no==i and n==total and signature==parts[0][4] and
                    isinstance(links,list) and len(links)==min(mod.LENGTH,total-(no-1)*mod.LENGTH) and
                    isinstance(stamp,datetime) and stamp.utcoffset() is not None and
                    0<=(stamp.astimezone(PT).date()-day).days<=2 and (previous is None or
                    (previous<=stamp and start.astimezone(PT).date()==stamp.astimezone(PT).date())),
                    "invalid_pending_page")
            start=start or stamp
            previous=stamp
            rawsha=attrs.get("raw_sha256") if isinstance(attrs,dict) else None
            require(isinstance(rawsha,str) and _HASH.fullmatch(rawsha) and
                    canonical(attrs)==canonical(_attrs(scope,day,no,n,mod.parameters(scope[2],day,no),rawsha))
                    and digest(canonical([scope[0],"lingxing-mcp",tool,sha,attrs]))==key,
                    "invalid_pending_source")
            trace.append([no,key,_utc(stamp),_hash_links(links)])
            for row in links:
                require(isinstance(row,list) and len(row)==width and
                        isinstance(row[id_at],str) and row[id_at] not in seen,"invalid_pending_link")
                seen.add(row[id_at])
                entities.append(tuple(row))
        expected=_manifest(scope,day,tool,total,trace)
        require(len(entities)==total and expected==parts[0][4],"invalid_pending_manifest")
        result[day]=dict(pending=True,entities=entities,row_count=total,
                         capture_id=digest(canonical(["pending",expected])),
                         first_seen=start,last_seen=previous,manifest_sha256=expected)
    return result


def already_seen(db,scope,day,*,brand=False):
    """Only a complete, intact pending observation permits a short retry."""
    require(scope==bound(db),"invalid_pending_scope")
    return day in _inventory(db,scope,day,day,(),brand)


def save(db,scope,day,pages,totals,*,brand=False):
    """The caller owns the same transaction as the report lock and PT checks."""
    from psycopg.pq import TransactionStatus
    require(db.info.transaction_status==TransactionStatus.INTRANS and scope==bound(db),
            "pending_capture_scope")
    tool,total=_validate(scope,day,pages,totals,brand)
    lock=canonical([_FORMAT,*scope,tool,str(day)])
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(lock,))
        current=db.execute("SELECT clock_timestamp()").fetchone()[0]
        require(current>=pages[-1][0] and current.astimezone(PT).date()==pages[0][0].astimezone(PT).date(),
                "pending_day_changed")
        if already_seen(db,scope,day,brand=brand):
            return dict(status="pending",day=str(day),reused=True)
        trace,records=[],[]
        for no,(stamp,query,raw,items) in enumerate(pages,1):
            zipped=gzip.compress(raw,compresslevel=3,mtime=0)
            require(gzip.decompress(zipped)==raw,"pending_compression_mismatch")
            attrs=_attrs(scope,day,no,total,query,digest(raw))
            key,created=receipt(db,scope[0],"lingxing-mcp",tool,stamp,zipped,attrs)
            require(created,"pending_orphan_receipt")
            links=[r[:-9] for r in items]
            trace.append([no,key,_utc(stamp),_hash_links(links)])
            records.append((*scope,day,tool,no,key,total,canonical(links)))
        signature=_manifest(scope,day,tool,total,trace)
        with db.cursor().copy("""COPY lx_source.pending_metric_page
            (store_id,sid,profile_id,report_day,tool_id,page_no,receipt_id,report_rows,entities,manifest_sha256)
            FROM STDIN""") as dst:
            for row in records:
                dst.write_row((*row,signature))
        saved=_inventory(db,scope,day,day,(),brand).get(day)
        require(saved and saved["manifest_sha256"]==signature and
                saved["entities"]==[r[:-9] for p in pages for r in p[3]],"pending_readback_mismatch")
        require(db.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date").fetchone()
                ==(current.astimezone(PT).date(),),"pending_day_changed")
        return dict(status="pending",day=str(day),rows=total,pages=len(pages),reused=False)


def with_pending(db,ctx,profile,first,last,selected,*,brand=False):
    """Only identity-aware endpoints opt in. A sealed receipt always wins."""
    scope=ctx["store_id"],ctx["sid"],profile
    require(ctx["stage"]=="preview" and ctx["first"]<=first<=last<=ctx["last"] and
            (last-first).days<365 and all(first<=d<=last for d in selected),"pending_selection_range")
    if len(selected)==(last-first).days+1:
        return selected
    if not db.execute("SELECT to_regclass(%s) IS NOT NULL",(_HEADER,)).fetchone()[0]:
        return selected
    require(scope==bound(db),"invalid_pending_scope")
    pending=_inventory(db,scope,first,last,selected,brand)
    return {**pending,**selected}
