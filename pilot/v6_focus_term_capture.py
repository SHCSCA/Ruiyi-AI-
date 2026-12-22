"""Read-only, one-day comparison of parent-filtered MCP search term rows.

Call focus.enable() in a dedicated host_connection("check") process. The
provider filters *groups*. It does not attribute a query to an ASIN.
No raw terms, IDs, original bytes or upstream error text leave this probe.
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from time import sleep

from lx_contract import strict_loads
import v6_focus as focus
import v6_lingxing_read as wire
from v6_ad_host import _capacity
from v6_campaigns import Options
from v6_focus_capture import _clock, _context, _service
from v6_group_rollup import FIELDS, _compare, _values
from v6_mcp_terms import _period
from v6_metrics import InvalidEvidence, PT
from v6_pc_capture import _scope
from v6_product_terms import focus_links
from v6_read import snapshot
from v6_release import require
from v6_store import canonical
from v6_term_seal import _ITEM, _item


_PAGES=15
_SIZE=200
_BYTES=24*1024**2
_SAFE_ERRORS={
    "not_focus_host_session","invalid_focus_term_query","invalid_focus_term_bytes",
    "invalid_focus_term_scope","invalid_focus_term_ad","invalid_focus_term_response",
    "invalid_focus_term_count","invalid_focus_term_header","invalid_focus_term_reference",
    "invalid_focus_term_identity","invalid_focus_term_projection","invalid_focus_term_release",
    "invalid_focus_term_link","invalid_focus_term_binding","invalid_focus_term_day",
    "focus_term_page_drift","focus_term_header_drift","duplicate_focus_term",
    "focus_term_totals_mismatch","focus_term_reference_changed","mcp_connection_failed",
    "mcp_tool_unavailable","mcp_non_json_response",
}
_ROWS=f"""
    SELECT {','.join('i.'+k for k in _ITEM.split(','))},a.object_key,a.raw_payload::text,
           (a.receipt_id=p.receipt_id AND a.campaign_id=i.campaign_id
            AND a.group_id=i.group_id AND i.row_no BETWEEN 2 AND p.row_count+1) IS TRUE
    FROM unnest(%s::text[],%s::text[]) AS g(cid,gid)
    JOIN lx_source.term_item i ON i.campaign_id=g.cid AND i.group_id=g.gid
      AND i.store_id=%s AND i.capture_id=%s AND i.ad_type='SP'
    LEFT JOIN lx_source.ad_row a USING(store_id,capture_id,page_no,row_no)
    LEFT JOIN lx_source.ad_page p USING(store_id,capture_id,page_no)
    LIMIT %s
"""


def _query(profile,day,page):
    require(focus.active() and len(focus.PARENTS)==4 and focus.PARENTS==focus.PAIRS.keys()
            and len(focus.CHILDREN)==28 and type(page) is int and 1<=page<=_PAGES,
            "invalid_focus_term_query")
    return dict(wire.request(wire.TERM,profile,day,day,page=page),parent_asin=sorted(focus.PARENTS))


def _contract(schema,query):
    if not isinstance(schema,dict) or not isinstance(schema.get("properties"),dict):
        return "invalid_input_schema"
    props=schema["properties"]
    if "parent_asin" not in props:
        return "parent_filter_missing"
    field=props["parent_asin"]
    if not isinstance(field,dict) or field.get("type")!="array":
        return "parent_filter_not_array"
    items=field.get("items",{})
    if not isinstance(items,dict) or items.get("type","string")!="string":
        return "parent_filter_item_type"
    lo,hi=field.get("minItems",0),field.get("maxItems",4)
    if type(lo) is not int or type(hi) is not int or not lo<=4<=hi:
        return "parent_filter_length"
    required=schema.get("required")
    if not isinstance(required,list) or not all(isinstance(k,str) for k in required) or not (
            {"report_date","profile_ids"}<=set(required)<=query.keys()):
        return "required_parameters_changed"
    if not query.keys()<=props.keys():
        return "unsupported_request_parameter"


def _send(reader,profile,day,page,query):
    # Deliberately no Reader.fetch fallback. Its contract excludes parent_asin.
    require(canonical(query)==canonical(_query(profile,day,page)),"invalid_focus_term_query")
    raw,_=reader._tool("action",dict(toolId=wire.TERM,params=query))
    require(isinstance(raw,bytes) and 0<len(raw)<=16*1024**2,"invalid_focus_term_bytes")
    return raw


def _labels(scope,day,row):
    shop,sid,profile=scope
    require(isinstance(row,dict) and row.get("report_date") in (None,str(day),f"{day} - {day}")
            and row.get("currency_code") in (None,"USD") and row.get("store_country") in (None,"US")
            and (row.get("store_name") is None or str(row["store_name"]).lower()==shop.lower())
            and (row.get("sid") is None or str(row["sid"])==str(sid))
            and (row.get("profile_id") is None or str(row["profile_id"])==profile),
            "invalid_focus_term_scope")


def _identity(record):
    # business() binds date, raw query (without normalization), channel,
    # campaign, group, keyword/target ID and both match types.
    raw=record[-1]
    ad=raw.get("ad_id")
    require(ad is None or type(ad) in (str,int) and str(ad).strip(),"invalid_focus_term_ad")
    return record[1],str(ad) if ad is not None else None


def _parse(scope,day,page,raw):
    body=strict_loads(raw)
    require(isinstance(body,dict) and wire.clean_keys(body) and body.get("success") is True
            and type(body.get("code")) is int and body["code"]==1,"invalid_focus_term_response")
    data=body["data"]
    for envelope in (body,data):
        _labels(scope,day,envelope)
        profiles=envelope.get("profile_ids")
        parents=envelope.get("parent_asin")
        require((profiles is None or profiles in ([scope[2]],[int(scope[2])]))
                and (parents is None or isinstance(parents,list) and sorted(parents)==sorted(focus.PARENTS)),
                "invalid_focus_term_scope")
    rows=wire.business(data,wire.TERM,scope[0],scope[2],day,day)
    count=data["recordsFiltered"]
    entries=data["data"]
    require(type(data.get("code")) is int and len(rows)==min(_SIZE,count-(page-1)*_SIZE)
            and (len(entries)==len(rows)+1 or not entries and not count),"invalid_focus_term_count")
    for x in entries:
        _labels(scope,day,x)
    if entries:
        require(all(entries[0].get(k) is None for k in ("profile_id","key","campaign_id","ad_group_id","query")),
                "invalid_focus_term_header")
    return count,rows,_values(entries[0]) if entries else None


def _baseline(db,scope,day,selected,groups):
    # Only read the proved SP group pairs from the prior sealed observation.
    # Verify the saved identity and the nine projected values against ad_row.
    capture=selected[0]
    pairs=sorted(groups)
    args=([k[0] for k in pairs],[k[1] for k in pairs],scope[0],capture,_PAGES*_SIZE+1)
    result={}
    for row in db.execute(_ROWS,args):
        item=row[:-3]
        key,source,valid=row[-3:]
        require(valid is True and item[:2]==(scope[0],capture) and item[4]=="SP"
                and (item[5],item[7]) in groups,"invalid_focus_term_reference")
        x=strict_loads(source)
        _labels(scope,day,x)
        data=dict(success=True,code=1,recordsFiltered=1,data=[x])
        records=wire.business(data,wire.TERM,scope[0],scope[2],day,day)
        require(len(records)==1 and records[0][1]==key,"invalid_focus_term_identity")
        rec=(item[3],*records[0][1:])
        ident=_identity(rec)
        require(ident not in result and item==_item(scope[0],capture,item[2],rec),
                "invalid_focus_term_projection")
        result[ident]=item[-len(FIELDS):]
    return result


def _pin(db,scope,day,now,release=None):
    ctx=_context(db,scope,release)
    require(ctx["published"]<=now and ctx["closed_through"] and ctx["first"]<=day<=ctx["closed_through"]
            and ctx["batches"].get(day),"invalid_focus_term_release")
    links,_,_=focus_links(db,ctx,scope[2],[day],Options(profile_id=scope[2],ad_type="SP"))
    groups={}
    for (d,cid,gid),(all_children,active) in links.items():
        require(d==day and active and set(active)<=set(all_children)<=focus.CHILDREN,
                "invalid_focus_term_link")
        groups[cid,gid]=(tuple(all_children),tuple(active))
    selected=_period(db,scope,[day]).get(day)
    return ctx["release_id"],ctx["batches"][day],groups,selected


def _guard(db,scope,day,start):
    _service(db)
    _capacity(db)
    require(focus.active() and _scope(db)==scope,"invalid_focus_term_binding")
    now=_clock(db)
    today=now.astimezone(PT).date()
    require(type(day) is date and (today-day).days in (1,2)
            and start<=now and start.astimezone(PT).date()==today,"invalid_focus_term_day")
    return now


def _result(remote,local,excluded,shared,groups):
    common=remote.keys() & local.keys()
    missing=len(local)-len(common)
    extra=len(remote)-len(common)
    different=sum(remote[k]!=local[k] for k in common)
    fields=Counter(field for k in common for field,x,y in zip(FIELDS,remote[k],local[k],strict=True) if x!=y)
    status=("different" if different or missing or extra else "unproven_groups" if excluded
            else "matched" if common else "no_comparable_rows")
    return dict(status=status,eligible_rows=len(remote),reference_rows=len(local),eligible_groups=len(groups),
                excluded_rows=excluded,shared_groups=len(shared),matched_rows=len(common)-different,
                missing_rows=missing,extra_rows=extra,different_rows=different,different_fields=dict(fields))


def _probe(db,day,reader):
    _service(db)
    scope=_scope(db)
    start=_clock(db)
    now=_guard(db,scope,day,start)
    first=_query(scope[2],day,1)
    base=dict(day=str(day),basis="parent_filtered_ad_groups",asin_attribution=False,pages=0)
    with snapshot(db):
        pin=_pin(db,scope,day,now)
        release,_,groups,selected=pin
        if not groups or not selected or selected[4] not in ("ready","empty") or selected[2]>now:
            return dict(base,status="reference_unavailable")
        local=_baseline(db,scope,day,selected,groups)
        if len(local)>_PAGES*_SIZE:
            return dict(base,status="reference_limit")
    if reader is None:
        reader=wire.Reader()
    reason=_contract(reader.schema(wire.TERM),first)
    if reason:
        return dict(base,status="incompatible",reason=reason)
    remote,used,shared={},set(),set()
    ids,keys,objects=set(),set(),set()
    headers,details=[],[]
    total=None
    size=excluded=0
    for no in range(1,_PAGES+1):
        if no>1:
            sleep(1)
        now=_guard(db,scope,day,now)
        raw=_send(reader,scope[2],day,no,_query(scope[2],day,no))
        now=_guard(db,scope,day,now)
        base["pages"]=no
        size+=len(raw)
        if size>_BYTES:
            return dict(base,status="byte_limit")
        count,rows,summary=_parse(scope,day,no,raw)
        require(total is None or total==count,"focus_term_page_drift")
        total=base["remote_rows"]=count
        if count>_PAGES*_SIZE:
            return dict(base,status="page_limit")
        if summary is not None:
            require(not headers or headers[0]==summary,"focus_term_header_drift")
            headers.append(summary)
        for ordinal,rec in enumerate(rows,2):
            seq,key,cid,gid,x=rec
            require(seq==ordinal and key not in objects and x["key"] not in keys
                    and x["record_id"] not in ids,"duplicate_focus_term")
            objects.add(key)
            keys.add(x["key"])
            ids.add(x["record_id"])
            item=_item(scope[0],"",no,rec)
            details.append(item[-len(FIELDS):])
            pair=cid,gid
            if item[4]!="SP" or pair not in groups:
                excluded+=1
                continue
            used.add(pair)
            if len(groups[pair][0])>1:
                shared.add(pair)
            remote[_identity(rec)]=details[-1]
        if len(details)==count:
            break
        # Do not walk a likely ignored filter through to the whole store.
        if not remote or (excluded and count>=selected[3] and selected[3]>len(local)):
            return dict(base,status="filter_unproven",examined_rows=len(details),excluded_rows=excluded)
    verdict,_,diff=_compare(details,headers)
    require(len(details)==total and verdict in ("matched","empty") and not diff,
            "focus_term_totals_mismatch")
    with snapshot(db):
        require(_pin(db,scope,day,now,release)==pin,"focus_term_reference_changed")
    _guard(db,scope,day,now)
    return dict(base,**_result(remote,local,excluded,shared,used))


def probe(db,day,*,reader=None):
    """Compare D-1 or D-2 only. Never log failures from untrusted payloads."""
    try:
        return _probe(db,day,reader)
    except InvalidEvidence as exc:
        if str(exc)=="mcp_query_rejected":
            return dict(status="incompatible",reason="targeted_query_rejected")
        if str(exc) in ("unlisted_mcp_tool","invalid_mcp_contract"):
            return dict(status="incompatible",reason="unconfirmed_read_contract")
        if str(exc) in _SAFE_ERRORS:
            raise InvalidEvidence(str(exc)) from None
        raise InvalidEvidence("focus_term_validation_failed") from None
    except Exception:
        raise InvalidEvidence("focus_term_probe_failed") from None
