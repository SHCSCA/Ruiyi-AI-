"""One explicit, server-only, 28-child product observation. No release writes.

Call collect(db, day) in host_connection("check"), with no open transaction.
replay(db, day, receipt_id) verifies the original and its pinned comparison.
Neither function is a PC route or part of an automatic collection schedule.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone
import os
import re

from psycopg.pq import TransactionStatus

from lx_contract import strict_loads
import v6_focus as focus
from v6_ad_host import _product_capacity as _capacity
from v6_ad_pulse import _hour
from v6_context import current
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import receipt
from v6_lingxing_read import PRODUCT_ASIN, Reader, clean_keys
from v6_metrics import ADDITIVE, EXTRAS, PERFORMANCE, PT, RATIOS, InvalidEvidence, decimal, validate_product
from v6_pc_capture import _scope
from v6_pc_direct import LOGIN
from v6_product_parity import inspect as check_rates
from v6_read import snapshot
from v6_release import product_scope, require
from v6_store import canonical, digest, product_payload_matches


KIND="focus_product_capture_v1"
FIELDS=("amount","spend","ads_sp_cost","ad_sales_amount","acos","tacos","roas")
_POINTER="focus_product_observation_v1"
MCP_ORIGIN="lingxing-mcp"
OPENAPI_ORIGIN="lingxing-openapi"
_PROVIDERS={"mcp":MCP_ORIGIN,"openapi":OPENAPI_ORIGIN}
_OBJECTS={MCP_ORIGIN:PRODUCT_ASIN,OPENAPI_ORIGIN:PERFORMANCE}
_HASH=re.compile("[0-9a-f]{64}")
_SESSION="""
    SELECT current_database()=%s AND current_user=%s AND session_user=current_user AND NOT rolsuper
       AND current_setting('application_name')='ruiyi-ads-check'
       AND current_setting('search_path')='pg_catalog'
       AND inet_server_port()=5432 AND inet_client_addr()=inet_server_addr()
    FROM pg_catalog.pg_roles WHERE rolname=current_user
"""
_COMPARISON=f"""
    SELECT d.child_asin,d.parent_asin,o.raw_payload,{product_payload_matches()}
    FROM v6.sys_release_day r
    JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
    JOIN v6.dwd_product_performance_daily d USING(store_id,scope_id,batch_id,report_date)
    JOIN v6.ods_record o ON o.batch_id=d.batch_id AND o.page_no=d.page_no AND o.row_no=d.row_no
    WHERE r.store_id=%s AND r.scope_id=%s AND r.release_id=%s AND r.report_date=%s AND r.batch_id=%s
      AND b.first_day=r.report_date AND b.last_day=r.report_date AND b.endpoint=%s AND b.sid=%s
      AND b.currency='USD' AND b.state='checked' AND b.expected_rows=b.received_rows
      AND b.issues->'blocking'='[]'::jsonb AND b.received_at<=b.verified_at AND b.verified_at<=%s
      AND d.sid=b.sid AND d.source_scope='asin' AND d.currency_code='USD' AND d.captured_at=b.received_at
      AND d.child_asin=ANY(%s::text[])
"""


def _service(db):
    require(os.name=="posix" and db.autocommit and db.info.transaction_status==TransactionStatus.IDLE
            and db.info.dbname==DATABASE and db.info.user==LOGIN
            and db.execute(_SESSION,(DATABASE,LOGIN)).fetchone()==(True,),"not_focus_host_session")


def _clock(db):
    now=db.execute("SELECT clock_timestamp()").fetchone()[0]
    require(isinstance(now,datetime) and now.utcoffset() is not None,"invalid_focus_clock")
    return now.astimezone(timezone.utc)


def _query(sid,day):
    require(type(sid) is int and sid>0 and type(day) is date and len(focus.CHILDREN)==28,
            "invalid_focus_request")
    return dict(sids=str(sid),start_date=str(day),end_date=str(day),offset=0,length=28,
                currency_code="USD",date_type="purchase",summary_field="asin",search_field="asin",
                search_value=sorted(focus.CHILDREN),is_recently_enum=False,turn_on_summary=1)


def _scope_hash(scope):
    pairs=[[p,sorted(focus.members(p))] for p in sorted(focus.PARENTS)]
    return digest(canonical([KIND,focus.SCOPE,*scope,pairs]))


def _validate_labels(obj,sid,day):
    require(isinstance(obj,dict) and obj.get("start_date") in (None,str(day))
            and obj.get("end_date") in (None,str(day))
            and obj.get("report_date") in (None,str(day),f"{day} - {day}")
            and obj.get("currency_code") in (None,"USD")
            and obj.get("date_type") in (None,"purchase")
            and obj.get("summary_field") in (None,"asin")
            and obj.get("sid") in (None,sid,str(sid)) and obj.get("store_country") in (None,"US"),
            "invalid_focus_scope")


def _values(row,sid):
    identity=validate_product(row,sid,"USD")
    require(identity.parent in focus.PARENTS and identity.child in focus.members(identity.parent)
            and len(row["parent_asins"])==1 and isinstance(row["sids"],list)
            and row.get("asin") in (None,identity.child)
            and row.get("parent_asin") in (None,identity.parent),"invalid_focus_pair")
    return identity,{k:decimal(row[k],k,optional=k in RATIOS) for k in FIELDS}


def _shape(obj):
    # Only fixed business keys and types, even on untrusted input.
    names=("code","success","data","total","list","currency_code","sids","sid","asin","asins",
           "parent_asin","parent_asins","report_date","price_list",*ADDITIVE,*RATIOS,*EXTRAS)
    out={}
    for part in ("response","envelope","payload","row"):
        if not isinstance(obj,dict):
            break
        out[part]={k:type(obj[k]).__name__ for k in names if k in obj}
        if part=="payload":
            obj=obj["list"][0] if isinstance(obj.get("list"),list) and obj["list"] else None
        else:
            obj=obj.get("data")
    return out


def _inspect(scope,day,query,raw):
    doc=None
    try:
        shop,sid,profile=scope
        require(shop.lower()==STORE and canonical(query)==canonical(_query(sid,day)),
                "invalid_focus_request")
        require(isinstance(raw,bytes) and 0<len(raw)<16*1024**2,"invalid_focus_bytes")
        doc=strict_loads(raw)
        require(isinstance(doc,dict) and clean_keys(doc) and doc.get("success") is True
                and type(doc.get("code")) is int and doc["code"]==1,"invalid_focus_response")
        envelope=doc["data"]
        payload=envelope["data"]
        for obj in (doc,envelope,payload):
            _validate_labels(obj,sid,day)
            require(obj.get("success",True) is True and type(obj.get("code",1)) is int
                    and obj.get("code",1)==1,"invalid_focus_envelope")
        rows=payload["list"]
        require(type(payload["total"]) is int and isinstance(rows,list)
                and len(rows)==payload["total"]==len(focus.CHILDREN),"incomplete_focus_products")
        facts={}
        for row in rows:
            _validate_labels(row,sid,day)
            identity,values=_values(row,sid)
            require(identity.child not in facts,"duplicate_focus_product")
            facts[identity.child]=values
        require(set(facts)==focus.CHILDREN,"incomplete_focus_products")
        return facts
    except (ValueError,TypeError,AttributeError,KeyError,IndexError,ArithmeticError,RecursionError) as exc:
        reason=str(exc) if isinstance(exc,InvalidEvidence) else "invalid_focus_payload"
        error=InvalidEvidence(reason)
        error.shape=_shape(doc)
        raise error from None


def _comparison(db,ctx,day,facts):
    batch=ctx["batches"].get(day)
    seen=set()
    matched=Counter()
    different=Counter()
    if batch:
        rows=db.execute(_COMPARISON,(ctx["store_id"],ctx["scope_id"],ctx["release_id"],day,batch,
                        PERFORMANCE,ctx["sid"],ctx["published"],sorted(focus.CHILDREN)))
        for child,parent,raw,valid in rows:
            identity,values=_values(raw,ctx["sid"])
            require(valid is True and child not in seen and child==identity.child and parent==identity.parent,
                    "invalid_focus_reference")
            seen.add(child)
            for key,value in values.items():
                if value is not None and facts[child][key] is not None:
                    (matched if facts[child][key]==value else different)[key]+=1
    checked=sum(matched.values())+sum(different.values())
    missing=len(focus.CHILDREN)*len(FIELDS)-checked
    status="different" if different else "unavailable" if not seen else "incomplete" if missing else "matched"
    return dict(status=status,release_id=ctx["release_id"],children=len(seen),compared=checked,
                matched=sum(matched.values()),different=sum(different.values()),unavailable=missing,
                differences=dict(different))

def _context(db,scope,release=None):
    ctx=current(db,release_id=release)
    require(scope==_scope(db) and scope[:2]==(ctx["store_id"],ctx["sid"]) and scope[0].lower()==STORE
            and ctx["stage"]=="preview" and ctx["scope_id"]==product_scope(scope[1])
            and (release is None or ctx["release_id"]==release),"invalid_focus_binding")
    return ctx


def _attrs(scope,day,ctx,at,original,*,origin=MCP_ORIGIN):
    require(origin in _OBJECTS,"invalid_focus_provider")
    if origin==OPENAPI_ORIGIN:
        from v6_focus_openapi import query
    else:
        query=_query
    return dict(kind=KIND,source_kind="reference" if original else "response",
                scope_sha256=_scope_hash(scope),query=query(scope[1],day),day=str(day),
                at=at.isoformat(),release_id=ctx["release_id"],product_batch=ctx["batches"].get(day),
                original=original)


def _decode(scope,day,query,raw,origin,*,projected):
    """Dispatch exclusively on bound provenance; never reinterpret a failed envelope."""
    if origin==OPENAPI_ORIGIN:
        from v6_focus_openapi import decode
        return decode(scope,day,query,raw)
    require(origin==MCP_ORIGIN,"invalid_focus_provider")
    facts=_inspect(scope,day,query,raw)
    if not projected:
        return facts,None
    from v6_focus_project import project
    return facts,project(scope,day,query,raw)


def _verified(db,scope,day,key,now,*,direct=False,projected=False,expected_origin=None):
    require(isinstance(key,str) and _HASH.fullmatch(key),"invalid_focus_receipt_id")
    stored=db.execute("""SELECT origin,object_name,acquired_at,content,byte_sha256,attrs
           FROM lx_source.receipt WHERE store_id=%s AND receipt_id=%s""",(scope[0],key)).fetchone()
    require(stored is not None,"missing_focus_receipt")
    origin,name,at,body,sha,attrs=stored
    require(origin in _OBJECTS and (expected_origin is None or expected_origin==origin)
            and type(attrs) is dict and type(attrs.get("release_id")) is int
            and isinstance(at,datetime) and at.utcoffset() is not None and at<=now
            and 0<=(at.astimezone(PT).date()-day).days<=365 and digest(body)==sha
            and key==digest(canonical([scope[0],origin,name,sha,attrs])),"invalid_focus_receipt")
    ctx=_context(db,scope,attrs["release_id"])
    original=attrs.get("original")
    require(ctx["published"]<=at and name==(_POINTER if original else _OBJECTS[origin])
            and canonical(attrs)==canonical(_attrs(scope,day,ctx,at.astimezone(timezone.utc),original,origin=origin)),
            "invalid_focus_metadata")
    if original:
        require(not direct and original!=key and body==canonical({"original":original}).encode(),
                "invalid_focus_reference")
        stamp,raw,facts,_,_,rows=_verified(db,scope,day,original,now,direct=True,
                                           projected=projected,expected_origin=origin)
        require(_hour(stamp)<_hour(at),"invalid_focus_reference_time")
        return at,raw,facts,ctx,origin,rows
    require(original is None,"invalid_focus_reference")
    facts,rows=_decode(scope,day,attrs["query"],body,origin,projected=projected)
    return at,body,facts,ctx,origin,rows


def _read(db,scope,day,key,now,*,direct=False):
    return _verified(db,scope,day,key,now,direct=direct)[:4]


def project_receipt(db,scope,day,key,when):
    """Reverify the exact original and return the observation's own clock and origin."""
    at,_,_,_,origin,rows=_verified(db,scope,day,key,when,projected=True)
    return at,rows,origin


def _result(db,scope,day,key,now,source,expected=None,*,expected_origin=None):
    at,body,facts,ctx,origin,_=_verified(db,scope,day,key,now,expected_origin=expected_origin)
    require(expected is None or expected==body,"focus_readback_mismatch")
    return dict(day=str(day),source=source,origin=origin,provider="openapi" if origin==OPENAPI_ORIGIN else "mcp",
                receipt_id=key,at=at.astimezone(PT).isoformat(timespec="seconds"),
                rows=len(facts),intraday=at.astimezone(PT).date()==day,comparison=_comparison(db,ctx,day,facts),
                rate_check=check_rates(facts.values()))


def replay(db,day,receipt_id):
    """Verify an exact receipt. No fetch and no writes."""
    _service(db)
    require(type(day) is date,"invalid_focus_day")
    with snapshot(db):
        return _result(db,_scope(db),day,receipt_id,_clock(db),"archive")


def _latest(db,scope,day,sha=None,*,origin=MCP_ORIGIN):
    from w10_product_marker import installed,same_hour
    # Dedicated D0 receipts always contain the full provider response. They are
    # not candidates for the legacy one-direct-original-per-digest archive.
    require(origin in _OBJECTS,"invalid_focus_provider")
    clause=" AND origin=%s AND object_name=%s AND byte_sha256=%s" if sha is not None else ""
    if sha is not None and installed(db):
        clause+=""" AND NOT EXISTS(SELECT 1 FROM v6.focus_intraday_update u
               WHERE u.store_id=receipt.store_id AND u.receipt_id=receipt.receipt_id)"""
    values=(scope[0],KIND,str(day),str(day))+((origin,_OBJECTS[origin],sha) if sha is not None else ())
    rows=db.execute("""SELECT receipt_id,acquired_at FROM lx_source.receipt
            WHERE store_id=%s AND attrs->>'kind'=%s AND
            (attrs->>'day'=%s OR attrs#>>'{query,start_date}'=%s)"""+clause+
            " ORDER BY acquired_at DESC,receipt_id DESC LIMIT 2",values).fetchall()
    require(len(rows)<2 or (sha is None and (_hour(rows[0][1])>_hour(rows[1][1])
            or same_hour(db,scope,day,rows[0]))),
            "ambiguous_focus_receipt")
    return rows[0] if rows else None


def _collect(db,scope,day,reader,closing=None):
    with snapshot(db):
        ctx=_context(db,scope)
        start=_clock(db)
        age=(start.astimezone(PT).date()-day).days
        require(0<=age<=365 and ctx["published"]<=start,"invalid_focus_day")
        prior=_latest(db,scope,day)
        if closing is not None:
            from v6_focus_release import confirm_close
            require(reader is not None and closing[3]==prior and
                    (not prior or prior[1].astimezone(PT).date()==day),"focus_input_changed")
            confirm_close(db,scope,ctx,day,start,closing)
        if prior:
            key,seen=prior
            require(seen<=start,"future_focus_receipt")
            if (age>=3 and closing is None) or _hour(start)==_hour(seen):
                return _result(db,scope,day,key,start,"archive")
            _read(db,scope,day,key,start)
        _capacity(db)
    # Only the explicitly scoped product method is permitted. Never retry as
    # an unfiltered call if the provider rejects or ignores the ASIN list.
    if reader is None:
        reader=Reader()
    query,raw=reader.product_check(scope[1],day,sorted(focus.CHILDREN))
    at=_clock(db)
    require(start<=at and _hour(at)==_hour(start),"focus_hour_changed")
    # A fallback can choose its provider during the actual read. A legacy
    # reader has no marker and can only supply the strict original MCP shape.
    provider=getattr(reader,"provider","mcp")
    require(type(provider) is str and provider in _PROVIDERS,"invalid_focus_provider")
    origin=_PROVIDERS[provider]
    _decode(scope,day,query,raw,origin,projected=True)
    with db.transaction():
        current_ctx=_context(db,scope)
        require(current_ctx["batches"].get(day)==ctx["batches"].get(day)
                and _latest(db,scope,day)==prior,"focus_input_changed")
        if closing is not None:
            confirm_close(db,scope,current_ctx,day,at,closing)
        _capacity(db)
        # The observation is per hour, the bytes are shared only after an
        # exact byte-for-byte check against a verified direct observation.
        duplicate=_latest(db,scope,day,digest(raw),origin=origin)
        original=None
        if duplicate:
            original=duplicate[0]
            require(_verified(db,scope,day,original,at,direct=True,expected_origin=origin)[1]==raw,
                    "invalid_focus_duplicate")
        body=canonical({"original":original}).encode() if original else raw
        attrs=_attrs(scope,day,ctx,at,original,origin=origin)
        key,added=receipt(db,scope[0],origin,_POINTER if original else _OBJECTS[origin],at,body,attrs)
        require(added and _latest(db,scope,day)==(key,at),"focus_receipt_not_unique")
        result=_result(db,scope,day,key,at,"reference" if original else "new",raw,expected_origin=origin)
        _capacity(db)
        end=_clock(db)
        require(at<=end and _hour(end)==_hour(start),"focus_hour_changed")
        return result


def collect(db,day,*,reader=None,_closing=None):
    """One requested PT date, at most once per UTC hour on D0 through D-2."""
    _service(db)
    require(type(day) is date,"invalid_focus_day")
    scope=_scope(db)
    lock=f"ruiyi:focus-product:{scope[0]}:{day}"
    if db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(lock,)).fetchone()!=(True,):
        return dict(day=str(day),source="busy")
    try:
        return _collect(db,scope,day,reader,_closing)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                               (lock,)).fetchone()==(True,),"focus_lock_lost")
