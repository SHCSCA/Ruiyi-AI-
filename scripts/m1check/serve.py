"""Loopback-only acceptance entry. Serve W14 or M1 from its own pilot directory.

Use the shipped W3 session, scope, middleware, Vite manifest and W4 business
routers. This test entry checks a synthetic roster and test_m1 instead of
starting the Linux service, which only accepts the private production roster.
"""
import os
from pathlib import Path
import secrets
import sys
import tempfile
from types import SimpleNamespace

import psycopg
from psycopg.conninfo import conninfo_to_dict
from fastapi import FastAPI,HTTPException,Request
from fastapi.responses import RedirectResponse
import uvicorn


def _require(ok):
    if not ok:
        raise RuntimeError("isolated test_m1 launcher refused this target")


def _guard():
    _require(not any(os.getenv(k) for k in ("RUIYI_V6_DEPLOYMENT","RUIYI_FOCUS_OPENAPI",
                 "PGHOSTADDR","PGSERVICE","PGSERVICEFILE","RUIYI_W5_REDIS_URL",
                 "RUIYI_M1_PROJECT_DSN","RUIYI_M1_EVAL_DSN")))
    ports = set()
    for key,role in (("RUIYI_V6_DSN","ruiyi_pc_app"),("RUIYI_W5_DSN","ruiyi_web_reader")):
        dsn = os.environ[key]
        cfg = conninfo_to_dict(dsn)
        _require(cfg.get("dbname")=="test_m1" and cfg.get("user")==role
                 and cfg.get("host") in ("127.0.0.1","localhost","::1")
                 and not cfg.get("service") and not cfg.get("hostaddr")
                 and cfg.get("port","").isdigit() and int(cfg["port"]) not in (5432,55471))
        ports.add(cfg["port"])
        with psycopg.connect(dsn, connect_timeout=5, options="-c default_transaction_read_only=on") as db:
            check=db.execute("""SELECT current_database(),current_user,
                current_setting('server_version_num')::int/10000,current_setting('port'),
                inet_server_addr() IN ('127.0.0.1','::1'),inet_client_addr() IN ('127.0.0.1','::1'),
                NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname=current_user""").fetchone()
            _require(check==("test_m1",role,18,cfg["port"],True,True,True))
    _require(len(ports)==1)


def _binding(focus):
    # Use the same four-domain order, signed directory and 14-code checks as w6_startup.ready.
    import w3_identity
    import w5_runtime
    from v6_store import canonical,digest
    shop=w3_identity.STORE
    with w5_runtime.pool("auth").connection() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        _require({r[0] for r in db.execute("SELECT code FROM w3.sys_permission")}
                 ==w3_identity.PERMISSIONS and len(w3_identity.PERMISSIONS)==14)
        db.execute("SELECT 1 FROM w3.rbac_user_safe LIMIT 0")
        head=db.execute("""SELECT release_id,sid,scope_id,scope_version,product_digest
            FROM w5.publish_manifest WHERE store_id=%s AND marketplace='US' AND head""",(shop,)).fetchall()
        _require(len(head)==1)
        version,sid,scope,scope_version,product=head[0]
        rows=db.execute("""SELECT parent_asin,child_asin,scope_version FROM w5.sys_scope_rule
            WHERE store_id=%s AND sid=%s AND marketplace='US' AND active AND scope_version=%s
            ORDER BY parent_asin,child_asin""",(shop,sid,scope_version)).fetchall()
        _require(scope==focus.data_scope(sid) and rows==sorted(
            (p,c,scope_version) for p in focus.PARENTS for c in focus.members(p)))
    access=SimpleNamespace(unrestricted=True,parents=focus.PARENTS,scope_version=scope_version)
    with w5_runtime.web() as db:
        ctx=w5_runtime.head(db,access,version,physical=True)
        records=db.execute("""SELECT domain,pacific_date::text,batch_id FROM w5.publish_day
            WHERE store_id=%s AND release_id=%s AND sid=%s AND marketplace='US'
            ORDER BY array_position(ARRAY['product','parent','ads','xiyou'],domain),pacific_date""",
            (shop,version,sid)).fetchall()
        expected=(ctx["last"]-ctx["first"]).days+1
        signature=digest(canonical([ctx["source_release_id"],product,digest(canonical(rows)),records]))
        _require(expected>=365 and len(records)==4*expected and signature==ctx["manifest_sha256"]
                 and all(str(ctx["first"])<=day<=str(ctx["last"]) for _,day,_ in records))
    return version


def _reject_keys(request:Request):
    if any("apikey" in key.lower().replace("_","").replace("-","") for key in request.query_params):
        raise HTTPException(422,"模型密钥仅可由服务端配置。")


def main():
    _guard()
    port=int(os.environ["M1_PORT"])
    _require(1024<=port<=65535)
    root=Path.cwd().resolve(strict=True)
    _require(root.name=="pilot" and (root/"w3_app.py").is_file())
    sys.path.insert(0,str(root))
    import v6_focus as focus
    _require(focus.PAIRS is focus._EXAMPLE)
    directory=Path(os.environ["M1_EVIDENCE_DIR"]).resolve(strict=True)
    _require(directory.is_dir() and root not in directory.parents and directory!=root)
    gate=directory/f"gate-{port}"
    if not gate.exists():
        with gate.open("xb") as stream:
            stream.write(b"writable\n")
    _require(gate.resolve()==gate and gate.is_file())
    with tempfile.TemporaryDirectory(prefix="m1-local-auth-") as temp:
        signer=Path(temp)/"sign"
        signer.write_text(secrets.token_hex(32),encoding="ascii")
        os.environ.update(RUIYI_STORAGE_BACKEND="v6_pg",RUIYI_PILOT_AUTH_KEY_FILE=str(signer),
            RUIYI_V6_STORE="GOTONOVO-US",RUIYI_V6_STAGE="preview",RUIYI_V6_DEPLOYMENT="gotonovo-us-test",
            RUIYI_W5_ACTIVE="1",RUIYI_WRITE_GATE_FILE=str(gate),RUIYI_INTRADAY_SLOT="0")
        focus.enable(independent=True)
        import pilot_auth
        import v6_app
        import w3_web
        import w5_runtime
        _require(Path(w3_web.__file__).resolve().parent==root)
        if os.getenv("M1_DIST"):
            w3_web.ROOT=Path(os.environ["M1_DIST"]).resolve(strict=True)
        w3_web.bundle()
        _require(pilot_auth.config_from_env() is not None)
        app=FastAPI(openapi_url=None,docs_url=None,redoc_url=None)
        app.middleware("http")(pilot_auth.authentication)
        v6_app.mount(app,_reject_keys)
        app.state.pc_session_scope="hosted"
        app.state.approved_release=_binding(focus)
        app.add_api_route("/",lambda: RedirectResponse("/workbench-next",status_code=303),methods=["GET"])
        try:
            uvicorn.run(app,host="127.0.0.1",port=port,access_log=False,proxy_headers=False,log_level="warning")
        finally:
            w5_runtime.close()


if __name__=="__main__":
    main()
