"""W19 back-read and read-only authority checks in a fresh PostgreSQL instance."""
from hashlib import sha256
import psycopg
from psycopg import sql

from sample import sql_file
from seed import STORE, RELEASE
from s1_fixture import DROP,RISE,CID


def snapshot(env):
    from v6_store import digest,canonical
    from m1_diag_check import _guard
    from w3_identity import PERMISSIONS
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            names=db.execute("""SELECT n.nspname,c.relname,c.relrowsecurity AND c.relforcerowsecurity
               FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid WHERE relkind IN ('r','p','m')
               AND (n.nspname='alerting' OR c.oid='w4.xiyou_daily_diag'::regclass)
               ORDER BY n.nspname,c.relname""").fetchall()
            assert len(names)==14 and all(r[2] for r in names)
            assert not any(name.startswith("notify_") or name in ("delivery","outbox") for _,name,_ in names)
            tables={}
            for ns,name,_ in names:
                rows=db.execute(sql.SQL("SELECT to_jsonb(t)::text FROM {} t ORDER BY 1").format(
                        sql.Identifier(ns,name))).fetchall()
                h=sha256()
                for row, in rows:
                    h.update(row.encode()+b"\n")
                tables[ns+"."+name]=dict(count=len(rows),sha256=h.hexdigest())
            registry=frozenset(p for p, in db.execute("SELECT code FROM w3.sys_permission"))
            assert registry==PERMISSIONS and len(registry)==14
            roles=db.execute("SELECT role_code,permission FROM w3.sys_role_permission ORDER BY 1,2").fetchall()
            source,product,signature=db.execute("""SELECT source_release_id,product_digest,manifest_sha256
                  FROM w5.publish_manifest WHERE head AND release_id=%s""",(RELEASE,)).fetchone()
            cohort=db.execute("""SELECT parent_asin,child_asin,scope_version FROM w5.sys_scope_rule
                             WHERE active ORDER BY 1,2""").fetchall()
            assert len(cohort)==28 and len(set(p for p,_,_ in cohort))==4
            days=db.execute("""SELECT domain,pacific_date::text,batch_id FROM w5.publish_day WHERE release_id=%s
                ORDER BY array_position(ARRAY['product','parent','ads','xiyou'],domain),pacific_date""",
                             (RELEASE,)).fetchall()
            assert len(days)==1460 and len(set(d for d,_,_ in days))==4
            assert signature==digest(canonical([source,product,digest(canonical(cohort)),days]))
            return dict(rls=14,tables=tables,permissions=len(registry),roles=digest(canonical(roles)),
                    domains=4,days=len(days),manifest=signature,parents=4,children=28,delivery_tables=0)


def install(env):
    from m1_diag_check import _guard
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        with db.transaction():
            for name in ("m3_budget_access","m3_action_access"):
                db.execute(sql_file(name))
            procs=db.execute("""SELECT p.proname,p.prosecdef,p.provolatile='s',
                 'search_path=pg_catalog'=ANY(p.proconfig),'row_security=on'=ANY(p.proconfig),
                 NOT(r.rolsuper OR r.rolbypassrls OR r.rolcanlogin),
                 r.rolname='ruiyi_alert_eval',has_function_privilege('ruiyi_web_reader',p.oid,'EXECUTE'),
                 NOT has_function_privilege('ruiyi_pc_app',p.oid,'EXECUTE'),
                 NOT EXISTS(SELECT FROM aclexplode(p.proacl) a WHERE a.grantee NOT IN (
                       p.proowner,'ruiyi_web_reader'::regrole::oid))
                 FROM pg_proc p JOIN pg_roles r ON p.proowner=r.oid
                 WHERE p.pronamespace='alerting'::regnamespace AND p.proname LIKE 'm3_%'""").fetchall()
            functions=sorted(r[0] for r in procs)
            assert functions==["m3_budget_pair","m3_budget_plan","m3_slot_values"]
            assert all(all(flags) for _,*flags in procs),procs
    return dict(passed=True,functions=functions,web_only=True,role="ruiyi_alert_eval",no_new_roles=True)


def scoped(env):
    from m1_db import set_local
    from w5_runtime import head
    from types import SimpleNamespace
    own=env.owners[DROP]
    access=SimpleNamespace(parents={own},unrestricted=False,scope_version=1)
    with psycopg.connect(env.reader) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=head(db,access,physical=True)
        set_local(db,store=STORE,role="operator",actor="operator",parents=own,categories="budget",admin=0)
        sql1="SELECT * FROM alerting.m3_budget_pair(%s::text[],%s)"
        ids=([env.ids[DROP],env.ids[RISE]],1)
        assert db.execute("SELECT count(*) FROM alerting.source_proof").fetchone()==(0,)
        assert db.execute("SELECT count(*) FROM alerting.plan_binding").fetchone()==(0,)
        allowed=db.execute(sql1,ids).fetchall()
        assert len(allowed)==1 and allowed[0][0]==env.ids[DROP]
        assert not db.execute(sql1,(ids[0],2)).fetchall()
        assert not db.execute("SELECT * FROM alerting.m3_budget_plan(%s::text[],%s)",
                              ([env.ids['C4B6DCE']],1)).fetchall()
        db.execute("""SELECT set_config('w5.m3_release',%s,true),set_config('w5.m3_scope','1',true),
                   set_config('w5.m3_cutoff',%s,true),set_config('w5.m3_ads','1',true)""",
                   (str(RELEASE),ctx["ad_cutoff"].isoformat()))
        slots=db.execute("SELECT cid FROM alerting.m3_slot_values(%s,%s,%s)",
                         ([CID[DROP],CID[RISE]],env.day,env.day)).fetchall()
        assert len(slots)==2 and {cid for cid, in slots}=={CID[DROP]}
        set_local(db,categories="rank")
        assert not db.execute(sql1,ids).fetchall()
    return dict(passed=True,raw_rows_readable=0,scoped_pairs=len(allowed),scoped_slots=len(slots),
                wrong_scope_excluded=True,other_plan_excluded=True,category_excluded=True)
