"""Seven hard process deaths; the only transport is a stdout counter, never an HTTP client."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
import json
import os
import subprocess
import sys

import psycopg

import m2_fixture as fixture
from cluster import clean_env,PILOT
from m2_common import STORE,S,now,one,channel,day,enqueue
from m2_delivery import step,session
from m2_queue import claim,plan,recover
from m2_dingtalk import Result


class Counter:
    def __init__(self):
        self.sent=0

    def deliver(self,*args):
        self.sent+=1
        return Result("accepted","accepted")


def die(n):
    if n==int(sys.argv[1]):
        os._exit(80+n)


class Recorded:
    def deliver(self,*args):
        print("submitted",flush=True)
        return Result("accepted","accepted")


def child():
    from m2_dingtalk import Host
    info=json.load(sys.stdin)
    cfg=info["fixture"]
    host=Host("SELF",cfg)
    env=SimpleNamespace(owner=info["owner"],notify=info["notify"])
    with fixture.pool(env) as pool:
        step(pool,host,Recorded(),stage=die,clock=__import__("datetime").datetime.fromisoformat(info["instant"]))


def pending(env,h):
    ch=fixture.activate(env,h)
    key=next(iter(h.targets))
    with psycopg.connect(env.owner) as db:
        instant=now(db)
        pid=fixture.incident(db,[next(iter(env.families))],instant)
    with fixture.pool(env) as pool,session(pool) as db:
        plan(db,h,instant+S)
        j=one(db,"SELECT * FROM alerting.notify_job WHERE store_id=%s AND public_id=%s AND target=%s",
              (STORE,pid,key))
        assert j and j["status"]=="queued" and j["next_at"]==instant+10*S
        assert not claim(db,instant+9*S)
        return j,instant+11*S


def crashes(env):
    fixture.local(env)
    results=[]
    for point in range(1,8):
        host=fixture.host()
        job,t=pending(env,host)
        mock=dict(host._secrets,selfActor=host.actor,selfUserId=host._addresses[job["target"]])
        params=dict(owner=env.owner,notify=env.notify,fixture=mock,instant=t.isoformat())
        cmd=[sys.executable,"-B",str(Path(__file__).resolve()),str(point)]
        settings=clean_env()
        settings["PYTHONPATH"]=str(PILOT)
        p=subprocess.run(cmd,env=settings,capture_output=True,input=json.dumps(params).encode(),timeout=35)
        assert p.returncode==80+point,("worker_exit",point,p.returncode)
        accepted=p.stdout.splitlines().count(b"submitted")
        probe=Counter()
        with fixture.pool(env) as pool:
            with session(pool) as db:
                recover(db,t+65*S)
            step(pool,host,probe,clock=t+66*S)
            with session(pool) as db:
                current=one(db,"SELECT status,attempt FROM alerting.notify_job WHERE id=%s",(job["id"],))
                used=db.execute("SELECT sum(used) FROM alerting.notify_day WHERE target=%s",
                                (job["target"],)).fetchone()[0]
        assert current["status"]==("unknown" if point in (4,5,6) else "accepted")
        assert current["attempt"]==used==1 and probe.sent==int(point<4)
        assert accepted==int(point>=5) and accepted+probe.sent<=1
        results.append(dict(point=point,exit=p.returncode,simulated_submissions=accepted,
                           restart_submissions=probe.sent,status=current["status"],used=int(used)))
    return results


def competition(env):
    fixture.local(env)
    results=[]
    for n in range(2,9):
        host=fixture.host()
        job,t=pending(env,host)
        barrier=Barrier(n,timeout=18)
        def participant(_):
            # Synthetic competitors use isolated owner logins switching to the real permission role.
            # The installed production login retains its two-connection limit.
            with psycopg.connect(env.owner) as db:
                db.execute("SET LOCAL ROLE ruiyi_alert_sender")
                db.execute("SELECT set_config('alerting.store',%s,true)",(STORE,))
                barrier.wait()
                item=claim(db,t)
                if item:
                    assert item["id"]==job["id"]
                return int(bool(item))
        with ThreadPoolExecutor(max_workers=n) as workers:
            wins=sum(workers.map(participant,range(n)))
        assert wins==1
        results.append(dict(workers=n,winners=wins))
    return results


if __name__=="__main__":
    child()
