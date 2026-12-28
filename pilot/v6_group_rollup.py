"""Seal a daily Lingxing MCP group capture without publishing OpenAPI facts."""
from __future__ import annotations

from collections import Counter
from datetime import date, timezone
from decimal import Decimal, localcontext
from pathlib import Path
import re

from lx_contract import strict_loads
from v6_context import binding
from v6_lingxing_pg import bound
from v6_lingxing_read import GROUP, business, request
from v6_metrics import PT, InvalidEvidence
from v6_release import require
from v6_store import canonical, digest


ADDITIVE = ("impressions", "clicks", "spends", "sales", "orders", "ad_units")
FIELDS = (*ADDITIVE, "cpc", "acos", "roas")
COUNTS = {"impressions", "clicks", "orders", "ad_units"}
CHANNEL = {"sp": "SP", "sb": "SB", "hsa": "SB", "sbv": "SBV", "sd": "SD"}
_NUM = re.compile(r"-?[0-9]{1,24}(?:\.[0-9]{1,18})?")
_HASH = re.compile("[a-f0-9]{64}")

_CAPTURE = """
    SELECT c.filters,c.status,c.expected,c.page_count,c.first_seen,c.last_seen,
           c.reviewed_at<=statement_timestamp() AND c.last_seen<=c.reviewed_at,
           (SELECT count(*) FROM lx_source.ad_row a
             WHERE a.store_id=c.store_id AND a.capture_id=c.capture_id)
    FROM lx_source.ad_capture c
    WHERE c.store_id=%s AND c.sid=%s AND c.profile_id=%s AND c.capture_id=%s
      AND c.tool_id=%s AND c.first_day=%s AND c.last_day=%s
"""
# Return each original just once. Compare JSONB with every projection inside PG
# so keys, ordinals, missing fields and the numeric type are checked in situ.
_PAGES = """
    WITH pages AS MATERIALIZED (
        SELECT p.*,s.content,s.byte_sha256,s.acquired_at,s.attrs,
               convert_from(s.content,'UTF8')::jsonb #> '{data,data}' AS items
        FROM lx_source.ad_page p
        JOIN lx_source.receipt s USING(store_id,receipt_id)
        WHERE p.store_id=%s AND p.capture_id=%s AND s.origin='lingxing-mcp' AND s.object_name=%s
    )
    SELECT p.page_no,p.row_count,p.receipt_id,p.content,p.byte_sha256,p.acquired_at,p.attrs,
           r.exact,r.identities
    FROM pages p CROSS JOIN LATERAL (
        SELECT coalesce(bool_and((a.receipt_id=p.receipt_id AND a.row_no>=2
                   AND a.raw_payload=p.items->(a.row_no-1)) IS TRUE),true) AS exact,
               coalesce(jsonb_agg(jsonb_build_array(a.row_no,a.object_key,a.campaign_id,a.group_id)
                          ORDER BY a.row_no),'[]'::jsonb) AS identities
        FROM lx_source.ad_row a
        WHERE a.store_id=p.store_id AND a.capture_id=p.capture_id AND a.page_no=p.page_no
    ) r ORDER BY p.page_no
"""
_BATCH_COLS = ("store_id,sid,profile_id,report_day,capture_id,scope_kind,campaign_ids,status,"
               "row_count,page_count,ad_types,summary,detail_totals,differences,first_seen,last_seen")
_ITEM_COLS = ("store_id,capture_id,report_day,page_no,row_no,campaign_id,group_id,ad_type,"
              "campaign_name,name," + ",".join(FIELDS))


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('lx_source.group_schema',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf8"))


def _values(raw):
    result = {}
    for name in FIELDS:
        val = raw.get(name)
        if val in (None, "", "-", "--", "—"):
            result[name] = None
            continue
        require(type(val) in (str, int, Decimal) and _NUM.fullmatch(str(val)), "invalid_group_number")
        number = Decimal(val)
        if name in COUNTS:
            require(number == number.to_integral_value() and -(2**63) <= number < 2**63,
                    "invalid_group_count")
            number = int(number)
        # ACOS from this report is already in percentage points.
        result[name] = number
    return result


def _scope(scope, day, filters):
    require(isinstance(filters, dict) and filters.get("sort_field") in ("spends","impressions")
            and filters.get("sort_type")=="desc", "invalid_group_filter")
    args = {"sort_field":filters["sort_field"]}
    if "campaign_id" in filters:
        args["campaign_id"] = filters["campaign_id"]
    expected = request(GROUP,scope[2],day,day,**args)
    del expected["page"]
    require(canonical(expected)==canonical(filters), "invalid_group_filter")
    return filters.get("campaign_id", [])


def _receipt(scope, day, key, capture, pages):
    require(capture is not None, "missing_group_capture")
    shop,_,profile = scope
    filters,status,count,n,first,last,valid,stored = capture
    campaigns = _scope(scope,day,filters)
    require(valid and day<=first.astimezone(PT).date() and first<=last
            and count==stored and n==max(1,(count+199)//200)
            and status==("checked" if count else "empty"), "invalid_group_capture")
    detail = []
    totals = []
    seen,trace = set(),[]
    for page in pages:
        no,size,oid,content,sha,at,attrs,exact,identities = page
        stamp = at.astimezone(timezone.utc).isoformat()
        require(no==len(trace)+1 and no<=n and size==min(200,count-len(detail))
                and (first<=at<=last) and (no!=1 or at==first) and (no!=n or at==last)
                and (not trace or trace[-1][0]<=stamp)
                and digest(content)==sha and attrs==dict(query=dict(filters,page=no),at=stamp)
                and oid==digest(canonical([shop,"lingxing-mcp",GROUP,sha,attrs]))
                and exact is True and size==len(identities), "invalid_group_page")
        trace.append([stamp,sha])
        doc = strict_loads(content)
        require(isinstance(doc,dict) and doc.get("success") is True and type(doc.get("code")) is int
                and doc["code"]==1, "invalid_group_envelope")
        data=doc.get("data")
        records=business(data,GROUP,shop,profile,day,day)
        raw=data["data"]
        require(type(data["code"]) is int and data["recordsFiltered"]==count and len(records)==size
                and (len(raw)==size+1 or not count and not raw), "invalid_group_rows")
        if raw:
            require(all(raw[0].get(k) is None for k in ("campaign_id","ad_group_id","profile_id","key")),
                    "invalid_group_summary")
            totals.append(_values(raw[0]))
        for i,(record,ident) in enumerate(zip(records,identities,strict=True),2):
            ordinal,obj,cid,gid,row=record
            require(list(record[:4])==ident and ordinal==i and obj not in seen
                    and (not campaigns or cid in campaigns), "invalid_group_projection")
            channel=row.get("sponsored_type")
            require(isinstance(channel,str) and channel.lower() in CHANNEL
                    and all(row.get(k) is None or isinstance(row[k],str) for k in ("campaign_name","name"))
                    and row.get("currency_code") in (None,"USD")
                    and row.get("report_date") in (None,str(day),filters["report_date"]),
                    "invalid_group_identity")
            seen.add(obj)
            detail.append((shop,key,day,no,ordinal,cid,gid,CHANNEL[channel.lower()],
                           row.get("campaign_name"),row.get("name"),*_values(row).values()))
    require(len(detail)==count and len(trace)==n
            and key==digest(canonical([*scope,GROUP,filters,trace])), "group_manifest_mismatch")
    return campaigns,detail,totals


def _compare(rows, summaries):
    # Every page carries the same profile or campaign-slice total. Never add
    # page totals. The three non-additive values are the source's own ratios.
    summary=summaries[0] if summaries else {}
    if not rows:
        require(all(summary.get(k) in (0,None) for k in ADDITIVE), "nonempty_group_summary")
        return "empty",{},[]
    require(bool(summaries), "missing_group_summary")
    diff=[]
    totals={}
    incomplete=False
    with localcontext() as ctx:
        ctx.prec=64
        for i,name in enumerate(ADDITIVE):
            values=[r[-len(FIELDS)+i] for r in rows]
            totals[name]=None if None in values else sum(values)
            if summary[name] is None or totals[name] is None:
                incomplete=True
                diff.append(dict(field=name,reason="unavailable"))
            elif summary[name]!=totals[name]:
                diff.append(dict(field=name,reason="sum",detail=totals[name],reported=summary[name]))
    for page,other in enumerate(summaries[1:],2):
        for name in FIELDS:
            if other[name]!=summary[name]:
                diff.append(dict(field=name,reason="page_total_changed",page=page))
    return ("incomplete" if incomplete else "different" if diff else "matched"),totals,diff


def _write(db,scope,day,key,cap,rows,campaigns,summaries):
    status,totals,diff=_compare(rows,summaries)
    channels=dict(Counter(row[7] for row in rows))
    kind="campaigns" if campaigns else "profile"
    ident=(scope[0],key)
    expected=(*scope,day,key,kind,campaigns,status,len(rows),cap[3],channels,
              summaries[0] if summaries else {},totals,diff,cap[4],cap[5])
    args=(*expected[:10],*(canonical(v) for v in expected[10:14]),*expected[14:])
    added=db.execute(f"""INSERT INTO lx_source.group_batch({_BATCH_COLS})
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s)
        ON CONFLICT (store_id,capture_id) DO NOTHING RETURNING capture_id""",args).fetchone()
    if added and rows:
        with db.cursor().copy(f"COPY lx_source.group_item({_ITEM_COLS}) FROM STDIN") as cursor:
            for row in rows:
                cursor.write_row(row)
    where=" WHERE store_id=%s AND capture_id=%s"
    meta=db.execute(f"SELECT {_BATCH_COLS} FROM lx_source.group_batch"+where,ident).fetchone()
    facts=db.execute(f"SELECT {_ITEM_COLS} FROM lx_source.group_item"+where+
                     " ORDER BY page_no,row_no",ident).fetchall()
    require(meta==expected and facts==rows,"group_readback_mismatch")
    return dict(status=status,scope_kind=kind,rows=len(rows),pages=cap[3],ad_types=channels,
                difference_count=len(diff),reused=not added)


def seal(db,scope,day,capture_id):
    """Read an exact complete receipt and append its projection in a caller-owned transaction."""
    from psycopg.pq import TransactionStatus
    require(db.info.transaction_status==TransactionStatus.INTRANS, "capture_transaction_required")
    require(type(day) is date and isinstance(capture_id,str) and _HASH.fullmatch(capture_id),
            "invalid_group_request")
    with db.transaction():
        ctx=binding(db)
        require(scope==bound(db) and scope[:2]==(ctx["store_id"],ctx["sid"]) and ctx["stage"]=="preview",
                "store_not_authorized")
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("lx-group:"+capture_id,))
        cap=db.execute(_CAPTURE,(*scope,capture_id,GROUP,day,day)).fetchone()
        pages=db.execute(_PAGES,(scope[0],capture_id,GROUP))
        try:
            campaigns,rows,summaries=_receipt(scope,day,capture_id,cap,pages)
        except InvalidEvidence:
            raise
        except (TypeError, ValueError, KeyError, ArithmeticError) as exc:
            raise InvalidEvidence("invalid_group_receipt") from None
        return _write(db,scope,day,capture_id,cap,rows,campaigns,summaries)
