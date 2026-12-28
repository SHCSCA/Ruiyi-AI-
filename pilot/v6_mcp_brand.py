"""Single-pass brand campaign evidence. Creative ASINs are associations, never a sales allocation."""
from datetime import date, timedelta
from decimal import Decimal,localcontext
from functools import partial
from pathlib import Path
import time

from lx_contract import strict_loads
from v6_group_rollup import ADDITIVE,FIELDS,_values
from v6_lingxing_read import CAMPAIGN,Reader,clean_keys,request
from v6_metrics import PT
from v6_mcp_product import (ASIN,NUMERIC_ID,_write,selected as _selected,_summary,_pending_values,
                            _pending_page,_AlreadyPending,_collect_tick,_conversion_values,is_conversion_pending,
                            _collection_clock,_recovery_header)
from v6_pc_capture import _scope,_day
from v6_release import require

LENGTH=200
MAX_PAGES=50
ITEM=("store_id,capture_id,page_no,row_no,campaign_id,campaign_name,state,kind,"
      "creative_types,creative_asins,template_count,impressions,clicks,spends,sales,orders,ad_units,cpc,acos,roas")
_LOCK="SELECT pg_try_advisory_xact_lock(hashtextextended('ruiyi:gotonovo-us:brand-day-hour',0))"
_CORE=tuple(k for k in ADDITIVE if k!="ad_units")


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('lx_source.brand_day_schema',0))")
        db.execute(Path(__file__).with_suffix('.sql').read_text("utf8"))


def parameters(profile,day,page):
    require(type(day) is date and NUMERIC_ID.fullmatch(profile) and
            type(page) is int and 1<=page<=MAX_PAGES,"invalid_brand_window")
    # [["sb"]] includes video. A second [["sbv"]] request would count the same campaigns.
    return request(CAMPAIGN,profile,day,day,ads_type=[["sb"]],page=page)


def _kind(types):
    values=set(types)
    if not values or values-{"VIDEO","PRODUCT_COLLECTION","MANUAL_COLLECTION"}:
        return "UNKNOWN"
    if values=={"VIDEO"}:
        return "SBV"
    return "MIXED" if "VIDEO" in values else "SB"


def is_sparse(item):
    """Projected row with reported zero impressions and all other metrics absent."""
    metrics=item[-len(FIELDS):]
    return (len(metrics)==len(FIELDS) and type(metrics[0]) is int and metrics[0]==0
            and all(value is None for value in metrics[1:]))


def _project(scope,day,x,*,pending=False,allow_partial=False):
    store,_,profile=scope
    require(x.get("profile_id")==profile and x.get("store_country")=="US"
            and str(x.get("store_name")).lower()==store.lower()
            and x.get("sponsored_type") in ("hsa","sb","sbv") and x.get("ads_type") in ("sb","sb2","sbv")
            and x.get("currency_code") in (None,"USD")
            and x.get("report_date") in (None,str(day),f"{day} - {day}"),"invalid_brand_scope")
    cid=str(x.get("campaign_id"))
    require(NUMERIC_ID.fullmatch(cid) and str(x.get("key"))==cid,"invalid_brand_campaign")
    labels=x.get("name"),x.get("state")
    require(all(v is None or isinstance(v,str) and "\x00" not in v for v in labels),"invalid_brand_label")
    types=x.get("ad_group_creative_type")
    types=[] if types is None else types
    asins=x.get("creative_asins")
    asins=[] if asins is None else asins
    templates=x.get("applied_templates")
    require(isinstance(types,list) and all(isinstance(k,str) and k and len(k)<=120 for k in types)
            and isinstance(asins,list) and all(isinstance(a,str) and ASIN.fullmatch(a) for a in asins)
            and (templates is None or isinstance(templates,list) and all(isinstance(v,dict) for v in templates)),
            "invalid_brand_links")
    types=sorted(set(types))
    kind=_kind(types)
    expected=x.get("ad_group_creative_type_count")
    if expected is not None and (type(expected) is not int or expected!=len(types)):
        kind="UNKNOWN"
    # Inspect literal fields before _values normalizes absent keys and dashes
    # into None. Only this exact intraday wire shape may enter the partial path.
    sparse=(allow_partial is True and not pending and type(x.get("impressions")) in (int,Decimal)
            and x["impressions"]==0 and all(k in x and x[k] is None for k in FIELDS[1:]))
    conversion=_conversion_values(x,brand=True) if allow_partial is True and not pending else None
    if sparse:
        m=dict.fromkeys(FIELDS)
        m["impressions"]=0
    elif conversion is not None:
        m=conversion
    else:
        m=_pending_values(x) if pending else _values(x)
    # Missing units are common. Preserve them and check against the reported
    # header separately. Never fabricate individual units from the order count.
    require(pending or sparse or conversion is not None or all(m[k] is not None for k in _CORE),"missing_brand_metric")
    require(all(m[k] is None or m[k]>=0 for k in ("orders","ad_units","impressions","clicks")),
            "negative_brand_count")
    return (cid,*labels,kind,types,sorted(set(asins)),None if templates is None else len(templates),
            *(m[k] for k in FIELDS))


def _parse(scope,day,no,raw,*,allow_pending=False,allow_partial=False,_recovery=False):
    require(type(raw) is bytes and 0<len(raw)<=16*1024**2,"invalid_brand_bytes")
    doc=strict_loads(raw)
    require(isinstance(doc,dict) and type(doc.get("code")) is int and doc["code"]==1
            and doc.get("success") is True and clean_keys(doc),"invalid_brand_envelope")
    data=doc.get("data")
    require(isinstance(data,dict) and data.get("success") is True and type(data.get("code")) is int
            and data["code"]==1 and type(data.get("recordsFiltered")) is int,"invalid_brand_header")
    total=data["recordsFiltered"]
    rows=data.get("data")
    require(isinstance(rows,list) and all(isinstance(x,dict) for x in rows)
            and 0<=total<=MAX_PAGES*LENGTH and 1<=no<=max(1,(total+LENGTH-1)//LENGTH)
            and (len(rows)==1+min(LENGTH,total-(no-1)*LENGTH) or not total and not rows),
            "brand_page_length")
    require(not _recovery or total>0,"empty_recovery_report")
    if not rows:
        return 0,{},[]
    require(all(rows[0].get(k) is None for k in ("profile_id","key","campaign_id","ad_group_id")),
            "invalid_brand_summary")
    summary,pending=_summary(rows[0],total,allow_pending)
    if _recovery:
        _recovery_header(doc,day,summary,_CORE,channels=("sb","sbv","hsa"))
    permit=allow_partial is True and not pending and all(summary[k] is not None for k in _CORE)
    return total,summary,[_project(scope,day,x,pending=pending,allow_partial=permit) for x in rows[1:]]


def collect(scope,day,reader,clock,*,pause=time.sleep,allow_pending=False,allow_partial=False,
            _already_seen=None,_recovery=False):
    today,clock=_collection_clock(day,clock,_recovery,allow_pending,allow_partial,_already_seen)
    records,pages={},[]
    for no in range(1,MAX_PAGES+1):
        if no>1:
            pause(1.2)
        require(clock().astimezone(PT).date()==today,"business_day_changed")
        query=parameters(scope[2],day,no)
        raw,_=reader.fetch(CAMPAIGN,query,scope[2])
        at=clock()
        require(at.astimezone(PT).date()==today and (not pages or pages[-1][0]<=at),"business_day_changed")
        n,summary,items=_parse(scope,day,no,raw,allow_pending=allow_pending,
                               allow_partial=allow_partial is True and day==today,_recovery=_recovery)
        waiting=_pending_page(summary,items)
        if no==1:
            expected,totals,pending=n,summary,waiting
        require((n,summary,waiting)==(expected,totals,pending),"brand_header_changed")
        for item in items:
            require(item[0] not in records,"duplicate_brand_campaign")
            records[item[0]]=item
        if no==1 and pending and _already_seen is not None and _already_seen() is True:
            raise _AlreadyPending
        pages.append((at,query,raw,items))
        if len(records)==expected:
            break
    require(len(records)==expected,"incomplete_brand_pages")
    if pending:
        return pages,totals
    # A numeric summary alone cannot supply a group of entirely sparse rows.
    require(not records or any(not is_sparse(item) and not is_conversion_pending(item)
                               for item in records.values()),
            "brand_no_complete_campaign")
    with localcontext() as context:
        context.prec=64
        for i,k in enumerate(ADDITIVE):
            header=totals.get(k)
            values=[r[-len(FIELDS)+i] for r in records.values()]
            if not expected:
                require(header in (0,None),"nonempty_brand_header")
                continue
            if k=="ad_units" and header is None:
                continue
            # A subtotal of known units can corroborate the header. The API
            # still exposes missing child values as NULL, not implicit zeros.
            known=[v for v in values if v is not None]
            require(header is not None and sum(known,Decimal(0))==header,"brand_total_mismatch")
    return pages,totals


def selected(db,ctx,profile,first,last):
    return _selected(db,ctx,profile,first,last,brand=True)


def _store_observation(db,scope,day,pages,totals,*,brand):
    require(brand is True,"invalid_brand_writer")
    if any(is_sparse(item) or is_conversion_pending(item) for _,_,_,items in pages for item in items):
        from v6_partial_brand import save
        saved=save(db,scope,day,pages,totals)
        require(saved.get("status")=="partial","invalid_partial_brand_status")
        # _collect_tick adds a status to any writer's payload. Preserve all
        # partial metadata, and let tick() expose the normal retry signal.
        return {**{k:v for k,v in saved.items() if k!="status"},"partial":True}
    return _write(db,scope,day,pages,totals,brand=True)


def tick(db,reader=None,*,age=None):
    from v6_recent_terms import next_date,REPORT_LIMIT_MIB
    require(db.autocommit,"autocommit_required")
    with db.transaction():
        if db.execute(_LOCK).fetchone()!=(True,):
            return {"status":"busy"}
        scope=_scope(db)
        now,size=db.execute("SELECT clock_timestamp(),pg_database_size(current_database())").fetchone()
        if size>=REPORT_LIMIT_MIB*1024**2:
            return {"status":"capacity"}
        today=now.astimezone(PT).date()
        latest=dict(db.execute("""SELECT report_day,max(last_seen) FROM lx_source.brand_day_batch
                       WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s
                       GROUP BY report_day""",(*scope,today-timedelta(days=2),today)))
        day=next_date(now,latest,age=age)
        if day is None:
            return {"status":"idle"}
        result=_collect_tick(db,scope,day,reader or Reader(),partial(collect,allow_partial=True),
                             _store_observation,brand=True)
        require(_scope(db)==scope and _day(db)==today,"business_day_changed")
        if result.get("partial") is True:
            result["status"]="pending"
        return result
