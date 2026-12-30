"""W16 to W17: drain, rebind exactly two signed jobs, preserve W16 and the existing PG extension."""
import json
from pathlib import Path

from host import (OLD, NEW, SYSTEM, ETC, TAG, CONFIG, CURRENT, GATE, STORE, field, ready, unit, run, digest,
                  owner, check, write, root_check, wait_idle)
import m1_units as m1

RANK="ruiyi-w4-xiyou"
RANK_DIR=Path("/opt/ruiyi/releases/v1.2.1")
OVERRIDE=SYSTEM/(RANK+".service.d")/"zzzz-ruiyi-m11.conf"
ALLOWED={
    SYSTEM/(RANK+".service"):"0828e3e8870da871b2b6d043db61438fc5b24ba2391448f0ef9c29cf85dda07b",
    OVERRIDE.parent/"60-rank-cost.conf":"5543693499f098d9829cfe1065f6c140c752d74dd40198de21681f756e108566",
    Path("/opt/ruiyi/runtime/w8_price_cap.py"):"887165f20039d1edb6f2576cad29b4088991b6a44eaaf138094e17a43f5c544a",
}


def _fence():
    root_check()
    check((TAG,CONFIG["prior"],CONFIG["lane"],CONFIG["port"])==
          ("v2.0.1-m1","v2.0.0-m1","ruiyi-w17",18777),"unexpected M1.1 binding")


def _worker_text(src):
    return "[Service]\nWorkingDirectory="+str(src)+"\n"


def rank_guard(path):
    for file,sha in ALLOWED.items():
        check(file.resolve(strict=True)==file and file.stat().st_uid==0 and not file.stat().st_mode&0o022
              and digest(file.read_bytes())==sha,"rank tariff drift")
    drops={str(OVERRIDE.parent/"60-rank-cost.conf")}
    if OVERRIDE.exists():
        drops.add(str(OVERRIDE))
        check(OVERRIDE.resolve(strict=True)==OVERRIDE and OVERRIDE.read_text()==_worker_text(path)
              and OVERRIDE.stat().st_uid==0 and not OVERRIDE.stat().st_mode&0o022,"rank override drift")
    name=RANK+".service"
    check(set(field(name,"DropInPaths").split())==drops and field(name,"User")=="ruiyi-pilot"
          and field(name,"WorkingDirectory")==str(path) and "w8_price_cap" in field(name,"ExecStart")
          and ready(RANK+".timer"),"rank service drift")
    for file in ("w4_cache_job.py","w8_rank_backfill.py","w4_xiyou_client.py","v6_focus_members.private.json"):
        check((RANK_DIR/file).read_bytes()==(OLD/file).read_bytes(),"pilot rank baseline mismatch")


def _old_sources(files):
    old={}
    for n in (*m1.SERVICES,*m1.TIMERS):
        raw=(OLD/"deploy/alerts"/n).read_text("utf8").replace("@RELEASE@",str(OLD))
        check(files[n].replace(str(NEW),str(OLD))==raw,"changed timer policy")
        old[n]=raw
    return old


def before():
    _fence()
    check(CURRENT.resolve()==OLD and GATE.read_bytes()==b"writable","prior gate")
    files=m1._files()
    old=_old_sources(files)
    for n in (*m1.SERVICES,*m1.TIMERS):
        m1._verified(old,n,expected_release=OLD)
    check(all(ready(t) for t in m1.TIMERS),"prior alerts not armed")
    rank_guard(RANK_DIR)
    check(not OVERRIDE.exists() and not OVERRIDE.is_symlink(),"rank override collision")
    return files,old


def prepare():
    files,old=before()
    check(len({m1._account(job) for job in m1.JOBS})==2,"worker identities")
    for filename in ("m1_alerting.sql","m1_bootstrap.sql"):
        check((NEW/filename).read_bytes()==(OLD/filename).read_bytes(),"W17 expects unchanged schema")
    # No installation, bootstrap or capability reset on the existing extension.
    with owner() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        proof=m1._baseline(db)
        size=m1._tables(db)
    for n in m1.SERVICES:
        write(ETC/(TAG+"-"+n+".previous"),old[n],mode=0o600)
    return dict(**proof,**size,prior=m1._stats(),mode="OFF",schema_changed=False)


def activate():
    files,old=before()
    unit("disable","--now",*m1.TIMERS)
    for j in m1.JOBS:
        wait_idle(j)
    # The price guard is retained. Only the import directory of the existing schedule changes.
    wait_idle(RANK)
    for n in m1.SERVICES:
        m1._verified(old,n,expected_release=OLD)
        check((ETC/(TAG+"-"+n+".previous")).read_text("utf8")==old[n],"unit backup mismatch")
        write(SYSTEM/n,files[n],mode=0o644,replace=True)
    write(OVERRIDE,_worker_text(NEW),mode=0o644)
    unit("daemon-reload")
    rank_guard(NEW)
    m1._installed()
    run(["/usr/bin/systemd-analyze","verify",*[str(SYSTEM/n) for n in (*m1.SERVICES,*m1.TIMERS,RANK+".service")]])


def restore():
    _fence()
    old=_old_sources(m1._files())
    for n in m1.SERVICES:
        check((ETC/(TAG+"-"+n+".previous")).read_text("utf8")==old[n],"old alert backup drift")
        write(SYSTEM/n,old[n],mode=0o644,replace=True)
    if OVERRIDE.exists():
        write(OVERRIDE,_worker_text(RANK_DIR),mode=0o644,replace=True)
    unit("daemon-reload")
    rank_guard(RANK_DIR)
    for n in (*m1.SERVICES,*m1.TIMERS):
        m1._verified(old,n,expected_release=OLD)


def audit():
    # Compare only the first inherited waiting episodes. Newly observed issues remain independent.
    with m1._local(m1.LOGIN) as db:
        m1._restricted(db)
        groups=db.execute("""SELECT e.category,e.data->>'rule',count(*),
                  count(*) FILTER(WHERE i.verdict='waiting'),
                  count(*) FILTER(WHERE i.verdict='normal' AND NOT i.admitted
                       AND i.revision>e.revision AND EXISTS(SELECT 1 FROM alerting.incident_event z
                         WHERE (z.store_id,z.public_id,z.revision)=(i.store_id,i.public_id,i.revision)))
              FROM alerting.incident_event e JOIN alerting.incident i USING(store_id,public_id)
              WHERE e.store_id=%s AND e.action='waiting' AND e.revision=1
                AND e.created_at >= '2026-12-30T06:47:23Z' AND e.created_at<'2026-12-30T06:47:24Z'
              GROUP BY 1,2 ORDER BY 1,2""",(STORE,)).fetchall()
    return dict(old_waiting=groups,old_cleared=sum(row[4] for row in groups if row[0]!="rank"),
                old_still_waiting=sum(row[3] for row in groups if row[0]!="rank"),
                rank_directory=field(RANK+".service","WorkingDirectory"))
