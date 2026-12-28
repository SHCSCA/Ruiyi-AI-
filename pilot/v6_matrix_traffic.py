"""Enrich a pinned matrix page with product metrics in its existing read snapshot."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, localcontext

import v6_focus as focus
from v6_group_sources import _verified
from v6_metrics import InvalidEvidence, report_rate
import v6_parent_traffic as parent_source
from v6_release import require
from v6_traffic_fields import coverage, created_day, number, notices, quotient


# No independent latest selection, unrelated listings, ODS lookups or one call per child.
_FIELDS = ("order_items", "volume", "amount", "spend", "ad_sales_amount", "clicks", "impressions",
           "ad_order_quantity", "ads_sales_volume_quantity", "natural_orders", "sessions_total",
           "page_views_total", "unit_session_percentage", "volume_cvr", "ad_cvr", "ad_ctr", "ad_cpc")
_ADDITIVE = _FIELDS[:10]
_CONTROLS = ("order_items", "volume", "total_sales", "spend", "ad_sales", "ad_clicks", "impressions",
             "ad_orders", "ad_units")
_ROWS = f"""
SELECT r.report_date,r.batch_id,d.parent_asin,d.child_asin,{','.join('d.'+x for x in _FIELDS)},
       coalesce(d.raw_payload#>>'{{_matrix_v1,cvr}}',d.raw_payload->>'cvr'),
       coalesce(d.raw_payload#>>'{{_matrix_v1,afn_fulfillable_quantity}}',d.raw_payload->>'afn_fulfillable_quantity'),
       coalesce(d.raw_payload#>>'{{_matrix_v1,available_days}}',d.raw_payload->>'available_days'),
       coalesce(d.raw_payload#>>'{{_matrix_v1,created}}',d.raw_payload->>'product_create_time')
  FROM v6.focus_release_day r
 CROSS JOIN LATERAL (
    SELECT x.* FROM v6.focus_product_daily x
     WHERE x.store_id=r.store_id AND x.scope_id=r.scope_id AND x.sid=%(sid)s
       AND x.report_date=r.report_date AND x.batch_id=r.batch_id
       AND x.child_asin=ANY(%(children)s::text[]) AND x.currency_code='USD' AND x.source_scope='asin'
       AND x.report_date BETWEEN %(first)s AND %(last)s AND x.captured_at<=%(published)s OFFSET 0
 ) d
 WHERE r.store_id=%(store)s AND r.scope_id=%(scope)s AND r.release_id=%(release)s
   AND r.report_date BETWEEN %(first)s AND %(last)s
"""


def _read(db,ctx,start,end,children):
    grouped=defaultdict(dict)
    args=dict(store=ctx["store_id"],scope=ctx["scope_id"],sid=ctx["sid"],children=sorted(children),
              first=start,last=end,published=ctx["published"],release=ctx["release_id"])
    for day,bid,parent,child,*values in db.execute(_ROWS,args):
        require(child in children and child in focus.members(parent) and start<=day<=end
                and bid==ctx["batches"][day] and day not in grouped[child],"invalid_matrix_traffic")
        record=dict(zip((*_FIELDS,"cvr","stock","dos","created"),values,strict=True))
        record["cvr"]=number(record["cvr"],"cvr")
        record["created"]=created_day(record["created"])
        for k in ("stock","dos"):
            try:
                record[k]=number(record[k],k,count=k=="stock")
            except InvalidEvidence:
                record[k]=None
        grouped[child][day]=record
    return grouped


def _sum(rows,field):
    values=[r[field] for r in rows]
    return None if not values or None in values else sum(values)


def _rates(values,sessions,source=None):
    result={}
    specs={
        "cvr": (values["order_items"],sessions),
        "volume_cvr": (values["volume"],sessions),
        "ad_cvr": (values["ad_order_quantity"],values["clicks"]),
        "ad_ctr": (values["clicks"],values["impressions"]),
        "ad_cpc": (values["spend"],values["clicks"]),
    }
    for name,(top,base) in specs.items():
        scale=1 if name=="ad_cpc" else 100
        if source is not None:
            value=source[name]
            result[name]=None if value is None else format(value*scale,"f")
        else:
            result[name]=report_rate(quotient(top,base,scale))
    # This independent returned metric does not stand in for cvr or volume_cvr.
    unit=source.get("unit_session_percentage") if source is not None else None
    result["unit_session_percentage"]=None if unit is None else format(unit*100,"f")
    return result


def _apply(item,rows,sessions,views,coverage_info,stock,dos,*,direct=None,reason=None):
    ad=item.advertising
    values={k:_sum(rows,k) for k in _ADDITIVE}
    for key,attr in zip(_ADDITIVE,_CONTROLS):
        raw=getattr(ad,attr)
        require(values[key]==(None if raw is None else Decimal(raw)),"matrix_traffic_amount_mismatch")
    if coverage_info["missing_days"]:
        sessions=views=None
        reason="数据缺失"
    rates=_rates(values,sessions,direct)
    if coverage_info["missing_days"]:
        rates=dict.fromkeys(rates)
    warnings=notices(rates,sessions,values["clicks"])
    if direct is not None and values["impressions"]==0:
        warnings["ad_ctr"]="曝光为零"
    if direct is not None and values["clicks"]==0:
        warnings["ad_cpc"]="点击为零"
    ad.ctr_pct,ad.cpc,ad.cvr_pct=rates["ad_ctr"],rates["ad_cpc"],rates["ad_cvr"]
    natural=None if coverage_info["missing_days"] else values["natural_orders"]
    item.fba_available=stock
    if dos is not None and dos==int(dos) and dos<2**63:
        item.dos_days=int(dos)
    ad.traffic=dict(
        sessions_total=None if sessions is None else str(sessions),
        page_views_total=None if views is None else str(views),
        natural_orders=natural,natural_share=report_rate(quotient(natural,values["order_items"])),
        available_days=None if dos is None else format(dos,"f"),source_note=reason,
        basis="source" if direct else "ratio_of_sums",warnings=warnings,**rates,**coverage_info)


def _child(item,by_day,start,end):
    rows=list(by_day.values())
    creation={r["created"] for r in rows if r["created"] is not None}
    launch=next(iter(creation)) if len(creation)==1 else None
    # Conflicting creation metadata must not hide an earlier missing day.
    if launch and any(d<launch for d in by_day):
        launch=None
    counts=coverage(start,end,by_day,launch)
    tail=by_day.get(end,{})
    sessions,views=(_sum(rows,k) for k in ("sessions_total","page_views_total"))
    notes=[]
    if sessions is None or views is None:
        notes.append("流量缺字段")
    if start==end and tail.get("cvr") is None:
        notes.append("未取得订单转化率原值")
    if tail.get("stock") is None:
        notes.append("缺期末库存")
    _apply(item,rows,sessions,views,counts,tail.get("stock"),tail.get("dos"),
           direct=tail if start==end and tail else None,
           reason=" · ".join(notes) or None)


def _parent(item,by_child,start,end,verified):
    parent=item.parent_asin
    children=focus.members(parent)
    require(len(children)==item.child_count,"incomplete_matrix_family")
    days=[start+timedelta(days=i) for i in range((end-start).days+1)]
    expected={}
    rows=[]
    missing=0
    for day in days:
        facts=[by_child[c][day] for c in children if day in by_child[c]]
        if len(facts)!=len(children):
            missing+=1
        rows.extend(facts)
        expected[day]=tuple(_sum(facts,k) for k in _ADDITIVE[:5])
    sessions,views,reason=parent_source.totals(parent,expected,verified)
    stock=_sum([by_child[c].get(end,{"stock":None}) for c in children],"stock")
    _apply(item,rows,sessions,views,dict(missing_days=missing,before_creation_days=0),
           stock,None,reason=reason)


def enrich(db,ctx,matrix,flat=False):
    if ctx.get("release_kind")!="focus" or not matrix.parents:
        return
    _verified(ctx)
    require(ctx["scope_id"]==focus.data_scope(ctx["sid"]) and matrix.release_id==ctx["release_id"]
            and matrix.store_id==ctx["store_id"],"invalid_matrix_scope")
    first,last=matrix.sales_start_date,matrix.sales_end_date
    require(ctx["first"]<=first<=last<=ctx["last"],"invalid_matrix_period")
    parents=set() if flat else {p.parent_asin for p in matrix.parents}
    targets={c.child_asin for p in matrix.parents for c in p.children}
    require(parents<=focus.PARENTS and targets<=focus.CHILDREN,"invalid_matrix_members")
    for p in parents:
        targets.update(focus.members(p))
    groups=_read(db,ctx,first,last,targets)
    verified=parent_source.read(db,ctx,first,last,parents)
    with localcontext() as precision:
        precision.prec=96
        for p in matrix.parents:
            if not flat:
                _parent(p,groups,first,last,verified)
            for child in p.children:
                require(child.child_asin in focus.members(p.parent_asin),"invalid_matrix_members")
                _child(child,groups[child.child_asin],first,last)
