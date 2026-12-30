"""W19 initial service deployment. No command here starts a sender or handles its credentials."""
from pathlib import Path
import json
import stat

from host import (NEW, OLD, SYSTEM, ETC, TAG, CURRENT, STORE, GATE, field, unit, run, digest,
                  owner, check, write, root_check, event, runtime, capacity)
from m1_version import SENDER, M2_FILES, M2_INITIAL
import m1_units as m1
import m11_rollout as previous
import m2_acl

ACCOUNT=SENDER.removesuffix(".service")
SQL=("m2_notify.sql","w4_rank_diag.sql","m2_grants.sql")
CLAIM=ETC/(TAG+"-migration.claim")
DONE=ETC/(TAG+"-migration.done")
OPEN=("queued","deferred","retry_wait","leased","dispatching","bundled")
UNIT=SYSTEM/SENDER
BACKUP=ETC/(TAG+"-sender.previous")
FIRST=TAG==M2_INITIAL


def web(source):
    check(not any(s in source for s in ("RUIYI_ALERT_MAX_MODE","ruiyi_alert_sender","RUIYI_M2_SENDER",
          "LoadCredentialEncrypted=dingtalk")), "sender configuration on web")
    if TAG==M2_INITIAL:
        check("RUIYI_M2_" not in source,"M2 web settings pre-exist")
        source+="\n[Service]\nEnvironment=RUIYI_M2_ENABLED=1\n"
    check(source.count("RUIYI_M2_ENABLED=1")==1,"M2 web feature flag")
    return source


def _member(release,name):
    file=release/name
    for item in (file,release/"release.json"):
        check(item.resolve(strict=True)==item and item.is_file() and item.stat().st_uid==0
              and not item.stat().st_mode&0o022,"M2 untrusted source path")
    manifest=json.loads((release/"release.json").read_bytes())
    data=file.read_bytes()
    check(manifest["version"]==release.name and digest(data)==manifest["files"][name],"M2 member drift")
    return data.decode("utf8")


def verify_rank():
    # A collector inventory comparison against W18 precedes this check. The deliberately
    # changed callback and parser are verified from each tag's own signed manifest.
    for release in (OLD,NEW):
        for name in ("w4_cache_job.py","xiyou_rank_history.py"):
            _member(release,name)
    for name in ("w4_rank_diag.py","w4_rank_diag.sql"):
        _member(NEW,name)


def service_text(release=NEW):
    raw=_member(release,"deploy/alerts/"+SENDER)
    required=("User="+ACCOUNT,"WorkingDirectory=@RELEASE@","PrivateTmp=yes","NoNewPrivileges=yes",
              "ProtectSystem=strict","BindReadOnlyPaths=/tmp/.s.PGSQL.5432",
              "Environment=RUIYI_ALERT_MAX_MODE=OFF","WantedBy=multi-user.target")
    check(all(raw.splitlines().count(s)==1 for s in required) and
          raw.count("RUIYI_ALERT_MAX_MODE")==1 and raw.count("ExecStart=")==1 and
          "/opt/ruiyi-pilot/.venv/bin/python -B m2_sender.py" in raw and
          "InaccessiblePaths=-@RELEASE@/v6_focus_members.private.json" in raw and
          "LoadCredentialEncrypted=" in raw and "LoadCredential=" not in raw and
          not any(x in raw for x in ("SetCredential","EnvironmentFile","--test","--once")),
          "invalid sender unit")
    return raw.replace("@RELEASE@",str(release))


def _verified(*,initial=False,release=NEW):
    check(UNIT.resolve(strict=True)==UNIT and UNIT.is_file() and UNIT.stat().st_uid==0
          and stat.S_IMODE(UNIT.stat().st_mode)==0o644 and UNIT.read_text("utf8")==service_text(release)
          and field(SENDER,"FragmentPath")==str(UNIT) and field(SENDER,"LoadState")=="loaded"
          and field(SENDER,"WorkingDirectory")==str(release) and field(SENDER,"User")==ACCOUNT,
          "sender unit identity")
    if initial:
        check(not field(SENDER,"DropInPaths") and field(SENDER,"UnitFileState")=="disabled"
              and field(SENDER)=="inactive","unexpected sender auto-start or override")


def _auth(db):
    safe=db.execute("""SELECT NOT EXISTS (SELECT FROM pg_hba_file_rules WHERE error IS NOT NULL OR
       (type LIKE 'host%' AND auth_method NOT IN ('reject','scram-sha-256','md5','password')
         AND NOT ((address='127.0.0.1' AND netmask='255.255.255.255')
               OR (address='::1' AND netmask='ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'))
         AND user_name::text[] && ARRAY['all','ruiyi_alert_sender_login','+ruiyi_alert_sender']))""")
    check(safe.fetchone()==(True,),"unsafe sender host rules")


def _legacy(db):
    return db.execute("""SELECT c.relname,c.relowner,c.relrowsecurity,c.relforcerowsecurity,
             a.attnum,a.attname,a.atttypid,a.atttypmod,a.attnotnull,a.attgenerated,a.attidentity
          FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0
          WHERE c.relnamespace='alerting'::regnamespace AND c.relname=ANY(%s::text[])
          ORDER BY c.relname,a.attnum""",(sorted(m1.TABLES),)).fetchall()


def migrate():
    raw={name:_member(NEW,name) for name in SQL}
    signature=digest((NEW/"release.json").read_bytes())
    resume=CLAIM.exists()
    with m1._local("postgres") as db:
        _auth(db)
        db.execute("SET LOCAL ROLE ruiyi")
        capacity(db)
        old=_legacy(db)
        check({r[0] for r in old}==m1.TABLES and all(r[2] and r[3] for r in old),"legacy M1 schema")
        start=m1._baseline(db)
        existing=db.execute("SELECT to_regclass('alerting.notify_channel') IS NOT NULL").fetchone()[0]
        check(not existing or resume or TAG!=M2_INITIAL,"unverified pre-existing M2 schema")
        write(CLAIM,signature,mode=0o600)
        if not existing:
            check(not DONE.exists() and TAG==M2_INITIAL,"unexpected M2 migration state")
            db.execute(raw["m2_notify.sql"])
            db.execute(raw["w4_rank_diag.sql"])
            db.execute("RESET ROLE")
            db.execute(raw["m2_grants.sql"])
        else:
            db.execute("RESET ROLE")
        check(db.execute("""SELECT rolpassword IS NULL FROM pg_authid
                          WHERE rolname='ruiyi_alert_sender_login'""").fetchone()==(True,),"sender login credential")
        db.execute("SET LOCAL ROLE ruiyi")
        check(old==_legacy(db) and start==m1._baseline(db,start["version"]),"M1 data or columns changed")
        result=m2_acl.verify(db)
    write(DONE,signature,mode=0o600)
    return dict(result,installed=not existing)


def _sender(db):
    db.execute("SET LOCAL ROLE ruiyi_alert_sender")
    db.execute("SELECT set_config('alerting.store',%s,true)",(STORE,))
    check(db.execute("SELECT current_user,session_user").fetchone()==
          (m2_acl.SENDER,m2_acl.LOGIN),"sender database identity")


def _channel(db,*,lock=False):
    query="""SELECT mode,epoch,host_ready,host_mode,
           (SELECT count(*) FROM alerting.notify_job WHERE store_id=%s AND status=ANY(%s::text[]))
        FROM alerting.notify_channel WHERE store_id=%s"""
    row=db.execute(query+(" FOR UPDATE" if lock else ""),(STORE,list(OPEN),STORE)).fetchone()
    check(row is not None,"missing delivery channel")
    return dict(mode=row[0],epoch=row[1],host_ready=row[2],host_mode=row[3],outstanding=row[4])


def status(release=NEW):
    root_check()
    runtime(NEW)
    _verified(release=release)
    with owner() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        proof=m2_acl.verify(db)
    with m1._local(m2_acl.LOGIN) as db:
        _sender(db)
        state=_channel(db)
    return dict(**proof,**state,service=field(SENDER),scheduler=field(SENDER,"UnitFileState"))


def ensure_off(*,initial=False,staged=False):
    release=OLD if staged and not FIRST else NEW
    _verified(initial=initial,release=release)
    result=status(release)
    if initial and FIRST:
        check(result["host_mode"]=="OFF","initial host maximum")
    check(result["mode"]=="OFF" and result["outstanding"]==0 and not result["host_ready"]
          and result["service"]=="inactive" and result["scheduler"]=="disabled","sender not fenced")
    return result


def prepare():
    previous.before()
    for name in M2_FILES:
        _member(NEW,name)
    text=service_text()
    if not FIRST:
        _verified(initial=True,release=OLD)
        write(BACKUP,service_text(OLD),mode=0o600)
    elif UNIT.exists():
        _verified(initial=True)
    else:
        check(not UNIT.is_symlink() and field(SENDER,"LoadState")=="not-found","sender service collision")
    uid=m1._account(ACCOUNT)
    check(uid not in {m1._account(n) for n in m1.JOBS},"sender principal collision")
    schema=migrate()
    legacy=previous.prepare()
    if FIRST:
        write(UNIT,text,mode=0o644)
        unit("daemon-reload")
        run(["/usr/bin/systemd-analyze","verify",str(UNIT)])
    state=ensure_off(initial=True,staged=True)
    return dict(legacy=legacy,schema=schema,notification=state,mode="OFF")


def bind(*,restore=False):
    # W18 has no sender. On rollback keep the new unit disabled for audit.
    if FIRST:
        return
    check(BACKUP.resolve(strict=True)==BACKUP and BACKUP.stat().st_uid==0 and
          stat.S_IMODE(BACKUP.stat().st_mode)==0o600 and
          BACKUP.read_text("utf8")==service_text(OLD),"M2 prior sender drift")
    if restore and UNIT.read_text("utf8")==service_text(OLD):
        _verified(initial=True,release=OLD)
        return
    _verified(initial=True,release=NEW if restore else OLD)
    target=OLD if restore else NEW
    write(UNIT,service_text(target),mode=0o644,replace=True)
    unit("daemon-reload")
    _verified(initial=True,release=target)
    run(["/usr/bin/systemd-analyze","verify",str(UNIT)])


def quiesce(reason):
    """End dispatches first; never resume a sender in arm() or change the historical ledger."""
    root_check()
    check(reason in ("pause","protect","rollback"),"unsupported sender stop")
    check(field(SENDER,"FragmentPath")==str(UNIT),"foreign sender")
    unit("disable","--now",SENDER)
    check(field(SENDER) in ("inactive","failed") and field(SENDER,"UnitFileState")=="disabled",
          "sender still active")
    runtime(NEW)
    for name in ("m2_common.py","m2_shutdown.py"):
        _member(NEW,name)
    import m2_shutdown
    import m2_common
    check(all(Path(m.__file__).resolve().parent==NEW for m in (m2_shutdown,m2_common)),
          "mixed sender shutdown code")
    with m1._local(m2_acl.LOGIN) as db:
        _sender(db)
        before=_channel(db,lock=True)
        receipt=m2_shutdown.stop(db)
        after=_channel(db)
        check(after["mode"]==receipt["mode"]=="OFF" and not after["host_ready"]
              and after["epoch"]==receipt["epoch"]==before["epoch"]+int(before["mode"]!="OFF")
              and not after["outstanding"],"sender generation fence")
    return event("m2_stopped",purpose=reason,epoch=after["epoch"],mode="OFF",
                 cancelled=receipt["cancelled"],uncertain=receipt["unknown"])
