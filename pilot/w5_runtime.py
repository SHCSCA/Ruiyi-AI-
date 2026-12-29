"""Three bounded pools. Each operation is authorized before any cache or read transaction."""
from contextlib import contextmanager
import atexit
from datetime import timedelta
import os
import threading

from fastapi import HTTPException
from psycopg.types.json import set_json_loads
from psycopg_pool import ConnectionPool,PoolTimeout
from lx_contract import strict_loads
from v6_auth import DSN_ENV
from v6_store import digest

READER="ruiyi_web_reader"
LIMITS={"web":(2,6),"auth":(1,2),"csv":(0,1)}
_lock=threading.Lock()
_pools={}


def _configure(db,web):
    set_json_loads(strict_loads,db)
    if not web:
        return
    # Only PC's pre-existing SCRAM tunnel needs a role transition; an explicit DSN
    # must identify the restricted login directly. Never authorize the transport role to read DM.
    if db.info.user!=READER:
        db.execute("SET ROLE ruiyi_web_reader")
    db.execute("SET default_transaction_read_only=on")
    row=db.execute("""SELECT current_user,rolsuper,rolbypassrls,
                           current_setting('transaction_read_only')
                    FROM pg_roles WHERE rolname=current_user""").fetchone()
    if row!=(READER,False,False,"on"):
        raise RuntimeError("untrusted reader identity")


def pool(kind):
    direct=os.getenv("RUIYI_W5_DSN")
    dsn=os.environ[DSN_ENV] if kind=="auth" else direct or os.environ[DSN_ENV]
    key=digest(dsn)
    low,high=LIMITS[kind]
    with _lock:
        old=_pools.get(kind)
        if old and old[0]==key and not old[1].closed:
            return old[1]
        if old:
            old[1].close(timeout=1)
        def configure(db):
            if kind!="auth" and direct and db.info.user!=READER:
                raise RuntimeError("unexpected reader login")
            _configure(db,kind!="auth")
        options=("-c search_path=pg_catalog -c timezone=UTC -c lock_timeout=2000 "
                 "-c statement_timeout=15000 -c idle_in_transaction_session_timeout=25000 -c jit=off")
        kwargs=dict(autocommit=True,options=options,application_name="ruiyi-w5-"+kind)
        p=ConnectionPool(conninfo=dsn,kwargs=kwargs,name="w5-"+kind,min_size=low,max_size=high,
              configure=configure,check=ConnectionPool.check_connection,max_waiting=32,
              timeout=12 if os.name=="nt" else 3,max_lifetime=900,max_idle=90,reconnect_timeout=12,
              open=True)
        _pools[kind]=(key,p)
        return p


def close():
    with _lock:
        for _,p in _pools.values():
            p.close(timeout=2)
        _pools.clear()


atexit.register(close)


@contextmanager
def web(export=False):
    try:
        with pool("csv" if export else "web").connection() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            yield db
    except PoolTimeout:
        raise HTTPException(503,"读取排队超时，请稍后重试。") from None


def set_scope(db,access,store="GOTONOVO-US"):
    # One transaction only. PostgreSQL automatically clears session-local values
    # on either commit or rollback. No request field may set its own scope.
    parents=",".join(sorted(access.parents)) if not access.unrestricted else ""
    row=db.execute("""SELECT current_user,set_config('w5.store',%s,true),
              set_config('w5.parents',%s,true),set_config('w5.all_parents',%s,true)""",
              (store,parents,"1" if access.unrestricted else "0")).fetchone()
    if row[0]!=READER:
        raise HTTPException(503,"读取身份不正确。")


def head(db,access,requested=None,*,physical=False):
    from w3_identity import STORE
    set_scope(db,access,STORE)
    row=db.execute("""SELECT m.store_id,m.sid,m.marketplace,m.release_id,m.source_release_id,
          m.scope_id,m.scope_version,m.manifest_sha256,m.first_day,m.last_day,m.closed_through,
          m.published_at,m.data_version,p.data_version,m.ad_cutoff,m.rank_cutoff,a.catalog_id
        FROM w5.publish_manifest m JOIN w5.preference_version p USING(store_id)
        LEFT JOIN w5.ad_catalog_release a USING(store_id,sid,marketplace,release_id)
        WHERE m.store_id=%s AND m.head AND m.published_at<=transaction_timestamp()""",(STORE,)).fetchone()
    if not row:
        raise HTTPException(503,"当前没有可读取的已批准数据。")
    keys=("store_id","sid","marketplace","release_id","source_release_id","scope_id","scope_version",
          "manifest_sha256","first","last","closed_through","published","data_version",
          "preference_version","ad_cutoff","rank_cutoff","catalog_id")
    ctx=dict(zip(keys,row,strict=True),stage="preview",release_kind="focus",intraday=True)
    from w11_slot import enabled,bind
    if not physical and enabled():
        bind(db,ctx)
    if (requested is not None and requested!=ctx["release_id"]) or access.scope_version!=ctx["scope_version"]:
        raise HTTPException(409,"数据或权限已更新，请刷新工作台。")
    db.execute("SELECT set_config('w5.release',%s,true)",(str(ctx.get("base_id",ctx["release_id"])),))
    return ctx


def confirm_current(db,access):
    # Authenticate the same snapshot that supplies the page and its cache key.
    from v6_auth import session_digest
    from w3_identity import STORE
    principal=access.principal
    result=db.execute("""SELECT w5.authorized(%s,%s,%s,%s,%s,%s,%s::text[])""",
        (session_digest(principal.session_id),principal.username,STORE,access.auth_version,
         principal.role,access.mode,sorted(access.permissions))).fetchone()
    if result!=(True,):
        raise HTTPException(403,"账号或权限已变更，请重新登录。")


def changed(db,store):
    if not db.execute("""UPDATE w5.preference_version SET data_version=data_version+1,
          updated_at_utc=clock_timestamp() WHERE store_id=%s RETURNING data_version""",(store,)).fetchone():
        raise HTTPException(409,"缺少配置版本，已取消修改。")
