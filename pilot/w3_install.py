"""One-way, owner-run, additive W3 bootstrap. Never reset existing accounts.

On a trusted PC pipe this program's stdout directly to psql -X -v ON_ERROR_STOP=1
on the pinned PG 18 host. Prompts are private. Do not log the generated SQL.
The database owner may SET ROLE to the existing schema owner before execution.
"""
from getpass import getpass
from pathlib import Path
import secrets
import sys

from psycopg import sql
from v6_deployment import HISTORY_LIMIT_MIB
from w3_identity import STORE, encode


ROLES = {"admin":"admin","shc":"admin","operator":"operator","viewer":"viewer"}
SCHEMA = Path(__file__).with_name("w3_security.sql")
PREFLIGHT = f"""
DO $check$
BEGIN
    IF current_database()<>'ruiyi' OR current_setting('port')<>'5432'
       OR current_setting('server_version_num')::int/10000<>18
       OR current_user<>'ruiyi'
       OR pg_database_size(current_database())>={HISTORY_LIMIT_MIB - 16}::bigint*1048576
       OR (SELECT count(*) FROM v6.deployment_binding)<>1
       OR NOT EXISTS (SELECT FROM v6.deployment_binding
            WHERE database_name=current_database() AND deployment='gotonovo-us-test'
              AND stage='preview' AND store_id='GOTONOVO-US')
       OR EXISTS (SELECT FROM pg_namespace WHERE nspname='w3' AND nspowner<>current_user::regrole)
    THEN RAISE EXCEPTION 'wrong deployment, owner or insufficient headroom';
    END IF;
END;
$check$;
"""


def seed_sql(passwords):
    if set(passwords) != set(ROLES) or any(not p or not p.strip() or len(p)>256 for p in passwords.values()):
        raise ValueError("four valid bootstrap passwords required")
    rows = []
    for name, role in ROLES.items():
        # Registry entries are necessary for the unchanged review queue guard.
        # New entries deliberately have no usable legacy PBKDF2 verifier.
        rows.append(sql.SQL("""INSERT INTO v6.sys_accounts(username,role,salt,password_hash)
              VALUES ({name},{role},decode({salt},'hex'),decode({disabled},'hex'))
              ON CONFLICT(username) DO NOTHING;
            INSERT INTO w3.sys_user(username,verifier)
              SELECT username,{phc} FROM v6.sys_accounts
               WHERE username={name} AND active AND role={role}
              ON CONFLICT(username) DO NOTHING;
            INSERT INTO w3.sys_user_scope(username,store_id,role_code,scope_mode)
              VALUES ({name},{store},{role},'ALL_PILOT') ON CONFLICT DO NOTHING;
            """).format(name=sql.Literal(name),role=sql.Literal(role),store=sql.Literal(STORE),
                        salt=sql.Literal(secrets.token_hex(16)),disabled=sql.Literal(secrets.token_hex(32)),
                        phc=sql.Literal(encode(passwords[name]))).as_string())
    # Existing administrators outside the seed get one verified upgrade on first login.
    rows.append(sql.SQL("""WITH added AS (
        INSERT INTO w3.sys_user(username,verifier,legacy_pending)
        SELECT username,{},true FROM v6.sys_accounts
        WHERE active AND role='admin' AND username NOT IN ('admin','shc')
        ON CONFLICT DO NOTHING RETURNING username
    ) INSERT INTO w3.sys_user_scope(username,store_id,role_code,scope_mode)
      SELECT username,{},'admin','ALL_PILOT' FROM added;
    """).format(sql.Literal(encode(secrets.token_urlsafe(40))), sql.Literal(STORE)).as_string())
    return "\n".join(rows)


VERIFY = """
DO $check$
BEGIN
    IF (SELECT count(*) FROM w3.sys_permission)<>14
       OR (SELECT count(*) FROM w3.sys_role_permission WHERE role_code='admin')<>14
       OR (SELECT count(*) FROM w3.sys_user u JOIN v6.sys_accounts a USING(username)
            JOIN w3.sys_user_scope s USING(username) JOIN w3.sys_role r ON r.code=s.role_code
            WHERE a.active AND a.role=s.role_code AND s.store_id='GOTONOVO-US'
              AND s.scope_mode='ALL_PILOT' AND r.is_admin=(a.role='admin')
              AND NOT u.legacy_pending AND u.verifier LIKE '$argon2id$%'
              AND ((u.username IN ('admin','shc') AND a.role='admin')
                   OR (u.username IN ('operator','viewer') AND a.role=u.username)))<>4
       OR EXISTS (SELECT FROM w3.sys_role_permission WHERE role_code IN ('operator','viewer')
              AND permission IN ('audit:read','profile:write','category:write','audit:supplement'))
    THEN RAISE EXCEPTION 'unexpected account or permission state';
    END IF;
END;
$check$;
"""


def transaction(passwords):
    return "\n".join((
        "BEGIN;", "SET LOCAL ROLE ruiyi;", "SET LOCAL search_path=pg_catalog;",
        "SET LOCAL lock_timeout='3s';", "SET LOCAL statement_timeout='15s';",
        "SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:w3:bootstrap',0));",
        PREFLIGHT, SCHEMA.read_text(encoding="utf8"), seed_sql(passwords), VERIFY, "COMMIT;"
    ))


if __name__=="__main__":
    if sys.stdout.isatty() or len(sys.argv)!=1:
        raise SystemExit("pipe directly to the approved database owner connection")
    sys.stdout.buffer.write(transaction({n:getpass(n+" password: ") for n in ROLES}).encode("utf-8"))
