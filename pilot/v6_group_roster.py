"""Verify one complete historical SP group roster against its scoped child evidence.

This module has no database or default transport. Its caller verifies release
membership, selects the trusted seeds and owns the receipt transaction.
"""
from datetime import date
from decimal import Decimal
from time import sleep

from lx_contract import strict_loads
import v6_focus as focus
import v6_mcp_product as sp
from v6_deployment import STORE
from v6_metrics import InvalidEvidence, PT
from v6_release import require
from v6_store import canonical


def _id(value):
    return isinstance(value,str) and sp.NUMERIC_ID.fullmatch(value) is not None


def parameters(profile,day,page,cid,gid):
    require(type(day) is date and type(page) is int and all(map(_id,(profile,cid,gid))),
            "invalid_group_roster_query")
    return dict(sp.parameters(profile,day,page),campaign_id=cid,ad_group_id=gid)


def _contract(schema,query):
    require(isinstance(schema,dict) and isinstance(schema.get("properties"),dict),
            "invalid_group_roster_schema")
    props=schema["properties"]
    required=schema.get("required",[])
    require(isinstance(required,list) and all(isinstance(k,str) for k in required)
            and set(required)<=query.keys()<=props.keys(),"unsupported_group_roster_filter")
    for key in ("campaign_id","ad_group_id"):
        field=props[key]
        require(isinstance(field,dict) and field.get("type")=="string","unsupported_group_roster_filter")
        lo,hi=field.get("minLength",0),field.get("maxLength",31)
        allowed=field.get("enum")
        require(type(lo) is int and type(hi) is int and lo<=len(query[key])<=hi
                and (allowed is None or isinstance(allowed,list) and query[key] in allowed),
                "unsupported_group_roster_filter")


def _exclusive(child):
    require(isinstance(child,str) and child in focus.CHILDREN,"group_roster_not_exclusive")


def _witness(row,cid,gid):
    require(type(row) is tuple and len(row)==18 and row[:3]==("SP",cid,gid)
            and _id(row[3]),"invalid_group_roster_identity")
    _exclusive(row[4])
    require(all(v is None or isinstance(v,str) and "\x00" not in v for v in row[5:9])
            and (sp.is_historical_gap(row) or all(type(row[k]) is int and 0<=row[k]<2**63 for k in (9,10)))
            and type(row[11]) is Decimal and row[11].is_finite() and row[11]>=0
            and all(v is None or type(v) is Decimal and v.is_finite() for v in row[15:]),
            "invalid_group_roster_row")
    if not sp.is_conversion_pending(row) and not sp.is_historical_gap(row):
        require(type(row[12]) is Decimal and row[12].is_finite()
                and all(type(row[k]) is int and 0<=row[k]<2**63 for k in (13,14)),
                "invalid_group_roster_row")
    return row[4],row[9:15]


def _seeds(scope,day,cid,gid,seeds):
    require(isinstance(scope,tuple) and len(scope)==3 and isinstance(scope[0],str)
            and scope[0].lower()==STORE and type(scope[1]) is int and scope[1]>0
            and isinstance(seeds,list) and 0<len(seeds)<=sp.LENGTH*sp.MAX_PAGES,
            "invalid_group_roster_seeds")
    parameters(scope[2],day,1,cid,gid)
    expected={}
    for row in seeds:
        witness=_witness(row,cid,gid)
        require(row[3] not in expected,"duplicate_group_roster_seed")
        expected[row[3]]=witness
    require(any(row[10]>0 for row in seeds),"missing_group_roster_click")
    return expected


def _group_echo(scope,doc,cid,gid,reason):
    """Both group reports must agree with every explicit copy of the requested IDs."""
    store,sid,profile=scope
    data=doc["data"]
    ids=(("sid",str(sid)),("campaign_id",cid),("campaignId",cid),
         ("ad_group_id",gid),("adGroupId",gid),("profile_id",profile),("profileId",profile))
    for obj in (doc,data,*data["data"]):
        for name,expected in ids:
            value=obj.get(name)
            require(value is None or type(value) in (str,int) and str(value)==expected,reason)
        for name in ("profile_ids","profileIds"):
            values=obj.get(name)
            require(values is None or isinstance(values,list) and len(values)==1
                    and type(values[0]) in (str,int) and str(values[0])==profile,reason)
        for name in ("store_name","storeName"):
            value=obj.get(name)
            require(value is None or isinstance(value,str) and value.lower()==store.lower(),reason)
        for snake,camel in (("ad_id","adId"),("keyword_id","keywordId"),("target_id","targetId")):
            a,b=obj.get(snake),obj.get(camel)
            if a is not None and b is not None:
                require(type(a) in (str,int) and type(b) in (str,int) and str(a)==str(b),reason)
    # These fields can be ordinary detail values. Only an explicit filter
    # on the response envelopes would narrow the requested whole group.
    for obj in (doc,data):
        for name in ("search_text","searchText","query","asin","sku","parent_asin","parentAsin"):
            require(obj.get(name) in (None,"",[]),reason)


def _parse(scope,day,cid,gid,no,raw):
    # Validate *all* siblings including inactive and unassigned ads on this
    # page before requesting the next. An ASIN filter would defeat this proof.
    require(type(raw) is bytes and 0<len(raw)<=16*1024**2,"invalid_report_length")
    try:
        doc=strict_loads(raw)
        data=doc["data"]
        entries=data["data"]
        require(isinstance(entries,list) and all(isinstance(v,dict) for v in entries),
                "invalid_group_roster_page")
        _group_echo(scope,doc,cid,gid,"invalid_group_roster_scope")
        # Product search_text is the ASIN/SKU scope marker even on a row.
        require(all(obj.get("search_text") in (None,"") for obj in (doc,data,*entries)),
                "invalid_group_roster_scope")
        for item in entries[1:]:
            _exclusive(item.get("asin"))
        return sp._parse(scope,day,raw,no,_recovery=True,allow_partial=True)
    except InvalidEvidence:
        raise
    except (ValueError,TypeError,AttributeError,KeyError,IndexError,RecursionError,ArithmeticError):
        raise InvalidEvidence("invalid_group_roster_page") from None


def _verify(scope,day,cid,gid,expected,receive):
    pages,seen,headers,complete=[],set(),[],[]
    count=None
    prior=None
    for no in range(1,sp.MAX_PAGES+1):
        query=parameters(scope[2],day,no,cid,gid)
        stamp,sent,raw=receive(no,query)
        at=sp._recovery_time(day,stamp)
        require(prior is None or (prior<=at and prior.astimezone(PT).date()==at.astimezone(PT).date()),
                "invalid_recovery_clock")
        prior=at
        require(isinstance(sent,dict) and canonical(sent)==canonical(parameters(scope[2],day,no,cid,gid)),
                "invalid_group_roster_request")
        n,head,items=_parse(scope,day,cid,gid,no,raw)
        if count is None:
            count=n
        require(count==n and (not headers or head==headers[0]),"group_roster_page_drift")
        for item in items:
            ad=item[3]
            require(ad not in seen,"duplicate_ad")
            seen.add(ad)
            witness=_witness(item,cid,gid)
            require(ad not in expected or expected[ad]==witness,"group_roster_seed_mismatch")
            if not sp.is_conversion_pending(item) and not sp.is_historical_gap(item):
                complete.append(item)
        headers.append(head)
        pages.append((at,sent,raw,items))
        if len(seen)==count:
            break
    require(len(seen)==count and len(pages)==(count+sp.LENGTH-1)//sp.LENGTH,
            "missing_group_roster_page")
    require(expected.keys()<=seen,"missing_group_roster_seed")
    result,_,diff=sp._compare(complete,headers)
    require(result=="matched" and not diff,"group_roster_total_mismatch")
    return pages,headers[0]


def collect(reader,scope,day,clock,cid,gid,seeds):
    """Request only the exact campaign and group on one Pacific business day."""
    expected=_seeds(scope,day,cid,gid,seeds)
    require(callable(clock) and callable(getattr(reader,"schema",None))
            and callable(getattr(reader,"_tool",None)),"invalid_group_roster_reader")
    _,checked=sp._collection_clock(day,clock,True,False,False,None)
    _contract(reader.schema(sp.AD_PRODUCT),parameters(scope[2],day,1,cid,gid))

    def receive(no,query):
        if no>1:
            sleep(1.2)
        checked()
        raw,_=reader._tool("action",dict(toolId=sp.AD_PRODUCT,params=query))
        return checked(),query,raw

    return _verify(scope,day,cid,gid,expected,receive)


def replay(scope,day,packets,cid,gid,seeds):
    """Verify (aware time, targeted request, original bytes) in page order offline."""
    expected=_seeds(scope,day,cid,gid,seeds)
    require(isinstance(packets,(list,tuple)) and 0<len(packets)<=sp.MAX_PAGES
            and all(isinstance(p,(tuple,list)) and len(p)==3 for p in packets),
            "invalid_group_roster_packets")

    def receive(no,query):
        require(no<=len(packets),"missing_group_roster_page")
        return packets[no-1]

    pages,head=_verify(scope,day,cid,gid,expected,receive)
    require(len(pages)==len(packets),"extra_group_roster_page")
    return pages,head
