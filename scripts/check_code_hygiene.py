"""Run from any directory after building the production Web entry."""
import argparse
import ast
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[1]
PILOT=ROOT/"pilot"
DIST=PILOT/"frontend/dist"
LIMIT=500_000
READ=("w4_access","w4_app","w4_products","w4_facts","w4_filters","w4_keywords","w4_thumbs",
      "v6_sp_placement_reference","w5_runtime","w5_cache","w5_directory","w5_rank_read",
      "w8_ads","w8_batch","w8_keywords","w9_ads_read","w10_refresh","w11_slot")
ODS=re.compile(r"\b(?:ods_record(?:_resolved)?|ods_response|lx_source\s*\.\s*ad_row)\b",re.I)
SWITCH=re.compile(r"演示账号|测试切换|模拟登录|切换身份|mockLogin|mockUser|useMock|demoAccount",re.I)
KNOWN=re.compile(r"shc"+"123"+"456"+r"|admin\s*[/：:]\s*"+"123"+"456",re.I)
SECRET=re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    r"|\bAKIA[A-Z0-9]{16}\b|\bgh[pousr]_[A-Za-z0-9]{36,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{45,}|\bsk-(?:proj-)?[a-zA-Z0-9_-]{36,}\b"
    r"|(?:postgres(?:ql)?|redis)://[^\s:@/]+:[^@/\s]{8,}@"
    r"|(?:[a-z_]*(?:client_secret|api_key|access_key_secret|db_password|ssh_password))\s*[:=]\s*['\"][a-zA-Z0-9/+_=-]{24,}['\"]")
TEMP=re.compile(r"(?:%TEMP%|\$env:TEMP|AppData[\\/]+Local[\\/]+Temp)[^\r\n]{0,130}"
                r"(?:ssh-|identity|known_hosts|\.pem|id_rsa|id_ed25519)",re.I)
INNER=re.compile(r"(?:https?://|host=|@)(?:10\.\d+|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+\b")
LEAK=re.compile(r"(?:password|passwd|pwd)\s*['\"]?\s*[:=]\s*['\"][^'\"\n]{6,128}['\"]",re.I)


def git(*args):
    return subprocess.check_output(["git",*args],cwd=ROOT)


def names(*args):
    return set(git(*args,"-z").decode().strip("\0").split("\0"))-{""}


def inspect_text(name,raw,issues,*,web=False,pack=False):
    if b"\0" in raw[:1024]:
        return
    text=raw.decode("utf-8","ignore")
    if KNOWN.search(text) or SECRET.search(text):
        issues.append([name,"credential pattern"])
    if TEMP.search(text) and name.endswith((".ps1",".py",".cmd",".bat",".sh",".js")):
        issues.append([name,"temporary SSH credential"])
    if (pack or web) and INNER.search(text):
        issues.append([name,"private address"])
    if web and (SWITCH.search(text) or LEAK.search(text) or
                re.search(r"""['"]"""+"123"+"456"+r"""['"]""",text)):
        issues.append([name,"test switch or plaintext login"])


def inspect(base,packages):
    tracked=names("ls-files","--cached")
    added=names("ls-files","--others","--exclude-standard")
    # Business design drafts outside the index are not source files.
    drafts={n for n in added if n.startswith("pilot/docs/") and not n.startswith("pilot/docs/lx_contract_v3")}
    scope=tracked|(added-drafts)
    changes=(names("diff","--name-only",base,"--diff-filter=ACMRT")|added)&scope
    old=names("ls-tree","-r","--name-only",base)
    operations={PILOT/(n+".py") for n in READ}
    for pattern in ("w4_ads*.py","w5_*read*.py","w5_product_sql.py","w5_web*.py","w5_scope*.py","w5_serve*.py"):
        operations.update(PILOT.glob(pattern))
    issues=[]
    table=[]
    for name in sorted(scope):
        p=ROOT/name
        if p.is_symlink() or not p.is_file():
            issues.append([name,"missing or linked"])
            continue
        data=p.read_bytes()
        if len(data)>LIMIT:
            issues.append([name,"size"])
        if p.suffix.lower() in (".dpapi",".pem",".pfx",".key") or ".private." in name:
            issues.append([name,"private file"])
        inspect_text(name,data,issues,web=name.startswith("pilot/frontend/src/"))
        if name not in changes:
            continue
        lines=len(data.splitlines())
        was=len(git("show",base+":"+name).splitlines()) if name in old else 0
        limit={".sql":300,".vue":400}.get(p.suffix,500)
        if lines>max(limit,was):
            issues.append([name,"lines"])
        if p.suffix==".py":
            try:
                ast.parse(data,filename=name)
            except SyntaxError:
                issues.append([name,"syntax"])
        table.append(dict(name=name,old=was,lines=lines,bytes=len(data),sha256=sha256(data).hexdigest()))
    for p in sorted(operations):
        if not p.is_file() or ODS.search(p.read_text("utf-8").replace('"',"")):
            issues.append([p.name,"ODS or missing operation"])
    assets=sorted(x for x in DIST.rglob("*") if x.is_file())
    if not (DIST/".vite/manifest.json").is_file() or not any(p.suffix==".js" for p in assets):
        issues.append(["frontend","missing production bundle"])
    for p in assets:
        if p.is_symlink() or p.stat().st_size>LIMIT or p.suffix==".map":
            issues.append([p.name,"unexpected asset"])
        inspect_text(p.name,p.read_bytes(),issues,web=True)
    for package in packages:
        with ZipFile(package) as z:
            for n in z.namelist():
                inspect_text(package.name+"/"+n,z.read(n),issues,web="/dist/" in n,pack=True)
    return dict(ok=not issues,baseline=base,repository_files=len(scope),assets=len(assets),
                packages=len(packages),operations=len(operations),issues=issues,files=table)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--base",default="HEAD")
    parser.add_argument("--package",type=Path,action="append",default=[])
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    result=inspect(args.base,args.package)
    if args.output:
        args.output.write_text(json.dumps(result,indent=2,ensure_ascii=False),"utf-8")
    print(json.dumps({k:v for k,v in result.items() if k!="files"},ensure_ascii=False))
    raise SystemExit(0 if result["ok"] else 1)
