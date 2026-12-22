"""Single-store immutable evidence for scoped read-only MCP requests and merchant originals."""
from datetime import datetime,timezone,date
from decimal import Decimal
import json
from pathlib import Path
import re

from v6_deployment import DATABASE
from v6_metrics import PT,InvalidEvidence
from v6_store import canonical,digest
from v6_release import require

TOOLS={'ad_operation_log_standard','ad_campaign_report','ad_campaign_group_report',
       'ad_campaign_keyword_report','ad_campaign_targeting_report','ad_campaign_search_term_report'}
REDACT=re.compile('(?i)^(?:access[_-]?token|refresh[_-]?token|password|app_secret|appsecret|authorization|cookie|x[-_]mcp[-_]key)$')


def bound(db):
    require(db.info.dbname==DATABASE,"designated_warehouse_required")
    rows=db.execute("""SELECT store_id,sid,profile_id FROM lx_source.binding WHERE current_database()='ruiyi'
        AND current_setting('port')='5432' AND marketplace='US' AND timezone='America/Los_Angeles'
        AND lower(store_id)='gotonovo-us' AND (SELECT count(*) FROM lx_source.binding)=1""").fetchall()
    require(len(rows)==1 and re.fullmatch('[1-9][0-9]{0,30}',rows[0][2]),'invalid_feed_scope')
    return rows[0]


def receipt(db,shop,origin,name,at,body,attrs):
    sha=digest(body)
    key=digest(canonical([shop,origin,name,sha,attrs]))
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",('lx-receipt:'+key,))
    present=db.execute("""SELECT origin,object_name,byte_sha256,attrs FROM lx_source.receipt
             WHERE store_id=%s AND receipt_id=%s""",(shop,key)).fetchone()
    if not present:
        with db.cursor().copy("""COPY lx_source.receipt
                (store_id,receipt_id,origin,object_name,acquired_at,content,byte_sha256,attrs) FROM STDIN""") as w:
            w.write_row((shop,key,origin,name,at,body,sha,canonical(attrs)))
    got=db.execute("""SELECT content,byte_sha256,origin,object_name,attrs FROM lx_source.receipt
                  WHERE store_id=%s AND receipt_id=%s""",(shop,key)).fetchone()
    require(got and got[:4]==(body,sha,origin,name) and got[4]==attrs,"receipt_mismatch")
    return key,not bool(present)


def import_workbooks(db,files):
    from v6_merchant_file import read_bytes
    with db.transaction():
        shop,_,_=bound(db)
        results=[]
        for path in files:
            blob=Path(path).read_bytes()
            doc=read_bytes(blob,Path(path).name,shop)
            attrs={k:doc[k] for k in ('kind','sheet','row_count','first_day','last_day','time_label')}
            key,created=receipt(db,shop,'merchant-xlsx',doc['kind'],datetime.now(timezone.utc),blob,attrs)
            results.append({**attrs,"sha256":doc["sha256"],"verified":True,"created":created})
        require(sorted(r["kind"] for r in results)==['operations','performance'],"file_pair_required")
    with db.transaction(force_rollback=True):
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for path,result in zip(files,results):
            archived=db.execute("""SELECT content,byte_sha256 FROM lx_source.receipt
              WHERE store_id=%s AND origin='merchant-xlsx' AND object_name=%s AND byte_sha256=%s""",
              (shop,result["kind"],result["sha256"])).fetchall()
            require(archived==[(Path(path).read_bytes(),result["sha256"])],"missing_file_after_commit")
    return results
