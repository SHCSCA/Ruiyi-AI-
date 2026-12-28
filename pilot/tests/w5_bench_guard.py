"""Fail-closed isolation, role, cardinality and source checks for W5's one-shot acceptance."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
from urllib.parse import unquote, urlsplit

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

DBNAME = "test_w5_performance"
PORT = "58916"
STORE = "GOTONOVO-US"
WEB = "ruiyi_web_reader"
BATCH = 1_500_000_001
DBS = {"RUIYI_V6_INTEGRATION_DSN": "w5_fixture", "RUIYI_V6_DSN":"ruiyi_pc_app", "RUIYI_W5_DSN":WEB}
FORBIDDEN = ("v6.ods_record", "v6.ods_response", "lx_source.ad_row")
TABLES = (
    "dm_child_daily", "dm_parent_daily", "dm_campaign_daily", "dm_ad_group_daily",
    "dm_search_term_daily", "dm_placement_daily", "dwd_ad_config_change_log",
)
PROTECTED = re.compile(r"\b(?:ods_record(?:_resolved)?|ods_response|lx_source\s*\.\s*ad_row)\b",re.I)
OPERATIONS = (
    "w4_access", "w4_app", "w4_products", "w4_facts", "w4_filters", "w4_keywords", "w4_thumbs",
    "v6_sp_placement_reference", "w5_runtime", "w5_cache", "w5_directory", "w5_rank_read",
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def guard():
    """Check the DSNs *before* any server start, login, cache or query."""
    root = None
    for name,user in DBS.items():
        conf = conninfo_to_dict(os.environ[name])
        host = conf.get("host","")
        require(re.fullmatch(r"/dev/shm/w5-pg-[a-zA-Z0-9_-]+",host)
                and Path(host).resolve(strict=True)==Path(host)
                and conf.get("dbname")==DBNAME and conf.get("user")==user and conf.get("port")==PORT
                and not any(conf.get(k) for k in ("hostaddr","service","options")),
                "unapproved isolated PG configuration")
        root = root or host
        require(root==host,"different isolated hosts")
    require(not os.getenv("PGHOSTADDR") and not os.getenv("PGSERVICE"),"unexpected ambient PG route")
    cache = urlsplit(os.environ["RUIYI_W5_REDIS_URL"])
    prefix = os.environ["RUIYI_W5_CACHE_PREFIX"]
    require(len(prefix)>=8 and not re.search(r"[*?\[\]\\]",prefix),"missing independent cache prefix")
    path=Path(unquote(cache.path))
    require(cache.scheme=="unix" and not cache.netloc and path.parent==Path(root)
            and path.resolve(strict=True)==path and stat.S_ISSOCK(path.stat().st_mode),
            "independent isolated Redis endpoint required")
    return dict(database=DBNAME,port=int(PORT),redis=cache.scheme,
                namespace_fingerprint=hashlib.sha256(prefix.encode()).hexdigest()[:16])


def connection(name):
    db=psycopg.connect(os.environ[name],autocommit=True,
                       options="-c search_path=pg_catalog -c timezone=UTC -c jit=off "
                               "-c default_transaction_read_only=on -c statement_timeout=45000")
    try:
        row=db.execute("""SELECT current_database(),current_user,session_user,current_setting('port'),
                current_setting('server_version_num')::int/10000,inet_server_addr() IS NULL,
                current_setting('transaction_read_only')""").fetchone()
        require(row==(DBNAME,DBS[name],DBS[name],PORT,18,True,"on"),"unexpected isolated PG binding")
    except Exception:
        db.close()
        raise
    return db


def static_audit():
    pilot=Path(__file__).resolve().parents[1]
    selected={pilot/(name+".py") for name in OPERATIONS}
    # Projector/worker and fixture modules are outside the HTTP import path.
    for glob in ("w4_ads*.py","w5_*read*.py","w5_product_sql.py","w5_web*.py","w5_scope*.py","w5_serve*.py"):
        selected.update(pilot.glob(glob))
    missing,hits,scanned=[],[],[]
    for path in sorted(selected):
        if not path.is_file():
            missing.append(path.name)
            continue
        scanned.append(path.name)
        for line,source in enumerate(path.read_text("utf-8-sig").splitlines(),1):
            if PROTECTED.search(source.replace('"','')):
                hits.append((path.name,line))
    return dict(files=scanned,missing=missing,hits=hits,ok=not hits and not missing)


def inventory(db):
    """Only the isolated fixture owner reads table cardinalities. Not a workload route."""
    selected=db.execute("""SELECT release_id,first_day,last_day,closed_through
        FROM w5.publish_manifest WHERE store_id=%s AND head""",(STORE,)).fetchall()
    require(len(selected)==1 and selected[0][0]==BATCH,"missing synthetic manifest")
    release,first,last,closed=selected[0]
    require((last-first).days==364 and closed<=last,"expected a 365-day benchmark manifest")
    counts={}
    total_bytes={}
    for schema,table,size in db.execute("""
        SELECT n.nspname,c.relname,pg_total_relation_size(c.oid)
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
         WHERE n.nspname='w5' AND c.relkind IN ('r','p','m')
         ORDER BY c.relname"""):
        counts[table]=db.execute(sql.SQL("SELECT count(*) FROM {}").format(
            sql.Identifier(schema,table))).fetchone()[0]
        total_bytes[table]=size
    require(all(counts.get(table,0)>0 for table in TABLES),"incomplete synthetic projections")
    # A row total would not identify duplicated members or missing dates.
    p,c,d,bad=db.execute("""SELECT count(DISTINCT parent_asin),count(DISTINCT child_asin),
                count(DISTINCT pacific_date), count(*) FILTER(WHERE NOT pacific_date BETWEEN %s AND %s)
             FROM w5.dm_child_daily WHERE store_id=%s""",(first,last,STORE)).fetchone()
    require((p,c,d,bad)==(520,2080,365,0) and counts["dm_child_daily"]==c*d
            and counts["dm_parent_daily"]==p*d,"wrong synthetic scale")
    family=db.execute("""SELECT DISTINCT parent_asin,child_asin FROM w5.dm_child_daily
                           WHERE store_id=%s AND pacific_date=%s
                           ORDER BY parent_asin,child_asin""",(STORE,closed)).fetchall()
    parents=sorted({row[0] for row in family})
    require(len(family)==c and len(parents)==p,"incomplete last closed day")
    info=dict(parents=p,children=c,days=d,counts=counts,bytes=total_bytes,release_id=release,
              first_day=str(first),last_day=str(last),closed_through=str(closed))
    return info,parents,family[0][1],last


def set_scope(db,parents,full=True):
    db.execute("""SELECT set_config('w5.store',%s,true),set_config('w5.release',%s,true),
             set_config('w5.parents',%s,true),set_config('w5.all_parents',%s,true)""",
               (STORE,str(BATCH),"" if full else ",".join(parents),"1" if full else "0"))


def roles(owner, parents, last):
    row=owner.execute("""SELECT rolsuper,rolbypassrls,rolcreaterole,
                    has_schema_privilege(rolname,'w5','CREATE')
                      FROM pg_roles WHERE rolname=%s""",(WEB,)).fetchone()
    require(row==(False,False,False,False),"unsafe role")
    raw={}
    for name in FORBIDDEN:
        found=owner.execute("""SELECT to_regclass(%s) IS NOT NULL,
            has_any_column_privilege(%s::name,to_regclass(%s),'SELECT')""",(name,WEB,name)).fetchone()
        raw[name]=dict(exists=found[0],any_read_grant=found[1])
    flags={}
    for table in TABLES:
        owned,rls,readable,mutator=owner.execute("""
            SELECT pg_has_role(%s::name,c.relowner,'USAGE'), c.relrowsecurity,
                has_table_privilege(%s::name,c.oid,'SELECT'),
                has_table_privilege(%s::name,c.oid,'TRUNCATE,DELETE,TRIGGER')
                OR has_any_column_privilege(%s::name,c.oid,'UPDATE,INSERT')
            FROM pg_class c WHERE c.oid=to_regclass(%s)""",(WEB,WEB,WEB,WEB,"w5."+table)).fetchone()
        flags[table]=dict(owns=owned,rls=rls,read=readable,write=mutator)
    with connection("RUIYI_W5_DSN") as db:
        for name in FORBIDDEN:
            try:
                db.execute(sql.SQL("SELECT * FROM {} LIMIT 0").format(sql.Identifier(*name.split("."))))
                raw[name]["rejected"]=False
            except psycopg.Error as exc:
                raw[name].update(rejected=exc.sqlstate=="42501",state=exc.sqlstate)
        query="""SELECT count(*) FROM w5.dm_child_daily
                 WHERE store_id=%s AND pacific_date=%s AND parent_asin=ANY(%s::text[])"""
        args=(STORE,last,parents[:2])
        no_scope=db.execute(query,args).fetchone()[0]
        with db.transaction():
            set_scope(db,parents[:1],False)
            only_one=db.execute(query,args).fetchone()[0]
        reset=db.execute(query,args).fetchone()[0]
        with db.transaction():
            set_scope(db,parents,True)
            full=db.execute(query,args).fetchone()[0]
    rls=dict(unset=no_scope,one_parent=only_one,reset=reset,two_parents=full)
    ok=(all(item["exists"] and not item["any_read_grant"] and item["rejected"] for item in raw.values())
        and all(i["rls"] and i["read"] and not i["write"] and not i["owns"] for i in flags.values())
        and no_scope==reset==0 and only_one==4 and full==8)
    return dict(role=WEB,superuser=row[0],bypassrls=row[1],create_role=row[2],schema_create=row[3],
                direct=raw,projections=flags,policy_probe=rls,ok=ok)
