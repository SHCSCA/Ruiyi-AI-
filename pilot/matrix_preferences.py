"""Persist the signed-in user's visible matrix columns for the published store."""
import os
import json
from contextlib import contextmanager
from pathlib import Path
import re
from typing import Literal, get_args

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import RootModel, model_validator

from asin_matrix import StoreID
from asin_matrix_routes import scoped_matrix
from pilot_auth import COLUMN_PREFERENCES, results
from v6_context import enabled as pg_enabled
from v6_metrics import InvalidEvidence
from warehouse import DSN_ENV, WarehouseUnavailable, connect


Column = Literal["fba","inbound","dos","profit","spend","sales","vol","volumeAlt",
                 "clicks","cpc","cvr","parentAcos","directAcos","tacos","orderValue","reserve","adSales","roas",
                 "traffic","conversion","natural"]
PG_COLUMNS = ("traffic","conversion","natural")
DEFAULT_COLUMNS = tuple(key for key in get_args(Column) if key not in ("clicks","cpc","adSales","roas",*PG_COLUMNS))
PREF_KEY = "ads_matrix_visible_cols"
ASSET = Path(__file__).resolve().parent / "static" / "matrix-columns.js"
ETAG = re.compile(r'"([0-9]{1,18})"\Z')
router = APIRouter()


class Columns(RootModel[list[Column]]):
    @model_validator(mode="after")
    def distinct(self):
        if len(self.root) != len(set(self.root)):
            raise ValueError("列设置包含重复项")
        return self


def active_scope(request, store_id):
    owner = getattr(request.state, "principal", None)
    if owner is None:
        return None, results(401, "登录后可保存自定义列。")
    if pg_enabled():
        from v6_preferences import active_scope as pg_scope
        try:
            return pg_scope(owner.username, store_id), None
        except InvalidEvidence as exc:
            if str(exc) == "store_not_authorized":
                return None, results(409, "所选店铺不可用。", scope_status="store_unavailable")
            return None, results(503, "列设置范围暂不可用。")
        except WarehouseUnavailable:
            return None, results(503, "列设置暂时无法读取。")
    status, matrix = scoped_matrix(store_id, None, None)
    if status != "ready":
        return None, results(409, "所选店铺的试点范围待发布。", scope_status=status)
    return (owner.username, matrix.store_id, PREF_KEY), None


def saved_preference(db, scope):
    if pg_enabled():
        from v6_preferences import saved
        return saved(db, scope)
    return db.execute("""SELECT pref_value,revision,updated_at
                         FROM public.sys_user_preferences WHERE (user_id,store_id,pref_key)=(%s,%s,%s)""",
                      scope).fetchone()


@contextmanager
def preference_db():
    if pg_enabled():
        from v6_preferences import database
        try:
            with database() as db, db.transaction():
                yield db
        except InvalidEvidence:
            raise WarehouseUnavailable("列设置范围不可用") from None
        return
    try:
        from psycopg import Error
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 数仓驱动未就绪") from exc
    try:
        with connect(os.environ.get(DSN_ENV,"")) as db:
            yield db
    except Error as exc:
        raise WarehouseUnavailable("列设置存储暂不可用") from exc


def preference_response(scope, row, status=200):
    defaults = (*DEFAULT_COLUMNS, "adSales", "roas", *PG_COLUMNS) if pg_enabled() else DEFAULT_COLUMNS
    columns, revision, stamp = row or (list(defaults),0,None)
    response = results(status, "其他页面已更新列设置，请核对后重新保存。" if status == 412 else "ok",
                       store_id=scope[1], columns=columns, default_columns=defaults, revision=revision,
                       updated_at=stamp.isoformat() if stamp else None)
    response.headers["ETag"] = f'"{revision}"'
    return response


@router.get("/matrix-columns.js")
def columns_script():
    return FileResponse(ASSET, media_type="text/javascript", headers={"Cache-Control":"no-cache"})


@router.get(COLUMN_PREFERENCES)
def read_columns(request: Request, store_id: StoreID | None = None):
    scope, pending = active_scope(request, store_id)
    if pending is not None:
        return pending
    try:
        with preference_db() as db:
            return preference_response(scope, saved_preference(db, scope))
    except WarehouseUnavailable:
        return results(503, "列设置暂时无法读取。")


@router.put(COLUMN_PREFERENCES)
def write_columns(body: Columns, request: Request, store_id: StoreID | None = None):
    scope, pending = active_scope(request, store_id)
    if pending is not None:
        return pending
    version = request.headers.get("if-match")
    if version is not None and not ETAG.fullmatch(version):
        return results(422, "列设置版本格式有误。")
    try:
        with preference_db() as db:
            if pg_enabled():
                from v6_preferences import update
                row, status = update(db, scope, body.root, int(version[1:-1]) if version else None)
                return preference_response(scope, row, status)
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("ruiyi:pref:" + ":".join(scope),))
            row = saved_preference(db, scope)
            if version is not None and int(version[1:-1]) != (row[1] if row else 0):
                return preference_response(scope, row, 412)
            if row is None or body.root != row[0]:
                row = db.execute("""INSERT INTO public.sys_user_preferences AS pref
                    (user_id,store_id,pref_key,pref_value) VALUES (%s,%s,%s,%s::jsonb)
                    ON CONFLICT (user_id,store_id,pref_key) DO UPDATE SET pref_value=EXCLUDED.pref_value,
                        revision=pref.revision+1,updated_at=now()
                    RETURNING pref_value,revision,updated_at""", (*scope, json.dumps(body.root))).fetchone()
            return preference_response(scope, row)
    except WarehouseUnavailable:
        return results(503, "列设置暂时无法保存。")
