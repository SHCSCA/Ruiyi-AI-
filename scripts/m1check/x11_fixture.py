"""Synthetic W20 failures and the exact two-day, seven-combination corrective contract."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

import psycopg

from cluster import PILOT
from m1_diag_check import _guard
import s1_fixture
import s1_integrity
from sample import sql_file
from seed import STORE

DAY=timedelta(days=1)
D1=datetime(2026,12,28).date()
D2=D1+DAY
UTC=timezone.utc
PT=ZoneInfo("America/Los_Angeles")
WORD="centerset bathroom faucet"
OTHER="waterfall bathroom faucet"


def time_on(day,hour):
    return datetime(day.year,day.month,day.day,hour,41,tzinfo=PT).astimezone(UTC)


@contextmanager
def worker(env):
    with psycopg.connect(env.app,autocommit=True,application_name="ruiyi-ads-history") as db:
        _guard(db,"ruiyi_pc_app")
        yield db


def open_slot(db,when):
    import w4_cache_job as job
    stamp=job.slot(when)
    db.execute("""INSERT INTO w4.xiyou_run(store_id,marketplace,slot)
            VALUES (%s,'US',%s) ON CONFLICT DO NOTHING""",(STORE,stamp))
    return stamp


def legacy_row(db,child,word,day,when,state,numbers=(None,)*6,ordinal=0):
    from w8_rank_backfill import cost_row,INSERT_CACHE
    stamp=open_slot(db,when)
    db.execute(INSERT_CACHE,(STORE,stamp,child,word,day,state,*numbers[:2],when,*numbers[2:]))
    cost_row(db,stamp,ordinal,1,0,state!="failed")


def prepare(env):
    import v6_focus as focus
    assert focus.PAIRS is focus._EXAMPLE
    families=list(sorted(env.families))
    children=[env.families[families[0]][i] for i in range(3)]+[env.families[p][0] for p in families[1:]]
    env.watch=dict(zip(children,([WORD,OTHER],["brass bathroom faucet"],["gold basin faucet"],
             ["rain shower system"],["black shower head"],["waterfall faucet"]),strict=True))
    env.parent=families[0]
    env.target_child=children[0]
    env.target_word=WORD
    s1_fixture.prepare(env)
    s1_integrity.install(env)
    env.day=D2
    env.today=D2+DAY
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        with db.transaction():
            assert db.execute("SELECT last_day,closed_through FROM w5.publish_manifest WHERE head").fetchone()==(
                env.today,env.day)
            db.execute("""CREATE TABLE IF NOT EXISTS v6.sys_term_seed(store_id text,sid bigint,sources jsonb);
               CREATE TABLE IF NOT EXISTS v6.dwd_rank_observation(store_id text,marketplace text,child_asin text,
               keyword text,snapshot_date date,rank_type text,total_rank int,observed_at timestamptz,legacy_batch text);
               GRANT SELECT ON v6.dim_asin_profiles TO ruiyi_pc_app""")
            for child,words in env.watch.items():
                db.execute("""INSERT INTO v6.dim_asin_profiles VALUES (%s,%s,'NORMAL',35,8,%s,1)
                          ON CONFLICT(store_id,child_asin) DO UPDATE SET rank_keywords=excluded.rank_keywords""",
                          (STORE,child,words))
            for child,words in env.watch.items():
                for term in words:
                    for day,hour,status in ((D1,0,"unobserved"),(D2,0,"unobserved"),
                                   (D2,4,"unobserved" if child==children[-1] else "unranked")):
                        when=time_on(day+DAY,hour)
                        stamp=open_slot(db,when)
                        db.execute("""INSERT INTO w4.xiyou_keyword_rank_cache
                         (store_id,marketplace,slot,child_asin,keyword,report_day,status,observed_at)
                         VALUES (%s,'US',%s,%s,%s,%s,%s,%s)""",(STORE,stamp,child,term,day,status,when))
            from w8_rank_backfill import cost_row
            for day,hour in ((D1,0),(D2,0),(D2,4)):
                for i,words in enumerate(env.watch.values()):
                    cost_row(db,open_slot(db,time_on(day+DAY,hour)),i,len(words),int(hour==4 and i!=5),True)
            for gap,state in ((2,"unobserved"),(3,"failed"),(5,"ranked")):
                values=(8,None,1,8,None,None) if state=="ranked" else (None,)*6
                legacy_row(db,children[0],WORD,D2-gap*DAY,time_on(D2-(gap-1)*DAY,0),state,values)
            # M1 positive control. Only genuine next-day records are allowed into the comparison.
            control="rank baseline"
            for n in (8,7):
                values=(8,None,1,8,None,None) if n==8 else (55,None,2,7,None,None)
                legacy_row(db,children[-1],control,D2-n*DAY,time_on(D2-(n-1)*DAY,0),"ranked",values)
            env.control=(children[-1],control)
    return dict(passed=True,parents=len(families),children=len(focus.CHILDREN),
               monitored=len(env.watch),pairs=sum(map(len,env.watch.values())),closed=str(env.day))


def migrate(env):
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        with db.transaction():
            for _ in range(2):
                for script in ("w4_rank_attempt","w5_rank_query"):
                    db.execute(sql_file(script))
            scope=db.execute("""SELECT relname,relrowsecurity,relforcerowsecurity,
                    has_table_privilege('ruiyi_pc_app',oid,'UPDATE,DELETE,TRUNCATE'),
                    has_table_privilege('ruiyi_web_reader',oid,'INSERT,UPDATE,DELETE,TRUNCATE')
                 FROM pg_class WHERE oid IN ('w4.xiyou_rank_attempt'::regclass,
                   'w4.xiyou_rank_repair_gate'::regclass,'w5.keyword_rank_query'::regclass)""").fetchall()
            assert len(scope)==3 and all(x[1:]==(True,True,False,False) for x in scope)
            assert db.execute("SELECT count(*) FROM w4.xiyou_rank_repair_gate").fetchone()==(0,)
            assert db.execute("""SELECT has_table_privilege('ruiyi_pc_app',
                     'w4.xiyou_rank_repair_gate','INSERT')""").fetchone()==(False,)
    return dict(passed=True,ddl_runs=2,forced_rls=3,worker_can_approve=False,default_gates=0)


@contextmanager
def pins(env):
    import w4_rank_repair as r
    from v6_focus import PAIRS,_EXAMPLE
    assert PAIRS is _EXAMPLE
    roster={c:p for p,children in env.families.items() for c in children}
    cohort=sorted((roster[c],c,word) for c,words in env.watch.items() for word in words)
    with patch.object(r,"SCOPE_PIN",r.fingerprint(cohort)),patch.object(
               r,"TARGET_PIN",r.fingerprint([env.target_child,WORD])):
        # Use the exact synthetic digest in both the installer and reader.
        with patch("w4_rank_approval.SCOPE_PIN",r.SCOPE_PIN):
            yield


class Synthetic:
    """No source object is constructed. Each synthetic call returns a fixed one-point receipt."""
    def __init__(self):
        self.calls=[]

    def ranks(self,asin,words,day):
        assert not any((asin,day)==x[:2] for x in self.calls)
        self.calls.append((asin,day,tuple(words)))
        from test_s11_repair import answer
        return answer(asin,words,day)


def repair(env):
    from w4_rank_approval import approve
    from w4_rank_attempt import worker_lock
    import w4_rank_repair as r
    def invoke(h):
        when=time_on(D2+DAY,h)
        t=open_slot(app,when)
        with worker_lock(app) as held:
            assert held
            return r.execute(app,fake,t,D2,env.watch,120,lambda:when)
    with pins(env),worker(env) as app,psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        fake=Synthetic()
        assert invoke(8)=="complete" and not fake.calls
        try:
            approve(db,"expand")
        except r.Held:
            pass
        else:
            raise AssertionError("second stage armed prematurely")
        assert approve(db,"verify")=="approved"
        assert invoke(8)=="complete" and len(fake.calls)==1
        assert invoke(8)=="complete" and len(fake.calls)==1
        try:
            approve(db,"expand")
        except r.Held:
            pass
        else:
            raise AssertionError("partially completed primary")
        assert invoke(12)=="complete" and len(fake.calls)==2
        assert all(a==env.target_child and w==(WORD,OTHER) for a,d,w in fake.calls)
        assert approve(db,"verify")=="already_approved"
        assert approve(db,"expand")=="approved"
        assert invoke(16)=="complete" and len(fake.calls)==7
        assert invoke(20)=="complete" and len(fake.calls)==12
        assert invoke(20)=="complete" and len(fake.calls)==12
        assert approve(db,"expand")=="already_approved"
        assert {(a,d) for a,d,_ in fake.calls}=={(a,d) for a in env.watch for d in (D1,D2)}
        receipts=db.execute("""SELECT r.slot,r.ordinal,c.credits,count(*) FROM w4.xiyou_rank_attempt r
          JOIN w4.xiyou_cost c USING(store_id,marketplace,slot,ordinal)
          WHERE r.lane='repair' AND c.operation='rank' AND c.result='ok'
          GROUP BY 1,2,3 ORDER BY 1,2""").fetchall()
        assert len(receipts)==12 and sum(v for _,_,v,_ in receipts)==12
        assert sum(n for _,_,_,n in receipts)==14
        assert db.execute("""SELECT count(*) FROM w4.xiyou_keyword_rank_cache
                    WHERE report_day IN (%s,%s) AND status='ranked'""",(D1,D2)).fetchone()==(14,)
        with worker_lock(app) as locked,worker_lock(db) as competing:
            assert locked and not competing
    return dict(passed=True,stage1=2,stage2=10,attempt_rows=14,simulated_credits=12,
                replay_extra_calls=0,slots=4,concurrency_guard=True,real_api_calls=0)
