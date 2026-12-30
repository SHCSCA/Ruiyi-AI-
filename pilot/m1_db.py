"""Authenticated extension boundary. Never add codes to the signed permission vector."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import os
import shutil

from fastapi import HTTPException
import psycopg
from psycopg_pool import PoolTimeout

STORE = "GOTONOVO-US"
READ, HANDLE, ADMIN = "alerts:read", "alerts:handle", "alerts:admin"
NEEDS = {"budget":"ads:read","efficiency":"ads:read","impression":"ads:read",
         "schedule":"ads:read","rank":"matrix:read","term":"terms:read"}


def enabled():
    return os.getenv("RUIYI_M1_ENABLED") == "1"


def guard(ok, status=422, detail="请检查输入内容。"):
    if not ok:
        raise HTTPException(status, detail)


def permit(ok):
    guard(ok, 403, "当前账号没有这项权限。")


def unchanged(ok):
    guard(ok, 409, "内容已更新，请重新打开后核对。")


def capacity(db):
    used, space = db.execute("""SELECT pg_database_size(current_database()),
        COALESCE(sum(pg_total_relation_size(c.oid)),0) FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='alerting'
        AND c.relkind IN ('r','m')""").fetchone()
    path = "/data" if os.name != "nt" else os.path.abspath(os.curdir)
    guard(used < 23054*2**20 and shutil.disk_usage(path).free > 4628*2**20
          and space < 256*2**20, 503, "容量保护已开启，本次预警更新暂停。")


def set_local(db, **values):
    for name, value in values.items():
        db.execute("SELECT set_config(%s,%s,true)", ("alerting."+name, str(value)))


@contextmanager
def connection(kind):
    """Separate offline publisher and evaluator processes. No DSN fallback to the Web login."""
    guard(enabled() and kind in ("project","eval"), 503)
    import w6_rbac_gateway
    guard(w6_rbac_gateway.writable(),503,"维护期间暂停预警更新。")
    with psycopg.connect(os.environ["RUIYI_M1_"+kind.upper()+"_DSN"], connect_timeout=5,
                          application_name="ruiyi-alert-"+kind) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        db.execute("SET LOCAL lock_timeout='2s'")
        db.execute("SET LOCAL statement_timeout='90s'")
        db.execute("SET LOCAL timezone='UTC'")
        guard(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('ruiyi:alerting',0))").fetchone()[0],409)
        if kind == "eval":
            db.execute("SET LOCAL ROLE ruiyi_alert_eval")
            safe = db.execute("""SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles
                WHERE rolname=current_user""").fetchone()
            guard(safe==(True,),403)
        set_local(db,store=STORE)
        capacity(db)
        yield db
        capacity(db)
        guard(w6_rbac_gateway.writable(),503)


@dataclass
class Session:
    db: object
    access: object
    actor: str
    caps: set
    now: datetime
    ctx: dict


def _current(db, access):
    import v6_auth, w3_identity
    a = access.principal
    live = db.execute("""SELECT 1 FROM w3.sys_session s JOIN w3.sys_user u USING(username,auth_version)
          JOIN v6.sys_accounts a ON a.username=s.username AND a.active
          WHERE s.username=%s AND s.store_id=%s AND s.auth_version=%s AND a.role=%s
          AND s.session_hash=%s AND s.revoked_at IS NULL AND s.expires_at>clock_timestamp()
          AND u.retired_at IS NULL""",(a.username,STORE,access.auth_version,a.role,
                                        v6_auth.session_digest(a.session_id))).fetchone()
    permit(live and w3_identity.role_scope(db,a.username,a.role,access.auth_version,a.session_id)==access)
    return {}


@contextmanager
def session(request, capability=READ, *, write=False, manage=False):
    import w5_runtime
    from w3_identity import OP_READ
    guard(enabled(), 404, "暂未开放。")
    access=request.state.access
    actor=access.principal.username
    try:
        with w5_runtime.pool("auth" if write else "web").connection() as db, db.transaction():
            if write:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                permit(db.execute("SELECT current_user").fetchone()==("ruiyi_pc_app",))
                ctx=_current(db,access)
            else:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                ctx=w5_runtime.head(db,access)
                w5_runtime.confirm_current(db,access)
            set_local(db,store=STORE,actor=actor,role=access.role_code,
                      parents=",".join(sorted(access.parents)),categories="",handle=0,manage=0,admin=0)
            caps={r[0] for r in db.execute("""SELECT capability FROM alerting.role_capability
                  WHERE store_id=%s AND role_code=%s AND enabled""",(STORE,access.role_code))}
            admin=access.allows("audit:read",admin=True) and ADMIN in caps
            if not admin:
                caps.discard(ADMIN)
            if not access.permissions & OP_READ or READ not in caps:
                caps.difference_update((READ,HANDLE))
            if access.role_code=="viewer":
                caps.discard(HANDLE)
            can_manage=admin and access.allows("rbac:manage",admin=True)
            permit((not capability or capability in caps) and (not manage or can_manage))
            cats=[c for c,p in NEEDS.items() if READ in caps and access.allows(p)]
            set_local(db,admin=int(admin),manage=int(can_manage),handle=int(HANDLE in caps),
                      categories=",".join(cats))
            if write:
                capacity(db)
            yield Session(db,access,actor,caps,datetime.now(timezone.utc),ctx)
    except (psycopg.errors.SerializationFailure,psycopg.errors.UniqueViolation,psycopg.errors.DeadlockDetected):
        unchanged(False)
    except (psycopg.Error,PoolTimeout):
        raise HTTPException(503,"预警暂时无法更新，请稍后核对。") from None
