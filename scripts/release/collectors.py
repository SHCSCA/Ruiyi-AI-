"""Service bindings and evidence checks for the approved single-store collectors."""
import json
import os
from pathlib import Path
import subprocess as sp
import sys
from host import (SYSTEM,NEW,OLD,ETC,TAG,STORE,CONFIG,PRIOR_COMMIT,HOURLY,REVIEWS,check,field,unit,
                  run,write,folder,event,digest,owner,capacity,runtime,root_check)

PARENT="ruiyi-w8-parent"
HOURS="ruiyi-focus-group-hours"
SP="ruiyi-openapi-ads"
CHANNEL="ruiyi-w9-ads"
LANES={
    "parent":(PARENT,"w8_parent_sync.py --closed-gaps","/opt/ruiyi/releases/v1.2.1"),
    "hour":(HOURS,"v6_focus_hour_job.py --rolling","/data/ruiyi-pc-v771/pilot"),
    "sp":(SP,"v6_api_ads_host.py --rolling","/data/ruiyi-ads-api-v4/pilot"),
    "channels":(CHANNEL,"w9_sync.py","/opt/ruiyi/releases/v1.2.2"),
}
SHARED=tuple(item[0] for item in LANES.values())
ROLLBACK=ETC/(TAG+"-prior-bindings.json")
OLD_FILES=ETC/(TAG+"-prior-files.json")
DROP="zzzz-ruiyi-release.conf"
PACING="StateDirectory=ruiyi-w8-parent\nStateDirectoryMode=0700\nEnvironment=RUIYI_PRODUCT_PACING=1\n"


def inventory(prior,*,save=False):
    root_check()
    check(prior["base"]==PRIOR_COMMIT and set(prior["files"])==set(LANES),"collector inventory base")
    all_counts={}
    for lane,(name,command,legacy) in LANES.items():
        service=name+".service"
        actual=field(service,"WorkingDirectory")
        check(actual in (legacy,str(OLD)) and field(service,"User")=="ruiyi-pilot" and
              command in field(service,"ExecStart"),"unexpected collector binding")
        root=Path(actual)
        check(root.resolve(strict=True)==root and root.stat().st_uid==0,"untrusted legacy directory")
        files={}
        for p in root.rglob("*"):
            check(not p.is_symlink(),"linked collector input")
            if not p.is_file():
                continue
            n=p.relative_to(root).as_posix()
            if n=="v6_focus_members.private.json":
                check(p.read_bytes()==(OLD/n).read_bytes(),"private roster mismatch")
                continue
            check(n in prior["files"][lane] and p.stat().st_size<12000000,"unreviewed collector file")
            files[n]=digest(p.read_bytes())
        check(files==prior["files"][lane],"unreviewed collector drift")
        all_counts[name]=len(files)
    if save:
        write(OLD_FILES,json.dumps(prior,sort_keys=True),mode=0o600)
    event("checked_prior_files",files=all_counts,base=prior["base"])


def additions():
    additions={}
    for _,(name,cmd,_) in LANES.items():
        check(cmd in field(name+".service","ExecStart"),"collector command changed")
        body="[Service]\nWorkingDirectory="+str(NEW)+"\nEnvironment=PYTHONPATH=/opt/ruiyi/runtime\n"
        if name==PARENT:
            body+=PACING+"TimeoutStartSec=840s\n"
        additions[name+".service"]=body
    additions[PARENT+".timer"]="[Timer]\nOnCalendar=\nOnCalendar=*-*-* *:36:00 UTC\nPersistent=false\n"
    return additions


def snapshot(overrides):
    previous={}
    for name in overrides:
        path=SYSTEM/(name+".d")/DROP
        if path.exists():
            check(not path.is_symlink() and path.stat().st_uid==0,"untrusted prior override")
            body=path.read_text("utf-8")
        elif name.endswith(".service"):
            body="[Service]\nWorkingDirectory="+field(name,"WorkingDirectory")+"\n"
        elif name==PARENT+".timer":
            body="[Timer]\nOnCalendar=\nOnCalendar=*-*-* 10:36:00 UTC\nPersistent=false\n"
        else:
            raise RuntimeError("unknown prior schedule")
        check("Credential" not in body and "PASSWORD" not in body,"private override")
        previous[name]=body
    write(ROLLBACK,json.dumps(previous,sort_keys=True),mode=0o600)


def restore():
    # Keep all evidence and the new package. The safety route stays read-only
    # and all scheduling remains off until the operator confirms the incident.
    if ROLLBACK.exists():
        check(ROLLBACK.resolve()==ROLLBACK and ROLLBACK.stat().st_uid==0,"invalid override backup")
        previous=json.loads(ROLLBACK.read_bytes())
        for name,text in previous.items():
            check(name.split(".")[0] in (*SHARED,HOURLY,REVIEWS),"invalid unit")
            directory=SYSTEM/(name+".d")
            folder(directory)
            write(directory/DROP,text,mode=0o644,replace=True)
        unit("daemon-reload")
        event("bindings_restored",units=sorted(previous))


def verify():
    metadata=json.loads((NEW/"release.json").read_bytes())
    check(metadata["version"]==TAG,"wrong candidate")
    for file,expected in metadata["files"].items():
        if file.endswith((".py",".sql")):
            check(digest((NEW/file).read_bytes())==expected,"runtime source drift")
    for s,command,_ in LANES.values():
        check(field(s+".service","WorkingDirectory")==str(NEW) and
              command in field(s+".service","ExecStart"),"wrong collector directory")
    check(":36:00" in field(PARENT+".timer","TimersCalendar"),"parent schedule")
    event("collector_bindings",version=TAG,services=sorted(SHARED),commit=metadata["commit"])


def repair(action):
    from lanes import paused
    paused()
    runtime(NEW)
    commands={"restore_channels":("w9_sync.py","--restore-local"),
              "repair_hours":("w12_hour_repair.py","--apply")}
    script,mode=commands[action]
    with owner() as db:
        capacity(db)
    check((NEW/script).resolve(strict=True)==NEW/script,"repair runtime")
    receipt=ETC/(TAG+"-"+action+".json")
    check(not receipt.exists() and not receipt.is_symlink(),"local repair already requested")
    # No upstream configuration, session, or unconstrained arguments.
    cmd=["/usr/sbin/runuser","-u","ruiyi-pilot","--","/usr/bin/env","-i",
         "PATH=/usr/bin:/bin","LANG=C.UTF-8","PYTHONPATH=/opt/ruiyi/runtime",
         "RUIYI_STORAGE_BACKEND=v6_pg","RUIYI_V6_STAGE=preview","RUIYI_V6_STORE="+STORE,
         "RUIYI_V6_DEPLOYMENT=gotonovo-us-test","RUIYI_W5_ACTIVE=1","RUIYI_INTRADAY_SLOT=1",
         "/opt/ruiyi-pilot/.venv/bin/python","-B","-u",script,mode]
    with receipt.open("xb") as out:
        os.fchmod(out.fileno(),0o600)
        p=sp.run(cmd,cwd=NEW,stdin=sp.DEVNULL,stdout=out,stderr=sp.DEVNULL,timeout=580)
        out.flush()
        os.fsync(out.fileno())
    records=[json.loads(x) for x in receipt.read_bytes().splitlines() if x.startswith(b"{")]
    check(records,"missing local repair result")
    data=records[-1]
    if p.returncode:
        event("repair_error",action=action,kind=data.get("error") or data.get("reason"),
              frames=data.get("frames"),sqlstate=data.get("sqlstate"))
        raise RuntimeError("local repair withheld")
    check(data["requests"]==0,"unexpected upstream call")
    if action=="repair_hours":
        check(data["passed"] and len(data["days"])==3,"hour evidence")
    else:
        check(data["status"] in ("restored","retained"),"catalog evidence")
    event(action,report=data)


def parents():
    from lanes import paused,wait_idle
    paused()
    runtime(NEW)
    with owner() as db:
        capacity(db)
    wait_idle(PARENT)
    item=PARENT+".service"
    check(field(item,"WorkingDirectory")==str(NEW),"parent binding")
    from datetime import datetime,timezone
    from zoneinfo import ZoneInfo
    started=datetime.now(timezone.utc)
    result=sp.run(["/usr/bin/systemctl","start",item],stdin=sp.DEVNULL,capture_output=True,timeout=900)
    invocation=field(item,"InvocationID")
    # Read the collector's own current summary, never a previous successful run.
    date=started.astimezone(ZoneInfo("America/Los_Angeles")).date()
    path=Path("/var/lib/ruiyi-w8-parent")/f"parent-{date}.jsonl"
    check(path.resolve(strict=True)==path and path.is_file() and path.stat().st_size<8000000,"parent report")
    items=[r for r in map(json.loads,path.read_text("utf8").splitlines()) if r.get("event")=="parent_run"
           and datetime.fromisoformat(r["at"])>=started and (not invocation or r.get("invocation_id")==invocation)]
    check(len(items)==1,"parent outcome not available")
    record=items[-1]
    event("parents",report={k:record.get(k) for k in ("status","through","source_release_id","requests",
        "accepted","withheld","expected","verified","missing_dates","november_dates","november_expected",
        "november_verified","november_missing","elapsed_ms","quota_wait_ms")})
    check(result.returncode==0 and record["status"]=="complete" and record["expected"]==record["verified"]==120
          and record["november_expected"]==record["november_verified"] and not record["november_missing"],
          "parent differences require review")


def sp_status():
    """Read only the new invocation's whitelisted timing and outcome fields."""
    import re
    from lanes import ensure
    ensure(TAG)
    service=SP+".service"
    check(field(service,"WorkingDirectory")==str(NEW),"SP runtime")
    cmd=["/usr/bin/journalctl","--no-pager","--all","-u",service,"-n","30","-o","json"]
    for line in reversed(run(cmd).splitlines()):
        info=json.loads(line)
        raw=info.get("MESSAGE","")
        if not isinstance(raw,str) or not raw.startswith("{"):
            continue
        data=json.loads(raw)
        if not isinstance(data.get("items"),list) or not isinstance(data.get("seconds"),dict):
            continue
        keys=("day","age","endpoint_id","variant","reason","status","provider_status","seconds","timings","elapsed_ms")
        results=[{k:job[k] for k in keys if k in job} for job in data["items"]]
        event("sp_report",journal_usec=info["__REALTIME_TIMESTAMP"],status=data["status"],counts=data["counts"],
              attempted=data["attempted"],items=results,timings=data.get("seconds",data.get("timings")),
              unit=field(service,"Result"),active=field(service))
        return
    raise RuntimeError("no SP report")


def search_history():
    """Run just #6/#10 historical gaps through the existing OpenAPI account and manual queue."""
    from lanes import paused,verify_file,wait_idle
    from datetime import datetime,timezone
    paused()
    runtime(NEW)
    with owner() as db:
        capacity(db)
    for name in (SP,HOURS,"ruiyi-openapi-negatives"):
        wait_idle(name)
    clock=datetime.now(timezone.utc)
    check(26<=clock.minute<=41,"search history window")
    base=SYSTEM/(SP+".service")
    verify_file(base)
    check(field(SP+".service","FragmentPath")==str(base) and
          field(SP+".service","WorkingDirectory")==str(NEW),"wrong SP collector")
    body=base.read_text("utf8")
    check("v6_api_ads_host.py --rolling" in body and "Type=oneshot" in body and
          "User=ruiyi-pilot" in body and "LoadCredentialEncrypted=" in body and
          "Restart=no" in body and "[Install]" not in body.split("[Service]")[0],"untrusted SP unit")
    name=CONFIG["lane"]+"-search-history.service"
    receipt=ETC/(TAG+"-search-history.jsonl")
    check(not receipt.exists() and not receipt.is_symlink(),"search history already requested")
    content=body.split("[Install]")[0]+"\n[Service]\nWorkingDirectory="+str(NEW)+"""
Environment=PYTHONPATH=/opt/ruiyi/runtime
ExecStart=
ExecStart=/opt/ruiyi-pilot/.venv/bin/python -B -u w12_search_repair.py --apply
TimeoutStartSec=790s
StandardOutput=append:"""+str(receipt)+"\nStandardError=journal\n"
    write(SYSTEM/name,content,mode=0o600)
    unit("daemon-reload")
    check(field(name,"WorkingDirectory")==str(NEW) and not field(name,"DropInPaths") and
          field(name)=="inactive" and "w12_search_repair.py --apply" in field(name,"ExecStart"),
          "search unit binding")
    with receipt.open("xb") as f:
        os.fchmod(f.fileno(),0o600)
    p=sp.run(["/usr/bin/systemctl","start",name],capture_output=True,stdin=sp.DEVNULL,timeout=835)
    rows=[json.loads(x) for x in receipt.read_bytes().splitlines() if x.startswith(b"{")]
    event("search_history",report=rows)
    check(p.returncode==0 and len(rows)==2 and rows[-1]["status"]=="finished"
          and rows[-1]["remaining"]==0 and rows[-1]["attempted"]==sum(rows[0]["by_endpoint"].values()),
          "search history incomplete")


def _review_snapshot(db,day):
    row=db.execute("""WITH h AS (SELECT store_id,sid,scope_id,release_id,last_day,last_day-1 AS closed_through
             FROM v6.focus_manifest WHERE store_id=%s ORDER BY release_id DESC LIMIT 1)
        SELECT h.release_id,h.last_day,h.closed_through,count(*),count(DISTINCT f.child_asin),
               count(DISTINCT f.parent_asin),sum(f.spend),sum(f.ad_sales_amount),
               count(f.spend),count(f.ad_sales_amount)
        FROM h JOIN v6.focus_release_day d USING(store_id,scope_id,release_id)
        JOIN v6.focus_product_daily f USING(store_id,sid,scope_id,batch_id,report_date)
        WHERE d.report_date=%s AND f.currency_code='USD' AND f.source_scope='asin'
        GROUP BY 1,2,3""",(STORE,day)).fetchone()
    check(row and row[2]==day and row[3:6]==(28,28,4) and row[8:]==(28,28),"unexpected review scope")
    return dict(source=row[0],today=str(row[1]),day=str(day),spend=str(row[6]),ad_sales=str(row[7]))


def rolling():
    """One controlled normal --due pass. No retry of an uncertain or partially completed run."""
    from datetime import datetime,timedelta,date
    from zoneinfo import ZoneInfo
    from lanes import paused,wait_idle,verify_file,template
    paused()
    runtime(NEW)
    now=datetime.now(ZoneInfo("America/Los_Angeles"))
    day=date.fromisoformat(CONFIG["review_day"])
    check(now.date()==day+timedelta(days=1) and (10<=now.minute<=16 or 31<=now.minute<=39),
          "outside controlled review window")
    for name in (REVIEWS,PARENT,SP,HOURS,CHANNEL,"ruiyi-openapi-negatives"):
        wait_idle(name)
    with owner() as db:
        capacity(db)
        before=_review_snapshot(db,day)
        check(not db.execute("""SELECT 1 FROM v6.focus_recheck WHERE store_id=%s AND
              run_day=%s AND checkpoint>0 LIMIT 1""",(STORE,now.date())).fetchone(),"regular review already recorded")
        check(db.execute("""SELECT source_release_id FROM w5.publish_manifest
              WHERE store_id=%s AND head""",(STORE,)).fetchone()==(before["source"],),"unpublished product version")
    name=CONFIG["lane"]+"-rolling.service"
    receipt=ETC/(TAG+"-rolling.jsonl")
    check(not receipt.exists() and not receipt.is_symlink(),"review already attempted")
    base=SYSTEM/(REVIEWS+".service")
    verify_file(base)
    body=base.read_text("utf8")
    check(field(REVIEWS+".service","FragmentPath")==str(base) and
          field(REVIEWS+".service","WorkingDirectory")==str(NEW) and
          all(x in body for x in ("RUIYI_FOCUS_OPENAPI=relay","LoadCredentialEncrypted=lx-relay:",
              "Type=oneshot","User=ruiyi-pilot","v6_focus_recheck.py --due")), "bad review template")
    content=body.split("[Install]")[0]+"\n[Service]\n"+PACING+f"""WorkingDirectory={NEW}
Environment=RUIYI_INTRADAY_SLOT=1 RUIYI_RECHECK_RELEASE=1
ExecStart=
ExecStart=/opt/ruiyi-pilot/.venv/bin/python -B -u v6_focus_recheck.py --due
Restart=no
TimeoutStartSec=870s
StandardOutput=append:{receipt}
StandardError=journal
"""
    write(SYSTEM/name,content,mode=0o600)
    unit("daemon-reload")
    check(template(name)==content and field(name)=="inactive" and field(name,"WorkingDirectory")==str(NEW)
          and "v6_focus_recheck.py --due" in field(name,"ExecStart"),"review binding")
    paused()
    check(datetime.now(ZoneInfo("America/Los_Angeles")).hour==now.hour, "review hour changed")
    with receipt.open("xb") as stream:
        os.fchmod(stream.fileno(),0o600)
    event("regular_review_requested",before=before)
    proc=sp.run(["/usr/bin/systemctl","start",name],stdin=sp.DEVNULL,capture_output=True,timeout=900)
    rows=[json.loads(v) for v in receipt.read_bytes().splitlines() if v.startswith(b"{")]
    check(len(rows)==1,"missing rolling receipt")
    data=rows[0]
    with owner() as db:
        capacity(db)
        after=_review_snapshot(db,day)
    fields=("status","reason","elapsed_ms","prior_release_id","release_id","quota_wait_ms","pending","failures","rows")
    days=[{k:x.get(k) for k in ("day","checkpoint","revised","amounts","fields","checked_at","source_sha256")}
          for x in data.get("days",[])]
    event("regular_review_result",before=before,after=after,days=days,**{k:data.get(k) for k in fields})
    ages=(*range(1,15),30,60)
    expected={(str(now.date()-timedelta(days=a)),a) for a in ages}
    check(proc.returncode==0 and data["status"] in ("reviewed","revised") and not data.get("pending")
          and not data.get("failures") and data["prior_release_id"]==before["source"]
          and data["release_id"]==after["source"] and data["rows"]==28*len(ages)
          and len(days)==len(ages) and {(x["day"],x["checkpoint"]) for x in days}==expected,
          "regular review incomplete")
