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
from business_rules import BusinessRules, RulesConflict, current_rules, save_rules
from model_key_store import KEY_FILES, KEY_FORMAT, key_directory, save_key

PAGE = Path(__file__).resolve().parent / "static" / "business-rules.html"
router = APIRouter()


@router.get("/rules")
def page():
    return FileResponse(PAGE)


def rules_response(matrix, state, editable):
    return matrix_response("ready", store_id=matrix.store_id, marketplace="US", editable=editable,
                           active_categories=active_categories(matrix), model_key_storage_ready=key_directory() is not None,
                           settlement_available=settlement_display_enabled() and matrix.settlement is not None,
                           revision=state.revision, updated_at=state.updated_at, rules=state.values.model_dump(mode="json"),
                           ai_runtime=effective_provider(state.values.ai_model_config).metadata())


@router.get("/api/v1/rules")
def get_rules(store_id: str | None = None):
    status, matrix = scoped_matrix(store_id, None, None)
    if status != "ready":
        return matrix_response(status)
    return rules_response(matrix, current_rules(matrix.store_id, matrix.category_return_rates), profile_path() is not None)


@router.put("/api/v1/rules")
def put_rules(values: BusinessRules, request: Request, store_id: str):
    require_same_origin(request)
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "请提交 JSON 格式的运营规则")
    status, matrix = scoped_matrix(store_id, None, None)
    if status != "ready":
        return matrix_response(status, status_code=409)
    path = profile_path()
    if path is None:
        return matrix_response("rules_storage_pending", status_code=503)
    version = request.headers.get("if-match")
    if version is not None and not re.fullmatch(r'"[0-9]{1,18}"', version):
        raise ValueError("运营规则版本格式无效")
    try:
        state = save_rules(path, matrix.store_id, values, None if version is None else int(version[1:-1]))
    except RulesConflict:
        return matrix_response("version_conflict", status_code=412)
    return rules_response(matrix, state, True)


@router.post("/api/v1/rules/model-test")
async def probe_model(request: Request, store_id: str | None = None):
    require_same_origin(request)
    if await request.body():
        raise HTTPException(400, "连通测试只读取服务器配置")
    status, matrix = await run_in_threadpool(scoped_matrix, store_id, None, None)
    if status != "ready":
        return matrix_response(status, status_code=409)
    rules = current_rules(matrix.store_id, matrix.category_return_rates).values
    provider = effective_provider(rules.ai_model_config)
    return matrix_response(await run_in_threadpool(test_connection, provider), **provider.metadata())


@router.put("/api/v1/rules/model-key")
async def configure_model_key(request: Request, store_id: str | None = None):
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
    status, matrix = await run_in_threadpool(scoped_matrix, store_id, None, None)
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
