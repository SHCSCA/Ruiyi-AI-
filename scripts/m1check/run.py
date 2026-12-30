"""One bounded M1 acceptance run. No deploy, real DB, vendor calls or publishing."""
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback

import psycopg

from cluster import instance, serve, clean_env, ROOT, PILOT
import sample
import http_checks
import load

BASE="8fcaec181254eedc965997f607f4d7690bd645bd"
UI=PILOT/"frontend"


def stamp():
    return datetime.now(timezone.utc).isoformat()


class Review:
    def __init__(self,out):
        self.out=out
        self.verdicts={}

    def step(self,name,call):
        path=self.out/(name+".json")
        assert not path.exists()
        record=dict(start=stamp())
        try:
            value=call()
            record.update(passed=value.get("passed",True),result=value)
        except Exception as exc:
            trace=traceback.extract_tb(exc.__traceback__)
            record.update(passed=False,error=type(exc).__name__,
                     where=[Path(f.filename).name+":"+str(f.lineno) for f in trace[-9:]])
            if isinstance(exc,(AssertionError,RuntimeError,psycopg.Error)):
                msg=str(exc).splitlines()[0] if str(exc) else ""
                if all(s not in msg.lower() for s in ("password","dsn","postgresql://","token","secret","key=")):
                    record["message"]=msg[:160]
        record["finish"]=stamp()
        path.write_text(json.dumps(record,ensure_ascii=False,indent=2,default=str),"utf8")
        self.verdicts[name]=record["passed"]
        print(name,record["passed"],record.get("error",""),record.get("message",""),flush=True)
        return record["passed"]

    def command(self,fn,command,cwd):
        dest=self.out/(fn+".log")
        with dest.open("wb") as f:
            job=subprocess.run(command,cwd=cwd,env=clean_env(),stdout=f,stderr=subprocess.STDOUT,timeout=240)
        return dict(passed=job.returncode==0,code=job.returncode,log=dest.name)

    def close(self):
        data=dict(steps=self.verdicts,base=BASE,passed=bool(self.verdicts) and all(self.verdicts.values()),
                  finished=stamp(),delivery="OFF",external_services=False)
        (self.out/"result.json").write_text(json.dumps(data,indent=2),"utf8")
        return data["passed"]


def preserved(env):
    with psycopg.connect(env.owner) as db:
        assert sample.signature(db)==env.baseline
        return dict(incidents=db.execute("SELECT count(*) FROM alerting.incident").fetchone()[0],
           events=db.execute("SELECT count(*) FROM alerting.incident_event").fetchone()[0],
           operations=db.execute("SELECT count(*) FROM alerting.action_receipt").fetchone()[0],
           settings=db.execute("SELECT count(*) FROM alerting.rule_revision").fetchone()[0],
           proofs=db.execute("SELECT count(*) FROM alerting.source_proof").fetchone()[0],
           delivery_tables=db.execute("""SELECT count(*) FROM pg_tables WHERE schemaname='alerting'
                                      AND tablename IN ('outbox','delivery')""").fetchone()[0])


def suite(review,old,dist):
    import screens
    with instance(review.out) as env:
        sample.prepare(env)
        with serve(env,old,extension=False,tag="baseline-web",old_dist=dist) as url:
            review.step("baseline",lambda:http_checks.legacy(env,url))
        installed=review.step("projection",lambda:sample.install(env))
        if installed:
            with serve(env,PILOT,extension=True,tag="m1-web") as url:
                for name in ("access","configuration","load_web"):
                    review.step(name,lambda:getattr(http_checks,name)(env,url))
                review.step("browser",lambda:screens.run(env,url))
            before=preserved(env)
            def rollback():
                with serve(env,old,extension=False,tag="rollback-web",old_dist=dist) as url:
                    old_result=http_checks.legacy(env,url)
                after=preserved(env)
                assert before==after and not after["delivery_tables"]
                return dict(old=old_result,extension_before=before,extension_after=after)
            review.step("rollback",rollback)
        for parents in (4,520):
            review.step("scope-"+str(parents),lambda:load.measure(env,parents))
    return dict(stopped=True)


def main():
    out,old,old_dist=[Path(s).resolve() for s in sys.argv[1:]]
    assert not out.exists() and old.name=="pilot" and (old_dist/".vite/manifest.json").is_file()
    assert subprocess.check_output(["git","rev-parse","HEAD"],cwd=old).decode().strip()==BASE
    assert subprocess.check_output(["git","merge-base","HEAD",BASE],cwd=ROOT).decode().strip()==BASE
    out.mkdir(parents=True)
    review=Review(out)
    py=sys.executable
    try:
        review.step("typecheck",lambda:review.command("types",["node","node_modules/vue-tsc/bin/vue-tsc.js","--noEmit"],UI))
        review.step("bundle",lambda:review.command("bundle",["node","node_modules/vite/bin/vite.js","build"],UI))
        review.step("source",lambda:review.command("source",[py,"-B","scripts/check_code_hygiene.py",
                             "--base",BASE,"--output",str(out/"hygiene.json")],ROOT))
        review.step("front",lambda:review.command("front",["node","--experimental-strip-types","--test",
                   "tests/operations.test.mjs"],UI))
        review.step("rules",lambda:review.command("rules",[py,"-B","-m","unittest","discover","-s","tests",
                     "-p","test_m1*.py","-v"],PILOT))
        review.step("isolation",lambda:suite(review,old,old_dist))
    finally:
        ok=review.close()
    return 0 if ok else 1


if __name__=="__main__":
    raise SystemExit(main())
