"""Preheat a separate web/refresh lane, drain old timers before cutover, preserve all prior releases."""
from datetime import datetime
import json
import os
import re
import socket
import time
from zoneinfo import ZoneInfo

from host import (COLD, CONFIG, CURRENT, CYCLIC, ETC, GATE, HOURLY, JOB, LANE, M1, M11, NEW, OLD, OLDJOB,
                  OLDREFRESH, OLDTODAY, OLDWEB, PORTS, PRIOR, PRIOR_COMMIT, PRIOR_LANE, REFRESH, RELEASES, REVIEWS,
                  SAFE, SOCKET, STAGED, SYSTEM, TAG, TODAY, WEB, capacity, check, cold_folder, confirm_site,
                  digest, event, field, folder, head, install, migrate, move_to, owner, ready, root_check,
                  routed, run, runtime, socket_ready, unit, wait_idle, warm, write)
import httpx

from m1_version import is_m2
import collectors
import m1_units
if M11:
    import m11_rollout
M2=is_m2(TAG)
if M2:
    import m2_rollout
SHARED = (HOURLY, REVIEWS,*collectors.SHARED)
BASE = (OLDJOB, OLDTODAY)
CURRENT_JOBS = (JOB, TODAY)
BACKFILL = LANE+"-alignment.service"
RESULT = ETC/(TAG+"-alignment.jsonl")
PT = ZoneInfo("America/Los_Angeles")


def verify_file(path):
    check(path.resolve(strict=True)==path and path.is_file() and path.stat().st_uid==0
          and not path.stat().st_mode & 0o022, "untrusted unit path")


def template(name):
    path = SYSTEM/name
    verify_file(path)
    check(field(name,"FragmentPath")==str(path) and not field(name,"DropInPaths"), "untrusted unit")
    return path.read_text("utf8")


def workers():
    files = {}
    for name in (OLDWEB,OLDREFRESH,OLDJOB+".service",OLDJOB+".timer",OLDTODAY+".service",OLDTODAY+".timer"):
        src = template(name)
        if name.endswith(".service"):
            check(src.count("WorkingDirectory="+str(OLD))==1 and "User=ruiyi-pilot" in src and
                  "W10_ISOLATED" not in src and "[Service]" in src, "worker identity")
        if name==OLDWEB:
            check(src.count(f"port={PORTS[PRIOR]},")==1 and "127.0.0.1" in src and "RUIYI_READ_ONLY=0" in src
                  and "RUIYI_W5_CACHE_PREFIX=ruiyi:single:us:"+PRIOR in src and "ruiyi-w7-cache" in src,
                  "web configuration")
            src = src.replace(f"port={PORTS[PRIOR]},", f"port={PORTS[TAG]},")
            if M11:
                check(src.count("RUIYI_M1_ENABLED=1")==1 and "RUIYI_M1_PROJECT_DSN" not in src
                      and "RUIYI_M1_EVAL_DSN" not in src,"unexpected alert Web settings")
                if M2:
                    src=m2_rollout.web(src)
            elif M1:
                check("RUIYI_M1_" not in src,"pre-existing M1 Web configuration")
                src += "\n[Service]\nEnvironment=RUIYI_M1_ENABLED=1\n"
        elif name==OLDREFRESH:
            check("RuntimeDirectory="+PRIOR_LANE in src and "RUIYI_FOCUS_OPENAPI=relay" in src
                  and "RUIYI_WRITE_GATE_FILE="+str(GATE) in src and "LoadCredentialEncrypted=lx-relay:" in src
                  and "w10_worker.py --serve" in src, "refresh isolation")
            if "ReadWritePaths="+str(COLD) not in src:
                src += "\n[Service]\nReadWritePaths="+str(COLD)+"\n"
        elif name==OLDTODAY+".timer":
            check("Persistent=false" in src and "OnCalendar=*-*-* *:01,16,31,46:00 UTC" in src
                  and "Unit="+OLDTODAY+".service" in src and
                  not re.search(r"(?m)^On(?:Boot|Startup|Active|UnitActive|UnitInactive)Sec=",src), "today cadence")
        elif name==OLDTODAY+".service":
            check("w10_worker.py --tick" in src and OLDREFRESH in src, "tick entry")
        elif name==OLDJOB+".timer":
            check("OnUnitInactiveSec=300s" in src and "OnActiveSec=300s" in src and
                  "Unit="+OLDJOB+".service" in src, "project cadence")
        else:
            check("w5_projector.py --once" in src, "project entry")
        if name==OLDJOB+".service":
            src += "\n[Service]\nTimeoutStartSec=780s\n"
        target = name.replace(PRIOR_LANE,LANE)
        # Replace only complete release paths/cache namespaces. Older version strings may be prefixes.
        content = src.replace(PRIOR,TAG).replace(PRIOR_LANE,LANE)
        if target.endswith(".service"):
            if "RUIYI_REFRESH_LANE=" not in content:
                content += "\n[Service]\nEnvironment=RUIYI_INTRADAY_SLOT=1 RUIYI_REFRESH_LANE="+LANE+"\n"
            check("RUIYI_INTRADAY_SLOT=1" in content and "RUIYI_REFRESH_LANE="+LANE in content,
                  "missing slot configuration")
        files[target] = content
    return files


def focus_settings():
    result = {}
    for name, command in ((HOURLY,"v6_focus_job.py --rolling"), (REVIEWS,"v6_focus_recheck.py --due")):
        service = name+".service"
        check(field(service,"User")=="ruiyi-pilot" and command in field(service,"ExecStart"), "focus entry")
        text = "[Service]\nWorkingDirectory="+str(NEW)+"\nEnvironment=RUIYI_INTRADAY_SLOT=1\n"
        if name==HOURLY:
            text += "ReadWritePaths="+str(COLD)+"\n"
        else:
            # A timer restarted by deployment must not replay a missed wake. The signed
            # one-shot below is a distinct, explicitly requested regular --due pass.
            text += collectors.PACING+"""TimeoutStartSec=2700s
ExecCondition=/usr/bin/python3 -I -B -c "from datetime import datetime; from zoneinfo import ZoneInfo; raise SystemExit(int(datetime.now(ZoneInfo('Asia/Shanghai')).timetuple()[3:5] != (7,0)))"
"""
        result[service] = text
    result[REVIEWS+".timer"] = ("[Timer]\nOnCalendar=\nOnCalendar=*-*-* 07:00:00 Asia/Shanghai\n"
                               "Persistent=false\n")
    result.update(collectors.additions())
    return result


def alignment_unit():
    # Use the same restricted user, credential references, writable paths and relay policy as --due.
    base = SYSTEM/(REVIEWS+".service")
    verify_file(base)
    check(field(REVIEWS+".service","FragmentPath")==str(base),"review unit location")
    src = base.read_text("utf-8")
    check("RUIYI_FOCUS_OPENAPI=relay" in src and "LoadCredentialEncrypted=lx-relay:" in src
          and "User=ruiyi-pilot" in src and "Type=oneshot" in src, "alignment isolation")
    runner = "november" if CONFIG.get("november") else "december"
    return src + "\n[Service]\n" + collectors.PACING + f"""WorkingDirectory={NEW}
Environment=RUIYI_INTRADAY_SLOT=1
ExecStart=
ExecStart=/opt/ruiyi-pilot/.venv/bin/python -B -u v6_focus_recheck_{runner}.py --apply
Restart=no
TimeoutStartSec=840s
StandardOutput=append:{RESULT}
StandardError=journal
"""


def deploy_settings():
    overrides = focus_settings()
    collectors.snapshot(overrides)
    for name, content in overrides.items():
        directory = SYSTEM/(name+".d")
        folder(directory)
        path = directory/"zzzz-ruiyi-release.conf"
        if path.exists():
            verify_file(path)
            if path.read_text("utf-8")!=content:
                write(ETC/(TAG+"-"+name+".previous"),path.read_bytes(),mode=0o600)
        write(path,content,mode=0o644,replace=True)
    unit("daemon-reload")
    for name in overrides:
        check(str(SYSTEM/(name+".d/zzzz-ruiyi-release.conf")) in field(name,"DropInPaths").split(),
              "focus override unavailable")
    for name in SHARED:
        check(field(name+".service","WorkingDirectory")==str(NEW), "wrong focus directory")
    check(str(COLD) in field(HOURLY+".service","ReadWritePaths"), "missing closing archive permission")
    schedule=field(REVIEWS+".timer","TimersCalendar")
    check(schedule.count("OnCalendar=")==1 and "07:00:00" in schedule and
          "Asia/Shanghai" in (SYSTEM/(REVIEWS+".timer.d")/collectors.DROP).read_text("utf8")
          and field(REVIEWS+".timer","Persistent")=="no",
          "review timer unavailable")


def ensure(tag):
    root_check()
    confirm_site()
    check(CURRENT.resolve(strict=True)==RELEASES/tag and routed(tag) and GATE.read_bytes()==b"writable",
          "wrong live route or gate")


def prepare(archive, info):
    ensure(PRIOR)
    check((OLD/"release.json").is_file() and
          json.loads((OLD/"release.json").read_bytes())["commit"]==PRIOR_COMMIT, "prior commit mismatch")
    check(all(ready(name) for name in (OLDWEB,OLDREFRESH,"ruiyi-w7-safe.service","ruiyi-w7-cache.service"))
          and field(OLDWEB,"WorkingDirectory")==str(OLD),"rollback services")
    check(all(ready(n+".timer") for n in (*BASE,*SHARED)), "legacy schedules not running")
    for tag in (PRIOR,SAFE):
        from host import route_text
        check((RELEASES/tag/"route.nginx").read_text("utf8")==route_text(tag), "rollback descriptor")
        warm(tag)
    previous = {n:field(n+".timer") for n in (*BASE,*CYCLIC)}
    with socket.socket() as sock:
        check(sock.connect_ex(("127.0.0.1",PORTS[TAG]))!=0 or
              (SYSTEM/WEB).exists() and ready(WEB) and field(WEB,"WorkingDirectory")==str(NEW), "reserved port")
    files = workers()
    focus_settings()
    if CONFIG["december"] or CONFIG.get("november"):
        files[BACKFILL] = alignment_unit()
    for name in files:
        if (SYSTEM/name).exists():
            check(template(name)==files[name] and (name in (WEB,REFRESH) or field(name)=="inactive"),
                  "candidate service collision")
    install(archive,info)
    runtime(NEW)
    approved = head()
    cold_folder()
    migrate()
    if M2:
        event("m2_prepared",**m2_rollout.prepare())
    elif M11:
        event("m11_prepared",**m11_rollout.prepare())
    elif M1:
        event("m1_prepared", **m1_units.prepare())
    for name, content in files.items():
        write(SYSTEM/name, content, mode=0o644)
    unit("daemon-reload")
    run(["/usr/bin/systemd-analyze","verify",*[str(SYSTEM/n) for n in files]])
    check(all(template(n)==files[n] for n in files), "unexpected unit contents")
    unit("start",REFRESH,WEB)
    deadline = time.monotonic()+45
    while True:
        check(time.monotonic()<deadline and field(WEB)!="failed" and field(REFRESH)!="failed", "startup failed")
        if socket_ready():
            try:
                warm(TAG)
                break
            except httpx.ConnectError:
                pass
        time.sleep(.3)
    check(ready(WEB) and field(WEB,"WorkingDirectory")==str(NEW) and routed(PRIOR), "warmup")
    check(all(field(n+".timer")==v for n,v in previous.items()), "existing schedule changed")
    receipt = dict(index=digest((NEW/"release.json").read_bytes()),units={n:digest(t.encode()) for n,t in files.items()})
    write(STAGED,json.dumps(receipt,sort_keys=True),mode=0o600)
    return event("prepared",release=TAG,live=PRIOR,port=PORTS[TAG],head=approved["release"],
                 socket=True,prior_timers=previous,refresh_requested=False)


def drain(names, *, retire=False):
    timers = [n+".timer" for n in names]
    unit("stop",*timers)
    for name in names:
        wait_idle(name)
    if retire:
        unit("disable",*timers)
    check(all(field(t)=="inactive" for t in timers), "timers still active")


def protect():
    """A confirmed failure always closes writes before selecting the preheated PostgreSQL reader."""
    root_check()
    pending_fence=False
    if M2:
        try:
            m2_rollout.quiesce("protect")
        except Exception:
            # Never leave the write gate open while the DB is unavailable.
            # The W18 rollback also independently requires a committed sender fence.
            pending_fence=True
            event("m2_stop_incomplete")
    write(GATE,"readonly",replace=True)
    if M1:
        try:
            event("m1_isolated",**m1_units.stop())
        except Exception:
            event("m1_stop_incomplete")
    confirm_site()
    warm(SAFE)
    move_to(SAFE)
    for timer in (*BASE,*CURRENT_JOBS,*SHARED):
        if field(timer+".timer","LoadState")=="loaded":
            unit("disable","--now",timer+".timer")
    for service in (OLDREFRESH,REFRESH):
        if field(service,"LoadState")=="loaded":
            unit("disable","--now",service)
    collectors.restore()
    check(not pending_fence,"sender fence incomplete in protected mode")
    return event("fallback",release=SAFE,gate=GATE.read_text().strip(),https=routed(SAFE))


def arm():
    ensure(TAG)
    if M2:
        m2_rollout.ensure_off()
    check(all(field(n+".timer")=="inactive" for n in BASE) and ready(WEB) and socket_ready(),
          "prior workers still active or candidate not ready")
    check(all(field(n+".service","WorkingDirectory")==str(NEW) for n in SHARED), "shared directory")
    names = [n+".timer" for n in (*CURRENT_JOBS,*SHARED)]
    unit("enable","--now",*names)
    check(all(ready(n) for n in names), "timer activation failed")
    if M1:
        event("m1_scheduled",**m1_units.arm())
    return event("activated",release=TAG,timers=names)


def switch():
    ensure(PRIOR)
    if M2:
        m2_rollout.ensure_off(initial=True,staged=True)
    verify_file(STAGED)
    receipt = json.loads(STAGED.read_bytes())
    check(receipt["index"]==digest((NEW/"release.json").read_bytes()) and all(
        digest(template(n).encode())==value for n,value in receipt["units"].items()), "staged drift")
    check(all(ready(n+".timer") for n in (*BASE,*SHARED)) and ready(WEB) and socket_ready()
          and not any(ready(n+".timer") for n in CURRENT_JOBS), "workers not staged")
    collectors.inventory(json.loads(collectors.OLD_FILES.read_bytes()))
    if M1:
        if M11:
            m11_rollout.before()
        else:
            m1_units._installed()
        check(not m1_units.CLAIM.exists() and not m1_units.DONE.exists(), "M1 first pass previously attempted")
    warm(TAG)
    warm(SAFE)
    # No changes to existing schedules until all preconditions, warmups and head checks pass.
    approved = head()
    if M11:
        # Recovery must already have the verified prior bindings if activation fails.
        # deploy_settings() rechecks this same receipt before it changes any override.
        collectors.snapshot(focus_settings())
    try:
        drain(BASE,retire=True)
        drain(SHARED)
        if M11:
            m11_rollout.activate()
        if M2:
            m2_rollout.bind()
        unit("disable","--now",OLDREFRESH)
        deploy_settings()
        collectors.verify()
        approved = head()
        unit("enable",WEB,REFRESH)
        move_to(TAG)
        if M1:
            proof=m1_units.first()
            if M2:
                event("m2_first",**m11_rollout.first_receipt(proof),notification=m2_rollout.ensure_off())
            elif M11:
                event("m11_first",**m11_rollout.first_receipt(proof))
            else:
                event("m1_first",**proof)
        arm()
        # Retire the old idle pools only after the new TLS route is verified.
        # Keep all packages and fallback descriptors in place.
        unit("disable","--now",OLDWEB)
        return event("promoted",release=TAG,head=approved["release"],catalog_id=approved["catalog_id"],
                     nginx_test=True,nginx_reload=True,socket=True,refresh_requested=False)
    except BaseException:
        protect()
        raise


def pause():
    ensure(TAG)
    if M2:
        m2_rollout.quiesce("pause")
    check(all(ready(n+".timer") for n in (*SHARED,*CURRENT_JOBS)), "timers not active")
    try:
        if M1:
            drain(m1_units.JOBS,retire=True)
        drain((*SHARED,*CURRENT_JOBS))
        return event("paused",release=TAG,scope=[*SHARED,*CURRENT_JOBS])
    except BaseException:
        arm()
        raise


def paused():
    ensure(TAG)
    if M2:
        m2_rollout.ensure_off()
    check(all(field(n+".timer")=="inactive" for n in (*SHARED,*CURRENT_JOBS,*BASE)), "timer active")
    check(ready(WEB) and socket_ready(),"lane unavailable")
    if M1:
        check(all(field(n)=="inactive" for n in (*m1_units.TIMERS,*m1_units.SERVICES)),
              "alert jobs not drained")


def rollback_m1():
    """Explicit operator action only. Reuse signed old files and bindings, never drop M1 data."""
    check(M1 and CURRENT.resolve(strict=True) in (NEW,RELEASES/SAFE),"not the M1 rollback pair")
    root_check()
    confirm_site()
    check(json.loads((OLD/"release.json").read_bytes())["commit"]==PRIOR_COMMIT,"old commit mismatch")
    check(collectors.ROLLBACK.is_file(),"old bindings missing")
    verify_file(collectors.ROLLBACK)
    if M2:
        m2_rollout.quiesce("rollback")
    write(GATE,"readonly",replace=True)
    try:
        m1_units.stop()
        drain((*CURRENT_JOBS,*SHARED),retire=True)
        unit("disable","--now",REFRESH)
        collectors.restore()
        if M11:
            m11_rollout.restore()
        if M2:
            m2_rollout.bind(restore=True)
        collectors.inventory(json.loads(collectors.OLD_FILES.read_bytes()))
        check(all(field(n+".service","WorkingDirectory")==str(OLD) for n in SHARED),
              "old bindings not restored")
        unit("enable","--now",OLDREFRESH,OLDWEB)
        deadline=time.monotonic()+50
        old_socket=SOCKET.parent.parent/PRIOR_LANE/"refresh.sock"
        while not (ready(OLDWEB) and ready(OLDREFRESH) and old_socket.is_socket()):
            check(time.monotonic()<deadline,"old lane unavailable")
            time.sleep(.3)
        warm(PRIOR)
        move_to(PRIOR)
        check(routed(PRIOR) and CURRENT.resolve()==OLD,"old HTTPS route")
        unit("disable","--now",WEB)
        write(GATE,"writable",replace=True)
        timers=[n+".timer" for n in (*BASE,*SHARED)]
        if M11:
            timers.extend(m1_units.TIMERS)
        unit("enable","--now",*timers)
        check(all(ready(n) for n in timers),"old timers not armed")
        return event("m1_rollback",release=PRIOR,retained=True,https=True)
    except BaseException:
        protect()
        raise


def catchup():
    paused()
    november=CONFIG.get("november")
    check((november or CONFIG["december"]) and template(BACKFILL)==alignment_unit(),"unexpected one-shot")
    clock = datetime.now(PT)
    check(clock.date().isoformat()>="2026-12-29" and 10<=clock.minute<=(40 if november else 47),
          "outside approved catchup window")
    first,last=("2026-11-01","2026-11-30") if november else ("2026-12-01","2026-12-28")
    current = head()
    check(current["through"]>="2026-12-28","still intraday")
    with owner() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conflict = db.execute("""SELECT EXISTS (
              SELECT FROM lx_source.receipt WHERE store_id='GOTONOVO-US'
                AND attrs->>'kind'='focus_product_capture_v1'
                AND (attrs->>'day' BETWEEN %s AND %s
                     OR attrs#>>'{query,start_date}' BETWEEN %s AND %s)
                AND acquired_at>=date_trunc('hour',transaction_timestamp()))""",(first,last,first,last)).fetchone()
        check(conflict==(False,),"wait for next hour before catchup")
    check(not RESULT.exists() and not RESULT.is_symlink() and field(BACKFILL)=="inactive","catchup already attempted")
    # Exclusive file also guards against a lost SSH response. Never replay a successful or ambiguous invocation.
    with RESULT.open("xb") as f:
        os.fchmod(f.fileno(),0o600)
    try:
        unit("start",BACKFILL,timeout=895)
    except RuntimeError:
        for line in RESULT.read_bytes().splitlines():
            if line.startswith(b"{"):
                data = json.loads(line)
                if data.get("status")=="withheld" and re.fullmatch("[a-z0-9_]{1,60}",data.get("reason","")):
                    keys=("amount","volume","order_items","spend","ad_sales_amount")
                    event("withheld",reason=data["reason"],amounts={k:{f:data[k][f] for f in keys if f in data[k]}
                          for k in ("lingxing","daily_sum") if isinstance(data.get(k),dict)},
                          unequal_cells=data.get("unequal_cells"))
        raise
    check(field(BACKFILL,"Result")=="success","catchup failed")
    return alignment()


def alignment():
    root_check()
    verify_file(RESULT)
    rows = [json.loads(v) for v in RESULT.read_bytes().splitlines() if v.startswith(b"{")]
    result, = [r for r in rows if r.get("status") in ("revised","reviewed")]
    november=CONFIG.get("november")
    count=30 if november else 28
    fields=("amount","volume","spend","ad_sales_amount")+(("order_items",) if november else ())
    check(result["unequal_cells"]==0 and result["after"]==result["lingxing"]==result["daily_sum"] and
          result["catchup_days"]==(30 if november else 27) and
          result["closed_day"]==("2026-11-30" if november else "2026-12-28") and
          result["checked_cells"]==count*28*len(fields) and len(result["days"])==count,"alignment mismatch")
    return event("alignment",status=result["status"],prior_release_id=result["prior_release_id"],
                 release_id=result["release_id"],days=len(result["days"]),unequal_cells=result["unequal_cells"],
                 revised_dates=[d["day"] for d in result["days"] if d["revised"]],
                 control_at=result["control_at"],control_sha256=result["control_sha256"],
                 checked_cells=result["checked_cells"],closed_day_revised=result["closed_day_revised"],
                 requests=result.get("requests"),elapsed_ms=result.get("elapsed_ms"),
                 quota_wait_ms=result.get("quota_wait_ms"),plan_sha256=result["plan_sha256"],catchup_days=result["catchup_days"],closed_day=result["closed_day"],
                 revisions=[{k:d[k] for k in ("day","before","after","source_sha256","checked_at")}
                            for d in result["days"] if d["revised"]],
                 **{k:{f:result[k][f] for f in fields} for k in ("before","after","lingxing","daily_sum")})


def project():
    paused()
    runtime(NEW)
    with owner() as db,db.transaction():
        capacity(db)
    wait_idle(JOB)
    unit("start",JOB+".service",timeout=820)
    check(field(JOB+".service","Result")=="success","projector did not complete")
    return head()
