"""Projection-only read-through cache. No cached identity or mutable session data."""
import gzip
import hashlib
import inspect
import json
import os
import threading
import time
from datetime import date,datetime,timedelta
from decimal import Decimal
from functools import lru_cache,wraps

import redis
from fastapi import HTTPException
from fastapi.responses import Response

from v6_metrics import PT
from v6_store import canonical
from w5_runtime import web,head,confirm_current

MAX=50_000
TTL=6*3600
DAY=timedelta(days=1)
_guard=threading.Lock()
_until=0.0
_PREFIX="ruiyi:w5:version1"
_KINDS=(list,tuple,dict,set,frozenset)


@lru_cache(maxsize=2)
def _client(url):
    return redis.Redis.from_url(url,socket_connect_timeout=.08,socket_timeout=.12,
           max_connections=12,retry_on_timeout=False,decode_responses=False)


def _redis(method,key,value=None):
    global _until
    url=os.environ.get("RUIYI_W5_REDIS_URL")
    if not url or time.monotonic()<_until:
        return None
    try:
        store=_client(url)
        if method=="get":
            return store.get(key)
        return store.set(key,value,ex=TTL)
    except (redis.RedisError,OSError,ValueError):
        with _guard:
            _until=time.monotonic()+5
        return None


def cache_key(ctx,access,domain,params):
    auth=[access.principal.username,access.principal.role,sorted(access.permissions),
          access.auth_version,ctx["scope_version"],sorted(access.parents)]
    version=[ctx["store_id"],ctx["sid"],ctx["marketplace"],ctx["release_id"],ctx["manifest_sha256"],
             ctx["data_version"],ctx.get("preference_version",0),domain]
    data=json.dumps([auth,version,params],default=str,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    return os.getenv("RUIYI_W5_CACHE_PREFIX",_PREFIX)+":"+hashlib.sha256(data.encode()).hexdigest()


def _pack(obj):
    if isinstance(obj,datetime):
        return ["ts",obj.isoformat()]
    if isinstance(obj,date):
        return ["day",str(obj)]
    if isinstance(obj,Decimal):
        return ["n",str(obj)]
    if isinstance(obj,dict):
        return ["d",[[_pack(k),_pack(v)] for k,v in obj.items()]]
    if isinstance(obj,_KINDS):
        return [type(obj).__name__,[_pack(v) for v in obj]]
    if type(obj) in (float,int,bool,str) or obj is None:
        return obj
    raise TypeError("uncacheable")


def _unpack(obj):
    if not isinstance(obj,list):
        return obj
    k,v=obj
    if k=="d":
        return {_unpack(a):_unpack(b) for a,b in v}
    if k in ("ts","day","n"):
        return {"ts":datetime.fromisoformat,"day":date.fromisoformat,"n":Decimal}[k](v)
    return {"tuple":tuple,"list":list,"set":set,"frozenset":frozenset}[k](map(_unpack,v))


def cutoff(ctx):
    return min(ctx["last"],datetime.now(PT).date())-3*DAY


def segment(ctx,access,domain,start,end,params,load):
    """Materialize the closed part only. Live numerators are always read from PG."""
    if end>cutoff(ctx) or start>end or not os.getenv("RUIYI_W5_REDIS_URL"):
        return load()
    key=cache_key(ctx,access,domain,[str(start),str(end),str(params)])
    encoded=_redis("get",key)
    if encoded:
        try:
            return _unpack(json.loads(encoded))
        except (ValueError,TypeError,KeyError,RecursionError):
            pass
    obj=load()
    try:
        data=json.dumps(_pack(obj),ensure_ascii=False,separators=(",",":")).encode()
        if len(data)<=1024**2:
            _redis("set",key,data)
    except (ValueError,TypeError,RecursionError):
        pass
    return obj


def _page_key(request,ctx,access):
    q=request.query_params
    # Historical SP operations now include later overrides and current readbacks.
    if getattr(getattr(request,"url",None),"path","").endswith("/timeline") and q.get("ad_type","SP") in ("SP","ALL"):
        return None
    if "export" in q or "end_date" not in q or "start_date" not in q:
        return None
    try:
        end=date.fromisoformat(q["end_date"])
        start=date.fromisoformat(q["start_date"])
    except ValueError:
        return None
    if not ctx["first"]<=start<=end<=cutoff(ctx):
        return None
    return cache_key(ctx,access,"page:"+request.url.path,sorted(q.multi_items()))


def _compact(request,body):
    if len(body)<MAX:
        return body
    if request.url.path=="/api/v2/overview/trend":
        doc=json.loads(body)
        # Keep every chart metric, traffic and all dates. No audit/source envelopes.
        keep={"sales","spend","ad_sales","acos","tacos","roas","units","orders","sessions","page_views"}
        for item in doc.get("items",[]):
            for which in ("metrics","previous"):
                if isinstance(item.get(which),dict):
                    item[which]={k:v for k,v in item[which].items() if k in keep}
        body=json.dumps(doc,ensure_ascii=False,separators=(",",":")).encode()
    if len(body)>MAX and len(gzip.compress(body,compresslevel=6,mtime=0))>MAX:
        raise HTTPException(422,"结果较大，请减少每页条数或缩小查询范围。")
    return body


def gateway(fn):
    """An authenticated endpoint and cache lookup share one read-only transaction."""
    @wraps(fn)
    def serve(*args,**kwargs):
        from w4_access import pin,scope,required
        request=kwargs.get("request") or args[0]
        permission=required("GET",request.url.path)
        access=scope(request,permission)
        release=pin(request)
        export="export" in request.query_params
        with web(export) as db:
            ctx=head(db,access,release)
            confirm_current(db,access)
            key=_page_key(request,ctx,access)
            if key:
                prior=_redis("get",key)
                if prior:
                    return Response(prior,media_type="application/json",headers={"X-W5-Cache":"HIT"})
            request.state.w5_bound=(db,ctx)
            try:
                reply=fn(*args,**kwargs)
            finally:
                request.state.w5_bound=None
            if reply.status_code==200 and "application/json" in reply.headers.get("content-type",""):
                body=_compact(request,reply.body)
                if key:
                    _redis("set",key,body)
                reply=Response(body,media_type="application/json",
                      headers={"X-W5-Cache":"MISS" if key else "BYPASS"})
            return reply
    serve.__signature__=inspect.signature(fn,eval_str=True)
    return serve
