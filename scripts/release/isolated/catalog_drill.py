"""D1/D2, one isolated PG18 drill. Only the approved snapshots and verified empty SD pages are replayed."""
from datetime import date,timedelta
from decimal import Decimal
from pathlib import Path

import v6_focus as focus
from lx_contract import strict_loads
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, bounds
from v6_release import require
from v6_store import connect, digest
from w3_ad_clock import advertising
from w3_identity import Access, STORE
from w3_monitor import _rejections
from w5_publish import audit_marker, capture_clock
from w5_runtime import set_scope
from w9_ads_read import reference
from w9_catalog import pin,stage
from w9_history import verified,signature
import w9_source_archive as archive


FIRST=date(2026,11,1)
LAST=date(2026,11,30)
ROLLED=date(2026,11,28)
DAY=timedelta(days=1)
TABLES="""
CREATE SCHEMA lx_source;
CREATE TABLE lx_source.sp_log_rejection(store_id text,report_day date,variant text,scope_id text,
   task_key text,slot timestamptz,rejected_at timestamptz,recorded_at timestamptz,page_no int,
   provider_code int,reason text,source_field text);
CREATE TABLE v6.sys_batch(store_id text,sid bigint,first_day date,last_day date,batch_id text PRIMARY KEY,
   endpoint text,scope_id text,scope jsonb,currency text,contract_version text,received_at timestamptz,
   source_kind text,state text,verified_at timestamptz,expected_rows bigint,received_rows bigint,
   page_count int,issues jsonb);
CREATE TABLE v6.ods_response(batch_id text,page_no int,request jsonb,request_sha256 text,total bigint,
   row_count bigint,observed_at timestamptz,body_sha256 text,body_gzip bytea,gzip_sha256 bytea);
"""
FIELDS={
    "v6.sys_batch":"store_id,sid,first_day,last_day,batch_id,endpoint,scope_id,scope,currency,contract_version,"
                   "received_at,source_kind,state,verified_at,expected_rows,received_rows,page_count,issues",
    "v6.ods_response":"batch_id,page_no,request,request_sha256,total,row_count,observed_at,body_sha256,body_gzip,gzip_sha256",
    "lx_source.sp_log_rejection":"store_id,report_day,variant,scope_id,task_key,slot,rejected_at,recorded_at,"
                                 "page_no,provider_code,reason,source_field",
}


def transfer(src,db,table,condition,params):
    # Caller supplied a trusted, fixed query. No IDs, request bodies or receipt rows are returned to the PC.
    cols=FIELDS[table]
    with src.cursor().copy(f"COPY (SELECT {cols} FROM {table} WHERE {condition}) TO STDOUT",params) as incoming, \
         db.cursor().copy(f"COPY {table}({cols}) FROM STDIN") as out:
        for data in incoming:
            out.write(data)


def empty_days(src,db,scope):
    cutoff=src.execute("SELECT transaction_timestamp()").fetchone()[0]
    batches=archive.select(src,scope,(21,),FIRST,ROLLED-DAY,cutoff)
    keys=[]
    for (endpoint,d),batch in batches.items():
        if batch.state!="empty":
            continue
        proof=archive.pages(src,scope,endpoint,d,batch)
        if proof is not None and not proof.rows:
            keys.append(batch.batch_id)
    for table in ("v6.sys_batch","v6.ods_response"):
        transfer(src,db,table,"batch_id=ANY(%s::text[])",(keys,))
    return len(keys)


def seed(db,scope,epoch,today):
    ctx=dict(store_id=STORE,sid=scope[1],scope_id=focus.data_scope(scope[1]),release_id=1000000001,
             first=today-365*DAY,last=today,closed_through=today-DAY,
             manifest_sha256=digest("isolated-catalog-product"),published=bounds(today)[0])
    db.execute("""INSERT INTO w5.publish_manifest(store_id,sid,marketplace,release_id,source_release_id,scope_id,
          scope_version,manifest_sha256,product_digest,ad_cutoff,first_day,last_day,closed_through,
          published_at,head,data_version) VALUES (%s,%s,'US',1500000001,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,1)""",
          (STORE,ctx["sid"],ctx["release_id"],ctx["scope_id"],epoch,digest("isolated-catalog"),
           ctx["manifest_sha256"],ctx["published"],ctx["first"],today,today-DAY,ctx["published"]))
    with db.cursor() as cursor:
        cursor.executemany("""INSERT INTO w5.sys_scope_rule(store_id,sid,marketplace,parent_asin,child_asin,scope_version)
                            VALUES(%s,%s,'US',%s,%s,%s)""",
                            [(STORE,ctx["sid"],p,c,epoch) for p in focus.PARENTS for c in focus.members(p)])
    return ctx


def clock_drill(src,db,scope,ctx):
    start=ctx["published"]
    before=audit_marker(db,ctx)
    transfer(src,db,"lx_source.sp_log_rejection",
             "store_id=%s AND report_day=%s AND provider_code=102 AND recorded_at<%s",
             (STORE,ctx["last"],bounds(ctx["last"])[1]))
    require(audit_marker(db,ctx)==before and _rejections(db,ctx,scope[2])["count"]==0,
            "old_clock_moved")
    fence=db.execute("SELECT max(recorded_at) FROM lx_source.sp_log_rejection").fetchone()[0]
    require(fence and capture_clock(ctx,fence,start)==fence,"missing_live_rejections")
    db.execute("UPDATE w5.publish_manifest SET ad_cutoff=%s WHERE head",(fence,))
    ad=advertising(db,ctx)
    current=audit_marker(db,ad)
    visible=_rejections(db,ad,scope[2])["count"]
    require(current!=before and visible>0 and ctx["published"]==start==ad["product_published"]
            and ad["published"]==fence,"ad_clock_not_independent")
    require(current==audit_marker(db,dict(ad,published=fence+timedelta(seconds=1))),"empty_tick_changed")
    require(capture_clock(ctx,start,fence) is None and
            capture_clock(ctx,bounds(ctx["last"])[1],fence) is None,"backward_cutoff")
    try:
        advertising(db,dict(ctx,release_id=ctx["release_id"]+1))
    except InvalidEvidence:
        pass
    else:
        raise RuntimeError("wrong source version visible")
    return dict(visible_rejections=visible,unchanged_product=True,wrong_version_blocked=True,
                unchanged_tick=True,midnight_held=True,backward_cutoff_held=True)


def readback(db,ctx,catalog,epoch):
    roster=tuple((p,a) for p in focus.PARENTS for a in focus.members(p))
    full=Access(None,frozenset({"ads:read"}),1,"ALL_PILOT",focus.PARENTS,True,roster,epoch)
    subset=frozenset({min(focus.PARENTS)})
    limited=Access(None,full.permissions,1,"CUSTOM_ASIN",subset,False,
                   tuple((p,a) for p,a in roster if p in subset),epoch)
    dsn=f"host={db.info.host} port=58917 dbname=test_catalog user=ruiyi_web_reader"
    with connect(dsn) as web,web.transaction():
        web.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        set_scope(web,full)
        web.execute("SELECT set_config('w5.release','1500000001',true)")
        context=dict(ctx,catalog_id=catalog,ad_cutoff=ctx["published"])
        November=reference(web,context,full,full.parents,FIRST,LAST,{})
        day=reference(web,context,full,full.parents,ROLLED,ROLLED,{})
        require(not web.execute("""SELECT has_table_privilege(current_user,'w5.ad_history_seal','SELECT')""")
                .fetchone()[0],"private evidence leaked")
        set_scope(web,limited)
        require(not web.execute("SELECT 1 FROM w5.ad_history_portfolio LIMIT 1").fetchone(),"portfolio leak")
        require(not web.execute("SELECT FROM w5.ad_history_daily WHERE NOT (parents <@ %s::text[]) LIMIT 1",
                                (list(subset),)).fetchone(),"mixed group leak")
        set_scope(web,full)
        web.execute("SELECT set_config('w5.release','1500000000',true)")
        require(not web.execute("SELECT 1 FROM w5.ad_history_bound LIMIT 1").fetchone(),"stale catalog leak")
    return November,day


def run(root,db,src):
    from cluster import BASE_SQL
    require(db.info.dbname=="test_catalog" and db.autocommit and db.info.port==58917
            and Path(db.info.host).resolve(strict=True)==root/"socket"
            and db.execute("SELECT current_user,inet_server_addr() IS NULL,current_setting('listen_addresses')")
               .fetchone()==("ruiyi",True,""),"disposable_catalog_only")
    require(src.info.dbname=="ruiyi" and src.info.port==5432 and
            src.execute("SELECT current_user,current_setting('transaction_read_only'),inet_server_addr() IS NULL")
            .fetchone()==("ruiyi","on",True),"source_read_only_required")
    focus.require_private_roster()
    scope=bound(src)
    require(scope[0]==STORE,"invalid_scope")
    epoch,=src.execute("""SELECT scope_version FROM w5.publish_manifest
         WHERE head AND store_id=%s AND sid=%s AND marketplace='US' AND scope_id=%s""",
         (*scope[:2],focus.data_scope(scope[1]))).fetchone()
    pairs=src.execute("""SELECT parent_asin,child_asin FROM w5.sys_scope_rule
         WHERE store_id=%s AND sid=%s AND scope_version=%s AND marketplace='US' AND active""",
         (*scope[:2],epoch)).fetchall()
    require(len(pairs)==28 and set(pairs)=={(p,a) for p in focus.PARENTS for a in focus.members(p)},
            "invalid_scope_members")
    snapshots=src.execute("""SELECT DISTINCT ON(through_day) through_day,catalog_id,evidence::text
             FROM w5.ad_catalog_receipt WHERE store_id=%s AND sid=%s AND marketplace='US'
             AND scope_version=%s AND through_day IN (%s,%s) AND verified_at<=transaction_timestamp()
             ORDER BY through_day,verified_at DESC,catalog_id""",
             (*scope[:2],epoch,ROLLED+30*DAY,ROLLED+31*DAY)).fetchall()
    require(len(snapshots)==2,"historical_catalog_pair_required")
    books=[]
    for through,key,body in snapshots:
        book=verified(strict_loads(body),key,scope[1],epoch)
        require(book["through"]==str(through) and book["evidence"]["scope"]==
                signature(scope,focus.data_scope(scope[1]),book["mapping"]),"catalog_scope_changed")
        books.append(book)
    old,new=books
    with db.transaction():
        db.execute(BASE_SQL)
        for name in ("w5_schema.sql","w9_ads.sql","w9_history.sql"):
            db.execute((root/"pilot"/name).read_text("utf8"))
        db.execute(TABLES)
        ctx=seed(db,scope,epoch,snapshots[-1][0])
        empties=empty_days(src,db,scope)
        clock=clock_drill(src,db,scope,ctx)
        stage(db,old)
    with db.transaction():
        key=stage(db,new,restore_scope=scope)
        pin(db,STORE,scope[1],1500000001,key)
    counts="""SELECT (SELECT count(*) FROM w5.ad_history_seal),(SELECT count(*) FROM w5.ad_history_fact),
                     (SELECT count(*) FROM w5.ad_history_sp),(SELECT count(*) FROM w5.ad_catalog_receipt)"""
    initial=db.execute(counts).fetchone()
    with db.transaction():
        require(stage(db,new,restore_scope=scope)==key,"catalog_replay_changed")
    require(db.execute(counts).fetchone()==initial,"replay_added_history")
    month,day=readback(db,ctx,key,epoch)
    expected=sum(Decimal(r["spend"]) for r in old["portfolio_sp"] if r["day"]==str(ROLLED))
    require(day["coverage_days"]==1 and day["sp_spend"]==expected and
            month["coverage"]["sp"]==3 and month["coverage"]["sd"]==3+empties
            and month["coverage_days"]==3 and month["portfolio_spend"] is None,"historical_channel_difference")
    return dict(passed=True,restored_day=str(ROLLED),verified_empty_sd_days=empties,
                november_coverage=month["coverage"],november_sp=str(month["sp_spend"]),
                restored_day_sp=str(day["sp_spend"]),added_rows_on_repeat=0,
                rls=True,old_release_isolated=True,upstream_calls=0,ad_cutoff=clock)
