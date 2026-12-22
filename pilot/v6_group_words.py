"""Exact historical SP search-term requests and offline page replay.

The caller must independently prove the supported product roster and the
absence of a usable account report. This module opens no connection and
publishes nothing. A group row is never an ASIN-level attribution.
"""
from datetime import date
import re
from time import sleep

from lx_contract import strict_loads
import v6_focus_term_capture as probe
import v6_lingxing_read as wire
from v6_deployment import STORE
from v6_group_rollup import ADDITIVE,FIELDS,_compare
from v6_group_roster import _group_echo
from v6_mcp_product import _exact_zero,_recovery_time
from v6_metrics import InvalidEvidence,PT
from v6_release import require
from v6_store import canonical
from v6_term_seal import _item


_ID=re.compile("[1-9][0-9]{0,30}")
_MAX_PAGES=probe._PAGES
_MAX_BYTES=probe._BYTES
_MAX_PAGE_BYTES=16*1024**2
_BAD=(TypeError,ValueError,KeyError,IndexError,ArithmeticError,AttributeError,RecursionError)


def parameters(profile,day,page,cid,gid):
    require(type(day) is date and type(page) is int and 1<=page<=_MAX_PAGES
            and all(isinstance(k,str) and _ID.fullmatch(k) for k in (profile,cid,gid)),
            "invalid_group_words_request")
    return dict(wire.request(wire.TERM,profile,day,day,page=page),campaign_id=cid,ad_group_id=gid)


def _inputs(scope,day,cid,gid):
    require(isinstance(scope,tuple) and len(scope)==3 and isinstance(scope[0],str)
            and scope[0].lower()==STORE and type(scope[1]) is int and scope[1]>0,"invalid_group_words_scope")
    return parameters(scope[2],day,1,cid,gid)


def _contract(schema,query):
    reason="unsupported_group_words_filter"
    require(isinstance(schema,dict) and isinstance(schema.get("properties"),dict),reason)
    props=schema["properties"]
    required=schema.get("required")
    require(isinstance(required,list) and all(isinstance(k,str) for k in required)
            and {"report_date","profile_ids"}<=set(required)<=query.keys()<=props.keys(),reason)
    for key in ("campaign_id","ad_group_id"):
        field=props[key]
        require(isinstance(field,dict) and field.get("type")=="string",reason)
        lo,hi=field.get("minLength",0),field.get("maxLength",31)
        choices=field.get("enum")
        require(type(lo) is int and type(hi) is int and lo<=len(query[key])<=hi
                and (choices is None or isinstance(choices,list) and query[key] in choices),reason)


def _echo(scope,raw,cid,gid):
    # The shared parser verifies the nested envelope and row grain. Also
    # reject explicit campaign/group mismatches above the detail array.
    doc=strict_loads(raw)
    data=doc["data"]
    _group_echo(scope,doc,cid,gid,"group_words_scope_mismatch")
    for obj in (doc,data,*data["data"]):
        require(obj.get("sponsored_type") in (None,"sp"),"group_words_scope_mismatch")
    require(all(obj.get("parent_asin") is None for obj in (doc,data)),"group_words_scope_mismatch")
    if data["recordsFiltered"]==0:
        # probe._parse has already checked both success envelopes and the
        # exact row count. An empty array or a single real summary is allowed.
        reason="invalid_empty_group_receipt"
        require("recordsFiltered" not in doc or type(doc["recordsFiltered"]) is int
                and doc["recordsFiltered"]==0,reason)
        if data["data"]:
            header,=data["data"]
            require(any(k in header for k in ADDITIVE) and all(header.get(k) is None for k in
                    ("profileId","campaignId","adGroupId","record_id","recordId","ad_id","adId",
                     "ads_object","keyword_id","keywordId","target_id","targetId")),reason)
            require(all(header.get(k) is None or _exact_zero(header[k]) for k in FIELDS),reason)


def _verify(scope,day,packets,cid,gid):
    pages=[]
    summaries=[]
    details=[]
    identities,keys,records=set(),set(),set()
    total=None
    size=0
    previous=None
    for number,(stamp,query,raw) in enumerate(packets,1):
        expected=parameters(scope[2],day,number,cid,gid)
        require(isinstance(query,dict) and all(type(query.get(k)) is type(v) for k,v in expected.items())
                and canonical(query)==canonical(expected),
                "invalid_group_words_request")
        at=_recovery_time(day,stamp)
        require(previous is None or (at>=previous and at.astimezone(PT).date()==previous.astimezone(PT).date()),
                "invalid_recovery_clock")
        previous=at
        require(type(raw) is bytes and 0<len(raw)<=_MAX_PAGE_BYTES,"invalid_group_words_bytes")
        size+=len(raw)
        require(size<=_MAX_BYTES,"group_words_limit")
        try:
            count,rows,head=probe._parse(scope,day,number,raw)
            _echo(scope,raw,cid,gid)
            if total is None:
                total=count
            require(total==count,"group_words_page_drift")
            require(count<=probe._SIZE*_MAX_PAGES,"group_words_limit")
            require(head is not None or count==0,"invalid_group_words_header")
            if head is not None:
                require(not summaries or head==summaries[0],"group_words_header_drift")
                summaries.append(head)
            items=[]
            for ordinal,record in enumerate(rows,2):
                seq,key,activity,group,row=record
                require(seq==ordinal and activity==cid and group==gid and row["sponsored_type"]=="sp",
                        "group_words_scope_mismatch")
                # A different ad_id cannot disambiguate a repeated natural
                # term/target key under the existing term projection.
                probe._identity(record)
                item=_item(scope[0],"",number,record)
                require(key not in identities and row["key"] not in keys and row["record_id"] not in records,
                        "duplicate_group_words")
                require(row["key"].strip() and row["record_id"].strip()
                        and all("\x00" not in value for value in item if isinstance(value,str))
                        and all(v is not None and v>=0 for v in item[14:20]),
                        "invalid_group_words_detail")
                identities.add(key)
                keys.add(row["key"])
                records.add(row["record_id"])
                items.append(item)
            pages.append((at,expected,raw,items))
            details.extend(items)
        except InvalidEvidence:
            raise
        except _BAD:
            raise InvalidEvidence("invalid_group_words_response") from None
        if len(details)==total:
            break
    require(total is not None and len(details)==total and len(pages)==max(1,(total+probe._SIZE-1)//probe._SIZE),
            "incomplete_group_words")
    state,_,diff=_compare(details,summaries)
    if not details and state=="empty" and not diff:
        # The page is evidence of a successful query, not a measurement of
        # zero. Keep the original bytes and do not expose even header zeros.
        return pages,dict.fromkeys(FIELDS)
    require(state=="matched" and not diff,"group_words_totals_mismatch")
    return pages,summaries[0]


def collect(reader,scope,day,clock,cid,gid):
    """One exact group. Never retry through an unscoped fetch."""
    query=_inputs(scope,day,cid,gid)
    require(callable(clock) and callable(getattr(reader,"schema",None)) and callable(getattr(reader,"_tool",None)),
            "invalid_group_words_request")
    previous=_recovery_time(day,clock())
    _contract(reader.schema(wire.TERM),query)

    def now():
        nonlocal previous
        at=_recovery_time(day,clock())
        require(at>=previous and at.astimezone(PT).date()==previous.astimezone(PT).date(),
                "invalid_recovery_clock")
        previous=at
        return at

    def pages():
        for number in range(1,_MAX_PAGES+1):
            if number>1:
                sleep(1)
            args=parameters(scope[2],day,number,cid,gid)
            now()
            raw,_=reader._tool("action",dict(toolId=wire.TERM,params=args))
            yield now(),args,raw

    return _verify(scope,day,pages(),cid,gid)


def replay(scope,day,packets,cid,gid):
    """Revalidate exact archived queries, receipt instants and unmodified bytes."""
    _inputs(scope,day,cid,gid)
    require(isinstance(packets,(list,tuple)) and 1<=len(packets)<=_MAX_PAGES
            and all(isinstance(p,(list,tuple)) and len(p)==3 for p in packets),
            "invalid_group_words_packets")
    try:
        result=_verify(scope,day,packets,cid,gid)
    except InvalidEvidence:
        raise
    except _BAD:
        raise InvalidEvidence("invalid_group_words_packets") from None
    require(len(result[0])==len(packets),"invalid_group_words_packets")
    return result
