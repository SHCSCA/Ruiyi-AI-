"""Read-only single-account MCP capture with no intermediary business files."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date,datetime,timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time
import urllib.request
import urllib.error

from v6_lingxing_pg import bound,receipt,TOOLS,REDACT
from v6_metrics import InvalidEvidence, PT
from v6_release import require
from v6_store import canonical,digest
from lx_contract import strict_loads

URL="https://openmcp.lingxing.com/mcp-servers/lingxing-mcp"
LOG="ad_operation_log_standard"
CAMPAIGN="ad_campaign_report"
GROUP="ad_campaign_group_report"
KEYWORD="ad_campaign_keyword_report"
TARGET="ad_campaign_targeting_report"
TERM="ad_campaign_search_term_report"
AD_PRODUCT="ad_campaign_product_report"
PRODUCT_ASIN="query_product_performance_asin_lists"

_BEFORE_RPC=ContextVar("lingxing_before_rpc",default=None)


@contextmanager
def checked_requests(validate):
    """Bind a synchronous preflight to the current collector only."""
    token=_BEFORE_RPC.set(validate)
    try:
        yield
    finally:
        _BEFORE_RPC.reset(token)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None


def systemd_file(info,uid):
    # systemd 255 can mount a root-owned 0440 file with a service UID
    # read ACL instead of a 0400 file owned by the service itself.
    mode=stat.S_IMODE(info.st_mode)
    return (stat.S_ISREG(info.st_mode) and 0<info.st_size<=4096
            and ((mode==0o400 and info.st_uid in (0,uid)) or
                 (mode==0o440 and info.st_uid==0 and getattr(info,"st_gid",None)==0)))


def _credential():
    # A systemd service is bound to its own private credential mount and
    # must never fall back to an interactive user's files.
    try:
        name=os.environ['RUIYI_LX_MCP_CREDENTIAL']
        root=Path(os.environ['CREDENTIALS_DIRECTORY'])
        require(os.name=="posix" and name=="lingxing_mcp_key" and root.is_absolute()
                and root.resolve()==root,"invalid_service_credential")
        folder=root.lstat()
        require(stat.S_ISDIR(folder.st_mode) and folder.st_uid in (0,os.geteuid())
                and not folder.st_mode & 0o022,"invalid_service_credential")
        fd=os.open(root/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as handle:
            info=os.fstat(fd)
            require(systemd_file(info,os.geteuid()) and info.st_size>=16,"invalid_service_credential")
            secret=handle.read(4097)
        require(len(secret)==info.st_size and all(33<=x<=126 for x in secret),"invalid_service_credential")
        return secret.decode("ascii")
    except (KeyError,OSError,TypeError,UnicodeError,RuntimeError):
        raise InvalidEvidence("invalid_service_credential") from None


def credential_ready():
    return os.environ.get("RUIYI_LX_MCP_CREDENTIAL")=="lingxing_mcp_key" and bool(_credential())


def retry_after_seconds(value, *, now=None):
    """Extract only a delay from Retry-After. Never persist header text."""
    if not isinstance(value,str):
        return None
    value=value.strip()
    if re.fullmatch(r"[0-9]{1,10}",value):
        return int(value)
    if len(value)>128 or not value.isascii() or "\n" in value or "\r" in value:
        return None
    try:
        when=parsedate_to_datetime(value)
        if when.utcoffset()!=timezone.utc.utcoffset(None):
            return None
        return max(0,math.ceil((when-(now or datetime.now(timezone.utc))).total_seconds()))
    except (TypeError,ValueError,OverflowError):
        return None


def _rate_code(code):
    return type(code) is int and code==429 or isinstance(code,str) and code=="429"


_TRACE=re.compile(r"[a-fA-F0-9]{32}\.[0-9]{13}")
_REQUEST_UUID=re.compile(r"[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[1-8][a-fA-F0-9]{3}-[89aAbB][a-fA-F0-9]{3}-[a-fA-F0-9]{12}")
_TARGETS=frozenset(TOOLS)|{AD_PRODUCT,PRODUCT_ASIN}
_ERROR_BYTES=65536


def _error_ids(source,credentials,*,headers=False):
    """Exact fields only. Do not search messages, URLs, tokens or arbitrary JSON."""
    if not source:
        return None,None
    names=({"traceid","trace-id","x-trace-id"},{"requestid","request-id","x-request-id"}) if headers else (
        {"traceId","trace_id"},{"requestId","request_id"})
    hidden=set()
    for container in (credentials,source):
        for name,value in container.items():
            if isinstance(name,str) and isinstance(value,str) and name.lower() in (
                    "authorization","x-mcp-key","mcp-session-id","access_token","refresh_token"):
                hidden.update(piece.lower() for piece in value.split())
    values=[set(),set()]
    for name,value in source.items():
        if not isinstance(name,str):
            continue
        for i,fields in enumerate(names):
            if (name.lower() if headers else name) not in fields:
                continue
            if (type(value) is not str or not (_TRACE.fullmatch(value) or i==1 and _REQUEST_UUID.fullmatch(value))
                    or value.lower() in hidden or value.partition(".")[0].lower() in hidden):
                values[i].add(None)
            else:
                values[i].add(value)
    return tuple(next(iter(v)) if len(v)==1 else None for v in values)


def _error_json(raw):
    """IDs are usable only on a parsed, unambiguous 429 error object."""
    if not isinstance(raw,(str,bytes)) or len(raw)>_ERROR_BYTES:
        return None
    try:
        doc=strict_loads(raw)
    except (TypeError,ValueError,RecursionError):
        return None
    if isinstance(doc,dict) and _rate_code(doc.get("code")) and doc.get("success") is not True:
        return doc
    return None


def _tool_rate_error(result):
    """A failed call may carry an HTTP status followed by provider JSON."""
    if result.get("isError") is not True:
        return None
    rejected=None
    for item in result.get("content") or ():
        text=item.get("text") if isinstance(item,dict) else None
        if not isinstance(text,str):
            continue
        if re.search(r"\bcall failed,\s*status:\s*429(?:\s*,|\s*$)",text,re.I):
            rejected={}
            wrapper=re.match(r"\s*call failed,\s*status:\s*429,\s*response:\s*",text,re.I)
            if not wrapper:
                continue
            text=text[wrapper.end():]
        error=_error_json(text)
        if error is not None:
            return error
    return rejected


class Reader:
    def __init__(self):
        from v6_mcp_cooldown import check
        check()
        self._headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream',
                       'X-Mcp-Key':_credential(),'User-Agent':'Ruiyi-Ads/1.0'}
        self._client=urllib.request.build_opener(urllib.request.ProxyHandler({}),_NoRedirect())
        self._seq=0
        self._approved={}
        info=self._rpc('initialize',dict(protocolVersion='2025-03-26',capabilities={},
                                 clientInfo=dict(name="Ruiyi Ads",version='1.0')))
        self._headers['MCP-Protocol-Version']=str(info['protocolVersion'])
        self._rpc('notifications/initialized',{},True)
        require({'help','search','action'}<={t["name"] for t in self._rpc('tools/list',{})['tools']},
                'unexpected_mcp_protocol')

    def _throttled(self,method,params,*,error=None,stream=None,header_ids=(None,None)):
        from v6_mcp_cooldown import limited
        def diagnostic():
            # The gate calls this only after the cooldown is durable. A bad
            # HTTP error body must never delay or defeat that commit.
            doc=error
            if stream is not None:
                try:
                    doc=_error_json(stream.read(_ERROR_BYTES+1))
                except Exception:
                    doc=None
            body_ids=_error_ids(doc,self._headers)
            trace,request=(a or b for a,b in zip(body_ids,header_ids))
            name=params.get("name") if method=="tools/call" else None
            tool=name if name in ("help","search","action") else None
            args=params.get("arguments")
            target=args.get("query" if tool=="help" else "toolId") if tool and isinstance(args,dict) else None
            return (method,tool,target if isinstance(target,str) and target in _TARGETS else None,trace,request)
        limited(self._retry_after,diagnostic=diagnostic)

    def _rpc(self,method,params,notify=False):
        from v6_mcp_cooldown import check
        self._retry_after=None
        self._response_ids=(None,None)
        before=_BEFORE_RPC.get()
        # A provider request can start later than its database reservation
        # after a slow preflight. Pace actual sends too, then recheck the
        # shared quota and release scope, even after a local pause.
        sent=getattr(self,"_sent_monotonic",None)
        if before is not None and sent is not None:
            wait=15.0-(time.monotonic()-sent)
            if wait>0:
                time.sleep(wait+0.025)
            require(time.monotonic()-sent>=15.0,"mcp_supplement_denied")
        check(reserve=True,rpc=(method,params,notify))
        if before is not None:
            # A database failure must not be reported or retried as an MCP fault.
            before()
        self._seq+=1
        req=dict(jsonrpc='2.0',method=method,params=params)
        if not notify:req['id']=self._seq
        try:
            request=urllib.request.Request(URL,data=canonical(req).encode(),headers=self._headers)
            if before is not None:
                self._sent_monotonic=time.monotonic()
            with self._client.open(request,timeout=38) as stream:
                self._retry_after=retry_after_seconds(stream.headers.get("Retry-After"))
                if getattr(stream,"status",None)==429:
                    self._throttled(method,params,stream=stream,
                                    header_ids=_error_ids(stream.headers,self._headers,headers=True))
                if method=='initialize' and stream.headers.get('mcp-session-id'):
                    self._headers['Mcp-Session-Id']=stream.headers.get('mcp-session-id')
                if notify:return
                if 'event-stream' in stream.headers.get('Content-Type',''):
                    body=None
                    for line in stream:
                        if line.startswith(b'data:'):
                            body=strict_loads(line[5:])
                            if body.get('id')==self._seq:break
                else:body=strict_loads(stream.read(16*1024*1024))
                if (isinstance(body,dict) and isinstance(body.get("error"),dict)
                        and _rate_code(body["error"].get("code"))):
                    self._throttled(method,params,error=body["error"],
                                    header_ids=_error_ids(stream.headers,self._headers,headers=True))
                require(body and body.get("id")==self._seq and "result" in body,'invalid_mcp_envelope')
                if method=="tools/call":
                    self._response_ids=_error_ids(stream.headers,self._headers,headers=True)
                return body['result']
        except InvalidEvidence:raise
        except urllib.error.HTTPError as exc:
            # HTTPError is also a URLError. Do not classify denied requests
            # or provider throttling as a transient transport disconnect.
            if exc.code==429:
                self._retry_after=retry_after_seconds(exc.headers.get("Retry-After") if exc.headers else None)
                with exc:
                    self._throttled(method,params,stream=exc,
                                    header_ids=_error_ids(exc.headers,self._headers,headers=True))
            if exc.code in (408,500,502,503,504):
                raise InvalidEvidence("mcp_connection_failed") from None
            raise InvalidEvidence("mcp_http_rejected") from None
        except (TimeoutError,OSError,urllib.error.URLError):
            raise InvalidEvidence("mcp_connection_failed") from None
        except Exception:raise InvalidEvidence('invalid_mcp_envelope') from None

    def _tool(self,name,params):
        arguments=dict(name=name,arguments=params)
        result=self._rpc("tools/call",arguments)
        ids=getattr(self,"_response_ids",(None,None))
        self._response_ids=(None,None)
        error=_tool_rate_error(result)
        if error is not None:
            self._throttled("tools/call",arguments,error=error,header_ids=ids)
        require(not result.get("isError") and len(result["content"])==1,'mcp_tool_unavailable')
        raw=result["content"][0]["text"].encode()
        try:doc=strict_loads(raw)
        except Exception:raise InvalidEvidence("mcp_non_json_response") from None
        if isinstance(doc,dict) and _rate_code(doc.get("code")):
            self._throttled("tools/call",arguments,error=doc if doc.get("success") is not True else None,
                            header_ids=ids)
        require(doc.get("success") is True and doc.get("code")==1,'mcp_query_rejected')
        return raw,doc["data"]

    def catalog_timing(self):
        """One metadata response only. No schema lookup or business read."""
        return self._tool("help",dict(query="分时",limit=50))

    def schema(self,tool):
        require(tool in TOOLS or tool in (AD_PRODUCT,PRODUCT_ASIN),'mcp_read_only')
        if tool not in self._approved:
            _,items=self._tool('help',dict(query=tool,limit=50))
            require(any(i.get('toolId')==tool and i['toolType']=='read' for i in items['tools']),
                    'unlisted_mcp_tool')
            _,entry=self._tool('search',dict(toolId=tool))
            require(entry['toolId']==tool and entry['toolType']=='read','invalid_mcp_contract')
            self._approved[tool]=entry["inputSchema"]
        return self._approved[tool]

    def fetch(self,tool,params,profile):
        verify_filter(tool,params,profile)
        schema=self.schema(tool)
        require(set(schema.get('required',[]))<=params.keys()<=schema["properties"].keys(),"unsupported_mcp_filter")
        return self._tool("action",dict(toolId=tool,params=params))

    def product_check(self,sid,day,children):
        """Only a targeted ASIN follow-up. The caller verifies both ledgers."""
        require(type(day) is date and type(sid) is int and sid>0
                and isinstance(children,list) and 1<=len(children)<=100
                and all(isinstance(v,str) and re.fullmatch("[A-Z0-9]{10}",v) for v in children)
                and children==sorted(set(children)),"invalid_product_check_scope")
        args=dict(sids=str(sid),start_date=str(day),end_date=str(day),offset=0,length=len(children),
                  currency_code="USD",date_type="purchase",summary_field="asin",search_field="asin",
                  search_value=children,is_recently_enum=False,turn_on_summary=1)
        schema=self.schema(PRODUCT_ASIN)
        require(set(schema.get('required',[]))<=args.keys()<=schema["properties"].keys(),
                "unsupported_mcp_filter")
        raw,_=self._tool("action",dict(toolId=PRODUCT_ASIN,params=args))
        return args,raw


def _log_dates(period):
    require(isinstance(period,str) and
            re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} - [0-9]{4}-[0-9]{2}-[0-9]{2}",period),
            "invalid_report_date")
    try:
        start,end=map(date.fromisoformat,period.split(" - "))
    except ValueError:
        raise InvalidEvidence("invalid_report_date") from None
    require(start<=end,"invalid_report_date")


def verify_filter(tool,params,profile):
    require((tool in TOOLS or tool==AD_PRODUCT) and isinstance(profile,str) and re.fullmatch('[1-9][0-9]{0,30}',profile),
            "mcp_read_only")
    if tool==LOG:
        require(isinstance(params,dict),"invalid_log_filter")
    require(type(params.get('page')) is int and params['page']>0,'invalid_mcp_page')
    if tool==GROUP and "sponsored_type" in params and params.get("length")==200:
        # Same single-profile, single-day brand scope as the two-row control,
        # with complete pages to attribute a held discrepancy to campaigns.
        period=params.get("report_date")
        fixed=dict(profile_ids=[profile],page=params["page"],length=200,report_date=period,
                   sort_field="spends",sort_type="desc",sponsored_type=["sb","sbv"],with_ring=0)
        require(isinstance(period,str) and re.fullmatch(r'(\d{4}-\d{2}-\d{2}) - \1',period)
                and params["page"]<=100 and canonical(params)==canonical(fixed),"single_control_profile_required")
        try:
            date.fromisoformat(period[:10])
        except ValueError:
            raise InvalidEvidence("daily_report_required") from None
        return
    # Two fixed, single-day header checks used only by the operator's gap
    # command. No free-form campaign, date range or cross-profile filters.
    if (tool in (CAMPAIGN,GROUP) and params.get("length")==2 and
            ("ads_type" in params or "sponsored_type" in params)):
        period=params.get("report_date")
        require(isinstance(period,str) and re.fullmatch(r'(\d{4}-\d{2}-\d{2}) - \1',period),
                'daily_report_required')
        fixed=dict(profile_ids=[profile],page=1,length=2,report_date=period,
                   sort_field="spends",sort_type="desc")
        if tool==CAMPAIGN:
            fixed.update(ads_type=[["sp"]])
        else:
            fixed.update(sponsored_type=["sb","sbv"],with_ring=0)
        require(canonical(params)==canonical(fixed),"single_control_profile_required")
        return
    if tool==AD_PRODUCT:
        require(type(params.get('profile_id')) is int and str(params['profile_id'])==profile
                and params.get('sponsored_type')==['sp'] and params.get('length')==1000
                and params.get('sort_field')=='spends' and params.get('sort_type')=='desc'
                and params.get('with_ring') is False
                and set(params)=={'profile_id','sponsored_type','page','length','report_date',
                                   'sort_field','sort_type','with_ring'},'single_profile_required')
        period=params.get('report_date')
        require(isinstance(period,str) and re.fullmatch(r'(\d{4}-\d{2}-\d{2}) - \1',period),
                'daily_report_required')
        return
    if tool==CAMPAIGN and "ads_type" in params:
        require(params.get("profile_ids")==[profile] and params["ads_type"]==[["sb"]]
                and params.get("sort_field")=="spends" and params.get("sort_type")=="desc"
                and type(params.get("length")) is int and params["length"]==200
                and set(params)=={"profile_ids","page","length","sort_type","sort_field","report_date","ads_type"},
                "single_brand_profile_required")
        require(isinstance(params.get("report_date"),str)
                and re.fullmatch(r"(\d{4}-\d{2}-\d{2}) - \1",params["report_date"]),"daily_report_required")
        return
    if tool==TERM:
        require(params.get('profile_ids')==[profile] and params.get('length')==200
                and params.get('with_ring') is False and params.get('sort_field')=='spends'
                and params.get('sort_type')=='desc' and set(params)=={'profile_ids','page','length',
                'report_date','sort_field','sort_type','with_ring'},'single_profile_required')
        return
    if tool==LOG:
        require(params.get('profile_id')==profile and params.get('log_type')=='api_log' and
                params.get('order')==[] and set(params)<={'profile_id','log_type','order','report_date','page',
                'operate_type','module_name','campaign_id','show_child'},'single_profile_required')
        _log_dates(params.get("report_date"))
        for name in ("operate_type","module_name"):
            if name in params:
                values=params[name]
                require(isinstance(values,list) and values and all(
                    isinstance(v,str) and v.strip() and "\x00" not in v for v in values),"invalid_log_filter")
        if "show_child" in params:
            flag=params["show_child"]
            # The read-only log tool declares string enums, not booleans.
            require(type(flag) is str and flag in ("0","1"),"invalid_log_filter")
    else:
        require(params.get('profile_ids')==[profile] and set(params)<={'profile_ids','page','length',
                'report_date','sort_field','sort_type','with_ring','ads_strategy','campaign_id'},'single_profile_required')
    if 'campaign_id' in params:
        ids=params['campaign_id']
        require(tool in (LOG,GROUP,TARGET) and type(ids) is list and 1<=len(ids)<=100
                and all(isinstance(x,str) and re.fullmatch('[1-9][0-9]{0,30}',x) for x in ids)
                and len(ids)==len(set(ids)),'invalid_campaign_filter')


def request(tool,profile,start,end,**extra):
    require(tool in TOOLS and type(start) is date and type(end) is date and start<=end,'invalid_report_date')
    period=str(start)+' - '+str(end)
    if tool==LOG:
        params=dict(log_type='api_log',profile_id=profile,report_date=period,page=1,order=[])
    else:
        params=dict(report_date=period,profile_ids=[profile],page=1,length='200' if tool==TARGET else 200,
                    sort_field='spends',sort_type='desc')
        if tool in (GROUP,TARGET):params["with_ring"]=0
        if tool==TERM:
            require(start==end,'daily_report_required')
            params["with_ring"]=False
    params.update(extra)
    if tool==LOG:
        require(params["report_date"]==period,"invalid_report_date")
    verify_filter(tool,params,profile)
    return params


def clean_keys(s):
    if isinstance(s,dict):
        return all(not REDACT.fullmatch(k) and clean_keys(v) for k,v in s.items())
    if isinstance(s,list):return all(clean_keys(i) for i in s)
    if isinstance(s,str):
        return not re.search(r"(?i)(?:bearer\s+|(?:x-mcp-key|app_secret|access_token|refresh_token)\s*[=:]\s*)[a-zA-Z0-9_+./=-]{8,}",s)
    return True


def _log_time(value,start,end):
    # Check that this wall time actually occurred. Either occurrence of the
    # repeated autumn hour is possible. Never persist a guessed UTC offset.
    from datetime import datetime as wall_clock
    require(isinstance(value,str) and
            re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}",value),
            "invalid_log_scope")
    try:
        local=wall_clock.fromisoformat(value)
        back=local.replace(tzinfo=PT).astimezone(timezone.utc).astimezone(PT)
    except (ValueError,OverflowError):
        raise InvalidEvidence("invalid_log_scope") from None
    require(start<=local.date()<=end and back.replace(tzinfo=None)==local,"invalid_log_scope")


def _log_identity(x,shop,profile,start,end):
    event=x.get("id")
    require(x.get("log_type")=="api_log" and type(event) in (int,str)
            and re.fullmatch("[1-9][0-9]{0,30}",str(event)),"invalid_log_scope")
    _log_time(x.get("local_time"),start,end)
    # Old operation records can omit these fields. Check every explicit
    # spelling independently, even if another copy agrees with the binding.
    for field in ("profile_id","profileId"):
        value=x.get(field)
        require(value is None or type(value) in (str,int) and str(value)==profile,"mcp_profile_mismatch")
    for field in ("store_country","storeCountry"):
        require(x.get(field) in (None,"US"),"mcp_profile_mismatch")
    for field in ("store_name","storeName"):
        value=x.get(field)
        require(value is None or isinstance(value,str) and value.lower()==shop.lower(),"mcp_profile_mismatch")
    return [str(event)]


def business(d,tool,shop,profile,start,end):
    require(isinstance(d,dict) and d.get("success") is True and d.get("code")==1
            and type(d.get('recordsFiltered')) is int and d['recordsFiltered']>=0
            and isinstance(d.get('data'),list),'invalid_report_body')
    rows=[]
    summaries=0
    if tool==LOG:
        require(type(d["code"]) is int and type(start) is date and type(end) is date and start<=end
                and isinstance(profile,str) and re.fullmatch("[1-9][0-9]{0,30}",profile)
                and isinstance(shop,str) and shop.strip(),"invalid_log_scope")
    for no,x in enumerate(d['data'],1):
        require(isinstance(x,dict),'invalid_mcp_row')
        if tool==LOG:
            identity=_log_identity(x,shop,profile,start,end)
            campaign=x.get("campaignId")
            group=x.get("adGroupId")
        else:
            if x.get("profile_id") is None and x.get("campaign_id") is None and x.get("key") is None:
                summaries+=1
                require(summaries<=1,'ambiguous_summary')
                continue
            require(str(x.get('profile_id'))==profile and x.get("store_country")=='US'
                    and str(x.get("store_name")).lower()==shop.lower(),'mcp_profile_mismatch')
            campaign=x.get('campaign_id')
            group=x.get('ad_group_id')
            require(re.fullmatch('[1-9][0-9]{0,30}',str(campaign)),'missing_campaign')
            identity=[str(campaign)]
            if tool!=CAMPAIGN:
                require(re.fullmatch('[1-9][0-9]{0,30}',str(group)),'missing_group')
                identity.append(str(group))
            if tool==TERM:
                require(start==end and isinstance(x.get('query'),str) and x["query"].strip()
                        and x.get('sponsored_type') in ('sp','sb','sbv','hsa','sd')
                        and isinstance(x.get('record_id'),str) and x['record_id'],'missing_term_identity')
                obj=x.get("ads_object")
                require(obj in ("keyword","target"),"unknown_term_target")
                ident=x.get('keyword_id' if obj=="keyword" else 'target_id')
                require(re.fullmatch('[0-9]{1,31}',str(ident)),'missing_term_target')
                identity.extend([str(start),x["sponsored_type"],obj,str(ident),
                                 x.get('match_type'),x.get('target_match_type'),x['query']])
            if tool in (KEYWORD,TARGET):
                target=x.get('keyword_id') if tool==KEYWORD else x.get('target_id') or x.get("targeting_id")
                require(re.fullmatch('[0-9]{1,31}',str(target)),'missing_target')
                identity.append(str(target))
        rows.append((no,digest(canonical(identity)),str(campaign) if campaign else None,
                     str(group) if group else None,x))
    return rows


def capture(db,reader,tool,start,end,*,delay=1.0,max_pages=100,include_capture_id=False,
            receipt_clock=None,**extra):
    scope=bound(db)
    received=receive_pages(scope,reader,tool,start,end,delay=delay,max_pages=max_pages,
                           receipt_clock=receipt_clock,**extra)
    return store_pages(db,scope,tool,start,end,received,include_capture_id=include_capture_id)


def receive_pages(scope,reader,tool,start,end,*,delay=1.0,max_pages=100,receipt_clock=None,**extra):
    shop,sid,profile=scope
    params=request(tool,profile,start,end,**extra)
    filters={k:v for k,v in params.items() if k!='page'}
    page_size=100 if tool==LOG else int(params['length'])
    raw_pages=[];seen=set();expected=None
    for n in range(1,max_pages+1):
        if n>1:time.sleep(max(delay,1.0))
        args={**params,'page':n}
        content,d=reader.fetch(tool,args,profile)
        stamp=datetime.now(timezone.utc) if receipt_clock is None else receipt_clock().astimezone(timezone.utc)
        require(clean_keys(d),'sensitive_response_not_archived')
        batch=business(d,tool,shop,profile,start,end)
        if expected is None:expected=d['recordsFiltered']
        require(expected==d['recordsFiltered'] and len(batch)<=page_size,'report_total_changed')
        if tool==CAMPAIGN and params.get("ads_strategy")==["TimingTactics"]:
            require(expected<=max_pages*page_size,'report_limit_reached')
        for entry in batch:
            if tool==TERM:
                require(len(batch)<=200,"invalid_term_page")
            if params.get("campaign_id"):
                require(entry[2] in params["campaign_id"],"unexpected_campaign")
            if tool==LOG and params.get("module_name")==["TimingTactics"]:
                require(entry[4].get("from_source")=="分时策略","unexpected_strategy_source")
            require(entry[1] not in seen,'non_unique_ad_page')
            seen.add(entry[1])
        raw_pages.append((content,stamp,args,batch))
        if len(seen)==expected:break
        require(len(seen)<expected and len(batch)>0,'incomplete_ad_report')
    require(len(seen)==expected,'report_limit_reached')
    return filters,raw_pages,expected


def store_pages(db,scope,tool,start,end,received,*,include_capture_id=False):
    shop,sid,profile=scope
    filters,raw_pages,expected=received
    key=digest(canonical([shop,sid,profile,tool,filters,[[t.isoformat(),digest(raw)] for raw,t,a,b in raw_pages]]))
    with db.transaction():
        require(bound(db)==(shop,sid,profile),"store_binding_changed")
        with db.cursor().copy("""COPY lx_source.ad_capture(store_id,sid,profile_id,capture_id,tool_id,
                first_day,last_day,filters,status,expected,page_count,first_seen,last_seen) FROM STDIN""") as w:
            w.write_row((shop,sid,profile,key,tool,start,end,canonical(filters),'checked' if expected else 'empty',
                         expected,len(raw_pages),raw_pages[0][1],raw_pages[-1][1]))
        for n,(content,t,query,rows) in enumerate(raw_pages,1):
            oid,_=receipt(db,shop,'lingxing-mcp',tool,t,content,dict(query=query,at=t.isoformat()))
            db.execute("""INSERT INTO lx_source.ad_page(store_id,capture_id,receipt_id,page_no,row_count)
                       VALUES (%s,%s,%s,%s,%s)""",(shop,key,oid,n,len(rows)))
            if rows:
                with db.cursor().copy("""COPY lx_source.ad_row
                    (store_id,capture_id,receipt_id,page_no,row_no,object_key,campaign_id,group_id,raw_payload)
                     FROM STDIN""") as w:
                    for ordinal,identity,cid,gid,r in rows:
                        w.write_row((shop,key,oid,n,ordinal,identity,cid,gid,canonical(r)))
        counts=db.execute("""WITH pages AS MATERIALIZED (
             SELECT p.*,convert_from(r.content,'UTF8')::jsonb #> '{data,data}' AS payload
             FROM lx_source.ad_page p JOIN lx_source.receipt r USING(store_id,receipt_id)
             WHERE p.store_id=%s AND p.capture_id=%s)
            SELECT count(DISTINCT p.page_no),count(a.row_no),count(*) FILTER(WHERE a.row_no IS NOT NULL
                      AND s.obj IS DISTINCT FROM a.raw_payload)
              FROM pages p LEFT JOIN LATERAL jsonb_array_elements(p.payload)
                WITH ORDINALITY AS s(obj,num) ON true
              LEFT JOIN lx_source.ad_row a ON (a.store_id,a.capture_id,a.receipt_id,a.page_no,a.row_no)=
                           (p.store_id,p.capture_id,p.receipt_id,p.page_no,s.num)""",(shop,key)).fetchone()
        require(counts==(len(raw_pages),expected,0),"mcp_readback_failed")
    result=dict(tool=tool,rows=expected,pages=len(raw_pages),at=raw_pages[-1][1].astimezone(PT).isoformat(timespec="seconds"))
    if include_capture_id:
        result["capture_id"]=key
    return result
