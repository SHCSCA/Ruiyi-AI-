"""Store-local server sessions bound to signed JWT IDs and authorization versions."""
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import hmac
import re
import secrets
from psycopg.types.json import Jsonb

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

import pilot_auth
import v6_auth
import v6_focus
from v6_deployment import STORE as DEPLOYED

STORE = DEPLOYED.upper()
LOGIN_LIMIT = pilot_auth.MAX_FAILURES
PERMISSIONS = frozenset("""
overview:read matrix:read ads:read terms:read keywords:write terms:tag export:csv
audit:read audit:recheck model:config rbac:manage profile:write category:write audit:supplement
""".split())
ADMIN_ONLY=frozenset({"audit:read","audit:recheck","model:config","rbac:manage","audit:supplement"})
OP_READ=frozenset({"overview:read","matrix:read","ads:read","terms:read"})
request_id=ContextVar("request_id",default=None)


def encode(password):
    kdf = Argon2id(salt=secrets.token_bytes(16), length=32, iterations=3, lanes=1, memory_cost=32768)
    return kdf.derive_phc_encoded(password.encode("utf-8"))


def verify(encoded, password):
    try:
        Argon2id.verify_phc_encoded(password.encode("utf-8"), encoded)
        return True
    except (InvalidKey, ValueError, TypeError):
        return False


@dataclass(frozen=True)
class Access:
    principal: pilot_auth.Principal
    permissions: frozenset[str]
    auth_version: int
    mode: str
    parents: frozenset[str]
    admin: bool
    roster: tuple=()
    scope_version: int=0
    role_code: str=""
    role_name: str=""

    @property
    def unrestricted(self):
        return self.mode == "ALL_PILOT" and (bool(self.roster) if self.scope_version else self.parents == v6_focus.PARENTS)

    def allows(self, permission, *, admin=False):
        return permission in self.permissions and (
            not (admin or permission in ADMIN_ONLY) or (self.admin and self.unrestricted))

    def permits_product(self, parent=None, child=None):
        if not parent and not child:
            return False
        if self.scope_version:
            return any((not parent or p==parent) and (not child or c==child) for p,c in self.roster)
        return any((not parent or p == parent) and (not child or child in v6_focus.members(p)) for p in self.parents)


def audit(db, actor, action, outcome, permission=None, *, target=None,reason=None,before=None,after=None):
    db.execute("""INSERT INTO w3.auth_audit(store_id,actor,action,permission,outcome,
                  target,reason,request_id,before_state,after_state)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
               (STORE,actor,action,permission,outcome,target,reason,request_id.get(),
                Jsonb(before) if before is not None else None,Jsonb(after) if after is not None else None))


def role_scope(db, username, role, version, session):
    data = db.execute("""
        SELECT g.scope_mode,r.is_admin AND r.code='admin',r.code,r.label,
          ARRAY(SELECT p.permission FROM w3.sys_role_permission p WHERE p.role_code=g.role_code),
          ARRAY(SELECT i.scope_key FROM w3.sys_scope_item i
                WHERE i.username=g.username AND i.store_id=g.store_id)
        FROM w3.sys_user_scope g JOIN w3.sys_role r ON r.code=g.role_code
        WHERE g.username=%s AND g.store_id=%s AND r.retired_at IS NULL""", (username, STORE)).fetchone()
    if not data:
        return None
    mode, admin, role_code, role_name, perms, entries = data
    if bool(admin) != (role == "admin") or role not in pilot_auth.ROLE:
        return None
    import os
    if os.getenv("RUIYI_W5_ACTIVE")=="1":
        from w5_directory import roster
        version_id,members=roster(db,STORE)
        approved=frozenset(p for p,_ in members)
    else:
        version_id,members,approved=0,(),v6_focus.PARENTS
    if mode == "ALL_PILOT":
        parents = approved
    elif mode == "CUSTOM_ASIN":
        parents = approved.intersection(entries)
    elif mode == "CATEGORY":
        # The unclassified scope must be explicitly selected, including parents with no override.
        parents = frozenset(r[0] for r in db.execute("""
            SELECT p.asin FROM unnest(%s::text[]) p(asin)
            LEFT JOIN v6.dim_parent_categories c ON c.store_id=%s AND c.parent_asin=p.asin
             WHERE coalesce(c.category,'unclassified')=ANY(%s::text[])
        """, (sorted(approved), STORE, entries)))
    else:
        return None
    if not admin:
        perms=set(perms)-ADMIN_ONLY
    return Access(pilot_auth.Principal(username, role, session),
                  PERMISSIONS.intersection(perms), version, mode, parents, admin,
                  members if mode=="ALL_PILOT" else tuple((p,c) for p,c in members if p in parents),
                  version_id,role_code,role_name)


def resolve(session, scope):
    if not session or not re.fullmatch("[0-9a-f]{48}", session):
        return None
    with v6_auth.connection() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        row = db.execute("""
            SELECT s.username,a.role,s.auth_version
            FROM w3.sys_session s JOIN w3.sys_user u USING(username,auth_version)
            JOIN v6.sys_accounts a ON a.username=s.username
            WHERE s.session_hash=%s AND s.store_id=%s AND s.scope_name=%s AND a.active
              AND s.revoked_at IS NULL AND s.expires_at>clock_timestamp() AND u.retired_at IS NULL
        """, (v6_auth.session_digest(session), STORE, scope)).fetchone()
        return role_scope(db, *row, session) if row else None


def _attempt(db, name, secret):
    # Keep the identity row locked across verification to serialize concurrent failures.
    row = db.execute("""
        SELECT u.verifier,u.failures,u.locked_until>clock_timestamp(),a.active,a.role,u.auth_version,
               u.legacy_pending,CASE WHEN u.legacy_pending THEN a.salt END,
               CASE WHEN u.legacy_pending THEN a.password_hash END,u.locked_until IS NOT NULL
        FROM w3.sys_user u JOIN v6.sys_accounts a USING(username)
        WHERE u.username=%s AND u.retired_at IS NULL FOR UPDATE OF u
    """, (name,)).fetchone()
    if not row or not row[3] or row[2]:
        encode(secret)
        return None
    verifier, failures, _, _, role, version, pending, salt, original, prior_lock = row
    if pending:
        valid = role == "admin" and hmac.compare_digest(
            pilot_auth.password_hash(secret, salt), original)
    else:
        valid = verify(verifier, secret)
    if not valid:
        count = 1 if prior_lock else failures + 1
        db.execute("""UPDATE w3.sys_user SET failures=%s,
                        locked_until=CASE WHEN %s THEN clock_timestamp()+make_interval(secs=>%s) END
                      WHERE username=%s""", (count, count >= LOGIN_LIMIT, pilot_auth.LOCK_SECONDS, name))
        return None
    if pending:
        db.execute("UPDATE w3.sys_user SET verifier=%s,legacy_pending=false WHERE username=%s",
                   (encode(secret), name))
    db.execute("UPDATE w3.sys_user SET failures=0,locked_until=NULL WHERE username=%s", (name,))
    return role, version


def login(name, password, scope):
    with v6_auth.connection() as db, db.transaction():
        identity = _attempt(db, name, password)
        token = secrets.token_hex(24)
        actor = role_scope(db, name, *identity, token) if identity else None
        if not actor:
            audit(db, name, "login", 401)
            return None
        db.execute("""INSERT INTO w3.sys_session
                (session_hash,username,store_id,auth_version,scope_name,expires_at)
                VALUES (%s,%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s))""",
                   (v6_auth.session_digest(token), name, STORE, actor.auth_version,
                    scope, pilot_auth.SESSION_SECONDS))
        audit(db, name, "login", 200)
        return actor


def logout(actor):
    with v6_auth.connection() as db, db.transaction():
        db.execute("""UPDATE w3.sys_session SET revoked_at=clock_timestamp()
                      WHERE session_hash=%s AND username=%s AND revoked_at IS NULL""",
                   (v6_auth.session_digest(actor.session_id), actor.username))
        audit(db, actor.username, "logout", 200)


def change_password(access, current_password, new_password):
    actor = access.principal
    with v6_auth.connection() as db, db.transaction():
        identity = _attempt(db, actor.username, current_password)
        live = db.execute("""SELECT 1 FROM w3.sys_session WHERE session_hash=%s AND username=%s
              AND revoked_at IS NULL AND expires_at>clock_timestamp() FOR UPDATE""",
                          (v6_auth.session_digest(actor.session_id), actor.username)).fetchone()
        if not identity or identity[1] != access.auth_version or not live:
            # The gateway writes the refusal after this transaction closes.
            return False
        db.execute("""UPDATE w3.sys_user SET verifier=%s,auth_version=auth_version+1,
                   changed_at=clock_timestamp() WHERE username=%s""", (encode(new_password), actor.username))
        db.execute("""UPDATE w3.sys_session SET revoked_at=clock_timestamp()
                      WHERE username=%s AND revoked_at IS NULL""", (actor.username,))
        audit(db, actor.username, "password", 200)
        return True


def csrf(secret, actor):
    return hmac.digest(secret, ("w3/csrf/" + actor.session_id).encode(), "sha256").hex()


def category_changed(db, store, affected=None):
    # Must be called under the same store lock as the profile writes.
    db.execute("""WITH changed AS (
                  UPDATE w3.sys_user u SET auth_version=auth_version+1,changed_at=clock_timestamp()
                  FROM w3.sys_user_scope s WHERE s.username=u.username AND u.retired_at IS NULL
                    AND s.store_id=%s AND s.scope_mode='CATEGORY'
                    AND (%s::text[] IS NULL OR u.username=ANY(%s::text[])) RETURNING u.username)
                  UPDATE w3.sys_session SET revoked_at=clock_timestamp() WHERE revoked_at IS NULL
                  AND username IN (SELECT username FROM changed)""",(store,affected,affected))


def save_categories_with_scope(access, store, change, release_id):
    from fastapi import HTTPException
    import v6_profiles as profiles
    actor = access.principal.username
    parents = sorted(set(change.parent_asins))
    if not access.allows("category:write", admin=True) or not set(parents) <= access.parents:
        raise HTTPException(403,"无权调整该品类的授权范围。")
    with profiles._connection() as db, db.transaction():
        store = profiles._account(db, store)
        profiles._lock(db, store, actor)
        profiles._owns(db, store, "parent", parents, release_id)
        existing = profiles._categories(db, store)
        revisions = {}
        for parent in parents:
            revision = existing.get(parent,(None,0))[1]+1
            profiles._put(db,store,"parent",parent,change.category,revision,actor)
            revisions[parent] = revision
        category_changed(db,store)
        audit(db,actor,"category.scope",200,"category:write")
        return revisions
