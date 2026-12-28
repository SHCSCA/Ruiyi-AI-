"""Append-only transfer of checked product days between two local PG previews.

No release is published here. Every target transaction covers exactly one
calendar date. Source pages and both original batches stay in PostgreSQL.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta, timezone
from decimal import Decimal
import gzip
import hashlib
import re
from types import SimpleNamespace

from lx_contract import redact_sensitive, strict_loads
from v6_metrics import ADDITIVE, EXTRAS, PERFORMANCE, PT, RATIOS, InvalidEvidence, validate_product
from v6_reconcile import (DAILY_COMPARISON, DAILY_FIELDS, LEGACY_DAILY_FIELDS,
                          daily_result_fields_valid, totals)
from v6_release import head, product_scope, require
from v6_store import (CONTRACT, PRODUCT_FIELDS, canonical, digest, scope_of, verify_page_rows,
                      product_payload_matches, _product_reference)

_DAY=timedelta(days=1)
_BATCH="sys_batch"
_PAGE="ods_response"
_RECORD="ods_record"
_FACT="dwd_product_performance_daily"
_CHECK="sys_reconciliation"
_TABLES={_BATCH:("batch_id",),_PAGE:("page_no",),_RECORD:("page_no","row_no"),
         _FACT:("page_no","row_no"),_CHECK:("check_id",)}
_TECH={_BATCH:"verified_at",_CHECK:"checked_at"}
_TEST=re.compile(r"(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)")
_HEX=re.compile("[0-9a-f]{64}")
_IDENT=re.compile("[a-z][a-z0-9_]{0,62}")
_COLUMNS=",".join("d."+name for name in PRODUCT_FIELDS.values())


def _verify_context(db,ctx,day,*,source):
    require(ctx["stage"]=="preview" and ctx["scope_id"]==product_scope(ctx["sid"]),
            "invalid_history_scope")
    info=db.execute("""SELECT clock_timestamp(),v.sha256
        FROM v6.dim_stores d CROSS JOIN v6.sys_schema_version v
        WHERE d.store_id=%s AND d.sid=%s AND d.status=1 AND d.marketplace='US'
          AND d.country_code='US' AND d.currency_code='USD' AND d.timezone='America/Los_Angeles'
          AND v.version=1 AND NOT EXISTS (SELECT FROM v6.sys_release_proof WHERE stage='verified')""",
        (ctx["store_id"],ctx["sid"])).fetchone()
    require(info and _HEX.fullmatch(info[1]) and day<info[0].astimezone(PT).date(),"invalid_history_store")
    pinned=head(db,ctx["store_id"],ctx["scope_id"],"preview",ctx["release_id"] if source else None)
    require(pinned and pinned["published"]<=info[0] and pinned["closed_through"] and
            pinned["closed_through"]==pinned["last"]-int(pinned["intraday"])*_DAY and
            day<=pinned["closed_through"],"invalid_history_cutoff")
    if source:
        require(all(ctx.get(k)==v for k,v in pinned.items()) and day in pinned["batches"] and
                day<pinned["published"].astimezone(PT).date(),"invalid_source_release")
    return info[1],pinned


def _schema(db):
    # Everything transferred by COPY must have an identical binary layout.
    # Explicit columns prevent a deployment-specific column ordering mismatch.
    rows=db.execute("""SELECT c.relname,a.attname,a.atttypid,a.atttypmod,a.attnotnull,
                    t.typnamespace='pg_catalog'::regnamespace AND a.attgenerated=''
                    AND a.attidentity='' AND NOT c.relrowsecurity
        FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        JOIN pg_type t ON t.oid=a.atttypid
        WHERE c.relnamespace='v6'::regnamespace AND c.relname=ANY(%s::text[])
          AND c.relkind IN ('r','p') AND a.attnum>0 AND NOT a.attisdropped
        ORDER BY c.relname COLLATE "C",a.attnum""",(list(_TABLES),)).fetchall()
    require({v[0] for v in rows}==set(_TABLES) and all(
        ok and _IDENT.fullmatch(col) for _,col,_,_,_,ok in rows),"invalid_history_layout")
    return rows


def _proof(db,ctx,day):
    bid=ctx["batches"][day]
    found=db.execute("""SELECT check_id,inputs,outcome,results,checked_at
        FROM v6.sys_reconciliation WHERE store_id=%s AND scope_id=%s
          AND first_day=%s AND last_day=%s AND kind='daily_recheck_v1'
          AND %s IN (inputs->>'left',inputs->>'right') AND checked_at<=%s
        ORDER BY checked_at DESC,check_id DESC LIMIT 1""",
        (ctx["store_id"],ctx["scope_id"],day,day,bid,ctx["published"])).fetchone()
    require(found,"missing_history_check")
    check,inputs,outcome,result,stamp=found
    require(isinstance(inputs,dict) and set(inputs)=={"left","right"}
            and all(isinstance(k,str) and _HEX.fullmatch(k) for k in inputs.values())
            and len(set(inputs.values()))==2 and bid in inputs.values()
            and stamp<=ctx["published"] and outcome=="matched"
            and daily_result_fields_valid(result,allow_legacy=True,require_original=True)
            and type(result.get("difference_count")) is int and result["difference_count"]==0
            and result.get("differences")==[] and type(result.get("rows")) is int
            and result["rows"]>0,"unproven_history_check")
    identity=[ctx["store_id"],ctx["scope_id"],"daily_recheck_v1",str(day),str(day),inputs]
    if result.get("comparison_version")==DAILY_COMPARISON:
        identity.append(DAILY_COMPARISON)
    require(check==digest(canonical(identity)),"history_check_digest_mismatch")
    return check,inputs,result,stamp


def _receipt(db,ctx,day,bid,cutoff):
    store,scope,sid=ctx["store_id"],ctx["scope_id"],ctx["sid"]
    meta=db.execute("""SELECT received_at,received_rows,page_count,scope,verified_at
          FROM v6.sys_batch WHERE batch_id=%s AND store_id=%s AND scope_id=%s AND sid=%s
            AND endpoint=%s AND first_day=%s AND last_day=%s AND source_kind='response'
            AND state='checked' AND currency='USD' AND contract_version=%s
            AND received_at<=verified_at AND verified_at<=%s
            AND received_rows=expected_rows AND received_rows>0 AND page_count>0
            AND issues->'blocking'='[]'::jsonb""",
          (bid,store,scope,sid,PERFORMANCE,day,day,CONTRACT,cutoff)).fetchone()
    require(meta and digest(canonical(meta[3]))==scope,"invalid_history_batch")
    received,total,npages,_,verified=meta
    # DWD and ODS must agree even for nullable fields and SKU arrays. Keep
    # labels and all commercial values off the progress/error channel.
    facts=db.execute(f"""SELECT d.page_no,d.row_no,d.child_asin,d.parent_asin,d.seller_skus,
          d.store_id=%s AND d.sid=%s AND d.scope_id=%s AND d.report_date=%s AND d.currency_code='USD'
             AND d.captured_at=%s AND d.source_scope='asin' AND {product_payload_matches()},
          {_COLUMNS}
        FROM v6.dwd_product_performance_daily d JOIN v6.ods_record o USING(batch_id,page_no,row_no)
        WHERE d.batch_id=%s""",(store,sid,scope,day,received,bid)).fetchall()
    by_pos={(r[0],r[1]):r for r in facts}
    require(facts and len(by_pos)==len(facts),"history_projection_count_mismatch")
    rows={}
    times=[]
    pages=[]
    placeholder=offset=0
    for no,q,qsha,observed,n,declared,sha,blob,zsha in db.execute("""SELECT page_no,request,request_sha256,
                observed_at,row_count,total,body_sha256,body_gzip,gzip_sha256
        FROM v6.ods_response WHERE batch_id=%s ORDER BY page_no""",(bid,)):
        require(no==len(pages)+1 and n>0 and declared==total and day<observed.astimezone(PT).date()
                and observed<=received and isinstance(q,dict) and redact_sensitive(q)==q
                and digest(canonical(q))==qsha and digest(canonical(scope_of(PERFORMANCE,q)))==scope
                and q.get("start_date")==q.get("end_date")==str(day)
                and type(q.get("offset",0)) is int and q.get("offset",0)==offset
                and hashlib.sha256(blob).digest()==zsha,"invalid_history_page")
        raw=gzip.decompress(blob)
        require(digest(raw)==sha,"history_body_digest_mismatch")
        doc=strict_loads(raw)
        require(isinstance(doc,dict) and doc.get("code") in (0,"0")
                and isinstance(doc.get("data"),dict) and doc["data"].get("total")==total
                and isinstance(doc["data"].get("list"),list) and len(doc["data"]["list"])==n,
                "bad_history_envelope")
        records=doc["data"]["list"]
        verify_page_rows(db,bid,no,SimpleNamespace(data=records,body=raw,path=("data","list")),n)
        for idx,record in enumerate(records,1):
            ident=validate_product(record,sid,"USD")
            fact=by_pos.pop((no,idx),None)
            if ident.child=="-":
                placeholder+=1
                require(not fact and placeholder==1 and
                        all(record.get(k) is None or Decimal(record[k])==0 for k in EXTRAS),
                        "invalid_history_placeholder")
                continue
            require(fact and fact[5] is True and ident.child==fact[2] and ident.child not in rows
                    and ident.parent==fact[3] and tuple(sorted(fact[4]))==ident.skus,
                    "history_identity_mismatch")
            values=dict(zip(PRODUCT_FIELDS,fact[6:],strict=True))
            require(all(value==(None if record.get(k) in ("",None) else Decimal(record[k]))
                        for k,value in values.items()),"history_value_mismatch")
            rows[ident.child]={k:values[k] for k in DAILY_FIELDS}
        offset+=n
        pages.append((q,observed,sha))
        times.append(observed)
    require(not by_pos and pages and len(pages)==npages and offset==len(rows)+placeholder==total
            and max(times)==received,"incomplete_history_batch")
    # PG timestamptz preserves instants. Both supported capture clocks serialize
    # the identical UTC instant, with the PT representation used by the observer.
    require(any(bid==digest(canonical([store,PERFORMANCE,scope,CONTRACT,
                 [[q,at.astimezone(zone).isoformat(),sha,total,None] for q,at,sha in pages]]))
                for zone in (PT,timezone.utc)),"history_batch_digest_mismatch")
    return dict(records=rows,placeholder=placeholder,rows=total,pages=npages,first=min(times),
                last=max(times),verified=verified)


def _compare(left,right,proof):
    require(left["last"]<right["first"] or right["last"]<left["first"],
            "overlapping_history_receipts")
    require(left["rows"]==right["rows"] and left["placeholder"]==right["placeholder"]
            and left["records"].keys()==right["records"].keys()
            and len(left["records"])==proof["rows"],"unequal_history_population")
    extended=proof.get("comparison_version")==DAILY_COMPARISON
    if extended:
        require(proof["placeholder_rows"]==dict(left=left["placeholder"],right=right["placeholder"]),
                "unproven_history_placeholder")
    keys=DAILY_FIELDS if extended else LEGACY_DAILY_FIELDS
    require(all(all(row[k]==right["records"][child][k] for k in keys)
                for child,row in left["records"].items()),"different_history_values")
    require(proof.get("control_totals")==totals(right["records"],include_extras=extended),
            "history_totals_mismatch")
    return len(keys)

def _stream(db,query,args,target=None):
    h=hashlib.sha256()
    with db.cursor() as cur:
        with cur.copy(query,args) as source:
            for block in source:
                h.update(block)
                if target is not None:
                    target.write(block)
    return h.digest()


def _fact_signatures(db, columns, key):
    """Validate the local ODS binding before comparing an already present DWD batch.

    Keep the caller's physical column order. The second record differs only in
    the source of raw_payload. PostgreSQL binary output preserves numeric scale,
    NULLs and array order, including cases where JSONB equality alone would not.
    """
    require({"batch_id","page_no","row_no","raw_payload"} <= set(columns)
            and len(set(columns))==len(columns) and all(_IDENT.fullmatch(c) for c in columns),
            "invalid_copy_relation")
    native = ",".join(f'd."{c}"' for c in columns)
    expanded = ",".join('o.raw_payload' if c=="raw_payload" else f'd."{c}"' for c in columns)
    measures = " AND ".join(
        f"d.{column} IS NOT DISTINCT FROM nullif(o.raw_payload->>'{source}','')::numeric"
        for source,column in PRODUCT_FIELDS.items())
    return db.execute(f"""
        WITH facts AS (
            SELECT * FROM v6.dwd_product_performance_daily WHERE batch_id=%s
        ), originals AS (
            SELECT batch_id,page_no,row_no,raw_payload FROM v6.ods_record WHERE batch_id=%s
              AND raw_payload#>>'{{asins,0,asin}}' IS DISTINCT FROM '-'
        )
        SELECT page_no,row_no,d.raw_payload ? '_lx_ref_v1' AND NOT (d.raw_payload ? 'asins') AS compact,
               d.child_asin=o.raw_payload#>>'{{asins,0,asin}}'
               AND d.sid::text=o.raw_payload#>>'{{asins,0,sid}}'
               AND d.currency_code=o.raw_payload->>'currency_code'
               AND d.source_scope='asin' AND {measures}
               AND d.parent_asin IS NOT DISTINCT FROM (
                   SELECT CASE WHEN count(DISTINCT p->>'parent_asin')=1 THEN min(p->>'parent_asin') END
                   FROM jsonb_array_elements(o.raw_payload->'parent_asins') p
                   WHERE p->>'parent_asin' NOT IN ('','-'))
               AND d.seller_skus=ARRAY(
                   SELECT DISTINCT s->>'seller_sku' FROM jsonb_array_elements(o.raw_payload->'price_list') s
                   WHERE coalesce(s->>'seller_sku','')<>'' ORDER BY 1)
               AND jsonb_send(d.raw_payload) = jsonb_send(CASE WHEN d.raw_payload ? '_lx_ref_v1' AND NOT (d.raw_payload ? 'asins')
                   THEN {_product_reference("o.raw_payload")} ELSE o.raw_payload END) AS valid,
               sha256(record_send(ROW({native}))),sha256(record_send(ROW({expanded})))
        FROM facts d FULL JOIN originals o USING(batch_id,page_no,row_no)
        ORDER BY page_no,row_no""", (key,key)).fetchall()


def _same_projection(src, dst, columns, key):
    left = _fact_signatures(src,columns,key)
    right = _fact_signatures(dst,columns,key)
    if not left or len(left)!=len(right):
        return False
    changed = False
    previous = (0,0)
    for a,b in zip(left,right):
        if (a[:2]!=b[:2] or a[:2]<=previous or a[3] is not True or b[3] is not True
                or a[5]!=b[5]):
            return False
        previous = a[:2]
        if a[2]!=b[2]:
            changed = True
        elif a[4]!=b[4]:
            return False
    return changed


def _transfer(src,dst,relation,columns,key,write,*,timestamp=None):
    # Only the five code-selected relations may cross the connection boundary.
    # A byte-for-byte destination replay includes the binary stream header and
    # trailer. Column replacement is limited to the local verification timestamps.
    require(relation in _TABLES and all(_IDENT.fullmatch(c) for c in columns),
            "invalid_copy_relation")
    clock=_TECH.get(relation)
    require((clock is None)==(timestamp is None) and (not clock or clock in columns),
            "invalid_copy_timestamp")
    names=",".join('"'+c+'"' for c in columns)
    projected=",".join("%s::timestamptz" if c==clock else '"'+c+'"' for c in columns)
    identifier="check_id" if relation==_CHECK else "batch_id"
    order=",".join(_TABLES[relation])
    template=f"COPY (SELECT {{}} FROM v6.{relation} WHERE {identifier}=%s ORDER BY {order}) TO STDOUT (FORMAT BINARY)"
    source=template.format(projected)
    args=(timestamp,key) if clock else (key,)
    if write:
        with dst.cursor() as cur:
            with cur.copy(f"COPY v6.{relation} ({names}) FROM STDIN (FORMAT BINARY)") as sink:
                receipt=_stream(src,source,args,sink)
    else:
        receipt=_stream(src,source,args)
    identical = _stream(dst,template.format(names),(key,))==receipt
    # Never relax write read-back, backup validation, or the comparison of
    # originals. Only cross-database replays can encounter two valid layouts.
    if (not identical and not write and relation == _FACT and src is not dst
            and src.info.dbname != dst.info.dbname):
        identical = _same_projection(src,dst,columns,key)
    require(identical,"history_binary_mismatch")


def _commit(src,dst,ctx,day,layout,revision,check,inputs,source_checked,pair,count):
    store,scope=ctx["store_id"],ctx["scope_id"]
    columns={table:[row[1] for row in layout if row[0]==table] for table in _TABLES}
    # Match the established publication and ingest lock order. Never wait for
    # a competing worker or replace any active product checkpoint.
    for stage in ("preview","verified"):
        key=canonical(["v6-release",store,scope,stage])
        require(dst.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(key,))
                .fetchone()==(True,),"history_publication_busy")
    dest_version,existing=_verify_context(dst,ctx,day,source=False)
    require(revision==dest_version and _schema(dst)==layout,"history_schema_mismatch")
    bids=sorted(inputs.values())
    for bid in bids:
        require(dst.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(bid,))
                .fetchone()==(True,),"history_ingestion_busy")
    known=dict(dst.execute("""SELECT batch_id,verified_at FROM v6.sys_batch WHERE batch_id=ANY(%s::text[])
                             FOR SHARE""",(bids,)).fetchall())
    # Existing daily checks are immutable to the ingestion role. Taking a
    # row lock on sys_reconciliation would incorrectly require UPDATE.
    old=dst.execute("SELECT checked_at FROM v6.sys_reconciliation WHERE check_id=%s",
                    (check,)).fetchone()
    require(not old or len(known)==2,"incomplete_existing_check")
    prior=existing["batches"].get(day)
    selected=ctx["batches"][day]
    publish=True
    if prior and prior!=selected:
        at=dst.execute("""SELECT received_at FROM v6.sys_batch WHERE store_id=%s AND scope_id=%s
                     AND batch_id=%s AND first_day=%s AND last_day=%s""",
                     (store,scope,prior,day,day)).fetchone()
        require(at,"missing_destination_day")
        publish=at[0]<pair[selected]["last"]
    if len(known)<2:
        dst.execute("SELECT v6.ensure_month('dwd_product_performance_daily',%s)",(day,))
    verified=dst.execute("SELECT clock_timestamp()").fetchone()[0]
    require(verified>existing["published"] and verified>=ctx["published"],"destination_clock_behind")
    stamps=[]
    for bid in bids:
        stamp=known.get(bid,verified)
        require(stamp and pair[bid]["last"]<=stamp<=verified,"invalid_target_verification_time")
        stamps.append(stamp)
        for relation in (_BATCH,_PAGE,_RECORD,_FACT):
            _transfer(src,dst,relation,columns[relation],bid,bid not in known,
                      timestamp=stamp if relation==_BATCH else None)
    checked=old[0] if old else dst.execute("SELECT clock_timestamp()").fetchone()[0]
    require(max(stamps)<=checked and (not old or checked<=verified),"invalid_target_check_time")
    _transfer(src,dst,_CHECK,columns[_CHECK],check,not old,timestamp=checked)
    return dict(day=day,updates={day:selected} if publish else {},publishable=publish,
                batches_copied=2-len(known),batches_reused=len(known),check_copied=not old,
                rows=sum(r["rows"] for r in pair.values()),pages=sum(r["pages"] for r in pair.values()),
                children=len(pair[selected]["records"]),proof_fields=count,
                source_checked_at=source_checked,target_checked_at=checked)


@contextmanager
def _snapshot(src):
    from psycopg.pq import TransactionStatus
    if src.info.transaction_status==TransactionStatus.IDLE:
        with src.transaction():
            src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield
    else:
        require(src.info.transaction_status==TransactionStatus.INTRANS and
                src.execute("""SELECT current_setting('transaction_read_only')='on'
                    AND current_setting('transaction_isolation') IN ('repeatable read','serializable')""")
                .fetchone()==(True,),"source_snapshot_required")
        yield


def copy_selected_day(src,dst,source_ctx,day):
    """Return one closed day's verified publication candidate. Never call append here."""
    from psycopg.pq import TransactionStatus
    try:
        require(type(day) is date and src is not dst and src.info.dbname!=dst.info.dbname
                and all(_TEST.fullmatch(conn.info.dbname) and conn.info.host.startswith("/")
                        and conn.info.encoding.upper().replace("-","")=="UTF8" for conn in (src,dst))
                and src.info.server_version//10000==dst.info.server_version//10000,
                "isolated_local_previews_required")
        require(dst.info.transaction_status==TransactionStatus.IDLE,"idle_destination_required")
        with _snapshot(src):
            revision,_=_verify_context(src,source_ctx,day,source=True)
            layout=_schema(src)
            check,inputs,result,at=_proof(src,source_ctx,day)
            pair={k:_receipt(src,source_ctx,day,k,at) for k in inputs.values()}
            count=_compare(pair[inputs["left"]],pair[inputs["right"]],result)
            with dst.transaction():
                return _commit(src,dst,source_ctx,day,layout,revision,check,inputs,at,pair,count)
    except InvalidEvidence:
        raise
    except Exception:
        # COPY diagnostics can contain the original row; expose no payload or DSN.
        raise InvalidEvidence("history_transfer_failed") from None


def copy_selected_days(src,dst,source_ctx,days,*,progress=None):
    """Commit one day at a time. Repeating a committed day only verifies its content."""
    updates={}
    for day in days:
        result=copy_selected_day(src,dst,source_ctx,day)
        updates.update(result["updates"])
        if progress:
            progress({k:v for k,v in result.items() if k!="updates"})
    return updates
