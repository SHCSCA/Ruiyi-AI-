"""One offline S2.1 verification, clean artifacts outside both trees."""
from pathlib import Path
from hashlib import sha256
import json
import os
import subprocess
import sys
from datetime import datetime,timezone
from unittest.mock import patch

from cluster import ROOT, PILOT, clean_env, instance, serve
from s1_run import runtime,save,assets
import s1_fixture
import s1_integrity
import s21_fixture
import s21_http
import s21_screens
import s21_scale

BASE="6c94fd03d6907d98174adb73936ac1897e492f66"
BRANCH="feature/v3.0-s2.1-terms-review"
UI=PILOT/"frontend"


def git(*params,root=ROOT):
    return subprocess.check_output(["git","--no-optional-locks",*params],cwd=root,env=clean_env()).decode().strip()


def inventory():
    assert git("rev-parse","HEAD")==BASE and git("branch","--show-current")==BRANCH
    assert not git("diff","--no-renames","--diff-filter=D","--name-only",BASE)
    names=set(git("diff","--no-renames","--name-only",BASE).splitlines())
    names.update(git("ls-files","--others","--exclude-standard").splitlines())
    assert names and all(k.startswith(("pilot/","scripts/m1check/s21_")) for k in names)
    files={}
    for k in sorted(names):
        path=ROOT/k
        assert path.resolve()==path and path.is_file()
        blob=path.read_bytes()
        if path.suffix in (".py",".ts",".vue"):
            assert len(blob.splitlines())<=(400 if path.suffix==".vue" else 500),k
        files[k]=dict(sha=sha256(blob).hexdigest(),lines=len(blob.splitlines()))
    return files


def command(out,key,cmd,root):
    with (out/(key+".log")).open("xb") as f:
        process=subprocess.run(cmd,cwd=root,env=clean_env(),stdout=f,stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,timeout=180)
    assert process.returncode==0,key
    print(key,"passed",flush=True)


def run(out,old,dist):
    assert __debug__ and old.name=="pilot" and old.resolve()!=PILOT
    assert git("rev-parse","HEAD",root=old)==BASE
    assert not git("status","--porcelain",root=old)
    assert not out.exists() and not out.is_relative_to(ROOT) and not out.is_relative_to(old.parent)
    old_assets=assets(dist)
    assert len(old_assets)==89
    out.mkdir()
    before=inventory()
    save(out,"sources.json",before)
    command(out,"rules",[sys.executable,"-B","-m","unittest","discover","-s","tests","-p","test_m3*py","-v"],PILOT)
    command(out,"frontend",["node","--experimental-strip-types","--test","src/termsReview/review.test.mjs",
                            "src/termsReview/dailyTrendPlot.test.mjs"],UI)
    command(out,"types",["node","node_modules/vue-tsc/bin/vue-tsc.js","--noEmit"],UI)
    command(out,"bundle",["node","node_modules/vite/bin/vite.js","build"],UI)
    bundle=assets(UI/"dist")
    size=max((UI/"dist"/k).stat().st_size for k in bundle)
    save(out,"assets.json",dict(assets=bundle,max_bytes=size))
    results={}
    def step(name,data):
        save(out,name+".json",data)
        results[name]=data.get("passed",True)
        print(name,results[name],flush=True)
        if name.startswith("scope"):
            print("p95",data["p95_ms"],"errors",data["errors"],flush=True)
    sys.path[:0]=[str(PILOT),str(PILOT/"tests")]
    from test_m3_review_publish import pg_contract
    runtime_dir=runtime(out.with_name(out.name+"-pg18"))
    with instance(runtime_dir) as env,patch("w4_xiyou_client.Source.__init__",
             side_effect=AssertionError("vendor_disabled")) as blocked:
        env.out=out
        step("proofs",pg_contract(env))
        step("w21",s1_fixture.prepare(env))
        step("controls",s1_integrity.install(env))
        step("terms",s21_fixture.fixtures(env))
        prior=s1_integrity.snapshot(env)
        with serve(env,old,extension=True,tag="w21-before",old_dist=dist) as url:
            original=s21_http.legacy(env,url)
            step("before",original)
        step("publish",s21_fixture.install(env))
        with serve(env,PILOT,extension=True,tag="s21") as url:
            step("http",s21_http.run(env,url))
            middle=s21_http.legacy(env,url)
            assert middle==original
            step("screens",s21_screens.run(env,url))
        with serve(env,old,extension=True,tag="w21-after",old_dist=dist) as url:
            restored=s21_http.legacy(env,url)
        after=s1_integrity.snapshot(env)
        step("rollback",dict(passed=prior==after and restored==original==middle,old=original,
                 current=middle,restored=restored,before=prior,after=after))
        for n in (4,520):
            step("scope-"+str(n),s21_scale.run(env,n))
        blocked.assert_not_called()
    stable=before==inventory() and assets(UI/"dist")==bundle and assets(dist)==old_assets
    assert stable and not (runtime_dir/"pg18/postmaster.pid").exists()
    result=dict(base=BASE,branch=BRANCH,passed=all(results.values()),at=datetime.now(timezone.utc),
          stable=stable,stages=results,files=len(before),maximum_asset=size,pg_stopped=True,provider_calls=0)
    save(out,"result.json",result)
    assert result["passed"],"see stage evidence"


if __name__=="__main__":
    for key in tuple(os.environ):
        if key.upper().startswith(("PG","RUIYI","W6_","M1_","M3_","LINGXING","XYDC","XIYOU","OPENAI","DEEPSEEK")):
            os.environ.pop(key)
    run(*(Path(p).resolve() for p in sys.argv[1:]))
