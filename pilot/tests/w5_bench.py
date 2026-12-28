"""One authenticated, socket-isolated W5 HTTP run. No data creation or retries here."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager,ExitStack
from datetime import timedelta
import gzip
import csv
import io
import json
import math
import os
import random
import socket
from threading import Barrier,Thread
import time

import httpx
import uvicorn

from w5_bench_guard import (
    BATCH,connection,guard,inventory,require,roles,static_audit,
)
from w5_bench_plans import Capture

SEED=20261228
USERS=10
SERIAL=50
PER_USER=100
DAY=timedelta(days=1)
CAMPAIGN="710000001"
GROUP="720000001"
BASE="/api/v2/"
CORE=("overview","daily","matrix","flat","timeline","timeline_year")
LISTS=("campaigns","terms","placements")
CACHED=("settled_overview","settled_daily","settled_matrix")


def scenarios(last,child):
    """Fixed daily boundaries from the isolated publication. Date windows are inclusive."""
    previous=last-DAY
    closed=last-3*DAY
    group="ads/groups/"+GROUP+"/"
    campaign="ads/campaigns/"+CAMPAIGN+"/"
    items={}

    def add(label,path,size=7,end=previous,**options):
        q=dict(release_id=BATCH,start_date=str(end-(size-1)*DAY),end_date=str(end),**options)
        items[label]=(BASE+path,q)

    items["context"]=(BASE+"operations/context",{})
    items["keywords"]=(BASE+"products/"+child+"/core-keywords",dict(release_id=BATCH,hot=0))
    for kind in ("product","category","campaign","group"):
        args={"campaign_id":CAMPAIGN} if kind=="group" else {}
        add("picker_"+kind,"entities",kind=kind,page_size=20,**args)
    add("ads_picker","ads/entities",kind="campaign",page_size=20)
    add("overview","overview/trend",compare_mode="metric",include_today=0)
    add("overview_live","overview/trend",1,last,compare_mode="time",include_today=1)
    add("overview_year","overview/trend",365,last,compare_mode="time",include_today=1)
    add("daily","daily/summary",30,granularity="day",compare_base="t2",page_size=20)
    add("daily_week","daily/summary",30,granularity="week",compare_base="avg7",page_size=20)
    add("daily_month","daily/summary",365,last,granularity="month",compare_base="avg7",page_size=50)
    add("matrix","matrix",view="parent",page_size=20)
    add("flat","matrix",30,view="child",page_size=50)
    add("parent_day","matrix",1,view="parent",page_size=50)
    add("child_day","matrix",1,view="child",page_size=20)
    add("matrix_scoped","matrix",9,view="child",child_asin=child,page_size=20)
    add("campaigns","ads/campaigns",window=7,page_size=20)
    add("campaigns_wide","ads/campaigns",window=7,page_size=50)
    for item in ("terms","targetings","negatives"):
        add(item,group+item,campaign_id=CAMPAIGN,window=7,page_size=20)
    add("placements",campaign+"placements",group_id=GROUP,window=7,page_size=20)
    add("hourly",campaign+"hourly-performance",group_id=GROUP,day=str(previous),window=7)
    add("timeline",campaign+"timeline",1,previous,group_id=GROUP,day=str(previous),window=7,page_size=20)
    add("timeline_year",campaign+"timeline",365,last,group_id=GROUP,window=7,page_size=50)
    for key in CACHED:
        parent=key.removeprefix("settled_")
        path,params=items[parent]
        items[key]=(path,{**params,"start_date":str(closed-6*DAY),"end_date":str(closed)})
    return items


@contextmanager
def local_service():
    from app import app
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1",0))
        origin="http://127.0.0.1:"+str(listener.getsockname()[1])
        server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",proxy_headers=False,
            access_log=False,log_level="critical",timeout_keep_alive=30,timeout_graceful_shutdown=8))
        thread=Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True)
        thread.start()
        try:
            deadline=time.monotonic()+15
            while thread.is_alive() and not server.started and time.monotonic()<deadline:
                time.sleep(.03)
            require(server.started,"isolated application did not start")
            yield origin
        finally:
            server.should_exit=True
            thread.join(10)


def signin(stack,origin,user):
    client=stack.enter_context(httpx.Client(base_url=origin,trust_env=False,follow_redirects=False,
        headers={"Origin":origin,"Accept-Encoding":"gzip"},timeout=12))
    response=client.post(BASE+"auth/login",json={"username":user,"password":os.environ["W5_BENCH_PASSWORD"]})
    require(response.status_code==200,"benchmark login failed")
    who=response.json()
    require(who["user"]["username"]==user and "/workbench-next" in who["menus"],"invalid benchmark identity")
    require({"matrix:read","ads:read","terms:read","overview:read"}<=set(who["permissions"]),
            "benchmark account is missing core permissions")
    client.headers["X-CSRF-Token"]=who["csrf_token"]
    return client


def request(client,key,case,pins=None):
    """Client clock spans the HTTP request through the last byte, including dependencies and server work."""
    path,q=case
    then=time.perf_counter_ns()
    record=dict(route=key,http=0,encoding="none",hit=False,bytes=0,raw_bytes=0,rows=None)
    try:
        reply=client.get(path,params=q)
        record["ms"]=(time.perf_counter_ns()-then)/1e6
        record["http"]=reply.status_code
        record["hit"]=reply.headers.get("x-w5-cache","").upper()=="HIT"
        record["raw_bytes"]=len(reply.content)
        if reply.headers.get("content-encoding","").lower()=="gzip":
            record.update(bytes=reply.num_bytes_downloaded,encoding="wire")
        else:
            record.update(bytes=len(gzip.compress(reply.content,compresslevel=6,mtime=0)),encoding="level6")
        if reply.status_code!=200:
            record["error"]="http_"+str(reply.status_code)
            return record
        body=reply.json()
        if pins is not None and body.get("query_id"):
            pins[key]=body["query_id"]
        if body.get("release_id")!=BATCH:
            record["error"]="wrong_release"
        if key=="context":
            if not body.get("last_day"):
                record["error"]="no_calendar"
        else:
            data=body.get("items")
            if not isinstance(data,list):
                record["error"]="not_a_list"
            else:
                record["rows"]=len(data)
                if not data and key not in ("keywords","picker_category"):
                    record["error"]="empty_sample"
                if "page_size" in q and len(data)>q["page_size"]:
                    record["error"]="unpaged_results"
                if key in ("matrix","flat","parent_day","child_day","settled_matrix"):
                    total=520 if q["view"]=="parent" else 2080
                    if body.get("total")!=total or len(data)!=q["page_size"]:
                        record["error"]="matrix_cardinality"
                if key=="timeline" and body.get("total",len(data))<16:
                    record["error"]="missing_timeline_sample"
        if key=="overview_live" and record["hit"]:
            record["error"]="current_day_cached"
    except Exception as exc:
        record.setdefault("ms",(time.perf_counter_ns()-then)/1e6)
        record["error"]=type(exc).__name__
    return record


def download(client,key,case,pin):
    path,q=case
    if not pin:
        return dict(route=key,error="no_identity_digest")
    try:
        then=time.perf_counter_ns()
        reply=client.get(path,params={**q,"query_id":pin,"export":"csv"})
        elapsed=(time.perf_counter_ns()-then)/1e6
        result=dict(route=key,http=reply.status_code,ms=round(elapsed,4),bytes=len(reply.content))
        if reply.status_code!=200 or not reply.headers.get("content-type","").startswith("text/csv"):
            return dict(result,error="invalid_csv_response")
        rows=csv.reader(io.StringIO(reply.content.decode("utf-8-sig"),newline=""))
        fields=next(rows)
        count=0
        for row in rows:
            if len(row)!=len(fields):
                return dict(result,error="malformed_csv_row")
            count+=1
        if not count or key=="matrix" and count!=520+2080 or key=="daily" and count!=30:
            return dict(result,error="unexpected_row_count",rows=count)
        return dict(result,rows=count)
    except Exception as exc:
        return dict(route=key,error=type(exc).__name__)


def percentile(samples,level):
    ordered=sorted(samples)
    return ordered[math.ceil(level*len(ordered))-1] if ordered else None


def stats(rows):
    ms=[r["ms"] for r in rows]
    failures=Counter(r["error"] for r in rows if "error" in r)
    quantiles={name:percentile(ms,q) for name,q in (("p50",.50),("p95",.95),("p99",.99),("max",1))}
    return dict(n=len(rows),errors=sum(failures.values()),causes=dict(failures),
                hits=sum(r["hit"] for r in rows),max_bytes=max((r["bytes"] for r in rows),default=0),
                **{k:round(v,4) if v is not None else None for k,v in quantiles.items()})


def grouped(rows):
    return {label:stats([row for row in rows if row["route"]==label])
            for label in sorted({row["route"] for row in rows})}


def probe(client,cases,parents,counts):
    trace=Capture()
    samples=[]
    exports=[]
    pins={}
    with trace.installed():
        for name,case in cases.items():
            trace.route=name
            samples.append(request(client,name,case,pins))
            trace.route=None
        for name in ("daily","matrix","campaigns","terms"):
            trace.route="csv_"+name
            exports.append(download(client,name,cases[name],pins.get(name)))
            trace.route=None
    plans=trace.audit(counts,parents)
    return samples,plans,exports


def single(client,cases):
    # Probe above already made one call on each path. No cache flushing or synthetic responses.
    schedule=list(CORE+LISTS+CACHED)*SERIAL
    random.Random(SEED).shuffle(schedule)
    return [request(client,key,cases[key]) for key in schedule]


def concurrent(clients,cases):
    # One independent role-bound login, HTTP keep-alive client and queue per operator.
    mix=("overview","overview","daily","matrix","matrix","flat","campaigns","terms","placements",
         "timeline","hourly","campaigns_wide","settled_daily","settled_matrix","settled_overview",
         "overview_live","daily_week","targetings","negatives","timeline_year")
    require(PER_USER%len(mix)==0,"mixed workload requires an integral number of cycles")
    barrier=Barrier(len(clients)+1,timeout=15)
    def worker(pair):
        index,client=pair
        sequence=list(mix)*(PER_USER//len(mix))
        random.Random(SEED+index).shuffle(sequence)
        barrier.wait()
        return [request(client,key,cases[key]) for key in sequence]
    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
        jobs=[pool.submit(worker,pair) for pair in enumerate(clients)]
        start=time.perf_counter()
        barrier.wait()
        rows=[event for job in jobs for event in job.result()]
        duration=time.perf_counter()-start
    return rows,duration


def cache_info():
    from redis import Redis
    client=Redis.from_url(os.environ["RUIYI_W5_REDIS_URL"],socket_timeout=2)
    try:
        require(client.ping(),"isolated Redis unavailable")
        prefix=os.environ["RUIYI_W5_CACHE_PREFIX"]
        return sum(1 for _ in client.scan_iter(match=prefix+"*",count=200))
    finally:
        client.close()


def summary(initial,plans,serial,mixed,seconds,keys):
    all_rows=initial+serial+mixed
    hit_rows=[r for r in serial if r["route"] in CACHED and r["hit"] and "error" not in r]
    def slowest(names):
        metrics=[percentile([r["ms"] for r in serial if r["route"]==name],.95) for name in names]
        return max(metrics)
    core=slowest(CORE)
    lists=slowest(LISTS)
    hit=percentile([r["ms"] for r in hit_rows],.95)
    mixed_p99=percentile([r["ms"] for r in mixed],.99)
    size=max(r["bytes"] for r in all_rows)
    times=plans["per_route"]
    timeline_keys=("timeline","timeline_year")
    read_times=[times[k]["execution_ms"] for k in timeline_keys if k in times and times[k]["event_queries"]]
    event=max(read_times,default=None)
    def limit(value,ceiling,condition=True):
        return dict(value=round(value,4) if value is not None else None,limit=ceiling,
                    ok=bool(condition and value is not None and value<=ceiling))
    failures=[r for r in all_rows if "error" in r]
    sla={
        "core_p95_ms":limit(core,300),
        "settled_hit_p95_ms":limit(hit,80,keys>0 and all(
            any(row["route"]==name for row in hit_rows) for name in CACHED)),
        "timeline_db_ms":limit(event,50,len(read_times)==2),
        "lists_p95_ms":limit(lists,400),
        "operating_json_gzip_bytes":limit(size,50000),
        "mixed_p99_ms":limit(mixed_p99,1000,len(mixed)==USERS*PER_USER and not any("error" in r for r in mixed)),
    }
    return dict(ok=not failures and all(v["ok"] for v in sla.values()),sla=sla,
                probe=initial,serial=grouped(serial),settled_hits=stats(hit_rows),redis_keys=keys,
                mixed={**stats(mixed),"users":USERS,"seconds":round(seconds,4),
                       "requests_per_second":round(len(mixed)/seconds,2),"routes":grouped(mixed)},
                errors=grouped(failures),encoding=dict(Counter(r["encoding"] for r in all_rows)),
                total_samples=len(all_rows),seed=SEED,failures=len(failures),error_pct=100*len(failures)/len(all_rows))


def main():
    result=dict(ok=False)
    try:
        result["isolation"]=guard()
        result["audit"]=static_audit()
        with connection("RUIYI_V6_INTEGRATION_DSN") as owner:
            capacity,parents,first_child,last=inventory(owner)
            result["fixture"]=capacity
            result["roles"]=roles(owner,parents,last)
        result["initial_redis_keys"]=cache_info()
        cases=scenarios(last,first_child)
        with local_service() as origin,ExitStack() as stack:
            admin=signin(stack,origin,"admin")
            users=[signin(stack,origin,f"operator{i:02d}") for i in range(1,USERS+1)]
            initial,plans,exports=probe(admin,cases,parents,capacity["counts"])
            result["plans"]=plans
            result["probe"]=initial
            result["exports"]=exports
            serial=single(admin,cases)
            mixed,seconds=concurrent(users,cases)
            result.update(summary(initial,plans,serial,mixed,seconds,cache_info()))
            result["logout"]=sum(client.post(BASE+"auth/logout").status_code==200 for client in [admin,*users])
        result["ok"]=all([result["ok"],result["roles"]["ok"],result["audit"]["ok"],plans["ok"],
                          result["logout"]==USERS+1,not any("error" in r for r in exports)])
    except Exception as exc:
        import traceback
        result.update(ok=False,error=type(exc).__name__,sqlstate=getattr(exc,"sqlstate",None),
                      where=[(f.filename.split("/")[-1],f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-5:]])
        if type(exc) is RuntimeError and str(exc).startswith(("unexpected","unapproved","missing","incomplete","wrong",
                                                             "independent","isolated","benchmark","unsafe","different")):
            result["reason"]=str(exc)[:100]
    return result


if __name__=="__main__":
    output=main()
    print(json.dumps(output,ensure_ascii=False,allow_nan=False))
    raise SystemExit(0 if output["ok"] else 1)
