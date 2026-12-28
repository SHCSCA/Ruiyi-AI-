"""Pilot accounts, revocable signed sessions and server-side role checks."""
from contextlib import closing
from dataclasses import dataclass, field
import hashlib
import hmac
from ipaddress import ip_address
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import urlencode
from uuid import uuid4

import jwt
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.concurrency import run_in_threadpool

import v6_auth

REQUIRED_ENV = "RUIYI_PILOT_AUTH_REQUIRED"
DB_ENV = "RUIYI_PILOT_AUTH_DB"
KEY_ENV = "RUIYI_PILOT_AUTH_KEY_FILE"
COOKIE = "ruiyi_pilot_session"
SESSION_COOKIES = {
    None: COOKIE,
    "development": COOKIE + "_pc_development",
    "hosted": COOKIE + "_pc_hosted",
}
ALGORITHM = "HS256"
ISSUER = "ruiyi-private-pilot"
AUDIENCE = "ruiyi-pilot-api"
SESSION_SECONDS = 8 * 60 * 60
TOKEN_SECONDS = 30 * 60
LOCK_SECONDS = 5 * 60
MAX_FAILURES = 6
PASSWORD_ROUNDS = 600_000
USER_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,63}\Z")
SIGNING_KEY = re.compile(rb"[a-f0-9]{64}\Z")
ROLE = {"viewer":0, "operator":1, "admin":2}
LOGIN = "/api/v1/auth/session"
TOKEN = "/api/v1/auth/token"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/auth/me"
COLUMN_PREFERENCES = "/api/v1/user/preferences/columns"
INSPECTION_PATH = "/api/v1/daily/inspection"
STATIC = Path(__file__).resolve().parent / "static"
ADMIN_WRITE = {("POST", "/api/v1/sync/backfill"), ("PUT", "/api/v1/rules"), ("POST", "/api/v1/rules/model-test"), ("PUT", "/api/v1/rules/model-key")}
OPERATOR_WRITE = {
    ("POST", "/api/v1/products/term-heat"), ("POST", "/api/v1/products/term-review"),
    ("PATCH", "/api/v1/ads/parent-categories"),
    ("POST", "/api/import"), ("POST", "/api/v1/ads/search-terms/import"),
    ("POST", "/api/v1/ads/search-terms/enrich-xiyou"), ("POST", "/api/v1/ads/search-terms/mark-status"),
    ("POST", INSPECTION_PATH),
}
ASIN_WRITE = re.compile(r"/api/v1/asins/[A-Za-z0-9]{10}/(profile|refresh-ranks)\Z")
SCHEMA = """
CREATE TABLE IF NOT EXISTS pilot_user (
  username TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('viewer','operator','admin')),
  salt BLOB NOT NULL, password_hash BLOB NOT NULL, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
  failures INTEGER NOT NULL DEFAULT 0, locked_until INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pilot_session (
  id TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES pilot_user(username) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK(kind IN ('browser','api')), expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS pilot_session_user ON pilot_session(username,expires);
"""
router = APIRouter()


class ConfigUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class AuthConfig:
    path: Path | None
    key: bytes = field(repr=False)


@dataclass(frozen=True)
class Principal:
    username: str
    role: str
    session_id: str


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,63}$")
    password: SecretStr = Field(min_length=1, max_length=256)


def configured():
    return bool(v6_auth.requested() or os.environ.get(DB_ENV) or os.environ.get(KEY_ENV)
                or os.environ.get(REQUIRED_ENV) not in (None, "", "0"))


def config_from_env():
    if not configured():
        return None
    pg = v6_auth.enabled()
    if pg:
        v6_auth.require_pg()
    location, secret = None if pg else os.environ.get(DB_ENV), os.environ.get(KEY_ENV)
    if not secret and os.environ.get("CREDENTIALS_DIRECTORY"):
        secret = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "pilot-signing"
    if (not pg and not location) or not secret:
        raise ConfigUnavailable()
    try:
        with Path(secret).open("rb") as stream:
            key = stream.read(68).strip()
    except OSError as exc:
        raise ConfigUnavailable() from exc
    if not SIGNING_KEY.fullmatch(key):
        raise ConfigUnavailable()
    return AuthConfig(None if pg else Path(location), bytes.fromhex(key.decode("ascii")))


def connect(path):
    if v6_auth.requested() or path is None:
        raise ConfigUnavailable()
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=4)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ROUNDS)


def _pc_scope(request, config):
    # Browsers share cookies across ports. Only the verified PG launchers select a scope.
    if config.path is not None:
        return None
    scope = getattr(request.app.state, "pc_session_scope", None)
    if scope is not None and (not isinstance(scope, str) or scope not in SESSION_COOKIES):
        raise ConfigUnavailable()
    return scope


def start_session(config, username, password, kind, *, now=None, pc_scope=None):
    now = int(time.time()) if now is None else now
    seconds = SESSION_SECONDS if kind == "browser" else TOKEN_SECONDS
    end = now + seconds
    if config.path is None:
        session_id = v6_auth.start_session(username, password, kind, now, end)
    else:
        session_id = _sqlite_session(config, username, password, kind, now, end)
    if session_id is None:
        return None
    body = {"iss": ISSUER, "aud": AUDIENCE, "sub": username, "jti": session_id,
            "kind": kind, "iat": now, "nbf": now, "exp": end}
    if config.path is None:
        body["storage"] = v6_auth.BACKEND
        if kind == "browser" and pc_scope is not None:
            body["pc_scope"] = pc_scope
    return jwt.encode(body, config.key, algorithm=ALGORITHM), seconds


def _sqlite_session(config, username, password, kind, now, end):
    with closing(connect(config.path)) as db:
        original = db.execute("SELECT * FROM pilot_user WHERE username=?", (username,)).fetchone()
        attempt = password_hash(password, original["salt"] if original else bytes(16))
        if original is None or not original["active"]:
            return None
        with db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute("SELECT * FROM pilot_user WHERE username=?", (username,)).fetchone()
            if not user or not user["active"] or user["salt"] != original["salt"] or user["locked_until"] > now:
                return None
            if not hmac.compare_digest(attempt, user["password_hash"]):
                failures = (0 if user["locked_until"] else user["failures"]) + 1
                locked = now + LOCK_SECONDS if failures >= MAX_FAILURES else 0
                db.execute("UPDATE pilot_user SET failures=?, locked_until=? WHERE username=?", (failures, locked, username))
                return None
            session_id = secrets.token_hex(24)
            db.execute("UPDATE pilot_user SET failures=0, locked_until=0 WHERE username=?", (username,))
            db.execute("DELETE FROM pilot_session WHERE username=? AND expires<=?", (username, now))
            db.execute("INSERT INTO pilot_session VALUES (?,?,?,?)", (session_id, username, kind, end))
    return session_id


def principal(config, token, kind, *, pc_scope=None):
    if not token or len(token) > 2048:
        return None
    try:
        claims = jwt.decode(token, config.key, algorithms=[ALGORITHM], issuer=ISSUER, audience=AUDIENCE,
                            options={"require": ["iss","aud","sub","jti","iat","nbf","exp","kind"], "strict_aud": True})
    except jwt.InvalidTokenError:
        return None
    storage = v6_auth.BACKEND if config.path is None else None
    if claims["kind"] != kind or claims.get("storage") != storage:
        return None
    if kind == "browser" and claims.get("pc_scope") != pc_scope:
        return None
    username, session_id = claims["sub"], claims["jti"]
    if config.path is None:
        if not (isinstance(username, str) and USER_NAME.fullmatch(username) and
                isinstance(session_id, str) and re.fullmatch("[a-f0-9]{48}", session_id)):
            return None
        role = v6_auth.current_role(username, session_id, kind, int(time.time()))
        return Principal(username, role, session_id) if role in ROLE else None
    with closing(connect(config.path)) as db:
        row = db.execute("""SELECT account.role FROM pilot_session AS session JOIN pilot_user AS account USING (username)
                            WHERE session.id=? AND session.username=? AND session.kind=?
                              AND session.expires>? AND account.active=1""",
                         (session_id, username, kind, int(time.time()))).fetchone()
    return Principal(username, row["role"], session_id) if row else None


def permitted(method, path, role):
    if path.startswith("/api/v2/product-review"):
        if role != "admin" or not v6_auth.requested():
            return False
        if method == "GET":
            from v6_focus import REVIEW_ACTIVE_PATH, reviewable_asin
            if path.startswith(REVIEW_ACTIVE_PATH):
                return reviewable_asin(path[len(REVIEW_ACTIVE_PATH):])
            return bool(re.fullmatch(r"/api/v2/product-review/[0-9a-f]{64}", path))
        return method == "POST" and bool(re.fullmatch(
            r"/api/v2/product-review(?:/[0-9a-f]{64}/(?:confirm|cancel))?", path))
    if method in ("GET", "HEAD") or (method, path) in {
            ("POST", LOGOUT), ("POST", "/api/v1/ai/mcp-chat"), ("PUT", COLUMN_PREFERENCES)}:
        return True
    if method=="POST" and path in ("/api/v2/sync/refresh","/api/v2/ads/capture-refresh","/api/v2/ads/timing-supplement"):
        return v6_auth.requested() and role == "admin"
    if (method,path) in ADMIN_WRITE:
        return role == "admin"
    if (method,path) in OPERATOR_WRITE or (ASIN_WRITE.fullmatch(path) and (
            (method == "PATCH" and path.endswith("/profile")) or
            (method == "POST" and path.endswith("/refresh-ranks")))):
        return ROLE[role] >= ROLE["operator"]
    return False


def results(status, message, **values):
    headers = {"Cache-Control":"no-store"}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    body = {"code":0 if status < 400 else status, "message":message, "data":values, "request_id":uuid4().hex}
    if status >= 400:
        body["detail"] = message
    return JSONResponse(body, status_code=status, headers=headers)


def local_transport(request):
    if request.url.scheme == "https":
        return True
    if request.url.hostname not in ("127.0.0.1","localhost","::1") or request.client is None:
        return False
    try:
        return ip_address(request.client.host).is_loopback
    except ValueError:
        return False


def same_origin(request, *, require=False):
    expected = f"{request.url.scheme}://{request.url.netloc}"
    origin = request.headers.get("origin")
    return request.headers.get("sec-fetch-site") != "cross-site" and (origin == expected or (origin is None and not require))


def request_principal(request):
    config = config_from_env()
    if config is None:
        return None
    header = request.headers.get("authorization")
    if header is not None:
        scheme, _, token = header.partition(" ")
        return principal(config, token, "api") if scheme.lower() == "bearer" else None
    scope = _pc_scope(request, config)
    return principal(config, request.cookies.get(SESSION_COOKIES[scope]), "browser", pc_scope=scope)


async def authentication(request, call_next):
    if getattr(request.app.state, "w3_enabled", False):
        from w3_auth import authentication as secure_gateway
        return await secure_gateway(request, call_next)
    if not configured():
        return await call_next(request)
    path, method = request.url.path, request.method
    if (method,path) in {("GET","/login"),("GET","/pilot-session.js"),("POST",LOGIN),("POST",TOKEN)}:
        return await call_next(request)
    if not local_transport(request):
        return results(403, "请通过 HTTPS 或本机 SSH 转发访问试点。")
    try:
        account = await run_in_threadpool(request_principal, request)
    except (ConfigUnavailable, v6_auth.Unavailable, OSError, sqlite3.Error):
        return results(503, "试点账户服务暂不可用。")
    if not account:
        if method in ("GET","HEAD") and not path.startswith("/api/") and "." not in path:
            next_path = path + ("?" + request.url.query if request.url.query else "")
            return RedirectResponse("/login?" + urlencode({"next":next_path}), status_code=303,
                                    headers={"Cache-Control":"no-store"})
        return results(401, "请登录试点或提供有效的 API 令牌。")
    if method not in ("GET","HEAD") and not same_origin(request, require="authorization" not in request.headers):
        return results(403, "请从试点页面发起操作。")
    if not permitted(method, path, account.role):
        return results(403, "当前账户没有执行此操作的权限。")
    request.state.principal = account
    response = await call_next(request)
    static_asset = (path.startswith("/v5-assets/") or path in {"/v5-workbench.js", "/v5-shell.js", "/product-operations.js"}
                    or re.fullmatch(r"/pc-static/[0-9a-f]{64}\.(?:js|css)",path))
    if not (method in ("GET", "HEAD") and static_asset and response.status_code in (200, 304)):
        response.headers["Cache-Control"] = "no-store"
    return response


def login(request, body, kind):
    if not local_transport(request) or not same_origin(request, require=kind == "browser"):
        return results(403, "请通过试点页面或本机 SSH 转发登录。")
    try:
        config = config_from_env()
        if not config:
            return results(404, "当前服务未启用账户登录。")
        scope = _pc_scope(request, config) if kind == "browser" else None
        session = start_session(config, body.username.lower(), body.password.get_secret_value(), kind, pc_scope=scope)
    except (ConfigUnavailable, v6_auth.Unavailable, OSError, sqlite3.Error):
        return results(503, "试点账户服务暂不可用。")
    except UnicodeError:
        return results(422, "请检查用户名和密码格式。")
    if not session:
        return results(401, "用户名、密码或账户状态有误。")
    token, seconds = session
    if kind == "api":
        return results(200, "ok", access_token=token, token_type="Bearer", expires_in=seconds)
    response = results(200, "ok", expires_in=seconds)
    response.set_cookie(SESSION_COOKIES[scope], token, max_age=seconds, httponly=True,
                        secure=request.url.scheme == "https", samesite="strict")
    return response


@router.get("/login")
def login_page():
    if not configured():
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC / "login.html", headers={"Cache-Control":"no-store"})


@router.get("/pilot-session.js")
def session_script():
    return FileResponse(STATIC / "pilot-session.js", media_type="text/javascript", headers={"Cache-Control":"no-cache"})


@router.post(LOGIN)
def browser_login(request: Request, body: Credentials):
    return login(request, body, "browser")


@router.post(TOKEN)
def api_login(request: Request, body: Credentials):
    return login(request, body, "api")


@router.get(ME)
def me(request: Request):
    user = getattr(request.state, "principal", None)
    return results(200, "ok", enabled=user is not None,
                   user={"user_id":user.username, "role":user.role} if user else None)


@router.post(LOGOUT)
def logout(request: Request):
    user = getattr(request.state, "principal", None)
    scope = None
    if user is not None:
        try:
            config = config_from_env()
            if not config:
                raise ConfigUnavailable()
            scope = _pc_scope(request, config)
            if config.path is None:
                v6_auth.logout(user.username, user.session_id)
            else:
                with closing(connect(config.path)) as db, db:
                    db.execute("DELETE FROM pilot_session WHERE id=? AND username=?", (user.session_id, user.username))
        except (ConfigUnavailable, v6_auth.Unavailable, OSError, sqlite3.Error):
            return results(503, "退出暂时失败，请重试。")
    response = results(200, "ok")
    response.delete_cookie(SESSION_COOKIES[scope], httponly=True,
                           secure=request.url.scheme == "https", samesite="strict")
    return response
