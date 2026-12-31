"""Exclusive scratch databases allow durable failure and lost-response tests."""
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from m1_diag_check import _guard
from seed import STORE
from x11_fixture import DAY,D1,D2,pins,worker,time_on,open_slot,legacy_row


def failures(env):
    from w4_rank_approval import approve
    from w4_rank_attempt import worker_lock
    from w4_rank_repair import execute,Held
    from test_s11_repair import answer
    tests={}
    for mode in ("truncated","wrong_rank","price","unpriced","lost"):
        name="test_s11_"+mode
        with psycopg.connect(env.owner,autocommit=True) as owner:
            _guard(owner,"postgres")
            owner.execute(sql.SQL("CREATE DATABASE {} TEMPLATE test_m1").format(sql.Identifier(name)))
        with pins(env),psycopg.connect(make_conninfo(env.owner,dbname=name),autocommit=True) as db, \
                psycopg.connect(make_conninfo(env.app,dbname=name),autocommit=True,
                                application_name="ruiyi-ads-history") as app:
            for c in (db,app):
                assert c.info.dbname==name and c.info.host=="127.0.0.1" and c.info.port not in (5432,55471)
            assert approve(db,"verify")=="approved"
            fired=[]
            class Response:
                def ranks(self,asin,words,day):
                    fired.append(day)
                    if mode=="lost":
                        raise KeyboardInterrupt("simulated exit after send")
                    doc=answer(asin,words,day)
                    if mode=="wrong_rank":
                        doc["data"]["list"][0]["ranks"][0]["pageRank"]=21
                    if mode=="truncated":
                        doc["data"]["total"]+=1
                    if mode=="price":
                        doc["cost_credits"]=2
                    if mode=="unpriced":
                        doc["cost_credits"]=None
                    return doc
            def run(hour):
                when=time_on(D2+DAY,hour)
                t=open_slot(app,when)
                with worker_lock(app) as held:
                    assert held
                    return execute(app,Response(),t,D2,env.watch,120,lambda:when)
            try:
                status=run(8)
                assert status==("pricing_changed" if mode=="price" else "source_error")
            except KeyboardInterrupt as e:
                if mode!="lost" or str(e)!="simulated exit after send":
                    raise
            for fn in (lambda:run(12),lambda:approve(db,"expand")):
                try:
                    fn()
                except Held:
                    pass
                else:
                    raise AssertionError("failure did not lock receipt")
            assert fired==[D1]
            assert db.execute("""SELECT count(*) FROM w4.xiyou_rank_attempt WHERE lane='repair'""").fetchone()==(2,)
            assert db.execute("""SELECT count(*) FROM w4.xiyou_rank_repair_gate""").fetchone()==(1,)
            assert db.execute("""SELECT count(*) FROM w4.xiyou_keyword_rank_cache
                   WHERE report_day=%s AND status='ranked'""",(D1,)).fetchone()==(0,)
            tests[mode]=dict(requests=len(fired),second_stage=False,repeated_calls=0)
    return dict(passed=True,cases=tests)


def rolling(env):
    from w4_rank_attempt import worker_lock,reserve_daily
    import w4_cache_job as job
    import w4_rank_window as window
    import w8_rank_backfill as fill
    from test_s11_repair import answer
    day=D1-10*DAY
    child=env.target_child
    word="synthetic rolling"
    watch={child:[word]}
    calls=[]
    class Daily:
        def ranks(self,asin,words,d):
            assert (asin,words,d)==(child,[word],day)
            calls.append(d)
            obj=answer(asin,words,d)
            if len(calls)==1:
                obj["data"]["list"][0]["ranks"]=[]
            return obj

    with worker(env) as app,psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        # The two older report days already have good evidence.
        for sample in (day-2*DAY,day-DAY):
            legacy_row(db,child,word,sample,time_on(sample+DAY,0),"ranked",(8,None,1,8,None,None))
        with worker_lock(app) as held:
            assert held
            for hour in (0,12):
                instant=time_on(day+DAY,hour)
                t=open_slot(app,instant)
                with patch.object(job,"datetime") as clock:
                    clock.now.return_value=instant
                    assert job.collect(app,Daily(),t,day,watch,[],1)=="budget_or_slot_end"
                assert not reserve_daily(app,t,45,child,[word],day-DAY)
            later=open_slot(app,time_on(day+DAY,16))
            with app.transaction():
                assert window.plan(app,watch,day,later)==([],{})
            assert not reserve_daily(app,later,6,child,[word],day)
            # A cache PK conflict must never create half of a batch.
            assert reserve_daily(app,later,7,child,["reserved"],day)
            assert not reserve_daily(app,later,8,child,["fresh","reserved"],day-DAY)
            new_slot=open_slot(app,time_on(day+DAY,20))
            assert not reserve_daily(app,new_slot,20,child,["reserved"],day)
            with app.transaction():
                fill.bind_child(app,child)
                assert app.execute("""SELECT count(*) FROM w4.xiyou_rank_attempt WHERE keyword='fresh'""").fetchone()==(0,)
            # One known failure and a negative response consume both attempts.
            for i,h in enumerate((0,12)):
                when=time_on(day+2*DAY,h)
                stamp=open_slot(app,when)
                assert reserve_daily(app,stamp,3,child,["limited"],day+DAY)
                if i==0:
                    job.write(app,when,3,["limited"],asin=child,day=day+DAY,failed_cost=1)
                else:
                    doc=answer(child,["limited"],day+DAY)
                    doc["data"]["list"][0]["ranks"][0]["position"]="unsupported"
                    doc["data"]["list"][0]["ranks"][1]["position"]="unsupported"
                    job.write(app,when,3,["limited"],asin=child,day=day+DAY,payload=doc)
            assert not reserve_daily(app,open_slot(app,time_on(day+2*DAY,16)),3,child,["limited"],day+DAY)
            # A single unknown-cost attempt stays on hold.
            assert reserve_daily(app,stamp,4,child,["unknown"],day+DAY)
            job.write(app,when,4,["unknown"],asin=child,day=day+DAY,failed_cost=None)
            assert not reserve_daily(app,open_slot(app,time_on(day+2*DAY,20)),8,child,["unknown"],day+DAY)
            rows=db.execute("""SELECT status FROM w4.xiyou_keyword_rank_cache WHERE keyword=%s
                         AND report_day=%s ORDER BY slot""",(word,day)).fetchall()
            assert rows==[("unobserved",),("ranked",)] and len(calls)==2
            assert db.execute("""SELECT status FROM w4.xiyou_keyword_rank_cache WHERE keyword='limited'
                              ORDER BY slot""").fetchall()==[("failed",),("unobserved",)]
    return dict(passed=True,statuses=[v[0] for v in rows],attempts=2,unknown_hold=True,
                collision_rejected=True,partial_rows=0,third_request=False,registered_trends=0)
