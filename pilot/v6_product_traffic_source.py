"""Read one pilot child's original traffic fields without changing frozen facts.

The caller owns the release-pinned repeatable read. Legacy observations are
resolved at an exact ODS position. A manual approval changes the source clock
only for the children that were actually replaced.
"""
from datetime import date, datetime, timezone
from typing import NamedTuple
import re

from psycopg import Error as DatabaseError

from lx_contract import strict_loads
import v6_focus as focus
import v6_focus_capture as capture
import v6_focus_openapi as api
from v6_focus_release import _verify_dates
from v6_group_sources import _verified
from v6_lingxing_pg import bound
from v6_deployment import STORE, DATABASE
from v6_metrics import PERFORMANCE, PT, InvalidEvidence, decimal, identity
from v6_product_rolling_trail import _wire_rows
from v6_review_history import _HISTORY
from v6_release import product_scope, require
from v6_store import canonical, digest, product_payload_matches


FIELDS = ("sessions", "sessions_mobile", "sessions_total", "page_views", "page_views_mobile",
          "page_views_total", "cvr", "volume_cvr", "ad_cvr", "order_items", "volume",
          "ad_order_quantity", "clicks")
_RATES = {"cvr", "volume_cvr", "ad_cvr"}
_MAPPED = tuple(k for k in FIELDS if k not in ("sessions", "page_views", "cvr"))
_COLUMNS = (*_MAPPED, "amount", "spend", "ad_sales_amount", "acos", "tacos", "roas")
_MANUAL = "focus_manual_product_v1"
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

# Predecessors are requested only after an approved, version-visible history
# edge has been proved. Never load a legacy envelope or a sibling's ODS row.
_ROWS = f"""
    SELECT w.day, w.bid, b.received_at, b.source_kind, t.attrs->>'kind',
           d.page_no,d.row_no,d.seller_skus,
           d.raw_payload->>'_prior_batch', d.raw_payload->'_review_source_row',
           d.raw_payload->>'_focus_row_sha256',
           CASE WHEN o.legacy_release_id IS NOT NULL AND {product_payload_matches("d","a")}
                THEN a.raw_payload::text END,
           {','.join('d.'+name for name in _COLUMNS)}
    FROM unnest(%(days)s::date[],%(keys)s::text[]) w(day,bid)
    JOIN v6.focus_manifest m ON m.release_id=%(release)s AND m.store_id=%(store)s
       AND m.sid=%(sid)s AND m.scope_id=%(scope)s AND m.manifest_sha256=%(signature)s
       AND m.published_at=%(published)s AND m.published_at<=statement_timestamp()
       AND m.first_day=%(first)s AND m.last_day=%(last)s AND m.effective_day=%(effective)s
       AND m.legacy_release_id=%(anchor)s AND m.product_received_at=%(latest)s
       AND w.day BETWEEN m.first_day AND m.last_day
    JOIN v6.focus_origin o ON o.store_id=%(store)s AND o.scope_id=%(scope)s AND o.sid=%(sid)s
       AND o.report_date=w.day AND o.batch_id=w.bid AND o.verified_at<=%(published)s
    JOIN v6.focus_batch b ON b.store_id=o.store_id AND b.scope_id=o.scope_id
       AND b.sid=o.sid AND b.batch_id=w.bid AND b.first_day=w.day AND b.last_day=w.day
       AND b.received_at=o.received_at AND b.received_at<=b.verified_at AND b.verified_at<=%(published)s
       AND b.currency='USD' AND b.state='checked' AND b.issues->'blocking'='[]'::jsonb
       AND b.received_rows=b.expected_rows AND b.received_rows=28
    CROSS JOIN LATERAL (
        SELECT x.* FROM v6.focus_product_daily x
        WHERE x.store_id=o.store_id AND x.scope_id=o.scope_id AND x.sid=o.sid
          AND x.report_date=w.day AND x.batch_id=w.bid AND x.child_asin=%(child)s
          AND x.parent_asin=%(parent)s AND x.currency_code='USD' AND x.source_scope='asin'
          AND x.captured_at=o.received_at OFFSET 0
    ) d
    LEFT JOIN lx_source.receipt t ON t.store_id=o.store_id AND t.receipt_id=o.receipt_id
    LEFT JOIN LATERAL (
        SELECT r.raw_payload FROM v6.ods_record r
        WHERE o.legacy_release_id IS NOT NULL AND r.batch_id=w.bid AND r.page_no=d.page_no
          AND r.row_no=d.row_no AND r.raw_payload#>>'{{asins,0,asin}}'=%(child)s OFFSET 0
    ) a ON true
"""
_MANUAL_EDGES = f"""
    WITH history(day,bid,prior,version,checkpoint,checked,stamp,old,reviewed,changes)
        AS MATERIALIZED ({_HISTORY})
    SELECT h.day,h.bid,h.prior,h.version,h.checked,h.old,h.reviewed,h.changes,
           t.attrs->>'prior_batch_id',encode(sha256(t.content),'hex')=t.byte_sha256
    FROM history h JOIN lx_source.receipt t ON t.store_id=%(store)s AND t.receipt_id=h.bid
         AND t.acquired_at=h.checked AND t.origin='lingxing-openapi'
         AND t.attrs->>'kind'='focus_manual_product_v1'
    WHERE h.checkpoint=-1 AND h.checked=h.stamp
"""
_RECEIPTS = """
    WITH requested(day,bid) AS (SELECT * FROM unnest(%(days)s::date[],%(keys)s::text[])),
    wanted(day,bid) AS (
        SELECT day,bid FROM requested
        UNION
        SELECT r.day,t.attrs->>'original' FROM requested r JOIN lx_source.receipt t
            ON t.store_id=%(store)s AND t.receipt_id=r.bid
           AND t.attrs->>'kind'='focus_product_capture_v1' AND t.attrs->>'day'=r.day::text
    )
    SELECT w.day,t.receipt_id,t.origin,t.object_name,t.acquired_at,t.content,t.byte_sha256,t.attrs,d.batch_id
    FROM wanted w JOIN lx_source.receipt t ON t.store_id=%(store)s AND t.receipt_id=w.bid
       AND t.attrs->>'day'=w.day::text AND t.acquired_at<=%(published)s
    LEFT JOIN v6.sys_release_day d ON d.store_id=t.store_id AND d.scope_id=%(legacy)s
       AND d.release_id=(t.attrs->>'release_id')::bigint AND d.report_date=w.day
"""


class _Row(NamedTuple):
    day: date
    bid: str
    at: datetime
    source: str
    kind: str | None
    page: int
    ordinal: int
    skus: list
    prior: str | None
    review_row: int | None
    fingerprint: str | None
    original: str | None
    measures: tuple


def _check(valid):
    require(valid,"invalid_product_traffic_source")


def _utc(t):
    _check(isinstance(t,datetime) and t.utcoffset() is not None)
    return t.astimezone(timezone.utc)


def _number(value,key):
    if value is None or value=="":
        return None
    _check(not isinstance(value,str) or _NUMBER.fullmatch(value))
    number=decimal(value,key)
    _check(number>=0 and number.adjusted()<30 and number.as_tuple().exponent>=-30)
    if key in _RATES:
        return number
    _check(number==number.to_integral_value() and number<2**63)
    return int(number)


def _values(raw):
    result={k:_number(raw.get(k),k) for k in FIELDS}
    for key in ("sessions","page_views"):
        direct=result[key]
        legacy=_number(raw.get(key+"_browser"),key)
        # No alias or arithmetic fallback. A conflicting schema is not a
        # supported explanation for a difference between a part and a total.
        _check(legacy is None or legacy==direct)
        mobile,total=result[key+"_mobile"],result[key+"_total"]
        if None not in (direct,mobile,total):
            _check(direct+mobile==total)
    return result


def _rows(db,params,positions):
    out={}
    for parts in db.execute(_ROWS,dict(params,days=[d for d,_ in positions],keys=[b for _,b in positions])):
        row=_Row(*parts[:12],tuple(parts[12:]))
        key=(row.day,row.bid)
        _check(key in positions and key not in out and capture._HASH.fullmatch(row.bid)
               and type(row.page) is type(row.ordinal) is int and row.page>=1 and row.ordinal>=1
               and row.source in ("response","lingxing_openapi","lingxing_mcp")
               and _utc(row.at)<=params["published"] and len(row.measures)==len(_COLUMNS))
        if row.source=="response":
            _check(row.kind is None and row.original is not None)
        else:
            _check(row.page==1 and row.ordinal<=28 and row.kind in (capture.KIND,_MANUAL)
                   and row.original is None and capture._HASH.fullmatch(row.fingerprint))
        if row.kind!=_MANUAL:
            _check(row.prior is row.review_row is None)
        out[key]=row
    _check(out.keys()==positions)
    return out


def _resolve(db,params,initial):
    """Resolve inherited siblings against the approved ancestor chain in bulk."""
    manual=[key for key,row in initial.items() if row.kind==_MANUAL]
    if not manual:
        return initial
    child=params["child"]
    args=dict(params,days=[d for d,_ in manual],keys=[b for _,b in manual],children=[child])
    edges={}
    for d,bid,old,ver,at,prior_at,covered,changes,pointer,valid in db.execute(_MANUAL_EDGES,args):
        _check((d,bid) not in edges and valid is True and bid!=old==pointer
               and focus.MIN_RELEASE<=ver<=params["release"] and _utc(prior_at)<=_utc(at)<=params["published"]
               and isinstance(changes,dict) and changes.keys()<=set(covered)<={child})
        edges[d,bid]=(old,ver,at,prior_at,child in changes)
    parents={(d,edge[0]) for (d,_),edge in edges.items() if not edge[-1]}
    known={**initial,**(_rows(db,params,parents) if parents else {})}
    selected=dict(initial)
    for key in manual:
        row=initial[key]
        ceiling=params["release"]+1
        while row.kind==_MANUAL:
            prior,version,at,old,changed=edges[row.day,row.bid]
            _check(version<ceiling and row.at==at and row.source=="lingxing_openapi")
            if changed:
                _check(row.prior is None and type(row.review_row) is int and row.review_row>0)
                break
            _check(row.prior==prior and row.review_row is None)
            parent=known[row.day,prior]
            _check(parent.at==old and row.measures==parent.measures and row.skus==parent.skus)
            row,ceiling=parent,version
        selected[key]=row
    return selected

def _manual_rows(scope,day,attrs,body):
    query=attrs["query"]
    chosen=query["search_value"]
    _check(capture._HASH.fullmatch(attrs["job_id"]) and capture._HASH.fullmatch(attrs["prior_batch_id"]))
    if len(chosen)==1:
        parent,child=None,chosen[0]
    else:
        parent,=[p for p in focus.PARENTS if sorted(focus.members(p))==chosen]
        child=None
    api.manual_decode(scope,day,query,body,parent=parent,child=child)
    return strict_loads(body)["data"]["list"]


def _receipts(db,scope,params,rows):
    requested={(r.day,r.bid):r for r in rows if r.kind}
    if not requested:
        return {}
    args=dict(params,days=[d for d,_ in requested],keys=[b for _,b in requested],
              legacy=product_scope(scope[1]))
    receipts={}
    for day,bid,origin,name,stamp,body,sha,attrs,old in db.execute(_RECEIPTS,args):
        key=day,bid
        at=_utc(stamp)
        _check(key not in receipts and origin in capture._OBJECTS and type(body) is bytes
               and digest(body)==sha and type(attrs) is dict and attrs["day"]==str(day)
               and digest(canonical([scope[0],origin,name,sha,attrs]))==bid
               and at<=params["published"] and 0<=(at.astimezone(PT).date()-day).days<=365)
        if attrs["kind"]==_MANUAL:
            _check(key in requested and requested[key].kind==_MANUAL
                   and origin==capture.OPENAPI_ORIGIN and name==PERFORMANCE)
        else:
            legacy=dict(release_id=attrs["release_id"],batches={day:old})
            pointer=attrs["original"]
            _check(type(attrs["release_id"]) is int and 0<attrs["release_id"]<focus.MIN_RELEASE
                   and canonical(attrs)==canonical(capture._attrs(scope,day,legacy,at,pointer,origin=origin)))
            if pointer is not None:
                _check(key in requested and name==capture._POINTER and capture._HASH.fullmatch(pointer)
                       and body==canonical({"original":pointer}).encode())
            else:
                _check(name==capture._OBJECTS[origin])
        receipts[key]=(at,origin,attrs,body)
    result={}
    for key,row in requested.items():
        at,origin,attrs,body=receipts[key]
        _check(row.kind==attrs["kind"] and _utc(row.at)==at and origin.replace("-","_")==row.source)
        if row.kind==_MANUAL:
            records=_manual_rows(scope,row.day,attrs,body)
            position=row.review_row
        else:
            if attrs["original"] is not None:
                previous,source,attrs,body=receipts[row.day,attrs["original"]]
                _check(origin==source and attrs["kind"]==capture.KIND and attrs["original"] is None
                       and capture._hour(previous)<capture._hour(at))
            records=_wire_rows(scope,row.day,attrs["query"],body,origin)
            position=row.ordinal
        _check(type(position) is int and 1<=position<=len(records)
               and {r["asins"][0]["asin"] for r in records}==set(attrs["query"]["search_value"]))
        raw=records[position-1]
        _check(digest(canonical(raw))==row.fingerprint)
        result[key]=raw
    return result


def _read(db,ctx,start,end,child):
    _verified(ctx)
    _check(db.info.dbname==DATABASE and ctx["store_id"].lower()==STORE
           and ctx["scope_id"]==focus.data_scope(ctx["sid"])
           and type(ctx["release_id"]) is int and focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE
           and type(start) is type(end) is date and ctx["first"]<=start<=end<=ctx["last"]
           and (end-start).days<366 and ctx["last"]==_utc(ctx["published"]).astimezone(PT).date()
           and type(child) is str and child in focus.CHILDREN)
    scope=bound(db)
    _check(scope[:2]==(ctx["store_id"],ctx["sid"]))
    parent,=[p for p in focus.PARENTS if child in focus.members(p)]
    params=dict(store=scope[0],sid=scope[1],scope=ctx["scope_id"],child=child,parent=parent,
                first=ctx["first"],last=ctx["last"],effective=ctx["effective_day"],
                anchor=ctx["legacy_release_id"],latest=_utc(ctx["product_received_at"]),
                signature=ctx["manifest_sha256"],release=ctx["release_id"],published=_utc(ctx["published"]))
    facts=_verify_dates(db,ctx,start,end)
    positions={(d,bid) for d,bid,*_ in facts}
    _check(len(positions)==(end-start).days+1 and len({bid for d,bid in positions})==len(positions))
    initial=_rows(db,params,positions)
    for day,bid,stamp,_,source,*rest in facts:
        item=initial[day,bid]
        _check(item.source==source and _utc(item.at)==_utc(stamp))
    chosen=_resolve(db,params,initial)
    originals=_receipts(db,scope,params,chosen.values())
    out=[]
    for day,bid in sorted(positions):
        row=chosen[day,bid]
        raw=originals[day,row.bid] if row.kind else strict_loads(row.original)
        capture._validate_labels(raw,scope[1],day)
        ident=identity(raw,scope[1],"USD")
        _check((ident.child,ident.parent)==(child,parent) and list(ident.skus)==row.skus
               and raw.get("asin") in (None,child) and raw.get("parent_asin") in (None,parent))
        for k,expected in zip(_COLUMNS,row.measures,strict=True):
            val=raw.get(k)
            _check(expected==(None if val is None or val=="" else decimal(val,k)))
        out.append(dict(day=day,source="mcp" if row.source=="lingxing_mcp" else "openapi",
                        received_at=_utc(row.at),values=_values(raw)))
    return out


def read(db,ctx,start,end,child):
    """No partial result: an unverified receipt invalidates the requested window."""
    try:
        return _read(db,ctx,start,end,child)
    except (DatabaseError,ValueError,TypeError,KeyError,IndexError,AttributeError,
            ArithmeticError,RecursionError):
        raise InvalidEvidence("invalid_product_traffic_source") from None
