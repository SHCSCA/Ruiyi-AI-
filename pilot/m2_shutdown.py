"""Transactional generation fence. No remote operations; retain every attempt."""
from m2_common import STORE, OPEN, channel, now


def cancel(db, stamp, through, *, drain=False):
    def close_states(states,status,reason):
        return db.execute("""WITH changed AS (
              UPDATE alerting.notify_job SET status=%s,reason=%s,lease=NULL,leased_until=NULL,updated_at=%s
              WHERE store_id=%s AND epoch<=%s AND status=ANY(%s::text[])
              AND (status<>'bundled' OR parent_job_id IN (
                SELECT id FROM alerting.notify_job WHERE status IN ('queued','leased','deferred','retry_wait')))
              RETURNING store_id,id,attempt)
            INSERT INTO alerting.notify_event(store_id,job_id,attempt,status,reason,at)
            SELECT store_id,id,attempt,%s,%s,%s FROM changed""",
            (status,reason,stamp,STORE,through,list(states),status,reason,stamp)).rowcount
    cancelled=close_states(OPEN,"cancelled","switch")
    uncertain=close_states(("dispatching",),"unknown","lost") if drain else 0
    if drain:
        db.execute("""UPDATE alerting.notify_brief SET status='cancelled',updated_at=%s
           WHERE store_id=%s AND epoch<=%s AND status IN ('waiting','queued')""",(stamp,STORE,through))
    return cancelled,uncertain


def stop(db):
    db.execute("SELECT set_config('alerting.store',%s,true)",(STORE,))
    ch=channel(db,True)
    stamp=now(db)
    changed=ch["mode"]!="OFF"
    epoch=ch["epoch"]+int(changed)
    db.execute("""UPDATE alerting.notify_channel SET mode='OFF',enabled_at=NULL,
        host_ready=false,heartbeat=NULL,epoch=%s,revision=revision+%s WHERE store_id=%s""",
        (epoch,int(changed),STORE))
    n,u=cancel(db,stamp,ch["epoch"],drain=True)
    return dict(mode="OFF",epoch=epoch,cancelled=n,unknown=u)
