"""One bounded M1 acceptance run. No deploy, real DB, vendor calls or publishing."""
from datetime import datetime,timezone
import hashlib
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

sys.path.insert(1,str(ROOT/"scripts/release"))
import m11_certificate as cert

BASE=cert.BASE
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
            if not isinstance(value,dict) or not value:
                raise RuntimeError("missing acceptance result")
            passed=value.get("passed") if name in (*cert.COMMANDS,"browser","ui11","diag") else True
            record.update(passed=passed is True,result=value)
        except Exception as exc:
            trace=traceback.extract_tb(exc.__traceback__)
            record.update(passed=False,error=type(exc).__name__,
                     where=[Path(f.filename).name+":"+str(f.lineno) for f in trace[-9:]])
            if isinstance(exc,(AssertionError,RuntimeError,psycopg.Error)):
                msg=str(exc).splitlines()[0] if str(exc) else ""
                if all(s not in msg.lower() for s in ("password","dsn","postgresql://","token","secret","key=")):
                    record["message"]=msg[:160]
        record["finish"]=stamp()
        cert.save(self.out,path.name,record)
        self.verdicts[name]=record["passed"]
        print(name,record["passed"],record.get("error",""),record.get("message",""),flush=True)
        return record["passed"]

    def command(self,fn,command,cwd):
        dest=self.out/(fn+".log")
        with dest.open("xb") as f:
            job=subprocess.run(command,cwd=cwd,env=clean_env(),stdout=f,stderr=subprocess.STDOUT,timeout=240)
        return dict(passed=job.returncode==0,code=job.returncode,log=dest.name,
                    sha256=hashlib.sha256(dest.read_bytes()).hexdigest())

    def close(self):
        passed=set(self.verdicts)==cert.STEPS and all(v is True for v in self.verdicts.values())
        if passed:
            try:
                cert.review(self.out)
                cert.stage_evidence(self.out)
            except Exception as error:
                print("acceptance consistency failed",type(error).__name__,flush=True)
                passed=False
        cert.save(self.out,"result.json",dict(steps=self.verdicts,base=BASE,version=cert.TAG,
                  passed=passed,finished=stamp()))
        return passed


def preserved(env):
    with psycopg.connect(env.owner) as db:
        assert sample.signature(db)==env.baseline
        # Compare every persisted row, not just a count. Neither actor data nor advisory credentials
        # are written into the evidence directory.
        tables=[r[0] for r in db.execute("""SELECT tablename FROM pg_tables
                   WHERE schemaname='alerting' ORDER BY tablename""")]
        from psycopg import sql
        h=hashlib.sha256()
        for name in tables:
            h.update(name.encode()+b"\0")
            query=sql.SQL("SELECT to_jsonb(t)::text FROM alerting.{} t ORDER BY 1").format(sql.Identifier(name))
            for row, in db.execute(query):
                h.update(row.encode()+b"\n")
        return dict(rows_sha256=h.hexdigest(),tables=len(tables),incidents=db.execute("SELECT count(*) FROM alerting.incident").fetchone()[0],
           events=db.execute("SELECT count(*) FROM alerting.incident_event").fetchone()[0],
           operations=db.execute("SELECT count(*) FROM alerting.action_receipt").fetchone()[0],
           settings=db.execute("SELECT count(*) FROM alerting.rule_revision").fetchone()[0],
           proofs=db.execute("SELECT count(*) FROM alerting.source_proof").fetchone()[0],
           delivery_tables=db.execute("""SELECT count(*) FROM pg_tables WHERE schemaname='alerting'
                                      AND tablename IN ('outbox','delivery')""").fetchone()[0])


def diagnostic(env):
    import m1_diag_check
    import s0_diag
    with psycopg.connect(env.owner,autocommit=True) as db:
        m1_diag_check._guard(db,"postgres")
        with db.transaction():
            db.execute(sample.sql_file("w4_cache"))
            db.execute(sample.sql_file("w4_rank_diag"))
    result=m1_diag_check.run(env)
    with psycopg.connect(env.owner) as db:
        db.execute("SET LOCAL search_path=pg_catalog")
        result["diagnostic"]=s0_diag.verify(db)
    return result


def diag_digest(env):
    with psycopg.connect(env.owner) as db:
        rows=db.execute("""SELECT to_jsonb(d)::text FROM w4.xiyou_daily_diag d ORDER BY 1""").fetchall()
        assert len(rows)==4
        return hashlib.sha256(b"".join(row.encode()+b"\n" for row, in rows)).hexdigest()


def additional_ui(env,url):
    import ui11
    import rollover
    result=ui11.run(env,url)
    result["rollover"]=rollover.run(env,url)
    result["passed"]=result["passed"] and result["rollover"]["passed"]
    return result


def suite(review,old,dist):
    import screens
    runtime=review.out.with_name(review.out.name+"-isolated-pg")
    runtime.mkdir(mode=0o700)
    if os.name=="nt":
        # initdb drops the Administrators SID. Scope access to this new test directory only.
        import csv
        sid=next(csv.reader([subprocess.check_output(
            ["whoami.exe","/user","/fo","csv","/nh"],env=clean_env(),timeout=10
        ).decode("utf8","replace").strip()]))[1]
        if not sid.startswith("S-1-") or not all(n.isdigit() for n in sid[2:].split("-")):
            raise RuntimeError("invalid local test identity")
        subprocess.run(["icacls.exe",str(runtime),"/grant","*"+sid+":(OI)(CI)M"],
                       env=clean_env(),check=True,stdout=subprocess.DEVNULL,timeout=10)
    with instance(runtime) as env:
        env.out=review.out
        with psycopg.connect(env.owner) as db:
            major=db.execute("SELECT current_setting('server_version_num')::integer/10000").fetchone()[0]
            assert major==18
        sample.prepare(env)
        with serve(env,old,extension=False,tag="baseline-web",old_dist=dist) as url:
            review.step("baseline",lambda:http_checks.legacy(env,url))
        installed=review.step("projection",lambda:sample.install(env))
        if installed:
            if cert.PATCH==3:
                review.step("diag",lambda:diagnostic(env))
            with serve(env,PILOT,extension=True,tag="m1-web") as url:
                for name in ("access","configuration","load_web"):
                    review.step(name,lambda:getattr(http_checks,name)(env,url))
                review.step("browser",lambda:screens.run(env,url))
                review.step("ui11",lambda:additional_ui(env,url))
            before=preserved(env)
            def rollback():
                with serve(env,old,extension=False,tag="rollback-web",old_dist=dist) as url:
                    old_result=http_checks.legacy(env,url)
                extra={}
                if cert.PATCH==3:
                    first=diag_digest(env)
                    heads=sample.verify_legacy_heads(old)
                    with serve(env,old,extension=True,tag="w18-restored",old_dist=dist) as url:
                        live=http_checks.legacy(env,url,active=True)
                    assert first==diag_digest(env)
                    extra.update(w18=live,heads=heads,diagnostic_sha256=first)
                after=preserved(env)
                assert before==after and not after["delivery_tables"]
                return dict(old=old_result,extension_before=before,extension_after=after,**extra)
            review.step("rollback",rollback)
        for parents in (4,520):
            review.step("scope-"+str(parents),lambda:load.measure(env,parents))
    stopped=not (runtime/"pg18/postmaster.pid").exists()
    assert stopped
    return dict(stopped=stopped,pg_major=major)


def main():
    if not __debug__:
        raise RuntimeError("acceptance requires assertions")
    # Sanitize this child process only. Neither PG nor vendor settings can enter the fixture.
    for key in tuple(os.environ):
        if key.upper().startswith(("PG","RUIYI","W6_","M1_")):
            os.environ.pop(key)
    out,old,old_dist=[Path(s).resolve() for s in sys.argv[1:]]
    assert not out.exists() and not out.is_relative_to(ROOT) and not out.is_relative_to(old.parent)
    assert not out.with_name(out.name+"-isolated-pg").exists()
    before=cert.capture(old,old_dist)
    out.mkdir(parents=True)
    cert.save(out,"before.json",before)
    review=Review(out)
    py=sys.executable
    try:
        review.step("typecheck",lambda:review.command("types",["node","node_modules/vue-tsc/bin/vue-tsc.js","--noEmit"],UI))
        built=review.step("bundle",lambda:review.command("bundle",["node","node_modules/vite/bin/vite.js","build"],UI))
        if built:
            cert.save(out,"assets.json",cert.dist_hashes(UI/"dist"))
        review.step("source",lambda:review.command("source",[py,"-B","scripts/check_code_hygiene.py",
                             "--base",BASE,"--output",str(out/"hygiene.json")],ROOT))
        review.step("front",lambda:review.command("front",["node","--experimental-strip-types","--test",
                   "tests/operations.test.mjs"],UI))
        review.step("rules",lambda:review.command("rules",[py,"-B","-m","unittest","discover","-s","tests",
                     "-p","test_m1*.py","-v"],PILOT))
        if cert.PATCH==3:
            review.step("deploy",lambda:review.command("deploy",[py,"-B","-m","unittest","discover",
                        "-s","scripts/release","-p","test_*.py","-v"],ROOT))
        if built:
            review.step("isolation",lambda:suite(review,old,old_dist))
        cert.save(out,"after.json",cert.capture(old,old_dist))
    finally:
        ok=review.close()
    if not ok:
        return 1
    pin=cert.seal(out)
    print("certificate_sha256="+pin,flush=True)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
