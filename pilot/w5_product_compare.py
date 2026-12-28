"""Offline W5 acceptance only: independently reconstruct every closed day, then compare the approved read set."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256

from v6_release import require
from v6_traffic_fields import quotient
from w5_product_sql import PINS, STORE_DAYS

_DAY=timedelta(days=1)
_BASE="""
    SELECT m.d,f.parent_asin,f.child_asin,f.amount,f.spend,f.ad_sales_amount,f.acos,f.tacos,f.roas
    FROM unnest(%(dates)s::date[],%(source)s::text[]) AS m(d,bid)
    CROSS JOIN LATERAL (
        SELECT parent_asin,child_asin,amount,spend,ad_sales_amount,acos,tacos,roas
          FROM v6.focus_product_daily f
         WHERE f.store_id=%(store)s AND f.sid=%(sid)s AND f.scope_id=%(scope)s
           AND f.report_date=m.d AND f.batch_id=m.bid AND f.captured_at<=%(cutoff)s
           AND f.currency_code='USD' AND f.source_scope='asin'
           AND f.report_date BETWEEN %(first)s AND %(last)s OFFSET 0
    ) f ORDER BY 1,2,3
"""
_PROJECTED="""
    SELECT m.d,f.parent_asin,f.child_asin,f.sales,f.spend,f.ad_sales,f.acos,f.tacos,f.roas
      FROM unnest(%(dates)s::date[],%(keys)s::text[]) AS m(d,bid)
      CROSS JOIN LATERAL (
        SELECT parent_asin,child_asin,sales,spend,ad_sales,acos,tacos,roas
          FROM w5.dm_{kind}_daily f
         WHERE f.store_id=%(store)s AND f.sid=%(sid)s AND f.marketplace=%(market)s
           AND f.pacific_date=m.d AND f.batch_id=m.bid OFFSET 0
      ) f ORDER BY 1,2,3
"""
_NAMES=("sales","spend","ad_sales","acos","tacos","roas")


def _combine(values):
    sales,spend,ad=sum(x[0] for x in values),sum(x[1] for x in values),sum(x[2] for x in values)
    return (sales,spend,ad,quotient(spend,ad),quotient(spend,sales),quotient(ad,spend,1))


def _rows(rows):
    index={}
    for day,p,c,*values in rows:
        key=day,p,c
        require(key not in index and None not in values[:3],"invalid_acceptance_row")
        index[key]=tuple(values)
    return index


def _compare(a,b):
    gaps=dict.fromkeys(_NAMES,Decimal(0))
    mismatch=set()
    if set(a)!=set(b):
        mismatch.update(key[0] for key in a.keys()^b.keys())
    for k in a.keys()&b.keys():
        for field,x,y in zip(_NAMES,a[k],b[k],strict=True):
            if x!=y:
                mismatch.add(k[0])
                if None in (x,y):
                    gaps[field]=None
                elif gaps[field] is not None:
                    gaps[field]=max(gaps[field],abs(x-y))
    return {"old":len(a),"new":len(b),"days_different":len(mismatch),
            "first_difference":str(min(mismatch)) if mismatch else None,
            "max_abs":{k:str(v) if v is not None else None for k,v in gaps.items()}}


def compare(db,ctx):
    """Use an offline, read-only verifier, not an online role or an unbounded latest selection."""
    last=ctx["closed_through"]
    first=last-364*_DAY
    dates=[first+i*_DAY for i in range(365)]
    args=dict(store=ctx["store_id"],sid=ctx["sid"],market=ctx.get("marketplace","US"),
              scope=ctx["scope_id"],cutoff=ctx["published"],dates=dates,first=first,last=last,
              release=ctx["publish_id"],source=[ctx["batches"][d] for d in dates])
    mapping=dict(db.execute(PINS,args))
    require(set(mapping)==set(dates),"incomplete_product_calendar")
    args["keys"]=[mapping[d] for d in dates]
    before=_rows(db.execute(_BASE,args))
    after=_rows(db.execute(_PROJECTED.format(kind="child"),args))
    grouped,by_day=defaultdict(list),defaultdict(list)
    for (d,p,c),vals in before.items():
        grouped[(d,p,"")].append(vals)
        by_day[(d,"","")].append(vals)
    parents={k:_combine(v) for k,v in grouped.items()}
    store={k:_combine(v) for k,v in by_day.items()}
    seen=_rows(db.execute(_PROJECTED.format(kind="parent"),args))
    projected={k:_combine([v]) for k,v in seen.items()}
    totals={(d,"",""):_combine([values]) for d,_,*values in db.execute(STORE_DAYS,args)}
    result=dict(first=str(first),last=str(last),days=len(dates),
                child=_compare(before,after),parent=_compare(parents,projected),store=_compare(store,totals),
                totals={n:str(sum(v[i] for v in store.values())) for i,n in enumerate(_NAMES[:3])},
                daily_sha256=sha256(repr(sorted(store.items())).encode()).hexdigest())
    result["passed"]=(len(before)==365*28 and len(parents)==365*4 and len(store)==365
                      and all(result[k]["days_different"]==0 for k in ("child","parent","store")))
    return result
