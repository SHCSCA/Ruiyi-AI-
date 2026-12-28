"""Read and change the published pilot store's operating rules."""
import json
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from ai_model_provider import effective_provider, test_connection
from asin_matrix import active_categories, settlement_display_enabled
from asin_matrix_routes import matrix_response, require_same_origin, scoped_matrix
from asin_profiles import profile_path
from v6_context import enabled as pg_enabled
from business_rules import BusinessRules, RulesConflict, current_rules, save_rules
from model_key_store import KEY_FILES, KEY_FORMAT, key_directory, save_key

PAGE = Path(__file__).resolve().parent / "static" / "business-rules.html"
router = APIRouter()


@router.get("/rules")
def page():
    if pg_enabled():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/workbench?view=rules", status_code=303)
    return FileResponse(PAGE)


def rules_matrix(store_id):
    if pg_enabled():
        from v6_profiles import rule_context
        return rule_context(store_id)
    return scoped_matrix(store_id, None, None)


def rules_response(matrix, state, editable):
    # The PG question drawer is deterministic. A stored preference for a legacy
    # model is not evidence that it is active. Do not read a key, even for metadata.
    if pg_enabled():
        from v6_chat import RUNTIME
        runtime, keys_ready = dict(RUNTIME, provider_key_configured=False), False
    else:
        runtime = effective_provider(state.values.ai_model_config).metadata()
        keys_ready = key_directory() is not None
    return matrix_response("ready", store_id=matrix.store_id, marketplace="US", editable=editable,
                           active_categories=active_categories(matrix), model_key_storage_ready=keys_ready,
                           settlement_available=settlement_display_enabled() and matrix.settlement is not None,
                           revision=state.revision, updated_at=state.updated_at, rules=state.values.model_dump(mode="json"),
                           ai_runtime=runtime)


@router.get("/api/v1/rules")
def get_rules(store_id: str | None = None):
    status, matrix = rules_matrix(store_id)
    if status != "ready":
        return matrix_response(status)
    return rules_response(matrix, current_rules(matrix.store_id, matrix.category_return_rates),
                          pg_enabled() or profile_path() is not None)


@router.put("/api/v1/rules")
def put_rules(values: BusinessRules, request: Request, store_id: str):
    require_same_origin(request)
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "请提交 JSON 格式的运营规则")
    status, matrix = rules_matrix(store_id)
    if status != "ready":
        return matrix_response(status, status_code=409)
    pg = pg_enabled()
    path = None if pg else profile_path()
    if path is None and not pg:
        return matrix_response("rules_storage_pending", status_code=503)
    version = request.headers.get("if-match")
    if version is not None and not re.fullmatch(r'"[0-9]{1,18}"', version):
        raise ValueError("运营规则版本格式无效")
    try:
        options = {}
        if pg:
            from v6_profiles import actor
            options["actor"] = actor(request, admin=True)
            if "ai_model_config" in values.model_fields_set:
                current = current_rules(matrix.store_id, matrix.category_return_rates)
                if version is not None and int(version[1:-1]) != current.revision:
                    raise RulesConflict("规则已有新版本")
                if values.ai_model_config != current.values.ai_model_config:
                    raise HTTPException(409, "当前版本仅支持只读经营问数，无法更改模型配置。")
                # save_rules re-reads the existing provider under its write lock
                # when this field is absent, including for older unversioned callers.
                values = BusinessRules.model_validate(values.model_dump(exclude={"ai_model_config"}))
        state = save_rules(path, matrix.store_id, values, None if version is None else int(version[1:-1]), **options)
    except RulesConflict:
        return matrix_response("version_conflict", status_code=412)
    return rules_response(matrix, state, True)


@router.post("/api/v1/rules/model-test")
async def probe_model(request: Request, store_id: str | None = None):
    if pg_enabled():
        raise HTTPException(410, "经营问数使用只读规则，无需连接外部模型。")
    require_same_origin(request)
    if await request.body():
        raise HTTPException(400, "连通测试只读取服务器配置")
    status, matrix = await run_in_threadpool(rules_matrix, store_id)
    if status != "ready":
        return matrix_response(status, status_code=409)
    rules = current_rules(matrix.store_id, matrix.category_return_rates).values
    provider = effective_provider(rules.ai_model_config)
    return matrix_response(await run_in_threadpool(test_connection, provider), **provider.metadata())


@router.put("/api/v1/rules/model-key")
async def configure_model_key(request: Request, store_id: str | None = None):
    if pg_enabled():
        raise HTTPException(410, "经营问数使用只读规则，无需配置密钥。")
    require_same_origin(request)
    if getattr(getattr(request.state, "principal", None), "role", None) != "admin":
        raise HTTPException(403, "请使用管理员账号配置密钥")
    if request.url.scheme != "https":
        raise HTTPException(403, "请通过 HTTPS 配置密钥")
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(415, "请求格式不正确")
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > 768:
            raise HTTPException(413, "密钥请求超出长度限制")
        payload.extend(chunk)
    try:
        body = json.loads(payload)
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(400, "密钥请求格式无效") from None
    if (not isinstance(body, dict) or set(body) != {"provider", "key"} or
            not isinstance(body["key"], str) or not KEY_FORMAT.fullmatch(body["key"])):
        raise HTTPException(400, "密钥格式无效")
    status, matrix = await run_in_threadpool(rules_matrix, store_id)
    if status != "ready":
        return matrix_response(status, status_code=409)
    rules = await run_in_threadpool(current_rules, matrix.store_id, matrix.category_return_rates)
    settings = rules.values.ai_model_config
    provider = effective_provider(settings)
    if provider.name not in KEY_FILES or body["provider"] != provider.name or body["key"] == provider.model:
        raise HTTPException(409, "请核对当前生效的模型供应方")
    try:
        await run_in_threadpool(save_key, provider.name, body["key"])
    except OSError:
        raise HTTPException(503, "密钥存储暂不可用") from None
    return matrix_response("saved", **effective_provider(settings).metadata())
