"""PG 18 online backup to a private single-use Unix-socket target. No network login secrets."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import time

import psycopg

BIN=Path("/www/server/pgsql/bin")
PORT="58917"
DB="ruiyi"
SOURCE=["-w","-h","/tmp","-p","5432","-U","postgres","-d",DB]
APP_ROLES="""('ruiyi','ruiyi_pc_app','ruiyi_web_reader','ruiyi_api_collector')"""
SCHEMAS="('public','v6','lx_source','w3','w4','w5')"
ROLE_SETUP="""
CREATE ROLE ruiyi LOGIN;
CREATE ROLE ruiyi_pc_app LOGIN NOINHERIT CONNECTION LIMIT 12;
CREATE ROLE ruiyi_web_reader LOGIN NOINHERIT CONNECTION LIMIT 12;
CREATE ROLE ruiyi_api_collector LOGIN NOINHERIT CONNECTION LIMIT 3;
GRANT ruiyi_web_reader TO ruiyi_pc_app WITH INHERIT FALSE, SET TRUE;
GRANT ALL ON DATABASE ruiyi TO ruiyi;
GRANT CONNECT ON DATABASE ruiyi TO ruiyi_pc_app,ruiyi_web_reader;
ALTER ROLE ruiyi_pc_app IN DATABASE ruiyi SET search_path=pg_catalog;
ALTER ROLE ruiyi_pc_app IN DATABASE ruiyi SET idle_in_transaction_session_timeout='60s';
ALTER ROLE ruiyi_pc_app IN DATABASE ruiyi SET statement_timeout='90s';
ALTER ROLE ruiyi_web_reader IN DATABASE ruiyi SET default_transaction_read_only=on;
"""
CATALOG={
    "roles":f"""SELECT rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,
       rolreplication,rolbypassrls,rolconnlimit,rolconfig,
       (SELECT setconfig FROM pg_db_role_setting WHERE setrole=r.oid
       AND setdatabase=(SELECT oid FROM pg_database WHERE datname=current_database()))
       FROM pg_roles r WHERE rolname IN {APP_ROLES}""",
    "members":f"""SELECT pg_get_userbyid(roleid),pg_get_userbyid(member),pg_get_userbyid(grantor),
       admin_option,inherit_option,set_option FROM pg_auth_members
       WHERE pg_get_userbyid(member) IN {APP_ROLES}""",
    "database":"""SELECT pg_get_userbyid(datdba),datname,datcollate,datctype,
        unnest(datacl)::text FROM pg_database WHERE datname=current_database()""",
    "schemas":f"""SELECT nspname,pg_get_userbyid(nspowner),ARRAY(SELECT unnest(nspacl)::text ORDER BY 1)
        FROM pg_namespace WHERE nspname IN {SCHEMAS}""",
    # PostgreSQL can restore an explicit owner-only grant as the catalog default.
    # Materialize NULL only. An explicit empty ACL must stay empty.
    "relations":f"""SELECT nspname,relname,relkind,pg_get_userbyid(relowner),
        relrowsecurity,relforcerowsecurity,ARRAY(SELECT unnest(CASE
          WHEN relkind IN ('i','I') THEN relacl
          ELSE coalesce(relacl,acldefault(CASE WHEN relkind='S' THEN 's'::"char"
                                              ELSE 'r'::"char" END,relowner)) END)::text ORDER BY 1)
        FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid WHERE nspname IN {SCHEMAS}
        AND relkind IN ('r','p','v','m','S','f','i','I')""",
    "columns":f"""SELECT nspname,relname,attname,format_type(atttypid,atttypmod),attnotnull,attidentity,
        ARRAY(SELECT unnest(attacl)::text ORDER BY 1)
        FROM pg_attribute a JOIN pg_class c ON c.oid=attrelid JOIN pg_namespace n ON c.relnamespace=n.oid
        WHERE nspname IN {SCHEMAS} AND c.relkind IN ('r','p','v','m','f') AND attnum>0 AND NOT attisdropped""",
    "functions":f"""SELECT nspname,proname,pg_get_userbyid(proowner),pg_get_functiondef(p.oid),
         ARRAY(SELECT unnest(proacl)::text ORDER BY 1)
         FROM pg_proc p JOIN pg_namespace n ON p.pronamespace=n.oid WHERE nspname IN {SCHEMAS}""",
    "rls":f"""SELECT schemaname,tablename,policyname,permissive,ARRAY(SELECT unnest(roles) ORDER BY 1),
         cmd,qual,with_check FROM pg_policies WHERE schemaname IN {SCHEMAS}""",
    "sequences":f"SELECT * FROM pg_sequences WHERE schemaname IN {SCHEMAS}",
    "accounts":"SELECT * FROM w3.sys_user",
    "grants":"SELECT * FROM w3.sys_role_permission",
    "head":"SELECT * FROM w5.publish_manifest WHERE head",
    "days":"SELECT * FROM w5.publish_day d JOIN w5.publish_manifest m USING(store_id,release_id) WHERE head",
    "roster":"SELECT * FROM w5.sys_scope_rule WHERE active",
    "children":"SELECT * FROM w5.dm_child_daily",
    "parents":"SELECT * FROM w5.dm_parent_daily",
}
clock=time.monotonic


def require(ok,label):
    if not ok:
        raise RuntimeError(label)


def checked(command,timeout=180):
    return sp.run(command,capture_output=True,stdin=sp.DEVNULL,check=True,timeout=timeout).stdout


def fingerprint(db):
    results={}
    db.execute("SET LOCAL search_path=pg_catalog")
    db.execute("SET LOCAL timezone='UTC'")
    for label,statement in CATALOG.items():
        # Field order, role names and canonical row ordering, independent of physical OIDs.
        rows=sorted(json.dumps(list(r),ensure_ascii=False,default=str,separators=(",",":"))
                    for r in db.execute(statement))
        results[label]=dict(count=len(rows),sha256=sha256("\n".join(rows).encode()).hexdigest())
    results["sizes"]=dict(db.execute(f"""SELECT nspname,count(*) FROM pg_class
       JOIN pg_namespace n ON relnamespace=n.oid WHERE nspname IN {SCHEMAS}
       AND relkind IN ('r','p') GROUP BY 1"""))
    results["published"]=db.execute("""SELECT release_id,manifest_sha256,first_day::text,last_day::text
        FROM w5.publish_manifest WHERE head""").fetchall()
    results["pilot"]=db.execute("""SELECT count(DISTINCT parent_asin),count(DISTINCT child_asin)
                                   FROM w5.dm_child_daily""").fetchone()
    results["relation_rows"]={".".join(row[:2]):sha256(json.dumps(row,default=str).encode()).hexdigest()
                              for row in db.execute(CATALOG["relations"])}
    require(results["pilot"]==(4,28) and len(results["published"])==1,"pilot or head")
    return results


class Restore:
    def __init__(self,volume,socket,emit):
        self.volume=volume.resolve(strict=True)
        self.socket=socket.resolve(strict=True)
        self.emit=emit
        require(self.volume==volume and volume.is_mount() and os.geteuid()!=0 and
                re.fullmatch("/var/tmp/w6-volume-[a-z0-9_]+/pg",str(volume)) and
                re.fullmatch("/dev/shm/w6-dr-[a-z0-9_]+/socket",str(socket)) and
                self.socket==socket and not any(socket.iterdir()) and not any(volume.iterdir()) and
                not any(os.environ.get(k) for k in ("PGHOSTADDR","PGSERVICE","PGOPTIONS")),"isolation")
        self.target=["-w","-h",str(socket),"-p",PORT,"-U","postgres","-d",DB]
        self.dsn=f"host={socket} port={PORT} dbname={DB} user=postgres"
        self.stats={}

    @contextmanager
    def running(self,cluster):
        require(cluster.parent==self.volume and cluster.resolve(strict=True)==cluster,"cluster path")
        ctl=[BIN/"pg_ctl","-D",cluster,"-t","120","-w"]
        options=(f"-k {self.socket} -h '' -p {PORT} -c shared_buffers=96MB -c work_mem=8MB "
                 "-c wal_level=minimal -c max_wal_senders=0 -c max_wal_size=512MB -c min_wal_size=64MB "
                 "-c autovacuum=off -c jit=off -c max_connections=45 -c maintenance_work_mem=96MB "
                 "-c max_parallel_maintenance_workers=1 -c max_parallel_workers_per_gather=1 "
                 "-c log_min_error_statement=panic -c log_error_verbosity=terse")
        checked([*ctl,"-l",self.volume/"server.log","-o",options,"start"])
        try:
            with psycopg.connect(self.dsn.replace("dbname=ruiyi","dbname=postgres"),autocommit=True) as db:
                require(db.execute("""SELECT current_setting('port'),inet_server_addr() IS NULL,
                    current_setting('server_version_num')::int/10000,current_setting('data_directory'),
                    current_setting('data_checksums')""").fetchone()==(PORT,True,18,str(cluster),"on"),"binding")
            yield
        finally:
            checked([*ctl,"-m","fast","stop"])

    def stream(self,snapshot):
        start=clock()
        size=0
        digest=sha256()
        m=1024**2
        # Nonseekable custom archive is restored in order. No file on the source disk.
        with (self.volume/"dump.err").open("wb") as a,(self.volume/"restore.err").open("wb") as b:
            source=sp.Popen([BIN/"pg_dump",*SOURCE,"-Fc","-Z0","--lock-wait-timeout=15s",
                "--snapshot="+snapshot],stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=a,
                env=dict(os.environ,PGOPTIONS="-c default_transaction_read_only=on"))
            dest=sp.Popen([BIN/"pg_restore",*self.target,"-e","-1"],stdin=sp.PIPE,stdout=sp.DEVNULL,stderr=b)
            try:
                threshold=1024*m
                while chunk:=source.stdout.read(m):
                    digest.update(chunk)
                    dest.stdin.write(chunk)
                    size+=len(chunk)
                    if size>=threshold:
                        free=shutil.disk_usage(self.volume).free//m
                        self.emit("stream",dict(mib=size//m,free_mib=free,seconds=round(clock()-start,2)))
                        require(shutil.disk_usage("/var/tmp").free>2200*m and free>320,"disk reserve")
                        threshold+=1024*m
                dest.stdin.close()
                require(source.wait(timeout=90)==0,"dump")
                self.stats.update(bytes=size,archive_sha256=digest.hexdigest(),dump_s=round(clock()-start,3))
                self.emit("dump",self.stats)
                require(dest.wait(timeout=2700)==0,"restore")
            finally:
                for child in (source,dest):
                    if child.poll() is None:
                        child.terminate()
                        child.wait(timeout=20)
                for log in ("dump","restore"):
                    sample=(self.volume/(log+".err")).read_bytes()[:4096]
                    if sample:
                        # Only return a fixed category. Never log a SQL statement or row.
                        hints=[s for s in ("permission denied","does not exist","already exists","No space",
                            "timeout","could not","unsupported","ERROR","not allowed","syntax error","too many")
                            if s.encode() in sample]
                        self.emit(log+"_diagnostic",hints)
        self.stats["stream_restore_s"]=round(clock()-start,3)

    def compare(self,before,phase):
        with psycopg.connect(self.dsn) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            after=fingerprint(db)
        diff=[name for name in before if after[name]!=before[name] and name!="relation_rows"]
        rows=before["relation_rows"]
        actual=after["relation_rows"]
        mismatch=sorted(k for k in rows.keys()|actual.keys() if rows.get(k)!=actual.get(k))
        require(not mismatch or "relations" in diff,"inconsistent relation fingerprint")
        self.stats[phase+"_diff"]=diff
        self.emit(phase,dict(diff=diff,matching=len(before)-1-len(diff),relation_mismatches=mismatch,
                          differences={k:after[k] for k in diff}))

    @contextmanager
    def recover(self):
        start=clock()
        logical=self.volume/"logical"
        checked([BIN/"initdb","-D",logical,"-U","postgres","--encoding=UTF8","--locale=C.UTF-8",
                 "--auth-host=reject","--auth-local=trust","--data-checksums"])
        with self.running(logical):
            checked([BIN/"createdb",*self.target[:-2],DB])
            with psycopg.connect(self.dsn,autocommit=True) as db:
                db.execute(ROLE_SETUP)
            with psycopg.connect("host=/tmp port=5432 user=postgres dbname=ruiyi",
                    options="-c default_transaction_read_only=on -c lock_timeout=15000") as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                row=db.execute("""SELECT current_database(),current_setting('port'),
                   current_setting('server_version_num')::int/10000,current_setting('transaction_read_only'),
                   pg_database_size(current_database()),pg_export_snapshot()""").fetchone()
                require(row[:4]==(DB,"5432",18,"on"),"source")
                self.stats["source_bytes"]=row[4]
                before=fingerprint(db)
                self.emit("source",{k:v for k,v in before.items() if k!="relation_rows"})
                self.stream(row[5])
            self.compare(before,"logical")
        self.stats["online_to_stopped_s"]=round(clock()-start,3)
        # PG18 cold recovery of every data, control and WAL file on the isolated volume.
        # Reflinks do not protect against loss of the underlying host.
        cold=self.volume/"cold"
        recovered=self.volume/"recovered"
        t=clock()
        checked(["/usr/bin/cp","-a","--reflink=always",logical,cold])
        self.stats["cold_backup_s"]=round(clock()-t,3)
        t=clock()
        checked(["/usr/bin/cp","-a","--reflink=always",cold,recovered])
        self.stats["cold_copy_s"]=round(clock()-t,3)
        files=[p.relative_to(cold) for p in cold.rglob("*") if p.is_file()]
        require(all((cold/p).stat().st_size==(recovered/p).stat().st_size for p in files),"clone")
        self.stats["cold_files"]=len(files)
        checksum=checked([BIN/"pg_checksums","--check","-D",recovered],timeout=1800)
        self.stats["page_checks"]=checksum.decode("ascii","replace").splitlines()[-6:]
        self.stats["cold_copy_and_checksum_s"]=round(clock()-t,3)
        self.emit("physical",self.stats)
        with self.running(recovered):
            self.compare(before,"physical")
            self.stats.update(cold_rto_s=round(clock()-t,3),total_s=round(clock()-start,3),
                 free_mib=shutil.disk_usage(self.volume).free//1048576)
            self.emit("recovered",self.stats)
            yield self.dsn
