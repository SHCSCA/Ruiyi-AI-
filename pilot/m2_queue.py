"""Bounded sender-only planning and local queue transitions."""
from datetime import datetime,timedelta
from uuid import uuid4
from psycopg.types.json import Jsonb

from m2_common import (STORE,PT,DAY,M,S,READY,active,at,authorize,capacity_state,channel,change,
                       day,digest,document,enqueue,log,one,quiet,rows)
from m2_shutdown import stop

MORNING="08:30"


def heartbeat(db,host,t):
    ch=channel(db,True)
    changed=host.version!=ch["host_version"] or host.mode!=ch["host_mode"]
    if changed and (ch["host_version"] or ch["mode"]!="OFF"):
        if ch["mode"]=="OFF":
            db.execute("UPDATE alerting.notify_channel SET revision=revision+1,epoch=epoch+1 WHERE store_id=%s",
                       (STORE,))
        else:
            stop(db)
    state=capacity_state(db)
    db.execute("""UPDATE alerting.notify_channel SET host_mode=%s,heartbeat=%s,host_ready=%s,
        host_targets=%s,self_actor=%s,host_version=%s,capacity_state=%s WHERE store_id=%s""",
        (host.mode,t,bool(host.targets),Jsonb(host.targets),host.actor,host.version,state,STORE))
    return state


def bound(ch,host,t):
    return active(ch,t) and host.mode==ch["mode"] and host.version==ch["host_version"] and (
        host.targets==ch["host_targets"] and host.actor==ch["self_actor"])


def p0_valid(fact,t):
    return fact["rule"] not in ("spend","zero") or str(fact["day"])==str(t.astimezone(PT).date())


def matching(db,j,t):
    fact=document(db,j["target"],j["public_id"])
    return fact if fact and fact["rev"]==j["first_rev"] and p0_valid(fact,t) else None


def recover(db,t):
    stopped=rows(db,"""SELECT * FROM alerting.notify_job WHERE store_id=%s AND
             status IN ('dispatching','leased') AND leased_until<=%s
             ORDER BY leased_until LIMIT 100 FOR UPDATE SKIP LOCKED""",(STORE,t))
    for job in stopped:
        if job["status"]=="dispatching":
            change(db,job,"unknown","lost",t)
            settle_brief(db,job,"unknown",t)
        else:
            change(db,job,"retry_wait","resumed",t,due=t)
    return len(stopped)


def settle_brief(db,j,status,t):
    if j["kind"]=="brief":
        db.execute("""UPDATE alerting.notify_brief SET status=%s,updated_at=%s
            WHERE store_id=%s AND job_id=%s""",(status,t,STORE,j["id"]))


def close(db,j,status,reason,t):
    if change(db,j,status,reason,t):
        settle_brief(db,j,status,t)


def fresh(data,t):
    # In the Beijing morning the latest closed Pacific date must already be evaluated.
    pt=t.astimezone(PT).date()
    if not data.get("checked"):
        return False
    return (data["last"]==str(pt) and data["closed"]==str(pt-DAY)
            and data.get("evaluated")==data["closed"]
            and at(day(t),"07:15")<=datetime.fromisoformat(data["checked"])<=t+5*S)


def spare(t,ch,brief,kind):
    reserve=(kind!="brief" and ch["brief_enabled"] and t<=at(day(t),"10:00")
             and ch["enabled_at"] and ch["enabled_at"]<at(day(t),MORNING)
             and (not brief or brief["status"] in ("waiting","queued")))
    return ch["daily_limit"]-int(bool(reserve))


def morning(db,ch,key,t,data):
    d=day(t)
    when=at(d,MORNING)
    if not ch["brief_enabled"] or ch["enabled_at"]>=when or t<when:
        return
    hard_end=at(d,"10:00")
    due=quiet(ch,data,t)
    expires=min(hard_end+S,max(when+60*M,due+30*M))
    old=one(db,"""SELECT status FROM alerting.notify_brief WHERE store_id=%s AND target=%s AND bj_day=%s""",
            (STORE,key,d))
    if old:
        return
    state="late" if due>hard_end else "queued"
    job=None
    if state=="queued":
        job=enqueue(db,ch,key,"brief",str(d),t,due,max(expires,at(d,"09:00")+S),
                    status="deferred" if due>t else "queued",reason="quiet" if due>t else "planned")
    db.execute("""INSERT INTO alerting.notify_brief(store_id,target,bj_day,epoch,status,job_id,updated_at)
        VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (STORE,key,d,ch["epoch"],state,job["id"] if job else None,t))


def p0(db,ch,key,t,data):
    after=""
    while True:
        page=rows(db,"SELECT * FROM alerting.notify_candidates(%s,%s,100)",(key,after))
        if not page:
            return
        for case in page:
            started=case["since_at"]
            if started>t or not p0_valid(case,t):
                continue
            # A night item first becomes eligible at the end of both quiet windows.
            due=quiet(ch,data,started+10*S)
            delayed=due>started+10*S
            expiry=due+30*M if delayed else started+30*M
            if t>expiry or (t-started)>DAY:
                continue
            enqueue(db,ch,key,"p0",case["pid"]+"/"+str(case["rev"]),t,due,expiry,case=case,
                    status="deferred" if delayed else "queued",reason="quiet" if delayed else "buffer")
        after=page[-1]["pid"]
        if len(page)<100 or capacity_state(db)>=2:
            return


def inspect_pending(db,ch,host,t):
    """Cancel resolved and unauthorized work even when its quiet window has not ended."""
    pending=rows(db,"""SELECT * FROM alerting.notify_job WHERE store_id=%s
        AND status IN ('queued','retry_wait','deferred') ORDER BY next_at,id
        LIMIT 500 FOR UPDATE SKIP LOCKED""",(STORE,))
    checked={}
    for j in pending:
        k=j["target"]
        if j["epoch"]!=ch["epoch"] or not host.allows(ch["mode"],k,j["kind"],j["dedupe"]):
            close(db,j,"cancelled","switch",t)
        elif j["expires_at"]<=t:
            close(db,j,"cancelled","expired",t)
        elif j["kind"] in ("p0","digest") and not ch["p0_enabled"]:
            close(db,j,"cancelled","disabled",t)
        elif j["kind"]=="brief" and not ch["brief_enabled"]:
            close(db,j,"cancelled","disabled",t)
        else:
            if k not in checked:
                checked[k]=authorize(db,k)
            if not checked[k] or (j["kind"]=="p0" and not matching(db,j,t)):
                close(db,j,"cancelled","changed",t)


def bundle(db,ch,key,t,data):
    if quiet(ch,data,t)>t:
        return
    batch=rows(db,"""SELECT * FROM alerting.notify_job WHERE store_id=%s AND epoch=%s
       AND target=%s AND kind='p0' AND status='deferred' AND next_at<=%s
       ORDER BY next_at,id FOR UPDATE""",(STORE,ch["epoch"],key,t))
    if not batch:
        return
    parent=enqueue(db,ch,key,"digest",str(day(t)),t,t,t+30*M)
    for j in batch:
        if parent:
            change(db,j,"bundled","merged",t,parent=parent["id"])
        else:
            close(db,j,"suppressed","already",t)


def plan(db,host,t):
    ch=channel(db,True)
    recover(db,t)
    if not bound(ch,host,t) or capacity_state(db)>=2:
        return 0
    inspect_pending(db,ch,host,t)
    if host.trial:
        return 0
    route_keys=db.execute("""SELECT target FROM alerting.notify_route WHERE store_id=%s
        AND epoch=%s AND enabled AND kind=%s ORDER BY target""",(STORE,ch["epoch"],ch["mode"])).fetchall()
    for key, in route_keys:
        if not host.allows(ch["mode"],key,"brief") or capacity_state(db)>=2:
            continue
        data=authorize(db,key)
        if not data:
            continue
        morning(db,ch,key,t,data)
        if ch["p0_enabled"]:
            p0(db,ch,key,t,data)
            bundle(db,ch,key,t,data)
    return len(route_keys)


def claim(db,t):
    item=one(db,"""SELECT * FROM alerting.notify_job WHERE store_id=%s AND next_at<=%s
         AND (status IN ('queued','retry_wait') OR (status='deferred' AND kind='brief'))
         ORDER BY next_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""",
         (STORE,t))
    if not item:
        return None
    job=one(db,"""UPDATE alerting.notify_job SET status='leased',lease=%s,leased_until=%s,
          reason='lease',updated_at=%s WHERE store_id=%s AND id=%s RETURNING *""",
          (uuid4(),t+60*S,t,STORE,item["id"]))
    log(db,job)
    return job
