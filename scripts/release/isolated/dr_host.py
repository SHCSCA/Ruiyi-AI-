"""Host entry loaded as dr_host by W6's non-root, temporary launcher."""
from pathlib import Path
import json
import os
import secrets
import select
import shutil
import subprocess as sp
import sys
import time
import traceback

import psycopg
import redis
import cluster as private
from cluster import emit
from w6_rollback import process, wait_for, require, startup_error

ADS = ("dm_campaign_daily", "dm_ad_group_daily", "dm_search_term_daily", "dm_placement_daily",
       "ad_target_day", "ad_negative_day", "ad_group_hour", "ad_day_seal", "dwd_ad_config_change_log")
PROFILE = """
    ALTER TABLE v6.dim_parent_categories ADD COLUMN updated_by text, ADD COLUMN updated_at timestamptz;
    ALTER TABLE v6.dim_asin_profiles ADD COLUMN updated_by text, ADD COLUMN updated_at timestamptz;
    CREATE TABLE v6.sys_profile_history(store_id text,kind text,object_id text,revision bigint,
       values_json jsonb,updated_by text,updated_at timestamptz,source_batch text,
       PRIMARY KEY(store_id,kind,object_id,revision));
    GRANT INSERT(store_id,parent_asin,category,revision,updated_by,updated_at),
          UPDATE(category,revision,updated_by,updated_at) ON v6.dim_parent_categories TO ruiyi_pc_app;
    GRANT SELECT, INSERT ON v6.dim_asin_profiles TO ruiyi_pc_app;
    GRANT UPDATE(variant_role,target_acos,return_reserve_rate,rank_keywords,revision,updated_by,updated_at)
          ON v6.dim_asin_profiles TO ruiyi_pc_app;
    GRANT INSERT ON v6.sys_profile_history TO ruiyi_pc_app;
"""


def configure(root):
    require(os.geteuid() != 0 and root.resolve(strict=True) == root and root.parent == Path("/dev/shm")
            and root.stat().st_uid == os.geteuid() and not root.stat().st_mode & 0o077, "unsafe root")
    require(shutil.disk_usage("/var/tmp").free > 1024 ** 3, "insufficient private scratch space")
    pilot = root / "pilot"
    sys.path.append("/opt/ruiyi/runtime")
    roster = Path("/opt/ruiyi/current").resolve(strict=True) / "v6_focus_members.private.json"
    require(roster.resolve(strict=True) == roster and roster.is_file(), "invalid pilot roster")
    with (pilot / roster.name).open("xb") as dst:
        dst.write(roster.read_bytes())
    sign = root / "auth.key"
    sign.write_text(secrets.token_hex(32), "ascii")
    gate = root / "gate"
    gate.write_text("writable", "ascii")
    sock = root / "socket"
    sock.mkdir(mode=0o700)
    dsn = f"host={sock} port=58917 dbname=ruiyi user="
    os.environ.update(
        PATH="/www/server/pgsql/bin:/usr/local/bin:/usr/bin:/bin",
        PYTHONPATH=os.pathsep.join(map(str, [pilot, pilot / "tests", root, "/opt/ruiyi/runtime"])),
        W6_ISOLATED="1", W10_ISOLATED="1", RUIYI_STORAGE_BACKEND="v6_pg", RUIYI_V6_STAGE="preview",
        RUIYI_V6_STORE="GOTONOVO-US", RUIYI_V6_DEPLOYMENT="gotonovo-us-test", RUIYI_W5_ACTIVE="1",
        RUIYI_V6_INTEGRATION_DSN=dsn + "ruiyi", RUIYI_V6_DSN=dsn + "ruiyi_pc_app",
        RUIYI_W5_DSN=dsn + "ruiyi_web_reader", RUIYI_PILOT_AUTH_KEY_FILE=str(sign),
        RUIYI_WRITE_GATE_FILE=str(gate), RUIYI_READ_ONLY="0", RUIYI_W10_SOCKET=str(root / "refresh.sock"))
    return sock


def check_database(db, identity):
    sock, boot = identity
    require(Path(db.info.host).resolve(strict=True) == sock and db.execute("""
        SELECT current_database(),current_user,current_setting('port'),pg_postmaster_start_time(),
               inet_server_addr() IS NULL,current_setting('listen_addresses')='',
               current_setting('server_version_num')::integer/10000
    """).fetchone() == ("ruiyi", "ruiyi", "58917", boot, True, True, 18), "wrong fixture instance")


def seed(root, identity, accounts):
    # W6 already checks that the active source roster exactly equals the signed 4/28 directory.
    # Filter the product projections in SQL as well, before any COPY stream is created.
    with psycopg.connect("host=/tmp port=5432 dbname=ruiyi user=ruiyi application_name=w10-read-margin",
                         options="-c default_transaction_read_only=on -c search_path=pg_catalog -c statement_timeout=10000") as src:
        size, mode, port, local = src.execute("""SELECT pg_database_size(current_database()),
             current_setting('transaction_read_only'),current_setting('port'),inet_server_addr() IS NULL""").fetchone()
        free = shutil.disk_usage("/data").free
        require((mode, port, local) == ("on", "5432", True) and size < 23054*2**20 and free > 4628*2**20,
                "pilot capacity or read-only guard")
    redis_url = os.environ["RUIYI_W5_REDIS_URL"]
    require(redis_url == "unix://"+str(root/"cache.sock")+"?db=0", "wrong Redis")
    with redis.Redis.from_url(redis_url, socket_timeout=2) as cache:
        require(cache.ping(), "isolated Redis unavailable")
    allowed = "(" + private.RULES + ") scope"
    parents = "ARRAY(SELECT parent_asin FROM " + allowed + ")"
    children = "ARRAY(SELECT child_asin FROM " + allowed + ")"
    pair = "(SELECT parent_asin,child_asin FROM " + allowed + ")"
    private.COPY["w5.dm_parent_daily"] += " AND f.parent_asin=ANY(" + parents + ")"
    private.COPY["w5.dm_child_daily"] += " AND (f.parent_asin,f.child_asin) IN " + pair
    private.COPY["w5.product_store_day"] += " AND f.parents <@ " + parents
    private.COPY["w5.product_window"] += " AND (child_asin='' OR (parent_asin,child_asin) IN " + pair + ")"
    private.fill(root / "pilot", identity, accounts)
    with psycopg.connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db:
        check_database(db, identity)
        db.execute(PROFILE)
        for filename in ("w5_ads.sql", "w5_ads_logs.sql", "w9_ads.sql", "w9_history.sql", "w12_term_proof.sql", "w4_cache.sql", "w8_rank_upgrade.sql"):
            db.execute((root / "pilot" / filename).read_text("utf8"))
        # The ad snapshot must match the product head. Only published W5 ad rows travel.
        with psycopg.connect("host=/tmp port=5432 dbname=ruiyi user=ruiyi application_name=w10-read-ads",
                             options="-c default_transaction_read_only=on -c search_path=pg_catalog "
                                     "-c lock_timeout=5000 -c statement_timeout=30000") as src:
            src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            check = src.execute("SELECT current_setting('transaction_read_only'),current_setting('port'),"
                                "inet_server_addr() IS NULL,current_database()").fetchone()
            require(check == ("on", "5432", True, "ruiyi"), "source must be read only")
            head = "SELECT release_id,manifest_sha256 FROM w5.publish_manifest WHERE head AND store_id='GOTONOVO-US'"
            require(src.execute(head).fetchall() == db.execute(head).fetchall(), "published head changed")
            cohort = "SELECT parent_asin,child_asin FROM " + allowed
            require(set(src.execute(cohort)) == set(db.execute(cohort)), "pilot membership changed")
            counts = {}
            for name in ADS:
                query = f"""SELECT f.* FROM w5.{name} f JOIN w5.publish_day d
                    USING(store_id,sid,marketplace,pacific_date,batch_id)
                    JOIN w5.publish_manifest m USING(store_id,release_id)
                    WHERE m.head AND m.store_id='GOTONOVO-US' AND d.release_id=(SELECT release_id FROM w5.publish_manifest
                      WHERE head AND store_id='GOTONOVO-US') AND d.domain='ads' AND f.parents <@ {parents}"""
                if name in ("dm_campaign_daily", "dm_ad_group_daily"):
                    query += " AND f.asins <@ " + children
                if name == "dm_ad_group_daily":
                    query += " AND f.active_asins <@ " + children
                    query += " AND (f.campaign_parents IS NULL OR f.campaign_parents <@ " + parents + ")"
                with src.cursor().copy("COPY (" + query + ") TO STDOUT") as origin, \
                        db.cursor().copy("COPY w5." + name + " FROM STDIN") as sink:
                    for chunk in origin:
                        sink.write(chunk)
                counts[name] = db.execute("SELECT count(*) FROM w5." + name).fetchone()[0]
            catalog = copy_channels(src, db)
            evidence = term_snapshot(db,src)
        require(db.execute("SELECT count(DISTINCT parent_asin),count(DISTINCT child_asin) "
                           "FROM w5.dm_child_daily").fetchone() == (4, 28), "empty pilot scope")
        require(all(counts[t] for t in ADS[:3]), "missing campaign, group or term rows")
        for name in (*ADS, "dm_parent_daily", "dm_child_daily", "publish_day", "product_window"):
            db.execute("ANALYZE w5." + name)
    emit("snapshot", dict(loaded=True, from_published_head=True, private_scope_rows=catalog,terms=evidence,
                          copied_raw_evidence=False))
    emit("seed", dict(ads=counts, source_read_only=True, private_pg=58917, redis_ping=True,
                      source_bytes=size, source_free_bytes=free, credentials="temporary"))


def term_snapshot(db,src):
    """Reconstruct the publication-bound calendar with the same owner and reader constraints as live."""
    from v6_lingxing_pg import bound
    import w12_term_proof
    shop,sid,profile=bound(src)
    keys=("publish_id","release_id","scope_version","scope_id","published","ad_catalog_id","first","last")
    row=db.execute("""SELECT m.release_id,m.source_release_id,m.scope_version,m.scope_id,m.ad_cutoff,
               c.catalog_id,m.first_day,m.last_day FROM w5.publish_manifest m
               JOIN w5.ad_catalog_release c USING(store_id,sid,marketplace,release_id)
               WHERE m.head AND m.store_id=%s AND m.sid=%s AND m.marketplace='US'""",(shop,sid)).fetchone()
    ctx=dict(zip(keys,row,strict=True),store_id=shop,sid=sid,marketplace="US")
    ctx["ad_days"]=dict(db.execute("""SELECT pacific_date,batch_id FROM w5.publish_day
             WHERE store_id=%s AND sid=%s AND release_id=%s AND domain='ads' ORDER BY pacific_date""",
             (shop,sid,ctx["publish_id"])).fetchall())
    require(len(ctx["ad_days"])==366,"incomplete reporting calendar")
    summary=w12_term_proof.project(db,ctx,profile,source=src)
    require(w12_term_proof.project(db,ctx,profile,source=src)["new_days"]==0,"term proof repeated writes")
    db.commit()
    with psycopg.connect(os.environ["RUIYI_W5_DSN"]) as reader:
        require(reader.execute("SELECT current_user,current_setting('port'),current_setting('transaction_read_only')").fetchone()
                ==("ruiyi_web_reader","58917","on"), "wrong term role")
        reader.execute("SELECT set_config('w5.store',%s,true),set_config('w5.release',%s,true),"
                   "set_config('w5.all_parents','1',true)",(shop,str(ctx["publish_id"])))
        complete,days=reader.execute("""SELECT count(*) FILTER(WHERE complete),count(*)
                   FROM w5.term_day_proof WHERE pacific_date BETWEEN %s::date-29 AND %s""",
                   (ctx["last"],ctx["last"])).fetchone()
        groups=reader.execute("SELECT count(*) FROM w5.term_group_proof").fetchone()[0]
        require(days==complete==30 and groups>0,"incomplete pilot receipt calendar")
        reader.execute("SELECT set_config('w5.release','0',true)")
        require(not reader.execute("SELECT 1 FROM w5.term_group_proof LIMIT 1").fetchone() and
                not reader.execute("SELECT 1 FROM w5.term_day_proof LIMIT 1").fetchone(),"unpinned evidence")
    return dict(complete=complete,days=days,group_days=groups,projection=summary)


def copy_channels(src, db):
    """Only on-host PostgreSQL COPY. No raw receipt, provider request or identity data leaves the source."""
    require(src.execute("SHOW transaction_read_only").fetchone() == ("on",), "unguarded business read")
    pin = """SELECT c.* FROM w5.publish_manifest m JOIN w5.ad_catalog_release c
        USING(store_id,sid,marketplace,release_id)
        WHERE m.head AND m.store_id='GOTONOVO-US' AND m.marketplace='US'"""
    require(len(src.execute(pin).fetchall()) == 1, "no active W9 catalog")
    counts = {}

    def copy(table, query):
        with src.cursor().copy("COPY (" + query + ") TO STDOUT") as origin, \
                db.cursor().copy("COPY w5." + table + " FROM STDIN") as sink:
            for chunk in origin:
                sink.write(chunk)
        counts[table] = db.execute("SELECT count(*) FROM w5." + table).fetchone()[0]

    copy("ad_catalog_release", pin)
    # Preserve the real catalog key and receipt metadata required by the FKs.
    # The read-only UI never needs the receipt payload: keep only its existing through date.
    copy("ad_catalog_receipt", f"""SELECT f.store_id,f.sid,f.marketplace,f.scope_version,
                  f.catalog_id,f.through_day,f.verified_at,jsonb_build_object('through',f.evidence->'through')
                FROM w5.ad_catalog_receipt f JOIN ({pin}) c USING(store_id,sid,marketplace,catalog_id)
                JOIN w5.publish_manifest m USING(store_id,sid,marketplace,scope_version,release_id)
                WHERE m.head AND f.through_day<=m.last_day""")
    require(counts["ad_catalog_receipt"] == counts["ad_catalog_release"] == 1, "catalog receipt absent")
    tables = ("ad_directory", "ad_channel_day", "ad_channel_event", "ad_membership",
              "ad_portfolio_day", "ad_channel_coverage")
    for table in tables:
        mask = "TRUE"
        if table != "ad_channel_coverage":
            mask = "f.parents <@ ARRAY(SELECT DISTINCT parent_asin FROM scope)"
        if table == "ad_directory":
            mask += " AND f.asins <@ ARRAY(SELECT child_asin FROM scope WHERE parent_asin=ANY(f.parents))"
        if table in ("ad_channel_day", "ad_membership"):
            mask += " AND (f.child_asin='' OR f.child_asin IN (SELECT child_asin FROM scope WHERE parent_asin=ANY(f.parents)))"
        header = f"WITH scope AS ({private.RULES}) "
        source = f" FROM w5.{table} f JOIN ({pin}) b USING(store_id,catalog_id)"
        total, outside = src.execute(header+"SELECT count(*),count(*) FILTER (WHERE ("+mask+") IS NOT TRUE)"
                                     +source).fetchone()
        require(outside == 0, "channel records outside pilot")
        copy(table, header+"SELECT f.*"+source+" WHERE "+mask)
        require(total == counts[table], "incomplete channel copy")
    require(counts["ad_directory"] and counts["ad_channel_day"], "empty pilot projections")
    return counts


def focused(root, accounts):
    try:
        child = sp.run([sys.executable, "-B", "-u", root / "runner.py", "tests"],
                       cwd=root / "pilot", env=dict(os.environ, W10_ADMIN_PASSWORD=accounts["shc"]), timeout=420,
                       stdin=sp.DEVNULL, capture_output=True)
        result = json.loads((root / "cases-result.json").read_bytes())
        result["exit"] = child.returncode
        result["passed"] = bool(child.returncode == 0 and result["passed"])
    except Exception as exc:
        result = dict(passed=False, ids=[], count=0, skipped=[], failures=[],
                      errors=[dict(kind=type(exc).__name__, phase="test_process")])
    emit("tests", result)


def serve(root):
    env = dict(os.environ)
    for key in ("RUIYI_V6_INTEGRATION_DSN", "PRIVATE_REDIS_BINARY"):
        env.pop(key, None)
    pilot = root / "pilot"
    cmd = [sys.executable, "-B", "-u", root / "runner.py", "serve"]
    with process(cmd, pilot, env) as child:
        marker = root / "port"
        deadline = time.monotonic() + 25
        while not marker.is_file() and time.monotonic() < deadline:
            if child.poll() is not None:
                raise RuntimeError(startup_error(pilot, child))
            time.sleep(.05)
        require(marker.is_file(), "loopback listener unavailable")
        port = int(marker.read_text("ascii"))
        wait_for(child, port, pilot)
        emit("browser_ready", dict(port=port))
        if not select.select([sys.stdin], [], [], 1800)[0]:
            raise RuntimeError("browser timeout")
        require(json.loads(private.read()) == "finished", "browser interrupted")
        require(child.poll() is None, "worker stopped unexpectedly")
    emit("web_stopped", child.poll() is not None)


def main(root):
    sock = configure(root)
    accounts = json.loads(private.read())
    require(set(accounts) == {"admin", "shc", "viewer", "operator"}, "missing synthetic accounts")
    failure = None
    launched = False
    with private.instance(root, sock) as identity:
        try:
            seed(root, identity, accounts)
            focused(root, accounts)
            from checks import drills
            drills(root,identity)
            try:
                from exercise import replay
                emit("intraday", replay(root, identity, check_database))
                os.environ["RUIYI_INTRADAY_SLOT"]="1"
            except Exception as error:
                emit("intraday", dict(passed=False,kind=type(error).__name__,sqlstate=getattr(error,"sqlstate",None),
                     frames=[(Path(f.filename).name,f.name,f.lineno)
                             for f in traceback.extract_tb(error.__traceback__)[-9:]]))
                # Preserve independent screenshot evidence even when the storage drill failed.
                # Do not mark this package eligible for promotion.
                os.environ.pop("RUIYI_INTRADAY_SLOT",None)
                with psycopg.connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db:
                    check_database(db, identity)
                    db.execute("UPDATE w5.publish_manifest SET head=false WHERE head")
                    db.execute("UPDATE w5.publish_manifest SET head=true WHERE release_id="
                               "(SELECT max(release_id) FROM w5.publish_manifest)")
            launched = True
            serve(root)
        except Exception as error:
            failure = dict(kind=type(error).__name__, sqlstate=getattr(error, "sqlstate", None),
                           frames=[(Path(f.filename).name, f.name, f.lineno)
                                   for f in traceback.extract_tb(error.__traceback__)[-8:]])
    if not launched:
        emit("web_not_started", True)
    if failure:
        emit("isolation_error", failure)
        raise RuntimeError("isolated gate stopped")
