"""Rehearse reference projections in a disposable database using a read-only source."""
from __future__ import annotations
from datetime import date, timedelta
import hashlib
import json
import re
import time

from v6_metrics import PERFORMANCE, InvalidEvidence
import v6_read as read
import v6_release as release
import v6_store as store
from v6_release import require


FACT = "dwd_product_performance_daily"
RELATIONS = {"sys_batch": "batch_id", "ods_response": "batch_id,page_no",
             "ods_record": "batch_id,page_no,row_no", FACT: "batch_id,page_no,row_no"}
START = date(2026,2,1)
END = date(2026,2,28)


def isolated(db):
    require(db.autocommit and isinstance(db.info.dbname,str)
            and re.fullmatch(r"test_ry_projection35_[a-z0-9_]+",db.info.dbname)
            and db.info.port==55582 and db.info.host=="/data/ruiyi-v6-preview-20261214/sock"
            and db.execute("SELECT current_database(),current_setting('port')").fetchone()==(db.info.dbname,"55582"),
            "isolated_projection_lab_required")


def seed(src, dst, ctx):
    """Stream exact records within this host. No accounts, sessions or unrelated rows."""
    isolated(dst)
    require(src.execute("SHOW transaction_read_only").fetchone()==("on",)
            and src.info.dbname=="ruiyi" and src.info.port==5432
            and ctx["stage"]=="preview" and ctx["store_id"].lower()=="gotonovo-us",
            "read_only_source_required")
    shop,scope=ctx["store_id"],ctx["scope_id"]
    originals = src.execute("""SELECT DISTINCT batch_id,report_date FROM v6.dwd_product_performance_daily
        WHERE report_date BETWEEN %s AND %s AND store_id=%s AND scope_id=%s ORDER BY report_date,batch_id""",
        (START,END,shop,scope)).fetchall()
    batch_ids=[k for k,_ in originals]
    chosen={day:ctx["batches"][day] for day in release.days(START,END)}
    require(set(chosen.values()) <= set(batch_ids) and len(set(batch_ids))==len(batch_ids),
            "missing_month")
    store.install(dst,shop,ctx["sid"])
    release.install(dst)
    with dst.transaction():
        dst.execute("SELECT v6.ensure_month(%s,%s)",(FACT,START))
        for name,order in RELATIONS.items():
            sql = f"SELECT * FROM v6.{name} WHERE batch_id=ANY(%s::text[])"
            if name==FACT:
                sql+=" AND report_date BETWEEN %s AND %s"
            args=(batch_ids,START,END) if name==FACT else (batch_ids,)
            h=hashlib.sha256()
            with src.cursor().copy(f"COPY ({sql} ORDER BY {order}) TO STDOUT (FORMAT BINARY)",args) as origin:
                with dst.cursor().copy(f"COPY v6.{name} FROM STDIN (FORMAT BINARY)") as target:
                    for block in origin:
                        h.update(block)
                        target.write(block)
            check=hashlib.sha256()
            with dst.cursor().copy(f"COPY (SELECT * FROM v6.{name} ORDER BY {order}) TO STDOUT (FORMAT BINARY)") as stored:
                for block in stored:
                    check.update(block)
            require(check.digest()==h.digest(),"copy_mismatch")
        key=release.manifest_hash("preview",shop,scope,chosen)
        pin=dst.execute("""INSERT INTO v6.sys_release(store_id,scope_id,first_day,last_day,manifest_sha256,is_intraday)
             VALUES (%s,%s,%s,%s,%s,false) RETURNING release_id""",(shop,scope,START,END,key)).fetchone()[0]
        with dst.cursor() as c:
            c.executemany("""INSERT INTO v6.sys_release_day(release_id,store_id,scope_id,report_date,batch_id)
                       VALUES(%s,%s,%s,%s,%s)""",[(pin,shop,scope,d,b) for d,b in chosen.items()])
        dst.execute("""INSERT INTO v6.sys_release_proof(release_id,stage,changed_on,check_ids,reason,last_closed)
                        VALUES(%s,'preview',%s,'{}','replay',%s)""",(pin,list(chosen),END))
    return dict(store_id=shop,scope_id=scope,release_id=pin,sid=ctx["sid"],stage="preview"),originals


def signature(db,relation=FACT):
    require(relation in RELATIONS, "unrecognized_relation")
    h=hashlib.sha256()
    n=0
    for (row,) in db.cursor().stream(f"SELECT sha256(record_send(t)) FROM v6.{relation} t ORDER BY {RELATIONS[relation]}"):
        h.update(row)
        n+=1
    return n,h.hexdigest()


def check_page(db,ctx):
    """Compare the actual result of parent and child searches, not just their totals."""
    sha=hashlib.sha256()
    for level in ("parent","child"):
        for sort in ("amount","spend"):
            page=read.products(db,ctx["store_id"],ctx["scope_id"],ctx["release_id"],
                               START,END,level=level,page=1,page_size=25,sort=sort,stage="preview")
            require(page["total"]>0,"missing_page")
            sha.update(store.canonical(page).encode("utf8"))
    return sha.hexdigest()


def physical(db):
    return db.execute("""SELECT sum(pg_total_relation_size(relid))::bigint
                      FROM pg_partition_tree('v6.dwd_product_performance_daily') WHERE isleaf""").fetchone()[0]


def convert(db,*,restore=False):
    """Use a locked scratch relation only. All DWD fields outside raw_payload must survive."""
    isolated(db)
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='1s'")
        db.execute("LOCK TABLE v6.dwd_product_performance_daily IN SHARE ROW EXCLUSIVE MODE NOWAIT")
        db.execute("LOCK TABLE v6.ods_record IN SHARE MODE NOWAIT")
        cols=db.execute("""SELECT attname FROM pg_attribute WHERE attrelid='v6.dwd_product_performance_daily'::regclass
                      AND attnum>0 AND NOT attisdropped AND attname<>'raw_payload' ORDER BY attnum""").fetchall()
        require(cols and all(re.fullmatch('[a-z_][a-z_0-9]*',name) for name, in cols),"invalid_projection_schema")
        keep=",".join("d."+name for name, in cols)
        def verify():
            signature=hashlib.sha256()
            n=linked=0
            for fingerprint,ok,compact in db.cursor().stream(f"""
                SELECT sha256(record_send(row({keep}))), {store.product_payload_matches()},
                        d.raw_payload ? '_lx_ref_v1' AND NOT (d.raw_payload ? 'asins')
                  FROM v6.dwd_product_performance_daily d
                  LEFT JOIN v6.ods_record o USING(batch_id,page_no,row_no)
                  ORDER BY d.batch_id,d.page_no,d.row_no"""):
                require(ok is True,"broken_reference")
                n+=1
                linked+=int(compact)
                signature.update(fingerprint)
            require(n>0,"no_product_rows")
            return (n,signature.hexdigest()),linked
        before,refs=verify()
        expression = "o.raw_payload" if restore else store._product_reference("o.raw_payload")
        result=db.execute(f"""UPDATE v6.dwd_product_performance_daily d SET raw_payload={expression}
                           FROM v6.ods_record o
                           WHERE (d.batch_id,d.page_no,d.row_no)=(o.batch_id,o.page_no,o.row_no)
                             AND (d.raw_payload ? '_lx_ref_v1' AND NOT (d.raw_payload ? 'asins'))=%s""",(restore,))
        after,produced=verify()
        require(after==before and produced==(0 if restore else before[0])
                and result.rowcount==(refs if restore else before[0]-refs),"invalid_converted_rows")
        return result.rowcount


def run(src,dst,source_context):
    import v6_pg_history_copy
    t=time.monotonic()
    def step(**values):
        print(json.dumps({**values,"seconds":round(time.monotonic()-t,2)}),flush=True)
    with read.snapshot(src):
        src.execute("SET LOCAL statement_timeout='120s'")
        ctx,batches=seed(src,dst,source_context)
    # End the source snapshot before potentially long verification in the lab.
    step(copied=len(batches))
    for name in RELATIONS:
        dst.execute(f"ANALYZE v6.{name}")
    original=signature(dst)
    raw={n:signature(dst,n) for n in RELATIONS if n!=FACT}
    step(original_rows=original[0],raw_counts={n:v[0] for n,v in raw.items()})
    first=check_page(dst,ctx)
    start_bytes=physical(dst)
    raw_bytes=dst.execute("""SELECT sum(pg_total_relation_size(c.oid))::bigint FROM pg_class c
        WHERE c.relnamespace='v6'::regnamespace AND c.relname in ('sys_batch','ods_response','ods_record')""").fetchone()[0]
    summary=dict(days=(END-START).days+1,batches=len(batches),rows=original[0],physical_before=start_bytes,
                 retained_source_bytes=raw_bytes,original_sha256=original[1],page_sha256=first)
    step(first_page=True,physical_before=start_bytes)
    for idx,(bid,day) in enumerate(batches):
        v6_pg_history_copy._receipt(dst,ctx,day,bid,source_context["published"])
        if (idx+1)%7==0:step(full_receipts_checked=idx+1)
    require(convert(dst)==original[0],"incomplete_compaction")
    step(converted=original[0],physical_after_write=physical(dst))
    require(check_page(dst,ctx)==first,"page_changed")
    # Measure actual bytes after compaction, not logical JSON length. This command
    # must never be run against a serving table.
    isolated(dst)
    dst.execute("VACUUM (FULL,ANALYZE) v6.dwd_product_performance_daily_p202602")
    summary["physical_compact"]=physical(dst)
    step(physical_compact=summary["physical_compact"])
    require(check_page(dst,ctx)==first,"page_changed_after_repack")
    require(convert(dst,restore=True)==original[0],"incomplete_restore")
    step(restored=original[0])
    require(original==signature(dst) and first==check_page(dst,ctx),"restore_mismatch")
    for n,before in raw.items():
        require(signature(dst,n)==before,"original_modified")
    summary.update(raw_exact=True,facts_restored=True,first_page_exact=True,
                   seconds=round(time.monotonic()-t,2))
    return summary
