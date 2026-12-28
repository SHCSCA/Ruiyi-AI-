"""Two independent administrator sessions compete for the final enabled role.
Use private, prefix-only empty tables inside the throwaway cluster, never disable a restored account.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
from threading import Barrier

import psycopg
from psycopg.types.json import Jsonb
from v6_auth import session_digest
import w3_identity
from w3_identity import STORE,encode

# The test harness and the verified release live in separate directories.
BASE=Path(w3_identity.__file__).resolve(strict=True).parent
TABLES={"v6":("sys_accounts","sys_account_sessions"),
        "w3":("sys_user","sys_role","sys_role_permission","sys_user_scope","sys_scope_item",
              "sys_session","auth_audit")}


def check_race(case):
    prefix=case.prefix+"_race"
    owner=case.db
    authorized={case.prefix+"first":secrets.token_hex(24),case.prefix+"second":secrets.token_hex(24)}
    with owner.transaction():
        owner.execute(f"CREATE SCHEMA {prefix}")
        owner.execute(f"GRANT USAGE ON SCHEMA {prefix} TO ruiyi_pc_app")
        for schema,names in TABLES.items():
            for name in names:
                owner.execute(f"CREATE TABLE {prefix}.{name} (LIKE {schema}.{name} INCLUDING ALL)")
        for name in ("sys_role","sys_role_permission"):
            owner.execute(f"INSERT INTO {prefix}.{name} SELECT * FROM w3.{name}")
        for file in ("w6_rbac.sql","w6_rbac_users.sql"):
            script=(BASE/file).read_text("utf-8")
            owner.execute(script.replace("w3.",prefix+".").replace("v6.",prefix+"."))
        for name,token in authorized.items():
            owner.execute(f"""INSERT INTO {prefix}.sys_accounts(username,role,salt,password_hash)
                              VALUES (%s,'admin',uuid_send(gen_random_uuid()),sha256(uuid_send(gen_random_uuid())))""",
                          (name,))
            owner.execute(f"INSERT INTO {prefix}.sys_user(username,verifier) VALUES (%s,%s)",
                          (name,encode(secrets.token_urlsafe(24))))
            owner.execute(f"""INSERT INTO {prefix}.sys_user_scope(username,store_id,role_code,scope_mode)
                              VALUES (%s,%s,'admin','ALL_PILOT')""",(name,STORE))
            owner.execute(f"""INSERT INTO {prefix}.sys_session
                              (session_hash,username,store_id,auth_version,scope_name,expires_at)
                              VALUES (%s,%s,%s,1,'hosted',now()+interval '1 hour')""",
                          (session_digest(token),name,STORE))
    barrier=Barrier(2)

    def edit(name,patch,sync=False):
        with psycopg.connect(case.auth_dsn,autocommit=True) as db:
            args=(name,authorized[name],1,STORE,secrets.token_hex(16),"update",name,Jsonb(patch))
            if sync:
                barrier.wait(timeout=8)
            try:
                db.execute(f"SELECT {prefix}.rbac_user_edit(%s,%s,%s,%s,%s,%s,%s,%s)",args)
                return "committed"
            except psycopg.errors.RaiseException as error:
                return error.diag.message_primary

    try:
        with ThreadPoolExecutor(max_workers=2) as runners:
            outcomes=[runners.submit(edit,u,dict(role="viewer",auth_version=1),True) for u in authorized]
            case.assertCountEqual([future.result(timeout=15) for future in outcomes],["committed","last_admin"])
        left=owner.execute(f"""SELECT username FROM {prefix}.rbac_user_safe
                                WHERE role='admin' AND active""").fetchall()
        case.assertEqual(len(left),1)
        case.assertEqual(edit(left[0][0],dict(active=False,auth_version=1)),"last_admin")
        case.assertEqual(owner.execute(f"SELECT count(*) FROM {prefix}.auth_audit").fetchone()[0],1)
    finally:
        owner.execute(f"DROP SCHEMA {prefix} CASCADE")
