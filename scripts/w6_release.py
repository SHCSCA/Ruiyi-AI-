"""Build or stage a versioned PG workbench. No public service or database is changed."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HERE=Path(__file__).resolve().parent
PILOT=HERE.parent/"pilot"
BASE="a98ce0a38e0fd6cfb90441fb7a0218be29c8edc0"
SECURITY={"app.py","v6_focus.py","v6_auth.py","w3_app.py","w3_auth.py","w3_identity.py",
          "w3_policy.py","w3_web.py","w4_access.py","w4_keywords.py","lx_contract.py",
          "w5_session.sql","v6_pc_direct.py","pilot_auth.py","w5_runtime.py"}
ROOT=Path("/opt/ruiyi")
INDEX="release.json"
ALERT_UNITS={"deploy/alerts/stop.sh"} | {
    f"deploy/alerts/ruiyi-alert-{task}.{kind}"
    for task in ("project","eval") for kind in ("service","timer")
}
SENDER_UNIT="deploy/alerts/ruiyi-alert-sender.service"
M2_REQUIRED={"m2_notify.sql","m2_grants.sql","m2_sender.py","m2_shutdown.py","m2_dingtalk.py",
             "m2_spend_evidence.py","w4_rank_diag.py","w4_rank_diag.sql"}


def check(ok):
    if not ok:
        raise ValueError("invalid release or unsafe destination")


def git(*args):
    return subprocess.check_output(["git",*args],cwd=PILOT)


def allowed(name):
    if name in ALERT_UNITS or name==SENDER_UNIT:
        return True
    if ".private." in name or "\\" in name or ".." in PurePosixPath(name).parts:
        return False
    return bool(re.fullmatch(r"[a-zA-Z0-9_-]+\.(?:py|sql)|requirements(?:-[a-z-]+)?\.txt|"
        r"docs/lx_contract_v[123](?:\.[a-z0-9-]+)?\.json|static/v5-vendor/workbench\.css|"
        r"frontend/dist/(?:index\.html|\.vite/manifest\.json|assets/[\w.-]+-[a-f0-9]{16}\.(?:css|js))",name))


def content(name,previous):
    if previous and name not in SECURITY and not name.startswith(("w6_","docs/")):
        return git("show",BASE+":pilot/"+name)
    path=PILOT/name
    check(path.resolve(strict=True)==path and path.is_file())
    return path.read_bytes()


def build(dest,previous_assets=None,*,alerts=False,notifications=False):
    previous=previous_assets is not None
    check(not notifications or (alerts and not previous))
    static=previous_assets if previous else PILOT/"frontend/dist"
    raw=git("ls-files","--cached","--others","--exclude-standard","-z","--",".")
    entries={name:content(name,previous).replace(b"\r\n",b"\n") for name in sorted(set(raw.decode().split("\0")))
             if allowed(name) and not name.startswith("frontend/")}
    if alerts:
        units=ALERT_UNITS | ({SENDER_UNIT} if notifications else set())
        check(not previous and not (entries.keys() & units))
        if notifications:
            check(M2_REQUIRED <= entries.keys())
        for name in sorted(units):
            path=HERE.parent/name
            check(path.resolve(strict=True)==path and path.is_file())
            entries[name]=path.read_bytes().replace(b"\r\n",b"\n")
        check({"m1_alerting.sql","m1_bootstrap.sql","m1_eval.py","m1_api.py","m1_proof.py"}<=entries.keys())
    for file in sorted(static.rglob("*")):
        if file.is_file():
            name="frontend/dist/"+file.relative_to(static).as_posix()
            check(file.resolve()==file and allowed(name))
            entries[name]=file.read_bytes()
    check({"app.py","w6_launch.py","w6_rbac.sql","frontend/dist/.vite/manifest.json",
           "frontend/dist/index.html","docs/lx_contract_v3.json"}<=entries.keys())
    table={k:sha256(v).hexdigest() for k,v in sorted(entries.items())}
    tag=sha256(json.dumps(table,sort_keys=True).encode()).hexdigest()[:16]
    version=("w5-secure-ro-" if previous else "w6-")+tag
    meta=dict(version=version,requires_pg=18,read_only=previous,base=BASE,files=table)
    entries[INDEX]=json.dumps(meta,sort_keys=True,indent=2).encode()
    dest.mkdir(parents=True,exist_ok=True)
    out=dest/(version+".zip")
    with ZipFile(out,"x",compression=ZIP_DEFLATED) as z:
        for name,data in sorted(entries.items()):
            check(len(data)<=500_000)
            info=ZipInfo(name,(1980,1,1,0,0,0))
            info.create_system=3
            info.external_attr=0o100600<<16
            z.writestr(info,data,compress_type=ZIP_DEFLATED,compresslevel=9)
    return dict(version=version,files=len(table),sha256=sha256(out.read_bytes()).hexdigest(),
                bytes=out.stat().st_size,read_only=previous)


def stage(archive,expected,root=ROOT):
    check(sha256(archive.read_bytes()).hexdigest()==expected)
    check(root.is_absolute() and root.resolve()==root)
    releases=root/"releases"
    releases.mkdir(mode=0o750,parents=True,exist_ok=True)
    check(releases.resolve(strict=True)==releases)
    with ZipFile(archive) as z:
        meta=json.loads(z.read(INDEX))
        version=meta["version"]
        check(re.fullmatch(r"(?:w5-secure-ro|w6)-[0-9a-f]{16}",version))
        check(version.startswith("w5-")==meta["read_only"] and meta["requires_pg"]==18)
        names=z.namelist()
        check(len(names)==len(set(names)) and set(names)==set(meta["files"])|{INDEX})
        directory=releases/version
        directory.mkdir(mode=0o750)
        for name,sha in meta["files"].items():
            check(allowed(name) and z.getinfo(name).file_size<=500_000)
            data=z.read(name)
            check(sha256(data).hexdigest()==sha)
            path=directory/name
            path.parent.mkdir(mode=0o750,parents=True,exist_ok=True)
            with path.open("xb") as f:
                f.write(data)
            path.chmod(0o640)
        (directory/INDEX).write_bytes(z.read(INDEX))
        (directory/INDEX).chmod(0o640)
    return directory


def select(directory,root=ROOT):
    check(directory.resolve(strict=True)==directory and directory.parent==root/"releases")
    meta=json.loads((directory/INDEX).read_bytes())
    check(meta["version"]==directory.name)
    current=root/"current"
    check(not current.exists() or current.is_symlink())
    tmp=root/(".select-"+secrets.token_hex(8))
    tmp.symlink_to(directory.relative_to(root),target_is_directory=True)
    os.replace(tmp,current)
    check(current.resolve(strict=True)==directory)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    commands=cli.add_subparsers(dest="cmd",required=True)
    compile_=commands.add_parser("build")
    compile_.add_argument("out",type=Path)
    compile_.add_argument("--previous-assets",type=Path)
    install=commands.add_parser("stage")
    install.add_argument("file",type=Path)
    install.add_argument("--sha256",required=True)
    install.add_argument("--root",type=Path,default=ROOT)
    args=cli.parse_args()
    if args.cmd=="build":
        prev=args.previous_assets.resolve(strict=True) if args.previous_assets else None
        print(json.dumps(build(args.out,prev)))
    else:
        print(stage(args.file,args.sha256,args.root))
