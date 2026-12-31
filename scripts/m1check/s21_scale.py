"""Exercise S2.1 admission, the production read-only pool and W5 projections on loopback."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal,localcontext
import os
import secrets
from statistics import median
from threading import Barrier,BrokenBarrierError
from time import monotonic
from unittest.mock import patch

from fastapi import HTTPException
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg_pool import PoolTimeout

import seed
import sample


BATCH=8
WORDS=26
READERS=50
LIMIT=2000


def _groups(db,n,families):
    from m3_review_rollup import DAY
    days=seed._calendar(db,families)
    today,d=days[-1],days[-2]
    args=dict(store=seed.STORE,sid=seed.SID,cat=seed.CATALOG,release=seed.RELEASE,
              n=n,words=WORDS,num=n*BATCH,d=d,today=today,start=d-29*DAY)
    db.execute("""CREATE TEMP TABLE s21_ads AS WITH kids AS (
           SELECT parent_asin pp,min(child_asin) aa FROM w5.sys_scope_rule
             WHERE active GROUP BY parent_asin
        ), members AS (
           SELECT pp,aa,row_number() OVER (ORDER BY pp)::int i,
              coalesce(lead(pp) OVER (ORDER BY pp),first_value(pp) OVER (ORDER BY pp)) next_p,
              coalesce(lead(aa) OVER (ORDER BY pp),first_value(aa) OVER (ORDER BY pp)) next_a
           FROM kids)
        SELECT i,j,(800000000+i*10+j)::text cid,(900000000+i*10+j)::text gid,
             (700000000+i*10+j)::text tid, CASE WHEN j=8 THEN 'PAUSED' ELSE 'ENABLED' END state,
             CASE WHEN j=2 THEN ARRAY[pp,next_p] ELSE ARRAY[pp] END parents,
             CASE WHEN j=2 THEN ARRAY[aa,next_a] ELSE ARRAY[aa] END children
          FROM members CROSS JOIN generate_series(1,%s) items(j)""",(BATCH,))
    db.execute("""CREATE TEMP TABLE s21_days AS SELECT store_id,sid,marketplace,pacific_date,
                   batch_id,data_version FROM w5.publish_day WHERE domain='ads'
                   AND pacific_date BETWEEN %(start)s AND %(today)s""",args)
    db.execute("""INSERT INTO w5.ad_catalog_receipt
          (store_id,sid,marketplace,scope_version,catalog_id,through_day,evidence)
        VALUES (%(store)s,%(sid)s,'US',1,%(cat)s,%(today)s,'{}')""",args)
    db.execute("""INSERT INTO w5.ad_catalog_release VALUES
         (%(store)s,%(sid)s,'US',%(release)s,%(cat)s)""",args)
    db.execute("""INSERT INTO w5.ad_directory(store_id,catalog_id,parents,ad_type,campaign_id,
               group_id,asins,observed_day,name,state)
         SELECT %(store)s,%(cat)s,parents,'SP',cid,CASE WHEN is_group THEN gid ELSE '' END,
               children,%(today)s,CASE WHEN is_group THEN '淋浴组 '||gid ELSE '拉丝镍活动 '||cid END,state
         FROM s21_ads CROSS JOIN (VALUES (true),(false)) levels(is_group)""",args)
    db.execute("""INSERT INTO w5.dm_campaign_daily(store_id,sid,marketplace,pacific_date,batch_id,
               data_version,parents,campaign_id,asins,budget,state,placement_complete)
         SELECT p.*,parents,cid,children,20,state,true FROM s21_days p CROSS JOIN s21_ads
          WHERE p.pacific_date=%(today)s""",args)
    assert db.execute("""INSERT INTO w5.dm_ad_group_daily(store_id,sid,marketplace,pacific_date,batch_id,
               data_version,parents,campaign_id,group_id,asins,active_asins,campaign_parents,
               term_state,config_complete,negative_complete,state)
         SELECT p.*,parents,cid,gid,children,children,parents,'ready',true,true,state
          FROM s21_days p CROSS JOIN s21_ads""").rowcount==n*BATCH*31
    db.execute("""INSERT INTO w5.term_release VALUES
              (%(store)s,%(sid)s,'US',%(release)s,repeat('a',64))""",args)
    db.execute("""INSERT INTO w5.term_membership
           SELECT %(store)s,%(sid)s,'US',repeat('a',64),cid,gid,1,parents,children,children,
               ARRAY(SELECT pacific_date FROM s21_days ORDER BY 1) FROM s21_ads""",args)
    db.execute("""INSERT INTO w5.ad_day_seal(store_id,sid,marketplace,pacific_date,batch_id,
             data_version,parents,group_count,log_complete,expected_slots,proof_count)
           SELECT p.*,ARRAY(SELECT DISTINCT parent_asin FROM w5.sys_scope_rule),%(num)s,true,24,0
           FROM s21_days p""",args)
    db.execute("""INSERT INTO w5.term_receipt
          SELECT store_id,sid,marketplace,pacific_date,batch_id,'captured','empty',
              encode(sha256(convert_to('k'||batch_id,'UTF8')),'hex'),
              encode(sha256(convert_to('t'||batch_id,'UTF8')),'hex') FROM s21_days""")
    db.execute("""INSERT INTO w5.review_day
          SELECT store_id,sid,marketplace,pacific_date,batch_id,true,pacific_date<=%(d)s::date-7
          FROM s21_days WHERE pacific_date<=%(d)s""",args)
    db.execute("""INSERT INTO w5.review_negative
          SELECT store_id,sid,marketplace,pacific_date,batch_id,cid,gid,parents,true,
                 pacific_date::timestamp AT TIME ZONE 'America/Los_Angeles'
          FROM s21_days CROSS JOIN s21_ads WHERE pacific_date=%(today)s""",args)
    db.execute("""INSERT INTO w5.ad_target_day(store_id,sid,marketplace,pacific_date,batch_id,
                data_version,parents,campaign_id,group_id,target_id,target_kind,label,match_type,state,bid,configured)
          SELECT p.*,parents,cid,gid,tid,'keyword','sample seller','broad',
               CASE WHEN j=7 THEN 'PAUSED' ELSE 'ENABLED' END,1.5,true FROM s21_days p CROSS JOIN s21_ads
           WHERE pacific_date=%(today)s""",args)
    db.execute("""INSERT INTO w5.dm_child_daily (store_id,sid,marketplace,pacific_date,batch_id,
               parent_asin,child_asin,child_count,title,data_version)
           SELECT p.store_id,p.sid,p.marketplace,p.pacific_date,p.batch_id,g.parent_asin,g.child_asin,
               1,'Brushed Nickel Shower Set',p.data_version
           FROM w5.publish_day p JOIN w5.sys_scope_rule g USING(store_id,sid,marketplace)
           WHERE domain='product' AND pacific_date=%(d)s""",args)
    # 26 distinct literal terms per group. A paused sibling contains a converted
    # term from the adjacent parent's live group, invisible under single-parent RLS.
    facts=db.execute("""INSERT INTO w5.dm_search_term_daily(store_id,sid,marketplace,pacific_date,
              batch_id,data_version,parents,campaign_id,group_id,term,target_id,match_type,target_label,
              target_kind,ordinal,impressions,clicks,spend,orders,sales)
        SELECT p.*,a.parents,a.cid,a.gid,
             CASE WHEN j=8 AND k=1 THEN 'chrome cross '||((i%%%(n)s)+1)
                  WHEN j=5 AND k=1 THEN 'chrome cross '||i
                  ELSE 'chrome set '||gid||' term '||k END,
             tid,'broad','sample seller','keyword',k,70,
             CASE WHEN candidate THEN 3 ELSE 1 END,
             CASE WHEN NOT candidate THEN 0.1 WHEN j=3 THEN CASE WHEN recent THEN 6 ELSE 1 END
                  WHEN recent AND j=1 THEN 4 WHEN recent THEN 2 ELSE 6 END,
             ARRAY[0,CASE WHEN j=8 AND k=1 THEN 1 ELSE 0 END,0,0],
             ARRAY[0,CASE WHEN j=8 AND k=1 THEN 80 ELSE 0 END,0,0]
        FROM s21_ads a CROSS JOIN generate_series(1,%(words)s) terms(k)
        CROSS JOIN LATERAL (SELECT k=1 OR (j=1 AND k<=4) candidate) picked
        CROSS JOIN (VALUES (false),(true)) band(recent)
        JOIN s21_days p ON true
        WHERE (NOT recent AND p.pacific_date=%(d)s::date-8-((k-1)%%22))
           OR (recent AND candidate AND j NOT IN (4,8) AND p.pacific_date=%(d)s)""",args).rowcount
    assert facts==n*(BATCH*WORDS+9)
    for rel in ("dm_ad_group_daily","dm_campaign_daily","dm_search_term_daily","ad_directory",
            "ad_target_day","term_membership","review_day","review_negative","dm_child_daily"):
        db.execute(sql.SQL("ANALYZE w5.{}").format(sql.Identifier(rel)))
    return facts


def _init(env,n):
    from m1_diag_check import _guard
    from m3_review_rollup import project
    assert __debug__ and n in (4,520)
    target=f"test_s21_{n}"
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
    families=env.families if n==4 else {f"Q{i:09}":[f"X{i:09}"] for i in range(n)}
    assert len(families)==n
    with psycopg.connect(make_conninfo(env.owner,dbname=target)) as db:
        assert db.info.dbname==target and db.info.host=="127.0.0.1" and db.info.port not in (5432,55471)
        seed._schema(db,env.accounts)
        for table in ("m3_review_access","m3_review_rollup"):
            db.execute(sample.sql_file(table))
        facts=_groups(db,n,families)
        start=monotonic()
        result=project(db,seed.RELEASE)
        duration=round((monotonic()-start)*1000,2)
        assert result["complete"] and result["groups"]==n*BATCH and result["checked_days"]==23
        assert db.execute("SELECT count(*) FROM w5.ad_negative_day").fetchone()==(0,)
        assert db.execute("SELECT count(*) FROM w5.review_negative WHERE complete").fetchone()==(n*BATCH,)
        assert db.execute("SELECT count(*) FROM w5.review_group WHERE cardinality(parents)>1").fetchone()==(n,)
        db.execute("ANALYZE w5.review_group")
        db.execute("ANALYZE w5.review_window")
        sessions=_identities(db,families)
    return make_conninfo(env.reader,dbname=target),families,facts,duration,sessions


def _identities(db,families):
    """Only synthetic local identities and sessions. No web service or supplier connection."""
    from w3_identity import role_scope
    from v6_auth import session_digest
    parents=sorted(families)
    actors=[]
    with patch.dict(os.environ,RUIYI_W5_ACTIVE="1"):
        for i in range(READERS):
            who="s21reader"+str(i)
            sid=secrets.token_hex(24)
            mode="ALL_PILOT" if i%10==0 else "CUSTOM_ASIN"
            db.execute("""INSERT INTO v6.sys_accounts(username,role,salt,password_hash)
                SELECT %s,'operator',uuid_send(gen_random_uuid()),sha256(uuid_send(gen_random_uuid()))""",(who,))
            db.execute("""INSERT INTO w3.sys_user(username,verifier)
                    SELECT %s,verifier FROM w3.sys_user WHERE username='operator'""",(who,))
            db.execute("""INSERT INTO w3.sys_user_scope(username,store_id,role_code,scope_mode)
                    VALUES (%s,%s,'operator',%s)""",(who,seed.STORE,mode))
            # One third of the limited readers converge on a shared hot parent.
            chosen=parents[0 if i%3==1 else (37*i)%len(parents)]
            if mode=="CUSTOM_ASIN":
                db.execute("INSERT INTO w3.sys_scope_item VALUES (%s,%s,%s)",(who,seed.STORE,chosen))
            db.execute("""INSERT INTO w3.sys_session(session_hash,username,store_id,auth_version,scope_name,expires_at)
                   VALUES (%s,%s,%s,1,'hosted',now()+interval '20 minutes')""",(session_digest(sid),who,seed.STORE))
            access=role_scope(db,who,"operator",1,sid)
            assert access and access.parents==set(parents if i%10==0 else [chosen])
            actors.append(access)
    return actors


def _validate(result,families,access):
    from v6_store import digest
    all_scope=access.unrestricted
    assert result["queue"]=="todo" and result["release_id"]==seed.RELEASE
    # Full: hot, mixed, ordinary, paused source. Limited: cross-group output
    # appears in place of the hidden mixed group; no signal may reveal the order.
    expected=4*len(access.parents)
    items=result["items"]
    if result["total"]!=expected or result["counts"]!={"todo":expected,"blocked":(3 if all_scope else 2)*len(access.parents)}:
        return "scope"
    ids=[x["group_key"] for x in items]
    if len(items)!=min(20,expected) or len(ids)!=len(set(ids)):
        return "duplicate"
    if len(items)>1 and not all(r["term_count"]==4 for r in items[:min(20,len(access.parents))]):
        return "ordering"
    positions=sorted(families)
    for row in items:
        idx=int(row["group_id"])-900000000
        i,j=divmod(idx,10)
        if not 1<=i<=len(positions) or positions[i-1] not in access.parents:
            return "scope"
        if (j==2 and not all_scope) or (j==5 and all_scope):
            return "scope"
        if j not in ((1,2,6,7) if all_scope else (1,5,6,7)):
            return "scope"
        if (row["campaign_id"]!=str(800000000+idx) or "terms" in row or "days" in row
                or row["group_key"]!=digest(f'SP/{row["campaign_id"]}/{row["group_id"]}')
                or row["term_count"]!=(4 if j==1 else 1)
                or row["spend"]!=Decimal(40 if j==1 else 8)
                or row["recent_spend"]!=Decimal(16 if j==1 else 2)
                or row["clicks"]!=(24 if j==1 else 6)):
            return "duplicate"
    return "ok"


def _postflight(env,n,sessions,read):
    from v6_store import digest
    user=sessions[1]
    hot=digest("SP/800000011/900000011")
    shared=digest("SP/800000012/900000012")
    data=read(user,hot)
    assert len(data["terms"])==4 and len(set(t["term"] for t in data["terms"]))==4
    for item in data["terms"]:
        assert len(item["days"])==30 and sum(p["spend"] for p in item["days"])==item["spend"]==10
        assert sum(p["clicks"] for p in item["days"])==item["clicks"]==6
        assert item["status"]=="negate"
    try:
        read(user,shared)
    except HTTPException as exc:
        assert exc.status_code==404
    else:
        raise AssertionError("shared detail visible")
    dsn=make_conninfo(env.owner,dbname=f"test_s21_{n}")
    with psycopg.connect(dsn) as db:
        assert db.info.host=="127.0.0.1" and db.info.dbname==f"test_s21_{n}"
        assert db.execute("""UPDATE w3.sys_user SET auth_version=auth_version+1
                              WHERE username=%s""",(user.principal.username,)).rowcount==1
    try:
        read(user,hot)
    except HTTPException as exc:
        assert exc.status_code==403
    else:
        raise AssertionError("revoked session admitted")
    return dict(hot_history_days=30,hot_terms=4,shared_denied=404,revoked_session_denied=403)


def _summary(rows):
    failed=Counter(error for error,_ in rows if error!="ok")
    times=sorted(t for _,t in rows)
    def point(p):
        return round(times[(len(times)*p+99)//100-1],2)
    return dict(requests=len(rows),completed=len(rows)-sum(failed.values()),failed=sum(failed.values()),
                timeouts=failed["timeout"],rejected=failed["refused"],scope_errors=failed["scope"],
                duplicates=failed["duplicate"],errors=dict(failed),median_ms=round(median(times),2),
                p50_ms=point(50),p95_ms=point(95),max_ms=point(100))


def run(env,n):
    import w5_runtime as runtime
    from m3_terms_review import admitted,page
    dsn,families,facts,projection_ms,sessions=_init(env,n)
    barrier=Barrier(READERS,timeout=30)
    @admitted
    def read(access,detail=None):
        with runtime.web() as db,localcontext() as ctx_money:
            ctx_money.prec=90
            assert db.info.host=="127.0.0.1" and db.info.dbname==f"test_s21_{n}"
            ctx=runtime.head(db,access,physical=True)
            runtime.confirm_current(db,access)
            return page(db,ctx,access,{"queue":"todo"},detail)

    def runner(i):
        access=sessions[i]
        try:
            barrier.wait()
        except BrokenBarrierError:
            return ("timeout",30000)
        start=monotonic()
        try:
            data=read(access)
            elapsed=(monotonic()-start)*1000
            return _validate(data,families,access),elapsed
        except (TimeoutError,PoolTimeout,psycopg.errors.QueryCanceled):
            code="timeout"
        except HTTPException as e:
            code="refused" if e.status_code==503 else "http"
        except Exception:
            code="worker"
        return code,(monotonic()-start)*1000

    with patch.dict(os.environ,RUIYI_W5_DSN=dsn):
        try:
            pool=runtime.pool("web")
            pool.timeout=3
            assert pool.max_size==6 and pool.timeout==3
            with ThreadPoolExecutor(max_workers=READERS) as workers:
                rows=list(workers.map(runner,range(READERS)))
            with runtime.web() as db:
                assert db.execute("SHOW statement_timeout").fetchone()==("15s",)
                assert db.execute("SHOW transaction_read_only").fetchone()==("on",)
            postflight=_postflight(env,n,sessions,read)
        finally:
            runtime.close()
    result=_summary(rows)
    details={key:_summary([r for i,r in enumerate(rows) if (i%10==0)==full])
             for key,full in (("all_scope",True),("restricted",False))}
    return dict(passed=result["completed"]==50 and result["p95_ms"]<=LIMIT,
          parents=n,children=sum(map(len,families.values())),campaigns=n*BATCH,distinct_group_terms=n*BATCH*WORDS,
          input_rows=facts,projection_ms=projection_ms,groups=n*BATCH,all_scope=5,restricted=45,
          concurrent_readers=READERS,groups_by_scope=details,hot_group_terms=4,mixed_groups=n,
          complete_empty_lists=n*BATCH,retired_positive_groups=n,connection_timeout_seconds=3,
          statement_timeout_seconds=15,postflight=postflight,**result)
