"""Disposable local-only PG18 and Redis. Copy only the active, roster-checked projections."""
from contextlib import contextmanager
import json,os,re,secrets,subprocess as sp,sys,time,tempfile
from pathlib import Path
import psycopg

BIN=Path("/www/server/pgsql/bin")
BASE_SQL="""
CREATE SCHEMA v6;
CREATE TABLE v6.dim_asin_profiles(store_id text,child_asin text,variant_role text,target_acos numeric,
   return_reserve_rate numeric,rank_keywords text[],revision bigint,PRIMARY KEY(store_id,child_asin));
CREATE TABLE v6.dim_parent_categories(store_id text,parent_asin text,category text,revision bigint,
   PRIMARY KEY(store_id,parent_asin));
CREATE TABLE v6.sys_business_rules(store_id text,marketplace_id text,settings jsonb,revision bigint);
GRANT USAGE ON SCHEMA v6 TO ruiyi_pc_app;
"""
SCOPE="store_id='GOTONOVO-US'"
RULES="SELECT * FROM w5.sys_scope_rule WHERE "+SCOPE+" AND active AND scope_version=(SELECT scope_version FROM w5.publish_manifest WHERE head)"
COPY={
   "w5.publish_manifest":"SELECT * FROM w5.publish_manifest WHERE "+SCOPE+" AND head",
   "w5.publish_day":"SELECT d.* FROM w5.publish_day d JOIN w5.publish_manifest m USING(store_id,release_id) WHERE m.head AND "+SCOPE,
   "w5.sys_scope_rule":RULES,
   "w5.preference_version":"SELECT * FROM w5.preference_version WHERE "+SCOPE,
   "v6.dim_parent_categories":"SELECT store_id,parent_asin,category,revision FROM v6.dim_parent_categories WHERE "+SCOPE+
      " AND parent_asin IN (SELECT parent_asin FROM ("+RULES+") r)",
   "v6.dim_asin_profiles":"SELECT store_id,child_asin,variant_role,target_acos,return_reserve_rate,rank_keywords,revision FROM v6.dim_asin_profiles WHERE "+SCOPE+
      " AND child_asin IN (SELECT child_asin FROM ("+RULES+") r)",
   "v6.sys_business_rules":"""SELECT store_id,marketplace_id,jsonb_build_object('search_term_rules',
         jsonb_build_object('click_waste',settings#>'{search_term_rules,click_waste}')),revision
         FROM v6.sys_business_rules WHERE store_id='GOTONOVO-US' AND marketplace_id='US'"""
}
for name in ("dm_child_daily","dm_parent_daily","product_store_day"):
    COPY["w5."+name]=f"""SELECT f.* FROM w5.{name} f JOIN w5.publish_day d
       USING(store_id,sid,marketplace,pacific_date,batch_id)
       JOIN w5.publish_manifest m USING(store_id,release_id)
       WHERE m.head AND m.store_id='GOTONOVO-US' AND d.release_id=(SELECT release_id FROM w5.publish_manifest
          WHERE head AND store_id='GOTONOVO-US') AND d.domain='product'"""
COPY["w5.product_window"]="SELECT * FROM w5.product_window WHERE "+SCOPE+" AND parent_asin IN (SELECT parent_asin FROM ("+RULES+") s)"


def emit(kind,value):
    print(json.dumps([kind,value],ensure_ascii=False),flush=True)


def read():
    return sys.stdin.buffer.readline().decode().strip()


def pg(binary,*args):
    sp.run([BIN/binary,*args],check=True,stdin=sp.DEVNULL,capture_output=True,timeout=95)


@contextmanager
def instance(root,socket):
    assert os.geteuid()!=0 and root.resolve()==root and re.fullmatch(r"/dev/shm/w6-dr-[\w-]+",str(root))
    assert not any(k.startswith("PG") for k in os.environ)
    with tempfile.TemporaryDirectory(prefix="w6-quick-",dir="/var/tmp") as private:
        dest=Path(private)
        assert dest.resolve()==dest and dest.parent==Path("/var/tmp") and dest.stat().st_dev!=Path("/data").stat().st_dev
        cluster=dest/"instance"
        pg("initdb","-D",cluster,"--no-sync","-U","postgres","--auth-host=reject","--auth-local=trust",
            "--locale=C.UTF-8","--encoding=UTF8")
        options=(f"-p 58917 -k {socket} -h '' -c shared_buffers=64MB -c max_connections=40 "
                 "-c jit=off -c log_min_error_statement=panic -c log_error_verbosity=terse")
        pg("pg_ctl","-D",cluster,"-l",dest/"pg.log","-o",options,"-w","start")
        redis=None
        try:
            with psycopg.connect(host=str(socket),port=58917,user="postgres",dbname="postgres",autocommit=True) as owner:
                assert owner.execute("""SELECT current_setting('port'),inet_server_addr() IS NULL,
                    current_setting('data_directory')""").fetchone()==("58917",True,str(cluster))
                boot=owner.execute("SELECT pg_postmaster_start_time()").fetchone()[0]
                owner.execute("""CREATE ROLE ruiyi LOGIN NOSUPERUSER NOBYPASSRLS;
                    CREATE ROLE ruiyi_pc_app LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS;
                    CREATE ROLE ruiyi_web_reader LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS""")
                owner.execute("CREATE DATABASE ruiyi OWNER ruiyi")
                owner.execute("CREATE DATABASE test_review OWNER ruiyi")
                owner.execute("CREATE ROLE ruiyi_api_collector LOGIN NOSUPERUSER NOBYPASSRLS")
                for database in ("test_parent","test_ads","test_catalog"):
                    owner.execute(f"CREATE DATABASE {database} OWNER ruiyi")
                owner.execute("""ALTER ROLE ruiyi_pc_app IN DATABASE ruiyi SET search_path=pg_catalog;
                    ALTER ROLE ruiyi_web_reader IN DATABASE ruiyi SET default_transaction_read_only=on""")
            sock=root/"cache.sock"
            redis=sp.Popen([os.environ["PRIVATE_REDIS_BINARY"],"--port","0","--unixsocket",str(sock),
                 "--unixsocketperm","700","--save","","--appendonly","no","--maxmemory","36mb",
                 "--maxmemory-policy","allkeys-lru","--dir",private,"--protected-mode","yes",
                 "--daemonize","no","--logfile",str(dest/"cache.log")],
                 stdin=sp.DEVNULL,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
            for _ in range(250):
                if sock.is_socket() or redis.poll() is not None:
                    break
                time.sleep(.02)
            assert sock.is_socket() and redis.poll() is None
            os.environ.update(RUIYI_W5_REDIS_URL="unix://"+str(sock)+"?db=0",
                              RUIYI_W5_CACHE_PREFIX="w6quick"+secrets.token_hex(10))
            yield socket,boot
        finally:
            if redis is not None and redis.poll() is None:
                redis.terminate()
                redis.wait(timeout=12)
            pg("pg_ctl","-D",cluster,"-m","fast","-w","stop")
    emit("instance_cleanup",dict(removed=not dest.exists()))


def fill(current,identity,accounts):
    sys.path.insert(0,str(current))
    import v6_focus
    from w3_identity import encode
    v6_focus.require_private_roster()
    def sql(name):
        return (current/name).read_text("utf8")
    with psycopg.connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db:
        socket,boot=identity
        assert Path(db.info.host).resolve(strict=True)==socket
        assert db.execute("""SELECT current_database(),current_user,current_setting('port'),
           current_setting('server_version_num')::int/10000,inet_server_addr() IS NULL,
           pg_postmaster_start_time()""").fetchone()==("ruiyi","ruiyi","58917",18,True,boot)
        db.execute(BASE_SQL)
        schema=sql("v6_pg_schema.sql")
        start=schema.index("CREATE TABLE IF NOT EXISTS v6.sys_accounts (")
        end=schema.index(";",schema.index("CREATE TABLE IF NOT EXISTS v6.sys_account_sessions (",start))
        db.execute(schema[start:end+1])
        db.execute("GRANT SELECT ON v6.sys_accounts,v6.dim_parent_categories TO ruiyi_pc_app")
        for file in ("w3_security.sql","w5_schema.sql","w5_session.sql","w5_products.sql",
                     "w6_rbac.sql","w6_rbac_users.sql","w6_rbac_roles.sql"):
            db.execute(sql(file))
        with psycopg.connect("host=/tmp port=5432 dbname=ruiyi user=ruiyi application_name=w6-scope-reader",
              options="-c default_transaction_read_only=on -c search_path=pg_catalog -c lock_timeout=5000 -c statement_timeout=30000") as src:
            src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            assert src.execute("SELECT current_setting('transaction_read_only'),current_setting('port')").fetchone()==("on","5432")
            families=set(src.execute("SELECT parent_asin,child_asin FROM ("+RULES+") r"))
            assert families=={(p,c) for p in v6_focus.PARENTS for c in v6_focus.members(p)}
            rows={}
            for target,statement in COPY.items():
                with src.cursor().copy("COPY ("+statement+") TO STDOUT") as origin, \
                    db.cursor().copy("COPY "+target+" FROM STDIN") as sink:
                    for chunk in origin:
                        sink.write(chunk)
                rows[target]=db.execute("SELECT count(*) FROM "+target).fetchone()[0]
        assert rows["w5.publish_manifest"]==1 and rows["w5.sys_scope_rule"]==28
        for name,secret in accounts.items():
            role="admin" if name in ("admin","shc") else name
            assert role in ("admin","viewer","operator")
            db.execute("""INSERT INTO v6.sys_accounts(username,role,salt,password_hash)
                   VALUES (%s,%s,uuid_send(gen_random_uuid()),sha256(uuid_send(gen_random_uuid())))""",(name,role))
            db.execute("INSERT INTO w3.sys_user(username,verifier,display_name) VALUES(%s,%s,%s)",
                       (name,encode(secret),dict(admin="系统管理员",shc="试点管理员",operator="广告运营",viewer="只读访客")[name]))
            db.execute("INSERT INTO w3.sys_user_scope VALUES(%s,'GOTONOVO-US',%s,'ALL_PILOT')",(name,role))
        head=db.execute("SELECT release_id,manifest_sha256 FROM w5.publish_manifest WHERE head").fetchone()
        emit("scope",dict(rows=rows,head=head,parents=4,children=28,source_read_only=True,
                            identity="private temporary",database_port=58917,network_listeners=0))
