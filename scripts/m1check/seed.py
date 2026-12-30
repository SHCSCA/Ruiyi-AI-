"""Seed only an empty, local, non-service PG18 test_m1 database with synthetic cases."""
import ast
from datetime import timedelta
import os
from pathlib import Path
import secrets
import sys

PILOT = Path(__file__).resolve().parents[2] / "pilot"
STORE, RELEASE, SID = "GOTONOVO-US", 1_500_000_001, 42
DAY = timedelta(days=1)
CATALOG = "c" * 64


def _empty_local(db):
    if not db.autocommit or db.info.host not in ("127.0.0.1", "::1", "localhost"):
        raise RuntimeError("local fixture connection required")
    identity = db.execute("""SELECT current_database(),current_setting('server_version_num')::int/10000,
        current_setting('port')::int NOT IN (5432,55471), inet_server_addr() IN ('127.0.0.1','::1'),
        inet_client_addr() IN ('127.0.0.1','::1'), NOT EXISTS(
            SELECT FROM pg_namespace WHERE nspname IN ('v6','w3','w5','alerting'))""").fetchone()
    if identity != ("test_m1",18,True,True,True,True):
        raise RuntimeError("expected an empty dedicated test_m1 database")
    if any(os.getenv(k) for k in ("RUIYI_V6_DEPLOYMENT","RUIYI_FOCUS_OPENAPI")):
        raise RuntimeError("not available in a deployment")


def _schema(db, accounts):
    import w3_install
    # Reuse the existing test's minimal synthetic V6 contract without its Unix socket launcher.
    source = ast.parse((PILOT/"tests/test_w3_security.py").read_text("utf8"))
    fixture = next(ast.literal_eval(s.value) for s in source.body if isinstance(s,ast.Assign)
                   and isinstance(s.targets[0],ast.Name) and s.targets[0].id=="FIXTURE")
    db.execute(fixture[fixture.index("CREATE SCHEMA v6;"):])
    db.execute(w3_install.SCHEMA.read_text("utf8"))
    # Retain the second synthetic administrator in memory for the concurrent edit check.
    accounts["shc"]=secrets.token_urlsafe(30)
    db.execute(w3_install.seed_sql(accounts))
    db.execute(w3_install.VERIFY)
    for name in ("w5_schema","w5_session","w6_rbac","w6_rbac_users","w6_rbac_roles",
                 "w5_products","w5_ads","w5_ads_logs","w9_ads","w9_history","w12_term_proof"):
        db.execute((PILOT/(name+".sql")).read_text("utf8"))
    # Only W5's published isolation flags are needed. Never provision a collector or its raw layer.
    hours = (PILOT/"w12_hours.sql").read_text("utf8")
    db.execute(hours[hours.index("CREATE TABLE IF NOT EXISTS w5.ad_group_hour_issue"):].replace(
        ",ruiyi_api_collector,",","))


def _calendar(db, families):
    from v6_store import digest,canonical
    from v6_focus import data_scope
    today = db.execute("SELECT (now() AT TIME ZONE 'America/Los_Angeles')::date").fetchone()[0]
    days = [today-n*DAY for n in reversed(range(365))]
    cohort = [(parent,child,1) for parent,children in families.items() for child in children]
    records = [(domain,str(day),digest(f"sample/{domain}/{day}"))
               for domain in ("product","parent","ads","xiyou") for day in days]
    source = 1_000_000_123
    product_hash = digest("synthetic-products")
    manifest = digest(canonical([source,product_hash,digest(canonical(cohort)),records]))
    db.execute("""INSERT INTO w5.publish_manifest
        (store_id,sid,marketplace,release_id,source_release_id,scope_id,scope_version,
         manifest_sha256,product_digest,ad_cutoff,rank_cutoff,first_day,last_day,closed_through,
         published_at,head,data_version)
        VALUES (%s,%s,'US',%s,%s,%s,1,%s,%s,now(),now(),%s,%s,%s,now(),true,1)""",
        (STORE,SID,RELEASE,source,data_scope(SID),manifest,product_hash,days[0],today,today-DAY))
    db.execute("INSERT INTO w5.preference_version(store_id) VALUES(%s)",(STORE,))
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO w5.sys_scope_rule
            (store_id,sid,marketplace,parent_asin,child_asin) VALUES (%s,%s,'US',%s,%s)""",
            [(STORE,SID,p,c) for p,c,_ in cohort])
        cur.executemany("""INSERT INTO w5.publish_day
            (store_id,sid,marketplace,release_id,domain,pacific_date,batch_id,source_batch,data_version)
            VALUES (%s,%s,'US',%s,%s,%s,%s,%s,1)""",
            [(STORE,SID,RELEASE,domain,day,key,key if domain=="product" else None)
             for domain,day,key in records])
    return days


def _products(db, params, days, families):
    from business_rules import defaults
    import w5_product_fixture as products
    from w5_product_project import windows
    pins = dict(db.execute("SELECT pacific_date,batch_id FROM w5.publish_day WHERE domain='product'"))
    args = dict(params,seed=20261228,dates=days,keys=[pins[d] for d in days])
    for sql, n in ((products._CHILD,28),(products._PARENT,4),(products._STORE,1)):
        if db.execute(sql,args).rowcount != n*len(days):
            raise RuntimeError("incomplete synthetic product calendar")
    windows(db,params,pins)
    db.execute("""INSERT INTO v6.sys_business_rules
        VALUES (%s,'US',%s::jsonb,1,'admin',now())""",(STORE,defaults({}).model_dump_json()))
    for i,(parent,category) in enumerate(zip(families,("faucet","shower","tub","faucet"),strict=True),1):
        db.execute("INSERT INTO v6.dim_parent_categories VALUES (%s,%s,%s,1)",(STORE,parent,category))
        db.execute("""INSERT INTO v6.dim_asin_profiles
            VALUES (%s,%s,'NORMAL',35,8,ARRAY[%s]::text[],1)""",
            (STORE,families[parent][0],f"test keyword {i}"))
        db.execute("""INSERT INTO w5.keyword_rank
            (store_id,sid,marketplace,parent_asin,child_asin,keyword,pacific_date,batch_id,observed_at,
             status,organic,advertising,data_version,organic_page,organic_page_rank,ad_page,ad_page_rank)
            SELECT store_id,sid,marketplace,%s,%s,%s,pacific_date,batch_id,
                (pacific_date+time '16:00') AT TIME ZONE 'America/Los_Angeles','ranked',
                CASE WHEN pacific_date=%s THEN 55 ELSE 15 END,12,data_version,
                CASE WHEN pacific_date=%s THEN 2 ELSE 1 END,
                CASE WHEN pacific_date=%s THEN 7 ELSE 15 END,1,12
            FROM w5.publish_day WHERE domain='xiyou' AND pacific_date BETWEEN %s AND %s""",
            (parent,families[parent][0],f"test keyword {i}",days[-2],days[-2],days[-2],days[-31],days[-2]))
    for name,parent in zip(("operator","viewer"),families):
        db.execute("UPDATE w3.sys_user_scope SET scope_mode='CUSTOM_ASIN' WHERE username=%s",(name,))
        db.execute("INSERT INTO w3.sys_scope_item VALUES (%s,%s,%s)",(name,STORE,parent))


def _ads(db, params, days):
    import w5_ads_seed as ads
    for statement in ads._SQL.values():
        if not db.execute(ads._SOURCE+statement,params).rowcount:
            raise RuntimeError("incomplete synthetic ad calendar")
    db.execute(ads._SOURCE+"""
        INSERT INTO w5.ad_day_seal (store_id,sid,marketplace,pacific_date,batch_id,data_version,
            parents,group_count,log_complete,expected_slots,proof_count)
        SELECT %(store)s,%(sid)s,%(market)s,d.day,d.bid,%(version)s,
            ARRAY(SELECT parent_asin FROM roster),4,true,
            EXTRACT(EPOCH FROM (((d.day+1)::timestamp AT TIME ZONE 'America/Los_Angeles')-
                                (d.day::timestamp AT TIME ZONE 'America/Los_Angeles')))/3600,
            (SELECT count(*) FROM w5.dwd_ad_config_change_log l WHERE l.pacific_date=d.day
             AND observation_type='operation')
        FROM d""",params)
    db.execute("""INSERT INTO w5.term_receipt
        SELECT store_id,sid,marketplace,pacific_date,batch_id,'captured','empty',
            encode(sha256(convert_to('k'||batch_id,'UTF8')),'hex'),
            encode(sha256(convert_to('t'||batch_id,'UTF8')),'hex') FROM w5.ad_day_seal""")
    db.execute("""INSERT INTO w5.term_release VALUES (%s,%s,'US',%s,%s)""",(STORE,SID,RELEASE,"a"*64))
    db.execute("""INSERT INTO w5.term_membership
        SELECT store_id,sid,marketplace,%s,campaign_id,group_id,1,parents,asins,active_asins,%s::date[]
        FROM w5.dm_ad_group_daily WHERE pacific_date=%s""",("a"*64,days,days[-1]))
    db.execute("""INSERT INTO w5.ad_catalog_receipt
        (store_id,sid,marketplace,scope_version,catalog_id,through_day,evidence)
        VALUES (%s,%s,'US',1,%s,%s,'{"synthetic":true}')""",(STORE,SID,CATALOG,days[-1]))
    db.execute("INSERT INTO w5.ad_catalog_release VALUES(%s,%s,'US',%s,%s)",(STORE,SID,RELEASE,CATALOG))
    db.execute("""INSERT INTO w5.ad_directory (store_id,catalog_id,parents,ad_type,campaign_id,group_id,
        asins,observed_day,name,state,method,daily_budget,default_bid,portfolio_id)
        SELECT store_id,%s,parents,'SP',campaign_id,'',asins,pacific_date,name,state,method,budget,NULL,campaign_id
        FROM w5.dm_campaign_daily WHERE pacific_date=%s UNION ALL
        SELECT store_id,%s,parents,'SP',campaign_id,group_id,asins,pacific_date,name,state,'MANUAL_KW',
            20,default_bid,campaign_id FROM w5.dm_ad_group_daily WHERE pacific_date=%s""",
        (CATALOG,days[-1],CATALOG,days[-1]))
    db.execute("""INSERT INTO w5.ad_membership
        SELECT store_id,%s,parents,campaign_id,group_id,unnest(asins),%s::date[]
        FROM w5.dm_ad_group_daily WHERE pacific_date=%s""",(CATALOG,days,days[-1]))
    db.execute("""INSERT INTO w5.ad_channel_day
        SELECT store_id,%s,parents,'SP',campaign_id,'',pacific_date,'',impressions,clicks,spend,orders,sales
        FROM w5.dm_campaign_daily""",(CATALOG,))
    db.execute("""INSERT INTO w5.ad_channel_coverage
        SELECT store_id,%s,'SP',pacific_date,true FROM w5.ad_day_seal""",(CATALOG,))
    db.execute("""INSERT INTO w5.ad_portfolio_day
        SELECT store_id,%s,parents,campaign_id,pacific_date,spend FROM w5.dm_campaign_daily""",(CATALOG,))


def install(owner_conn, accounts:dict[str,str]) -> dict[str,list[str]]:
    _empty_local(owner_conn)
    if set(accounts)!={"admin","operator","viewer"}:
        raise RuntimeError("expected synthetic accounts")
    sys.path.insert(0,str(PILOT))
    import v6_focus as focus
    if focus.PAIRS is not focus._EXAMPLE:
        raise RuntimeError("synthetic public roster required")
    families={p:sorted(focus.members(p)) for p in sorted(focus.PARENTS)}
    with owner_conn.transaction():
        _schema(owner_conn, accounts)
        days = _calendar(owner_conn, families)
        params=dict(store=STORE,sid=SID,market="US",version=RELEASE,scope_version=1,first=days[0],last=days[-1])
        _products(owner_conn,params,days,families)
        _ads(owner_conn,params,days)
    return families
