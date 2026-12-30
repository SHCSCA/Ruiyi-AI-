"""Synthetic W19 storage and ledger reads on the two purpose-built loopback scale fixtures."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic

import psycopg
from psycopg.conninfo import make_conninfo

from sample import sql_file, STORE


TABLES = ("notify_channel","notify_route","notify_job","notify_event","notify_day","notify_brief")
READERS = 50
MIB = 1024**2


def _guard(db, name, role):
    assert db.info.host in ("127.0.0.1","::1","localhost") and db.info.port not in (5432,55471)
    assert db.execute("""SELECT current_database(),session_user,current_user,
                  current_setting('server_version_num')::integer/10000,
                  inet_server_addr() IN ('127.0.0.1','::1'),inet_client_addr() IN ('127.0.0.1','::1')"""
                     ).fetchone() == (name,role,role,18,True,True)


def _size(db):
    rows=db.execute("""SELECT relname,pg_total_relation_size(oid),relrowsecurity AND relforcerowsecurity
       FROM pg_class WHERE relnamespace='alerting'::regnamespace AND relkind='r' AND left(relname,7)='notify_'"""
                    ).fetchall()
    assert len(rows)==6 and all(rls for _,_,rls in rows)
    sizes={name:size for name,size,_ in rows}
    assert set(sizes)==set(TABLES)
    return sizes


def _events(db, status):
    return db.execute("""INSERT INTO alerting.notify_event(store_id,job_id,status,reason,attempt,at,receipt_hash)
         SELECT store_id,id,status,reason,attempt,updated_at,
           CASE WHEN status='accepted' THEN encode(sha256(convert_to(id::text,'UTF8')),'hex') END
         FROM alerting.notify_job WHERE status=ANY(%s::text[])""",(status,)).rowcount


def _populate(db, n, users, days):
    """Store actual state transitions. No sender, delivery addresses or network transport."""
    params={"n":n, "users":users, "days":days}
    # Each route has an independent target and a non-overlapping subset of the seeded pilot.
    routes=db.execute("""INSERT INTO alerting.notify_route (epoch,target,kind,actors,label,parents,enabled)
      SELECT 1,encode(sha256(convert_to('fixture-'||i,'UTF8')),'hex'),'TEAM_DM',
             ARRAY['fixture-'||i],'fixture '||i,array_agg('Q'||lpad(p::text,9,'0') ORDER BY p),true
        FROM (SELECT p,(p*%(users)s/%(n)s) AS i FROM generate_series(0,%(n)s-1) AS g(p)) a
        GROUP BY i""",params).rowcount
    assert routes==users
    assert db.execute("""SELECT count(DISTINCT p),count(*) FROM alerting.notify_route
                         CROSS JOIN LATERAL unnest(parents) p""").fetchone()==(n,n)
    # Model three P0 episodes per target/day: two at night, one in the daytime.
    # Pick products from actual M1 fixture rows, never from a real roster or source.
    rows=db.execute("""WITH candidates AS (
          SELECT r.target,i.public_id,i.series_key,row_number() OVER (PARTITION BY r.target ORDER BY i.public_id) AS pos
          FROM alerting.notify_route r JOIN alerting.incident i ON i.store_id=r.store_id AND i.parents<@r.parents
          WHERE i.admitted AND i.severity='P0' AND i.verdict='hit' AND i.workflow='pending'
        ), moments AS (
          SELECT c.*,current_date-d AS bj,2*d+1 AS rev,
            ((current_date-d+CASE pos WHEN 1 THEN time '01:00' WHEN 2 THEN time '03:00' ELSE time '10:00' END)
             AT TIME ZONE 'Asia/Shanghai') born
          FROM candidates c CROSS JOIN generate_series(1,%(days)s) AS g(d) WHERE c.pos<=3
        ), jobs AS (
          SELECT m.*,CASE WHEN pos=3 THEN born+interval '10 seconds'
                          ELSE (bj+time '08:00') AT TIME ZONE 'Asia/Shanghai' END AS due FROM moments m)
        INSERT INTO alerting.notify_job(epoch,target,kind,public_id,first_rev,series,dedupe,
                status,reason,created_at,next_at,expires_at,updated_at,business_day)
        SELECT 1,target,'p0',public_id,rev,series_key,public_id||'/'||rev,
               CASE WHEN pos=3 THEN 'queued' ELSE 'deferred' END,
               CASE WHEN pos=3 THEN 'buffer' ELSE 'quiet' END,
               born,due,due+interval '30 minutes',born,bj FROM jobs""",params).rowcount
    slots = users*days
    assert rows==3*slots
    total=db.execute("""WITH work AS (
         SELECT r.target,current_date-g.d AS bj,s.kind,
             ((current_date-g.d+s.at_time) AT TIME ZONE 'Asia/Shanghai') created
         FROM alerting.notify_route AS r CROSS JOIN generate_series(1,%s) AS g(d)
           CROSS JOIN (VALUES ('digest', time '08:00'), ('brief', time '08:30')) s(kind,at_time))
       INSERT INTO alerting.notify_job(epoch,target,kind,dedupe,status,created_at,next_at,
                                        expires_at,reason,updated_at,business_day)
         SELECT 1,target,kind,bj::text,'queued',created,created,created+interval '30 minutes',
                CASE WHEN kind='brief' THEN 'planned' ELSE 'queued' END,created,bj FROM work""",(days,)).rowcount
    assert total==2*slots and _events(db,["queued","deferred"])==5*slots
    done=db.execute("""UPDATE alerting.notify_job j SET status='bundled',reason='merged',
           parent_job_id=p.id,updated_at=p.created_at FROM alerting.notify_job p
          WHERE p.kind='digest' AND p.business_day=j.business_day AND p.target=j.target
            AND j.epoch=p.epoch AND j.store_id=p.store_id AND j.status='deferred'""").rowcount
    assert done==2*slots and _events(db,["bundled"])==2*slots
    db.execute("""UPDATE alerting.notify_job SET status='leased',reason='lease',lease=gen_random_uuid(),
                    updated_at=next_at,leased_until=next_at+interval '30 seconds' WHERE status='queued'""")
    assert _events(db,["leased"])==3*slots
    db.execute("""UPDATE alerting.notify_job SET status='dispatching',reason='request',attempt=1,
                  updated_at=next_at+interval '1 second' WHERE status='leased'""")
    assert _events(db,["dispatching"])==3*slots
    db.execute("""INSERT INTO alerting.notify_day(target,bj_day,used)
                  SELECT target,business_day,count(*) FROM alerting.notify_job
                   WHERE status='dispatching' GROUP BY target,business_day""")
    db.execute("""UPDATE alerting.notify_job SET status='accepted',reason='accepted',lease=NULL,
                   leased_until=NULL,updated_at=next_at+interval '2 seconds' WHERE status='dispatching'""")
    assert _events(db,["accepted"])==3*slots
    db.execute("""INSERT INTO alerting.notify_brief(target,bj_day,epoch,status,job_id,summary_hash,updated_at)
           SELECT target,business_day,epoch,status,id,encode(sha256(convert_to('summary-'||id::text,'UTF8')),'hex'),
                  updated_at FROM alerting.notify_job WHERE kind='brief'""")
    counts=db.execute("""SELECT (SELECT count(*) FROM alerting.notify_job),
                     (SELECT count(*) FROM alerting.notify_event),(SELECT count(*) FROM alerting.notify_brief),
                     (SELECT count(*) FROM alerting.notify_day WHERE used=3)""").fetchone()
    assert counts==(5*slots,16*slots,slots,slots)
    return counts


def _load_reads(dsn, name, users):
    from m1_db import set_local
    wait=Barrier(READERS,timeout=45)
    # The scale DB contains no actual login/account tables. Test the six RLS policies directly.
    visibility="SELECT " + ",".join("EXISTS(SELECT FROM alerting."+t+")" for t in TABLES)

    def read(i):
        with psycopg.connect(dsn,autocommit=True,connect_timeout=10) as db:
            _guard(db,name,"ruiyi_web_reader")
            assert db.execute("SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles WHERE rolname=current_user"
                             ).fetchone()==(True,)
            elapsed=None
            for stage,authorized in enumerate((True,False,i%2==0)):
                with db.transaction():
                    db.execute("SET TRANSACTION READ ONLY")
                    actor="fixture-"+str(i)
                    options=dict(store=STORE,admin=1,role="admin",actor=actor)
                    if not authorized:
                        options.update(({"admin":0},{"role":"operator"},{"store":"OUTSIDE"},{"actor":""})[i%4])
                    set_local(db,**options)
                    wait.wait()
                    then=monotonic()
                    visible=db.execute(visibility).fetchone()
                    page=db.execute("""SELECT j.id,j.status,j.kind,r.label FROM alerting.notify_job j
                       JOIN alerting.notify_route r USING(store_id,epoch,target)
                       WHERE j.store_id=%s ORDER BY j.created_at DESC,j.id DESC LIMIT 20""",(STORE,)).fetchall()
                    if stage==0:
                        elapsed=(monotonic()-then)*1000
                    assert visible==(authorized,)*6
                    assert len(page)==(20 if authorized else 0)
                    if authorized:
                        assert db.execute("SELECT count(*) FROM alerting.notify_route").fetchone()==(users,)
            # Local context must not outlive the request on a reused connection.
            assert not any(db.execute(visibility).fetchone())
            return elapsed

    with ThreadPoolExecutor(max_workers=READERS) as pool:
        elapsed=sorted(pool.map(read,range(READERS)))
    return dict(notify_readers=READERS,notify_admin_reads=75,notify_denied_reads=75,
                notify_reset_checks=READERS,notify_acl_errors=0,notify_p50_ms=round(elapsed[24],2),
                notify_p95_ms=round(elapsed[47],2),notify_max_ms=round(elapsed[-1],2))


def measure(env,n):
    if not __debug__ or n not in (4,520):
        raise RuntimeError("isolated scale fixture required")
    name="test_m1_scale_"+str(n)
    if not str(n).isdigit():
        raise RuntimeError("invalid scale fixture")
    users,days=(4,30) if n==4 else (50,7)
    owner=make_conninfo(env.owner,dbname=name)
    reader=make_conninfo(env.reader,dbname=name)
    started=monotonic()
    with psycopg.connect(owner) as db:
        _guard(db,name,"postgres")
        assert db.execute("""SELECT count(*),count(DISTINCT parents) FROM alerting.incident"""
                         ).fetchone()==(69*n//4,n)
        db.execute(sql_file("m2_notify"))
        empty=sum(_size(db).values())
        jobs,events,briefs,quotas=_populate(db,n,users,days)
        db.execute("ANALYZE alerting.notify_job")
        db.execute("ANALYZE alerting.notify_event")
        sizes=_size(db)
        used=sum(sizes.values())
        assert used<16*MIB, "notification_subbudget_exceeded"
    return dict(notify_bytes=used,notify_initial_bytes=empty,notify_table_bytes=sizes,
                notify_jobs=jobs,notify_events=events,notify_briefs=briefs,notify_days=days,
                notify_recipients=users,notify_quotas=quotas,notify_digests=briefs,
                notify_bundled=briefs*2,notify_dispatches=briefs*3,notify_load_seconds=round(monotonic()-started,3),
                notify_mib=round(used/MIB,3),notify_estimated_year_growth_mib=round((used-empty)*365/days/MIB,2),
                notify_soft_warning=used>=12*MIB,notify_pause_threshold=used>=14*MIB,
                **_load_reads(reader,name,users))
