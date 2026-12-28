"""One-time, owner-run recovery of an unpublished SD batch with an empty-sample blocker.

No network access. Never rewrite a released verdict, replace a raw page,
or use a quarantined receipt as a template for a new request.
"""
from types import SimpleNamespace

from lx_contract import V3_VERSION
from lx_collect_routes import Job
import v6_ad_backfill as backfill
from v6_ad_field_census import capture
from v6_deployment import DATABASE,STORE
from v6_lingxing_pg import bound
from v6_metrics import VERSION
from v6_release import require
from v6_sd_original import MARK,PATH
import v6_schedule as live
from v6_store import canonical,digest,inspect_batch,verify_pages


def _check(ok):
    require(ok,"sd_review_rejected")


def review(db,day,*,apply=False):
    """All metadata, page proofs, census and queue state move in one transaction."""
    _check(db.autocommit and db.info.dbname==DATABASE and type(apply) is bool)
    with db.transaction(force_rollback=not apply):
        db.execute("SET LOCAL lock_timeout='2s'")
        db.execute("SET LOCAL statement_timeout='45s'")
        store,sid,profile=bound(db)
        _check(store.lower()==STORE and db.execute("""SELECT current_user=session_user
               AND current_user=pg_get_userbyid(relowner) FROM pg_class WHERE oid='v6.sys_batch'::regclass""").fetchone()==(True,))
        if apply:
            _check(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                              ("v6:preview-daemon:"+store,)).fetchone()==(True,))
        db.execute("LOCK TABLE v6.focus_manifest, v6.sys_release IN SHARE MODE NOWAIT")
        ctx=dict(stage="preview",store_id=store,sid=sid)
        job=Job(21,sid,str(day),profile)
        task=backfill.task(ctx,job)
        live._authorize(db,ctx,profile)
        staged=db.execute("""SELECT q.run_id::text,q.page_no,q.next_offset,q.expected_rows
           FROM v6.sys_capture_checkpoint q JOIN v6.sys_capture_fence f
           USING(store_id,endpoint,scope_id,report_date,task_key,slot)
           WHERE q.store_id=%s AND q.endpoint=%s AND q.scope_id=%s AND q.task_key=%s
             AND q.phase='manual' AND q.report_date=%s AND q.status='failed' AND q.last_error='validation'
             AND q.last_batch IS NULL AND q.lease_id IS NULL AND q.lease_until IS NULL FOR UPDATE OF q,f""",
           (store,PATH,task.scope_id,task.task_key,day)).fetchall()
        _check(len(staged)==1)
        run,count,offset,total=staged[0]
        _check(count>0 and total==offset>0)
        saved=SimpleNamespace(store_id=store,task_key=task.task_key,phase="manual",
            run_id=run,page=count,total=total,offset=offset,slot=task.slot)
        pages=backfill._receive(db,ctx,saved,job,live.Policy(profile,(21,),hourly=()))
        scope,first,last,rows,status,checks=inspect_batch(pages,sid,version=V3_VERSION)
        _check(first==last==day and rows==total and status=="captured"
               and checks.get("sd_schema")==MARK and not checks["blocking"])
        version=VERSION+"+"+V3_VERSION
        scope_id=digest(canonical(scope))
        _check(scope_id==live._scope(job))
        bid=digest(canonical([store,PATH,scope_id,version,[
            [p.meta["request"],p.observed.isoformat(),p.meta["sha256"],p.meta["total"],p.meta["capture_state"]]
            for p in pages]]))
        record=db.execute("""SELECT b.issues,b.verified_at FROM v6.sys_batch b
            WHERE b.batch_id=%s AND b.scope_id=%s AND b.store_id=%s AND b.sid=%s
              AND b.endpoint=%s AND b.first_day=%s AND b.last_day=b.first_day AND b.contract_version=%s
              AND b.state='quarantine' AND b.source_kind='response' AND b.currency='USD'
              AND b.expected_rows=b.received_rows AND b.received_rows=%s AND b.page_count=%s
              AND b.received_at=%s AND b.received_at<=b.verified_at
              AND NOT EXISTS(SELECT FROM v6.focus_manifest WHERE store_id=b.store_id AND published_at>=b.received_at)
              AND NOT EXISTS(SELECT FROM v6.sys_release WHERE store_id=b.store_id AND published_at>=b.received_at)
              AND NOT EXISTS(SELECT FROM v6.sys_batch z WHERE z.batch_id<>b.batch_id AND z.scope_id=b.scope_id
               AND z.store_id=b.store_id AND z.first_day=b.first_day AND z.endpoint=b.endpoint)
            FOR UPDATE OF b""",(bid,scope_id,store,sid,PATH,day,version,total,count,pages[-1].observed)).fetchall()
        _check(len(record)==1 and record[0][0].get("blocking")==["no_observed_contract:"])
        verify_pages(db,bid,pages)
        checks["prior_review"]=dict(state="quarantine",issues=record[0][0],at=record[0][1].isoformat())
        capture(db,store,sid,PATH,bid,pages,total)
        changed=db.execute("""UPDATE v6.sys_batch SET state='captured',issues=%s::jsonb,verified_at=clock_timestamp()
                 WHERE batch_id=%s AND state='quarantine' RETURNING received_rows""",(canonical(checks),bid)).fetchall()
        _check(changed==[(total,)])
        result=backfill._coverage(db,ctx,{scope_id:job},day,day,live._now(db),expected=bid)
        _check(result=={(day,scope_id):"captured"})
        live._cleanup(db,saved,bid,count)
        _check(db.execute("""UPDATE v6.sys_capture_checkpoint SET status='captured',last_batch=%s,last_error=NULL,
            updated_at=clock_timestamp(),completed_at=clock_timestamp() WHERE store_id=%s AND task_key=%s
            AND run_id=%s AND status='failed' AND last_error='validation' AND lease_id IS NULL""",
            (bid,store,task.task_key,run)).rowcount==1)
        live._authorize(db,ctx,profile)
        verify_pages(db,bid,pages)
        return dict(applied=apply,date=str(day),state="captured",validated_rows=total,pages=count,
                    schema=MARK,requests=0)
