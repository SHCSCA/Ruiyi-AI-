"""Claim, admit and settle independently. The only provider call is outside the transactions."""
from contextlib import contextmanager

from m2_common import (STORE,PT,DAY,M,S,at,authorize,capacity_state,channel,change,day,digest,
                       log,now,one,quiet,rows)
from m2_queue import bound,claim,close,fresh,matching,settle_brief,spare
from m2_dingtalk import Result


@contextmanager
def session(pool):
    with pool.connection(timeout=3) as db,db.transaction():
        db.execute("SET LOCAL ROLE ruiyi_alert_sender")
        db.execute("SET LOCAL lock_timeout='2s'")
        db.execute("SET LOCAL statement_timeout='10s'")
        db.execute("SELECT set_config('alerting.store',%s,true)",(STORE,))
        yield db


def current(db,job):
    return one(db,"""SELECT * FROM alerting.notify_job WHERE store_id=%s AND id=%s
          AND lease=%s AND status=%s AND attempt=%s FOR UPDATE""",
          (STORE,job["id"],job["lease"],job["status"],job["attempt"]))


def cooldown(db,j,t):
    return db.execute("""SELECT 1 FROM alerting.notify_job WHERE store_id=%s AND target=%s
        AND series=%s AND id<>%s AND kind='p0' AND
        ((status IN ('dispatching','unknown','accepted','confirmed') AND updated_at>%s)
         OR (status='bundled' AND parent_job_id IN (SELECT id FROM alerting.notify_job WHERE store_id=%s
           AND status IN ('dispatching','unknown','accepted','confirmed') AND updated_at>%s))) LIMIT 1""",
        (STORE,j["target"],j["series"],j["id"],t-60*M,STORE,t-60*M)).fetchone()


def content(db,ch,j,t,data):
    kind=j["kind"]
    if kind=="test":
        return {}
    if kind=="brief":
        if not ch["brief_enabled"] or j["business_day"]!=day(t):
            return close(db,j,"cancelled","disabled",t)
        if not fresh(data,t) and t<at(day(t),"09:00"):
            change(db,j,"retry_wait","incomplete",t,due=min(t+5*M,at(day(t),"09:00")))
            return None
        data["complete"]=fresh(data,t)
        if data["complete"] and not any(data[k] for k in ("p0","p1","growth","sync")) and not ch["send_empty"]:
            return close(db,j,"suppressed","silent",t)
        db.execute("""UPDATE alerting.notify_brief SET summary_hash=%s,updated_at=%s
            WHERE store_id=%s AND job_id=%s""",(digest(data),t,STORE,j["id"]))
        return data
    if not ch["p0_enabled"]:
        return close(db,j,"cancelled","disabled",t)
    if kind=="p0":
        fact=matching(db,j,t)
        if not fact:
            return close(db,j,"cancelled","changed",t)
        if cooldown(db,j,t):
            return close(db,j,"suppressed","cooldown",t)
        return fact
    children=rows(db,"""SELECT * FROM alerting.notify_job WHERE store_id=%s AND parent_job_id=%s
        AND status='bundled' AND target=%s AND epoch=%s FOR UPDATE""",(STORE,j["id"],j["target"],ch["epoch"]))
    count=0
    for child in children:
        if child["expires_at"]>t and matching(db,child,t) and not cooldown(db,child,t):
            count+=1
        else:
            close(db,child,"cancelled","changed",t)
    if not count:
        return close(db,j,"cancelled","empty",t)
    return dict(count=count)


def reserve(db,ch,j,t):
    key=j["target"]
    db.execute("""INSERT INTO alerting.notify_day(store_id,target,bj_day)
          VALUES(%s,%s,%s) ON CONFLICT DO NOTHING""",(STORE,key,day(t)))
    stats=one(db,"""SELECT * FROM alerting.notify_day WHERE store_id=%s AND target=%s AND bj_day=%s
         FOR UPDATE""",(STORE,key,day(t)))
    brief=one(db,"""SELECT status FROM alerting.notify_brief WHERE store_id=%s AND target=%s AND bj_day=%s""",
              (STORE,key,day(t)))
    if stats["used"]>=spare(t,ch,brief,j["kind"]):
        db.execute("""UPDATE alerting.notify_day SET suppressed=suppressed+1 WHERE store_id=%s
                AND target=%s AND bj_day=%s""",(STORE,key,day(t)))
        return close(db,j,"suppressed","quota",t)
    test=j["kind"]=="test"
    if test:
        last=db.execute("""SELECT max(last_test) FROM alerting.notify_day WHERE store_id=%s
                 AND target=%s AND bj_day BETWEEN %s AND %s""",(STORE,key,day(t)-DAY,day(t))).fetchone()[0]
        if stats["tests"]>=2 or (last and last+10*M>t and not j["attempt"]):
            return close(db,j,"suppressed","test_limit",t)
    db.execute("""UPDATE alerting.notify_day SET used=used+1,tests=tests+%s,
             last_test=CASE WHEN %s THEN %s ELSE last_test END
             WHERE store_id=%s AND target=%s AND bj_day=%s""",
             (int(test),test,t,STORE,key,day(t)))
    return True


def admit(db,host,original,clock=None):
    ch=channel(db,True)
    j=current(db,original)
    t=clock or now(db)
    if not j or j["leased_until"]<=t:
        return None
    kind,key=j["kind"],j["target"]
    if (not bound(ch,host,t) or ch["epoch"]!=j["epoch"]
            or not host.allows(ch["mode"],key,kind,j["dedupe"])):
        return close(db,j,"cancelled","switch",t)
    if capacity_state(db)>=2:
        return close(db,j,"cancelled","capacity",t)
    if j["expires_at"]<=t:
        return close(db,j,"cancelled","expired",t)
    data=authorize(db,key)
    if not data:
        return close(db,j,"cancelled","identity",t)
    due=quiet(ch,data,t)
    if due>t:
        if kind=="test" or (kind=="brief" and due>at(day(t),"10:00")):
            return close(db,j,"suppressed","quiet",t)
        if kind=="p0" and not j["attempt"]:
            db.execute("UPDATE alerting.notify_job SET expires_at=%s WHERE store_id=%s AND id=%s",
                       (due+30*M,STORE,j["id"]))
            change(db,j,"deferred","quiet",t,due=due)
        elif due<j["expires_at"]:
            change(db,j,"retry_wait","quiet",t,due=due)
        else:
            close(db,j,"suppressed","quiet",t)
        return None
    fact=content(db,ch,j,t,data)
    if fact is None:
        return None
    if j["attempt"]>=3 or host.trial and j["attempt"]:
        return close(db,j,"failed","trial",t)
    if not reserve(db,ch,j,t):
        return None
    # A durable permit is committed before sending. Even loss of the commit response is ambiguous.
    job=one(db,"""UPDATE alerting.notify_job SET status='dispatching',reason='request',attempt=attempt+1,
        updated_at=%s,leased_until=%s WHERE store_id=%s AND id=%s AND lease=%s AND status='leased'
        RETURNING *""",(t,t+60*S,STORE,j["id"],j["lease"]))
    if not job:
        raise RuntimeError("admission conflict")
    log(db,job)
    return job,(ch["mode"],key,kind,ch["detail"],fact,j["dedupe"])


def finish(db,job,result,t,trial=False):
    j=current(db,job)
    if not j:
        return
    status,reason=result.status,result.reason
    if status=="retry_wait":
        retry=t+(30 if j["attempt"]==1 else 120)*S
        # Each POST consumes the shared test allowance too. Do not bypass its cooldown.
        if trial or j["kind"]=="test" or j["attempt"]>=3 or retry>=j["expires_at"]:
            return close(db,j,"failed",reason,t)
        change(db,j,status,reason,t,due=retry)
        return
    change(db,j,status,reason,t,receipt=result.receipt)
    settle_brief(db,j,status,t)


def step(pool,host,transport,*,clock=None,stage=lambda point:None,allowed=lambda:True):
    stage(1)
    with session(pool) as db:
        job=claim(db,clock or now(db))
    if not job:
        return False
    stage(2)
    with session(pool) as db:
        permit=admit(db,host,job,clock)
        stage(3)
    if not permit:
        return True
    job,args=permit
    stage(4)
    # Never resume dispatching after a crash. No open SQL transaction during HTTP.
    if not allowed():
        outcome=Result("failed","disabled")
    else:
        try:
            outcome=transport.deliver(*args)
        except Exception:
            outcome=Result("unknown","uncertain")
    stage(5)
    with session(pool) as db:
        finish(db,job,outcome,clock or now(db),host.trial)
        stage(6)
    stage(7)
    return True
