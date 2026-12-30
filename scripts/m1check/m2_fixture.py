"""Guarded W19 fixtures. Addresses are generated in RAM; the provider is never contacted."""
from datetime import timedelta
from pathlib import Path
import secrets

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo,conninfo_to_dict
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from cluster import PILOT
from seed import STORE


def local(env):
    c=conninfo_to_dict(env.owner)
    if (not __debug__ or c["dbname"]!="test_m1" or c["host"]!="127.0.0.1"
            or int(c["port"]) in (5432,55471) or c["user"]!="postgres"):
        raise RuntimeError("isolated cluster required")


def create(env):
    import m2_acl,m2_diag_check
    local(env)
    password=secrets.token_urlsafe(38)
    with psycopg.connect(env.owner) as db:
        for name in ("w4_cache","w4_rank_diag","m2_notify","m2_grants"):
            db.execute((PILOT/(name+".sql")).read_text("utf8"))
        db.execute(sql.SQL("ALTER ROLE ruiyi_alert_sender_login PASSWORD {}").format(sql.Literal(password)))
        env.notify=make_conninfo(env.owner,user="ruiyi_alert_sender_login",password=password)
        result=m2_acl.verify(db)
    diag=m2_diag_check.run(env)
    assert diag["passed"]
    reset(env)
    return dict(passed=True,diagnostic=diag,**result)


def host(mode="SELF",identities=None):
    from m2_dingtalk import Host
    random=lambda:secrets.token_hex(16)
    values={k:random() for k in ("appKey","appSecret","robotCode","corpId")}
    if mode=="SELF":
        values.update(selfActor="admin",selfUserId=random())
    else:
        values.update(routes=[dict(actors=a,address=random(),label=f"授权接收人 {i+1}")
                               for i,a in enumerate(identities or [["admin"],["operator"]])])
    return Host(mode,values)


def pool(env):
    local(env)
    return ConnectionPool(env.notify,min_size=1,max_size=2,open=False,kwargs={"autocommit":True})


def activate(env,h,*,enable=True,history=False):
    from m2_common import BJ,channel,now,enqueue,change,log,digest,day
    from m2_admin import install_route
    from m2_shutdown import stop
    from m2_queue import heartbeat
    local(env)
    with psycopg.connect(env.owner) as db:
        stop(db)
        t=now(db)
        heartbeat(db,h,t)
        begin=(t.astimezone(BJ)+timedelta(hours=2)).strftime("%H:%M")
        end=(t.astimezone(BJ)+timedelta(hours=3)).strftime("%H:%M")
        db.execute("""UPDATE alerting.notify_channel SET quiet_start=%s,quiet_end=%s,p0_enabled=true,
            daily_limit=10,brief_enabled=true,send_empty=false,detail='summary'""",(begin,end))
        db.execute("""INSERT INTO alerting.user_pref(actor,prefs,revision)
              VALUES('admin',%s,1) ON CONFLICT(store_id,actor) DO UPDATE SET prefs=excluded.prefs,
              revision=alerting.user_pref.revision+1""",(Jsonb(dict(quiet_start=begin,quiet_end=end,queue="pending",
                                                                 urgent_only=False,parents=[])),))
        ch=channel(db)
        if enable or history:
            for k in h.targets:
                install_route(db,ch,k,[],True)
        if history:
            target=next(iter(h.targets))
            for n in range(24):
                stamp=t-timedelta(minutes=20*(n+1))
                j=enqueue(db,ch,target,"p0","sample/"+str(n),stamp,stamp,stamp+timedelta(minutes=20),
                    case=dict(pid=env.budget_id,rev=n+1,series=digest(["historical",n])))
                reason=[("accepted","accepted"),("unknown","timeout"),("cancelled","changed"),
                        ("suppressed","quota"),("cancelled","switch"),("failed","invalid")][n%6]
                change(db,j,*reason,stamp+timedelta(seconds=2))
        if enable:
            db.execute("""UPDATE alerting.notify_channel SET mode=%s,enabled_at=%s,revision=revision+1
                     WHERE store_id=%s""",(h.mode,t,STORE))
        return channel(db)


def reset(env):
    return activate(env,host(),enable=False,history=True)


def company(env):
    return activate(env,host("TEAM_DM"),enable=False)


def incident(db,parents,when,*,rule="pause",pid=None,revision=1,status="pending",verdict="hit",level="P0",
             category="budget",action=None,series=None):
    from m2_common import digest,PT
    key=pid or secrets.token_hex(16)
    body=dict(day=str(when.astimezone(PT).date()),severity=level,verdict=verdict,rule=rule,
              title="主力活动已暂停",reason="检测到投放变化",product="试点面盆龙头",object="新品推广",
              actual="已暂停",standard="前两日花费合计 32 美元",parents=parents,scene={})
    db.execute("""INSERT INTO alerting.incident
      (public_id,subject,series_key,parents,category,admitted,severity,workflow,verdict,revision,
       business_day,updated_at,body)
      VALUES(%s,%s,%s,%s,%s,true,%s,%s,%s,%s,%s,%s,%s)
      ON CONFLICT(store_id,public_id) DO UPDATE SET severity=excluded.severity,
        workflow=excluded.workflow,verdict=excluded.verdict,revision=excluded.revision,
        updated_at=excluded.updated_at,body=excluded.body,followup_at=NULL,snooze_until=NULL""",
      (key,digest(key),series or digest(["series",key]),parents,category,level,status,verdict,revision,
       body["day"],when,Jsonb(body)))
    db.execute("""INSERT INTO alerting.incident_event
          (public_id,revision,parents,category,day,created_at,action,data)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
          (key,revision,parents,category,body["day"],when,action or verdict,Jsonb(body)))
    return key
