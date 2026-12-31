"""Pinned Linux installation. Never copy a roster or service credential off the host."""
from datetime import datetime, timezone
from pathlib import Path
import grp, hashlib, io, json, os, re, secrets, shutil, stat, subprocess as sp, time, zipfile
import httpx
import sys
from m1_version import is_m1, is_maintenance, prior_commit, validate

ROOT=Path("/opt/ruiyi")
RELEASES=ROOT/"releases"
CURRENT=ROOT/"current"
GATE=ROOT/"state/gate"
ETC=Path("/etc/ruiyi-v7")
SYSTEM=Path("/etc/systemd/system")
CONF=Path("/www/server/panel/vhost/nginx/ruiyi.shcai.top.conf")
NGINX=Path("/www/server/nginx/sbin/nginx")
PID=Path("/www/server/nginx/logs/nginx.pid")
CONFIG=json.loads(Path(__file__).with_name("settings.json").read_bytes())
TAG=CONFIG["version"]
PRIOR=CONFIG["prior"]
validate(CONFIG)
PRIOR_COMMIT=prior_commit(CONFIG)
M11=is_maintenance(TAG)
M1=is_m1(TAG)
ALERT_FILES=({"deploy/alerts/stop.sh"} | {
    f"deploy/alerts/ruiyi-alert-{task}.{kind}" for task in ("project","eval") for kind in ("service","timer")
}) if M1 else set()
SAFE="w5-secure-ro-d7b04276ea6688e5"
PORTS={TAG:CONFIG["port"],PRIOR:CONFIG["prior_port"],SAFE:18768}
NEW=RELEASES/TAG
OLD=RELEASES/PRIOR
LANE=CONFIG["lane"]
PRIOR_LANE=CONFIG["prior_lane"]
WEB=LANE+"-web.service"
OLDWEB=PRIOR_LANE+"-web.service"
JOB=LANE+"-project"
OLDJOB=PRIOR_LANE+"-project"
TODAY=LANE+"-today"
OLDTODAY=PRIOR_LANE+"-today"
REFRESH=LANE+"-refresh.service"
OLDREFRESH=PRIOR_LANE+"-refresh.service"
STAGED=ETC/(TAG+"-stage.json")
SOCKET=Path("/run")/LANE/"refresh.sock"
HOURLY="ruiyi-focus-product"
REVIEWS="ruiyi-focus-recheck"
CYCLIC=("ruiyi-w9-ads","ruiyi-w4-xiyou","ruiyi-w8-parent","ruiyi-openapi-ads","ruiyi-focus-group-hours",HOURLY,REVIEWS)
STORE="GOTONOVO-US"
COLD=Path("/data/ruiyi-cold-archive/intraday")
SITE="e79fd7cd5fcda44e8bfb527c5ab7cf866cbae973b2ad3a2b8a774c19aa5b3b23"

def check(ok,reason):
    if not ok:
        raise RuntimeError(reason)

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def event(name,**values):
    row=dict(event=name,at=datetime.now(timezone.utc).isoformat(),**values)
    print(json.dumps(row,default=str,ensure_ascii=True),flush=True)
    return row

def run(args,timeout=40):
    proc=sp.run(args,capture_output=True,stdin=sp.DEVNULL,timeout=timeout)
    check(proc.returncode==0,"failed "+Path(args[0]).name)
    return proc.stdout.decode().strip()

def unit(*args,timeout=240):
    return run(["/usr/bin/systemctl",*args],timeout)

def field(service,key="ActiveState"):
    return unit("show",service,"-p",key,"--value")

def ready(s):
    return field(s)=="active"

def runtime(release):
    check(release in (NEW,OLD) and release.resolve(strict=True)==release,"invalid release directory")
    os.environ.update(RUIYI_STORAGE_BACKEND="v6_pg",RUIYI_V6_STAGE="preview",RUIYI_V6_STORE=STORE,
        RUIYI_V6_DEPLOYMENT="gotonovo-us-test",RUIYI_W5_ACTIVE="1",RUIYI_INTRADAY_SLOT="1")
    if sys.path[0]!=str(release):
        sys.path[:0]=[str(release),"/opt/ruiyi/runtime"]
    import v6_focus,v6_store
    check(all(Path(m.__file__).resolve().parent==release for m in (v6_focus,v6_store)),"mixed runtime")
    v6_focus.enable(independent=True)
    v6_focus.require_private_roster()

def owner():
    from v6_store import connect
    return connect("host=/tmp port=5432 dbname=ruiyi user=ruiyi application_name=ruiyi-upgrade connect_timeout=6")

def capacity(db):
    row=db.execute("""SELECT current_database(),current_user,session_user,current_setting('port'),
           current_setting('server_version_num')::int/10000,inet_server_addr() IS NULL,pg_is_in_recovery(),
           (SELECT count(*) FROM v6.deployment_binding WHERE deployment='gotonovo-us-test'
           AND stage='preview' AND store_id='GOTONOVO-US'),pg_database_size(current_database())""").fetchone()
    check(row[:8]==("ruiyi","ruiyi","ruiyi","5432",18,True,False,1),"database binding")
    used=row[8]/1048576
    free=shutil.disk_usage("/data").free//1048576
    check(0<used<23054 and free>4628,"projection reserve")
    return dict(used_mib=round(used,4),remaining_mib=round(23054-used,4),disk_free_mib=free)

def linked(db):
    if db.execute("SELECT to_regclass('w5.ad_catalog_release') IS NULL").fetchone()[0]:
        return None
    row=db.execute("""SELECT b.catalog_id FROM w5.publish_manifest m
          JOIN w5.ad_catalog_release b USING(store_id,sid,marketplace,release_id)
          WHERE m.store_id=%s AND m.head AND m.marketplace='US'""",(STORE,)).fetchone()
    return row[0] if row else None

def head():
    root_check()
    runtime(NEW if NEW.is_dir() else OLD)
    from reconcile import pin
    with owner() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout='75s'")
        usage=capacity(db)
        # Verify membership, source timestamp, all four daily calendars, the product
        # batch map and the entire W5 composition digest with the independent W7 code.
        ctx,_,_,meta=pin(db)
        today=db.execute("SELECT (transaction_timestamp() AT TIME ZONE 'America/Los_Angeles')::date").fetchone()[0]
        check(ctx["last"]==today and (today-ctx["closed_through"]).days==1,"stale publication")
        catalog=linked(db)
    check(catalog,"unbound W9 campaign catalog")
    return event("publication",release=meta["release_id"],source=meta["source_release_id"],
        manifest=meta["manifest_sha256"],through=meta["closed_through"],last_day=meta["last_day"],
        catalog_id=catalog,parents=4,children=28,**usage)

def root_check():
    check(os.geteuid()==0 and ROOT.resolve(strict=True)==ROOT and RELEASES.resolve(strict=True)==RELEASES
          and ROOT.stat().st_uid==RELEASES.stat().st_uid==0 and os.path.ismount("/data"),"host identity")
    check(ETC.resolve(strict=True)==ETC and ETC.stat().st_uid==0 and not ETC.stat().st_mode&0o022,"host settings")
    os.umask(0o077)

def write(path,data,mode=0o640,replace=False):
    raw=data if isinstance(data,bytes) else data.encode("utf8")
    check(path.is_absolute() and path.resolve()==path and not path.is_symlink(),"unsafe destination")
    group=grp.getgrnam("ruiyi-pilot").gr_gid if mode==0o640 else 0
    if not path.exists() or replace:
        tmp=path.with_name(".release-"+secrets.token_hex(12))
        with tmp.open("xb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.chown(tmp,0,group)
        tmp.chmod(mode)
        os.replace(tmp,path)
    st=path.stat()
    check(path.is_file() and st.st_uid==0 and st.st_gid==group and stat.S_IMODE(st.st_mode)==mode
          and path.read_bytes()==raw,"asset drift "+path.name)

def folder(path):
    check(path.resolve()==path and not path.is_symlink(),"unsafe directory")
    if not path.exists():
        path.mkdir(mode=0o700)
        os.chown(path,0,grp.getgrnam("ruiyi-pilot").gr_gid)
        path.chmod(0o750)
    check(path.is_dir() and path.stat().st_uid==0 and not path.stat().st_mode&0o022,"directory owner")

def route_text(tag):
    return f"proxy_pass http://127.0.0.1:{PORTS[tag]};\nadd_header X-Ruiyi-Release {tag} always;\n"

def install(archive,info):
    check(info["version"]==TAG and digest(archive)==info["sha256"]
          and all(re.fullmatch("[0-9a-f]{40}",info[k]) for k in ("commit","source_tree")),"package identity")
    if M11:
        prior=OLD/"release.json"
        check(prior.resolve(strict=True)==prior and prior.is_file() and prior.stat().st_uid==0
              and not prior.stat().st_mode&0o022,"prior manifest path")
        data=json.loads(prior.read_bytes())
        check(data["commit"]==PRIOR_COMMIT and data["version"]==PRIOR and
              info["base"]==CONFIG["base"] and info["certificate_sha256"]==CONFIG["certificate_sha256"]
              and info["inventory"]==CONFIG["inventory_sha256"],"maintenance package lineage")
    target=NEW if NEW.exists() else RELEASES/(".release-stage-"+secrets.token_hex(10))
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        names=z.namelist()
        check(len(names)==len(set(names)) and all(i.file_size<=500000 and not i.is_dir()
              and not stat.S_ISLNK(i.external_attr>>16) for i in z.infolist()),"package members")
        index=z.read("release.json")
        meta=json.loads(index)
        if M11:
            check(meta["base"]==CONFIG["base"],"maintenance package Git parent")
        expected=set(meta["files"])
        if M11:
            import s0_diag
            if TAG==s0_diag.TAG:
                check(PRIOR_COMMIT==s0_diag.PRIOR_COMMIT==info["base"] and
                      digest((OLD/"release.json").read_bytes())==s0_diag.PRIOR_INDEX and
                      "m1_spend_evidence.py" in expected and
                      all(meta["files"].get(n)==v for n,v in s0_diag.AFTER.items()),
                      "diagnostic package pins")
        check(set(names)==expected|{"release.json"} and meta["read_only"] is False and meta["requires_pg"]==18
              and all(meta[k]==info[k] for k in ("version","commit","source_tree"))
              and {"w6_launch.py","w9_catalog.py","w5_publish.py","w10_product.py","w10_product_source.py",
                   "w10_product_marker.py","w10_worker.py","w10_projection.py","w10_refresh.py",
                   "v6_focus_capture.py","v6_focus_job.py","v6_product_rolling_trail.py",
                   "w5_projector.py","w11_intraday.sql","w11_recheck.sql","w11_slot.py",
                   "v6_focus_recheck_november.py","w8_parent_sync.py","w12_hour_repair.py",
                   "w12_term_proof.sql","w12_term_proof.py","w12_term_calendar.py",
                   "w12_hours.sql","w12_hours.py","w9_history.sql","w9_sync.py","w3_ad_clock.py",
                   "v6_api_ads_host.py","v6_focus_hour_job.py","v6_focus_hour_roster.py","w11_archive.py","w11_close.py",
                   "v6_focus_recheck_schedule.py","v6_focus_recheck.py","frontend/dist/.vite/manifest.json","frontend/dist/index.html"}<=expected,
              "release metadata")
        check(not CONFIG["december"] or "v6_focus_recheck_december.py" in expected,"alignment entry")
        if M1:
            check(ALERT_FILES|{"m1_alerting.sql","m1_bootstrap.sql","m1_proof.py","m1_api.py","m1_eval.py"}<=expected
                  and {n for n in expected if n.startswith("deploy/")}==ALERT_FILES, "M1 package incomplete")
        folder(target)
        for name,sha in meta["files"].items():
            dest=target/name
            check(re.fullmatch(r"[\w./-]+",name) and not name.startswith("/") and ".." not in Path(name).parts
                  and Path(name).as_posix()==name and ".private." not in name and dest.resolve().is_relative_to(target)
                  and (dest.suffix in {".py",".sql",".txt",".js",".css",".html",".json"}
                       or name in ALERT_FILES),"unsafe member")
            raw=z.read(name)
            check(digest(raw)==sha,"member digest")
            for part in reversed(Path(name).parents):
                if part.parts:
                    folder(target/part)
            write(dest,raw)
        write(target/"release.json",index)
    roster=OLD/"v6_focus_members.private.json"
    check(roster.resolve(strict=True)==roster and roster.stat().st_uid==0,"invalid roster")
    write(target/roster.name,roster.read_bytes())
    write(target/"route.nginx",route_text(TAG))
    check({p.relative_to(target).as_posix() for p in target.rglob("*") if not p.is_dir()}==
          expected|{"release.json",roster.name,"route.nginx"},"unexpected package files")
    if target!=NEW:
        check(not NEW.exists() and not NEW.is_symlink(),"release collision")
        target.rename(NEW)
    event("package",version=TAG,sha256=info["sha256"],commit=info["commit"],files=len(expected))

def nginx(*args):
    pid=int(PID.read_text().strip())
    check(pid>1 and Path("/proc",str(pid),"exe").resolve(strict=True)==NGINX,"nginx master")
    run([str(NGINX),*args],timeout=20)
    check(int(PID.read_text().strip())==pid,"nginx changed")

def routed(tag):
    until=time.monotonic()+14
    while time.monotonic()<until:
        p=sp.run(["/usr/bin/curl","-fsS","--noproxy","*","--max-time","4","--resolve",
             "ruiyi.shcai.top:443:127.0.0.1","-D","-","-o","/dev/null","https://ruiyi.shcai.top/login"],
             capture_output=True,timeout=8)
        if p.returncode==0 and "x-ruiyi-release: "+tag in p.stdout.decode("latin1").lower().splitlines():
            return True
        time.sleep(.25)
    return False

def confirm_site():
    text=CONF.read_bytes()
    check(digest(text)==SITE and text==(ETC/"site.v7").read_bytes() and text.count(b"include /opt/ruiyi/current/route.nginx;")==1
          and b"gzip_comp_level 6;" in text and CURRENT.is_symlink(),"unexpected vhost")
    check(field("ruiyi-pilot.service")=="inactive","retired service active")

def warm(tag):
    folder=RELEASES/tag/"frontend/dist"
    entry=json.loads((folder/".vite/manifest.json").read_bytes())["index.html"]
    with httpx.Client(base_url="http://127.0.0.1:"+str(PORTS[tag]),timeout=8,trust_env=False) as client:
        response=client.get("/login")
        check(response.status_code==200 and "/w3-assets/"+entry["file"] in response.text and
              "no-store" in response.headers.get("cache-control",""),"login shell")
        for name in [entry["file"],*entry.get("css",[])]:
            check(re.fullmatch(r"assets/[\w.-]+-[a-f0-9]{16}\.(js|css)",name),"entry id")
            asset=client.get("/w3-assets/"+name)
            check(asset.status_code==200 and asset.content==(folder/name).read_bytes() and
                  "immutable" in asset.headers.get("cache-control",""),"entry asset")

def move_to(tag):
    target=RELEASES/tag
    check(target.resolve(strict=True)==target and (target/"route.nginx").read_text("utf8")==route_text(tag),
          "route mismatch")
    check(CURRENT.is_symlink() and CURRENT.resolve(strict=True) in {OLD,NEW,RELEASES/SAFE},"route drift")
    link=ROOT/(".release-switch-"+secrets.token_hex(10))
    link.symlink_to(target.relative_to(ROOT),target_is_directory=True)
    os.replace(link,CURRENT)
    nginx("-t")
    nginx("-s","reload")
    check(CURRENT.resolve(strict=True)==target and routed(tag),"no verified TLS route")

def wait_idle(name):
    deadline=time.monotonic()+910
    while field(name+".service") in ("active","activating","deactivating"):
        check(time.monotonic()<deadline,"projector did not drain")
        time.sleep(.5)
    check(field(name+".service") in ("inactive","failed"),"service did not return idle")

def migrate():
    from w10_product import W10_DDL
    from w10_worker import DDL
    with owner() as db,db.transaction():
        db.execute("SET LOCAL statement_timeout='60s'")
        db.execute("SET LOCAL lock_timeout='3s'")
        capacity(db)
        legacy=("w11_intraday.sql","w12_hours.sql","w9_history.sql","w12_term_proof.sql")
        if M1:
            # Preserve the existing installed W14 definitions and validate every original grant below.
            for name in (*legacy,"w10_product.py","w10_worker.py"):
                check((NEW/name).read_bytes()==(OLD/name).read_bytes(),"W14 definition changed")
        else:
            db.execute(W10_DDL)
            db.execute(DDL)
            for file in legacy:
                db.execute((NEW/file).read_text("utf-8"))
        row=db.execute("""SELECT has_table_privilege('lx_source.receipt','INSERT'),
            has_table_privilege('v6.focus_manifest','INSERT'),
            has_sequence_privilege('v6.focus_manifest_release_id_seq','USAGE'),
            has_column_privilege('ruiyi_pc_app','lx_source.receipt','received_at','SELECT'),
            has_table_privilege('ruiyi_pc_app','v6.focus_intraday_update','SELECT'),
            NOT has_table_privilege('ruiyi_pc_app','v6.focus_intraday_update','INSERT,UPDATE,DELETE,TRUNCATE'),
            NOT has_table_privilege('ruiyi_web_reader','v6.focus_intraday_update','SELECT,INSERT,UPDATE'),
            NOT has_table_privilege('ruiyi_web_reader','v6.focus_refresh_guard','SELECT,INSERT,UPDATE'),
            EXISTS(SELECT FROM pg_trigger WHERE tgrelid='v6.focus_intraday_update'::regclass
                  AND tgname='focus_immutable' AND tgenabled IN ('A','O'))""").fetchone()
        check(row==(True,)*9,"refresh privileges or immutability")
        check(db.execute("""SELECT has_schema_privilege('ruiyi_pc_app','w5','USAGE') AND
             has_table_privilege('ruiyi_pc_app','w5.intraday_head','SELECT')""").fetchone()==(True,),
             "closing role unavailable")
        grants=db.execute("""SELECT count(*),bool_and(c.relrowsecurity AND
              has_table_privilege('ruiyi_web_reader',c.oid,'SELECT') AND
              NOT has_table_privilege('ruiyi_web_reader',c.oid,'INSERT,UPDATE,DELETE,TRUNCATE'))
              FROM pg_class c WHERE relnamespace='w5'::regnamespace AND relname IN
                  ('intraday_head','intraday_child','intraday_parent','intraday_store')""").fetchone()
        check(grants==(4,True),"slot visibility")
        check(db.execute("""SELECT NOT has_table_privilege('ruiyi_web_reader','lx_source.receipt','SELECT')
            AND NOT has_table_privilege('ruiyi_web_reader','v6.focus_cold_index','SELECT')
            AND has_table_privilege('ruiyi_pc_app','v6.focus_day_close','INSERT')
            AND has_table_privilege('ruiyi_pc_app','v6.focus_cold_index','INSERT')""").fetchone()==(True,),
            "cold evidence privileges")
        check(db.execute("""SELECT has_table_privilege('ruiyi_api_collector','v6.hour_group_isolation','INSERT')
            AND has_table_privilege('ruiyi_api_collector','v6.ad_timeout_evidence','INSERT')
            AND NOT has_table_privilege('ruiyi_web_reader','v6.hour_group_isolation','SELECT')
            AND has_table_privilege('ruiyi_web_reader','w5.ad_group_hour_issue','SELECT')
            AND has_table_privilege('ruiyi_web_reader','w5.ad_history_daily','SELECT')
            AND NOT has_table_privilege('ruiyi_web_reader','w5.ad_history_seal','SELECT')
            AND has_table_privilege('ruiyi_pc_app','w5.publish_manifest','SELECT')
            AND has_any_column_privilege('ruiyi_pc_app','lx_source.sp_log_rejection','SELECT')""").fetchone()
            ==(True,),"invalid collector authorization")
        usage=capacity(db)
    event("migration",slots=True,hour_isolation=True,catalog_history=True,**usage)

def socket_ready(service=REFRESH,path=SOCKET):
    import pwd
    check((service,path) in ((REFRESH,SOCKET),(OLDREFRESH,Path("/run")/PRIOR_LANE/"refresh.sock")),
          "unexpected socket pairing")
    if not ready(service) or not path.exists():
        return False
    st=path.lstat()
    return (path.resolve(strict=True)==path and stat.S_ISSOCK(st.st_mode)
            and st.st_uid==pwd.getpwnam("ruiyi-pilot").pw_uid and stat.S_IMODE(st.st_mode)==0o600)


def cold_folder():
    import pwd
    folder(COLD.parent)
    check(COLD.resolve()==COLD and not COLD.is_symlink(),"archive path")
    account=pwd.getpwnam("ruiyi-pilot")
    if not COLD.exists():
        COLD.mkdir(mode=0o700)
        os.chown(COLD,account.pw_uid,account.pw_gid)
    check(COLD.is_dir() and COLD.stat().st_uid==account.pw_uid and
          stat.S_IMODE(COLD.stat().st_mode)==0o700,"archive owner")
    run(["/usr/sbin/runuser","-u","ruiyi-pilot","--","/usr/bin/test","-w",str(COLD)])

def state():
    root_check()
    active=CURRENT.resolve(strict=True).name
    check(active in PORTS,"unexpected site")
    timers={n:field(n+".timer") if (SYSTEM/(n+".timer")).exists() else "absent"
            for n in (OLDJOB,OLDTODAY,JOB,TODAY,*CYCLIC)}
    more={}
    if M1 and active==TAG:
        import m1_units
        more["alerts"]=m1_units.state()
        if M11:
            import m11_rollout
            more["m11"]=m11_rollout.audit()
    return event("state",tag=active,**more,gate=GATE.read_text().strip(),https=routed(active),timers=timers,
                 socket=bool((SYSTEM/REFRESH).exists() and socket_ready()),
                 hourly=field(HOURLY+".service","WorkingDirectory"),review=field(REVIEWS+".service","WorkingDirectory"),
                 collectors={s:field(s+".service","WorkingDirectory") for s in CYCLIC if s!="ruiyi-w4-xiyou"})

def reference():
    from reconcile import collect_reference
    root_check()
    check(CURRENT.resolve(strict=True)==NEW and routed(TAG),"inactive release")
    runtime(NEW)
    from v6_store import connect
    with connect("host=/tmp port=5432 dbname=ruiyi user=ruiyi options='-c default_transaction_read_only=on'") as db:
        ref=collect_reference(db,CONFIG["intervals"])
    print(json.dumps({"protected":ref},ensure_ascii=False),flush=True)
