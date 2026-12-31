"""One fresh isolated S1.1 acceptance. No deployment, vendor client or existing database."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import traceback
from unittest.mock import patch
from zipfile import ZipFile

from cluster import ROOT,PILOT,instance,serve
from s1_run import Review,assets,digest,git,now,runtime,save
import x11_fixture as fixtures
import x11_project as projection
import x11_faults
import x11_screens

BRANCH="feature/v3.0-s1.1-xiyou-rank-fix"
BASE="e33ffdac606ea8863938e68e68a8b35816de8a4e"
TREE="6cc30478ba788b9063f368369761573cc68d716f"
PACKAGE="d656106391e1cbce0853e74565140dceaad1a082ea074b1c2556671fba49097d"
UI=PILOT/"frontend"
STAGES={"typecheck","bundle","hygiene","unit","front","fixture","w20-project","w20-web","migration",
        "failures","rolling","repair","corrected","nonregression","alerts","http","screens",
        "rollback","isolation","inventory"}
TESTS=["test_m1_rank","test_m11_access.RankSlots","test_w4_protection.CacheEvidence",
       "test_w8_rank.Ranking","test_xiyou_rank_history","test_s11_projection","test_s11_window","test_s11_repair"]


def changes():
    assert git("branch","--show-current")==BRANCH
    assert git("rev-parse","refs/tags/v3.0.0^{commit}")==BASE and git("rev-parse",BASE+"^{tree}")==TREE
    assert not git("diff","--no-renames","--diff-filter=D","--name-only",BASE)
    assert not git("diff","--cached","--name-only")
    files=set(git("ls-files","--others","--exclude-standard").splitlines())
    files.update(git("diff","--name-only",BASE).splitlines())
    for f in files:
        p=ROOT/f
        assert p.resolve(strict=True)==p and p.is_file() and not p.is_symlink()
        assert f.startswith(("scripts/m1check/x11_","pilot/tests/test_s11_","pilot/frontend/src/",
                             "pilot/w4_rank_","pilot/w5_rank_")) or f in {
                "scripts/m1check/cluster.py","scripts/m1check/seed.py","pilot/frontend/tests/operations.test.mjs",
                "pilot/m1_source_daily.py","pilot/tests/test_m1_rank.py","pilot/w4_cache_job.py",
                "pilot/w4_keywords.py","pilot/w5_publish.py","pilot/w8_keywords.py",
                "pilot/w8_rank_backfill.py","pilot/xiyou_rank_history.py"},f
        if p.suffix in (".ts",".py",".vue"):
            assert len(p.read_bytes().splitlines())<=(400 if p.suffix==".vue" else 500)
        if p.suffix==".sql":
            assert p.name in ("w4_rank_attempt.sql","w5_rank_query.sql")
            assert not re.search(r"\b(DROP|TRUNCATE TABLE|DELETE FROM)\b",p.read_text("utf8"),re.I)
    return {n:digest(ROOT/n) for n in sorted(files)}


def capture(old,dist):
    assert old.name=="pilot" and old!=PILOT and dist!=UI/"dist"
    assert git("rev-parse","HEAD",root=old)==BASE and not git("status","--porcelain",root=old)
    package=old.parent.parent/"packages"/"v3.0.0.zip"
    assert digest(package)==PACKAGE
    with ZipFile(package) as z:
        import hashlib
        info=json.loads(z.read("release.json"))
        assert info["commit"]==BASE and info["source_tree"]==TREE and len(info["files"])==636
        assert all(hashlib.sha256(z.read(n)).hexdigest()==v for n,v in info["files"].items())
        assert assets(dist)=={k.removeprefix("frontend/dist/"):v for k,v in info["files"].items()
                             if k.startswith("frontend/dist/")}
    return dict(files=changes(),base=BASE,previous_tree=TREE,previous_package=PACKAGE)


class Acceptance(Review):
    def step(self,name,callback):
        assert name in STAGES and name not in self.results
        rec=dict(start=now(),passed=False)
        try:
            value=callback()
            rec.update(result=value,passed=value["passed"] is True)
        except Exception as exc:
            trace=traceback.extract_tb(exc.__traceback__)
            rec.update(error=type(exc).__name__,where=[Path(z.filename).name+":"+str(z.lineno) for z in trace[-9:]])
            msg=(str(exc).splitlines() or [""])[0]
            if not re.search("password|secret|dsn|://|cookie|session_hash|authorization|token",msg,re.I):
                rec["message"]=msg[:135]
        rec["finish"]=now()
        save(self.out,name+".json",rec)
        self.results[name]=rec["passed"]
        print(name,rec["passed"],rec.get("error",""),rec.get("where",""),rec.get("message",""),flush=True)
        return rec.get("result") if rec["passed"] else None


def suite(r,old,dist):
    pg=runtime(r.out.with_name(r.out.name+"-pg18"))
    sys.path[:0]=[str(PILOT),str(PILOT/"tests")]
    with instance(pg,fixture_day=fixtures.D2+fixtures.DAY) as env, \
            patch("w4_xiyou_client.Source.__init__",side_effect=AssertionError("vendor_disabled")) as blocked:
        env.out=r.out
        assert r.step("fixture",lambda:fixtures.prepare(env))
        old_proj=r.step("w20-project",lambda:projection.old_head(env,old))
        assert old_proj
        with serve(env,old,extension=True,tag="w20-before",old_dist=dist) as url:
            original=r.step("w20-web",lambda:projection.lookup(env,url,False,False))
        assert original
        assert r.step("migration",lambda:fixtures.migrate(env))
        r.step("failures",lambda:x11_faults.failures(env))
        r.step("rolling",lambda:x11_faults.rolling(env))
        assert r.step("repair",lambda:fixtures.repair(env))
        first=r.step("corrected",lambda:projection.corrected(env))
        assert first and first["key"]!=old_proj["key"]
        assert r.step("nonregression",lambda:projection.no_regression(env))
        r.step("alerts",lambda:projection.alerts(env))
        prior=projection.snapshot(env)
        with serve(env,PILOT,extension=True,tag="s11-web") as url:
            r.step("http",lambda:projection.lookup(env,url,True,True))
            r.step("screens",lambda:x11_screens.run(env,url))
        def rollback():
            middle=projection.snapshot(env)
            with serve(env,old,extension=True,tag="w20-after",old_dist=dist) as url:
                restored=projection.lookup(env,url,False,True)
            after=projection.snapshot(env)
            return dict(passed=prior==middle==after and restored["passed"],
                        original=original,restored=restored,before=prior,after_candidate=middle,after_old=after)
        r.step("rollback",rollback)
        blocked.assert_not_called()
    return dict(passed=not (pg/"pg18/postmaster.pid").exists(),pg_major=18,loopback=True,
                applications=["W20","S1.1","W20"],vendor_client_initializations=0)


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    for key in tuple(os.environ):
        if key.upper().startswith(("PG","RUIYI","W6_","M1_","M3_","LINGXING","XYDC","XIYOU","OPENAI","DEEPSEEK")):
            os.environ.pop(key)
    out,old,dist=[Path(a).resolve() for a in sys.argv[1:]]
    assert not out.exists() and not out.is_relative_to(ROOT) and not out.is_relative_to(old.parent)
    assert not out.with_name(out.name+"-pg18").exists()
    assert git("rev-parse","HEAD")==BASE
    before=capture(old,dist)
    out.mkdir()
    save(out,"before.json",before)
    r=Acceptance(out)
    py=sys.executable
    r.command("typecheck",["node","node_modules/vue-tsc/bin/vue-tsc.js","--noEmit"],UI)
    built=r.command("bundle",["node","node_modules/vite/bin/vite.js","build"],UI)
    if built:
        save(out,"assets.json",assets(UI/"dist"))
    r.command("hygiene",[py,"-B","scripts/check_code_hygiene.py","--base",BASE,
                         "--output",str(out/"scan.json")],ROOT)
    r.command("front",["node","--experimental-strip-types","--test","tests/operations.test.mjs"],UI)
    r.command("unit",[py,"-B","-c","import sys,unittest;sys.path.insert(0,'tests');unittest.main(module=None)",
                      "-v",*TESTS],PILOT)
    if built:
        r.step("isolation",lambda:suite(r,old,dist))
    def inventory():
        after=capture(old,dist)
        save(out,"after.json",after)
        scan=json.loads((out/"scan.json").read_bytes())
        assert after==before and scan["ok"] and not scan["issues"]
        assert {f["name"]:f["sha256"] for f in scan["files"]}==before["files"]
        current=assets(UI/"dist")
        assert current==json.loads((out/"assets.json").read_bytes())
        return dict(passed=True,files=len(before["files"]),assets=len(current),
                    max_asset=max((UI/"dist"/k).stat().st_size for k in current))
    r.step("inventory",inventory)
    ok=set(r.results)==STAGES and all(r.results.values())
    save(out,"result.json",dict(passed=ok,steps=r.results,end=now(),base=BASE,branch=BRANCH))
    if not ok:
        return 1
    evidence={p.name:digest(p) for p in sorted(out.iterdir()) if p.suffix in (".json",".log",".png")}
    save(out,"s11-certificate.json",dict(receipts=evidence,branch=BRANCH,base=BASE,source=before["files"]))
    print("s11_certificate_sha256="+digest(out/"s11-certificate.json"),flush=True)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
