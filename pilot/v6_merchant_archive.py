"""Read approved projections of independent, imported merchant files in the PC preview.

The release pins the API comparison, not the arrival of an external export.
Use only the inventory view and the two typed projections. No workbook bytes,
raw row dictionaries, operator names, free-form remarks or owner fields.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from v6_context import current
from v6_data_routes import response
from v6_deployment import STORE
from v6_merchant_file import COLUMNS, _OPERATION, _PERFORMANCE, _operation
from v6_merchant_pg import VERSION, _equal, _events
from v6_metrics import COUNT_FIELDS
from v6_release import require
from v6_store import connect

router = APIRouter(prefix="/api/v2/audit")
_KINDS = ("performance", "operations")
_PERF_COLUMNS = ("日期", "ASIN", "店铺", "国家", "父ASIN", "MSKU", *COLUMNS.values())
_OP_COLUMNS = tuple(col for col in _OPERATION if col not in ("操作员", "备注"))
_ASIN = re.compile(r"[A-Z0-9]{10}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_ROWS = 49999

_INVENTORY = """
    SELECT file_sha256,source_kind,version,sheet,header,time_label,first_day,last_day,row_count,
           imported_at,count(*) OVER(),imported_at<=statement_timestamp()
    FROM v6.merchant_inventory
    WHERE store_id=%s AND sid=%s AND source_kind=%s
    ORDER BY imported_at DESC,file_sha256 DESC LIMIT 2
"""
_PRODUCT = """
    SELECT row_no,report_date,child_asin,parent_asin,seller_skus,metrics
    FROM v6.merchant_product_day
    WHERE store_id=%s AND file_sha256=%s AND source_kind='performance'
    ORDER BY row_no LIMIT %s
"""
_EVENTS = """
    SELECT row_no,report_date,local_time,channel,campaign_name,group_name,object_type,origin,
           action,outcome,counted,duplicate_of,detail
    FROM v6.merchant_ad_event
    WHERE store_id=%s AND file_sha256=%s AND source_kind='operations'
    ORDER BY row_no LIMIT %s
"""


def _check(valid):
    require(valid, "invalid_merchant_archive")


def _value(key, raw):
    if raw is None:
        return ""
    _check(type(raw) in (Decimal, int))
    v = Decimal(raw)
    _check(v.is_finite() and -102 <= v.as_tuple().exponent <= 100 and abs(v.adjusted()) <= 102)
    if key in COUNT_FIELDS:
        _check(v == v.to_integral_value())
    if key in ("acos", "tacos"):
        # Moving the point preserves all significant digits even under a low precision context.
        sign, digits, power = v.as_tuple()
        return format(Decimal((sign, digits, power+2)), "f")+"%"
    return format(v, "f")


def _product(row, store, seen):
    _, day, child, parent, skus, values = row
    _check(isinstance(child, str) and _ASIN.fullmatch(child) and (day, child) not in seen)
    seen.add((day, child))
    _check(parent is None or isinstance(parent, str) and _ASIN.fullmatch(parent))
    _check(isinstance(skus, list) and skus
           and all(isinstance(k, str) and k and k == k.strip() and "," not in k for k in skus)
           and skus == sorted(set(skus)))
    _check(isinstance(values, dict) and set(values) == set(COLUMNS))
    return [day.isoformat(),child,store,"美国",parent or "",",".join(skus),
            *(_value(k,values[k]) for k in COLUMNS)]


def _operation_row(row, records):
    n,day,stamp,channel,campaign,group,obj,source,action,outcome,counted,duplicate,detail = row
    _check(type(stamp) is datetime and stamp.tzinfo is None and not stamp.microsecond and stamp.date()==day)
    _check(isinstance(detail,dict))
    # A US-labelled local timestamp cannot be converted using the server timezone.
    visible = [stamp.isoformat(sep=" "),detail.get("portfolio"),campaign,group,obj,detail.get("detail"),
               source,action,detail.get("before"),detail.get("after"),outcome]
    _check(all(isinstance(v,str) and len(v)<=65536 for v in visible))
    raw = dict.fromkeys(_OPERATION, "")
    raw.update(zip(_OP_COLUMNS,visible,strict=True))
    candidate = _operation(raw)
    _check(channel==candidate["channel"] and type(counted) is bool)
    if duplicate is not None:
        _check(type(duplicate) is int and duplicate<n and records.get(duplicate)==visible)
    else:
        records[n] = visible
    candidate["duplicate"] = duplicate is not None
    _check(counted==(candidate["success"] is True and duplicate is None)
           and _equal(detail,_events(candidate)))
    return visible,duplicate if duplicate is not None else n


def _book(db,store,kind,sha,sheet,first,last,total):
    product=kind=="performance"
    headers=list(_PERF_COLUMNS if product else _OP_COLUMNS)
    rows,lines=[headers],[1]
    dates=set()
    seen=set()
    records={}
    origins=[]
    query=_PRODUCT if product else _EVENTS
    for row in db.execute(query,(store,sha,total+1)):
        n,day=row[:2]
        _check(type(n) is int and lines[-1]<n<=50000 and type(day) is date and first<=day<=last)
        if product:
            visible=_product(row,store,seen)
        else:
            visible,origin=_operation_row(row,records)
            origins.append(origin)
        rows.append(visible)
        lines.append(n)
        dates.add(day)
    _check(len(rows)-1==total and first in dates and last in dates)
    # Stripping staff and notes can make separate original events look identical.
    # Only in that case expose a non-personal source ordinal for local de-duplication.
    if not product and len({tuple(r) for r in records.values()})!=len(records):
        headers.append("原记录序号")
        for values,origin in zip(rows[1:],origins,strict=True):
            values.append(str(origin))
    return dict(rows=rows,rowNumbers=lines,format="xlsx",sheet=sheet,sheets=[sheet])


def archive(db,ctx,kind):
    """Reconstruct only the fields used by the two local readers, from a single snapshot."""
    require(ctx["stage"]=="preview" and ctx["store_id"].lower()==STORE, "store_not_authorized")
    _check(kind in _KINDS)
    store=ctx["store_id"]
    base=dict(store_id=store,release_id=ctx["release_id"],stage=ctx["stage"],kind=kind,
              independent_external=True,published_at=ctx["published"],book=None,
              imported_at=None,imported_after_release=None,file_sha256=None,first_day=None,
              last_day=None,row_count=None,source_count=0,time_label=None)
    found=db.execute("""SELECT to_regclass('v6.merchant_inventory') IS NOT NULL,
            to_regclass('v6.merchant_product_day') IS NOT NULL,
            to_regclass('v6.merchant_ad_event') IS NOT NULL""").fetchone()
    if not found or not found[0] or not found[1 if kind=="performance" else 2]:
        return dict(base,status="not_installed")
    versions=db.execute(_INVENTORY,(store,ctx["sid"],kind)).fetchall()
    if not versions:
        return dict(base,status="unavailable")
    sha,source,version,sheet,columns,label,first,last,total,when,count,valid=versions[0]
    expected=_PERFORMANCE if kind=="performance" else _OPERATION
    _check(source==kind and version==VERSION and isinstance(sha,str) and _DIGEST.fullmatch(sha)
           and isinstance(sheet,str) and 0<len(sheet)<=31 and isinstance(columns,list)
           and len(columns)==len(expected) and all(isinstance(k,str) for k in columns)
           and set(columns)==set(expected) and label==expected[0]
           and type(total) is int and 1<=total<=_MAX_ROWS
           and type(first) is date and type(last) is date and first<=last
           and type(when) is datetime and when.utcoffset() is not None and valid is True
           and type(count) is int and count>=1 and len(versions)==min(count,2))
    require(len(versions)==1 or when>versions[1][9],"ambiguous_merchant_archive")
    book=_book(db,store,kind,sha,sheet,first,last,total)
    base.update(status="ready",book=book,source_count=count,file_sha256=sha,
                first_day=first,last_day=last,row_count=total,time_label=label,
                imported_at=when,imported_after_release=when>ctx["published"])
    return base


@router.get("/merchant-archive")
def merchant_archive(request:Request,store_id:str=Query(min_length=1,max_length=128),
                     release_id:int=Query(gt=0,lt=2**63),kind:Literal["performance","operations"]=Query(...)):
    params=request.query_params
    if (set(params)!={"store_id","release_id","kind"} or len(params.multi_items())!=3
            or params.get("release_id")!=str(release_id)):
        raise HTTPException(422,"仅支持店铺、发布版本和一种已导入的原表。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权访问该店铺的外部证据。")
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=current(db,store_id,release_id=release_id)
        require(ctx["store_id"].lower()==store_id.lower() and ctx["release_id"]==release_id,
                "store_not_authorized")
        return response(archive(db,ctx,kind))
