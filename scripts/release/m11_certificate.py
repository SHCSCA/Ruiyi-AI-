"""Verify the one W17 acceptance directory against actual source and old/new dist files."""
from hashlib import sha256
from pathlib import PurePosixPath
import json
import re

from promote import ROOT, DIST, digest, git, need, paths
from m1_certificate import CHECKS, _blobs, _changes, _evidence, regular, UNITS

TAG = "v2.0.1-m1"
BASE = "b2524099af9be20257773635090b4e85116d8479"
PRIOR = "v2.0.0-m1"
BRANCH = "hotfix/v2.0.1-m1"
OLD_TREE = "9b57b9f6aba4ac067732b15d81c68aaccbe50a61"
# SHA-256 of the sorted relative-path -> SHA-256 map of the W16 verified Vite bundle.
OLD_DIST = "6cb9d8bf456be7d24a96bca36028302698fa46c0d63578aab80b0138f2cd574c"
INDEX = "m11-certificate.json"
STEPS = CHECKS | {"isolation","ui11"}
COMMANDS = {"typecheck":"types","bundle":"bundle","source":"source","front":"front","rules":"rules"}
RECEIPTS = {n+".json" for n in STEPS} | {n+".log" for n in COMMANDS.values()} | {
    "before.json", "after.json", "result.json", "hygiene.json", "assets.json",
    "baseline-web.log", "m1-web.log", "rollback-web.log",
}


def map_digest(data):
    return sha256(json.dumps(data,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def read(out,name):
    path=out/name
    need(regular(PurePosixPath(name)) and path.resolve(strict=True)==path
         and path.is_file() and not path.is_symlink(),"unsafe acceptance path")
    return json.loads(path.read_bytes())


def save(out,name,data):
    with (out/name).open("x",encoding="utf-8") as f:
        json.dump(data,f,ensure_ascii=False,indent=2,sort_keys=True,default=str)


def dist_hashes(folder):
    table={f.relative_to(folder).as_posix():digest(f) for f in folder.rglob("*") if f.is_file()}
    need({"index.html",".vite/manifest.json"}<=table.keys() and any(k.endswith(".js") for k in table)
         and all((folder/n).stat().st_size<=500_000 for n in table),"missing or oversized Vite bundle")
    return table


def current(*,committed=False):
    need(git("branch","--show-current")==BRANCH and
         git("rev-parse","refs/tags/"+PRIOR+"^{commit}")==BASE and
         git("rev-parse",BASE+"^{tree}")==OLD_TREE,"W16 base or branch drift")
    head=git("rev-parse","HEAD")
    if committed or head!=BASE:
        need(git("show","-s","--format=%P",head)==BASE and not git("status","--porcelain"),
             "expected a clean single-commit W17 candidate")
    tracked=paths("diff","--name-only","--no-renames","-z",BASE,"--")
    names=tracked|paths("ls-files","--others","--exclude-standard","-z")
    need(names and all(regular(PurePosixPath(n)) and
         (n.startswith(("pilot/","scripts/")) or n in UNITS) and
         not n.startswith(("pilot/frontend/dist/","pilot/frontend/node_modules/")) for n in names),
         "W17 source scope")
    return dict(head=head,base=BASE,branch=BRANCH,files={n:digest(ROOT/n) for n in sorted(names)})


def capture(old,old_dist):
    need(old.name=="pilot" and old!=ROOT/"pilot" and old_dist!=DIST and
         git("rev-parse","HEAD",repo=old)==BASE and not git("status","--porcelain",repo=old),
         "W16 rollback checkout is not clean")
    files=dist_hashes(old_dist)
    need(len(files)==86 and map_digest(files)==OLD_DIST,"W16 rollback frontend drift")
    return dict(current(),rollback_tree=OLD_TREE,rollback_assets=map_digest(files))


def evidence(out):
    report=read(out,"result.json")
    need(report["base"]==BASE and report["version"]==TAG and report["passed"] is True and
         set(report["steps"])==STEPS and all(v is True for v in report["steps"].values()),
         "incomplete W17 acceptance")
    return stage_evidence(out)


def stage_evidence(out):
    records={key:read(out,key+".json") for key in STEPS}
    need(all(v["passed"] is True and v["start"]<=v["finish"] for v in records.values()),"W17 step result")
    result={key:v["result"] for key,v in records.items()}
    for key,fn in COMMANDS.items():
        gate=result[key]
        need(gate["passed"] is True and gate["code"]==0 and gate["log"]==fn+".log"
             and gate["sha256"]==digest(out/gate["log"]),"W17 command evidence "+key)
    _evidence(result)
    access=result["access"]
    need((access["waiting_scope"],access["waiting_remaining"],access["category_hits"])==(5,2,2),
         "W17 scoped health or category gate")
    need(result["isolation"]["stopped"] is True and result["isolation"]["pg_major"]==18 and
         result["baseline"]["summary_http"]==200 and result["baseline"]["enabled"] is False,
         "W16 rollback or shutdown evidence")
    need(result["ui11"]["passed"] is True and not result["ui11"].get("blocked")
         and not result["ui11"].get("issues"),"W17 UI evidence")
    ui=result["browser"]
    need(ui["checks"]["matrix"]["cells"]==168 and ui["checks"]["detail"]["bars"]==30 and
         ui["checks"]["login_restore"]["restored"] and ui["checks"]["scene"]["returned"] and
         ui["checks"]["scope"]["modes"]==3 and not ui["blocked"],"W17 browser coverage")
    extra=result["ui11"]
    need(extra["network"].get("login")==1 and
         all(v["passed"] is True for v in extra["checks"].values()) and
         all(s["overflow"]==0 and s["dialogs"]<=1 for s in extra["screenshots"]),"W17 interactions")
    for screen in ("1540-light","1280-dark","820-light"):
        sync=extra["checks"]["sync_"+screen]
        need(sync["accounted"]+sync["unlisted"]==sync["total"] and
             extra["checks"]["picker_"+screen]["passed"] and
             extra["checks"]["overrides_"+screen]["passed"],"W17 product or sync coverage")
    need(result["rollback"]["extension_after"]["tables"]==13 and
         re.fullmatch("[a-f0-9]{64}",result["rollback"]["extension_after"]["rows_sha256"]),
         "W17 durable rollback evidence")
    files={s["file"] for s in ui["screenshots"]+extra["screenshots"]}
    required={"center-"+str(width)+"-"+tone+".png" for width in (1280,1540) for tone in ("light","dark")}
    need(required<=files and all(regular(PurePosixPath(f)) and (out/f).stat().st_size>0 for f in files),
         "W17 screenshot coverage")
    return files


def review(out):
    initial=read(out,"before.json")
    need(initial==read(out,"after.json") and initial["base"]==BASE and initial["branch"]==BRANCH
         and initial["rollback_tree"]==OLD_TREE and initial["rollback_assets"]==OLD_DIST,
         "W17 source changed during review")
    bundle=read(out,"assets.json")
    need(bundle==dist_hashes(DIST),"W17 accepted assets changed")
    scan=read(out,"hygiene.json")
    need(scan["baseline"]==BASE and scan["ok"] is True and not scan["issues"] and
         scan["assets"]==len(bundle) and len(initial["files"])==len(scan["files"]) and
         initial["files"]=={r["name"]:r["sha256"] for r in scan["files"]},"W17 hygiene mismatch")
    return initial


def seal(out):
    files=evidence(out)
    initial=review(out)
    pictures={p.relative_to(out).as_posix() for p in out.rglob("*.png") if p.is_file()}
    need(files<=pictures,"W17 missing browser evidence")
    checksums={name:digest(out/name) for name in sorted(RECEIPTS|pictures)}
    save(out,INDEX,dict(version=TAG,base=BASE,branch=BRANCH,checked_head=initial["head"],
                        receipts=checksums,source=map_digest(initial["files"])))
    return digest(out/INDEX)


def configuration(cfg):
    need((cfg["base"],cfg["version"],cfg["prior"],cfg["branch"])==(BASE,TAG,PRIOR,BRANCH)
         and (cfg["lane"],cfg["port"],cfg["prior_lane"],cfg["prior_port"])==
             ("ruiyi-w17",18777,"ruiyi-w16",18776)
         and len(cfg["intervals"])==2 and not any(cfg.get(k) for k in ("november","december","review_day"))
         and all(re.fullmatch("[a-f0-9]{64}",cfg.get(k) or "") for k in
                 ("certificate_sha256","inventory_sha256")),"invalid W17 release identity")


def collector(out):
    receipt=read(out,"collector-baseline.json")
    need(receipt["base"]==BASE and set(receipt["files"])=={"parent","hour","sp","channels"},
         "W16 deployed inventory scope")
    for items in receipt["files"].values():
        need(isinstance(items,dict) and items and all(regular(PurePosixPath(n))
             and re.fullmatch("[a-f0-9]{64}",v) for n,v in items.items()),"W16 inventory details")
    return digest(out/"collector-baseline.json")


def accepted(p):
    configuration(p.cfg)
    out=p.out
    pin=p.cfg["certificate_sha256"]
    need(digest(out/INDEX)==pin,"W17 certificate digest mismatch")
    index=read(out,INDEX)
    entries=index["receipts"]
    need((index["base"],index["version"],index["branch"])==(BASE,TAG,BRANCH) and
         RECEIPTS<=entries.keys() and all(regular(PurePosixPath(n)) and
         (n in RECEIPTS or n.endswith(".png")) and digest(out/n)==v for n,v in entries.items()),
         "W17 receipt changed")
    need(evidence(out)<=entries.keys(),"W17 unindexed UI evidence")
    original=review(out)
    now=current(committed=True)
    head=now["head"]
    files=now["files"]
    need(index["checked_head"]==original["head"] and original["head"] in (BASE,head) and
         files==original["files"] and index["source"]==map_digest(files) and
         _changes(BASE,head)==files.keys(),"W17 tree changed after acceptance")
    for name,raw in _blobs(head,files):
        need(raw.replace(b"\r\n",b"\n")== (ROOT/name).read_bytes().replace(b"\r\n",b"\n"),
             "W17 candidate Git content mismatch")
    inventory=collector(out)
    need(inventory==p.cfg["inventory_sha256"],"W16 inventory changed")
    return sorted(files),dict(reviewed=head,certificate_sha256=pin,inventory=inventory,
                              hygiene=entries["hygiene.json"],source_files_sha256=index["source"])
