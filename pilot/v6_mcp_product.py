"""Independent MCP SP product receipts for the bound US preview.

No OpenAPI attribution-window amounts are inferred here. Keep compressed original
pages and one typed row at its exact ordinal, including rows with unknown ASIN.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from pathlib import Path
import gzip
import hashlib
import re
import time

from lx_contract import strict_loads
from v6_group_rollup import ADDITIVE, FIELDS, _compare, _values
from v6_lingxing_pg import bound
from v6_lingxing_read import AD_PRODUCT, Reader, clean_keys, verify_filter
from v6_metrics import PT, InvalidEvidence
from v6_pc_capture import _scope, _day
from v6_release import require
from v6_store import canonical, digest

LENGTH = 1000
MAX_PAGES = 40
NUMERIC_ID = re.compile(r'[1-9][0-9]{0,30}')
ASIN = re.compile('[A-Z0-9]{10}')
_ITEM = ("store_id,capture_id,page_no,row_no,ad_type,campaign_id,group_id,ad_id,child_asin,"
         "seller_sku,campaign_name,group_name,state,impressions,clicks,spends,sales,orders,ad_units,cpc,acos,roas")
_PAGE = ("store_id,capture_id,page_no,row_count,received_at,request,body_gzip,gzip_sha256,body_sha256,items_sha256")
_BATCH = ("store_id,sid,profile_id,capture_id,report_day,tool_id,status,first_seen,last_seen,row_count,"
          "page_count,active_rows,manifest_sha256,sheet_totals")
_SUM = """encode(sha256(coalesce(string_agg(sha256(record_send(i)),''::bytea ORDER BY i.row_no),
                                   ''::bytea)),'hex')"""
_LOCK = "SELECT pg_try_advisory_xact_lock(hashtextextended('ruiyi:gotonovo-us:product-day-hour',0))"


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('lx_source.product_day_schema',0))")
        db.execute(Path(__file__).with_suffix('.sql').read_text('utf8'))


def parameters(profile,day,page):
    require(type(day) is date and NUMERIC_ID.fullmatch(profile) and 1<=page<=MAX_PAGES,
            'invalid_product_day_scope')
    query = dict(profile_id=int(profile),sponsored_type=['sp'],page=page,length=LENGTH,
                 report_date=f'{day} - {day}',sort_field='spends',sort_type='desc',with_ring=False)
    verify_filter(AD_PRODUCT,query,profile)
    return query


def _instant(t):
    return t.astimezone(timezone.utc).isoformat()


def _exact_zero(value):
    # Match the report's decimal strings as well as literal numeric zeros.
    # Python booleans compare equal to integers but are not measurements.
    if type(value) in (int,Decimal):
        return value == 0
    return isinstance(value,str) and re.fullmatch(r"-?0{1,24}(?:\.0{1,18})?",value) is not None


def _conversion_values(raw, *, brand):
    """Recognize only the observed all-zero traffic / unreported conversions wire shape."""
    if not all(k in raw for k in FIELDS):
        return None
    if not all(_exact_zero(raw[k]) for k in ADDITIVE[:3]) or any(raw[k] is not None for k in ADDITIVE[3:]):
        return None
    # The two reports encode meaningless derived ratios differently.
    if not all((raw[k] is None if brand else _exact_zero(raw[k])) for k in FIELDS[len(ADDITIVE):]):
        return None
    return {**dict.fromkeys(FIELDS),"impressions":0,"clicks":0,"spends":Decimal(0)}


def is_conversion_pending(row):
    """Recognize normalized projections only. Raw zero-rate placeholders are never facts."""
    m=row[-len(FIELDS):]
    return (len(m)==len(FIELDS) and type(m[0]) is int and m[0]==0
            and type(m[1]) is int and m[1]==0 and type(m[2]) in (int,Decimal) and m[2]==0
            and all(value is None for value in m[3:]))


def is_historical_gap(row):
    """Only an explicitly unreported exposure with zero clicks and spend."""
    m=row[-len(FIELDS):]
    return (len(m)==len(FIELDS) and m[0] is None and type(m[1]) is int and m[1]==0
            and type(m[2]) in (int,Decimal) and m[2]==0 and all(v is None for v in m[3:]))


def _pending_values(raw):
    """Explicit nulls only. Missing fields and placeholder strings are not a snapshot."""
    require(all(k in raw for k in FIELDS) and all(raw[k] is None for k in ADDITIVE),
            "mixed_pending_measures")
    for k in FIELDS[len(ADDITIVE):]:
        value = raw[k]
        require(value is None or _exact_zero(value),"invalid_pending_ratio")
    # Preserve the upstream ratio zeros exclusively in the original bytes.
    return dict.fromkeys(FIELDS)


def _summary(header, total, allow_pending):
    pending = allow_pending is True and total>0 and all(header.get(k) is None for k in ADDITIVE)
    return (_pending_values(header) if pending else _values(header)), pending


def _pending_page(summary, items):
    return bool(items) and summary==dict.fromkeys(FIELDS) and all(
        row[-len(FIELDS):]==(None,)*len(FIELDS) for row in items)


class _AlreadyPending(Exception):
    """The current first page passed all checks, and an earlier full receipt exists."""


def _line(scope,day,x,*,pending=False,allow_partial=False,history=False):
    store,_,profile=scope
    require(x.get('profile_id')==profile and x.get('store_country')=='US'
            and str(x.get('store_name')).lower()==store.lower() and x.get('sponsored_type')=='sp'
            and x.get('currency_code') in (None,'USD')
            and x.get('report_date') in (None,str(day),f'{day} - {day}'),'wrong_product_day_scope')
    cid,gid,ad=(str(x.get(k)) for k in ('campaign_id','ad_group_id','ad_id'))
    require(all(NUMERIC_ID.fullmatch(v) for v in (cid,gid,ad)) and str(x.get("key"))==ad,
            "invalid_ad_identity")
    child=x.get("asin")
    require(child is None or isinstance(child,str) and ASIN.fullmatch(child),'invalid_product_asin')
    text=[x.get(k) for k in ('sku','campaign_name','ad_group_name','state')]
    require(all(v is None or isinstance(v,str) and '\x00' not in v for v in text),'invalid_ad_label')
    values=_conversion_values(x,brand=False) if allow_partial is True and not pending else None
    if (history and allow_partial is True and not pending and all(k in x for k in FIELDS)
            and x["impressions"] is None and all(_exact_zero(x[k]) for k in ("clicks","spends"))
            and all(x[k] is None for k in ("sales","orders","ad_units"))
            and all(_exact_zero(x[k]) for k in ("cpc","acos","roas"))):
        # A null impression is not zero. The known rows must still reconcile
        # to all six independently returned header values before publishing.
        values={**dict.fromkeys(FIELDS),"clicks":0,"spends":Decimal(0)}
    if values is None:
        values=_pending_values(x) if pending else _values(x)
        require(pending or all(values[k] is not None for k in ADDITIVE),'missing_product_measure')
    return ('SP',cid,gid,ad,child,*text,*(values[k] for k in FIELDS))


def _recovery_time(day,stamp):
    require(type(day) is date and isinstance(stamp,datetime) and stamp.utcoffset() is not None
            and 3<=(stamp.astimezone(PT).date()-day).days<=365,"outside_recovery_window")
    return stamp.astimezone(timezone.utc)


def _collection_clock(day,clock,recovery,allow_pending,allow_partial,already_seen):
    """The normal hourly lane and a one-off gap fill never overlap."""
    require(type(recovery) is bool,"invalid_recovery_flag")
    if not recovery:
        today=clock().astimezone(PT).date()
        require(0<=(today-day).days<=2,"outside_recent_window")
        return today,clock
    require(allow_pending is False and allow_partial is False and already_seen is None,
            "recovery_requires_complete_report")
    previous=_recovery_time(day,clock())
    today=previous.astimezone(PT).date()

    def checked():
        nonlocal previous
        stamp=_recovery_time(day,clock())
        # Compare instants, including the repeated 01:00 at the end of DST.
        require(stamp>=previous and stamp.astimezone(PT).date()==today,"invalid_recovery_clock")
        previous=stamp
        return stamp
    return today,checked


def _recovery_header(doc,day,summary,required,*,channels=("sp",)):
    # Some reports omit the date echo. Reject any explicit conflicting date,
    # including an outer or summary echo, before accepting the page.
    data=doc["data"]
    dates=(None,str(day),f"{day} - {day}")
    require(all(x.get("report_date") in dates for x in (doc,data,data["data"][0])),
            "wrong_recovery_report_date")
    require(all(x.get("currency_code") in (None,"USD") and x.get("store_country") in (None,"US")
                and (x.get("sponsored_type") is None or x["sponsored_type"] in channels)
                for x in (doc,data,data["data"][0])),"invalid_recovery_header_scope")
    require(all(summary.get(k) is not None for k in required),"incomplete_recovery_summary")


def _parse(scope,day,raw,no,*,allow_pending=False,allow_partial=False,_recovery=False):
    require(isinstance(raw,bytes) and 0<len(raw)<=16*1024**2,'invalid_report_length')
    doc=strict_loads(raw)
    require(isinstance(doc,dict) and type(doc.get('code')) is int and doc['code']==1
            and doc.get('success') is True and clean_keys(doc),'invalid_product_envelope')
    data=doc.get('data')
    require(isinstance(data,dict) and type(data.get('code')) is int and data['code']==1
            and data.get('success') is True and type(data.get('recordsFiltered')) is int
            and isinstance(data.get('data'),list),'invalid_product_header')
    raw_rows=data['data']
    total=data['recordsFiltered']
    require(0<=total<=LENGTH*MAX_PAGES and 1<=no<=max(1,(total+LENGTH-1)//LENGTH)
            and all(isinstance(r,dict) for r in raw_rows),'invalid_product_count')
    n=min(LENGTH,total-(no-1)*LENGTH)
    require(len(raw_rows)==n+1 or not n and not raw_rows,'product_page_drift')
    require(not _recovery or total>0,"empty_recovery_report")
    if not raw_rows:
        return total,{},[]
    require(all(raw_rows[0].get(k) is None for k in ('ad_id','campaign_id','profile_id','ad_group_id','key','asin')),
            'product_missing_summary')
    summary,pending=_summary(raw_rows[0],total,allow_pending)
    if _recovery:
        _recovery_header(doc,day,summary,ADDITIVE)
    permit=allow_partial is True and not pending and all(summary[k] is not None for k in ADDITIVE)
    return total,summary,[_line(scope,day,x,pending=pending,allow_partial=permit,history=_recovery)
                          for x in raw_rows[1:]]


def collect(scope,day,reader,clock,*,pause=time.sleep,allow_pending=False,allow_partial=False,
            _already_seen=None,_recovery=False,_target_child=None):
    """Hourly by default. Only the separate recovery lane may request an older day."""
    if _target_child is not None:
        # Targeted histories may contain explicit zero-traffic ads with null
        # conversions. Never permit them in sealed account-wide recoveries.
        from v6_focus_sp import _Target
        require(_recovery is True and type(reader) is _Target and reader.child==_target_child
                and reader.scope==scope and reader.day==day,"invalid_targeted_product_adapter")
    today,clock=_collection_clock(day,clock,_recovery,allow_pending,allow_partial,_already_seen)
    expected=None
    pages,seen,detail,summaries=[],set(),[],[]
    for no in range(1,MAX_PAGES+1):
        if no>1:
            pause(1.2)
        require(clock().astimezone(PT).date()==today,'business_day_changed')
        query=parameters(scope[2],day,no)
        raw,_=reader.fetch(AD_PRODUCT,query,scope[2])
        at=clock()
        require(at.astimezone(PT).date()==today and (not pages or pages[-1][0]<=at),'business_day_changed')
        n,head,rows=_parse(scope,day,raw,no,allow_pending=allow_pending,
                           allow_partial=_target_child is not None or (allow_partial is True and day==today),
                           _recovery=_recovery)
        waiting=_pending_page(head,rows)
        if expected is None:
            expected,pending=n,waiting
        require(expected==n and pending==waiting,'product_page_drift')
        if _recovery and summaries:
            require(head==summaries[0],"product_total_mismatch")
        for row in rows:
            require(row[3] not in seen,'duplicate_ad')
            seen.add(row[3])
        if no==1 and pending and _already_seen is not None and _already_seen() is True:
            raise _AlreadyPending
        if head:
            summaries.append(head)
        pages.append((at,query,raw,rows))
        detail.extend(rows)
        if len(detail)==expected:
            break
    require(len(detail)==expected and len(pages)==max(1,(expected+LENGTH-1)//LENGTH),'missing_product_page')
    if pending:
        return pages,summaries[0]
    if expected:
        # Only compare the explicitly known rows with the returned header.
        # Incomplete metrics remain NULL on their original observations.
        known=[row for row in detail if not is_conversion_pending(row)
               and not (_target_child is not None and is_historical_gap(row))]
        require(known,"product_no_complete_ad")
        status,_,delta=_compare(known,summaries)
        require(status=='matched' and not delta,'product_total_mismatch')
    else:
        require(not summaries or all(summaries[0].get(k) in (None,0) for k in ADDITIVE),'product_empty_mismatch')
    return pages,summaries[0] if summaries else {}


def _identity(scope,day,trace,tool=AD_PRODUCT):
    return digest(canonical([*scope,tool,str(day),trace]))


def _manifest(scope,day,key,parts,totals,tool=AD_PRODUCT):
    return digest(canonical([*scope,tool,str(day),key,parts,totals]))


def _layout(brand):
    # Table names and columns are module-defined constants, never request parameters.
    if brand:
        import v6_mcp_brand as module
        return "brand_day",module.CAMPAIGN,module.LENGTH,module.parameters,module.ITEM
    return "product_day",AD_PRODUCT,LENGTH,parameters,_ITEM


def _write(db,scope,day,pages,totals,*,brand=False,recovered=False):
    require(type(recovered) is bool,"invalid_recovery_flag")
    require(pages and not _pending_page(totals,pages[0][3]),'pending_not_a_report')
    mandatory=len(ADDITIVE)-int(brand)
    require(all(len(row)>=len(FIELDS) and all(row[i-len(FIELDS)] is not None for i in range(mandatory))
                for _,_,_,items in pages for row in items),"partial_not_a_report")
    table,tool,_,query_for,columns=_layout(brand)
    if recovered:
        previous=_recovery_time(day,pages[0][0])
        require(all(totals.get(k) is not None for k in ADDITIVE[:mandatory]),"incomplete_recovery_summary")
        for no,(at,q,_,items) in enumerate(pages,1):
            stamp=_recovery_time(day,at)
            require(items and previous<=stamp and previous.astimezone(PT).date()==stamp.astimezone(PT).date()
                    and canonical(q)==canonical(query_for(scope[2],day,no)),"invalid_recovery_page")
            previous=stamp
    from psycopg.pq import TransactionStatus
    require(db.info.transaction_status==TransactionStatus.INTRANS,'product_transaction_required')
    trace=[[_instant(at),q,digest(raw)] for at,q,raw,_ in pages]
    key=_identity(scope,day,trace,tool)
    prefix=(scope[0],key)
    rows=[(*prefix,no,k,*row) for no,(_,_,_,items) in enumerate(pages,1)
          for k,row in enumerate(items,2)]
    with db.cursor().copy(f"COPY lx_source.{table}_item({columns}) FROM STDIN") as w:
        for row in rows:
            w.write_row(row)
    readback=db.execute(f"""SELECT {columns} FROM lx_source.{table}_item
                  WHERE store_id=%s AND capture_id=%s ORDER BY page_no,row_no""",prefix).fetchall()
    require(rows==readback,'product_item_readback_mismatch')
    hashes=dict(db.execute(f"""SELECT i.page_no,{_SUM} FROM lx_source.{table}_item i
                         WHERE store_id=%s AND capture_id=%s GROUP BY i.page_no""",prefix))
    parts=[]
    for no,(at,query,raw,items) in enumerate(pages,1):
        compressed=gzip.compress(raw,compresslevel=3,mtime=0)
        check=hashlib.sha256(compressed).digest()
        row_hash=hashes.get(no,digest(b''))
        raw_hash=trace[no-1][2]
        with db.cursor().copy(f"COPY lx_source.{table}_page({_PAGE}) FROM STDIN") as w:
            w.write_row((*prefix,no,len(items),at,canonical(query),compressed,check,raw_hash,row_hash))
        saved=db.execute(f"""SELECT body_gzip,gzip_sha256,body_sha256,request FROM lx_source.{table}_page
                   WHERE store_id=%s AND capture_id=%s AND page_no=%s""",(*prefix,no)).fetchone()
        require(saved and saved[1:]==(check,raw_hash,query) and gzip.decompress(saved[0])==raw,
                "product_raw_readback_mismatch")
        parts.append([no,len(items),check.hex(),row_hash])
    manifest=_manifest(scope,day,key,parts,totals,tool)
    active=sum(any(x is not None and x>0 for x in r[-9:-6]) for r in rows)
    meta=(*scope,key,day,tool,'checked' if rows else 'empty',pages[0][0],pages[-1][0],len(rows),
          len(pages),active,manifest,totals)
    batch_columns=_BATCH+(",recovered" if recovered else "")
    flag=(True,) if recovered else ()
    with db.cursor().copy(f"COPY lx_source.{table}_batch({batch_columns}) FROM STDIN") as w:
        w.write_row((*meta[:-1],canonical(totals),*flag))
    got=db.execute(f"""SELECT {batch_columns} FROM lx_source.{table}_batch
                      WHERE store_id=%s AND capture_id=%s""",prefix).fetchone()
    require(meta+flag==got,'product_batch_readback_mismatch')
    return dict(day=str(day),rows=len(rows),active=active,pages=len(pages),unassigned=sum(not r[9] if brand else r[8] is None for r in rows),
                last_seen=pages[-1][0].astimezone(PT).isoformat(timespec='seconds'))


def selected(db,ctx,profile,first,last,*,brand=False):
    """Read the latest sealed product report for each day. Reject a broken latest batch."""
    table,tool_id,length,query,_=_layout(brand)
    present=db.execute(f"""SELECT count(*) FROM pg_class WHERE relnamespace=to_regnamespace('lx_source')
       AND relkind='r' AND relname IN ('{table}_batch','{table}_item','{table}_page')""").fetchone()[0]
    if not present:
        return {}
    require(present==3,'incomplete_product_schema')
    scope=ctx["store_id"],ctx["sid"],profile
    require(scope==bound(db) and ctx["stage"]=='preview' and ctx["first"]<=first<=last<=ctx["last"]
            and (last-first).days<365,'invalid_product_receipt_selection')
    recent=db.execute(f"""WITH daily AS (
        SELECT *,row_number() over w AS seq,lead(last_seen) over w AS other
        FROM lx_source.{table}_batch
        WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s
        WINDOW w AS (PARTITION BY report_day ORDER BY last_seen DESC,sealed_at DESC,capture_id DESC)
    ), chosen AS MATERIALIZED (SELECT * FROM daily WHERE seq=1)
    SELECT b.report_day,b.capture_id,b.first_seen,b.last_seen,b.row_count,b.page_count,b.active_rows,
           b.manifest_sha256,b.sheet_totals,b.status,b.tool_id,b.other,
           p.page_no,p.row_count,p.received_at,p.request,p.body_sha256,encode(p.gzip_sha256,'hex'),
           sha256(p.body_gzip)=p.gzip_sha256,p.items_sha256,projected.n,projected.active,projected.checksum
    FROM chosen b LEFT JOIN lx_source.{table}_page p USING(store_id,capture_id)
    LEFT JOIN LATERAL (
       SELECT count(*) AS n,count(*) FILTER(WHERE i.impressions>0 OR i.clicks>0 OR i.spends>0) AS active,
              {_SUM} AS checksum FROM lx_source.{table}_item i
       WHERE i.store_id=b.store_id AND i.capture_id=b.capture_id AND i.page_no=p.page_no
    ) projected ON true ORDER BY b.report_day,p.page_no""",(*scope,first,last)).fetchall()
    result={}
    from itertools import groupby
    for day,chunk in groupby(recent,key=lambda r:r[0]):
        records=list(chunk)
        _,key,lo,hi,n,count,active,manifest,totals,status,tool,other=records[0][:12]
        require(hi!=other and count==len(records)==max(1,(n+length-1)//length) and tool==tool_id
                and status==('checked' if n else 'empty'),'product_batch_invalid')
        trace,parts=[],[]
        for number,record in enumerate(records,1):
            no,amount,stamp,q,rawsha,sha,valid,rowsha,typed_size,_,typed_sha=record[12:]
            require(no==number and q==query(profile,day,no) and lo<=stamp<=hi and valid is True
                    and (no!=1 or stamp==lo) and (no!=count or stamp==hi)
                    and amount==typed_size==min(length,n-(no-1)*length) and typed_sha==rowsha,'product_page_invalid')
            trace.append([_instant(stamp),q,rawsha])
            parts.append([no,amount,sha,rowsha])
        require(sum(r[-2] for r in records)==active and key==_identity(scope,day,trace,tool)
                and manifest==_manifest(scope,day,key,parts,totals,tool),'product_manifest_invalid')
        result[day]=dict(capture_id=key,first_seen=lo,last_seen=hi,row_count=n,
                         active_rows=active,manifest_sha256=manifest)
    return result


def _collect_tick(db,scope,day,reader,collector,writer,*,brand):
    """Keep not-ready evidence outside both sealed ledgers and their hourly cursors."""
    def previous():
        from v6_pending_metrics import already_seen
        return already_seen(db,scope,day,brand=brand)

    try:
        pages,totals=collector(scope,day,reader,lambda:db.execute("SELECT clock_timestamp()").fetchone()[0],
                               allow_pending=True,_already_seen=previous)
    except _AlreadyPending:
        return dict(status='pending',day=str(day),reused=True)
    if _pending_page(totals,pages[0][3]):
        from v6_pending_metrics import save
        result=save(db,scope,day,pages,totals,brand=brand)
        require(result.get("status")=="pending","invalid_pending_status")
        return result
    if not brand and any(is_conversion_pending(item) for _,_,_,rows in pages for item in rows):
        from v6_partial_product import save
        result=save(db,scope,day,pages,totals)
        require(result.get("status")=="partial","invalid_partial_product_status")
        return dict(result,status="pending",partial=True)
    result=writer(db,scope,day,pages,totals,brand=True) if brand else writer(db,scope,day,pages,totals)
    return dict(status='committed',**result)


def tick(db,reader=None,*,age=None):
    from v6_recent_terms import next_date,REPORT_LIMIT_MIB
    require(db.autocommit,'autocommit_required')
    with db.transaction():
        if db.execute(_LOCK).fetchone()!=(True,):
            return {'status':'busy'}
        scope=_scope(db)
        now,size=db.execute('SELECT clock_timestamp(),pg_database_size(current_database())').fetchone()
        if size>=REPORT_LIMIT_MIB*1024**2:
            return {'status':'capacity'}
        today=now.astimezone(PT).date()
        existing=dict(db.execute("""SELECT report_day,max(last_seen) FROM lx_source.product_day_batch
            WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s
            GROUP BY report_day""",(*scope,today-timedelta(days=2),today)))
        day=next_date(now,existing,age=age)
        if day is None:
            return {'status':'idle'}
        result=_collect_tick(db,scope,day,reader or Reader(),partial(collect,allow_partial=True),_write,brand=False)
        require(_scope(db)==scope and _day(db)==today,'product_day_changed')
        return result
