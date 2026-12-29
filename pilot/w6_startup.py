"""Fail closed before accepting HTTP traffic, including the on-host and forwarded PC entry points."""
from contextlib import asynccontextmanager
import os
from pathlib import Path
import re

from starlette.concurrency import run_in_threadpool
import v6_context
import v6_focus as focus
from v6_deployment import ENV,DEPLOYMENT,STORE,DATABASE
from v6_store import connect, canonical, digest
from w3_identity import PERMISSIONS

def configured():
    import json
    package=Path(__file__).resolve().with_name("release.json")
    if package.is_file():
        meta=json.loads(package.read_bytes())
        if (meta["version"]!=package.parent.name or meta["requires_pg"]!=18 or
                meta["read_only"] and os.getenv("RUIYI_READ_ONLY")!="1"
                or not os.getenv("RUIYI_WRITE_GATE_FILE")):
            raise RuntimeError("invalid release policy")
    # Historical conversion tools can still inspect frozen offline sources. No Web
    # process can enter the legacy sample application, even with a missing variable.
    if (not v6_context.enabled() or os.getenv(ENV)!=DEPLOYMENT or
            os.getenv("RUIYI_V6_STORE","").lower()!=STORE or os.getenv("RUIYI_V6_STAGE")!="preview"
            or not os.getenv("RUIYI_V6_DSN") or not focus.independent()):
        raise RuntimeError("approved PostgreSQL launch configuration required")
    focus.require_private_roster()


def check_binding(db):
    role,port,network,version,db_name=db.execute("""
        SELECT current_user,current_setting('port')::int,inet_server_addr() IS NOT NULL,
            current_setting('server_version_num')::integer/10000,current_database()""").fetchone()
    if role!="ruiyi_pc_app" or version!=18 or db_name!=DATABASE:
        raise RuntimeError("PG18 service identity required")
    if port==5432:
        if os.getenv("W6_ISOLATED"):
            raise RuntimeError("isolated target cannot use the service database")
        v6_context.binding(db,STORE.upper())
    else:
        if (port!=58917 or network or os.getenv("W6_ISOLATED")!="1" or
            not re.fullmatch(r"/dev/shm/w6-dr-[a-zA-Z0-9_-]+/socket",db.info.host)
            or Path(db.info.host).resolve(strict=True)!=Path(db.info.host)):
            raise RuntimeError("unexpected database endpoint")


def ready():
    import pilot_auth
    import w3_web
    import w5_runtime
    from types import SimpleNamespace
    configured()
    if not pilot_auth.config_from_env() or os.getenv("RUIYI_W5_ACTIVE")!="1":
        raise RuntimeError("required authentication unavailable")
    w3_web.bundle()
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        check_binding(db)
        selected=db.execute("""SELECT release_id,sid,scope_version,scope_id,product_digest
             FROM w5.publish_manifest WHERE head AND store_id=%s AND marketplace='US'
               AND published_at<=transaction_timestamp()""",(STORE.upper(),)).fetchall()
        if len(selected)!=1:
            raise RuntimeError("approved publish head unavailable")
        version,sid,scope_version,scope,product_digest=selected[0]
        roster=db.execute("""SELECT parent_asin,child_asin FROM w5.sys_scope_rule
          WHERE store_id=%s AND sid=%s AND marketplace='US' AND scope_version=%s AND active
          ORDER BY parent_asin,child_asin""",
          (STORE.upper(),sid,scope_version)).fetchall()
        if scope!=focus.data_scope(sid) or set(roster)!={(p,c) for p in focus.PARENTS for c in focus.members(p)}:
            raise RuntimeError("invalid release membership")
        if {r[0] for r in db.execute("SELECT code FROM w3.sys_permission")}!=PERMISSIONS:
            raise RuntimeError("permission registry incomplete")
        db.execute("SELECT 1 FROM w3.rbac_user_safe LIMIT 0")
    with w5_runtime.web() as db:
        ctx=w5_runtime.head(db,SimpleNamespace(unrestricted=True,parents=focus.PARENTS,
                                               scope_version=scope_version),version,physical=True)
        records=db.execute("""SELECT domain,pacific_date::text,batch_id FROM w5.publish_day
            WHERE store_id=%s AND release_id=%s AND sid=%s AND marketplace='US'
            ORDER BY array_position(ARRAY['product','parent','ads','xiyou'],domain),pacific_date""",
            (STORE.upper(),version,sid)).fetchall()
        expected=(ctx["last"]-ctx["first"]).days+1
        scope_hash=digest(canonical([(p,c,scope_version) for p,c in roster]))
        signature=digest(canonical([ctx["source_release_id"],product_digest,scope_hash,records]))
        if (expected<365 or len(records)!=4*expected or signature!=ctx["manifest_sha256"]
                or any(not str(ctx["first"])<=date<=str(ctx["last"]) for _,date,_ in records)):
            raise RuntimeError("incomplete approved calendar")
    return version


@asynccontextmanager
async def lifespan(app):
    import w5_runtime
    try:
        app.state.approved_release=await run_in_threadpool(ready)
        yield
    except Exception as error:
        raise RuntimeError("workbench not ready: "+type(error).__name__) from None
    finally:
        await run_in_threadpool(w5_runtime.close)
