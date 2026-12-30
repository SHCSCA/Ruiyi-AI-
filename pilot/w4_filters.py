"""Parameter, numeric and calendar rules shared by product and advertising reads."""
from datetime import date,timedelta
from decimal import Decimal
import re
from fastapi import HTTPException

METRICS=("spend","orders","clicks","acos","roas")
BOUNDS={p+"_"+k for k in METRICS for p in ("min","max")}
COMMON={"release_id","start_date","end_date","parent_asin","child_asin","category",
        "q","alert","page","page_size","query_id","export","sort_by","order"}|BOUNDS


def invalid():
    raise HTTPException(422,"请检查查询条件、日期或指标范围。")


def check(request,allowed,*,daily_terms=False):
    q=request.query_params
    if len(q.multi_items())!=len(q) or not set(q)<=set(allowed):
        invalid()
    for k,v in q.items():
        if len(v)>1500 or (v and not v.isprintable() and
                (k not in ("q","search") or not v.replace("\n"," ").replace("\r"," ").isprintable())):
            invalid()
        if k in BOUNDS and not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?",v):
            invalid()
    for key in METRICS:
        a,b=q.get("min_"+key),q.get("max_"+key)
        if a and b and Decimal(a)>Decimal(b):
            invalid()
    if not re.fullmatch("[1-9][0-9]{0,5}",q.get("page","1")):
        invalid()
    sizes={"20","50","100","366"} if daily_terms else {"20","50","100"}
    if q.get("page_size","20") not in sizes or q.get("export","csv")!="csv":
        invalid()
    if q.get("order","desc") not in ("asc","desc"):
        invalid()
    return q


def matches(q,metrics):
    for key in METRICS:
        value=metrics.get(key)
        lo,hi=q.get("min_"+key),q.get("max_"+key)
        if lo and (value is None or Decimal(str(value))<Decimal(lo)):
            return False
        if hi and (value is None or Decimal(str(value))>Decimal(hi)):
            return False
    return True


def period(q,ctx):
    try:
        first,last=(date.fromisoformat(q[k]) for k in ("start_date","end_date"))
    except (KeyError,ValueError):
        invalid()
    if not (str(first)==q["start_date"] and str(last)==q["end_date"] and
            ctx["first"]<=first<=last<=ctx["last"] and (last-first).days<366):
        invalid()
    return first,last


def days(start,end):
    return [start+timedelta(days=i) for i in range((end-start).days+1)]
