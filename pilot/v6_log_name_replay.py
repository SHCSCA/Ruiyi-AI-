"""Offline review of the seven complete #1 receipts from Nov 30 to Dec 6.

Only the display names of an otherwise identical event can differ. The old
observations and new originals remain byte-exact and separate. No network.
"""
from collections import Counter,defaultdict
from datetime import datetime,timezone
from types import SimpleNamespace
import hmac,json,sys
import v6_log_legacy_review as source
from v6_log_legacy_review import FIRST,LAST,span,queue,fill,live,gaps,canonical,digest,require,InvalidEvidence


def identity(row,role):
    if (role not in ("campaigns","negativeKeywords") or row.get("operate_type")!=role or
            not isinstance(row.get("campaign_name"),str) or not row["campaign_name"].strip() or
            not all(str(row.get(k,"")).isdigit() and int(row[k])>0 for k in ("campaign_id","profile_id","object_id"))):
        return None
    record=dict(row)
    name=record.pop("campaign_name")
    if role=="campaigns":
        if record.get("object_id")!=record["campaign_id"] or record.get("object_name")!=name:
            return None
        record.pop("object_name")
    return digest(canonical(record))


def compare(proof,saved):
    require(set(saved)==set(span.ROLES),"incomplete_log_set")
    observed=defaultdict(Counter)
    normalized=defaultdict(list)
    for role,(job,_,pages) in saved.items():
        require(job.operate_type==role and (job.first,job.last)==(FIRST,LAST),"invalid_log_job")
        for page in pages:
            for row in page.data:
                key,h=source._key(job,row,page.observed)
                observed[key][h]+=1
                if role in ("campaigns","negativeKeywords"):
                    sig=identity(row,role)
                    if sig:
                        normalized[(key,sig)].append(h)
    diffs=Counter()
    pairs=[]
    for key,counts in proof.events.items():
        remaining=observed[key]-counts
        for old,n in (counts-observed[key]).items():
            role=key[1]
            record=proof.labels.get(old)
            sig=identity(record,role) if record else None
            options=normalized[(key,sig)]
            require(n==1 and sig and len(options)==1 and remaining[options[0]]==1,"unconfirmed_name_revision")
            remaining[options[0]]-=1
            diffs[role]+=1
            pairs.append([old,options[0]])
    require(diffs==Counter(campaigns=20,negativeKeywords=3),"unexpected_name_changes")
    return digest(canonical(sorted(pairs)))


class Offline(source.ReviewLane):
    def __init__(self,db,ctx,req):
        fill.Lane.__init__(self,db,ctx,req.policy,dict(grant=None),fill.Budget(req))
        self.saved={}
        self.pin=None

    def verify_saved(self,proof):
        require(self.pin and self.pin==compare(proof,self.saved),"label_witness_changed")


def execute(pin=None):
    require(pin is None or type(pin) is str and queue.HASH.fullmatch(pin),"invalid_history_pin")
    with gaps.connection() as (db,scope):
        ctx,profile=gaps._session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        req=gaps.request(ctx,profile,live._now(db),FIRST,LAST,seconds=120)
        if pin:live._lock(db,ctx)
        proof,items,plan=source._plan(db,ctx,req)
        require(len(items)==7 and all(i.state=="resume" for i in items),"no_network_recovery")
        lane=Offline(db,ctx,req)
        audit=[]
        with db.transaction():
            if not pin:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            else:
                db.execute("SET LOCAL lock_timeout='1s'")
                db.execute("SET LOCAL statement_timeout='25s'")
                db.execute("""SELECT set_config('transaction_timeout','120s',true)
                     WHERE current_setting('transaction_timeout',true) IS NOT NULL""")
                require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                                   (source.PUBLISH_LOCK,)).fetchone()==(True,),"focus_publisher_busy")
            for item in items:
                t=item.key
                row=db.execute("""SELECT q.run_id::text,q.page_no,q.next_offset,q.expected_rows
                     FROM v6.sys_capture_checkpoint q JOIN v6.sys_capture_fence f
                     USING(store_id,endpoint,scope_id,report_date,slot,task_key)
                     WHERE q.store_id=%s AND q.task_key=%s AND q.phase='manual' AND q.status='retry'
                       AND q.last_error='incomplete' AND q.last_batch IS NULL AND q.page_no>0
                       AND q.next_offset=q.expected_rows AND q.lease_id IS NULL AND q.lease_until IS NULL
                       AND q.not_before<=clock_timestamp()"""+(" FOR UPDATE OF q,f NOWAIT" if pin else ""),
                     (t.store_id,t.task_key)).fetchone()
                require(row,"not_staged")
                run,n,offset,total=row
                lease=SimpleNamespace(**vars(t),task_key=t.task_key,run_id=run,page=n,offset=offset,total=total)
                if pin:
                    lease=queue.claim(db,"sp-label-offline",store_id=t.store_id,endpoint=t.endpoint,
                                      scope_id=t.scope_id,task_key=t.task_key,phase=t.phase,lease_seconds=live.LEASE_SECONDS)
                    require(lease and (lease.run_id,lease.page,lease.offset,lease.total)==row,"lease_changed")
                pages=lane.receive(db,ctx,lease,item.job,req.policy)
                require(n==len(pages) and sum(len(p.data) for p in pages)==total,"page_count_mismatch")
                lane.saved[item.job.operate_type]=(item.job,lease,pages)
                audit.append([t.task_key,run,[p.meta["sha256"] for p in pages]])
            lane.pin=compare(proof,lane.saved)
            stamp=digest(canonical(["names-only/1",ctx["release_id"],plan["plan_sha256"],audit,lane.pin]))
            result=dict(status="planned",plan_sha256=stamp,old=6824,partial=200,display_changes=23,requests=0,
                        rows=sum(s[1].total for s in lane.saved.values()),roles=len(lane.saved))
            if pin is not None:
                require(hmac.compare_digest(stamp,pin),"replan_required")
                receipt=lane.finalize(proof)
                require(set(receipt)==set(span.ROLES) and not lane.stop.used,"wrong_offline_result")
                result.update(status="restored",days=7)
            return result
