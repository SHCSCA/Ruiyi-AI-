"""Isolated SQL authorization probe. Only the three narrow functions are called as sender."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from time import monotonic
import os
import secrets

import psycopg
from psycopg.conninfo import conninfo_to_dict


STORE="GOTONOVO-US"
WORKERS=50
CATEGORIES={"budget","efficiency","impression","schedule","term","rank"}


def _guard(db):
    if not __debug__ or db.info.host!="127.0.0.1" or db.info.port in (5432,55471):
        raise RuntimeError("loopback fixture only")
    identity=db.execute("""SELECT current_database(),session_user,current_user,
                current_setting('server_version_num')::int/10000,inet_server_addr()='127.0.0.1',
                inet_client_addr()='127.0.0.1',current_setting('port')::int NOT IN (5432,55471)""").fetchone()
    if identity!=("test_m1","postgres","postgres",18,True,True,True):
        raise RuntimeError("wrong routing fixture")


def _seed(db,env):
    from w3_identity import encode
    from sample import signature
    import v6_focus as focus

    assert focus.PAIRS is focus._EXAMPLE and len(env.families)==4
    assert set(env.families)==set(focus.PARENTS)
    assert sum(map(len,env.families.values()))==28
    assert signature(db)==env.baseline and env.baseline[2]==14
    assert db.execute("""SELECT count(*) FROM alerting.role_capability WHERE store_id=%s
           AND role_code='operator' AND capability='alerts:read' AND enabled""",(STORE,)).fetchone()==(1,)
    assert db.execute("""SELECT count(*) FROM w3.sys_role_permission WHERE role_code='operator'
           AND permission IN ('matrix:read','ads:read','terms:read')""").fetchone()==(3,)
    categories=dict(db.execute("""SELECT parent_asin,category FROM v6.dim_parent_categories
                                WHERE store_id=%s""",(STORE,)))
    a,b,c,d=sorted(env.families)
    assert [categories[p] for p in (a,b,c,d)]==["faucet","shower","tub","faucet"]
    fixtures=[
        ("CUSTOM_ASIN",[a]),("CATEGORY",["faucet"]),
        ("CUSTOM_ASIN",[a,b]),("CATEGORY",["shower"]),
        ("CUSTOM_ASIN",[c]),("CATEGORY",["faucet","shower"]),
        ("CUSTOM_ASIN",[a,d]),("CATEGORY",["tub"]),
        ("CUSTOM_ASIN",[b,c]),("CATEGORY",["shower","tub"]),
    ]
    users=["m2_fixture_%02d"%i for i in range(WORKERS)]
    rules={u:fixtures[i%len(fixtures)] for i,u in enumerate(users)}
    allowed={u:set(keys) if mode=="CUSTOM_ASIN" else {p for p in (a,b,c,d) if categories[p] in keys}
             for u,(mode,keys) in rules.items()}
    # Insert only; a collision with any prior identity aborts the transaction.
    verifier=encode(secrets.token_urlsafe(42))
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO v6.sys_accounts(username,role,active,salt,password_hash)
                   VALUES (%s,'operator',true,%s,%s)""",
                   [(u,secrets.token_bytes(16),secrets.token_bytes(32)) for u in users])
        cur.executemany("INSERT INTO w3.sys_user(username,verifier) VALUES (%s,%s)",
                        [(u,verifier) for u in users])
        cur.executemany("""INSERT INTO w3.sys_user_scope(username,store_id,role_code,scope_mode)
                           VALUES(%s,%s,'operator',%s)""",[(u,STORE,m) for u,(m,_) in rules.items()])
        cur.executemany("""INSERT INTO w3.sys_scope_item(username,store_id,scope_key) VALUES(%s,%s,%s)""",
                        [(u,STORE,key) for u,(_,keys) in rules.items() for key in keys])
    assert signature(db)==env.baseline
    return users,allowed


def _cases(db,fixture,env,enabled):
    from m2_common import now
    a,b,c,d=sorted(env.families)
    # Existing and exact-switch-time P0s count in summaries but never in instant reminders.
    old=fixture.incident(db,[a],enabled-timedelta(seconds=1))
    edge=fixture.incident(db,[a],enabled)
    stamp=max(now(db),enabled+timedelta(microseconds=1))
    examples={fixture.incident(db,list(parents),stamp):set(parents) for parents in
              ((a,),(b,),(c,),(d,),(a,d),(a,b),(b,c))}
    fixture.incident(db,[b],stamp,level="P1",category="efficiency",rule="acos")
    fixture.incident(db,[a],stamp,level="OPP",category="term",rule="growth")
    fixture.incident(db,[a,d],stamp,level="P1",category="rank",rule="rank_feed",verdict="waiting")
    facts=db.execute("""SELECT public_id,parents,category,admitted,verdict,workflow,severity
                        FROM alerting.incident WHERE store_id=%s""",(STORE,)).fetchall()
    return old,edge,examples,facts


def _scope(db):
    db.execute("SET LOCAL ROLE ruiyi_alert_sender")
    db.execute("SET LOCAL jit=off")
    db.execute("SET LOCAL statement_timeout='25s'")
    db.execute("SELECT set_config('alerting.store',%s,true)",(STORE,))
    assert db.execute("""SELECT current_user, NOT (rolsuper OR rolbypassrls),
             has_table_privilege('alerting.incident','SELECT'),
             has_table_privilege('alerting.incident_event','SELECT'),
             has_table_privilege('alerting.notify_scope','SELECT')
             FROM pg_roles WHERE rolname=current_user""").fetchone()==(
                 "ruiyi_alert_sender",True,False,False,False)


def _expect(facts,allowed):
    totals=dict(p0=0,p1=0,growth=0,sync=0)
    pending=set()
    for pid,parents,category,admitted,verdict,workflow,severity in facts:
        if not parents or not set(parents)<=allowed or category not in CATEGORIES:
            continue
        if verdict=="waiting":
            totals["sync"]+=1
        elif admitted and verdict=="hit":
            if workflow=="pending" and severity in ("P0","P1"):
                totals[severity.lower()]+=1
                if severity=="P0":
                    pending.add(pid)
            elif severity=="OPP" and workflow in ("pending","followup"):
                totals["growth"]+=1
    return totals,pending


def _verify(db,key,allowed,enabled,cases):
    old,edge,examples,facts=cases
    totals,pending=_expect(facts,allowed)
    expected={pid for pid,scope in examples.items() if scope<=allowed}
    candidates=db.execute("SELECT pid,rev,since_at FROM alerting.notify_candidates(%s,'',200)",(key,)).fetchall()
    ids={pid for pid,_,_ in candidates}
    assert len(ids)==len(candidates) and ids<=pending
    assert ids.intersection(examples)==expected and old not in ids and edge not in ids
    assert all(since>enabled and (pid not in examples or rev==1) for pid,rev,since in candidates)
    checks=db.execute("""SELECT pid,alerting.notify_recheck(%s,pid) FROM unnest(%s::text[]) AS ids(pid)""",
                      (key,[*examples,old,edge])).fetchall()
    assert len(checks)==len(examples)+2
    for pid,value in checks:
        if pid not in expected:
            assert value is None
        else:
            assert value["id"]==pid and value["rev"]==1
            assert all(value.get(k) is None for k in ("product","object","actual","standard"))
    brief=db.execute("SELECT alerting.notify_digest(%s)",(key,)).fetchone()[0]
    if allowed:
        assert brief and {k:brief[k] for k in totals}==totals
    else:
        assert not ids and brief is None
    return len(expected)


def _individual(env,fixture,users,allowed):
    host=fixture.host("TEAM_DM",[[u] for u in users])
    channel=fixture.activate(env,host)
    keys={doc["actors"][0]:k for k,doc in host.targets.items()}
    assert len(keys)==WORKERS and channel["mode"]=="TEAM_DM"
    with psycopg.connect(env.owner) as db:
        _guard(db)
        cases=_cases(db,fixture,env,channel["enabled_at"])
    barrier=Barrier(WORKERS,timeout=45)

    def query(actor):
        # The concurrent probe uses isolated role switches. It never expands the real sender pool.
        with psycopg.connect(env.owner,connect_timeout=12) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            _guard(db)
            _scope(db)
            barrier.wait()
            start=monotonic()
            count=_verify(db,keys[actor],allowed[actor],channel["enabled_at"],cases)
            return count,(monotonic()-start)*1000

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results=list(pool.map(query,users))
    counts=[c for c,_ in results]
    timings=sorted(ms for _,ms in results)
    assert counts[:4]==[1,3,3,1] and min(counts)==1
    return counts,round(timings[47],2),next(iter(keys.values()))


def _groups(env,fixture,users,allowed,old_target):
    from m2_admin import install_route
    a,b,c,d=sorted(env.families)
    pairs=[[users[i],users[j]] for i,j in ((0,1),(1,5),(0,3),(2,5))]
    host=fixture.host("GROUP",pairs)
    channel=fixture.activate(env,host)
    keys=[next(k for k,obj in host.targets.items() if obj["actors"]==sorted(pair)) for pair in pairs]
    enabled=channel["enabled_at"]
    scopes=[allowed[u]&allowed[v] for u,v in pairs]
    assert scopes==[{a},{a,d},set(),{a,b}]
    with psycopg.connect(env.owner) as db:
        _guard(db)
        cases=_cases(db,fixture,env,enabled)
        _scope(db)
        counts=[_verify(db,key,scope,enabled,cases) for key,scope in zip(keys,scopes)]
        assert counts==[1,3,0,3]
        assert _verify(db,old_target,set(),enabled,cases)==0

    # Simulate only on new identities; each revocation is automatically rolled back.
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db)
        for mode in ("inactive","locked","permission","category","route","expired"):
            with db.transaction(force_rollback=True):
                actor=users[1]
                if mode=="inactive":
                    db.execute("UPDATE v6.sys_accounts SET active=false WHERE username=%s",(actor,))
                elif mode=="locked":
                    db.execute("""UPDATE w3.sys_user SET locked_until=clock_timestamp()+interval '5 minutes'
                                WHERE username=%s""",(actor,))
                elif mode=="permission":
                    # This temporary role has no grants. Never edit any existing permission or group.
                    db.execute("INSERT INTO w3.sys_role(code,label,is_admin) VALUES('m2_no_read','fixture',false)")
                    db.execute("UPDATE w3.sys_user_scope SET role_code='m2_no_read' WHERE username=%s",(actor,))
                elif mode=="category":
                    db.execute("UPDATE w3.sys_scope_item SET scope_key='tub' WHERE username=%s",(actor,))
                elif mode=="route":
                    install_route(db,channel,keys[1],[d],True)
                else:
                    db.execute("UPDATE alerting.notify_channel SET heartbeat=clock_timestamp()-interval '4 minutes'")
                _scope(db)
                assert _verify(db,keys[0],{a} if mode=="route" else set(),enabled,cases)==(1 if mode=="route" else 0)
                if mode=="route":
                    assert _verify(db,keys[1],{d},enabled,cases)==1
        with db.transaction():
            _scope(db)
            assert _verify(db,keys[0],{a},enabled,cases)==1
    return counts


def run(env):
    import m2_fixture as fixture
    from m2_shutdown import stop
    from sample import signature
    fixture.local(env)
    config=conninfo_to_dict(env.owner)
    if (config.get("hostaddr") not in (None,"127.0.0.1") or config.get("service") or
            os.getenv("RUIYI_V6_DEPLOYMENT") or os.getenv("RUIYI_FOCUS_OPENAPI")):
        raise RuntimeError("unexpected routing environment")
    with psycopg.connect(env.owner) as db:
        _guard(db)
        users,allowed=_seed(db,env)
    try:
        counts,p95,old_target=_individual(env,fixture,users,allowed)
        common=_groups(env,fixture,users,allowed,old_target)
        with psycopg.connect(env.owner) as db:
            _guard(db)
            assert signature(db)==env.baseline
        return dict(passed=True,operators=WORKERS,scope_errors=0,custom=25,category=25,
                    individual_counts=counts,group_counts=common,p95_ms=p95,revocation_cases=6,
                    pre_activation_excluded=True,legacy_read_denied=True,synthetic_only=True)
    finally:
        with psycopg.connect(env.owner) as db:
            _guard(db)
            stop(db)
