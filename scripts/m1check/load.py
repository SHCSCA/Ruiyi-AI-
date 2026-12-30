"""Bounded, generated M1 inputs. No production scope lookup, no network clients."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic
import psycopg
from psycopg.conninfo import make_conninfo
from psycopg import sql
from sample import sql_file,STORE


def size(db):
    return db.execute("""SELECT sum(pg_total_relation_size(c.oid))::bigint FROM pg_class c
                   JOIN pg_namespace n ON n.oid=c.relnamespace
                   WHERE n.nspname='alerting' AND relkind='r'""").fetchone()[0]


def measure(env,n):
    from m1_db import set_local
    from m1_read import stats
    assert n in (4,520)
    name="test_m1_scale_"+str(n)
    with psycopg.connect(env.owner,autocommit=True) as db:
        assert db.info.dbname=="test_m1" and db.info.host=="127.0.0.1" and db.info.port not in (5432,55471)
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    owner=make_conninfo(env.owner,dbname=name)
    reader=make_conninfo(env.reader,dbname=name)
    count=69*n//4
    templates=2 if n==4 else 300
    days=365 if n==4 else 7
    params=dict(n=n,count=count,t=templates,days=days)
    parents=["Q"+str(i).zfill(9) for i in range(n)]
    start=monotonic()
    with psycopg.connect(owner) as db:
        db.execute(sql_file("m1_alerting"))
        base=size(db)
        db.execute("""INSERT INTO alerting.plan_revision(plan_key,revision,name,field,start_date,actor)
            SELECT 'p'||i,1,'计划 '||i,'budget',current_date,'test'
            FROM generate_series(1,%(t)s) AS g(i)""",params)
        db.execute("""INSERT INTO alerting.plan_interval(plan_key,revision,ordinal,mask,start_min,end_min,action,value)
            SELECT 'p'||i,1,0,127,360,600,'fixed',25 FROM generate_series(1,%(t)s) AS g(i)""",params)
        db.execute("""INSERT INTO alerting.plan_binding(plan_key,revision,campaign_id,parents,observed_day,proof,binding)
            SELECT 'p'||(1+i %% %(t)s),1,i::text,ARRAY['Q'||lpad((i%%%(n)s)::text,9,'0')],current_date,
            md5('test'||i),jsonb_build_object('baseline',20,'campaign_id',i::text)
            FROM generate_series(1,%(count)s) g(i)""",params)
        db.execute("""INSERT INTO alerting.incident(public_id,subject,series_key,admitted,category,parents,
                   verdict,severity,business_day,updated_at,body)
            SELECT md5('sample'||i),md5('series'||i),md5('object'||i),true,'budget',
               ARRAY['Q'||lpad((i%%%(n)s)::text,9,'0')],'hit',CASE WHEN i%%5=0 THEN 'P0' ELSE 'P1' END,
               current_date,clock_timestamp(),jsonb_build_object('scene',jsonb_build_object('campaign_id',i::text),
                  'object','活动 '||i,'title','花费已达到日预算','standard','20 美元','actual','21 美元')
            FROM generate_series(1,%(count)s) g(i)""",params)
        db.execute("""INSERT INTO alerting.incident_event(public_id,revision,parents,category,day,created_at,action,data)
             SELECT public_id,revision,parents,category,business_day,updated_at,verdict,body FROM alerting.incident""")
        prior=size(db)
        checks=db.execute("""INSERT INTO alerting.plan_check(plan_key,revision,campaign_id,at_utc,field,
              verdict,reason,proofs,parents)
            SELECT plan_key,1,campaign_id,(current_date-d+time '06:00' + j*interval '4 hours')
                     AT TIME ZONE 'America/Los_Angeles','budget','normal','预算已按计划调整',
                 ARRAY[repeat(md5(campaign_id||d),2),repeat(md5('proof'||j),2)],parents
            FROM alerting.plan_binding CROSS JOIN generate_series(0,%(days)s-1) AS t(d)
            CROSS JOIN generate_series(0,1) AS x(j)""",params).rowcount
        assert checks==days*count*2
        used=size(db)
        assert used<256*2**20
        db.execute("ANALYZE alerting.incident")
    prepared=round(monotonic()-start,3)
    wait=Barrier(50,timeout=35)
    def read(i):
        with psycopg.connect(reader) as db:
            owned=parents if i%10==0 else [parents[i%n]]
            set_local(db,store=STORE,actor="user"+str(i),parents=",".join(owned),categories="budget")
            wait.wait()
            start=monotonic()
            result,_=stats(db,"store_id=%s AND admitted",[STORE])
            expected=count if len(owned)==n else count//n + int(1<=i%n<=count%n)
            assert result["pending"]==expected
            page=db.execute("""SELECT parents FROM alerting.incident WHERE store_id=%s AND admitted
                 ORDER BY severity,updated_at DESC,public_id LIMIT 20""",(STORE,)).fetchall()
            assert all(set(p[0])<=set(owned) for p in page)
            return (monotonic()-start)*1000
    with ThreadPoolExecutor(max_workers=50) as workers:
        elapsed=sorted(workers.map(read,range(50)))
    return dict(parents=n,templates=templates,campaigns=count,days=days,checks=checks,
         schema_initial_bytes=base,check_bytes=used-prior,schema_final_bytes=used,load_seconds=prepared,
         concurrent_readers=50,read_p50_ms=round(elapsed[24],2),read_p95_ms=round(elapsed[47],2),
         read_max_ms=round(elapsed[-1],2),scope_errors=0,
         measured_MiB=round(used/1048576,2),check_only_annualized_MiB=round((used-prior)*365/days/1048576,2))
