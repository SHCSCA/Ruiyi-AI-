"""Local controller. Server output is redacted before logging. Protected references stay in memory."""
from contextlib import contextmanager
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import shlex
import subprocess as sp
import sys
import zipfile

from promote import ROOT, digest, need

HERE = Path(__file__).resolve().parent
TASKS = {"rollback_m1","prepare","switch","pause","catchup","alignment","project","arm","head","state","protect","reference","hold","restore_channels","repair_hours","search_history","rolling","parents","sp_status"}
DRIVER = r"""
import fcntl, io, json, os, re, resource, sys, tempfile, traceback, zipfile
from pathlib import Path
os.umask(0o077)
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
task = "enter"
try:
    size = int(sys.stdin.buffer.readline())
    if not 0<size<50_000_000:
        raise ValueError()
    raw = sys.stdin.buffer.read(size)
    with tempfile.TemporaryDirectory(dir="/var/tmp",prefix="ruiyi-release-") as tmp, \
         zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        task = bundle.read("task").decode("ascii")
        files=("settings.json","host.py","lanes.py","reconcile.py","collectors.py","m1_units.py","m1_version.py")
        for f in files:
            (Path(tmp)/f).write_bytes(bundle.read(f))
        sys.path.insert(0,tmp)
        import m1_version
        if m1_version.is_maintenance(json.loads(bundle.read("settings.json"))["version"]):
            (Path(tmp)/"m11_rollout.py").write_bytes(bundle.read("m11_rollout.py"))
            (Path(tmp)/"s0_diag.py").write_bytes(bundle.read("s0_diag.py"))
        import host
        import lanes
        host.root_check()
        if task in ("rollback_m1","prepare","switch","pause","catchup","project","arm","restore_channels","repair_hours","search_history","rolling","parents"):
            lock_fd=os.open(host.ROOT,os.O_DIRECTORY|os.O_RDONLY)
            fcntl.flock(lock_fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if task=="prepare":
            import collectors
            collectors.inventory(json.loads(bundle.read("inventory.json")),save=True)
            lanes.prepare(bundle.read("package.zip"),json.loads(bundle.read("info")))
        elif task in ("parents","sp_status","restore_channels","repair_hours","search_history","rolling"):
            import collectors
            if task in ("parents","sp_status","search_history","rolling"):
                getattr(collectors,task)()
            else:
                collectors.repair(task)
        elif task in ("state","head","reference"):
            getattr(host,task)()
        elif task=="hold":
            # Hold session locks outside any transaction. The manual button reports a running synchronization.
            lanes.paused()
            host.runtime(host.NEW)
            from w10_worker import LOCK
            import select
            with host.owner() as db:
                for name in (LOCK,"ruiyi:w5-project"):
                    host.check(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                                           (name,)).fetchone()==(True,),"publication in flight")
                host.event("pinned")
                if not select.select([sys.stdin],[],[],610)[0] or sys.stdin.buffer.readline()!=b"release\n":
                    raise TimeoutError()
            host.event("released")
        elif task in ("rollback_m1","switch","protect","pause","catchup","alignment","project","arm"):
            getattr(lanes,task)()
        else:
            raise ValueError()
except BaseException as exc:
    frames=[(Path(t.filename).name,t.name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)[-8:]]
    result=dict(event="failure",task=task,kind=type(exc).__name__,frames=frames,code=getattr(exc,"sqlstate",None))
    reason=str(exc)
    if type(exc) is RuntimeError and re.fullmatch(r"[A-Za-z0-9_ ./:-]{1,105}",reason) and not re.search(
            "password|token|cookie|dsn|secret|bearer|credential|authorization",reason,re.I):
        result["hint"]=reason
    print(json.dumps(result),flush=True)
    sys.exit(1)
"""


class HostError(RuntimeError):
    def __init__(self, info):
        super().__init__("release operation failed")
        self.info = info


def ssh():
    sys.path.insert(0,str(ROOT/"pilot"))
    from v6_pc_direct import _base, private_dir
    cfg = json.loads((private_dir()/"endpoint.json").read_text("utf-8-sig"))
    need(cfg["user"]=="root", "deployment account")
    return [*_base(cfg),cfg["user"]+"@"+cfg["endpoint"],
            "cd / && /opt/ruiyi-pilot/.venv/bin/python -I -B -u -c "+shlex.quote(DRIVER)]


class Control:
    def __init__(self, promotion):
        self.p = promotion
        self.cfg = promotion.cfg
        self.out = promotion.out

    def log(self, record):
        event = dict(time=datetime.now(timezone.utc).isoformat(), **record)
        with (self.out/"release-events.jsonl").open("a",encoding="utf8") as file:
            file.write(json.dumps(event,ensure_ascii=False)+"\n")
        print(json.dumps(event,ensure_ascii=False)[:1400],flush=True)

    def _diagnostic_pin(self):
        from m11_certificate import INDEX
        need(digest(self.out/INDEX)==self.cfg["certificate_sha256"], "diagnostic certificate drift")
        index=self.p.read(INDEX)
        need(index["version"]==self.p.tag and index["base"]==self.p.base and
             digest(self.out/"diag.json")==index["receipts"]["diag.json"],"diagnostic evidence drift")
        stage=self.p.read("diag.json")
        diag=stage["result"]["diagnostic"]
        need(stage["passed"] is True and stage["result"]["passed"] is True and
             diag["owner"]=="postgres" and diag["force_rls"] is True and
             diag["table"]=="w4.xiyou_daily_diag" and diag["acl"]=="ruiyi_pc_app:INSERT" and
             0<diag["bytes"]<=diag["budget_bytes"]==4*1024**2 and
             re.fullmatch("[0-9a-f]{64}",diag["signature"]),"diagnostic acceptance mismatch")
        return diag["signature"]

    def payload(self, task):
        need(task in TASKS, "unknown deployment operation")
        settings=dict(self.cfg)
        if self.p.m11:
            from m11_certificate import configuration as verify_config
            import s0_diag
            verify_config(self.cfg)
            if self.p.tag==s0_diag.TAG and task not in ("protect","rollback_m1","head"):
                settings["diagnostic_signature"]=self._diagnostic_pin()
        if self.p.m1:
            need(task not in {"catchup","alignment","rolling","parents","restore_channels","repair_hours","search_history"},
                 "M1 has no collector or data correction authorization")
            if task not in ("state","protect","rollback_m1","head"):
                need(not self.p.cfg["december"] and not self.p.cfg.get("november"),"M1 reconciliation scope")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf,"w",compression=zipfile.ZIP_DEFLATED) as z:
            files=("host.py","lanes.py","reconcile.py","collectors.py","m1_units.py","m1_version.py")
            if self.p.m11:
                files+=("m11_rollout.py","s0_diag.py")
            for name in files:
                z.write(HERE/name,name)
            z.writestr("task",task)
            z.writestr("settings.json",json.dumps(settings))
            if task=="prepare":
                current = self.p.confirmed()
                baseline=self.out/"collector-baseline.json"
                need(digest(baseline)==self.p.inventory(),"collector review drift")
                z.write(baseline,"inventory.json")
                meta = self.p.read("release-info.json")
                archive = self.out/"packages"/(self.p.tag+".zip")
                need(all(meta.get(k)==v for k,v in current.items()) and digest(archive)==meta["sha256"],
                     "package receipt mismatch")
                z.write(archive,"package.zip")
                z.writestr("info",json.dumps(meta))
        data = buf.getvalue()
        need(0<len(data)<50_000_000,"control message")
        return str(len(data)).encode()+b"\n"+data

    @contextmanager
    def pinned(self):
        with sp.Popen(ssh(),stdin=sp.PIPE,stdout=sp.PIPE,stderr=sp.DEVNULL) as proc:
            try:
                proc.stdin.write(self.payload("hold"))
                proc.stdin.flush()
                reply = json.loads(proc.stdout.readline())
                self.log(reply)
                need(reply.get("event")=="pinned","no release pin")
                yield
            finally:
                if proc.poll() is None:
                    try:
                        out,_ = proc.communicate(b"release\n",timeout=30)
                    except sp.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                        raise
                    need(proc.returncode==0 and json.loads(out)["event"]=="released","pin lost")
                else:
                    raise RuntimeError("pin exited early")

    def host(self, task):
        proc = sp.run(ssh(), input=self.payload(task), capture_output=True, timeout=1780)
        ref, events = None, []
        for line in proc.stdout.splitlines():
            try:
                item = json.loads(line)
            except (ValueError,UnicodeError):
                continue
            if not isinstance(item,dict):
                continue
            if "protected" in item:
                need(task=="reference" and ref is None, "unexpected protected response")
                ref = item["protected"]
            elif "event" in item:
                if task in ("parents","sp_status","restore_channels","repair_hours","search_history","rolling") and item.get("event") in (task,"repair_error","regular_review_result"):
                    stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
                    self.p.save(task+"-"+stamp+".json",item)
                if self.p.m1 and item.get("event") in {"m1_first","m1_prepared","m11_first","m11_prepared"}:
                    self.p.save(item["event"]+".json",item)
                events.append(item)
                self.log(item)
        failure = next((r for r in events if r["event"]=="failure"),None)
        if failure or proc.returncode!=0:
            raise HostError(failure or dict(exit_code=proc.returncode))
        if task=="reference":
            need(isinstance(ref,dict), "missing financial reference")
            return ref
        need(events, "no confirmation")
        result = events[-1]
        if task=="protect":
            need(result["event"]=="fallback" and result["gate"]=="readonly" and result["https"]
                 and result["release"].startswith("w5-secure-ro-"),"safe route not confirmed")
        elif task=="switch":
            need(result["event"]=="promoted" and result["release"]==self.p.tag,"switch not confirmed")
        elif task in ("catchup","alignment"):
            need(result["event"]=="alignment","missing alignment receipt")
            self.p.save("alignment.json",{k:v for k,v in result.items() if k!="at"})
        return result
