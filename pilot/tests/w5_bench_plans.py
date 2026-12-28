"""Capture the real SQL of sequential HTTP probes. Never instrument latency samples."""
from __future__ import annotations
from collections import Counter,defaultdict
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import re
from time import perf_counter_ns
from unittest.mock import patch

import psycopg

from w5_bench_guard import PROTECTED, TABLES, WEB, connection, set_scope


def walk(node):
    yield node
    for child in node.get("Plans",()):
        yield from walk(child)


def statement_text(cur, query):
    if isinstance(query,str):
        return query
    if isinstance(query,bytes):
        return query.decode("utf8")
    return query.as_string(cur.connection)


def explain(db,query,args,counts):
    report=db.execute("EXPLAIN (ANALYZE, BUFFERS, VERBOSE, FORMAT JSON) "+query,args).fetchone()[0][0]
    plan=report["Plan"]
    scans=[]
    bad=[]
    for node in walk(plan):
        name=node.get("Relation Name")
        if not name or "Scan" not in node["Node Type"]:
            continue
        kind=node["Node Type"]
        schema=node.get("Schema","w5")
        scans.append([schema+"."+name,kind,node.get("Index Name"),node["Actual Rows"],node["Actual Loops"]])
        if "Seq Scan" in kind and counts.get(name,0)>10_000:
            bad.append([schema+"."+name,counts[name]])
    return dict(execution_ms=report["Execution Time"],planning_ms=report["Planning Time"],
                shared_hit=plan["Shared Hit Blocks"],shared_read=plan["Shared Read Blocks"],
                returned=plan["Actual Rows"],temp_written=plan.get("Temp Written Blocks",0),
                scans=scans,large_seq_scans=bad)


class Capture:
    """Observe the execute() call, leaving result sets and observed role untouched."""
    def __init__(self):
        self.route=None
        self.statements={}
        self.operations=Counter()
        self.raw=[]
        self.unexpected=[]
        self.unsupported=[]
        self.queries=defaultdict(list)
        self.times=defaultdict(list)
        self.scope=defaultdict(dict)
        self.actors=defaultdict(Counter)

    @contextmanager
    def installed(self):
        original=psycopg.Cursor.execute
        def execute(cur,query,params=None,**kwargs):
            route=self.route
            start=perf_counter_ns()
            try:
                return original(cur,query,params,**kwargs)
            finally:
                if route:
                    elapsed=(perf_counter_ns()-start)/1e6
                    try:
                        self.observe(cur,query,params,route,elapsed)
                    except Exception as exc:
                        self.unsupported.append([route,type(exc).__name__])
        with patch.object(psycopg.Cursor,"execute",execute):
            yield self

    def observe(self,cur,query,params,route,elapsed):
        user=cur.connection.info.user
        self.operations[user]+=1
        self.actors[route][user]+=1
        command=statement_text(cur,query)
        text=re.sub(r"(?s)/\*.*?\*/|--[^\n]*"," ",command).lstrip().lower().replace('"','')
        digest=hashlib.sha256(command.encode()).hexdigest()[:16]
        if PROTECTED.search(text):
            self.raw.append([route,user,digest])
        if not re.match(r"(select|with|table)\b",text):
            return
        if user!=WEB:
            if re.search(r"\bw5\.(dm_|dwd_|product_store_day|product_window|ad_[a-z_]+)",text):
                self.unexpected.append([route,user,digest])
            return
        if "set_config(" in text:
            names=re.findall(r"set_config\(\s*'(w5\.[a-z_]+)'\s*,\s*%s\s*,\s*true\s*\)",text)
            if names and isinstance(params,(list,tuple)) and len(params)==len(names):
                self.scope[route].update(zip(names,params))
            return
        # Distinguish even the same SQL text executed with a different date
        # or group. Only fingerprints and timings, never binds, leave memory.
        local=self.scope[route].copy()
        key=digest+"-"+hashlib.sha256(repr((params,local)).encode()).hexdigest()[:10]
        if key not in self.statements:
            self.statements[key]=(command,deepcopy(params),local)
        self.queries[key].append(route)
        self.times[route].append((key,elapsed))

    def audit(self,counts,parents):
        explained=[]
        captured=set()
        long_scan=[]
        timed={}
        by_key={}
        with connection("RUIYI_W5_DSN") as db,db.transaction():
            set_scope(db,parents)
            planner=dict(db.execute("""SELECT name,setting FROM pg_settings
                WHERE name IN ('enable_seqscan','work_mem','max_parallel_workers_per_gather',
                               'shared_buffers','jit','plan_cache_mode')""").fetchall())
            for key,(query,args,local) in self.statements.items():
                routes=sorted(set(self.queries[key]))
                record=dict(id=key,routes=routes,role=WEB)
                try:
                    with db.transaction():
                        for name in ("w5.keywords","w5.selected_child"):
                            db.execute("SELECT set_config(%s,%s,true)",(name,local.get(name,"")))
                        info=explain(db,query,args,counts)
                    record.update(info)
                    by_key[key]=info["execution_ms"]
                    if info["large_seq_scans"]:
                        long_scan.append(dict(id=key,routes=routes,relations=info["large_seq_scans"]))
                    for name,*_ in info["scans"]:
                        captured.add(name.split(".")[-1])
                except Exception as exc:
                    record.update(error=type(exc).__name__,sqlstate=getattr(exc,"sqlstate",None))
                explained.append(record)
        for route,samples in self.times.items():
            timed[route]=dict(queries=len(samples),original_sql_ms=round(sum(e for _,e in samples),3),
                execution_ms=round(sum(by_key.get(k,0) for k,_ in samples),3),
                event_queries=sum("dwd_ad_config_change_log" in self.statements[k][0] for k,_ in samples))
        missing=sorted(set(TABLES)-captured)
        failed=[r for r in explained if "error" in r]
        absent=[route for route,calls in self.actors.items() if calls[WEB]==0]
        clean=bool(explained and not absent and not missing and not failed and not long_scan and not self.raw
                 and not self.unsupported and not self.unexpected and planner.get("enable_seqscan")=="on")
        return dict(ok=clean,plans=explained,explained=len(by_key),errors=failed,missing=missing,
                    large_seq_scans=long_scan,raw_reads=self.raw,unexpected_role=self.unexpected,
                    capture_errors=self.unsupported,role_calls=dict(self.operations),planner=planner,
                    per_route=timed,roles_by_route={k:dict(v) for k,v in self.actors.items()},
                    without_web_queries=absent)
