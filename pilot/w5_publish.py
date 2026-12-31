"""Owner-only, atomic promotion of verified child, parent, advertising and rank evidence."""
from contextlib import contextmanager
from datetime import timedelta
import time
from pathlib import Path
import shutil
import v6_focus as focus
from v6_context import current
from v6_deployment import STORE,PROJECTION_LIMIT_MIB,PROJECTION_RESERVE_MIB
from v6_lingxing_pg import bound
from v6_release import days,require
from v6_store import digest,canonical

HOME=Path(__file__).parent
DDL=("w5_schema.sql","w5_session.sql","w5_products.sql","w5_ads.sql","w5_ads_logs.sql",
     "w9_ads.sql","w9_history.sql","w12_term_proof.sql","w5_rank_query.sql",
     "m3_review_access.sql","m3_review_rollup.sql")
STORE_ID=STORE.upper()
DAY=timedelta(days=1)


def capacity(db):
    size=db.execute("SELECT pg_database_size(current_database())").fetchone()[0]
    require(size<PROJECTION_LIMIT_MIB*1048576 and
            shutil.disk_usage("/data").free>PROJECTION_RESERVE_MIB*1048576,"projection_capacity")
    return size


@contextmanager
def writer_turn(db):
    """Wait before taking the repeatable-read snapshot. No open transaction or upstream retry."""
    require(db.autocommit and not int(db.info.transaction_status),"active_publication_transaction")
    until=time.monotonic()+20
    while not db.execute("SELECT pg_try_advisory_lock(hashtextextended('ruiyi:w5-project',0))").fetchone()[0]:
        require(time.monotonic()<until,"another_projector")
        time.sleep(.15)
    try:
        yield
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended('ruiyi:w5-project',0))").fetchone()[0],
                    "publication_lock_lost")


def fixed(db):
    row=db.execute("""SELECT current_database(),current_user,current_setting('port'),
                current_setting('server_version_num')::int/10000,pg_is_in_recovery()""").fetchone()
    require(row==("ruiyi","ruiyi","5432",18,False),"owner_connection_required")
    focus.require_private_roster()
    require(focus.independent(),"pilot_required")
    db.execute("SET LOCAL statement_timeout='180s'")
    db.execute("SET LOCAL lock_timeout='2500ms'")
    require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('ruiyi:w5-project',0))").fetchone()[0],
            "another_projector")
    return capacity(db)


def initialize(db):
    """Only the existing owner may add tables. No business schema mutation."""
    if db.execute("""SELECT EXISTS(SELECT FROM pg_namespace WHERE nspname='w5'
                          AND nspowner<>current_user::regrole)""").fetchone()[0]:
        raise RuntimeError("unexpected schema")
    for file in DDL:
        db.execute((HOME/file).read_text("utf8"))
    store,sid,_=bound(db)
    require(store==STORE_ID,"wrong_store")
    db.execute("""INSERT INTO w5.preference_version(store_id) VALUES(%s) ON CONFLICT DO NOTHING""",(store,))
    if not db.execute("SELECT 1 FROM w5.sys_scope_rule WHERE store_id=%s LIMIT 1",(store,)).fetchone():
        with db.cursor() as c:
            c.executemany("""INSERT INTO w5.sys_scope_rule(store_id,sid,marketplace,parent_asin,child_asin)
                            VALUES (%s,%s,'US',%s,%s)""",
                          [(store,sid,p,a) for p in focus.PARENTS for a in focus.members(p)])


def _scope(db,ctx):
    rows=db.execute("""SELECT parent_asin,child_asin,scope_version FROM w5.sys_scope_rule
        WHERE store_id=%s AND sid=%s AND marketplace='US' AND active ORDER BY parent_asin,child_asin""",
        (ctx["store_id"],ctx["sid"])).fetchall()
    # This installation has no authority to promote any family outside the approved pilot.
    require(len({r[2] for r in rows})==1 and len(rows)==len(focus.CHILDREN)==28 and
            {(p,c) for p,c,_ in rows}=={(p,c) for p in focus.PARENTS for c in focus.members(p)}
            and len(focus.PARENTS)==4,"scope_registry_mismatch")
    ctx.update(scope_version=rows[0][2],marketplace="US",first=ctx["closed_through"]-364*DAY)
    require(all(d in ctx["batches"] for d in days(ctx["first"],ctx["last"])),"short_calendar")
    return digest(canonical(rows))


def _proofs(db,ctx):
    records=db.execute("""SELECT report_date,child_batch,source_sha256 FROM w4.parent_receipt
       WHERE store_id=%s AND sid=%s AND scope_id=%s AND report_date BETWEEN %s AND %s
       AND anchor_release<=%s AND verified_at<=transaction_timestamp()
       ORDER BY report_date""",(ctx["store_id"],ctx["sid"],ctx["scope_id"],ctx["first"],
                                ctx["last"],ctx["release_id"]))
    return {d:h for d,b,h in records if ctx["batches"].get(d)==b}


def _keywords(db,ctx,scope_hash):
    from w5_rank_project import watermark
    slot,marker=watermark(db,ctx)
    return slot,digest(canonical(["w5-rank/1",scope_hash,marker]))


def capture_clock(ctx,fence,previous):
    """Do not republish yesterday using today's clock or move a confirmed cutoff backwards."""
    from v6_metrics import PT
    if fence.astimezone(PT).date()!=ctx["last"] or fence<ctx["published"]:
        return None
    if previous is not None and fence<previous:
        return None
    return fence


def audit_marker(db,ctx):
    """Only immutable input changes advance the current-day mapping. Wall time is not an input."""
    from lx_collect_routes import PATHS
    args=dict(store=ctx["store_id"],sid=ctx["sid"],cut=ctx["published"],paths=list(PATHS.values()),
              first=ctx["first"],last=ctx["last"])
    counts=db.execute("""SELECT count(*),max(verified_at)::text FROM v6.sys_batch
        WHERE store_id=%(store)s AND sid=%(sid)s AND endpoint=ANY(%(paths)s::text[])
          AND first_day<=%(last)s AND last_day>=%(first)s
          AND received_at<=%(cut)s AND verified_at<=%(cut)s""",args).fetchone()
    rejected=db.execute("""SELECT count(*),max(recorded_at)::text FROM lx_source.sp_log_rejection
        WHERE store_id=%(store)s AND provider_code=102 AND report_day BETWEEN %(first)s AND %(last)s
          AND rejected_at<=%(cut)s AND recorded_at<=%(cut)s""",args).fetchone()
    held=None
    if db.execute("SELECT to_regclass('lx_source.report_recovery_attempt') IS NOT NULL").fetchone()==(True,):
        held=db.execute("""SELECT count(*),max(attempted_at)::text FROM lx_source.report_recovery_attempt
            WHERE store_id=%(store)s AND sid=%(sid)s AND feed IN ('brand','sp') AND state='held'
              AND report_day<=%(last)s AND attempted_at<=%(cut)s""",args).fetchone()
    return digest(canonical(["audit/1",counts,rejected,held]))


def maps(db,ctx):
    import w5_ads_project
    scope_hash=_scope(db,ctx)
    proof=_proofs(db,ctx)
    slot,rank_key=_keywords(db,ctx,scope_hash)
    dates=list(days(ctx["first"],ctx["last"]))
    product={d:digest(canonical(["w5-products/1",scope_hash,str(d),ctx["batches"][d],proof.get(d)])) for d in dates}
    ad_ctx=dict(ctx,product_published=ctx["published"],published=ctx.get("ad_cutoff",ctx["published"]))
    ads=w5_ads_project.fingerprints(db,ad_ctx)
    ctx["ad_catalog_id"]=ad_ctx["ad_catalog_id"]
    require(set(ads)==set(product),"ad_days_missing")
    if ctx.get("ad_cutoff"):
        ads[ctx["last"]]=digest(canonical([ads[ctx["last"]],audit_marker(db,ad_ctx)]))
    ad_days={d:digest(canonical([scope_hash,ads[d]])) for d in dates}
    mapping={"product":product,"parent":{d:proof.get(d,"absent") for d in dates},
             "ads":ad_days,"xiyou":{d:rank_key for d in dates}}
    signature=digest(canonical([ctx["release_id"],ctx["manifest_sha256"],scope_hash,
        [[domain,str(d),batch] for domain,values in mapping.items() for d,batch in values.items()]]))
    ctx.update(publish_days=product,ad_days=ad_days,rank_cutoff=slot,rank_key=rank_key)
    return signature,mapping


def _stage(db,ctx,signature,mapping,prior):
    previous=prior[0] if prior else 1500000000
    from w11_slot import enabled,public_id
    head=(public_id(db,ctx["store_id"],previous) if enabled() and prior else previous)+1
    require(head<2000000000,"publication_limit")
    ctx["publish_id"]=head
    store,sid=ctx["store_id"],ctx["sid"]
    db.execute("""INSERT INTO w5.publish_manifest
        (store_id,sid,marketplace,release_id,source_release_id,scope_id,scope_version,
         manifest_sha256,product_digest,ad_cutoff,rank_cutoff,first_day,last_day,
         closed_through,published_at,head,data_version)
        VALUES (%s,%s,'US',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s)""",
        (store,sid,head,ctx["release_id"],ctx["scope_id"],ctx["scope_version"],signature,
         ctx["manifest_sha256"],ctx.get("ad_cutoff",ctx["published"]),ctx["rank_cutoff"],ctx["first"],ctx["last"],
         ctx["closed_through"],ctx["published"],head))
    entries=[(k,d,b,ctx["batches"][d] if k=="product" else None)
             for k,values in mapping.items() for d,b in values.items()]
    cols=list(map(list,zip(*entries)))
    count=db.execute("""INSERT INTO w5.publish_day(store_id,sid,marketplace,release_id,domain,pacific_date,
                 batch_id,source_batch,data_version)
        SELECT %s,%s,'US',%s,n.domain,n.day,n.batch,n.src,
          CASE WHEN o.batch_id=n.batch THEN o.data_version ELSE %s END
        FROM unnest(%s::text[],%s::date[],%s::text[],%s::text[]) n(domain,day,batch,src)
        LEFT JOIN w5.publish_day o ON o.store_id=%s AND o.release_id=%s
                AND o.domain=n.domain AND o.pacific_date=n.day""",(store,sid,head,head,*cols,store,previous)).rowcount
    require(count==len(entries),"incomplete_batch_map")


def publish(db,*,install=False,before_publish=None):
    """Called after a committed source publication. The previous approved head remains live until commit."""
    import w5_product_project,w5_ads_project,w5_rank_project
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        start=fixed(db)
        if install:
            initialize(db)
        if before_publish is not None:
            require(not install,"invalid_intraday_mode")
            before_publish(db)
        ctx=current(db,STORE_ID)
        require(ctx["release_kind"]=="focus" and ctx["stage"]=="preview","wrong_lane")
        prior=db.execute("""SELECT release_id,manifest_sha256,ad_cutoff FROM w5.publish_manifest
                          WHERE store_id=%s AND head FOR UPDATE""",(STORE_ID,)).fetchone()
        if before_publish is None:
            from w11_slot import enabled
            if enabled():
                fence=db.execute("SELECT transaction_timestamp()").fetchone()[0]
                cutoff=capture_clock(ctx,fence,prior[2] if prior else None)
                if not cutoff:
                    require(prior is not None,"awaiting_daily_close")
                    return dict(unchanged=True,release_id=prior[0],pending="awaiting_daily_close")
                ctx["ad_cutoff"]=cutoff
            signature,mapping=maps(db,ctx)
        else:
            import w10_projection
            signature,mapping=w10_projection.maps(db,ctx,prior)
        if prior and prior[1]==signature:
            if install:
                from m3_review_publish import project as review
                review(db,prior[0])
            return dict(unchanged=True,release_id=prior[0])
        _stage(db,ctx,signature,mapping,prior)
        product=(w5_product_project.project(db,ctx) if before_publish is None else w10_projection.project(db,ctx))
        capacity(db)
        ad_ctx=dict(ctx,product_published=ctx["published"],published=ctx.get("ad_cutoff",ctx["published"]),
                    review_negative_times={})
        if before_publish is None:
            advertising=w5_ads_project.project(db,ad_ctx)
        else:
            from w12_term_proof import inherit
            inherit(db,ctx,prior[0])
            advertising=dict(reused=True)
        rank=w5_rank_project.project(db,ctx) if before_publish is None else dict(reused=True)
        # Both the ordinary and product-only paths pin the new physical release.
        from m3_review_publish import project as review
        review(db,ctx["publish_id"],negative_times=ad_ctx["review_negative_times"])
        end=capacity(db)
        if prior:
            require(db.execute("""UPDATE w5.publish_manifest SET head=false WHERE store_id=%s
                AND release_id=%s AND head""",(STORE_ID,prior[0])).rowcount==1,"publish_conflict")
        require(db.execute("""UPDATE w5.publish_manifest SET head=true WHERE store_id=%s
            AND release_id=%s AND NOT head""",(STORE_ID,ctx["publish_id"])).rowcount==1,"not_promoted")
        return dict(release_id=ctx["publish_id"],source_release_id=ctx["release_id"],
               before_bytes=start,after_bytes=end,change_bytes=end-start,first=str(ctx["first"]),
               last=str(ctx["last"]),scope_version=ctx["scope_version"],days=len(ctx["publish_days"]),
               product=product,ads=advertising,keywords=rank,manifest=signature)
