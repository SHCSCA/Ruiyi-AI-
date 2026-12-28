"""One historical SP child observation. Never a complete advertising roster.

The caller owns the host binding, gap, day/parent membership and persistence.
Only the child-specific requests returned here may accompany the original bytes.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from time import sleep

from lx_contract import strict_loads
import v6_focus as focus
import v6_mcp_product as sp
from v6_deployment import STORE
from v6_metrics import InvalidEvidence
from v6_release import require
from v6_store import canonical


def parameters(profile,day,page,child):
    require(isinstance(profile,str) and type(page) is int and isinstance(child,str)
            and child in focus.CHILDREN,"invalid_focus_sp_query")
    return dict(sp.parameters(profile,day,page),search_text=child)


def _inputs(scope,day,child,expected_cost,require_match):
    require(isinstance(scope,tuple) and len(scope)==3 and isinstance(scope[0],str)
            and scope[0].lower()==STORE and type(scope[1]) is int and scope[1]>0
            and type(day) is date,"invalid_focus_sp_scope")
    require(type(require_match) is bool and type(expected_cost) is Decimal
            and expected_cost.is_finite() and expected_cost>0,
            "invalid_focus_sp_control")
    return parameters(scope[2],day,1,child)


def _contract(schema,query):
    require(isinstance(schema,dict) and isinstance(schema.get("properties"),dict),
            "invalid_focus_sp_schema")
    props=schema["properties"]
    required=schema.get("required",[])
    field=props.get("search_text")
    require(isinstance(required,list) and all(isinstance(k,str) for k in required)
            and set(required)<=query.keys()<=props.keys() and isinstance(field,dict)
            and field.get("type")=="string","unsupported_focus_sp_filter")
    lo,hi=field.get("minLength",0),field.get("maxLength",10)
    choices=field.get("enum")
    require(type(lo) is int and type(hi) is int and lo<=len(query["search_text"])<=hi
            and (choices is None or isinstance(choices,list) and query["search_text"] in choices),
            "unsupported_focus_sp_filter")


def _scope_echoes(scope,child,raw):
    # search_text is a fuzzy ASIN/SKU filter. Stop at the first unproven page,
    # before asking for another. The shared parser checks the day, channel,
    # currency, envelope, row IDs and all six additive measures separately.
    require(type(raw) is bytes and 0<len(raw)<=16*1024**2,"invalid_report_length")
    store,sid,profile=scope
    try:
        doc=strict_loads(raw)
        data=doc["data"]
        rows=data["data"]
        require(isinstance(rows,list) and all(isinstance(x,dict) for x in rows),
                "invalid_focus_sp_page")
        for obj in (doc,data,*rows):
            require((obj.get("sid") is None or str(obj["sid"])==str(sid))
                    and (obj.get("store_name") is None or str(obj["store_name"]).lower()==store.lower())
                    and (obj.get("profile_id") is None or str(obj["profile_id"])==profile)
                    and obj.get("search_text") in (None,child),"invalid_focus_sp_binding")
        require(all(x.get("asin")==child for x in rows[1:]),"focus_sp_child_mismatch")
    except InvalidEvidence:
        raise
    except (KeyError,ValueError,TypeError,IndexError,AttributeError,RecursionError):
        raise InvalidEvidence("invalid_focus_sp_page") from None


class _Target:
    def __init__(self,scope,day,child,*,reader=None,packets=None):
        self.scope,self.day,self.child=scope,day,child
        self.reader,self.packets=reader,packets
        self.queries=[]

    def replay_clock(self):
        return self.packets[max(0,len(self.queries)-1)][0]

    def fetch(self,tool,params,profile):
        no=len(self.queries)+1
        require(tool==sp.AD_PRODUCT and profile==self.scope[2]
                and canonical(params)==canonical(sp.parameters(profile,self.day,no)),
                "invalid_focus_sp_query")
        query=parameters(profile,self.day,no,self.child)
        if self.packets is not None:
            require(no<=len(self.packets),"missing_focus_sp_page")
            _,stored,raw=self.packets[no-1]
            require(canonical(stored)==canonical(query),"invalid_focus_sp_request")
        else:
            # Reader.fetch deliberately permits only the standard full-store
            # query. Never fall back to it when the targeted action fails.
            raw,_=self.reader._tool("action",dict(toolId=sp.AD_PRODUCT,params=query))
            require(canonical(query)==canonical(parameters(profile,self.day,no,self.child)),
                    "invalid_focus_sp_request")
        _scope_echoes(self.scope,self.child,raw)
        self.queries.append(query)
        return raw,None


def _verify(target,clock,expected_cost,require_match):
    replaying=target.packets is not None
    pages,head=sp.collect(target.scope,target.day,target,clock,_recovery=True,_target_child=target.child,
                          pause=(lambda _:None) if replaying else sleep)
    require(len(pages)==len(target.queries) and (not replaying or len(pages)==len(target.packets)),
            "invalid_focus_sp_page_count")
    require(all(row[4]==target.child and (sp.is_conversion_pending(row) or sp.is_historical_gap(row)
                or all(row[i]>=0 for i in (9,10,11,13,14)))
                for _,_,_,rows in pages for row in rows),"invalid_focus_sp_detail")
    # collect() has already reconciled every additive detail to the header.
    require(head["spends"]>=0,"invalid_focus_sp_cost")
    require(not require_match or head["spends"]==expected_cost,"focus_sp_cost_mismatch")
    return [(at,q,raw,rows) for (at,_,raw,rows),q in zip(pages,target.queries,strict=True)],head


def collect(reader,scope,day,now,child,expected_cost,*,require_match=True):
    """Return ([(at, query, raw, rows)], totals), with unmodified provider spends.

    require_match=False permits only a difference against the product-side
    control. The caller must label the difference separately.
    """
    query=_inputs(scope,day,child,expected_cost,require_match)
    require(callable(now) and callable(getattr(reader,"schema",None))
            and callable(getattr(reader,"_tool",None)),"invalid_focus_sp_reader")
    # Include schema discovery in the monotonic Pacific-day guard.
    _,clock=sp._collection_clock(day,now,True,False,False,None)
    _contract(reader.schema(sp.AD_PRODUCT),query)
    return _verify(_Target(scope,day,child,reader=reader),clock,expected_cost,require_match)


def replay(scope,day,packets,child,expected_cost,*,require_match=True):
    """Validate (aware receipt time, targeted request, original bytes) tuples offline."""
    _inputs(scope,day,child,expected_cost,require_match)
    require(isinstance(packets,(list,tuple)) and 0<len(packets)<=sp.MAX_PAGES and all(
            isinstance(p,(list,tuple)) and len(p)==3 and isinstance(p[1],dict) for p in packets),
            "invalid_focus_sp_packets")
    target=_Target(scope,day,child,packets=packets)
    return _verify(target,target.replay_clock,expected_cost,require_match)
