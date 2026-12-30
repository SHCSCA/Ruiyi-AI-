"""Run the released queue and worker against an isolated database. No real provider calls."""
from datetime import datetime,time,timedelta
from uuid import uuid4

import psycopg

import m2_fixture as fixture
from m2_crash import competition,crashes,pending,Counter
from m2_common import (STORE,M,S,DAY,BJ,at,authorize,channel,day,digest,document,enqueue,now,one,rows)
from m2_queue import claim,plan,morning,bundle,p0,heartbeat
from m2_delivery import content,session,step,reserve,close
from m2_dingtalk import Result
from m2_shutdown import stop


class Fake:
    def __init__(self,responses):
        self.responses=iter(responses)
        self.calls=0

    def deliver(self,*args):
        self.calls+=1
        return next(self.responses)


def current(db,j):
    return one(db,"SELECT * FROM alerting.notify_job WHERE store_id=%s AND id=%s",(STORE,j["id"]))


def protect(env):
    h=fixture.host()
    job,t=pending(env,h)
    key=job["target"]
    with fixture.pool(env) as pool:
        for table in ("incident","incident_event","role_capability","user_pref","eval_cursor","source_proof"):
            try:
                with session(pool) as db:
                    db.execute("SELECT 1 FROM alerting."+table+" LIMIT 1")
            except psycopg.errors.InsufficientPrivilege:
                continue
            raise AssertionError("legacy_acl")
        with session(pool) as db:
            assert document(db,key,job["public_id"])["rev"]==1
            assert not document(db,"other",job["public_id"])
            assert not authorize(db,"other")
            assert not db.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()[0]
            assert not db.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname=current_user").fetchone()[0]
        with session(pool) as db:
            ch=channel(db)
            assert ch["mode"]=="SELF"
            assert not h.allows("GROUP",key,"p0") and not h.allows("SELF","other","p0")
            assert not h.allows("TEAM_DM",key,"test")
            assert not h.allows("OFF",key,"test")
            plan(db,h,t)
            assert db.execute("SELECT count(*) FROM alerting.notify_job WHERE public_id=%s",
                              (job["public_id"],)).fetchone()[0]==1
        with session(pool) as db:
            db.execute("UPDATE alerting.notify_channel SET heartbeat=clock_timestamp()-interval '4 minutes'")
        sink=Counter()
        assert step(pool,h,sink,clock=t) and sink.sent==0
        with session(pool) as db:
            assert current(db,job)["status"]=="cancelled"
    # The effective host changed. Hold the database on OFF until explicit reconfiguration.
    company=fixture.host("TEAM_DM")
    old_job,t=pending(env,fixture.host())
    with fixture.pool(env) as pool:
        with session(pool) as db:
            heartbeat(db,company,now(db))
            assert channel(db)["mode"]=="OFF" and channel(db)["epoch"]>old_job["epoch"]
            assert current(db,old_job)["status"]=="cancelled"
        fixture.activate(env,company)
        with session(pool) as db:
            assert all(not document(db,k,old_job["public_id"]) for k in company.targets)
            assert plan(db,company,now(db))==2
    return dict(legacy_denied=6,stale_heartbeat=True,personal_to_team=True)


def manual(env):
    checked=[]
    for status,verdict in [("resolved","hit"),("followup","hit"),("snoozed","hit"),
                           ("resolved","normal"),("revoked","revoked"),("pending","waiting"),
                           ("revoked_access","hit")]:
        host=fixture.host()
        j,t=pending(env,host)
        pid=j["public_id"]
        with psycopg.connect(env.owner) as db:
            if status=="revoked_access":
                db.execute("UPDATE v6.sys_accounts SET active=false WHERE username='admin'")
            else:
                db.execute("""UPDATE alerting.incident SET workflow=%s,verdict=%s,revision=revision+1,
                     followup_at=CASE WHEN %s THEN now()+interval '1 day' END,
                     snooze_until=CASE WHEN %s THEN now()+interval '7 days' END
                     WHERE public_id=%s""",(status,verdict,status=="followup",status=="snoozed",pid))
        sink=Counter()
        try:
            with fixture.pool(env) as pool:
                assert step(pool,host,sink,clock=t) and sink.sent==0
                with session(pool) as db:
                    assert current(db,j)["status"]=="cancelled"
        finally:
            if status=="revoked_access":
                with psycopg.connect(env.owner) as db:
                    db.execute("UPDATE v6.sys_accounts SET active=true WHERE username='admin'")
        checked.append([status,verdict])
    return checked


def attempts(env):
    result=[]
    for final,reason,expected in [("unknown","timeout",1),("unknown","uncertain",1),
                                  ("failed","invalid",1),("retry_wait","rate",3),("retry_wait","connect",3)]:
        h=fixture.host()
        j,t=pending(env,h)
        wire=Fake([Result(final,reason)]*4)
        with fixture.pool(env) as pool:
            for delta in (0,29,30,149,150,160):
                taken=step(pool,h,wire,clock=t+delta*S)
                assert taken==(delta==0 or expected==3 and delta in (30,150))
            with session(pool) as db:
                done=current(db,j)
                assert wire.calls==expected==done["attempt"]
                assert done["status"]==("failed" if expected==3 else final)
                result.append([reason,done["status"],wire.calls])
    return result


def quota(env):
    h=fixture.host()
    key=next(iter(h.targets))
    ch=fixture.activate(env,h)
    d=day(ch["enabled_at"])+DAY
    stamp=at(d,"01:00")
    with fixture.pool(env) as pool,session(pool) as db:
        # Dedicated future quota day in this loopback-only database.
        def job(kind,i,when):
            return enqueue(db,ch,key,kind,str(uuid4()),when,when,when+30*M,
                 case=dict(pid=uuid4().hex,rev=1,series=digest(i)) if kind=="p0" else None)
        first=job("test",1,stamp)
        assert reserve(db,ch,first,stamp)
        assert not reserve(db,ch,job("test",2,stamp),stamp+599*S)
        assert reserve(db,ch,job("test",3,stamp),stamp+10*M)
        assert not reserve(db,ch,job("test",4,stamp),stamp+20*M)
        for i in range(7):
            assert reserve(db,ch,job("p0",i,stamp),stamp)
        assert not reserve(db,ch,job("p0",11,stamp),stamp)
        assert reserve(db,ch,job("brief",1,stamp),at(d,"08:30"))
        row=one(db,"SELECT * FROM alerting.notify_day WHERE target=%s AND bj_day=%s",(key,d))
        assert row["used"]==10 and row["tests"]==2 and row["suppressed"]==1
        stop(db)
    later=fixture.activate(env,h)
    with fixture.pool(env) as pool,session(pool) as db:
        assert later["epoch"]>ch["epoch"]
        j=enqueue(db,later,key,"test",str(uuid4()),stamp,stamp,stamp+30*M)
        assert not reserve(db,later,j,at(d,"11:00"))
        assert current(db,j)["reason"]=="quota"
        other=job("test",7,stamp+DAY)
        assert reserve(db,later,other,stamp+DAY)
    return dict(used=10,test_limit=2,cross_epoch=True,brief_reserved=True)


def scheduling(env):
    h=fixture.host()
    key=next(iter(h.targets))
    ch=fixture.activate(env,h)
    d=day(ch["enabled_at"])+DAY
    start=at(d,"08:30")
    ch.update(quiet_start=time(22),quiet_end=time(8))
    data=dict(quiet=[["22:00","08:00"]],p0=0,p1=0,growth=0,sync=0,
              checked=None,evaluated=None,last=str(d-DAY),closed=str(d-2*DAY))
    with fixture.pool(env) as pool,session(pool) as db:
        morning(db,ch,key,start-S,data)
        assert not db.execute("SELECT 1 FROM alerting.notify_brief WHERE target=%s",(key,)).fetchone()
        morning(db,ch,key,start,data)
        morning(db,ch,key,start+M,data)
        assert db.execute("SELECT count(*) FROM alerting.notify_brief WHERE target=%s",(key,)).fetchone()==(1,)
        item=claim(db,start)
        assert item and item["kind"]=="brief"
        assert content(db,ch,item,start,data) is None and current(db,item)["next_at"]==start+5*M
        item=claim(db,start+30*M)
        assert not content(db,ch,item,start+30*M,data)["complete"]
        data.update(evaluated=data["closed"],checked=(start-60*M).isoformat())
        assert content(db,ch,item,start+30*M,data) is None
        assert current(db,item)["reason"]=="silent"
        morning(db,ch,key,start+DAY+91*M,data)
        assert db.execute("SELECT status FROM alerting.notify_brief WHERE target=%s AND bj_day=%s",
                          (key,d+DAY)).fetchone()==("late",)
    h=fixture.host()
    ch=fixture.activate(env,h)
    k=next(iter(h.targets))
    sleep=at(day(ch["enabled_at"])+DAY,"22:00")
    wake=sleep+10*60*M
    ch.update(quiet_start=time(22),quiet_end=time(8))
    with psycopg.connect(env.owner) as db:
        pids=[fixture.incident(db,[p],sleep) for p in list(env.families)[:3]]
    with fixture.pool(env) as pool,session(pool) as db:
        p0(db,ch,k,sleep,data)
        assert not claim(db,wake-S)
        bundle(db,ch,k,wake,data)
        j=claim(db,wake)
        assert j["kind"]=="digest"
        assert content(db,ch,j,wake,data)==dict(count=3)
        assert not claim(db,wake)
        close(db,j,"accepted","accepted",wake)
    # Future synthetic objects must not leak into later routing cases.
    with psycopg.connect(env.owner) as db:
        db.execute("UPDATE alerting.incident SET workflow='resolved' WHERE public_id=ANY(%s::text[])",(pids,))
    return dict(quiet_coalesced=3,delivered_as=1,empty_silent=True,expired_skipped=True,late_incomplete=True)


def episodes(env):
    h=fixture.host()
    j,t=pending(env,h)
    k=j["target"]
    p=[next(iter(env.families))]
    pid=j["public_id"]
    sink=Counter()
    with fixture.pool(env) as pool:
        assert step(pool,h,sink,clock=t) and sink.sent==1
        def revision(rev,level="P0",action="hit"):
            with psycopg.connect(env.owner) as db:
                fixture.incident(db,p,now(db),pid=pid,revision=rev,level=level,action=action)
        for n,event in ((2,"hit"),(3,"undo"),(4,"due")):
            revision(n,action=event)
            with session(pool) as db:
                assert document(db,k,pid)["rev"]==1
                plan(db,h,t+15*S)
            assert not step(pool,h,sink,clock=t+15*S)
        revision(5,"P1")
        revision(6)
        with session(pool) as db:
            assert document(db,k,pid)["rev"]==6
            plan(db,h,t+20*S)
        assert step(pool,h,sink,clock=t+21*S)
        with session(pool) as db:
            actual=rows(db,"""SELECT status,reason FROM alerting.notify_job
                           WHERE public_id=%s ORDER BY first_rev""",(pid,))
            assert len(actual)==2 and actual[1]["reason"]=="cooldown" and sink.sent==1
    return dict(revisions=6,submissions=sink.sent,escalation_checked=True,cooldown=True)


def run(env):
    import m2_routing
    fixture.local(env)
    guards=protect(env)
    episode=episodes(env)
    actions=manual(env)
    retries=attempts(env)
    death=crashes(env)
    winners=competition(env)
    quota_result=quota(env)
    clock=scheduling(env)
    routes=m2_routing.run(env)
    assert routes["passed"] and routes["operators"]==50 and not routes["scope_errors"]
    return dict(passed=True,operators=routes["operators"],scope_errors=routes["scope_errors"],routing=routes,
                guards=guards,episode=episode,actions=actions,retries=retries,crashes=death,crash_points=len(death),
                unknown_retries=sum(x["restart_submissions"] for x in death[3:6]),
                competitors=[r["workers"] for r in winners],winners=winners,quota=quota_result,clock=clock)
