"""Admit the verified SP fall-back archive without choosing a UTC offset.

Only the previously failed two-run campaign window is eligible. All six
other object classes must already be present. No provider call, historical
release update or transaction outside the test warehouse is possible here.
"""
from collections import Counter
import hmac

import v6_ad_backfill as backfill
import v6_ad_facts as facts
import v6_ad_routes as ads
from v6_fold_selection import REASON,scoped
from v6_focus_release import LOCK as PUBLISH_LOCK
import v6_focus_log_gaps as gaps
import v6_log_fold_archive as reviewed
import v6_log_fold_store as wall
import v6_log_span as span
import v6_log_span_replay as replay
import v6_queue as queue
import v6_schedule as live
from v6_operation_fragments import _read_batch
from v6_release import days,require
from v6_store import canonical,digest,ingest
from lx_contract import V3_VERSION

FIRST,LAST=reviewed.FIRST,reviewed.LAST
DATES=days(FIRST,LAST)
ROLE="campaigns"


def _siblings(db,ctx,profile):
    selected=ads.select_batches(db,dict(ctx,published=live._now(db)),FIRST,LAST,profile,[ads.LOG])
    linked={}
    for job in span.jobs(ctx["sid"],profile,FIRST,LAST):
        task=span.task(ctx,job)
        if job.operate_type==ROLE:
            require(all(selected[d,ads.LOG,ROLE]==ads.Batch(d,ads.LOG,ROLE) for d in DATES),
                    "occupied_target_role")
            continue
        status=queue.status(db,task.store_id,task.task_key)
        require(status and status["status"]=="captured" and status["batch_id"] and not status["reason"],
                "unverified_campaign_sibling")
        bid=status["batch_id"]
        for d in DATES:
            r=selected[d,ads.LOG,job.operate_type]
            require(r.batch_id==bid and r.source=="response" and r.scope_id==live._scope(job)
                    and r.contract_version==gaps.V3 and not r.reason and r.state in ads.OK,
                    "unverified_campaign_sibling")
        linked[job.operate_type]=bid
    require(len(set(linked.values()))==len(linked)==6,"unverified_campaign_sibling")
    return linked


def _proof(db,ctx,profile,req,*,lock):
    req.policy.guard(db)
    siblings=_siblings(db,ctx,profile)
    archive=reviewed.verify_archive(db,ctx,profile,req.policy,lock=lock)
    pin=digest(canonical(["sp-clock-replay/1",ctx["scope_id"],ctx["release_id"],siblings,archive.pin]))
    return archive,siblings,pin


def _claim(db,archive):
    t=archive.task
    require(db.execute(replay._REOPEN,(t.store_id,t.task_key,archive.run,2,8,7719,7719,
                                        archive.updated)).rowcount==1,"replay_lease_changed")
    lease=queue.claim(db,"sp-clock-offline",store_id=t.store_id,endpoint=t.endpoint,
                    scope_id=t.scope_id,phase=t.phase,task_key=t.task_key,lease_seconds=live.LEASE_SECONDS)
    require(lease and lease.run_id==archive.run and lease.attempt==3 and
            (lease.page,lease.offset,lease.total)==(8,7719,7719),"replay_lease_changed")
    return lease


def _verify_partition(db,ctx,profile,archive,batch,held):
    """A multiset over page/row, never over identical JSON or individual fields."""
    require(len(held)==6 and all(d==LAST for d,cid in held.values()),"invalid_clock_partition")
    expected={}
    job=next(j for j in span.jobs(ctx["sid"],profile,FIRST,LAST) if j.operate_type==ROLE)
    for p,page in enumerate(archive.pages,1):
        for i,raw in enumerate(page.data,1):
            d,flag=wall.fold.inspect_row(job,raw,page.observed)
            require(flag==((p,i) in held) and (not flag or held[p,i]==(d,str(raw["campaign_id"]))),
                    "invalid_clock_partition")
            if not flag:
                expected[p,i]=d
    rows=db.execute("""SELECT DISTINCT split_part(event_id,':',2)::integer,split_part(event_id,':',3)::integer,
                       event_date_pst FROM v6.dwd_ad_operation_timeline
          WHERE store_id=%s AND sid=%s AND profile_id=%s AND batch_id=%s AND ad_type='SP'
            AND object_type='CAMPAIGN'""",(ctx["store_id"],ctx["sid"],profile,batch)).fetchall()
    require(len(rows)==len(expected)==7713 and all(expected.get((no,i))==d for no,i,d in rows),
            "invalid_clock_partition")
    return Counter(expected.values())


def _readback(db,ctx,profile,archive,siblings,batch,held):
    view=dict(ctx,published=live._now(db))
    refs=ads.select_batches(db,view,FIRST,LAST,profile,[ads.LOG])
    for d in DATES:
        for role,key in siblings.items():
            r=refs[d,ads.LOG,role]
            require(r.batch_id==key and not r.reason and r.state in ads.OK,"unverified_campaign_sibling")
        r=refs[d,ads.LOG,ROLE]
        require(r.batch_id==batch and r.contract_version==gaps.V3 and r.source=="response"
                and r.rows==7719 and r.first_received_at==archive.pages[0].observed
                and r.received_at==archive.pages[-1].observed and
                (r.state,r.reason)==(("unprojected",REASON) if d==LAST else ("captured",None)),
                "invalid_fold_selection")
    for cid in {cid for _,cid in held.values()}:
        require(scoped(db,refs,cid)[LAST,ads.LOG,ROLE].state=="unprojected","invalid_clock_partition")
    originals=Counter()
    for d,no,index,row in _read_batch(db,view,refs[FIRST,ads.LOG,ROLE],{day:day for day in DATES},profile):
        require(canonical(row)==canonical(archive.pages[no-1].data[index-1]),"invalid_span_original")
        originals[d]+=1
    projected=_verify_partition(db,ctx,profile,archive,batch,held)
    require(dict(originals)==reviewed._DAILY and
            projected+Counter(day for day,_ in held.values())==originals,"invalid_clock_partition")
    return dict(ordered=sum(projected.values()),wall_clock_only=len(held),
                daily={str(d):dict(source=originals[d],ordered=projected[d]) for d in DATES})

def execute(*,pin=None,trial=False):
    """Plan against the current head. Revalidate under locks before committing."""
    require(type(trial) is bool and (pin is None or type(pin) is str and queue.HASH.fullmatch(pin)),
            "invalid_history_pin")
    with gaps.connection() as (db,scope):
        ctx,profile=gaps._session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        now=live._now(db)
        # Use the existing bounded history slots, including the early slot
        # before the :06 hourly collector. check_slot rejects PT midnight.
        cutoff=5 if now.minute<5 else 20 if 12<=now.minute<20 else 59
        req=gaps.request(ctx,profile,now,FIRST,LAST,seconds=180,cutoff_minute=cutoff)
        current,items,report=backfill.plan(db,req)
        require(current["release_id"]==ctx["release_id"] and report["storage"]=="ready"
                and not report["unavailable_ids"] and not report["unapproved_variants"]
                and report["total_scopes"]==len(items)==49 and
                all(i.state=="missing" if i.job.operate_type==ROLE else i.state in backfill.DONE
                    for i in items),"replay_scope_changed")
        base=dict(release=ctx["release_id"],requests=0,publication=False)
        if pin is None:
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                archive,_,token=_proof(db,ctx,profile,req,lock=False)
                return dict(base,status="planned",pin=token,source=archive.summary)
        with db.transaction(force_rollback=trial):
            db.execute("SET LOCAL lock_timeout='1s'")
            db.execute("SET LOCAL statement_timeout='60s'")
            db.execute("SELECT set_config('transaction_timeout','180s',true)")
            gaps.check_slot(req,live._now(db),1)
            for name in ("v6:preview-daemon:"+ctx["store_id"],PUBLISH_LOCK):
                require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                                   (name,)).fetchone()==(True,),"replay_busy")
            archive,siblings,token=_proof(db,ctx,profile,req,lock=True)
            require(hmac.compare_digest(pin,token),"replan_required")
            lease=_claim(db,archive)
            job,expected=wall._identity(archive)
            span._allowed(db,ctx,lease,job)
            require(db.execute("SELECT NOT EXISTS(SELECT FROM v6.sp_log_wall_clock)").fetchone()==(True,),
                    "occupied_target_role")
            info=ingest(db,scope[0],scope[1],archive.pages,version=V3_VERSION)
            require(info["batch"]==expected and info["state"]=="captured"
                    and info["endpoint"]==ads.LOG and info["rows"]==7719 and not info["replayed"],
                    "wrong_fold_batch")
            held=wall.store(db,expected,archive)
            result=facts.project(db,expected)
            require(result["status"]=="projected" and result["source_rows"]==7719 and
                    result.get("wall_clock_rows")==6 and result["projected_rows"]>=7713,
                    "invalid_span_projection")
            checked=_readback(db,ctx,profile,archive,siblings,expected,held)
            live._cleanup(db,lease,expected,len(archive.pages))
            queue._update(db,lease,"""status='captured',last_batch=%s,last_error=NULL,
                         completed_at=clock_timestamp(),lease_id=NULL,lease_until=NULL""",(expected,))
            record=queue.status(db,scope[0],archive.task.task_key)
            require(record["status"]=="captured" and record["batch_id"]==expected
                    and not record["reason"] and record["attempt"]==3
                    and record["page"]==8 and record["offset"]==record["total"]==7719
                    and db.execute("""SELECT count(*) FROM v6.sys_capture_request
                        WHERE store_id=%s AND task_key=%s AND endpoint=%s""",
                        (scope[0],lease.task_key,ads.LOG)).fetchone()==(15,)
                    and db.execute("""SELECT count(*),count(*) FILTER(WHERE run_id=%s)
                        FROM v6.sys_product_inflight WHERE store_id=%s AND task_key=%s""",
                        (archive.run,scope[0],lease.task_key)).fetchone()==(6,0),"replay_readback_mismatch")
            req.policy.guard(db)
            live._authorize(db,ctx,profile)
            require(backfill.v6_context.current(db)==ctx,"replay_scope_changed")
            return dict(base,status="rolled_back" if trial else "restored",**checked)
