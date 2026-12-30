"""Promote exactly the locally accepted tree; never check out or rewrite an existing branch."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from zipfile import ZipFile, ZIP_DEFLATED
from m1_version import is_m1, is_maintenance, is_m2

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT/"pilot/frontend/dist"
MAIN = "refs/heads/main"
WORKFLOWS = {"Validate pilot", "Validate prototype"}
ENV = {k:v for k,v in os.environ.items() if not k.startswith(("RUIYI_", "PG", "REDIS", "W6_", "PYTHONPATH"))}
ENV.update(GIT_TERMINAL_PROMPT="0", PYTHONUTF8="1", NO_COLOR="1")


def need(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(path):
    need(path.is_file() and not path.is_symlink() and path.resolve(strict=True)==path, "file path")
    return sha256(path.read_bytes()).hexdigest()


def git_bytes(*args, repo=ROOT):
    result = subprocess.run(["git","-c","http.version=HTTP/1.1",
        "-c","core.safecrlf=false","-c","user.name=Codex","-c","user.email=codex@localhost", *args],
        capture_output=True, timeout=300, env=ENV, cwd=repo)
    need(result.returncode==0, "git "+args[0]+" failed")
    return result.stdout


def git(*args, **kwargs):
    return git_bytes(*args, **kwargs).decode("utf-8").strip()


def paths(*args):
    return set(git_bytes(*args).decode().split("\0"))-{""}


def assets():
    return {f.relative_to(DIST).as_posix():digest(f) for f in DIST.rglob("*") if f.is_file()}


def candidate_parent(base,previous):
    """CI corrections advance main without changing the live tag or narrowing the file audit."""
    if previous is None or previous==base:
        return base
    need(re.fullmatch(r"[a-f0-9]{40}",previous) and re.fullmatch(r"[a-f0-9]{40}",base),
         "invalid untagged predecessor")
    parents=git("show","-s","--format=%P",previous).split()
    need(len(parents)==2 and parents[0]==base and git("rev-parse",parents[1]+"^")==base
         and not git("tag","--points-at",previous)
         and git("rev-parse",previous+"^{tree}")==git("rev-parse",parents[1]+"^{tree}"),
         "unexpected prior merge")
    return previous


class Promotion:
    def __init__(self, folder, settings):
        self.out = folder
        self.dest = folder/"tag-source"
        self.cfg = settings
        self.base = settings["base"]
        self.tag = settings["version"]
        self.tag_ref = "refs/tags/"+self.tag
        self.branch_ref = "refs/heads/"+settings["branch"]

    @property
    def m1(self):
        return is_m1(self.tag) or self.m2

    @property
    def m11(self):
        return is_maintenance(self.tag) or self.m2

    @property
    def m2(self):
        return is_m2(self.tag)

    def inventory(self):
        if self.m1:
            return self.read("merge.json")["inventory"]
        return self.read("acceptance.json")["inventory"]

    def read(self, name):
        path = self.out/name
        need(path.resolve(strict=True)==path and not path.is_symlink(), "receipt path")
        return json.loads(path.read_bytes())

    def save(self, name, data):
        path = self.out/name
        if path.exists():
            need(self.read(name)==data, "conflicting receipt "+name)
            return
        with path.open("x",encoding="utf8") as f:
            json.dump(data,f,indent=2,ensure_ascii=False)

    def remote(self):
        lines = git("ls-remote","origin",MAIN,self.branch_ref,self.tag_ref).splitlines()
        return {ref:oid for oid,ref in (line.split() for line in lines)}

    def accepted(self):
        if self.m2:
            import m2_certificate
            self.parent=self.candidate_base=self.base
            names,self.proof=m2_certificate.accepted(self)
            return names
        if self.m11:
            import m11_certificate
            self.parent=self.candidate_base=self.base
            names,self.proof=m11_certificate.accepted(self)
            return names
        if self.m1:
            import m1_certificate
            self.parent=self.base
            names,self.proof=m1_certificate.accepted(self)
            self.candidate_base=m1_certificate.REVIEWED
            return names
        doc = self.read("acceptance.json")
        self.parent=candidate_parent(self.base,doc.get("parent"))
        need(all(doc[k] is True for k in ("passed","tests","browser","build","hygiene","stable",
                                         "python","frontend","intraday","cleanup")),
             "acceptance incomplete")
        need(doc["inventory"]==digest(self.out/"collector-baseline.json") and
             all(doc["drills"][k] is True for k in ("ads","catalog","parent")),"collector gate")
        proof = self.read("isolated-result.json")
        need(doc["evidence"]==digest(self.out/"isolated-result.json") and proof["passed"] is True
             and proof["tests"]["passed"] and proof["browser"]["passed"] and proof["cleanup"]
             and proof["events"]["intraday"]["passed"],"isolated acceptance changed")
        need(doc["assets"] and doc["assets"]==assets(), "bundle drift")
        need(git("branch","--show-current")==self.cfg["branch"] and
             doc["base"]==self.base and doc["branch"]==self.cfg["branch"],
             "candidate identity")
        scan = self.read("hygiene.json")
        need(scan["baseline"]==self.base and scan["ok"] is True and scan["issues"]==[], "hygiene gate")
        files = {r["name"]:r["sha256"] for r in scan["files"]}
        actual = (paths("diff","--name-only","--no-renames","-z",self.base,"--") |
                  paths("ls-files","--others","--exclude-standard","-z"))
        need(files and len(files)==len(scan["files"]) and files.keys()==actual, "accepted inventory drift")
        for name, checksum in files.items():
            need(name.startswith(("pilot/","scripts/")) and ".private." not in name and
                 not name.startswith(("pilot/frontend/dist/","pilot/frontend/node_modules/")) and
                 digest(ROOT/name)==checksum, "source scope or digest")
        return sorted(files)

    def verify(self):
        names = self.accepted()
        meta = self.read("merge.json")
        head, commit, tree = (meta[k] for k in ("head","commit","source_tree"))
        need(meta["base"]==self.base and meta["version"]==self.tag and
             all(re.fullmatch("[a-f0-9]{40}",v) for v in (head,commit,tree)), "merge identity")
        if self.m1:
            need(all(meta.get(k)==v for k,v in self.proof.items()) and
                 self.read("m1-candidate.json")==dict(head=head,**self.proof),
                 "M1 candidate certificate mismatch")
            need(git("show","-s","--format=%P",head)==self.candidate_base,"M1 parent drift")
        else:
            need(git("rev-parse",head+"^")==self.parent,"candidate parent")
        need(git("rev-parse","HEAD")==head and not git("status","--porcelain"), "candidate state")
        need(git("rev-parse","HEAD",repo=self.dest)==commit and not git("status","--porcelain",repo=self.dest)
             and git("show","-s","--format=%P",commit)==self.parent+" "+head, "merge parents")
        need(git("rev-parse",head+"^{tree}")==tree==git("rev-parse",commit+"^{tree}")
             and paths("diff","--name-only","--no-renames","-z",self.base,commit,"--")==set(names), "merge tree")
        return meta

    def promote(self):
        names = self.accepted()
        if not self.m1:
            need(self.remote()=={MAIN:self.parent} and git("rev-parse","HEAD")==self.parent and
                 git("rev-parse","refs/tags/"+self.cfg["prior"]+"^{commit}")==self.base, "remote or branch drift")
        need(not git("diff","--cached","--name-only") and not git("tag","--list",self.tag)
             and not self.dest.exists() and not (self.out/"merge.json").exists(), "existing promotion state")
        if self.m1:
            # The reviewed feature and the tools-only amendment are already committed.
            # Never stage, rewrite, or create a third first-parent candidate commit.
            head = git("rev-parse","HEAD")
            prior = ({MAIN:self.base} if self.m11 else {MAIN:self.base,self.branch_ref:self.candidate_base})
            ready = {MAIN:self.base,self.branch_ref:head}
            current = self.remote()
            need(current in (prior,ready),"unexpected M1 main, feature or tag")
            if self.m11:
                need(self.proof["reviewed"]==head,"maintenance accepted commit drift")
            self.save("m1-candidate.json",dict(head=head,**self.proof))
            if current==prior:
                git("push","origin",head+":"+self.branch_ref)
            need(self.remote()==ready,"M1 candidate push not confirmed")
        else:
            git("add","--",*names)
            need(paths("diff","--cached","--name-only","--no-renames","-z",self.base,"--")==set(names), "index scope")
            for name in names:
                need(git_bytes("show",":"+name).replace(b"\r\n",b"\n") ==
                     (ROOT/name).read_bytes().replace(b"\r\n",b"\n"), "staged content differs")
            git("commit","-m","feat(pilot): "+self.cfg["message"])
            head = git("rev-parse","HEAD")
            need(git("rev-parse",head+"^")==self.parent and not git("status","--porcelain"), "candidate changed")
        git("worktree","add","--detach",str(self.dest),self.parent)
        git("merge","--no-ff","-m","Merge "+self.cfg["branch"]+" for "+self.tag,head,repo=self.dest)
        commit = git("rev-parse","HEAD",repo=self.dest)
        self.save("merge.json",dict(base=self.base,head=head,commit=commit,
                                   source_tree=git("rev-parse",commit+"^{tree}"),version=self.tag,
                                   **(self.proof if self.m1 else {})))
        return self.push()

    def push(self):
        meta = self.verify()
        refs = {MAIN:meta["commit"],self.branch_ref:meta["head"]}
        current = self.remote()
        if current!=refs:
            if self.m1:
                need(current=={MAIN:self.base,self.branch_ref:meta["head"]},"remote M1 drift before merge push")
                git("push","origin",meta["commit"]+":"+MAIN)
            else:
                need(current=={MAIN:self.parent}, "remote drift before push")
                git("push","--atomic","origin",*[value+":"+ref for ref,value in refs.items()])
        need(self.remote()==refs, "remote main mismatch")
        self.save("main-refs.json",refs)
        return refs

    def ci(self):
        """Poll the GitHub workflow list or use an independently recorded GitHub API receipt."""
        meta = self.verify()
        if (self.out/"ci-green.json").exists():
            return self.green(meta)
        import httpx
        token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
        headers = {"Accept":"application/vnd.github+json"}
        if token:
            headers["Authorization"]="Bearer "+token
        url = "https://api.github.com/repos/SHCSCA/Ruiyi-AI-/actions/runs"
        params = dict(head_sha=meta["commit"], event="push", branch="main", per_page=100)
        until = time.monotonic()+930
        with httpx.Client(timeout=30,headers=headers,follow_redirects=False) as client:
            while time.monotonic()<until:
                response = client.get(url,params=params)
                need(response.status_code==200, "GitHub workflow lookup HTTP "+str(response.status_code))
                payload=response.json()
                runs = payload["workflow_runs"]
                if self.m1:
                    need(payload["total_count"]==len(runs),"incomplete M1 workflow list")
                need(all(all(item[k]==params[k] for k in ("head_sha","event")) and item["head_branch"]=="main"
                         for item in runs), "wrong CI target")
                need(not any(item["status"]=="completed" and item["conclusion"]!="success" for item in runs),
                     "GitHub CI failed")
                if WORKFLOWS<={item["name"] for item in runs} and all(item["status"]=="completed" for item in runs):
                    self.save("ci-green.json",dict(commit=meta["commit"],head_branch="main",event="push",
                        workflow_runs=[{k:item[k] for k in ("id","name","status","conclusion","html_url")}
                                       for item in runs]))
                    return self.green(meta)
                time.sleep(20)
        raise RuntimeError("GitHub CI still pending")

    def green(self, meta):
        ci = self.read("ci-green.json")
        runs = ci["workflow_runs"]
        need(ci["commit"]==meta["commit"] and ci["event"]=="push" and ci["head_branch"]=="main"
             and WORKFLOWS<={r["name"] for r in runs} and
             all(r["status"]=="completed" and r["conclusion"]=="success" and int(r["id"])>0 and
                 r.get("head_sha",ci["commit"])==meta["commit"] for r in runs), "CI not green")
        if self.m1:
            need(len({int(r["id"]) for r in runs})==len(runs) and
                 all(r.get("event","push")=="push" and r.get("head_branch","main")=="main" for r in runs),
                 "M1 workflow identity")
        need(self.read("main-refs.json")=={MAIN:meta["commit"],self.branch_ref:meta["head"]}, "push receipt")
        return ci

    def tag_release(self):
        meta = self.verify()
        self.green(meta)
        refs = self.read("main-refs.json")
        published = dict(refs)
        published[self.tag_ref] = meta["commit"]
        current = self.remote()
        need(current in (refs,published), "remote drift before tag")
        if not git("tag","--list",self.tag):
            git("tag",self.tag,meta["commit"])
        need(git("rev-parse",self.tag_ref)==meta["commit"], "local tag mismatch")
        if current==refs:
            git("push","origin",self.tag_ref+":"+self.tag_ref)
        need(self.remote()==published, "remote tag mismatch")
        self.save("refs.json",published)
        return published

    def confirmed(self):
        receipt = self.verify()
        self.green(receipt)
        expected = self.read("main-refs.json")
        expected[self.tag_ref] = receipt["commit"]
        need(self.read("refs.json")==expected==self.remote() and
             git("rev-parse",self.tag_ref)==receipt["commit"], "release ref mismatch")
        return receipt

    def package(self):
        receipt = self.confirmed()
        sys.path.insert(0,str(ROOT/"scripts"))
        import w6_release as pack
        bins = self.out/"packages"
        manifest = pack.build(bins,alerts=True,notifications=self.m2) if self.m1 else pack.build(bins)
        raw = bins/(manifest["version"]+".zip")
        need(digest(raw)==manifest["sha256"], "package digest")
        archive = bins/(self.tag+".zip")
        with ZipFile(raw) as old, ZipFile(archive,"x") as bundle:
            for item in old.infolist():
                data = old.read(item)
                if item.filename==pack.INDEX:
                    meta = json.loads(data)
                    meta.update(version=self.tag,commit=receipt["commit"],source_tree=receipt["source_tree"],base=self.base)
                    data = json.dumps(meta,sort_keys=True,indent=2).encode()
                bundle.writestr(item,data,compress_type=ZIP_DEFLATED,compresslevel=9)
        with ZipFile(archive) as bundle:
            meta = json.loads(bundle.read(pack.INDEX))
            files = meta["files"]
            need(set(bundle.namelist())==set(files)|{pack.INDEX} and len(bundle.namelist())==len(files)+1,
                 "bundle members")
            need({n.removeprefix("frontend/dist/"):h for n,h in files.items()
                  if n.startswith("frontend/dist/")}==assets(), "bundle assets changed")
            if self.m1:
                import m1_certificate
                need(meta["version"]==self.tag and meta["commit"]==receipt["commit"] and
                     meta["source_tree"]==receipt["source_tree"] and meta["base"]==self.base and
                     meta["requires_pg"]==18 and meta["read_only"] is False,"M1 package metadata")
                m1_certificate.check_package(receipt["commit"],files,pack,notifications=self.m2)
            for name, checksum in files.items():
                need(pack.allowed(name) and sha256(bundle.read(name)).hexdigest()==checksum,"bundle integrity")
                if not name.startswith("frontend/dist/"):
                    source_root=self.dest if self.m1 and name.startswith("deploy/alerts/") else self.dest/"pilot"
                    source = (source_root/name).read_bytes().replace(b"\r\n",b"\n")
                    need(sha256(source).hexdigest()==checksum,"tag source mismatch")
        info = dict(receipt,sha256=digest(archive),files=len(files))
        self.save("release-info.json",info)
        return info
