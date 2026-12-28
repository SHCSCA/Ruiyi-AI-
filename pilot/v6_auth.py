"""PostgreSQL-only account store. No schema creation or fallback at login."""
from contextlib import contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import secrets


BACKEND_ENV = "RUIYI_STORAGE_BACKEND"
BACKEND = "v6_pg"
DSN_ENV = "RUIYI_V6_DSN"
ORIGIN = "auth/accounts.sqlite3#pilot_user"
SCHEMA = Path(__file__).with_suffix(".sql")


class Unavailable(RuntimeError):
    """Conceal DSN, authentication material, and SQL diagnostics."""


class AccountError(ValueError):
    """An expected maintenance failure with a fixed safe message."""


def requested():
    return bool(os.environ.get(BACKEND_ENV, "").strip() or os.environ.get("RUIYI_V6_DEPLOYMENT"))


def enabled():
    # Unknown nonempty values must never select an unauthenticated or SQLite path.
    if requested() and os.environ.get(BACKEND_ENV, "").strip() != BACKEND:
        raise Unavailable()
    return requested()


def require_pg():
    if not enabled() or not os.environ.get(DSN_ENV, "").strip():
        raise Unavailable()


def _open():
    import psycopg
    dsn=os.environ[DSN_ENV]
    timeout=4
    # The Windows developer tunnel already passed the pinned host and PG
    # identity checks. Use its handshake budget during the auth schema check.
    if os.name=="nt" and os.environ.get("RUIYI_V6_PC_FAST")=="1":
        info=psycopg.conninfo.conninfo_to_dict(dsn)
        if (info.get("application_name")=="ruiyi-pc" and info.get("host")=="127.0.0.1"
                and info.get("connect_timeout")=="40" and info.get("require_auth")=="scram-sha-256"):
            timeout=40
    return psycopg.connect(dsn, autocommit=True, connect_timeout=timeout,
                           options="-c search_path=pg_catalog -c timezone=UTC "
                                   "-c lock_timeout=4000 -c statement_timeout=15000")


@contextmanager
def connection():
    require_pg()
    try:
        from v6_focus import independent
        if independent() and os.getenv("RUIYI_W5_ACTIVE")=="1":
            from w5_runtime import pool
            context=pool("auth").connection()
        else:
            context=_open()
        with context as db:
            yield db
    except AccountError:
        raise
    except Exception:
        # The caller (including the private CLI) must never echo driver details.
        raise Unavailable() from None


def install(db):
    """Add the seed receipt separately from the frozen M1 bootstrap scripts."""
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:v6:auth-schema',0))")
        db.execute(SCHEMA.read_text("utf-8"))


def check_schema():
    with connection() as db:
        db.execute("SELECT username,role,salt,password_hash,active,failures,locked_until,updated_at "
                   "FROM v6.sys_accounts LIMIT 0")
        db.execute("SELECT session_id,username,kind,expires_epoch FROM v6.sys_account_sessions LIMIT 0")
        db.execute("SELECT batch_id,store_id,source_id FROM v6.sys_account_seed LIMIT 0")


def session_digest(session_id):
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def start_session(username, password, kind, now, end):
    from pilot_auth import LOCK_SECONDS, MAX_FAILURES, password_hash

    with connection() as db:
        original = db.execute("SELECT salt FROM v6.sys_accounts WHERE username=%s", (username,)).fetchone()
        # Do the expensive work outside the row lock, even for an unknown user.
        attempt = password_hash(password, original[0] if original else bytes(16))
        if not original:
            return None
        with db.transaction():
            row = db.execute("""
                SELECT salt,password_hash,active,failures,locked_until FROM v6.sys_accounts
                WHERE username=%s FOR UPDATE
            """, (username,)).fetchone()
            if not row or not row[2] or row[0] != original[0] or row[4] > now:
                return None
            salt, expected, _, failures, locked = row
            if len(salt) != 16 or len(expected) != 32 or min(failures, locked) < 0:
                raise Unavailable()
            if not hmac.compare_digest(attempt, expected):
                failures = (0 if locked else failures) + 1
                locked_until = now + LOCK_SECONDS if failures >= MAX_FAILURES else 0
                db.execute("""UPDATE v6.sys_accounts SET failures=%s,locked_until=%s,
                              updated_at=clock_timestamp() WHERE username=%s""",
                           (failures, locked_until, username))
                return None
            session_id = secrets.token_hex(24)
            db.execute("""UPDATE v6.sys_accounts SET failures=0,locked_until=0,
                          updated_at=clock_timestamp() WHERE username=%s""", (username,))
            db.execute("DELETE FROM v6.sys_account_sessions WHERE username=%s AND expires_epoch<=%s",
                       (username, now))
            db.execute("""INSERT INTO v6.sys_account_sessions (session_id,username,kind,expires_epoch)
                          VALUES (%s,%s,%s,%s)""", (session_digest(session_id), username, kind, end))
            return session_id


def current_role(username, session_id, kind, now):
    with connection() as db:
        row = db.execute("""
            SELECT a.role FROM v6.sys_account_sessions s
            JOIN v6.sys_accounts a USING (username)
            WHERE s.session_id=%s AND a.username=%s AND s.kind=%s AND s.expires_epoch>%s AND a.active
        """, (session_digest(session_id), username, kind, now)).fetchone()
    return row[0] if row else None


def logout(username, session_id):
    with connection() as db, db.transaction():
        db.execute("DELETE FROM v6.sys_account_sessions WHERE session_id=%s AND username=%s",
                   (session_digest(session_id), username))


def maintain(action, username, role=None, password=None):
    from pilot_auth import ROLE, USER_NAME, password_hash

    if not USER_NAME.fullmatch(username) or (role is not None and role not in ROLE):
        raise AccountError("请检查账户名或角色")
    if action not in ("add", "reset", "disable") or (action == "add" and role is None):
        raise AccountError("请检查账户操作和角色")
    if action != "disable":
        if not password or not 14 <= len(password) <= 256:
            raise AccountError("密码长度须为 14 至 256 个字符")
        salt = secrets.token_bytes(16)
        verifier = password_hash(password, salt)
    with connection() as db, db.transaction():
        if action == "add":
            inserted = db.execute("""
                INSERT INTO v6.sys_accounts (username,role,salt,password_hash) VALUES (%s,%s,%s,%s)
                ON CONFLICT (username) DO NOTHING
            """, (username, role, salt, verifier))
            if inserted.rowcount != 1:
                raise AccountError("账户已存在")
            return
        if action == "reset":
            # Credentials and privileges are independent of the disabled flag.
            updated = db.execute("""
                UPDATE v6.sys_accounts SET role=COALESCE(%s,role),salt=%s,password_hash=%s,
                    failures=0,locked_until=0,updated_at=clock_timestamp() WHERE username=%s
            """, (role, salt, verifier, username))
        else:
            updated = db.execute("""
                UPDATE v6.sys_accounts SET active=false,updated_at=clock_timestamp() WHERE username=%s
            """, (username,))
        if updated.rowcount != 1:
            raise AccountError("账户不存在")
        db.execute("DELETE FROM v6.sys_account_sessions WHERE username=%s", (username,))


def _snapshot(db, batch_id, store, sid):
    """Verify batch identity and only the selected account data using M1's encoder."""
    import v6_legacy as legacy
    from pilot_auth import PASSWORD_ROUNDS

    invalid = "账户快照来源、摘要、算法或状态不符"
    batch = db.execute("""
        SELECT b.store_id,b.sid,b.mapping_version
        FROM v6.legacy_batch b JOIN v6.dim_stores d USING (store_id,sid)
        WHERE b.batch_id=%s
    """, (batch_id,)).fetchone()
    if batch != (store, sid, legacy.VERSION):
        raise AccountError("请核对迁移批次、店铺和 SID")
    # The full batch hash pins every (origin, source_id) pair. Do not scan the
    # unrelated operational facts, read SQLite files or select a 'latest' batch.
    manifest = db.execute("""
        SELECT origin,source_id FROM v6.legacy_manifest WHERE batch_id=%s AND store_id=%s
    """, (batch_id, store)).fetchall()
    if legacy.digest([legacy.VERSION, store, sid, sorted(manifest)]) != batch_id:
        raise AccountError(invalid)
    source_id = dict(manifest).get(ORIGIN)
    rec = db.execute("""
        SELECT source_kind,disposition,descriptor::text,content_sha256,row_count,loaded_count,
               rejected_count,excluded_count,first_day,last_day FROM v6.legacy_source
         WHERE source_id=%s AND store_id=%s AND origin=%s
    """, (source_id, store, ORIGIN)).fetchone()
    if not rec:
        raise AccountError(invalid)
    kind, state, raw, sha, count, loaded, rejected, excluded, first, last = rec
    descriptor = legacy.parse_json(raw)
    receipt = legacy.Receipt(ORIGIN, kind, state, descriptor, sha, count, loaded,
                             rejected, excluded, first, last)
    if (kind != "sqlite" or state != "loaded" or first or last or count <= 0 or
            loaded != count or rejected or excluded or descriptor.get("pk") != ["username"] or
            set(descriptor.get("columns", {})) != set(legacy.ACCOUNT) or
            descriptor.get("password_algorithm") != "pbkdf2_sha256" or
            descriptor.get("iterations") != PASSWORD_ROUNDS or receipt.identity(store, sid) != source_id):
        raise AccountError(invalid)
    # Use the same validated values for insertion, even if evidence is subsequently altered.
    items = list(legacy.stored_items(db, source_id, receipt))
    if legacy.summarize(legacy.Source(ORIGIN, kind, descriptor, count), items) != receipt:
        raise AccountError(invalid)
    return source_id, [item.payload for item in items]


def migrate(batch_id, store, sid):
    """Insert missing accounts once. Preserve all existing accounts and never replay a seed."""
    import v6_legacy as legacy

    scope = os.environ.get("RUIYI_V6_STORE", "").strip()
    if (not legacy.HEX.fullmatch(batch_id) or not store or type(sid) is not int or sid <= 0 or
            (scope and store != scope)):
        raise AccountError("请核对迁移批次、店铺和 SID")
    with connection() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:v6:account-seed',0))")
        previous = db.execute("""
            SELECT batch_id,store_id,source_id FROM v6.sys_account_seed WHERE singleton
        """).fetchone()
        if previous and previous[:2] != (batch_id, store):
            raise AccountError("账户已从其他批次初始化，禁止导入另一批次")
        try:
            source_id, rows = _snapshot(db, batch_id, store, sid)
        except legacy.LegacyError:
            raise AccountError("账户快照未通过复核") from None
        if previous:
            if previous[2] != source_id:
                raise AccountError("账户快照来源与回执不一致")
            return {"added": 0, "replayed": True, "total": len(rows)}

        added = 0
        for row in rows:
            insert = db.execute("""
                INSERT INTO v6.sys_accounts (username,role,salt,password_hash,active,failures,locked_until)
                VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (username) DO NOTHING
            """, (row["username"], row["role"], bytes.fromhex(row["salt"]),
                  bytes.fromhex(row["password_hash"]), row["active"], row["failures"], row["locked_until"]))
            added += insert.rowcount
        db.execute("""
            INSERT INTO v6.sys_account_seed (batch_id,store_id,source_id,input_count,added_count)
            VALUES (%s,%s,%s,%s,%s)
        """, (batch_id, store, source_id, len(rows), added))
        return {"added": added, "replayed": False, "total": len(rows)}
