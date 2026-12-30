"""One focused acceptance for a clean pilot candidate. No automatic retries or service writes."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import traceback

from promote import ROOT, ENV, assets, digest, git, need, paths, candidate_parent

LOCAL = ("test_w4_products.Measures", "test_w4_products.ReportLocks", "test_w4_products.SettingsVersions",
         "test_w9_channels.Rules", "test_v6_focus_recheck_rules", "test_v6_focus_recheck.Calendar",
         "test_v6_focus_recheck_closure.Closure", "test_v6_recheck_retry_guards",
         "test_v6_primary", "test_v6_focus_openapi", "test_w11_archive","test_w12_terms",
         "test_w8_parent","test_w4_parent","test_w8_parent_closure","test_w3_monitor","test_w3_evidence",
         "test_w9_collect","test_w12_catalog","test_w5_ads.PublishedAds","test_v6_focus_api_ads.FocusApiAds",
         "test_v6_focus_hour_job","test_v6_focus_hour_roster","test_v6_focus_group_hours.GroupHours",
         "test_v6_midnight_receipts117","test_w12_ads","test_v6_windows_ad_cli","test_v6_schedule",
         "test_v6_focus_channels_ads.ChannelReports","test_v6_focus_target_days.TargetDays",
         "test_v6_annual_native.SelectorContract","test_v6_period_bindings.PeriodScheduler",
         "test_w4_ads","test_w12_search_repair","test_w12_term_proof","test_v6_preview_guards",
         "test_v6_focus_recheck_schedule","test_w14_review_clock")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base",required=True)
    p.add_argument("--previous-merge",help="Exact untagged failed-CI main commit, based on the running tag")
    p.add_argument("--evidence",required=True,type=Path)
    args=p.parse_args()
    folder=args.evidence.resolve(strict=True)
    baseline=args.base
    parent=candidate_parent(baseline,args.previous_merge)
    branch=git("branch","--show-current")
    need(folder.is_dir() and not folder.is_relative_to(ROOT) and not args.evidence.is_symlink(),
         "external evidence required")
    need(branch.startswith(("feature/","hotfix/","fix/","release/")) and git("rev-parse","HEAD")==parent
         and not git("diff","--cached","--name-only"),"candidate changed")
    app=ROOT/"pilot/frontend"
    node=shutil.which("node")
    npm=shutil.which("npm.cmd") or shutil.which("npm")
    need(node and npm and (app/"node_modules/.bin").is_dir(),"frontend dependencies")
    names=paths("diff","--name-only","--no-renames","-z",baseline,"--") | paths(
        "ls-files","--others","--exclude-standard","-z")
    need(names and all(n.startswith(("scripts/","pilot/")) for n in names),"source scope")
    candidate={n:digest(ROOT/n) for n in names}
    events=folder/"acceptance.jsonl"
    receipt=folder/"acceptance.json"
    need(not receipt.exists() and not events.exists(),"acceptance already started")
    with events.open("x"):
        pass
    doc=dict(passed=False,base=baseline,parent=parent,branch=branch,inventory=digest(folder/"collector-baseline.json"))
    need(json.loads((folder/"collector-baseline.json").read_bytes())["base"]==baseline,"unreviewed inputs")

    def record(label,**fields):
        event=dict(at=datetime.now().astimezone().isoformat(),event=label,**fields)
        with events.open("a",encoding="utf-8") as f:
            f.write(json.dumps(event,ensure_ascii=False)+"\n")
        print(json.dumps(event,ensure_ascii=False)[:1000],flush=True)

    def run(label,cmd,cwd=ROOT):
        start=time.monotonic()
        out=folder/(label+".log")
        with out.open("xb") as f:
            result=subprocess.run(cmd,cwd=cwd,env=ENV,stdin=subprocess.DEVNULL,
                                  stdout=f,stderr=subprocess.STDOUT,timeout=360)
        record(label,code=result.returncode,seconds=round(time.monotonic()-start,3))
        return result.returncode==0,out.read_text("utf8",errors="replace")

    record("begin",base=baseline,parent=parent,files=len(names))
    try:
        ok,log=run_units(run)
        doc["python"]=bool(ok and re.search(r"Ran [1-9]\d* tests",log) and log.strip().endswith("OK"))
        ok,log=run("frontend-tests",[node,"--experimental-strip-types","--test","--test-reporter=tap","pilot/frontend/tests/operations.test.mjs"])
        doc["frontend"]=bool(ok and re.search(r"# fail 0\b",log) and re.search(r"# pass [1-9]\d*",log))
        ok,log=run("build",[npm,"run","build"],app)
        doc["build"]=bool(ok and "vue-tsc --noEmit && vite build" in log and "built in " in log and
                  not any(w in log.casefold() for w in ("warning","warn ","dynamically imported by","larger than","error ts")))
        doc["assets"]=assets()
        ok,_=run("hygiene",[sys.executable,"-B","-X","utf8",ROOT/"scripts/check_code_hygiene.py",
                         "--base",baseline,"--output",folder/"hygiene.json"])
        scan=json.loads((folder/"hygiene.json").read_bytes())
        doc["hygiene"]=bool(ok and scan["ok"] and not scan["issues"] and
                  {x["name"]:x["sha256"] for x in scan["files"]}==candidate)
        record("source",python=doc["python"],frontend=doc["frontend"],build=doc["build"],
               hygiene=doc["hygiene"],issues=scan["issues"])
        need(doc["build"] and doc["hygiene"],"invalid package")
        from isolated import transport
        report=transport.run(folder)
        doc["evidence"]=digest(folder/"isolated-result.json")
        doc["tests"]=bool(doc["python"] and doc["frontend"] and report["tests"]["passed"])
        doc["browser"]=report["browser"]["passed"]
        doc["drills"]={name:report["events"].get(name+"_drill",{}).get("passed",False)
                       for name in ("ads","catalog","parent")}
        record("drills",**doc["drills"])
        doc["cleanup"]=report["cleanup"]
        doc["intraday"]=bool(report["events"].get("intraday",{}).get("passed"))
        record("isolated",tests=report["tests"]["count"],browser=doc["browser"],intraday=doc["intraday"],
               cleanup=doc["cleanup"],errors=report["tests"]["errors"],failures=report["tests"]["failures"])
        doc["stable"]=all(digest(ROOT/n)==sha for n,sha in candidate.items()) and doc["assets"]==assets()
        doc["passed"]=bool(report["passed"] and all(doc[k] for k in
                    ("build","hygiene","stable","tests","browser","intraday","cleanup")))
    except Exception as exc:
        record("blocked",kind=type(exc).__name__,frames=[(Path(f.filename).name,f.lineno,f.name)
               for f in traceback.extract_tb(exc.__traceback__)[-7:]])
    finally:
        record("end",passed=doc["passed"])
        with receipt.open("x",encoding="utf8") as f:
            json.dump(doc,f,ensure_ascii=False,indent=2)
    return 0 if doc["passed"] else 1


def run_units(run):
    return run("python",[sys.executable,"-B","-X","utf8","-c",
               "import sys, unittest; sys.path.insert(0,'tests'); unittest.main(module=None)",
               "-v",*LOCAL],ROOT/"pilot")


if __name__=="__main__":
    sys.exit(main())
