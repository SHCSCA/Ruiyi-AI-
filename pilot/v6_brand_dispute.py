"""Retain a bounded, independently replayable review of a held brand day.

No ad projection, product release or queue state is changed. The grouped
report is a two-row control with the full header, never a complete group list.
"""
from datetime import date,timezone
from decimal import Decimal,localcontext
from psycopg.pq import TransactionStatus

from v6_context import current
from v6_gap_attempts import latest
from v6_lingxing_pg import receipt
from v6_lingxing_read import CAMPAIGN, GROUP
from v6_metrics import PT
from v6_partial_brand import _Replay
from v6_read import snapshot
from v6_release import require
from v6_store import canonical,digest
import v6_mcp_brand as brand
import v6_report_gaps as gaps


KIND="held_brand_check_v1"
CAUSE="independent_daily_totals_differ"


def compare(product,activity,groups):
    """Separate unavailable metrics, positive-cost guard and exact differences."""
    with localcontext() as context:
        context.prec=64
        return _compare(product,activity,groups)


def _compare(product,activity,groups):
    fields={}
    for name in brand.ADDITIVE:
        left=activity.get(name)
        right=groups.get(name)
        missing=left is None or right is None
        state=(("optional_unavailable" if name=="ad_units" else "missing") if missing else
               "matched" if left==right else "different")
        fields[name]=dict(campaign=left,group=right,status=state,
                          difference=None if missing else left-right)
    spend=activity["spends"]
    require(isinstance(product,Decimal) and product.is_finite() and product>=0 and
            isinstance(spend,Decimal) and spend.is_finite(),"invalid_cost_review")
    return dict(product_spend=product,product_minus_campaign=product-spend,
                positive_campaign_spend=spend>0,metrics=fields,
                independent_match=spend>0 and all(f["status"] in ("matched","optional_unavailable")
                                                for f in fields.values()))


def _saved(db,scope,day,batch):
    # Read the entire linked set. Incomplete evidence must never cause a retry.
    rows=db.execute("""SELECT receipt_id,object_name,acquired_at,content,byte_sha256,attrs
       FROM lx_source.receipt WHERE store_id=%s AND origin='lingxing-mcp'
        AND attrs->>'kind'=%s AND attrs->>'day'=%s
       ORDER BY acquired_at,receipt_id""",(scope[0],KIND,str(day))).fetchall()
    if not rows:
        return None
    require(2<=len(rows)<=brand.MAX_PAGES+1,"invalid_review_page_count")
    packets=[]
    for key,tool,at,raw,sha,attrs in rows:
        require(tool in (CAMPAIGN,GROUP) and digest(raw)==sha and
                digest(canonical([scope[0],"lingxing-mcp",tool,sha,attrs]))==key and
                attrs.get("product_batch")==batch and attrs.get("time")==at.astimezone(timezone.utc).isoformat()
                and set(attrs)=={"product_batch","kind","day","time","query","ordinal"},
                "invalid_review_receipt")
        packets.append((attrs["ordinal"],tool,at,attrs["query"],raw))
    packets.sort(key=lambda x:x[0])
    require([r[0] for r in packets]==list(range(1,len(packets)+1)) and
            all(t==CAMPAIGN for _,t,*rest in packets[:-1]) and packets[-1][1]==GROUP and
            all(a[2]<=b[2] for a,b in zip(packets,packets[1:])) and
            packets[0][2].astimezone(PT).date()==packets[-1][2].astimezone(PT).date() and
            packets[-1][2]<=gaps._stamp(db),"invalid_review_manifest")
    return [r[2:] for r in packets]


def _result(scope,day,product,packets):
    reports=_Replay(packets[:-1],CAMPAIGN)
    pages,head=brand.collect(scope,day,reports,reports.clock,pause=lambda _:None,_recovery=True)
    control=_Replay(packets[-1:],GROUP)
    _,_,_,groups=gaps._control_header(scope,day,"brand",control)
    require(reports.index==len(pages)==len(packets)-1 and control.index==1,"review_count_drift")
    return dict(day=day,campaign_rows=sum(len(page[3]) for page in pages),
                campaign_at=packets[-2][0],control_at=packets[-1][0],pages=len(packets),
                **compare(product,head,groups))


def _guard(db,scope,day):
    ctx=current(db)
    now=gaps._stamp(db)
    today=gaps._validate(ctx,scope,"brand",day,now)
    state=latest(db,scope,day,day).get((day,"brand"))
    require(state and state["state"]=="held" and state["reason"]==CAUSE and
            gaps._absent(db,scope,"brand",day),"review_not_required")
    return ctx["batches"][day],today,ctx


def review(db,day,*,collect=False):
    """Explicit single-date operator check on the same host as the advertising jobs."""
    require(type(day) is date and type(collect) is bool and db.autocommit
            and db.info.transaction_status==TransactionStatus.IDLE,"idle_review_required")
    return _review(db,day,collect)


def _review(db,day,collect):
    scope=gaps._scope(db)
    name=f"ruiyi:ad-recovery:{scope[0]}:{scope[2]}:brand:{day}"
    require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(name,)).fetchone()==(True,),
            "review_busy")
    try:
        with snapshot(db):
            batch,today,ctx=_guard(db,scope,day)
            product=gaps._control(db,ctx,"brand",day,cross_check=True)
            previous=_saved(db,scope,day,batch)
            if previous:
                return dict(_result(scope,day,product,previous),source="archive")
            if not collect:
                return dict(day=day,source="missing")
            gaps._capacity(db)
        from v6_history_worker import CheckedReader
        reader=CheckedReader(db,day,today)
        pages,header=brand.collect(scope,day,reader,lambda:gaps._stamp(db),_recovery=True)
        tool,params,body,control=gaps._control_header(scope,day,"brand",reader)
        at=gaps._stamp(db)
        require(at.astimezone(PT).date()==today and pages[0][0].astimezone(PT).date()==today
                and pages[-1][0]<=at and tool==GROUP,"review_clock_changed")
        packets=[p[:3] for p in pages]+[(at,params,body)]
        with db.transaction():
            require(gaps._scope(db)==scope and _guard(db,scope,day)[:2]==(batch,today)
                    and _saved(db,scope,day,batch) is None,"review_scope_changed")
            gaps._capacity(db)
            for i,(when,query,raw) in enumerate(packets,1):
                attrs=dict(kind=KIND,product_batch=batch,day=str(day),query=query,ordinal=i,
                           time=when.astimezone(timezone.utc).isoformat())
                _,added=receipt(db,scope[0],"lingxing-mcp",GROUP if i==len(packets) else CAMPAIGN,
                                when,raw,attrs)
                require(added,"review_exists")
            stored=_saved(db,scope,day,batch)
            require(stored==packets,"review_bytes_differ")
            outcome=_result(scope,day,product,stored)
            require(outcome["metrics"]==compare(product,header,control)["metrics"] and
                    gaps._stamp(db).astimezone(PT).date()==today,"review_replay_changed")
            gaps._capacity(db)
        return dict(outcome,source="new")
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(name,)).fetchone()==(True,),
                    "review_lock_lost")
