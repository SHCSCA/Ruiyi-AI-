"""One isolated S1 acceptance, signed W19 rollback build, no publishing or network providers."""
from datetime import datetime,timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import traceback
from zipfile import ZipFile

from cluster import clean_env,instance,serve,PILOT,ROOT
import s1_fixture
import s1_http
import s1_integrity
import s1_scale
import s1_screens

BASE="d3edcfd75418489f83e0e2ee44e86b4793680b35"
BRANCH="feature/v3.0-s1-budget-action"
W19="19ee9c0952eaba5348278cee70ba449d8e81577bb3618baa21a66046c183d830"
UI=PILOT/"frontend"
STEPS={"typecheck","bundle","hygiene","unit","front","fixtures","old","functions","direct",
       "http-budget","http-timeline","rbac","screens","rollback","scope-4","scope-520","isolation","inventory"}


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def git(*args,root=ROOT):
    return subprocess.check_output(["git",*args],cwd=root,env=clean_env(),stderr=subprocess.PIPE).decode().strip()


def changes():
    assert git("branch","--show-current")==BRANCH
    assert git("rev-parse","refs/tags/v2.0.3-m1^{commit}")==git("rev-parse","refs/remotes/origin/main")==BASE
    assert not git("diff","--no-renames","--diff-filter=D","--name-only",BASE)
    added=set(git("ls-files","--others","--exclude-standard").splitlines())
    files=added|set(git("diff","--name-only",BASE).splitlines())
    assert files and not git("diff","--cached","--name-only")
    for name in files:
        assert (name.startswith(("scripts/m1check/s1_","pilot/m3_","pilot/tests/test_m3_",
                    "pilot/frontend/src/")) or name in {"pilot/frontend/tests/operations.test.mjs",
                    "pilot/m1_read.py","pilot/m1_policy.py","pilot/w4_ads_common.py",
                    "pilot/w4_ads_detail.py","pilot/w5_cache.py"}),name
        path=ROOT/name
        assert path.is_file() and not path.is_symlink() and path.resolve()==path
        if path.suffix in (".py",".ts",".vue"):
            assert len(path.read_bytes().splitlines())<=(400 if path.suffix==".vue" else 500)
        if path.suffix==".sql":
            assert name in ("pilot/m3_action_access.sql","pilot/m3_budget_access.sql")
            assert not re.search(r"\b(?:DROP|DELETE|TRUNCATE|ALTER TABLE|CREATE TABLE|CREATE ROLE)\b",
                                 path.read_text("utf8"),re.I)
    return {f:digest(ROOT/f) for f in sorted(files)}


def assets(path):
    files={p.relative_to(path).as_posix():digest(p) for p in path.rglob("*") if p.is_file()}
    assert {"index.html",".vite/manifest.json"}<=files.keys()
    assert all(0<(path/n).stat().st_size<=500000 for n in files)
    return files


def previous(old,dist):
    assert old.name=="pilot" and old!=PILOT and dist!=UI/"dist"
    assert git("rev-parse","HEAD",root=old)==BASE and not git("status","--porcelain",root=old)
    package=old.parent.parent/"packages"/"v2.0.3-m1.zip"
    assert digest(package)==W19
    with ZipFile(package) as z:
        info=json.loads(z.read("release.json"))
        assert info["commit"]==BASE and info["source_tree"]==git("rev-parse",BASE+"^{tree}")
        assert all(sha256(z.read(k)).hexdigest()==v for k,v in info["files"].items())
        assert assets(dist)=={k[14:]:v for k,v in info["files"].items() if k.startswith("frontend/dist/")}
    return dict(commit=BASE,package=W19,files=len(info["files"]),tree=info["source_tree"])


def runtime(folder):
    folder.mkdir(mode=0o700)
    if os.name=="nt":
        import csv
        sid=next(csv.reader([subprocess.check_output(
            ["whoami.exe","/user","/fo","csv","/nh"],env=clean_env(),timeout=10
        ).decode("utf8","replace").strip()]))[1]
        assert sid.startswith("S-1-") and all(n.isdigit() for n in sid[2:].split("-"))
        subprocess.run(["icacls.exe",str(folder),"/grant","*"+sid+":(OI)(CI)M"],
                       env=clean_env(),check=True,stdout=subprocess.DEVNULL,timeout=10)
    return folder


def save(folder,name,data):
    with (folder/name).open("x",encoding="utf8") as f:
        json.dump(data,f,ensure_ascii=False,sort_keys=True,indent=2,default=str)


class Review:
    def __init__(self,out):
        self.out=out
        self.results={}

    def step(self,name,callback):
        assert name in STEPS and name not in self.results
        rec=dict(start=now(),passed=False)
        try:
            value=callback()
            rec.update(result=value,passed=value["passed"] is True)
        except Exception as e:
            trace=traceback.extract_tb(e.__traceback__)
            rec.update(error=type(e).__name__,where=[Path(z.filename).name+":"+str(z.lineno) for z in trace[-8:]])
            msg=(str(e).splitlines() or [""])[0]
            if not re.search("password|token|secret|dsn|://|cookie|session_hash|authorization",msg,re.I):
                rec["message"]=msg[:130]
        rec["finish"]=now()
        save(self.out,name+".json",rec)
        self.results[name]=rec["passed"]
        print(name,rec["passed"],rec.get("error",""),rec.get("where",""),rec.get("message",""),flush=True)
        return rec.get("result") if rec["passed"] else None

    def command(self,name,cmd,root):
        def launch():
            log=self.out/(name+".log")
            with log.open("xb") as f:
                job=subprocess.run(cmd,cwd=root,env=clean_env(),stdin=subprocess.DEVNULL,stdout=f,
                                   stderr=subprocess.STDOUT,timeout=250)
            return dict(passed=job.returncode==0,code=job.returncode,log=log.name,sha256=digest(log))
        return self.step(name,launch)


def suite(review,old,dist,archive):
    folder=runtime(review.out.with_name(review.out.name+"-pg18"))
    with instance(folder) as env:
        env.out=review.out
        assert review.step("fixtures",lambda:s1_fixture.prepare(env))
        before=s1_integrity.snapshot(env)
        with serve(env,old,extension=True,tag="baseline-w19",old_dist=dist) as url:
            orig=review.step("old",lambda:s1_http.legacy(env,url))
        assert orig and review.step("functions",lambda:s1_integrity.install(env))
        review.step("direct",lambda:s1_integrity.scoped(env))
        with serve(env,PILOT,extension=True,tag="candidate") as url:
            review.step("http-budget",lambda:s1_http.receipts(env,url,archive))
            review.step("http-timeline",lambda:s1_http.actions(env,url))
            review.step("rbac",lambda:s1_http.boundaries(env,url))
            review.step("screens",lambda:s1_screens.run(env,url))
        def rollback():
            middle=s1_integrity.snapshot(env)
            with serve(env,old,extension=True,tag="restored-w19",old_dist=dist) as url:
                restored=s1_http.legacy(env,url)
            after=s1_integrity.snapshot(env)
            return dict(passed=before==middle==after and orig==restored,before=before,
                        after_candidate=middle,after_rollback=after,w19=restored)
        review.step("rollback",rollback)
        for parents in (4,520):
            review.step(f"scope-{parents}",lambda:s1_scale.measure(env,parents))
    return dict(passed=not (folder/"pg18/postmaster.pid").exists(),database="test_m1",major=18,loopback=True)


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    for key in tuple(os.environ):
        if key.upper().startswith(("PG","RUIYI","W6_","M1_","M3_","LINGXING","XYDC","OPENAI","DEEPSEEK")):
            os.environ.pop(key)
    out,old,dist,archive=[Path(x).resolve() for x in sys.argv[1:]]
    assert not out.exists() and not out.is_relative_to(ROOT) and not out.is_relative_to(old.parent)
    assert not out.with_name(out.name+"-pg18").exists()
    assert git("rev-parse","HEAD")==BASE and archive.name=="w19-switch.json" and archive.is_file()
    before=dict(files=changes(),rollback=previous(old,dist))
    out.mkdir()
    save(out,"before.json",before)
    r=Review(out)
    py=sys.executable
    r.command("typecheck",["node","node_modules/vue-tsc/bin/vue-tsc.js","--noEmit"],UI)
    built=r.command("bundle",["node","node_modules/vite/bin/vite.js","build"],UI)
    if built:
        save(out,"assets.json",assets(UI/"dist"))
    r.command("hygiene",[py,"-B","scripts/check_code_hygiene.py","--base",BASE,
                         "--output",str(out/"scan.json")],ROOT)
    r.command("front",["node","--experimental-strip-types","--test","tests/operations.test.mjs"],UI)
    r.command("unit",[py,"-B","-m","unittest","discover","-s","tests","-p","test_m[13]*.py","-v"],PILOT)
    if built:
        r.step("isolation",lambda:suite(r,old,dist,archive))
    def inventory():
        after=dict(files=changes(),rollback=previous(old,dist))
        save(out,"after.json",after)
        scan=json.loads((out/"scan.json").read_bytes())
        assert after==before and scan["ok"] and not scan["issues"]
        assert {f["name"]:f["sha256"] for f in scan["files"]}==before["files"]
        assert assets(UI/"dist")==json.loads((out/"assets.json").read_bytes())
        return dict(passed=True,changes=len(before["files"]),max_asset=max(
                      f.stat().st_size for f in (UI/"dist").rglob("*") if f.is_file()))
    r.step("inventory",inventory)
    ok=set(r.results)==STEPS and all(r.results.values())
    save(out,"result.json",dict(passed=ok,steps=r.results,end=now(),base=BASE,branch=BRANCH))
    if not ok:
        return 1
    evidence={p.name:digest(p) for p in sorted(out.iterdir()) if p.suffix in (".json",".log",".png")}
    save(out,"s1-certificate.json",dict(receipts=evidence,branch=BRANCH,base=BASE,source=before["files"]))
    print("s1_certificate_sha256="+digest(out/"s1-certificate.json"),flush=True)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
