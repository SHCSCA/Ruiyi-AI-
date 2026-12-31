"""Bind M1 maintenance acceptance to both the Git merge parent and the deployed rollback build."""
from hashlib import sha256
from pathlib import PurePosixPath
import json
import re
from zipfile import ZipFile

from promote import ROOT, DIST, digest, git, need, paths
from m1_certificate import CHECKS, _blobs, _changes, _evidence, regular, UNITS
from m1_version import binding, number, prior_commit, validate

BRANCH = git("branch","--show-current")
TAG = BRANCH.removeprefix("hotfix/")
PRIOR = binding(TAG)["prior"]
PATCH = number(TAG)
# Existing rollback pins remain fixed independently of Git HEAD and the local frontend dist.
PINS = {
    1: ("b2524099af9be20257773635090b4e85116d8479","9b57b9f6aba4ac067732b15d81c68aaccbe50a61",
        86,"6cb9d8bf456be7d24a96bca36028302698fa46c0d63578aab80b0138f2cd574c"),
    2: ("7dafab6603e2c58dcf8c487ea1f3b1aa4f7e659c","b20768d8eea0b416d1a208fc89ac975ad1cb4644",
        88,"ebb85441c5d2b573b56042b32576edcb59d5b534c2d57478ec1e45d7622f3b5c"),
}
PRIOR_COMMIT = git("rev-parse","refs/tags/"+PRIOR+"^{commit}")
OLD_TREE = git("rev-parse",PRIOR_COMMIT+"^{tree}")
TOOL_MERGE = "c5d23928e2f644665e13cc7416fc60c7ac8253c1"
TOOL_COMMIT = "983203ec09482ec9bc42d882d30e508840697d3f"
BASE = TOOL_MERGE if PATCH==2 else PRIOR_COMMIT
INDEX = "m11-certificate.json"
STEPS = CHECKS | {"isolation","ui11"}
COMMANDS = {"typecheck":"types","bundle":"bundle","source":"source","front":"front","rules":"rules"}
if PATCH==3:
    STEPS |= {"deploy","diag"}
    COMMANDS["deploy"]="deploy"
RECEIPTS = {n+".json" for n in STEPS} | {n+".log" for n in COMMANDS.values()} | {
    "before.json", "after.json", "result.json", "hygiene.json", "assets.json",
    "baseline-web.log", "m1-web.log", "rollback-web.log",
}

if PATCH==3:
    RECEIPTS.add("w18-restored.log")


def s0_evidence(result):
    diag=result["diag"]
    catalog=diag["diagnostic"]
    need(all(diag[k] is True for k in ("passed","forced_rls","lock_skip","write_rollback","identity_skip",
         "denied_read")) and (diag["diag_rows"],diag["observations"],diag["cost_rows"])==(4,8,4)
         and catalog["table"]=="w4.xiyou_daily_diag" and catalog["owner"]=="postgres"
         and catalog["force_rls"] is True and catalog["acl"]=="ruiyi_pc_app:INSERT"
         and 0<diag["table_bytes"]==catalog["bytes"]<catalog["budget_bytes"]==4194304
         and re.fullmatch("[a-f0-9]{64}",catalog["signature"]),"diagnostic durability and privileges")
    rollback=result["rollback"]
    need(rollback["heads"]==dict(passed=True,old_empty="waiting",current_empty="normal",same_key=True,
         same_real_p0=True) and re.fullmatch("[a-f0-9]{64}",rollback["diagnostic_sha256"])
         and rollback["w18"]==dict(result["baseline"],enabled=True),"live W18 rollback with W19 proofs")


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


def lineage():
    need(BRANCH==binding(TAG)["branch"] and git("branch","--show-current")==BRANCH and
         git("rev-parse","refs/tags/"+PRIOR+"^{commit}")==PRIOR_COMMIT and
         git("rev-parse",PRIOR_COMMIT+"^{tree}")==OLD_TREE,"prior tag or branch drift")
    if PATCH in PINS:
        need(PINS[PATCH][:2]==(PRIOR_COMMIT,OLD_TREE),"prior deployment pin")
    if BASE!=PRIOR_COMMIT:
        approved={"scripts/release/"+n for n in ("m1_units.py","m11_rollout.py","test_m11_units.py")}
        need(PATCH==2 and BASE==TOOL_MERGE and
             git("show","-s","--format=%P",BASE)==PRIOR_COMMIT+" "+TOOL_COMMIT and
             git("show","-s","--format=%P",TOOL_COMMIT)==PRIOR_COMMIT and
             git("rev-parse",BASE+"^{tree}")==git("rev-parse",TOOL_COMMIT+"^{tree}") and
             _changes(PRIOR_COMMIT,BASE)==approved,"unapproved deployment-to-main changes")


def rollback_assets(old,files):
    if PATCH in PINS:
        need((len(files),map_digest(files))==PINS[PATCH][2:],"rollback frontend drift")
        return {}
    # Subsequent maintenance versions compare previous tag evidence and the archive's
    # release.json digest against the actual deployed collector inventory.
    folder=old.parent.parent
    info=read(folder,"release-info.json")
    refs=read(folder,"refs.json")
    bundle=folder/"packages"/(PRIOR+".zip")
    need(refs["refs/tags/"+PRIOR]==refs["refs/heads/main"]==PRIOR_COMMIT and
         info["sha256"]==digest(bundle) and info["version"]==PRIOR,"prior acceptance package")
    with ZipFile(bundle) as archive:
        raw=archive.read("release.json")
        data=json.loads(raw)
        expected=data["files"]
        need(data["version"]==PRIOR and data["commit"]==info["commit"]==PRIOR_COMMIT and
             data["source_tree"]==info["source_tree"]==OLD_TREE and
             files=={n.removeprefix("frontend/dist/"):v for n,v in expected.items()
                     if n.startswith("frontend/dist/")} and
             all(sha256(archive.read(n)).hexdigest()==v for n,v in expected.items()),
             "prior asset or manifest drift")
    return dict(rollback_manifest=sha256(raw).hexdigest())


def current(*,committed=False):
    lineage()
    head=git("rev-parse","HEAD")
    if committed or head!=BASE:
        need(git("show","-s","--format=%P",head)==BASE and not git("status","--porcelain"),
             "expected a clean single-commit M1 maintenance candidate")
    tracked=paths("diff","--name-only","--no-renames","-z",BASE,"--")
    names=tracked|paths("ls-files","--others","--exclude-standard","-z")
    need(names and all(regular(PurePosixPath(n)) and
         (n.startswith(("pilot/","scripts/")) or n in UNITS) and
         not n.startswith(("pilot/frontend/dist/","pilot/frontend/node_modules/")) for n in names),
         "M1 maintenance source scope")
    if PATCH==3:
        import s0_diag
        allowed={"m1_eval.py","m1_proof.py","m1_spend_evidence.py","tests/test_m1_spend.py",
                 "tests/test_m1_rank.py","w4_cache_job.py","w4_rank_diag.py","w4_rank_diag.sql",
                 "xiyou_rank_history.py"}
        need(BASE==s0_diag.PRIOR_COMMIT and {n for n in names if not n.startswith(
             ("scripts/m1check/","scripts/release/"))}=={"pilot/"+file for file in allowed}
             and all(sha256((ROOT/"pilot"/name).read_bytes().replace(b"\r\n",b"\n")).hexdigest()==pin
                     for name,pin in s0_diag.AFTER.items()),"W19 pilot files or ranking code changed")
    return dict(head=head,base=BASE,branch=BRANCH,files={n:digest(ROOT/n) for n in sorted(names)})


def capture(old,old_dist):
    need(old.name=="pilot" and old!=ROOT/"pilot" and old_dist!=DIST and
         git("rev-parse","HEAD",repo=old)==PRIOR_COMMIT and not git("status","--porcelain",repo=old),
         "prior rollback checkout is not clean")
    files=dist_hashes(old_dist)
    return dict(current(),rollback_tree=OLD_TREE,rollback_assets=map_digest(files),**rollback_assets(old,files))


def evidence(out):
    report=read(out,"result.json")
    need(report["base"]==BASE and report["version"]==TAG and report["passed"] is True and
         set(report["steps"])==STEPS and all(v is True for v in report["steps"].values()),
         "incomplete M1 maintenance acceptance")
    return stage_evidence(out)


def stage_evidence(out):
    records={key:read(out,key+".json") for key in STEPS}
    need(all(v["passed"] is True and v["start"]<=v["finish"] for v in records.values()),"M1 maintenance step result")
    result={key:v["result"] for key,v in records.items()}
    for key,fn in COMMANDS.items():
        gate=result[key]
        need(gate["passed"] is True and gate["code"]==0 and gate["log"]==fn+".log"
             and gate["sha256"]==digest(out/gate["log"]),"M1 maintenance command evidence "+key)
    _evidence(result)
    if PATCH==3:
        s0_evidence(result)
    access=result["access"]
    need((access["waiting_scope"],access["waiting_remaining"],access["category_hits"])==(5,2,2),
         "M1 maintenance scoped health or category gate")
    need(result["isolation"]["stopped"] is True and result["isolation"]["pg_major"]==18 and
         result["baseline"]["summary_http"]==200 and result["baseline"]["enabled"] is False,
         "prior rollback or shutdown evidence")
    need(result["ui11"]["passed"] is True and not result["ui11"].get("blocked")
         and not result["ui11"].get("issues"),"M1 maintenance UI evidence")
    ui=result["browser"]
    need(ui["checks"]["matrix"]["cells"]==168 and ui["checks"]["detail"]["bars"]==30 and
         ui["checks"]["login_restore"]["restored"] and ui["checks"]["scene"]["returned"] and
         ui["checks"]["scope"]["modes"]==3 and not ui["blocked"],"M1 maintenance browser coverage")
    extra=result["ui11"]
    need(extra["network"].get("login")==1 and
         all(v["passed"] is True for v in extra["checks"].values()) and
         all(s["overflow"]==0 and s["dialogs"]<=1 for s in extra["screenshots"]),"M1 maintenance interactions")
    for screen in ("1540-light","1280-dark","820-light"):
        sync=extra["checks"]["sync_"+screen]
        need(sync["accounted"]+sync["unlisted"]==sync["total"] and
             extra["checks"]["picker_"+screen]["passed"] and
             extra["checks"]["overrides_"+screen]["passed"],"M1 maintenance product or sync coverage")
    need(result["rollback"]["extension_after"]["tables"]==13 and
         re.fullmatch("[a-f0-9]{64}",result["rollback"]["extension_after"]["rows_sha256"]),
         "M1 maintenance durable rollback evidence")
    files={s["file"] for s in ui["screenshots"]+extra["screenshots"]}
    if PATCH>=2:
        rollover=extra["rollover"]
        images=rollover["screens"]
        need(all(rollover[k] is True for k in ("passed","simulated","restored")) and
             isinstance(images,list) and images and len(set(images))==len(images) and
             all(isinstance(n,str) and n.endswith(".png") and regular(PurePosixPath(n))
                 and (out/n).read_bytes()[:8]==b"\x89PNG\r\n\x1a\n" for n in images),
             "missing rollover or restoration evidence")
        files.update(images)
    required={"center-"+str(width)+"-"+tone+".png" for width in (1280,1540) for tone in ("light","dark")}
    need(required<=files and all(regular(PurePosixPath(f)) and (out/f).stat().st_size>0 for f in files),
         "M1 maintenance screenshot coverage")
    return files


def review(out):
    initial=read(out,"before.json")
    need(initial==read(out,"after.json") and initial["base"]==BASE and initial["branch"]==BRANCH
         and initial["rollback_tree"]==OLD_TREE and
         (initial["rollback_assets"]==PINS[PATCH][3] if PATCH in PINS else
          re.fullmatch("[0-9a-f]{64}",initial["rollback_manifest"])),
         "M1 maintenance source changed during review")
    bundle=read(out,"assets.json")
    need(bundle==dist_hashes(DIST),"M1 maintenance accepted assets changed")
    scan=read(out,"hygiene.json")
    need(scan["baseline"]==BASE and scan["ok"] is True and not scan["issues"] and
         scan["assets"]==len(bundle) and len(initial["files"])==len(scan["files"]) and
         initial["files"]=={r["name"]:r["sha256"] for r in scan["files"]},"M1 maintenance hygiene mismatch")
    return initial


def seal(out):
    files=evidence(out)
    initial=review(out)
    pictures={p.relative_to(out).as_posix() for p in out.rglob("*.png") if p.is_file()}
    need(files<=pictures,"M1 maintenance missing browser evidence")
    checksums={name:digest(out/name) for name in sorted(RECEIPTS|pictures)}
    save(out,INDEX,dict(version=TAG,base=BASE,branch=BRANCH,checked_head=initial["head"],
                        receipts=checksums,source=map_digest(initial["files"])))
    return digest(out/INDEX)


def configuration(cfg):
    validate(cfg)
    lineage()
    need((cfg["base"],cfg["version"],cfg["prior"],cfg["branch"])==(BASE,TAG,PRIOR,BRANCH)
         and prior_commit(cfg)==PRIOR_COMMIT,"invalid maintenance release identity")


def collector(out):
    receipt=read(out,"collector-baseline.json")
    need(receipt["base"]==PRIOR_COMMIT and set(receipt["files"])=={"parent","hour","sp","channels"},
         "deployed inventory scope")
    for items in receipt["files"].values():
        need(isinstance(items,dict) and items and all(regular(PurePosixPath(n))
             and re.fullmatch("[a-f0-9]{64}",v) for n,v in items.items()),"prior inventory details")
        if PATCH>=2:
            manifest=("e013f3f929396a8235f8b5f8e005c531e162d5ff6ba64746adb4fddcd923f428"
                      if PATCH==2 else read(out,"before.json")["rollback_manifest"])
            need(items["release.json"]==manifest,"prior package inventory mismatch")
    return digest(out/"collector-baseline.json")


def accepted(p):
    configuration(p.cfg)
    out=p.out
    pin=p.cfg["certificate_sha256"]
    need(digest(out/INDEX)==pin,"M1 maintenance certificate digest mismatch")
    index=read(out,INDEX)
    entries=index["receipts"]
    need((index["base"],index["version"],index["branch"])==(BASE,TAG,BRANCH) and
         RECEIPTS<=entries.keys() and all(regular(PurePosixPath(n)) and
         (n in RECEIPTS or n.endswith(".png")) and digest(out/n)==v for n,v in entries.items()),
         "M1 maintenance receipt changed")
    need(evidence(out)<=entries.keys(),"M1 maintenance unindexed UI evidence")
    original=review(out)
    now=current(committed=True)
    head=now["head"]
    files=now["files"]
    need(index["checked_head"]==original["head"] and original["head"] in (BASE,head) and
         files==original["files"] and index["source"]==map_digest(files) and
         _changes(BASE,head)==files.keys(),"M1 maintenance tree changed after acceptance")
    for name,raw in _blobs(head,files):
        need(raw.replace(b"\r\n",b"\n")== (ROOT/name).read_bytes().replace(b"\r\n",b"\n"),
             "M1 maintenance candidate Git content mismatch")
    inventory=collector(out)
    need(inventory==p.cfg["inventory_sha256"],"prior inventory changed")
    return sorted(files),dict(reviewed=head,certificate_sha256=pin,inventory=inventory,
                              hygiene=entries["hygiene.json"],source_files_sha256=index["source"])
