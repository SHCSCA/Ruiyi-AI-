"""Authorized M1 extension only. No network clients or scheduler-side credentials."""
from contextlib import contextmanager
import grp
import json
import os
from pathlib import Path
import pwd
import re
import stat

import psycopg

from host import (CURRENT, ETC, GATE, NEW, OLD, STORE, SYSTEM, TAG, capacity, check,
                  digest, field, owner, root_check, run, runtime, unit, write)


JOBS = ("ruiyi-alert-project", "ruiyi-alert-eval")
SERVICES = tuple(job+".service" for job in JOBS)
TIMERS = tuple(job+".timer" for job in JOBS)
TABLES = frozenset("""
    role_capability user_pref rule_revision source_proof eval_cursor plan_revision plan_interval
    plan_binding plan_check incident incident_event action_receipt change_log
""".split())
SOCKET = Path("/tmp/.s.PGSQL.5432")
PYTHON = Path("/opt/ruiyi-pilot/.venv/bin/python")
LOGIN = "ruiyi_alert_eval_login"
CLAIM = ETC/(TAG+"-alert-first.claim")
DONE = ETC/(TAG+"-alert-first.done")


@contextmanager
def _local(user):
    # Local, pre-authorized trust lane. Never log connection strings or rely on a TCP fallback.
    with psycopg.connect(host="/tmp", port=5432, user=user, dbname="ruiyi", connect_timeout=5,
                         options="-c search_path=pg_catalog -c timezone=UTC -c lock_timeout=3000",
                         application_name="ruiyi-m1-install") as db:
        db.execute("SET LOCAL statement_timeout='45s'")
        row = db.execute("""SELECT current_database(),current_user,session_user,
                current_setting('port'),current_setting('server_version_num')::int/10000,
                inet_server_addr() IS NULL AND inet_client_addr() IS NULL,pg_is_in_recovery()""").fetchone()
        check(row == ("ruiyi", user, user, "5432", 18, True, False), "alert database identity")
        yield db


def _files():
    check(NEW.resolve(strict=True) == NEW and NEW.stat().st_uid == 0 and
          not NEW.stat().st_mode & 0o022 and re.fullmatch(r"[\w/.-]+", str(NEW)), "alert release root")
    manifest = json.loads((NEW/"release.json").read_bytes())
    check(manifest["version"] == TAG, "alert release version")
    result = {}
    for name in (*SERVICES, *TIMERS, "m1_alerting.sql", "m1_bootstrap.sql", "m1_eval.py"):
        rel = "deploy/alerts/"+name if name.startswith("ruiyi-") else name
        path = NEW/rel
        check(path.resolve(strict=True) == path and path.is_file() and path.stat().st_uid == 0
              and not path.stat().st_mode & 0o022, "untrusted alert source")
        raw = path.read_bytes()
        check(digest(raw) == manifest["files"].get(rel), "alert manifest mismatch")
        text = raw.decode("utf-8")
        if name in SERVICES or name in TIMERS:
            text = text.replace("\r\n", "\n")
        if name in SERVICES:
            check("WorkingDirectory=@RELEASE@" in text and "PrivateTmp=yes" in text and
                  "BindReadOnlyPaths="+str(SOCKET) in text and "RestrictAddressFamilies=AF_UNIX" in text and
                  "User="+name.removesuffix(".service")+"\n" in text and "RUIYI_M1_ENABLED=1" in text and
                  "/usr/bin/flock -F -w 190 @RELEASE@ " in text, "invalid alert service")
            text = text.replace("@RELEASE@", str(NEW))
        if name in TIMERS:
            check("OnUnitInactiveSec=90s" in text and "OnBootSec" not in text and
                  "Unit="+name.removesuffix(".timer")+".service" in text and
                  int(re.search(r"(?m)^OnActiveSec=([0-9]+)s$", text)[1]) >= 90, "alert timer cadence")
        result[name] = text
    return result


def _account(name):
    try:
        account = pwd.getpwnam(name)
    except KeyError:
        run(["/usr/sbin/useradd", "--system", "--user-group", "--no-create-home",
             "--home-dir", "/nonexistent", "--shell", "/usr/sbin/nologin", name])
        account = pwd.getpwnam(name)
    check(account.pw_uid > 0 and account.pw_shell in ("/usr/sbin/nologin", "/sbin/nologin")
          and account.pw_gid == grp.getgrnam(name).gr_gid and account.pw_dir == "/nonexistent"
          and set(os.getgrouplist(name, account.pw_gid)) == {account.pw_gid}, "alert account collision")
    # Supplementary group membership applies only inside the unit, never as a permanent account grant.
    for path, flag in ((PYTHON, "-x"), (NEW, "-x"), (NEW/"m1_eval.py", "-r"),
                       (NEW/"v6_focus_members.private.json", "-r"), (GATE, "-r")):
        run(["/usr/sbin/runuser", "-u", name, "-g", name, "-G", "ruiyi-pilot",
             "--", "/usr/bin/test", flag, str(path)])
    return account.pw_uid


def _roles():
    with _local("postgres") as db:
        # A login without a password must never be usable through remotely trusted host rules.
        ok = db.execute("""SELECT NOT EXISTS (
             SELECT FROM pg_hba_file_rules
             WHERE error IS NOT NULL OR (
               type LIKE 'host%' AND auth_method NOT IN ('reject','scram-sha-256','md5','password')
               AND NOT ((address='127.0.0.1' AND netmask='255.255.255.255')
                      OR (address='::1' AND netmask='ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'))
               AND user_name::text[] && ARRAY['all','ruiyi_alert_eval_login','+ruiyi_alert_eval']
             ))""").fetchone()
        check(ok == (True,), "unsafe alert host authentication")
        db.execute("""DO $m1$
        DECLARE r text;
        BEGIN
          FOREACH r IN ARRAY ARRAY['ruiyi_alert_project','ruiyi_alert_eval','ruiyi_alert_sender'] LOOP
            IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname=r) THEN
              EXECUTE format('CREATE ROLE %I NOLOGIN NOINHERIT NOSUPERUSER NOREPLICATION '
                'NOCREATEDB NOCREATEROLE NOBYPASSRLS',r);
            END IF;
          END LOOP;
          IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname='ruiyi_alert_eval_login') THEN
            CREATE ROLE ruiyi_alert_eval_login LOGIN PASSWORD NULL NOINHERIT NOSUPERUSER
              NOREPLICATION NOCREATEDB NOCREATEROLE NOBYPASSRLS CONNECTION LIMIT 2;
          END IF;
        END $m1$""")
        check(db.execute("""SELECT count(*)=4 AND bool_and(NOT (rolsuper OR rolcreaterole OR
             rolcreatedb OR rolreplication OR rolbypassrls OR rolinherit) AND rolpassword IS NULL
             AND rolcanlogin=(rolname='ruiyi_alert_eval_login')
             AND (NOT rolcanlogin OR rolconnlimit=2)) FROM pg_authid
             WHERE rolname IN ('ruiyi_alert_eval_login','ruiyi_alert_project',
                 'ruiyi_alert_eval','ruiyi_alert_sender')""").fetchone() == (True,), "alert role collision")
        db.execute("""GRANT ruiyi_alert_project TO ruiyi WITH SET TRUE, INHERIT FALSE, ADMIN FALSE;
                      GRANT ruiyi_alert_eval TO ruiyi_alert_eval_login WITH SET TRUE, INHERIT FALSE, ADMIN FALSE""")
        actual = db.execute("""SELECT g.rolname::text,m.rolname::text,a.set_option,a.inherit_option,a.admin_option
          FROM pg_auth_members a JOIN pg_roles g ON a.roleid=g.oid JOIN pg_roles m ON m.oid=a.member
         WHERE g.rolname IN ('ruiyi_alert_eval_login','ruiyi_alert_project','ruiyi_alert_eval','ruiyi_alert_sender')
            OR m.rolname IN ('ruiyi_alert_eval_login','ruiyi_alert_project','ruiyi_alert_eval','ruiyi_alert_sender')""")
        check(sorted(actual.fetchall()) == [
            ("ruiyi_alert_eval", LOGIN, True, False, False), ("ruiyi_alert_project", "ruiyi", True, False, False)
        ], "alert role membership")
        check(db.execute("""SELECT bool_and(has_database_privilege(rolname,current_database(),'CONNECT'))
             FROM pg_roles WHERE rolname IN ('ruiyi_alert_eval_login','ruiyi_alert_project','ruiyi_alert_eval')"""
             ).fetchone() == (True,), "alert database connection unavailable")


def _baseline(db, version=None):
    from w3_identity import PERMISSIONS
    from v6_store import canonical
    permissions = frozenset(r[0] for r in db.execute("SELECT code FROM w3.sys_permission"))
    check(permissions == PERMISSIONS and len(permissions) == 14, "legacy permissions changed")
    row = db.execute("""SELECT release_id,manifest_sha256,source_release_id,product_digest,
                     scope_version,first_day,last_day,sid FROM w5.publish_manifest
                   WHERE store_id=%s AND marketplace='US' AND
                     (CASE WHEN %s::bigint IS NULL THEN head ELSE release_id=%s END)""",
                     (STORE, version, version)).fetchone()
    check(row is not None, "missing signed release")
    release, signature, source, original, scope, first, last, sid = row
    roster = db.execute("""SELECT parent_asin,child_asin,scope_version FROM w5.sys_scope_rule
        WHERE store_id=%s AND sid=%s AND marketplace='US' AND scope_version=%s AND active
        ORDER BY parent_asin,child_asin""", (STORE,sid,scope)).fetchall()
    import v6_focus
    check(len(roster)==28 and set(roster)=={(p,c,scope) for p in v6_focus.PARENTS for c in v6_focus.members(p)}
          and len(v6_focus.PARENTS)==4, "alert scope mismatch")
    records = db.execute("""SELECT domain,pacific_date::text,batch_id FROM w5.publish_day
       WHERE store_id=%s AND sid=%s AND marketplace='US' AND release_id=%s
       ORDER BY array_position(ARRAY['product','parent','ads','xiyou'],domain),pacific_date""",
       (STORE,sid,release)).fetchall()
    computed = digest(canonical([source, original, digest(canonical(roster).encode()), records]).encode())
    check(signature == computed and len(records) == 4*((last-first).days+1)
          and {r[0] for r in records}=={"product","parent","ads","xiyou"}, "four-domain signature mismatch")
    return dict(version=release, permissions=14, domains=4, manifest=signature)


def _tables(db):
    rows = db.execute("""SELECT c.relname,c.relrowsecurity AND c.relforcerowsecurity,
                c.relowner=current_user::regrole,pg_total_relation_size(c.oid),
                has_table_privilege('ruiyi_alert_sender',c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
             FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
             WHERE n.nspname='alerting' AND c.relkind IN ('r','p','m')""").fetchall()
    from m1_version import is_m2
    if is_m2(TAG):
        from m2_acl import verify, NEW as notification_tables
        verify(db)
        rows=[r for r in rows if r[0] not in notification_tables]
    check(len(rows)==len(TABLES) and {r[0] for r in rows}==TABLES and
          all(rls and owned and not sender for _,rls,owned,_,sender in rows), "alert table isolation")
    size = sum(r[3] for r in rows)
    check(size < 256*2**20, "alert schema capacity")
    return dict(tables=len(rows), forced_rls=len(rows), extension_bytes=size, **capacity(db))


def _restricted(db):
    db.execute("SET LOCAL ROLE ruiyi_alert_eval")
    db.execute("SELECT set_config('alerting.store',%s,true)", (STORE,))
    row = db.execute("""SELECT session_user,current_user,
        has_table_privilege('alerting.incident','SELECT') AND has_table_privilege('alerting.incident','UPDATE'),
        has_table_privilege('alerting.incident_event','INSERT') AND has_table_privilege('alerting.source_proof','SELECT'),
        NOT has_table_privilege('alerting.source_proof','INSERT,UPDATE,DELETE,TRUNCATE')
          AND NOT has_table_privilege('alerting.role_capability','SELECT,INSERT,UPDATE,DELETE,TRUNCATE'),
        NOT EXISTS(SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname IN ('w3','w4','w5','v6','lx_source') AND c.relkind IN ('r','p','v','m')
            AND (has_schema_privilege(current_user,n.oid,'USAGE')
                 AND has_table_privilege(current_user,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
              OR has_schema_privilege(session_user,n.oid,'USAGE')
                 AND has_table_privilege(session_user,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE'))),
        pg_total_relation_size('alerting.incident'::regclass)>=0""").fetchone()
    check(row == (LOGIN, "ruiyi_alert_eval", True, True, True, True, True), "evaluator grants")


def _schema(files):
    with owner() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        capacity(db)
        start = _baseline(db)
        check(db.execute("""SELECT NOT EXISTS(SELECT FROM pg_namespace WHERE nspname='alerting'
                 AND nspowner<>current_user::regrole)""").fetchone() == (True,), "alert schema owner")
    _roles()
    with owner() as db, db.transaction():
        db.execute("SET LOCAL lock_timeout='3s'")
        db.execute("SET LOCAL statement_timeout='45s'")
        capacity(db)
        db.execute(files["m1_alerting.sql"])
        _tables(db)
        db.execute("SET LOCAL ROLE ruiyi_alert_project")
        db.execute("SELECT set_config('alerting.store',%s,true)", (STORE,))
        check(db.execute("""SELECT has_table_privilege('alerting.source_proof','INSERT')
                 AND has_table_privilege('alerting.source_proof','SELECT')
                 AND has_table_privilege('alerting.eval_cursor','UPDATE')
                 AND NOT has_table_privilege('alerting.incident','INSERT,UPDATE,DELETE')
                 AND pg_total_relation_size('alerting.source_proof'::regclass)>=0""").fetchone()==(True,),
              "projector grants")
    with _local("postgres") as db:
        db.execute(files["m1_bootstrap.sql"])
        db.execute("SET LOCAL ROLE ruiyi_pc_app")
        db.execute("SELECT set_config('alerting.store',%s,true),set_config('alerting.manage','1',true)", (STORE,))
        check(db.execute("""SELECT count(*) FROM alerting.role_capability
           WHERE store_id=%s AND role_code='admin' AND enabled""", (STORE,)).fetchone()==(3,), "admin capability")
    with _local(LOGIN) as db:
        _restricted(db)
    with owner() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        check(start == _baseline(db, start["version"]), "legacy data changed")
        result = _tables(db)
    return dict(**start, **result, mode="OFF", admin_capabilities=3)


def _verified(files, name, *, expected_release=NEW):
    """Pin the directory to the release being checked, never to the observed unit."""
    check(expected_release in (OLD, NEW), "alert release directory")
    path = SYSTEM/name
    check(path.resolve(strict=True)==path and path.is_file() and
          path.stat().st_uid==0 and stat.S_IMODE(path.stat().st_mode)==0o644
          and path.read_text("utf8")==files[name] and field(name,"FragmentPath")==str(path)
          and not field(name,"DropInPaths") and field(name,"LoadState")=="loaded", "alert unit drift")
    if name in SERVICES:
        check(field(name,"User")==name.removesuffix(".service")
              and field(name,"WorkingDirectory")==str(expected_release), "alert unit identity")


def _installed():
    root_check()
    files = _files()
    for name in (*SERVICES,*TIMERS):
        _verified(files,name)
    return files


def _status():
    return {name:field(name) if (SYSTEM/name).exists() else "absent" for name in (*TIMERS,*SERVICES)}


def _stats():
    with _local(LOGIN) as db:
        _restricted(db)
        cursors = {k:t.isoformat() for k,t in db.execute("""SELECT kind,checked_at
                    FROM alerting.eval_cursor WHERE store_id=%s AND kind IN ('project','eval')""",(STORE,))}
        proofs = dict(db.execute("""SELECT kind,count(*) FROM alerting.source_proof
                    WHERE store_id=%s GROUP BY kind""", (STORE,)).fetchall())
        facts = db.execute("""SELECT count(*),count(*) FILTER(WHERE verdict='waiting'),
               count(*) FILTER(WHERE verdict='hit' AND workflow='pending' AND severity<>'OPP'),
               count(*) FILTER(WHERE verdict='hit' AND workflow='pending' AND severity='OPP'),
               (SELECT count(*) FROM alerting.incident_event WHERE store_id=%s),
               (SELECT count(*) FROM alerting.plan_check WHERE store_id=%s)
              FROM alerting.incident WHERE store_id=%s""", (STORE,STORE,STORE)).fetchone()
        kinds = [dict(category=k,verdict=v,severity=l,count=c) for k,v,l,c in db.execute("""
            SELECT category,verdict,severity,count(*) FROM alerting.incident WHERE store_id=%s
            GROUP BY 1,2,3 ORDER BY 1,2,3""",(STORE,))]
    return dict(breakdown=kinds,cursors=cursors, proof_rows=sum(proofs.values()), proofs=proofs, incident_rows=facts[0],
                pending_sync=facts[1], pending_alerts=facts[2], opportunities=facts[3], events=facts[4],
                plan_checks=facts[5], mode="OFF")


def prepare():
    """Called after the signed package has been installed, before any alert process runs."""
    root_check()
    check(CURRENT.resolve(strict=True)==OLD and GATE.read_bytes()==b"writable", "alert preparation lane")
    runtime(NEW)
    files = _files()
    check(stat.S_ISSOCK(SOCKET.lstat().st_mode) and PYTHON.is_file() and
          os.access("/usr/bin/flock", os.X_OK), "alert runtime prerequisites")
    for name in (*TIMERS,*SERVICES):
        path = SYSTEM/name
        if path.exists():
            _verified(files, name)
            check(field(name) == "inactive" and not (name in TIMERS and field(name,"UnitFileState")=="enabled"),
                  "alert unit already in use")
        else:
            check(not path.is_symlink() and field(name,"LoadState")=="not-found","alert name collision")
    check(len({_account(job) for job in JOBS})==2, "alert account separation")
    for name in (*SERVICES,*TIMERS):
        write(SYSTEM/name, files[name], mode=0o644)
    unit("daemon-reload")
    run(["/usr/bin/systemd-analyze","verify",*[str(SYSTEM/n) for n in (*SERVICES,*TIMERS)]])
    _installed()
    return dict(**_schema(files), units=_status())


def _live():
    check(CURRENT.resolve(strict=True)==NEW and GATE.read_bytes()==b"writable", "ambient alert gate")
    runtime(NEW)


def first():
    """Consume exactly one manual run. A lost response must be reconciled, never replayed."""
    _installed()
    _live()
    check(not CLAIM.exists() and not DONE.exists()
          and all(field(n)=="inactive" for n in (*SERVICES,*TIMERS)), "first run state")
    with _local(LOGIN) as db:
        _restricted(db)
        since = db.execute("SELECT clock_timestamp()").fetchone()[0].isoformat()
    write(CLAIM,TAG,mode=0o600)
    starts = {}
    for name in SERVICES:
        # A completed, unreferenced oneshot may be unloaded by systemd. Its committed
        # cursor is the durable completion proof, independent of ExecMainStartTimestamp.
        unit("start",name,timeout=400)
        check(field(name)=="inactive" and field(name,"Result")=="success"
              and field(name,"ExecMainStatus")=="0", "first run "+name+" incomplete")
        with _local(LOGIN) as db:
            _restricted(db)
            row = db.execute("""SELECT checked_at FROM alerting.eval_cursor
                       WHERE store_id=%s AND kind=%s AND checked_at>=%s::timestamptz""",
                       (STORE,name.split("-")[-1].split(".")[0],since)).fetchone()
            check(row is not None,"missing first alert cursor")
        starts[name] = "success"
    result = _stats()
    check(set(result["cursors"])=={"project","eval"} and result["proofs"].get("head",0)>0
          and result["cursors"]["eval"] >= result["cursors"]["project"], "first run missing evidence")
    with owner() as db, db.transaction():
        usage = _tables(db)
    _live()
    write(DONE,TAG,mode=0o600)
    return dict(**result, **usage, first=starts)


def arm():
    _installed()
    _live()
    check(DONE.resolve(strict=True)==DONE and DONE.read_text("utf8")==TAG and
          all(field(n)=="inactive" for n in (*TIMERS,*SERVICES)), "alert activation state")
    unit("enable","--now",*TIMERS)
    status = _status()
    check(all(status[n]=="active" and field(n,"UnitFileState")=="enabled" for n in TIMERS)
          and all(status[n]=="inactive" for n in SERVICES), "alert timer activation")
    return dict(mode="OFF",units=status)


def stop():
    """Disable future wakeups before draining or stopping the two named oneshots."""
    root_check()
    for suffix, names in (("timer",TIMERS),("service",SERVICES)):
        selected = [n for n in names if (SYSTEM/n).exists()]
        if not selected:
            continue
        for n in selected:
            check(field(n,"FragmentPath")==str(SYSTEM/n) and not field(n,"DropInPaths"), "foreign alert unit")
        if suffix=="timer":
            unit("disable","--now",*selected)
        else:
            unit("stop",*selected)
        check(all(field(n) in ("inactive","failed") for n in selected), "alert worker still running")
    return dict(mode="OFF",units=_status())


def state():
    root_check()
    state = dict(mode="OFF",units=_status(), first_attempted=CLAIM.exists(),first_finished=DONE.exists())
    if DONE.exists():
        runtime(NEW)
        _installed()
        state.update(_stats())
        with owner() as db, db.transaction():
            state.update(_tables(db))
    return state
