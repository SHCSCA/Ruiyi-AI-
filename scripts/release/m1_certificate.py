"""Read the original M1 evidence in place; no legacy acceptance data is generated.

This gate applies to a single reviewed feature commit plus one tooling-only
child. Its first parent in the release merge remains the deployed W14 commit.
"""
from hashlib import sha256
import io
import json
from pathlib import PurePosixPath
import re
import subprocess

from promote import DIST, ENV, ROOT, assets, digest, git, git_bytes, need, paths

TAG = "v2.0.0-m1"
PRIOR = "v1.2.4-hotfix.3"
BRANCH = "feature/v2.0-m1-alerts"
BASE = "8fcaec181254eedc965997f607f4d7690bd645bd"
REVIEWED = "b8cbe1d74d46824e456c4b2a546502cbe74def60"
TREE = "40c5c0c8a7499e169c17f9c828ccf876ee3ac39d"
FOLDER = "V2.0-M1验收/"
INDEX = FOLDER + "sha256.json"
CERT_SHA = "c4125a86f5654783d6b7ffb1bc579471dc0da11268b2dacf23e30738683c41a3"
UNITS = {"deploy/alerts/stop.sh"} | {
    "deploy/alerts/ruiyi-alert-"+worker+"."+kind
    for worker in ("project","eval") for kind in ("service","timer")
}
CHECKS = {"typecheck","bundle","source","front","rules","projection","scope-4",
          "scope-520","baseline","access","configuration","load_web","browser","rollback"}


def regular(path):
    return (not path.is_absolute() and ".." not in path.parts and "\\" not in str(path)
            and ":" not in str(path) and ".private." not in str(path))


def _certificate(out):
    """Pin the external manifest before trusting any relative path in it."""
    index = out/INDEX
    need(digest(index)==CERT_SHA, "unknown M1 certificate")
    manifest = json.loads(index.read_bytes())
    need(isinstance(manifest,dict) and len(manifest)==53, "M1 evidence count")
    check_files = {}
    for name, expected in manifest.items():
        path = PurePosixPath(name)
        need(regular(path) and path.as_posix()==name and digest(out/name)==expected, "M1 evidence drift")
        if name.startswith(FOLDER) and name.endswith(".json") and "/history/" not in name:
            raw = (out/name).read_bytes()
            need(sha256(raw).hexdigest()==expected,"M1 evidence changed during read")
            check_files[name.removeprefix(FOLDER)] = json.loads(raw)
    found={f.relative_to(out).as_posix() for f in (out/FOLDER).rglob("*") if f.is_file()}
    need(found=={k for k in manifest if k.startswith(FOLDER)}|{INDEX},"unexpected M1 evidence files")
    doc=check_files["acceptance.json"]
    need(doc["candidate"]==REVIEWED and doc["base"]==BASE and doc["tree"]==TREE and doc["branch"]==BRANCH
         and doc["verified_locally"] is True and doc["delivery"]=="OFF" and doc["customer_data_used"] is False
         and doc["public_deployed"] is False and doc["public_reconciled"] is False
         and set(doc["checks"])==CHECKS,"M1 review scope")
    results={}
    for key,ref in doc["checks"].items():
        file="checks/"+key+".json"
        proof=check_files[file]
        need(ref["file"]==file and ref["sha256"]==manifest[FOLDER+file] and ref["passed"] is True
             and proof["passed"] is True,"incomplete M1 gate "+key)
        results[key]=proof["result"]
    for key in ("typecheck","bundle","source","front","rules"):
        need(results[key]["code"]==0 and results[key]["passed"] is True,"failed M1 stage "+key)
    original=check_files["logs/hygiene.json"]
    need(original["baseline"]==BASE and original["ok"] is True and not original["issues"],"M1 original hygiene")
    _evidence(results)
    reviewed=check_files["commit-files.json"]
    table={r["name"]:r for r in reviewed}
    need(len(table)==len(reviewed)==83,"M1 source inventory")
    entries=check_files["assets.json"]
    hashes={v["file"]:v["sha256"] for v in entries}
    need(len(hashes)==len(entries)==doc["artifacts"]==86 and hashes==assets()
         and all((DIST/i["file"]).stat().st_size==i["bytes"]<=500_000 for i in entries),"M1 bundle drift")
    return table,hashes


def _evidence(result, *, delivery_tables=0):
    projection=result["projection"]
    need(projection["forced_rls_tables"]==13 and projection["budget_hit"] is True
         and projection["repeat_unchanged"] is True and projection["permissions"]==14
         and projection["domain_days"]==1460,"M1 projection")
    for count,templates in ((4,2),(520,300)):
        load=result["scope-"+str(count)]
        need((load["parents"],load["templates"],load["concurrent_readers"],load["scope_errors"])
             ==(count,templates,50,0) and load["schema_final_bytes"]<256*2**20,"M1 scale evidence")
    access=result["access"]
    need(access["cas"]==[200,409] and all(access[k] is True for k in
         ("undo","scope","isolated_preferences","no_store")) and result["load_web"]["requests"]==50,
         "M1 access evidence")
    config=result["configuration"]
    need(config["permission_refresh"] and config["legacy_thresholds_unchanged"]
         and set(config["backtests"])=={"7","30"},"M1 configuration")
    ui=result["browser"]
    need(ui["passed"] is True and not ui["blocked"] and not ui["issues"] and
         all(v["passed"] is True for v in ui["checks"].values()) and
         all(s["overflow"]==0 and s["dialogs"]<=1 for s in ui["screenshots"]),"M1 browser")
    rollback=result["rollback"]
    need(rollback["old"]==result["baseline"] and rollback["old"]["unchanged"] is True
         and rollback["extension_before"]==rollback["extension_after"]
         and rollback["extension_after"]["delivery_tables"]==delivery_tables,"M1 rollback")


def _changes(left,right):
    return paths("diff","--name-only","--no-renames","-z",left,right,"--")


def _blobs(revision,names):
    """Read exact committed blobs in one Git process, independently of checkout EOL rules."""
    entries={}
    for entry in git_bytes("ls-tree","-r","-z",revision).decode().split("\0"):
        if not entry:
            continue
        header,name=entry.split("\t",1)
        if name in names:
            mode,kind,oid=header.split()
            need(kind=="blob" and mode in ("100644","100755"),"M1 non-file in candidate")
            entries[name]=oid
    need(entries.keys()==set(names),"M1 source missing or deleted")
    query="".join(oid+"\n" for oid in entries.values()).encode("ascii")
    batch=subprocess.run(["git","cat-file","--batch"],cwd=ROOT,env=ENV,input=query,
                         capture_output=True,timeout=180)
    need(batch.returncode==0,"M1 Git blob read")
    reader=io.BytesIO(batch.stdout)
    for name,oid in entries.items():
        key,kind,size=reader.readline().split()
        need(key.decode()==oid and kind==b"blob","M1 blob identity")
        raw=reader.read(int(size))
        need(len(raw)==int(size) and reader.read(1)==b"\n","M1 blob length")
        yield name,raw
    need(not reader.read(),"M1 blob tail")


def config(p):
    need(p.tag==TAG and p.base==BASE and p.cfg["branch"]==BRANCH and p.cfg["prior"]==PRIOR
         and not any(p.cfg.get(k) for k in ("december","november","review_day")),
         "M1 tag, branch or scope")
    need(git("branch","--show-current")==BRANCH and not git("status","--porcelain")
         and git("rev-parse","refs/tags/"+PRIOR+"^{commit}")==BASE
         and git("rev-parse",REVIEWED+"^{tree}")==TREE and git("show","-s","--format=%P",REVIEWED)==BASE,
         "M1 reviewed lineage")
    head=git("rev-parse","HEAD")
    need(git("show","-s","--format=%P",head)==REVIEWED,"expected one M1 compatibility commit")
    return head


def compatibility(name):
    return (name=="scripts/w6_release.py" or name in UNITS
            or bool(re.fullmatch(r"scripts/release/[a-zA-Z0-9_]+\.py",name)))


def _collector(p):
    doc=p.read("collector-baseline.json")
    need(doc["base"]==BASE and set(doc["files"])=={"parent","hour","sp","channels"},"M1 collector base")
    for prior in doc["files"].values():
        need(isinstance(prior,dict) and prior and all(
            regular(PurePosixPath(n)) and re.fullmatch("[a-f0-9]{64}",v) for n,v in prior.items()),
            "M1 collector inventory")
    value=digest(p.out/"collector-baseline.json")
    need(value=="c88bf960762ca71bf81f32f7fb2670ff191f55f5e04cfcc793f36e1a405b652a","W14 deployed inventory changed")
    return value


def accepted(p):
    head=config(p)
    table,hashes=_certificate(p.out)
    original=_changes(BASE,REVIEWED)
    increment=_changes(REVIEWED,head)
    names=_changes(BASE,head)
    need(original==table.keys() and increment and all(compatibility(n) for n in increment)
         and names==original|increment,"M1 release-only delta")
    for name,raw in _blobs(REVIEWED,original):
        row=table[name]
        need(len(raw)==row["bytes"] and len(raw.splitlines())==row["lines"]
             and sha256(raw).hexdigest()==row["sha256"],"M1 original Git file mismatch")
    scan=p.read("hygiene.json")
    need(scan["baseline"]==BASE and scan["ok"] is True and not scan["issues"] and
         scan["assets"]==len(hashes),"M1 final hygiene")
    checksums={r["name"]:r["sha256"] for r in scan["files"]}
    need(len(checksums)==len(scan["files"]) and checksums.keys()==names,"M1 hygiene inventory drift")
    for name,raw in _blobs(head,names):
        path=ROOT/name
        need(digest(path)==checksums[name] and raw.replace(b"\r\n",b"\n")==path.read_bytes().replace(b"\r\n",b"\n"),
             "M1 working tree drift")
        if name not in increment:
            need(sha256(raw).hexdigest()==table[name]["sha256"],"M1 reviewed file changed")
    proof=dict(reviewed=REVIEWED,certificate_sha256=CERT_SHA,inventory=_collector(p),
               hygiene=digest(p.out/"hygiene.json"),compatibility=sorted(increment))
    return sorted(names),proof


def check_package(commit,files,pack,*,notifications=False):
    deployed=paths("ls-tree","-r","--name-only","-z",commit,"--","pilot/")
    runtime={n.removeprefix("pilot/"):n for n in deployed
             if pack.allowed(n.removeprefix("pilot/")) and not n.startswith("pilot/frontend/")}
    required={n.removeprefix("pilot/") for n in deployed if re.fullmatch(r"pilot/m1_\w+\.(?:py|sql)",n)}
    runtime.update({n:n for n in UNITS})
    if notifications:
        from m1_version import M2_FILES, SENDER
        runtime["deploy/alerts/"+SENDER]="deploy/alerts/"+SENDER
        need(M2_FILES<=runtime.keys() and
             all(n.removeprefix("pilot/") in runtime for n in deployed if
                 re.fullmatch(r"pilot/(?:m2_\w+|w4_rank_diag)\.(?:py|sql)",n)),"incomplete M2 runtime")
    need({"m1_alerting.sql","m1_bootstrap.sql","m1_eval.py","m1_api.py","m1_proof.py"}<=required
         and required<=runtime.keys(),"M1 executable inputs")
    expected=set(runtime)|{"frontend/dist/"+n for n in assets()}
    need(expected==files.keys(),"M1 incomplete or extra package members")
    for path,raw in _blobs(commit,set(runtime.values())):
        key=path.removeprefix("pilot/")
        need(sha256(raw.replace(b"\r\n",b"\n")).hexdigest()==files[key],"M1 tag Git object mismatch")
