"""Store originals and extracted rows in the bound test PG, preserving external evidence separately."""
from __future__ import annotations

from datetime import date,datetime
from decimal import Decimal
from itertools import zip_longest
from pathlib import Path
import sys

from v6_context import binding
from v6_deployment import DATABASE
from v6_merchant_file import read_bytes
from v6_release import require
from v6_store import canonical,connect,digest

VERSION="merchant-files/1"


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('v6.merchant_files',0))")
        db.execute(Path(__file__).with_suffix('.sql').read_text("utf8"))


def _events(row):
    return {k:row[k] for k in ("before","after","detail","portfolio","fields","negative","success",
                               "duplicate","level","scheduled")}


def store(db,ctx,content,filename):
    shop,sid=ctx['store_id'],ctx['sid']
    require(shop.lower()=='gotonovo-us' and ctx['stage']=='preview',"single_store_required")
    file=read_bytes(content,filename,shop)
    k=file['sha256']
    kind=file['kind']
    count=file["row_count"]
    ident=(shop,k)
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",('merchant:'+k,))
        require(binding(db)=={key:ctx[key] for key in ("store_id","sid","stage","scope_id")},"store_binding_changed")
        created=db.execute("""INSERT INTO v6.merchant_source
              (store_id,sid,file_sha256,source_kind,version,sheet,header,time_label,first_day,last_day,row_count,workbook)
              VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s)
              ON CONFLICT (store_id,file_sha256) DO NOTHING RETURNING row_count""",
              (shop,sid,k,kind,VERSION,file['sheet'],canonical(file['columns']),file['time_label'],
               file['first_day'],file['last_day'],count,content)).fetchone()
        if created:
            with db.cursor().copy("""COPY v6.merchant_row
                    (store_id,file_sha256,source_kind,row_no,report_date,raw_payload) FROM STDIN""") as cur:
                for row in file['rows']:
                    cur.write_row((*ident,kind,row["row_no"],row['day'],canonical(row['raw'])))
            if kind=='performance':
                with db.cursor().copy("""COPY v6.merchant_product_day
                        (store_id,file_sha256,row_no,report_date,child_asin,parent_asin,seller_skus,metrics)
                        FROM STDIN""") as cur:
                    for row in file['rows']:
                        cur.write_row((*ident,row["row_no"],row["day"],row["child_asin"],row["parent_asin"],
                                       row["skus"],canonical(row["values"])))
            else:
                with db.cursor().copy("""COPY v6.merchant_ad_event
                       (store_id,file_sha256,row_no,report_date,local_time,channel,campaign_name,group_name,
                        object_type,origin,action,outcome,counted,duplicate_of,detail) FROM STDIN""") as cur:
                    for r in file['rows']:
                        cur.write_row((*ident,r["row_no"],r["day"],r["at"],r["channel"],r["campaign"],r["group"],
                                        r["object"],r["source"],r["type"],r["outcome"],r["counted"],r["duplicateOf"],canonical(_events(r))))
        _readback(db,ctx,content,file)
    return dict(state='stored' if created else 'reused',kind=kind,rows=count,columns=len(file["columns"]),
                first=file["first_day"],last=file["last_day"],sha256=k,readback=True)


def _equal(a,b):
    # JSONB numbers may round-trip as int and Decimal. Boolean is never a number.
    if type(a) in (int,Decimal) and type(b) in (int,Decimal):
        return a==b
    if type(a) is not type(b):
        return False
    if isinstance(a,dict):
        return a.keys()==b.keys() and all(_equal(a[k],b[k]) for k in a)
    if isinstance(a,(tuple,list)):
        return len(a)==len(b) and all(_equal(x,y) for x,y in zip(a,b))
    return a==b


def _readback(db,ctx,content,file):
    ident=(ctx["store_id"],file["sha256"])
    meta=db.execute("""SELECT workbook,sid,source_kind,header,sheet,row_count,version,first_day,last_day,time_label
        FROM v6.merchant_source WHERE store_id=%s AND file_sha256=%s""",ident).fetchone()
    expected=(content,ctx["sid"],file["kind"],file["columns"],file["sheet"],len(file["rows"]),VERSION,
             date.fromisoformat(file["first_day"]),date.fromisoformat(file["last_day"]),file["time_label"])
    require(_equal(meta,expected),"merchant_file_mismatch")
    if file["kind"]=="performance":
        columns="a.child_asin,a.parent_asin,a.seller_skus,a.metrics"
        table="v6.merchant_product_day"
    else:
        columns="a.local_time,a.channel,a.campaign_name,a.group_name,a.object_type,a.origin,a.action,a.outcome,a.counted,a.duplicate_of,a.detail"
        table="v6.merchant_ad_event"
    rows=db.execute(f"""SELECT s.row_no,s.report_date,s.raw_payload,{columns}
        FROM v6.merchant_row s LEFT JOIN {table} a USING(store_id,file_sha256,row_no,report_date)
        WHERE s.store_id=%s AND s.file_sha256=%s ORDER BY s.row_no""",ident)
    for stored,r in zip_longest(rows,file["rows"]):
        require(stored and r,"merchant_row_count_mismatch")
        if file['kind']=='performance':
            typed=[r['child_asin'],r['parent_asin'],r['skus'],r['values']]
        else:
            typed=[datetime.fromisoformat(r['at']),r['channel'],r['campaign'],r['group'],r['object'],r['source'],
                   r['type'],r['outcome'],r['counted'],r['duplicateOf'],_events(r)]
        require(_equal(stored,(r["row_no"],date.fromisoformat(r["day"]),r["raw"],*typed)),
                "merchant_row_mismatch")


def main():
    import struct
    with connect() as db:
        # binding() validates the server-side database, port, dedicated marker
        # and sole store. Never fall back to another warehouse for this import.
        require(db.info.dbname==DATABASE,"designated_warehouse_required")
        ctx=binding(db)
        require(ctx["store_id"].lower()=='gotonovo-us' and ctx["stage"]=="preview" and
                db.execute("select count(*) from v6.dim_stores").fetchone()[0]==1,"single_store_required")
        read=sys.stdin.buffer.read
        docs=[]
        for _ in range(2):
            n,size=struct.unpack("!II",read(8))
            require(0<n<=512 and 0<size<=24*1024**2,"invalid_input_length")
            filename=read(n).decode("utf8")
            content=read(size)
            require(len(content)==size,"truncated_input")
            docs.append((content,filename))
        require(not read(1),"unexpected_trailing_input")
        with db.transaction():
            install(db)
            receipts=[store(db,ctx,*d) for d in docs]
            require({r["kind"] for r in receipts}=={"performance","operations"},"file_pair_required")
        with db.transaction(force_rollback=True):
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            for content,name in docs:
                _readback(db,ctx,content,read_bytes(content,name,ctx["store_id"]))
        print(canonical(dict(warehouse=db.info.dbname,receipts=receipts)))


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        import traceback
        name=type(exc).__name__
        print(canonical(dict(status="unavailable",error=name,
               where=[f.lineno for f in traceback.extract_tb(exc.__traceback__)[-4:]])))
        raise SystemExit(2)
