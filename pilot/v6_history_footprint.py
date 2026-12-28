"""Physical table measurements and approximate historical ad storage attribution.

Call audit(db, current(db), bound(db), first, last) inside v6_read.snapshot.
Returns dates, counts and sizes only. No original data is fetched by Python.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from v6_deployment import DATA_RESERVE_MIB, HISTORY_LIMIT_MIB, REPORT_LIMIT_MIB, STORE
from v6_lingxing_pg import bound
from v6_metrics import PT
from v6_release import require


_MIB=1024**2
_NATIVE={"sp":("product_day",1000,"ad_campaign_product_report"),
         "brand":("brand_day",200,"ad_campaign_report")}
_SOURCE={
    key:{name+"_batch":"batches",name+"_page":"pages",name+"_item":"rows"}
    for key,(name,_,_) in _NATIVE.items()
}
_SOURCE["terms"]={"term_batch":"batches","term_item":"rows","ad_capture":"batches",
                  "ad_page":"pages","receipt":"pages","ad_row":"rows"}
_RELATIONS=sorted({name for tables in _SOURCE.values() for name in tables})
_SIZE="""
    SELECT c.relname,pg_total_relation_size(c.oid),pg_indexes_size(c.oid),
           CASE WHEN c.reltoastrelid=0 THEN 0 ELSE pg_total_relation_size(c.reltoastrelid) END
    FROM pg_class c
    WHERE c.relnamespace=to_regnamespace('lx_source') AND c.relkind='r'
      AND c.relname=ANY(%s::text[]) ORDER BY c.relname
"""

# Batch counts approximate relation populations without scanning the large
# detail tables and without transferring any response or term text.
_POPULATION="""
    SELECT 'product_day',count(*),coalesce(sum(page_count),0),coalesce(sum(row_count),0)
      FROM lx_source.product_day_batch
    UNION ALL SELECT 'brand_day',count(*),coalesce(sum(page_count),0),coalesce(sum(row_count),0)
      FROM lx_source.brand_day_batch
    UNION ALL SELECT 'term',count(*),coalesce(sum(page_count),0),coalesce(sum(row_count),0)
      FROM lx_source.term_batch
    UNION ALL SELECT 'ad',count(*),coalesce(sum(page_count),0),coalesce(sum(expected),0)
      FROM lx_source.ad_capture
    UNION ALL SELECT 'receipt',count(*),0,0 FROM lx_source.receipt
"""


def _native_sql(table,length,tool):
    return f"""
        SELECT b.report_day,b.row_count,b.page_count,p.bytes,
               (b.tool_id='{tool}' AND b.status='checked' AND b.row_count>0
                AND b.first_seen<=b.last_seen AND b.last_seen<=b.sealed_at AND b.sealed_at<=transaction_timestamp()
                AND (b.first_seen AT TIME ZONE 'America/Los_Angeles')::date-b.report_day BETWEEN 3 AND 365
                AND (b.first_seen AT TIME ZONE 'America/Los_Angeles')::date=
                    (b.last_seen AT TIME ZONE 'America/Los_Angeles')::date
                AND p.n=b.page_count AND p.tail=p.n AND p.items=b.row_count AND p.valid
                AND b.page_count=(b.row_count+{length-1})/{length} AND i.n=b.row_count) IS TRUE,
               false
        FROM lx_source.{table}_batch b
        CROSS JOIN LATERAL (
            SELECT count(*) n,max(page_no) tail,sum(row_count) items,
                   sum(pg_column_size(body_gzip)) bytes,
                   bool_and(row_count=least({length},b.row_count-(page_no-1)*{length})
                     AND received_at BETWEEN b.first_seen AND b.last_seen
                     AND (page_no<>1 OR received_at=b.first_seen)
                     AND (page_no<>b.page_count OR received_at=b.last_seen)) valid
            FROM lx_source.{table}_page p WHERE p.store_id=b.store_id AND p.capture_id=b.capture_id
        ) p CROSS JOIN LATERAL (
            SELECT count(*) n FROM lx_source.{table}_item i
            WHERE i.store_id=b.store_id AND i.capture_id=b.capture_id
        ) i
        WHERE b.store_id=%s AND b.sid=%s AND b.profile_id=%s AND b.report_day BETWEEN %s AND %s
          AND b.recovered ORDER BY b.report_day
    """


_TERMS="""
    WITH selected AS MATERIALIZED (
        SELECT b.* FROM lx_source.term_batch b
        WHERE b.store_id=%s AND b.sid=%s AND b.profile_id=%s AND b.report_day BETWEEN %s AND %s
          AND (b.first_seen AT TIME ZONE 'America/Los_Angeles')::date-b.report_day BETWEEN 3 AND 365
    ), pages AS (
        SELECT b.store_id,b.capture_id,p.page_no,p.row_count,
               count(*) OVER(PARTITION BY p.store_id,p.receipt_id) copies,
               pg_column_size(r.content) bytes,
               (r.origin='lingxing-mcp' AND r.object_name='ad_campaign_search_term_report'
                AND r.acquired_at BETWEEN b.first_seen AND b.last_seen
                AND r.attrs#>>'{query,report_date}'=(b.report_day::text||' - '||b.report_day::text)
                AND r.attrs#>'{query,profile_ids}'=jsonb_build_array(b.profile_id)
                AND r.attrs#>>'{query,page}'=p.page_no::text
                AND p.row_count=least(200,b.row_count-(p.page_no-1)*200)) IS TRUE AS valid
        FROM selected b JOIN lx_source.ad_page p USING(store_id,capture_id)
        LEFT JOIN lx_source.receipt r USING(store_id,receipt_id)
    ), totals AS (
        SELECT store_id,capture_id,count(*) n,max(page_no) tail,sum(row_count) items,
               bool_and(valid AND copies=1) valid,sum(bytes) bytes FROM pages GROUP BY store_id,capture_id
    )
    SELECT b.report_day,b.row_count,b.page_count,p.bytes,
           (a.sid=b.sid AND a.profile_id=b.profile_id AND a.tool_id='ad_campaign_search_term_report'
            AND a.first_day=b.report_day AND a.last_day=b.report_day
            AND a.first_seen=b.first_seen AND a.last_seen=b.last_seen
            AND a.expected=b.row_count AND a.page_count=b.page_count
            AND a.status=CASE WHEN b.row_count>0 THEN 'checked' ELSE 'empty' END
            AND b.first_seen<=b.last_seen AND b.last_seen<=a.reviewed_at AND a.reviewed_at<=b.sealed_at
            AND b.sealed_at<=transaction_timestamp()
            AND (b.first_seen AT TIME ZONE 'America/Los_Angeles')::date=
                (b.last_seen AT TIME ZONE 'America/Los_Angeles')::date
            AND b.page_count=greatest(1,(b.row_count+199)/200)
            AND p.n=b.page_count AND p.tail=p.n AND p.items=b.row_count AND p.valid
            AND i.n=b.row_count AND j.n=b.row_count) IS TRUE,
           (b.sealed_at AT TIME ZONE 'America/Los_Angeles')::date>
             (b.first_seen AT TIME ZONE 'America/Los_Angeles')::date
    FROM selected b LEFT JOIN totals p USING(store_id,capture_id)
    LEFT JOIN lx_source.ad_capture a USING(store_id,capture_id)
    CROSS JOIN LATERAL (SELECT count(*) n FROM lx_source.term_item i
                       WHERE i.store_id=b.store_id AND i.capture_id=b.capture_id) i
    CROSS JOIN LATERAL (SELECT count(*) n FROM lx_source.ad_row j
                       WHERE j.store_id=b.store_id AND j.capture_id=b.capture_id) j
    ORDER BY b.report_day
"""


def _sizes(db):
    counts={}
    for name,batches,pages,rows in db.execute(_POPULATION):
        if name=="receipt":
            counts[name]=batches
        elif name=="ad":
            counts.update(ad_capture=batches,ad_page=pages,ad_row=rows)
        else:
            counts[name+"_batch"]=batches
            counts[name+"_item"]=rows
            if name!="term":
                counts[name+"_page"]=pages
    result={}
    for name,total,index,toast in db.execute(_SIZE,(_RELATIONS,)):
        require(name not in result and name in counts and 0<=index+toast<=total,"invalid_relation_inventory")
        result[name]=dict(total_bytes=total,heap_and_aux_bytes=total-index-toast,
                          toast_including_index_bytes=toast,main_index_bytes=index,
                          population=int(counts[name]))
    require(set(result)==set(_RELATIONS),"missing_history_tables")
    return result


def _estimate(feed,day,sizes):
    # A relation contributes once. pg_column_size is diagnostic, never added
    # on top of an already inclusive pg_total_relation_size measurement.
    parts={"heap_and_aux_bytes":0,"toast_including_index_bytes":0,"main_index_bytes":0}
    for name,unit in _SOURCE[feed].items():
        weight=day[unit]
        if weight:
            stored=sizes[name]
            require(weight<=stored["population"],"invalid_storage_weight")
            for key in parts:
                parts[key]+=stored[key]*weight//stored["population"]
    return dict(total_bytes=sum(parts.values()),**parts)


def _feed(name,entries,sizes,first,last):
    grouped=defaultdict(list)
    for day,rows,pages,original,verified,later in entries:
        require(first<=day<=last and rows>=0 and pages>=1,"invalid_history_day")
        grouped[day].append((rows,pages,original,verified,later))
    detail=[]
    sample=[]
    for day,items in sorted(grouped.items()):
        valid=all(ok is True and payload is not None and payload>0 for _,_,payload,ok,_ in items)
        entry=dict(day=str(day),batches=len(items),rows=sum(r[0] for r in items),pages=sum(r[1] for r in items),
                   stored_payload_bytes=sum(r[2] for r in items) if valid else None,
                   later_seal_batches=sum(bool(r[4]) for r in items),
                   state="invalid" if not valid else "multiple" if len(items)>1 else
                         "empty" if not items[0][0] else "counted")
        entry["estimated"]=_estimate(name,entry,sizes) if valid else None
        if entry["state"]=="counted":
            sample.append(entry["estimated"]["total_bytes"])
        detail.append(entry)
    sample.sort()
    return dict(days=detail,day_count=len(detail),batches=sum(d["batches"] for d in detail),
                rows=sum(d["rows"] for d in detail),pages=sum(d["pages"] for d in detail),
                estimated_bytes=sum(d["estimated"]["total_bytes"] for d in detail if d["estimated"]),
                unverified_days=sum(d["state"]=="invalid" for d in detail),
                sample_days=len(sample),mean_bytes=sum(sample)//len(sample) if sample else None,
                p90_bytes=sample[(9*len(sample)-1)//10] if sample else None,
                peak_bytes=max(sample,default=None))


def audit(db,ctx,scope,first,last):
    """Measure stored history, never equate an absent recovery with a missing business day."""
    require(type(first) is date and type(last) is date and (last-first).days==364
            and ctx["closed_through"] and last<=ctx["closed_through"],"invalid_closed_annual_window")
    require(ctx["stage"]=="preview" and scope[0].lower()==STORE and scope[:2]==(ctx["store_id"],ctx["sid"])
            and scope==bound(db),"store_not_authorized")
    safe,at,used=db.execute("""SELECT current_setting('transaction_read_only')='on' AND
        current_setting('transaction_isolation')='repeatable read',transaction_timestamp(),
        pg_database_size(current_database())""").fetchone()
    require(safe is True and last<at.astimezone(PT).date() and 0<used,"invalid_audit_snapshot")
    relations=_sizes(db)
    queries={k:_native_sql(*v) for k,v in _NATIVE.items()}
    queries["terms"]=_TERMS
    feeds={key:_feed(key,db.execute(sql,(*scope,first,last)),relations,first,last) for key,sql in queries.items()}
    ceiling=REPORT_LIMIT_MIB*_MIB
    gate=HISTORY_LIMIT_MIB*_MIB
    return dict(first=str(first),last=str(last),as_of=at.astimezone(PT).isoformat(timespec="seconds"),
                database_bytes=used,report_limit_bytes=ceiling,report_headroom_bytes=max(0,ceiling-used),
                recovery_limit_bytes=gate,recovery_headroom_bytes=max(0,gate-used),
                disk_reserve_bytes=DATA_RESERVE_MIB*_MIB,disk_free_bytes=None,
                measured_relations_bytes=sum(r["total_bytes"] for r in relations.values()),
                relations=relations,feeds=feeds,
                notes=[
                    "历史日仅取 SP 与品牌 recovered 批次，以及首次接收比业务日晚 3 至 365 个美西日的搜索词批次。",
                    "按表内行数占比分摊表、TOAST 和索引，含空闲空间。共享原件表与广告行表的行宽差异会影响估算。",
                    "原件列以 pg_column_size 计量，SP 和品牌为 gzip，搜索词为 PostgreSQL 存储字节。已包含在关系占用内。",
                    "各日仅核查批次、页和明细计数，未逐页重放。无记录不等于缺报，重复和空报不进入单日样本。",
                    "历史搜索词可能复用旧原件。估算是在库占用，无法证明新增量。排除额外对照回执、WAL、备份及临时空间。",
                    "物理大小按查询时点计量。未核实文件系统余量，数据库余量不能直接视为可写容量。"])
