"""Compare common, closed SP group days at field level.

A numeric zero is an observation. Missing ads, missing terms, incomplete metrics
and intraday snapshots never become implicit zeros or gaps in the wrong field.
"""
from decimal import Decimal,localcontext

from v6_group_compare import _FIELDS,_COUNTS
from v6_release import days,require
from v6_sp_reconciliation import pair


def _check(ok):
    require(ok,"invalid_group_comparison")


def summarize(comparison,report):
    _check(report["ad_type"]=="SP" and report["campaign_id"] and report["group_id"]
           and comparison["basis"]=="whole_group" and all(
               comparison[k]==report[k] for k in ("campaign_id","group_id")))
    series=comparison["days"]
    _check([row["day"] for row in series]==days(report["start_date"],report["end_date"]))
    summary={k:dict(comparable_days=0,different_days=0,product=None,terms=None,difference=None)
             for k in _FIELDS}
    with localcontext() as context:
        context.prec=92
        for row in series:
            a,b=row["product"],row["terms"]
            _check(type(row["linked"]) is bool and type(row["shared"]) is bool)
            if not row["linked"]:
                _check(not row["shared"] and a["status"]==b["status"]=="unlinked"
                       and all(v is None for side in (a,b) for k,v in side.items() if k!="status"))
            row["difference"]=dict.fromkeys(_FIELDS)
            if not row["linked"] or a["status"]!="ready" or b["status"]!="ready":
                continue
            for k,total in summary.items():
                x,y=a["values"][k],b["values"][k]
                if x is None or y is None:
                    continue
                _check(all(type(v) is int and 0<=v<=2**53-1 if k in _COUNTS
                           else type(v) is Decimal and v.is_finite() for v in (x,y)))
                delta=row["difference"][k]=x-y
                total["different_days"]+=int(delta!=0)
                total["comparable_days"]+=1
                for name,value in (("product",x),("terms",y),("difference",delta)):
                    total[name]=value if total[name] is None else total[name]+value
                    if k in _COUNTS:
                        _check(abs(total[name])<=2**53-1)
    fields=("release_id","store_id","stage","evidence_id","timezone","currency",
            "ad_type","start_date","end_date","targeted_as_of")
    for row in series:
        if row["linked"]:
            row["reconciliation"]=pair(row)
    return dict(comparison,summary=summary,**{k:report[k] for k in fields})
