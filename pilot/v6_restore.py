"""Exercise recovery of a managed V6 warehouse into an unused PG18 test database."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

SOURCE = "RUIYI_V6_DSN"
TARGET = "RUIYI_V6_RESTORE_DSN"
TEST_NAME = re.compile(r"(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)")
CLIENT_KEYS = {
    "host", "hostaddr", "port", "dbname", "user", "passfile", "connect_timeout", "sslmode",
    "sslrootcert", "sslcert", "sslkey", "sslcrl", "channel_binding", "gssencmode",
}
SIGNATURES = ("v6.ensure_month(text,date)", "v6.check_listing_history()")


class Refused(ValueError):
    """A machine-readable code only. Never surface DB, libpq or archive diagnostics."""


def require(ok, code):
    if not ok:
        raise Refused(code)


def check_names(source, target):
    require(TEST_NAME.fullmatch(source) and TEST_NAME.fullmatch(target), "test_databases_required")
    require(source != target, "same_database")


def settings(key):
    from psycopg.conninfo import conninfo_to_dict
    dsn = os.environ.get(key)
    require(dsn, "missing_dsn")
    params = conninfo_to_dict(dsn)
    require(set(params) <= CLIENT_KEYS | {"password"} and params.get("dbname"), "unsupported_dsn")
    require(all("," not in params.get(k, "") for k in ("host", "hostaddr", "port")), "multiple_hosts")
    return params


def connect(params):
    import psycopg
    # Both controlling sessions are always read-only. Only the child pg_restore may write.
    db = psycopg.connect(**params, autocommit=True, application_name="ruiyi-v6-restore-check",
                         options="-c default_transaction_read_only=on -c search_path=pg_catalog "
                                 "-c timezone=UTC -c lock_timeout=10000 -c row_security=off")
    if db.info.dbname != params["dbname"] or db.info.server_version // 10000 != 18:
        db.close()
        raise Refused("unexpected_server_or_database")
    return db


@contextmanager
def client_env(params, info, readonly):
    # The child must connect to exactly the endpoint and database that were inspected.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "SystemRoot", "APPDATA") if k in os.environ}
    env.update({"PG" + k.upper(): v for k, v in params.items() if k in CLIENT_KEYS})
    env.update(PGHOST=info.host, PGPORT=str(info.port), PGUSER=info.user, PGDATABASE=info.dbname,
               LC_ALL="C", PGAPPNAME="ruiyi-v6-restore-drill")
    if getattr(info, "hostaddr", None):
        env["PGHOSTADDR"] = info.hostaddr
    if readonly:
        env["PGOPTIONS"] = "-c default_transaction_read_only=on"
    password = params.get("password") or os.environ.get("PGPASSWORD")
    if not password:
        if "PGPASSFILE" in os.environ:
            env.setdefault("PGPASSFILE", os.environ["PGPASSFILE"])
        yield env, ()
        return
    # A root-only disk file would still persist a plaintext credential. Use a Linux
    # anonymous fd for this invocation or require operator-managed libpq authentication.
    require(hasattr(os, "memfd_create") and Path("/proc/self/fd").is_dir(), "use_libpq_authentication")
    require(not any(c in password for c in "\r\n"), "use_libpq_authentication")
    with os.fdopen(os.memfd_create("v6-pgpass"), "wb") as secret:
        fd = secret.fileno()
        os.fchmod(fd, 0o600)
        escaped = password.replace("\\", "\\\\").replace(":", "\\:")
        secret.write(("*:*:*:*:" + escaped + "\n").encode())
        secret.flush()
        secret.seek(0)
        env["PGPASSFILE"] = f"/proc/self/fd/{fd}"
        yield env, (fd,)


def invoke(program, args, *, env, pass_fds=(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE):
    result = subprocess.run([str(program), *args], env=env, pass_fds=pass_fds,
                            stdin=stdin, stdout=stdout, stderr=subprocess.DEVNULL, check=False)
    require(result.returncode == 0, "pg_client_failed")
    return result.stdout


def clients(binary_dir):
    programs = [binary_dir / name if binary_dir else name for name in ("pg_dump", "pg_restore")]
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
    for program in programs:
        version = invoke(program, ["--version"], env=env)
        require(re.search(rb"\(PostgreSQL\) 18(?:\.|\s)", version), "pg18_clients_required")
    return programs


def private_file(path):
    parent = path.parent.stat()
    if os.name == "posix":
        require(stat.S_IMODE(parent.st_mode) & 0o077 == 0 and parent.st_uid == os.geteuid(),
                "private_directory_required")
    return os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_BINARY", 0),
                             0o600), "w+b", buffering=0)


def check_target(db, *, restored=False):
    # This is a database-wide emptiness check, not just "v6 is absent".
    # pg_depend covers objects in public including domains, functions and non-table objects.
    occupied, has_schema = db.execute("""
      SELECT
        EXISTS (SELECT FROM pg_namespace WHERE nspname !~ '^pg_'
                AND nspname NOT IN ('information_schema', 'public', 'v6'))
        OR EXISTS (SELECT FROM pg_depend WHERE refclassid='pg_namespace'::regclass
                   AND refobjid=to_regnamespace('public'))
        OR EXISTS (SELECT FROM pg_extension WHERE extname <> 'plpgsql')
        OR EXISTS (SELECT FROM pg_event_trigger) OR EXISTS (SELECT FROM pg_publication)
        OR EXISTS (SELECT FROM pg_subscription WHERE subdbid =
                   (SELECT oid FROM pg_database WHERE datname=current_database()))
        OR EXISTS (SELECT FROM pg_foreign_server) OR EXISTS (SELECT FROM pg_largeobject_metadata)
        OR EXISTS (SELECT FROM pg_default_acl)
        OR (%s AND EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database()
                   AND pid<>pg_backend_pid() AND backend_type='client backend')),
        to_regnamespace('v6') IS NOT NULL
    """, (not restored,)).fetchone()
    require(not occupied and has_schema == restored, "target_not_empty_or_in_use" if not restored
            else "unexpected_target_objects")


def check_negative_guard(db):
    """The optional V6 negative index installs one append-only trigger function."""
    found = db.execute("""SELECT p.prosrc,p.prosecdef,p.proconfig,l.lanname,p.prorettype='trigger'::regtype
        FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
        WHERE p.oid=to_regprocedure('v6.guard_negative_history()')""").fetchone()
    if found is None:
        require(not db.execute("SELECT to_regclass('v6.negative_seal') IS NOT NULL").fetchone()[0],
                "missing_negative_guard")
        return
    source=Path(__file__).with_name("v6_negative_index.sql").read_text("utf-8").split("$guard$")
    require(len(source)==3 and found[0].replace("\r\n","\n")==source[1]
            and found[1:] == (False,["search_path=pg_catalog"],"plpgsql",True),
            "unrecognized_negative_guard")
    guards = db.execute("""SELECT c.relname,t.tgname,t.tgtype FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE t.tgfoid=to_regprocedure('v6.guard_negative_history()') AND t.tgenabled='O'
        AND c.relnamespace='v6'::regnamespace AND t.tgqual IS NULL""").fetchall()
    expected={(name,name+suffix,mask) for name in ("negative_index","negative_seal")
              for suffix,mask in (("_append",7),("_immutable",58))}
    require(set(guards)==expected,"missing_negative_trigger")


def check_search_guard(db):
    """Only admit the optional search projection with its known derivation trigger."""
    found = db.execute("""SELECT p.prosrc,p.prosecdef,p.proconfig,l.lanname,p.prorettype='trigger'::regtype
        FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
        WHERE p.oid=to_regprocedure('v6.derive_negative_terms_v1()')""").fetchone()
    if found is None:
        require(not db.execute("SELECT to_regclass('v6.negative_terms_v1') IS NOT NULL").fetchone()[0],
                "missing_negative_search_guard")
        return
    source=Path(__file__).with_name("v6_negative_search.sql").read_text("utf-8").split("$derive$")
    require(len(source)==3 and found[0].replace("\r\n","\n")==source[1]
            and found[1:] == (False,["search_path=pg_catalog"],"plpgsql",True),
            "unrecognized_negative_search_guard")
    guards = db.execute("""SELECT c.relname,t.tgname,t.tgtype,t.tgenabled,t.tgqual IS NULL,
                            t.tgnargs, t.tgattr::text
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE t.tgfoid=to_regprocedure('v6.derive_negative_terms_v1()')
          AND c.relnamespace='v6'::regnamespace""").fetchall()
    require(guards==[("negative_terms_v1","negative_terms_derive_v1",23,"O",True,0,"")],
            "missing_negative_search_trigger")


def check_queue_guard(db):
    """A pre-guard warehouse is valid. Partial installs and substituted triggers are not."""
    tables = ("dim_stores", "sys_capture_checkpoint", "sys_capture_fence", "sys_capture_gate")
    # pg_restore --no-privileges leaves the default function ACL on an isolated
    # owner-only schema. Once the schema is shared, the function must be private.
    function = db.execute("""
        SELECT p.prosrc, p.prosecdef, p.proconfig, l.lanname, p.prorettype='trigger'::regtype,
               p.prokind='f' AND p.pronargs=0 AND NOT p.proretset AND NOT p.proisstrict
                 AND NOT p.proleakproof AND p.provolatile='v' AND p.proparallel='u',
               p.proowner=n.nspowner,
               CASE WHEN p.proacl IS NULL THEN NOT EXISTS (
                        SELECT FROM aclexplode(n.nspacl) a WHERE a.grantee<>n.nspowner)
                    ELSE NOT EXISTS (
                        SELECT FROM aclexplode(p.proacl) a WHERE a.grantee<>p.proowner) END
        FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
        JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE p.oid=to_regprocedure('v6.guard_product_queue_write()')
    """).fetchone()
    # Include all uses of the function, even on unexpected tables, and all
    # user triggers on these four tables, even when bound to another function.
    guards = db.execute("""
        SELECT c.relname, t.tgname, t.tgtype, t.tgenabled,
               n.nspname='v6' AND c.relowner=n.nspowner AND c.relkind='r'
                 AND t.tgfoid=to_regprocedure('v6.guard_product_queue_write()')
                 AND NOT t.tgisinternal AND t.tgparentid=0 AND t.tgconstraint=0
                 AND t.tgqual IS NULL AND t.tgnargs=0 AND octet_length(t.tgargs)=0
                 AND t.tgattr::text='' AND t.tgnewtable IS NULL AND t.tgoldtable IS NULL
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE t.tgfoid=to_regprocedure('v6.guard_product_queue_write()')
           OR (n.nspname='v6' AND c.relname=ANY(%s::text[]) AND NOT t.tgisinternal)
    """, (list(tables),)).fetchall()
    if function is None:
        require(not guards, "missing_queue_guard")
        return
    ddl = Path(__file__).with_name("v6_queue.sql").read_text("utf-8")
    header = "CREATE OR REPLACE FUNCTION v6.guard_product_queue_write() RETURNS trigger"
    source = ddl.partition(header)[2].split("$$", 2)
    require(ddl.count(header)==1 and len(source)==3 and function[0].replace("\r\n","\n")==source[1]
            and function[1:]==(False, ["search_path=pg_catalog"], "plpgsql", True, True, True, True),
            "unrecognized_queue_guard")
    # BEFORE STATEMENT for INSERT, DELETE, UPDATE and TRUNCATE (2+4+8+16+32).
    expected = {(table, table+"_queue_guard", 62, "O", True) for table in tables}
    require(len(guards)==len(expected) and set(guards)==expected, "unexpected_queue_triggers")


def check_managed(db):
    require(db.execute("SELECT to_regclass('v6.sys_schema_version') IS NOT NULL").fetchone()[0],
            "unmanaged_schema")
    for signature in SIGNATURES:
        require(db.execute("SELECT to_regprocedure(%s) IS NOT NULL", (signature,)).fetchone()[0],
                "missing_v6_function")
    check_negative_guard(db)
    check_search_guard(db)
    check_queue_guard(db)
    unsafe = db.execute("""
        SELECT EXISTS (
           SELECT FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid
           JOIN pg_class p ON p.oid=i.inhparent
           WHERE (c.relnamespace='v6'::regnamespace) <> (p.relnamespace='v6'::regnamespace))
        OR EXISTS (SELECT FROM pg_class WHERE relnamespace='v6'::regnamespace AND relkind IN ('m','f'))
        OR EXISTS (SELECT FROM pg_proc WHERE pronamespace='v6'::regnamespace
                   AND oid NOT IN ('v6.ensure_month(text,date)'::regprocedure,
                                   'v6.check_listing_history()'::regprocedure)
                   AND oid IS DISTINCT FROM to_regprocedure('v6.guard_negative_history()')
                   AND oid IS DISTINCT FROM to_regprocedure('v6.derive_negative_terms_v1()')
                   AND oid IS DISTINCT FROM to_regprocedure('v6.guard_product_queue_write()'))
    """).fetchone()[0]
    require(not unsafe, "unsupported_schema_objects")
    version = db.execute("SELECT sha256 FROM v6.sys_schema_version WHERE version=1").fetchone()
    require(version and re.fullmatch("[0-9a-f]{64}", version[0]), "missing_schema_revision")
    return version[0]

def digest_rows(rows):
    size, digest = 0, hashlib.sha256()
    for (fingerprint,) in rows:
        require(len(fingerprint) == 32, "bad_row_fingerprint")
        digest.update(fingerprint)
        size += 1
    return {"rows": size, "sha256": digest.hexdigest()}


def manifest(db):
    from psycopg import sql
    revision = check_managed(db)
    relations = db.execute("""
        SELECT relname,relkind,relispartition FROM pg_class
        WHERE relnamespace = 'v6'::regnamespace ORDER BY relname COLLATE "C"
    """).fetchall()
    # No raw row values are returned to the client. The framed PG record format
    # distinguishes nulls, bytea, delimiters and column types. This schema uses
    # only built-in types, with equal type OIDs on the two PG18 instances.
    tables, sequences = {}, {}
    for name, kind, partition in relations:
        table = sql.Identifier("v6", name)
        if kind == "S":
            sequences[name] = db.execute(sql.SQL("SELECT last_value,is_called FROM {}").format(table)).fetchone()
        if kind not in ("p", "r"):
            continue
        query = sql.SQL("SELECT sha256(record_send(r)) AS h FROM {} r ORDER BY h").format(table)
        with db.cursor() as cursor:
            values = digest_rows(cursor.stream(query))
        tables[name] = {"partition": partition, "partitioned": kind == "p", **values}

    # Include partition boundaries, column order/types, indexes, views, triggers and
    # function bodies independently of table contents, including entirely empty tables.
    structure = db.execute("""
        SELECT 'relation', relname, COALESCE(pg_get_expr(relpartbound,oid),'')
          FROM pg_class WHERE relnamespace='v6'::regnamespace
        UNION ALL
        SELECT 'column', c.relname, concat_ws('/',a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),
               a.attnotnull,a.attidentity,a.attgenerated)
          FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
          WHERE c.relnamespace='v6'::regnamespace AND a.attnum>0 AND NOT a.attisdropped
        UNION ALL
        SELECT 'function',proname,pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace='v6'::regnamespace
        UNION ALL
        SELECT 'trigger',tgname,pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
          WHERE NOT t.tgisinternal AND c.relnamespace='v6'::regnamespace
        UNION ALL
        SELECT 'view',relname,pg_get_viewdef(oid) FROM pg_class WHERE relnamespace='v6'::regnamespace AND relkind='v'
        UNION ALL
        SELECT 'constraint',conname,pg_get_constraintdef(oid) FROM pg_constraint WHERE connamespace='v6'::regnamespace
        UNION ALL
        SELECT 'index',relname,pg_get_indexdef(oid) FROM pg_class
          WHERE relnamespace='v6'::regnamespace AND relkind IN ('i','I')
    """).fetchall()
    shape = json.dumps([relations, sorted(structure)], separators=(",", ":")).encode()
    return {"schema_revision": revision, "objects_sha256": hashlib.sha256(shape).hexdigest(),
            "tables": tables, "sequences": sequences,
            "physical_rows": sum(t["rows"] for t in tables.values() if not t["partitioned"])}


def compare(source, restored):
    changed = sorted(k for k in source.keys() | restored.keys() if source.get(k) != restored.get(k))
    before, after = source["tables"], restored["tables"]
    tables = sorted(t for t in before.keys() | after.keys() if before.get(t) != after.get(t))
    return {"changed": changed, "mismatched_tables": tables}


def validate_toc(toc):
    # pg_restore -n v6 alone omits the schema definition. Instead use the exclusively
    # opened, just-created -n v6 archive and verify its TOC before restoring it whole.
    entries = [line.strip() for line in toc.splitlines() if line.strip() and not line.startswith(b";")]
    parsed = [re.sub(rb"^\d+;\s+\d+\s+\d+\s+", b"", line) for line in entries]
    require(any(re.match(rb"SCHEMA - v6(?: |$)", x) for x in parsed), "missing_schema_entry")
    require(all(re.match(rb"(?:SCHEMA - v6(?: |$)|[A-Z ]+ v6 )", x) for x in parsed),
            "unexpected_archive_entry")


def backup(source, params, archive, programs):
    snapshot = source.execute("SELECT pg_export_snapshot()").fetchone()[0]
    with client_env(params, source.info, True) as (env, fds):
        invoke(programs[0], ["--format=custom", "--compress=gzip:2", "--schema=v6", "--strict-names",
                            "--no-tablespaces", "--no-privileges", "--no-owner", "--no-large-objects",
                            "--no-publications", "--no-subscriptions", "--no-password",
                            "--snapshot=" + snapshot, "--dbname=" + source.info.dbname],
               env=env, pass_fds=fds, stdout=archive)
    archive.flush()
    os.fsync(archive.fileno())
    size = os.fstat(archive.fileno()).st_size
    archive.seek(0)
    require(archive.read(5) == b"PGDMP", "not_a_custom_dump")
    archive.seek(0)
    fingerprint = hashlib.file_digest(archive, "sha256").hexdigest()
    archive.seek(0)
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
    validate_toc(invoke(programs[1], ["--list"], env=env, stdin=archive))
    archive.seek(0)
    return {"bytes": size, "sha256": fingerprint}


def restore(destination, params, archive, program):
    check_target(destination)
    with client_env(params, destination.info, False) as (env, fds):
        invoke(program, ["--single-transaction", "--exit-on-error", "--no-owner", "--no-privileges",
                         "--no-tablespaces", "--no-password", "--dbname=" + destination.info.dbname],
               env=env, pass_fds=fds, stdin=archive, stdout=subprocess.DEVNULL)
    check_target(destination, restored=True)


def drill(archive_path, receipt_path, binary_dir=None):
    source_params, target_params = settings(SOURCE), settings(TARGET)
    check_names(source_params["dbname"], target_params["dbname"])
    require(archive_path.resolve() != receipt_path.resolve(), "output_collision")
    require(not archive_path.exists() and not receipt_path.exists(), "output_already_exists")
    programs = clients(binary_dir)
    receipt = {"status": "failed", "started_at": datetime.now(timezone.utc).isoformat(),
               "schema": "v6", "format_version": 1}
    with connect(source_params) as source, connect(target_params) as destination:
        check_names(source.info.dbname, destination.info.dbname)
        locked = destination.execute("SELECT pg_try_advisory_lock(hashtextextended('v6:restore',0))").fetchone()[0]
        require(locked, "restore_in_progress")
        check_target(destination)
        with private_file(archive_path) as archive, private_file(receipt_path) as output:
            try:
                with source.transaction():
                    source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    receipt["stage"] = "snapshot"
                    check_managed(source)
                    receipt["stage"] = "dump"
                    receipt["archive"] = backup(source, source_params, archive, programs)
                    receipt["stage"] = "source_manifest"
                    receipt["source"] = manifest(source)
                receipt["stage"] = "restore"
                restore(destination, target_params, archive, programs[1])
                receipt["stage"] = "target_manifest"
                with destination.transaction():
                    destination.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    receipt["restored"] = manifest(destination)
                receipt["stage"] = "compare"
                receipt.update(compare(receipt["source"], receipt["restored"]))
                require(not receipt["changed"], "manifest_mismatch")
                receipt.update(status="verified", stage="complete")
            finally:
                receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
                output.write(json.dumps(receipt, sort_keys=True, indent=2).encode() + b"\n")
                output.flush()
                os.fsync(output.fileno())
    return {"status": receipt["status"], "tables": len(receipt["source"]["tables"]),
            "physical_rows": receipt["source"]["physical_rows"], "archive": receipt["archive"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--pg-bin", type=Path, help="Directory containing the PG18 client tools")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(drill(args.archive, args.receipt, args.pg_bin)))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": str(exc) if isinstance(exc, Refused)
                          else type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
